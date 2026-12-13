"""History endpoint: cursor pagination contract (limit default 20 / max 100)."""

from __future__ import annotations

import base64
import json

from .conftest import READ, WRITE


def test_cursor_pagination_walks_the_whole_trail(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    # 1 create + 7 updates = 8 trail rows
    for index in range(1, 8):
        response = client.patch(
            f"/api/crm/contracts/{cid}",
            json={"amount_fen": 1000 + index, "file_key": f"vault/p{index}.pdf"},
            headers=h(WRITE),
        )
        assert response.status_code == 200, response.text

    seen: list[int] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, object] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        response = client.get(
            f"/api/crm/contracts/{cid}/history", params=params, headers=h(READ)
        )
        assert response.status_code == 200, response.text
        page = response.json()
        pages += 1
        assert page["limit"] == 3
        assert len(page["items"]) <= 3
        seen.extend(row["seq"] for row in page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"]
        cursor = page["next_cursor"]
        assert pages < 10, "pagination did not terminate"

    assert pages == 3, pages
    assert len(seen) == 8
    assert len(set(seen)) == 8
    assert seen == sorted(seen, reverse=True)  # newest first, no repeats, no gaps


def test_limit_default_and_clamping(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    default_page = client.get(
        f"/api/crm/contracts/{cid}/history", headers=h(READ)
    ).json()
    assert default_page["limit"] == 20

    clamped = client.get(
        f"/api/crm/contracts/{cid}/history", params={"limit": 5_000}, headers=h(READ)
    ).json()
    assert clamped["limit"] == 100

    floored = client.get(
        f"/api/crm/contracts/{cid}/history", params={"limit": 0}, headers=h(READ)
    ).json()
    assert floored["limit"] == 1

    negative = client.get(
        f"/api/crm/contracts/{cid}/history", params={"limit": -7}, headers=h(READ)
    ).json()
    assert negative["limit"] == 1


def test_bad_cursor_is_a_json_400(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    for cursor in ("~~~", "not-base64!!", "e30", "eyJzIjogLTV9"):
        response = client.get(
            f"/api/crm/contracts/{cid}/history",
            params={"cursor": cursor},
            headers=h(READ),
        )
        assert response.status_code == 400, (cursor, response.text)
        payload = response.json()
        assert payload["error"]["code"] == "invalid_cursor"
        assert payload["request_id"] == response.headers["X-Request-Id"]


def test_cursor_seq_beyond_bigint_is_a_json_400(client, h, make_contract) -> None:
    """A cursor is client-controlled; its ``s`` must not reach the SQL bind.

    ``base64('{"s": 10**40}')`` decodes to a valid Python int and used to be
    passed straight into ``WHERE seq < :s``; sqlite3 then raised OverflowError and
    the request ended as a 500. Any sequence outside ``[0, BIGINT]`` is a 400.
    """
    cid = make_contract()["id"]
    for seq in (9_223_372_036_854_775_808, 10**40):
        raw = base64.urlsafe_b64encode(json.dumps({"s": seq}).encode()).decode().rstrip("=")
        assert len(raw) <= 256, "the length guard must not be what rejects it"
        response = client.get(
            f"/api/crm/contracts/{cid}/history",
            params={"cursor": raw},
            headers=h(READ),
        )
        assert response.status_code == 400, (seq, response.text)
        assert response.json()["error"]["code"] == "invalid_cursor"


def test_non_numeric_limit_is_a_json_422(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    response = client.get(
        f"/api/crm/contracts/{cid}/history", params={"limit": "abc"}, headers=h(READ)
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_history_requires_read_permission_and_scope(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    denied = client.get(f"/api/crm/contracts/{cid}/history", headers=h(WRITE))
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "permission_denied"

    anonymous = client.get(f"/api/crm/contracts/{cid}/history")
    assert anonymous.status_code == 403
    assert anonymous.json()["error"]["code"] == "data_scope_missing"

    unknown = client.get(
        "/api/crm/contracts/00000000-0000-0000-0000-000000000000/history",
        headers=h(READ),
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "contract_not_found"


def test_history_rows_expose_the_full_audit_answer(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    page = client.get(f"/api/crm/contracts/{cid}/history", headers=h(READ)).json()
    row = page["items"][0]
    # who / when / from-what-to-what / which external trigger
    for key in (
        "actor_type",
        "actor_id",
        "created_at",
        "changes",
        "before",
        "after",
        "operation_id",
        "reason",
        "seq",
        "action",
    ):
        assert key in row, key
    assert row["action"] == "create"
    assert row["actor_id"] == "u-tester-001"
    assert row["changes"]["amount_fen"] == {"before": None, "after": 1_280_000}
    assert row["created_at"].endswith("Z")
