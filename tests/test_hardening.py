"""Hardening: no input may produce a 500, and every failure uses the JSON envelope.

Covers the recurring review findings: null / oversized / NUL-bearing input,
BIGINT overflow, over-long headers, ``date.min`` / ``date.max`` on both ends of a
window, missing data scope, and 404/405 envelope handling.
"""

from __future__ import annotations

import uuid

import pytest

from .conftest import READ, WRITE


def _json_headers(h, *permissions: str) -> dict[str, str]:
    return {**h(*(permissions or (WRITE,))), "Content-Type": "application/json"}


def _assert_envelope(response, expected_status: int | tuple[int, ...]) -> dict:
    if isinstance(expected_status, tuple):
        assert response.status_code in expected_status, response.text
    else:
        assert response.status_code == expected_status, response.text
    assert response.status_code < 500, response.text
    payload = response.json()
    assert isinstance(payload.get("error"), dict), payload
    assert isinstance(payload["error"].get("code"), str), payload
    assert "request_id" in payload, payload
    return payload


@pytest.mark.parametrize(
    "body",
    [
        b"null",
        b"[]",
        b'"hello"',
        b"123",
        b"{",
        b"",
        b"{\"contract_no\": null}",
        b"{\"contract_no\": 123}",
        b"{\"contract_no\": \"\"}",
        b"{\"contract_no\": \"X\", \"amount_fen\": 1.5}",
        b"{\"contract_no\": \"X\", \"amount_fen\": \"abc\"}",
        b"{\"contract_no\": \"X\", \"amount_fen\": -1}",
        b"{\"contract_no\": \"X\", \"amount_fen\": 9223372036854775808}",
        b"{\"contract_no\": \"X\", \"amount_fen\": 999999999999999999999999999}",
        b"{\"contract_no\": \"X\", \"unknown_field\": 1}",
        b"{\"contract_no\": \"X\", \"site_id\": \"not-a-uuid\"}",
        b"{\"contract_no\": \"X\", \"start_date\": \"2026-13-40\"}",
        b"{\"contract_no\": \"X\", \"start_date\": \"0000-12-31\"}",
        b"{\"contract_no\": \"X\", \"status\": \"nope\"}",
        b"{\"contract_no\": \"X\", \"party_a_name\": \"a\\u0000b\"}",
        b"{\"contract_no\": \"X\", \"file_key\": \"k\\u0000ey\"}",
        b"{\"contract_no\": \"X\", \"esign_flow_id\": \"f\\u0001low\"}",
    ],
)
def test_create_rejects_bad_payloads_without_500(client, h, body) -> None:
    response = client.post(
        "/api/crm/contracts", content=body, headers=_json_headers(h)
    )
    _assert_envelope(response, (400, 422))


def test_amount_fen_boundaries(client, h, make_contract) -> None:
    max_i64 = 9_223_372_036_854_775_807
    body = {"contract_no": f"HT-{uuid.uuid4().hex[:8]}", "amount_fen": max_i64}
    ok = client.post("/api/crm/contracts", json=body, headers=h(WRITE))
    assert ok.status_code == 201, ok.text
    assert ok.json()["amount_fen"] == max_i64

    over = {"contract_no": f"HT-{uuid.uuid4().hex[:8]}", "amount_fen": max_i64 + 1}
    rejected = client.post("/api/crm/contracts", json=over, headers=h(WRITE))
    _assert_envelope(rejected, 422)


def test_over_long_header_is_rejected(client, h) -> None:
    headers = {
        "X-Org-Id": "a" * 8_000,
        "X-Actor-Id": "tester",
        "X-Actor-Permissions": WRITE,
    }
    response = client.post(
        "/api/crm/contracts", json={"contract_no": "H-1"}, headers=headers
    )
    payload = _assert_envelope(response, (400, 403))
    assert payload["error"]["code"] in {"invalid_header", "invalid_data_scope"}


def test_missing_or_invalid_data_scope_fails_closed(client) -> None:
    missing = client.post("/api/crm/contracts", json={"contract_no": "H-2"})
    payload = _assert_envelope(missing, 403)
    assert payload["error"]["code"] == "data_scope_missing"

    blank = client.post(
        "/api/crm/contracts",
        json={"contract_no": "H-3"},
        headers={"X-Org-Id": "   ", "X-Actor-Permissions": WRITE},
    )
    assert _assert_envelope(blank, 403)["error"]["code"] == "data_scope_missing"

    garbled = client.post(
        "/api/crm/contracts",
        json={"contract_no": "H-4"},
        headers={"X-Org-Id": "not-a-uuid", "X-Actor-Permissions": WRITE},
    )
    assert _assert_envelope(garbled, 400)["error"]["code"] == "invalid_data_scope"


def test_null_bytes_in_query_parameters_are_rejected(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    response = client.get(
        f"/api/crm/contracts/{cid}/history",
        params={"cursor": "abc\u0000def"},
        headers=h(READ),
    )
    payload = _assert_envelope(response, (400, 422))
    assert payload["error"]["code"] in {"invalid_cursor", "validation_error"}

    wildcard = client.get(
        f"/api/crm/contracts/{cid}/history",
        params={"limit": "1\u0000"},
        headers=h(READ),
    )
    _assert_envelope(wildcard, (400, 422))

    # NUL inside the path segment must not reach the DB layer
    nul_path = client.get(
        "/api/crm/contracts/%00/history", headers=h(READ)
    )
    _assert_envelope(nul_path, (400, 404, 422))


def test_calendar_extremes_on_both_ends(client, h) -> None:
    extreme = {
        "contract_no": f"HT-{uuid.uuid4().hex[:8]}",
        "start_date": "0001-01-01",
        "end_date": "9999-12-31",
        "sign_date": "9999-12-31",
    }
    created = client.post("/api/crm/contracts", json=extreme, headers=h(WRITE))
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    assert created.json()["start_date"] == "0001-01-01"
    assert created.json()["end_date"] == "9999-12-31"

    # reversed window -> 422, never an overflow
    reversed_window = client.patch(
        f"/api/crm/contracts/{cid}",
        json={"start_date": "9999-12-31", "end_date": "0001-01-01"},
        headers=h(WRITE),
    )
    payload = _assert_envelope(reversed_window, 422)
    assert payload["error"]["code"] == "invalid_date_range"

    extreme_patch = client.patch(
        f"/api/crm/contracts/{cid}",
        json={"start_date": "0001-01-01", "end_date": "9999-12-31"},
        headers=h(WRITE),
    )
    assert extreme_patch.status_code == 200, extreme_patch.text

    # the trail still renders these extremes
    page = client.get(f"/api/crm/contracts/{cid}/history", headers=h(READ)).json()
    assert page["items"][0]["after"]["end_date"] == "9999-12-31"


def test_over_long_text_field_is_rejected(client, h) -> None:
    response = client.post(
        "/api/crm/contracts",
        json={"contract_no": "X" * 10_000},
        headers=h(WRITE),
    )
    _assert_envelope(response, 422)


@pytest.mark.parametrize(
    "field", ["contract_no", "amount_fen", "status", "esign_status"]
)
def test_patch_cannot_null_a_not_null_column(client, h, make_contract, field) -> None:
    """Explicit ``null`` for a NOT NULL column is a 422, never a 500.

    Omitting the key means "leave unchanged"; ``{"field": null}`` used to reach
    the database and blow up as an IntegrityError on commit.
    """
    contract = make_contract()
    cid = contract["id"]
    response = client.patch(
        f"/api/crm/contracts/{cid}", json={field: None}, headers=h(WRITE)
    )
    payload = _assert_envelope(response, 422)
    assert payload["error"]["code"] == "validation_error"
    detail = client.get(f"/api/crm/contracts/{cid}", headers=h(READ)).json()
    assert detail[field] == contract[field], "rejected PATCH must not mutate the row"


def test_patch_onto_a_duplicate_contract_no_is_a_clean_conflict(
    client, h, make_contract
) -> None:
    taken = make_contract()["contract_no"]
    target = make_contract()["id"]

    response = client.patch(
        f"/api/crm/contracts/{target}", json={"contract_no": taken}, headers=h(WRITE)
    )
    payload = _assert_envelope(response, 409)
    assert payload["error"]["code"] == "contract_no_conflict"

    detail = client.get(f"/api/crm/contracts/{target}", headers=h(READ)).json()
    assert detail["contract_no"] != taken
    rows = client.get(
        f"/api/crm/contracts/{target}/history", headers=h(READ)
    ).json()["items"]
    assert len(rows) == 1, "the rolled-back rename must not leave a trail row"


def test_error_envelope_always_stamps_the_request_id_header() -> None:
    """The 500 handler runs outside the request-id middleware, so it must set it."""
    from app.errors import envelope

    response = envelope(500, "internal_error", "boom", request_id="req-abc123")
    assert response.headers["X-Request-Id"] == "req-abc123"
    assert b'"request_id":"req-abc123"' in response.body


def test_exists_probe_is_scoped_and_does_not_leak_existence(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    found = client.get(f"/api/crm/contracts/{cid}/exists", headers=h(READ))
    assert found.status_code == 200 and found.json()["exists"] is True

    other_org = {
        "X-Org-Id": str(uuid.uuid4()),
        "X-Actor-Id": "intruder",
        "X-Actor-Permissions": "crm.contract.read",
    }
    hidden = client.get(f"/api/crm/contracts/{cid}/exists", headers=other_org)
    assert hidden.status_code == 200 and hidden.json()["exists"] is False

    denied = client.get(f"/api/crm/contracts/{cid}/exists")
    assert denied.status_code == 403


def test_wrong_content_type_is_a_json_422(client, h) -> None:
    response = client.post(
        "/api/crm/contracts",
        content=b"contract_no=HT-1",
        headers={**h(WRITE), "Content-Type": "text/plain"},
    )
    _assert_envelope(response, (415, 422))


def test_404_and_405_use_the_envelope(client, h) -> None:
    not_found = client.get(
        "/api/crm/definitely-not-a-route",
        headers=h(READ),
    )
    payload = _assert_envelope(not_found, 404)
    assert payload["error"]["code"] in {"not_found", "http_error"}

    method_not_allowed = client.get("/api/crm/contracts", headers=h(READ))
    payload = _assert_envelope(method_not_allowed, 405)
    assert payload["error"]["code"] == "method_not_allowed"
    assert "allow" in {key.lower() for key in method_not_allowed.headers}

    deleted_method = client.delete(
        f"/api/crm/contracts/{uuid.uuid4()}", headers=h(WRITE)
    )
    _assert_envelope(deleted_method, 405)


def test_esign_callback_bad_payloads(client, h) -> None:
    cid = str(uuid.uuid4())
    for body in (
        None,
        {},
        {"event_id": "E1"},
        {"event_id": "E1", "flow_id": "F1", "to_status": "F1"},
        {"event_id": "E1", "flow_id": "F1", "to_status": "sent", "seq": -1},
        {"event_id": "E1", "flow_id": "F1", "to_status": "sent", "seq": 10**30},
        {"event_id": "E" * 500, "flow_id": "F1", "to_status": "sent"},
        {"event_id": "E\u0000", "flow_id": "F1", "to_status": "sent"},
    ):
        response = client.post(
            f"/api/crm/contracts/{cid}/esign/events",
            json=body,
            headers=h("crm.contract.esign"),
        )
        _assert_envelope(response, (404, 422))


def test_unknown_contract_is_404_everywhere(client, h) -> None:
    cid = str(uuid.uuid4())
    for method, path, body in (
        ("get", f"/api/crm/contracts/{cid}", None),
        ("patch", f"/api/crm/contracts/{cid}", {"amount_fen": 1}),
        ("get", f"/api/crm/contracts/{cid}/history", None),
        ("get", f"/api/crm/contracts/{cid}/file-versions", None),
        ("post", f"/api/crm/contracts/{cid}/terminate", {"terminate_reason": "x"}),
    ):
        response = getattr(client, method)(
            path, headers=h(WRITE, READ), json=body
        ) if body is not None else getattr(client, method)(path, headers=h(WRITE, READ))
        _assert_envelope(response, 404)


def test_duplicate_contract_no_is_a_clean_conflict(client, h) -> None:
    contract_no = f"HT-{uuid.uuid4().hex[:8]}"
    first = client.post(
        "/api/crm/contracts", json={"contract_no": contract_no}, headers=h(WRITE)
    )
    assert first.status_code == 201, first.text
    second = client.post(
        "/api/crm/contracts", json={"contract_no": contract_no}, headers=h(WRITE)
    )
    payload = _assert_envelope(second, 409)
    assert payload["error"]["code"] == "contract_no_conflict"


def test_session_stays_usable_after_a_conflict(client, h) -> None:
    """A rejected insert must not poison the request/session for later calls."""
    contract_no = f"HT-{uuid.uuid4().hex[:8]}"
    assert (
        client.post(
            "/api/crm/contracts", json={"contract_no": contract_no}, headers=h(WRITE)
        ).status_code
        == 201
    )
    for _ in range(3):
        conflict = client.post(
            "/api/crm/contracts", json={"contract_no": contract_no}, headers=h(WRITE)
        )
        assert conflict.status_code == 409
    listing = client.get(
        f"/api/crm/contracts/00000000-0000-0000-0000-000000000000/history",
        headers=h(READ),
    )
    assert listing.status_code == 404
