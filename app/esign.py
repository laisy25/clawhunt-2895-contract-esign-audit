"""E-sign callback processing.

Who / when / from-what-to-what / triggered-by-which-external-event is written
into the shared trail for *every* event the platform delivers:

* applied  -> ``action="event"``, ``actor_type="service"``,
  ``reason="to_status=<status>;flow_id=<flow_id>"``,
  ``operation_id="esign:<event_id>:applied"``, ``changes`` = the real delta.
* ignored  -> ``action="event"``, ``actor_type="service"``,
  ``reason="esign_ignored"``, ``changes={}``,
  ``operation_id="esign:<event_id>:ignored"``.

Idempotency: the dedupe key is the external ``event_id`` (plus the outcome).
Each event therefore yields at most two rows -- one "applied" and one
"ignored" -- no matter how many times the platform re-delivers it, so the trail
is safe for reconciliation and cannot grow without bound.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .deps import Scope
from .errors import ApiError
from .fields import snapshot
from .history import Actor, record_change_for
from .models import Contract, CrmChangeLog
from .schemas import EsignEventIn
from .service import OBJECT_TYPE, service_actor, touch

ESIGN_RANK: dict[str, int] = {
    "none": 0,
    "draft": 0,
    "sent": 1,
    "viewed": 2,
    "signed": 3,
    "rejected": 3,
    "expired": 3,
    "canceled": 3,
}
TERMINAL = frozenset({"signed", "rejected", "expired", "canceled"})


def _rank(status: str | None) -> int:
    return ESIGN_RANK.get(status or "none", 0)


def _operation_id(event_id: str, outcome: str) -> str:
    return f"esign:{event_id}:{outcome}"


def _already_recorded(
    session: Session, org_id, contract_id, event_id: str
) -> str | None:
    """Return the recorded outcome for this external event, if any."""
    keys = (_operation_id(event_id, "applied"), _operation_id(event_id, "ignored"))
    row = session.execute(
        select(CrmChangeLog.operation_id).where(
            CrmChangeLog.org_id == org_id,
            CrmChangeLog.object_type == OBJECT_TYPE,
            CrmChangeLog.object_id == contract_id,
            CrmChangeLog.operation_id.in_(keys),
        )
    ).first()
    if row is None:
        return None
    operation_id = row[0] or ""
    return operation_id.rsplit(":", 1)[-1]


def decide(contract: Contract, payload: EsignEventIn, recorded: str | None) -> str | None:
    """Return ``None`` to apply the event, else the reason it is ignored."""
    if recorded is not None:
        return "duplicate_delivery"
    if (
        payload.seq is not None
        and contract.esign_last_seq is not None
        and payload.seq <= int(contract.esign_last_seq)
    ):
        return "out_of_order_seq"
    current_rank = _rank(contract.esign_status)
    incoming_rank = _rank(payload.to_status)
    if incoming_rank < current_rank:
        return "out_of_order_status"
    if incoming_rank == current_rank:
        # Same step again (or a second terminal state): no state transition.
        return "noop"
    return None


def apply_event(
    session: Session,
    scope: Scope,
    contract: Contract,
    payload: EsignEventIn,
    service_actor_id: str,
) -> dict[str, Any]:
    actor: Actor = service_actor(scope, service_actor_id)
    recorded = _already_recorded(session, contract.org_id, contract.id, payload.event_id)
    ignored_reason = decide(contract, payload, recorded)

    if ignored_reason is None:
        before = snapshot(contract)
        contract.esign_status = payload.to_status
        contract.esign_flow_id = payload.flow_id
        if payload.seq is not None:
            contract.esign_last_seq = int(payload.seq)
        if payload.file_key:
            contract.file_key = payload.file_key
        if payload.sign_date is not None:
            contract.sign_date = payload.sign_date
        touch(contract)
        after = snapshot(contract)
        row = record_change_for(
            session,
            contract,
            action="event",
            before=before,
            after=after,
            actor=actor,
            reason=f"to_status={payload.to_status};flow_id={payload.flow_id}",
            operation_id=_operation_id(payload.event_id, "applied"),
        )
        outcome = {
            "applied": True,
            "ignored_reason": None,
            "deduplicated": row is None,
        }
    else:
        current = snapshot(contract)
        row = record_change_for(
            session,
            contract,
            action="event",
            before=current,
            after=current,  # identical snapshots -> changes == {}
            actor=actor,
            reason="esign_ignored",
            operation_id=_operation_id(payload.event_id, "ignored"),
        )
        outcome = {
            "applied": False,
            "ignored_reason": ignored_reason,
            "deduplicated": row is None,
        }

    return {
        "contract_id": str(contract.id),
        "event_id": payload.event_id,
        "flow_id": payload.flow_id,
        "to_status": payload.to_status,
        "applied": outcome["applied"],
        "ignored_reason": outcome["ignored_reason"],
        "deduplicated": outcome["deduplicated"],
        "recorded": row is not None,
        "history_id": str(row.id) if row is not None else None,
        "esign_status": contract.esign_status,
        "esign_flow_id": contract.esign_flow_id,
        "esign_last_seq": (
            int(contract.esign_last_seq)
            if contract.esign_last_seq is not None
            else None
        ),
    }


__all__ = [
    "ESIGN_RANK",
    "TERMINAL",
    "apply_event",
    "decide",
    "record_change_for",
    "select",
    "ApiError",
]
