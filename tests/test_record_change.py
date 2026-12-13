"""The ``record_change`` stub contract shared with the change-history ticket.

Signature (unchanged from the interface agreed with that ticket)::

    record_change(session, object_type, object_id, action, before, after,
                  actor, reason=None, operation_id=None)

These tests pin the behaviour callers may rely on: field diffing limited to the
registry, idempotency on ``operation_id``, a session that stays usable after a
duplicate, and the ``seq`` fallback when no per-object counter is supplied.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.db import get_session_factory
from app.history import Actor, record_change
from app.models import CrmChangeLog


@pytest.fixture()
def scoped_session():
    session = get_session_factory()()
    session.info["org_id"] = uuid.uuid4()
    session.info["request_id"] = "req-unit"
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def test_record_change_diffs_only_tracked_fields(scoped_session) -> None:
    object_id = uuid.uuid4()
    actor = Actor("service", "esign-gateway")
    before = {
        "esign_status": "none",
        "esign_flow_id": None,
        "not_a_tracked_field": "x",
    }
    after = {
        "esign_status": "sent",
        "esign_flow_id": "FLOW-1",
        "not_a_tracked_field": "y",
    }
    row = record_change(
        scoped_session,
        "contract",
        object_id,
        "event",
        before,
        after,
        actor,
        reason="to_status=sent;flow_id=FLOW-1",
        operation_id="op-diff-1",
    )
    assert row is not None
    assert row.actor_type == "service"
    assert row.actor_id == "esign-gateway"
    assert set(row.changes) == {"esign_status", "esign_flow_id"}
    assert row.changes["esign_status"] == {"before": "none", "after": "sent"}
    assert row.seq == 1
    assert row.request_id == "req-unit"


def test_record_change_is_idempotent_on_operation_id(scoped_session) -> None:
    object_id = uuid.uuid4()
    actor = Actor("service", "esign-gateway")
    snapshot = {"esign_status": "signed"}

    first = record_change(
        scoped_session,
        "contract",
        object_id,
        "event",
        snapshot,
        snapshot,
        actor,
        reason="esign_ignored",
        operation_id="op-dup",
    )
    duplicate = record_change(
        scoped_session,
        "contract",
        object_id,
        "event",
        snapshot,
        snapshot,
        actor,
        reason="esign_ignored",
        operation_id="op-dup",
    )
    assert first is not None
    assert duplicate is None

    # the session (and its savepoint) is still usable afterwards
    third = record_change(
        scoped_session,
        "contract",
        object_id,
        "event",
        snapshot,
        {"esign_status": "none"},
        actor,
        reason="to_status=none;flow_id=F2",
        operation_id="op-after-dup",
    )
    assert third is not None
    assert third.seq == 2  # fallback counter keeps increasing

    scoped_session.commit()
    rows = list(
        scoped_session.execute(
            select(CrmChangeLog)
            .where(CrmChangeLog.object_id == object_id)
            .order_by(CrmChangeLog.seq.asc())
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert rows[0].changes == {}  # identical snapshots -> no delta
    assert rows[0].reason == "esign_ignored"


def test_record_change_requires_a_data_scope() -> None:
    session = get_session_factory()()
    try:
        with pytest.raises(RuntimeError):
            record_change(
                session,
                "contract",
                uuid.uuid4(),
                "update",
                {},
                {},
                Actor("user", "u-1"),
            )
    finally:
        session.close()
