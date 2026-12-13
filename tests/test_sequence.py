"""Sequence allocation for the per-object trail key.

``seq`` is the keyset pagination key of ``/history``, so it must be unique per
object even when two writers append concurrently. The counter lives on the
object row and is bumped by the database itself; reading it into Python first
and inserting the trail row later lets two requests claim the same value on
SQLite (which serialises commits, not read-modify-write cycles) and silently
drops rows from the pagination.
"""

from __future__ import annotations

import threading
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


def test_concurrent_patches_keep_the_trail_linear(
    client, h, make_contract, history
) -> None:
    """Eight simultaneous PATCHes must read the previous commit, not a stale row.

    Unique ``seq`` is not enough for an audit trail: if two writers both read
    ``amount_fen=1000``, both rows say ``before=1000`` and the recorded history no
    longer explains how the value got from one state to the next. PostgreSQL
    serialises the writers with ``SELECT ... FOR UPDATE``; SQLite has no row lock,
    so the endpoint takes the database write lock first
    (``lock_contract_for_write``) and the ``before``/``after`` pairs then form a
    single chain. This test fails on every run before that lock was added.
    """
    client.get("/healthz")  # warm the request threadpool

    for round_index in range(3):
        cid = make_contract(amount_fen=1000)["id"]
        barrier = threading.Barrier(8)
        statuses: list[int] = []
        lock = threading.Lock()

        def worker(index: int, cid: str = cid, barrier=barrier) -> None:
            barrier.wait()
            response = client.patch(
                f"/api/crm/contracts/{cid}",
                json={"amount_fen": 5000 + index},
                headers=h("crm.contract.write"),
            )
            with lock:
                statuses.append(response.status_code)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(statuses) == [200] * 8, (round_index, statuses)
        rows = [row for row in history(cid)["items"] if row["action"] == "update"]
        rows.sort(key=lambda row: row["seq"])
        assert len(rows) == 8, (round_index, len(rows))
        assert [row["seq"] for row in rows] == list(range(2, 10)), round_index
        chain = [
            (row["before"]["amount_fen"], row["after"]["amount_fen"]) for row in rows
        ]
        assert chain[0][0] == 1000, (round_index, chain)
        assert all(chain[i][0] == chain[i - 1][1] for i in range(1, len(chain))), (
            round_index,
            chain,
        )
        detail = client.get(
            f"/api/crm/contracts/{cid}", headers=h("crm.contract.read")
        ).json()
        assert detail["amount_fen"] == chain[-1][1], round_index
        assert detail["rev"] == 9, (round_index, detail["rev"])
