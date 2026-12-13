"""Contract domain service: load/serialize, date guards, file-version derivation."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .errors import ApiError
from .fields import TRACKED_FIELDS, snapshot, to_utc_z
from .history import Actor, encode_cursor, record_change_for
from .models import Contract, CrmChangeLog

UTC = timezone.utc
OBJECT_TYPE = "contract"


def serialize_contract(contract: Contract) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": str(contract.id),
        "org_id": str(contract.org_id),
        "site_id": to_utc_z(contract.site_id),
    }
    for name in TRACKED_FIELDS:
        payload[name] = to_utc_z(getattr(contract, name, None))
    payload.update(
        {
            "esign_last_seq": (
                int(contract.esign_last_seq)
                if contract.esign_last_seq is not None
                else None
            ),
            "rev": int(contract.log_seq or 0),
            "created_at": to_utc_z(contract.created_at),
            "created_by": contract.created_by,
            "updated_at": to_utc_z(contract.updated_at),
            "deleted_at": to_utc_z(contract.deleted_at),
        }
    )
    return payload


def lock_contract_for_write(
    session: Session, org_id: uuid.UUID, contract_id: uuid.UUID
) -> None:
    """Serialise writers on backends without ``SELECT ... FOR UPDATE``.

    PostgreSQL relies on ``load_contract(..., for_update=True)``: the second
    writer blocks, re-reads the committed row and therefore sees the state the
    first one left behind. SQLite has no row locks, so a request that reads,
    branches and later writes can act on a stale snapshot: two concurrent
    PATCHes both record the same ``before`` value and the later commit wins, and
    a slower e-sign callback can put back an older ``esign_status`` /
    ``esign_last_seq``.

    A no-op ``UPDATE`` is a write, so SQLite takes its database write lock
    before the caller reads the row. Once it returns, no other connection can
    commit until this transaction ends and the following SELECT sees the latest
    committed row -- the same ordering ``FOR UPDATE`` gives on PostgreSQL.
    """
    if session.get_bind().dialect.name != "sqlite":
        return
    session.execute(
        update(Contract)
        .where(Contract.id == contract_id, Contract.org_id == org_id)
        .values(updated_at=Contract.updated_at)
        .execution_options(synchronize_session=False)
    )


def load_contract(
    session: Session,
    org_id: uuid.UUID,
    contract_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Contract:
    stmt = select(Contract).where(
        Contract.id == contract_id,
        Contract.org_id == org_id,  # data scope is part of the predicate
        Contract.deleted_at.is_(None),
    )
    if for_update and session.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    contract = session.execute(stmt).scalar_one_or_none()
    if contract is None:
        # Cross-org access is indistinguishable from "does not exist".
        raise ApiError(404, "contract_not_found", "contract not found in this data scope")
    return contract


def validate_date_window(start_date: date | None, end_date: date | None) -> None:
    """Compare only -- never add/subtract, so ``date.min`` / ``date.max`` are safe."""
    if start_date is not None and end_date is not None and start_date > end_date:
        raise ApiError(
            422,
            "invalid_date_range",
            "start_date must not be later than end_date",
            [
                {
                    "field": "start_date",
                    "value": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                }
            ],
        )


def file_versions(session: Session, contract: Contract) -> list[dict[str, Any]]:
    """Derive the file version list from the tracked ``file_key`` changes.

    Version numbering starts at 1 and increases in trail order. The last entry
    whose key equals the current ``file_key`` is the one marked ``is_current``
    (at most one, and none once the file has been cleared). The ``create`` row is
    not a *change*: a contract created with a file and never re-uploaded still
    reports that single initial file as version 1 (see README, "文件版本").
    """
    rows = list(
        session.execute(
            select(CrmChangeLog)
            .where(
                CrmChangeLog.org_id == contract.org_id,
                CrmChangeLog.object_type == OBJECT_TYPE,
                CrmChangeLog.object_id == contract.id,
                CrmChangeLog.action != "create",
            )
            .order_by(CrmChangeLog.seq.asc())
        )
        .scalars()
        .all()
    )

    entries: list[dict[str, Any]] = []
    for row in rows:
        change = (row.changes or {}).get("file_key")
        if not isinstance(change, dict):
            continue
        if change.get("before") == change.get("after"):
            continue
        after = change.get("after")
        if not after:
            # The file was cleared (``PATCH {"file_key": null}``): that is not a
            # version, it just ends the sequence. Emitting an entry with a null
            # key would also make ``is_current`` point at "no file".
            continue
        entries.append(
            {
                "file_key": after,
                "uploaded_at": to_utc_z(row.created_at),
                "uploaded_by": row.actor_id,
            }
        )

    if not entries and contract.file_key:
        entries.append(
            {
                "file_key": contract.file_key,
                "uploaded_at": to_utc_z(contract.created_at),
                "uploaded_by": contract.created_by,
            }
        )

    versions: list[dict[str, Any]] = []
    for index, entry in enumerate(entries, start=1):
        versions.append(
            {
                "version": index,
                "file_key": entry["file_key"],
                "uploaded_at": entry["uploaded_at"],
                "uploaded_by": entry["uploaded_by"],
                "is_current": False,
            }
        )

    current_index: int | None = None
    for index in range(len(versions) - 1, -1, -1):
        if versions[index]["file_key"] == contract.file_key:
            current_index = index
            break
    if current_index is not None:
        versions[current_index]["is_current"] = True

    return versions


def user_actor(scope: Any) -> Actor:
    return Actor(type="user", id=scope.actor_id)


def service_actor(scope: Any, default: str) -> Actor:
    actor_id = scope.actor_id
    if not actor_id or actor_id == "unknown-actor":
        actor_id = default
    return Actor(type="service", id=actor_id)


def touch(contract: Contract, when: datetime | None = None) -> None:
    contract.updated_at = when or datetime.now(UTC)


def write_trail(
    session: Session,
    contract: Contract,
    action: str,
    before: dict[str, Any],
    after: dict[str, Any],
    actor: Actor,
    reason: str | None = None,
    operation_id: str | None = None,
):
    return record_change_for(
        session,
        contract,
        action=action,
        before=before,
        after=after,
        actor=actor,
        reason=reason,
        operation_id=operation_id,
    )


__all__ = [
    "OBJECT_TYPE",
    "Actor",
    "encode_cursor",
    "file_versions",
    "load_contract",
    "lock_contract_for_write",
    "serialize_contract",
    "service_actor",
    "snapshot",
    "touch",
    "user_actor",
    "validate_date_window",
    "write_trail",
]
