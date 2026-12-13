"""Contract CRUD + change-history + file-version endpoints.

Write endpoints return only after an explicit ``session.commit()``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..deps import Scope, get_session, require_read, require_write
from ..errors import ApiError
from ..fields import snapshot
from ..history import fetch_history
from ..models import Contract
from ..schemas import ContractCreate, ContractTerminate, ContractUpdate
from ..service import (
    file_versions,
    load_contract,
    lock_contract_for_write,
    serialize_contract,
    touch,
    user_actor,
    validate_date_window,
    write_trail,
)

router = APIRouter(prefix="/api/crm/contracts", tags=["contracts"])

UTC = timezone.utc


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@router.post("", status_code=201)
def create_contract(
    payload: ContractCreate,
    scope: Scope = Depends(require_write),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    now = datetime.now(UTC)
    contract = Contract(
        id=uuid.uuid4(),
        org_id=scope.org_id,
        site_id=payload.site_id,
        contract_no=payload.contract_no,
        amount_fen=payload.amount_fen,
        party_a_name=payload.party_a_name,
        party_a_uscc=payload.party_a_uscc,
        party_b_name=payload.party_b_name,
        party_b_uscc=payload.party_b_uscc,
        sign_date=payload.sign_date,
        start_date=payload.start_date,
        end_date=payload.end_date,
        status=payload.status,
        esign_status=payload.esign_status,
        esign_flow_id=payload.esign_flow_id,
        file_key=payload.file_key,
        log_seq=0,
        created_at=now,
        created_by=scope.actor_id,
        updated_at=now,
    )
    validate_date_window(contract.start_date, contract.end_date)

    session.add(contract)
    try:
        # Flush first so a duplicate contract_no fails here (409), not inside
        # the change-log savepoint.
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ApiError(
            409,
            "contract_no_conflict",
            "contract_no already exists in this org",
        ) from exc
    except Exception:
        session.rollback()
        raise

    row = write_trail(
        session,
        contract,
        action="create",
        before={},
        after=snapshot(contract),
        actor=user_actor(scope),
        reason=payload.change_reason,
    )

    body = serialize_contract(contract)
    body["changed"] = True
    body["history_id"] = str(row.id) if row is not None else None
    body["request_id"] = scope.request_id
    session.commit()
    return body


@router.get("/{contract_id}")
def get_contract(
    contract_id: uuid.UUID,
    scope: Scope = Depends(require_read),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    contract = load_contract(session, scope.org_id, contract_id)
    body = serialize_contract(contract)
    body["request_id"] = scope.request_id
    return body


@router.patch("/{contract_id}")
def update_contract(
    contract_id: uuid.UUID,
    payload: ContractUpdate,
    scope: Scope = Depends(require_write),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    lock_contract_for_write(session, scope.org_id, contract_id)
    contract = load_contract(session, scope.org_id, contract_id, for_update=True)
    if contract.status == "terminated":
        raise ApiError(
            409,
            "contract_terminated",
            "a terminated contract is immutable",
        )

    updates = payload.model_dump(exclude_unset=True)
    updates.pop("change_reason", None)

    before = snapshot(contract)
    for name, value in updates.items():
        setattr(contract, name, value)
    validate_date_window(contract.start_date, contract.end_date)
    after = snapshot(contract)

    if after == before:
        body = serialize_contract(contract)
        body["changed"] = False
        body["history_id"] = None
        body["request_id"] = scope.request_id
        session.commit()
        return body

    touch(contract)
    try:
        row = write_trail(
            session,
            contract,
            action="update",
            before=before,
            after=after,
            actor=user_actor(scope),
            reason=payload.change_reason,
        )

        body = serialize_contract(contract)
        body["changed"] = True
        body["history_id"] = str(row.id) if row is not None else None
        body["request_id"] = scope.request_id
        session.commit()
    except IntegrityError as exc:
        # A rename onto an existing contract_no surfaces here: the pending UPDATE
        # is flushed by the first write in the trail helper (nested savepoints
        # flush first), so the conflict can escape from either call. The
        # remaining NOT NULL / enum violations are rejected by the request
        # schema before reaching the database, so this is the only realistic
        # integrity conflict on this table.
        session.rollback()
        raise ApiError(
            409,
            "contract_no_conflict",
            "contract_no already exists in this org",
        ) from exc
    return body


@router.post("/{contract_id}/terminate")
def terminate_contract(
    contract_id: uuid.UUID,
    payload: ContractTerminate,
    scope: Scope = Depends(require_write),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    lock_contract_for_write(session, scope.org_id, contract_id)
    contract = load_contract(session, scope.org_id, contract_id, for_update=True)
    if contract.status == "terminated":
        raise ApiError(409, "already_terminated", "contract is already terminated")

    before = snapshot(contract)
    terminated_at = _as_utc(payload.terminated_at or datetime.now(UTC))
    now = datetime.now(UTC)

    # Check-and-set in one statement. The read-then-write version let eight
    # concurrent terminate calls all see ``status != terminated`` and each append
    # its own terminate row (SQLite has no ``SELECT ... FOR UPDATE``; the ORM
    # ``for_update`` above is only applied on PostgreSQL). The conditional UPDATE
    # either flips the row exactly once or reports zero rows -> 409, so the
    # terminal transition and its trail row exist at most once on every backend.
    result = session.execute(
        update(Contract)
        .where(
            Contract.id == contract.id,
            Contract.org_id == scope.org_id,
            Contract.status != "terminated",
            Contract.deleted_at.is_(None),
        )
        .values(
            status="terminated",
            terminated_at=terminated_at,
            terminate_reason=payload.terminate_reason,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        session.rollback()
        raise ApiError(409, "already_terminated", "contract is already terminated")

    # The UPDATE bypassed the ORM identity map; reload the row before diffing so
    # ``after`` reflects what the database actually stores.
    session.refresh(contract)
    after = snapshot(contract)

    row = write_trail(
        session,
        contract,
        action="terminate",
        before=before,
        after=after,
        actor=user_actor(scope),
        reason=payload.terminate_reason,
    )

    body = serialize_contract(contract)
    body["changed"] = True
    body["history_id"] = str(row.id) if row is not None else None
    body["request_id"] = scope.request_id
    session.commit()
    return body


@router.get("/{contract_id}/history")
def get_contract_history(
    contract_id: uuid.UUID,
    limit: int = Query(default=20, description="page size, default 20, max 100"),
    cursor: str | None = Query(default=None, description="opaque page token"),
    scope: Scope = Depends(require_read),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    load_contract(session, scope.org_id, contract_id)
    page = fetch_history(session, scope.org_id, contract_id, limit, cursor)
    page["contract_id"] = str(contract_id)
    page["request_id"] = scope.request_id
    return page


@router.get("/{contract_id}/file-versions")
def get_contract_file_versions(
    contract_id: uuid.UUID,
    scope: Scope = Depends(require_read),
    session: Session = Depends(get_session),
) -> list[dict[str, Any]]:
    """Bare array per spec: [{version, file_key, uploaded_at, uploaded_by, is_current}]."""
    contract = load_contract(session, scope.org_id, contract_id)
    return file_versions(session, contract)


@router.get("/{contract_id}/exists")
def contract_exists(
    contract_id: uuid.UUID,
    scope: Scope = Depends(require_read),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    found = session.execute(
        select(Contract.id).where(
            Contract.id == contract_id,
            Contract.org_id == scope.org_id,
            Contract.deleted_at.is_(None),
        )
    ).first()
    return {"exists": found is not None, "request_id": scope.request_id}
