"""Sequence allocation for the per-object trail key.

``seq`` is the keyset pagination key of ``/history``, so it must be unique per
object even when two writers append concurrently. The counter lives on the
object row and is bumped by the database itself; reading it into Python first
and inserting the trail row later lets two requests claim the same value on
SQLite (which serialises commits, not read-modify-write cycles) and silently
drops rows from the pagination.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.db import get_session_factory
from app.fields import snapshot
from app.history import Actor, record_change_for
from app.models import Contract, CrmChangeLog

UTC = timezone.utc


def _new_contract(session, org: uuid.UUID, number: str) -> Contract:
    now = datetime.now(UTC)
    contract = Contract(
        id=uuid.uuid4(),
        org_id=org,
        contract_no=number,
        amount_fen=0,
        status="draft",
        esign_status="none",
        log_seq=0,
        created_at=now,
        created_by="u-seq",
        updated_at=now,
    )
    session.add(contract)
    session.flush()
    return contract


def test_a_stale_instance_cannot_claim_an_already_used_seq(migrated_database) -> None:
    """Two writers that both loaded ``log_seq = 1`` must still get 3 and 4.

    The first writer keeps its stale in-memory counter while the second appends
    two rows; its next append has to take the value from the database, not from
    the object it read earlier.
    """
    factory = get_session_factory()
    org = uuid.uuid4()

    writer = factory()
    writer.info["org_id"] = org
    try:
        contract = _new_contract(writer, org, f"HT-SEQ-{uuid.uuid4().hex[:8]}")
        first = record_change_for(
            writer, contract, "create", {}, snapshot(contract), Actor("user", "u-1")
        )
        writer.commit()
        assert first is not None and first.seq == 1
        assert contract.log_seq == 1

        # a second writer advances the same contract's trail twice
        other = factory()
        other.info["org_id"] = org
        try:
            loaded = other.get(Contract, contract.id)
            for _ in range(2):
                record_change_for(
                    other,
                    loaded,
                    "update",
                    snapshot(loaded),
                    snapshot(loaded),
                    Actor("user", "u-2"),
                )
            other.commit()
        finally:
            other.close()

        # the first writer still holds log_seq == 1 in memory
        assert contract.log_seq == 1
        stale_row = record_change_for(
            writer,
            contract,
            "update",
            snapshot(contract),
            snapshot(contract),
            Actor("user", "u-1"),
        )
        writer.commit()

        assert stale_row is not None
        assert stale_row.seq == 4, "seq must come from the database counter"
        assert contract.log_seq == 4

        rows = list(
            writer.execute(
                select(CrmChangeLog)
                .where(
                    CrmChangeLog.org_id == org,
                    CrmChangeLog.object_id == contract.id,
                )
                .order_by(CrmChangeLog.seq.asc())
            ).scalars()
        )
        seqs = [row.seq for row in rows]
        assert seqs == [1, 2, 3, 4], seqs
        assert len(set(seqs)) == len(seqs)
    finally:
        writer.close()
