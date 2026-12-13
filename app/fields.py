"""Tracked-field registry for ``contract`` in the shared change history.

This module is the single source of truth for *what* is audited. Both the
change-log writer and the ``/history`` response use it, so adding a field is a
one-line change and cannot silently fall out of the trail.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any

UTC = timezone.utc

# Fields registered for tracking on the ``contract`` object type.
TRACKED_FIELDS: tuple[str, ...] = (
    "contract_no",
    "amount_fen",
    "party_a_name",
    "party_a_uscc",
    "party_b_name",
    "party_b_uscc",
    "sign_date",
    "start_date",
    "end_date",
    "status",
    "esign_status",
    "esign_flow_id",
    "file_key",
    "terminated_at",
    "terminate_reason",
)

DATE_FIELDS = frozenset({"sign_date", "start_date", "end_date"})
DATETIME_FIELDS = frozenset({"terminated_at"})
INTEGER_FIELDS = frozenset({"amount_fen"})


def to_utc_z(value: Any) -> Any:
    """Serialize timestamps as UTC with a trailing ``Z`` (never naive, never +08:00)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:  # SQLite drops tzinfo; treat stored value as UTC
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def snapshot(contract: Any) -> dict[str, Any]:
    """JSON-safe snapshot of every tracked field of a contract."""
    return {name: to_utc_z(getattr(contract, name, None)) for name in TRACKED_FIELDS}


def diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Field-level delta restricted to the registry; unchanged fields are omitted."""
    changes: dict[str, dict[str, Any]] = {}
    for name in TRACKED_FIELDS:
        old = before.get(name)
        new = after.get(name)
        if old != new:
            changes[name] = {"before": old, "after": new}
    return changes


def tracked_fields_doc() -> list[dict[str, str]]:
    """Human/machine readable registry (exposed at /api/crm/meta/tracked-fields)."""
    doc: list[dict[str, str]] = []
    for name in TRACKED_FIELDS:
        if name in DATE_FIELDS:
            kind = "date"
        elif name in DATETIME_FIELDS:
            kind = "datetime_utc"
        elif name in INTEGER_FIELDS:
            kind = "integer"
        else:
            kind = "string"
        doc.append(
            {
                "field": name,
                "type": kind,
                "object_type": "contract",
                "versioned": "true" if name == "file_key" else "false",
            }
        )
    return doc
