"""Shared change history: the ``record_change`` stub + read models.

``record_change`` keeps the signature agreed with the enterprise change-history
ticket::

    record_change(session, object_type, object_id, action, before, after,
                  actor, reason=None, operation_id=None)

The stub additionally reads three request-scoped values from ``session.info``
(populated by the FastAPI dependency / script session factory), exactly the
context the real implementation will take from its own scope object:

    session.info["org_id"]        -> tenant
    session.info["crm.change_seq"]-> monotonic per-object ordering key
    session.info["request_id"]    -> trace id

Idempotency lives on ``(org_id, object_type, object_id, operation_id)``: one
external operation writes at most one row. A re-delivered event hits the unique
constraint and returns ``None`` -- the caller keeps its 200 response but the
trail does not grow.
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from .config import MAX_INT64
from .errors import ApiError
from .fields import TRACKED_FIELDS, diff, to_utc_z
from .models import Contract, CrmChangeLog

UTC = timezone.utc
MAX_CURSOR_LENGTH = 256


@dataclass(frozen=True)
class Actor:
    type: str
    id: str


def _actor_parts(actor: Any) -> tuple[str, str]:
    if isinstance(actor, Actor):
        return actor.type, actor.id
    if isinstance(actor, dict):
        return (
            str(actor.get("type") or actor.get("actor_type") or "system"),
            str(actor.get("id") or actor.get("actor_id") or "unknown"),
        )
    if isinstance(actor, str) and actor:
        return "user", actor
    return "system", "unknown"


def _next_fallback_seq(
    session: Session, org_id: uuid.UUID, object_type: str, object_id: uuid.UUID
) -> int:
    current = session.execute(
        select(func.coalesce(func.max(CrmChangeLog.seq), 0)).where(
            CrmChangeLog.org_id == org_id,
            CrmChangeLog.object_type == object_type,
            CrmChangeLog.object_id == object_id,
        )
    ).scalar_one()
    return int(current) + 1


def _allocate_seq(
    session: Session,
    org_id: uuid.UUID,
    object_type: str,
    object_id: uuid.UUID,
) -> int:
    """Claim the next per-object ``seq`` atomically.

    The counter lives on the object row (``crm_contract.log_seq``) and is bumped
    with ``UPDATE ... SET log_seq = log_seq + 1`` inside the write transaction.
    The database therefore serialises the read-modify-write: a second writer
    blocks on the row/write lock and then sees the committed value, so two
    concurrent requests can never claim the same ``seq``.

    Reading the counter first and inserting the trail row later -- the previous
    behaviour -- let two concurrent PATCHes both read ``log_seq = 1`` and both
    write ``seq = 2`` on SQLite (which serialises *commits*, not read-modify-
    write cycles). Duplicate ``seq`` silently drops rows from the keyset
    pagination, so the counter must be bumped by the database itself.

    Objects without a counter row fall back to ``max(seq) + 1``; callers that
    own a counter (``record_change_for``) always take the atomic path.
    """
    if object_type == "contract":
        table = Contract.__table__
        session.execute(
            update(table)
            .where(table.c.id == object_id, table.c.org_id == org_id)
            .values(log_seq=table.c.log_seq + 1)
        )
        value = session.execute(
            select(table.c.log_seq).where(
                table.c.id == object_id, table.c.org_id == org_id
            )
        ).scalar_one_or_none()
        if value is not None:
            return int(value)
    return _next_fallback_seq(session, org_id, object_type, object_id)


def record_change(
    session: Session,
    object_type: str,
    object_id: uuid.UUID,
    action: str,
    before: dict[str, Any],
    after: dict[str, Any],
    actor: Any,
    reason: str | None = None,
    operation_id: str | None = None,
) -> CrmChangeLog | None:
    """Append one row to the shared change history.

    Returns the appended row, or ``None`` when ``operation_id`` was already
    recorded (idempotent re-delivery).
    """
    org_id = session.info.get("org_id")
    if org_id is None:
        raise RuntimeError("record_change requires session.info['org_id'] (data scope)")

    actor_type, actor_id = _actor_parts(actor)
    changes = diff(before, after)

    if operation_id is not None:
        existing = session.execute(
            select(CrmChangeLog.id).where(
                CrmChangeLog.org_id == org_id,
                CrmChangeLog.object_type == object_type,
                CrmChangeLog.object_id == object_id,
                CrmChangeLog.operation_id == operation_id,
            )
        ).first()
        if existing is not None:
            return None

    # The savepoint covers the seq allocation as well: if two callers race on the
    # same operation_id the loser's counter bump is rolled back with its row, so
    # a deduplicated delivery never leaves a hole in the sequence.
    savepoint = session.begin_nested()
    try:
        seq = session.info.pop("crm.change_seq", None)
        if seq is None:
            seq = _allocate_seq(session, org_id, object_type, object_id)

        row = CrmChangeLog(
            id=uuid.uuid4(),
            org_id=org_id,
            object_type=object_type,
            object_id=object_id,
            action=action,
            actor_type=actor_type,
            actor_id=actor_id,
            before=before,
            after=after,
            changes=changes,
            reason=reason,
            operation_id=operation_id,
            request_id=session.info.get("request_id"),
            seq=int(seq),
            created_at=datetime.now(UTC),
        )
        session.add(row)
        session.flush()
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        try:
            session.expunge(row)
        except Exception:  # pragma: no cover - already detached
            pass
        return None

    return row


def record_change_for(
    session: Session,
    contract: Any,
    action: str,
    before: dict[str, Any],
    after: dict[str, Any],
    actor: Any,
    reason: str | None = None,
    operation_id: str | None = None,
) -> CrmChangeLog | None:
    """``record_change`` bound to a contract row (allocates its ``seq`` in SQL)."""
    row = record_change(
        session,
        object_type="contract",
        object_id=contract.id,
        action=action,
        before=before,
        after=after,
        actor=actor,
        reason=reason,
        operation_id=operation_id,
    )
    _sync_counter(session, contract, row)
    return row


def _sync_counter(
    session: Session,
    contract: Any,
    row: CrmChangeLog | None,
) -> None:
    """Keep the in-memory counter equal to the column the database bumped.

    ``set_committed_value`` updates the attribute without marking it dirty, so a
    later flush of the (stale) instance can never write an older ``log_seq``
    back over the atomically incremented one.
    """
    if row is not None:
        set_committed_value(contract, "log_seq", int(row.seq))
        return
    current = session.execute(
        select(Contract.log_seq).where(
            Contract.id == contract.id, Contract.org_id == contract.org_id
        )
    ).scalar_one_or_none()
    if current is not None:
        set_committed_value(contract, "log_seq", int(current))


def log_to_dict(row: CrmChangeLog) -> dict[str, Any]:
    changes = row.changes or {}
    return {
        "id": str(row.id),
        "seq": int(row.seq or 0),
        "object_type": row.object_type,
        "object_id": str(row.object_id),
        "action": row.action,
        "actor": {"type": row.actor_type, "id": row.actor_id},
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "reason": row.reason,
        "operation_id": row.operation_id,
        "changes": changes,
        "changed_fields": sorted(changes.keys()),
        "before": row.before or {},
        "after": row.after or {},
        "created_at": to_utc_z(row.created_at),
        "request_id": row.request_id,
    }


def encode_cursor(seq: int) -> str:
    payload = json.dumps({"s": int(seq)}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(raw: str) -> int:
    if len(raw) > MAX_CURSOR_LENGTH:
        raise ApiError(400, "invalid_cursor", "cursor is too long")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw):
        raise ApiError(400, "invalid_cursor", "cursor must not contain control characters")
    padded = raw + "=" * (-len(raw) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (binascii.Error, ValueError, UnicodeDecodeError, TypeError) as exc:
        raise ApiError(400, "invalid_cursor", "cursor is not a valid page token") from exc
    if not isinstance(payload, dict):
        raise ApiError(400, "invalid_cursor", "cursor is not a valid page token")
    seq = payload.get("s")
    if (
        not isinstance(seq, int)
        or isinstance(seq, bool)
        or seq < 0
        or seq > MAX_INT64
    ):
        # The upper bound matters for more than tidiness: a JSON integer beyond
        # BIGINT would be accepted by ``json`` and then blow up when SQLAlchemy
        # binds it to the ``seq`` column (OverflowError from sqlite3/psycopg),
        # i.e. a client-controlled cursor could turn into a 500.
        raise ApiError(400, "invalid_cursor", "cursor is not a valid page token")
    return seq


def fetch_history(
    session: Session,
    org_id: uuid.UUID,
    contract_id: uuid.UUID,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    """Cursor paginated trail, newest first (keyset on the per-object seq)."""
    limit = 20 if limit is None else int(limit)
    limit = max(1, min(100, limit))

    stmt = select(CrmChangeLog).where(
        CrmChangeLog.org_id == org_id,
        CrmChangeLog.object_type == "contract",
        CrmChangeLog.object_id == contract_id,
    )
    if cursor:
        stmt = stmt.where(CrmChangeLog.seq < decode_cursor(cursor))
    stmt = stmt.order_by(CrmChangeLog.seq.desc()).limit(limit + 1)

    rows = list(session.execute(stmt).scalars().all())
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = encode_cursor(rows[-1].seq) if has_more and rows else None

    return {
        "items": [log_to_dict(row) for row in rows],
        "next_cursor": next_cursor,
        "has_more": has_more,
        "limit": limit,
        "tracked_fields": list(TRACKED_FIELDS),
    }
