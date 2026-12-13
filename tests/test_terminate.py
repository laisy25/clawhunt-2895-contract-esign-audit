"""Acceptance 3 -- terminating a contract leaves status + terminate_reason in the trail."""

from __future__ import annotations

import threading

from .conftest import READ, WRITE


def test_terminate_writes_status_and_reason_changes(client, h, make_contract, history) -> None:
    contract = make_contract(status="active")
    cid = contract["id"]

    response = client.post(
        f"/api/crm/contracts/{cid}/terminate",
        json={"terminate_reason": "会员企业提前退租，双方协商一致解除", "terminated_at": "2026-06-30T10:00:00"},
        headers=h(WRITE),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "terminated"
    assert body["terminate_reason"] == "会员企业提前退租，双方协商一致解除"
    assert body["terminated_at"] == "2026-06-30T10:00:00.000000Z"  # naive input = UTC

    page = history(cid)
    terminate_rows = [row for row in page["items"] if row["action"] == "terminate"]
    assert len(terminate_rows) == 1
    row = terminate_rows[0]
    assert row["actor_type"] == "user"
    assert row["actor_id"] == "u-tester-001"
    assert row["reason"] == "会员企业提前退租，双方协商一致解除"
    assert row["created_at"].endswith("Z")

    changes = row["changes"]
    assert changes["status"] == {"before": "active", "after": "terminated"}
    assert changes["terminate_reason"] == {
        "before": None,
        "after": "会员企业提前退租，双方协商一致解除",
    }
    assert changes["terminated_at"] == {
        "before": None,
        "after": "2026-06-30T10:00:00.000000Z",
    }
    assert row["before"]["status"] == "active"
    assert row["after"]["status"] == "terminated"
    assert {"status", "terminate_reason", "terminated_at"} <= set(row["changed_fields"])

    # the newest history row is the termination (newest first)
    assert page["items"][0]["action"] == "terminate"


def test_terminate_is_idempotent_by_conflict(client, h, make_contract) -> None:
    cid = make_contract(status="active")["id"]
    assert (
        client.post(
            f"/api/crm/contracts/{cid}/terminate",
            json={"terminate_reason": "第一次终止"},
            headers=h(WRITE),
        ).status_code
        == 200
    )
    second = client.post(
        f"/api/crm/contracts/{cid}/terminate",
        json={"terminate_reason": "第二次终止"},
        headers=h(WRITE),
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "already_terminated"


def test_concurrent_terminate_records_exactly_one_transition(
    client, h, make_contract, history
) -> None:
    """Eight simultaneous terminates must not append eight terminate rows.

    The endpoint used to read ``status``, branch, and write; on SQLite (no
    ``SELECT ... FOR UPDATE``) all eight callers passed the check and each wrote
    a terminate row with its own reason, even though only one of them was the
    real transition. The check-and-set is now one conditional UPDATE.
    """
    # warm the request threadpool so the barrier's requests really overlap
    assert client.get("/healthz").status_code == 200

    for round_index in range(3):
        cid = make_contract(status="active")["id"]
        barrier = threading.Barrier(8)
        statuses: list[int] = []
        lock = threading.Lock()

        def worker(index: int, cid: str = cid, barrier=barrier) -> None:
            barrier.wait()
            response = client.post(
                f"/api/crm/contracts/{cid}/terminate",
                json={"terminate_reason": f"并发终止-{index}"},
                headers=h(WRITE),
            )
            with lock:
                statuses.append(response.status_code)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(statuses) == [200] + [409] * 7, (round_index, statuses)
        rows = [row for row in history(cid)["items"] if row["action"] == "terminate"]
        assert len(rows) == 1, (round_index, rows)
        assert rows[0]["reason"].startswith("并发终止-")


def test_terminated_contract_is_immutable(client, h, make_contract) -> None:
    cid = make_contract(status="active")["id"]
    client.post(
        f"/api/crm/contracts/{cid}/terminate",
        json={"terminate_reason": "结算完成"},
        headers=h(WRITE),
    )
    patch = client.patch(
        f"/api/crm/contracts/{cid}", json={"amount_fen": 1}, headers=h(WRITE)
    )
    assert patch.status_code == 409
    assert patch.json()["error"]["code"] == "contract_terminated"


def test_terminate_requires_write_permission(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    denied = client.post(
        f"/api/crm/contracts/{cid}/terminate",
        json={"terminate_reason": "x"},
        headers=h(READ),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "permission_denied"


def test_timestamps_are_utc_with_z(client, h, make_contract) -> None:
    contract = make_contract()
    for key in ("created_at", "updated_at"):
        assert contract[key].endswith("Z"), contract[key]
    detail = client.get(f"/api/crm/contracts/{contract['id']}", headers=h(READ)).json()
    assert detail["created_at"].endswith("Z")
    assert detail["updated_at"].endswith("Z")
    assert "+" not in detail["created_at"]
