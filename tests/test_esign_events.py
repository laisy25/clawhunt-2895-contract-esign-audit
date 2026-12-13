"""Acceptance 1 -- ignored (out-of-order / duplicate) e-sign events are audited.

The trail must answer, for every delivered event: who, when, from which state to
which state, and which external event triggered it -- including the events that
were deliberately *not* applied.
"""

from __future__ import annotations

import uuid


def _esign_rows(history_payload: dict) -> list[dict]:
    return [row for row in history_payload["items"] if row["action"] == "event"]


def test_out_of_order_event_writes_esign_ignored_history(
    make_contract, send_event, history
) -> None:
    contract = make_contract()
    cid = contract["id"]

    # 1. normal forward flow
    first = send_event(cid, event_id="EV-ORDER-1", to_status="sent", seq=1)
    assert first["applied"] is True and first["ignored_reason"] is None
    second = send_event(cid, event_id="EV-ORDER-2", to_status="viewed", seq=2)
    assert second["applied"] is True

    # 2. a stale event arrives late (older seq, lower state)
    stale = send_event(cid, event_id="EV-ORDER-LATE", to_status="sent", seq=1)
    assert stale["applied"] is False
    assert stale["ignored_reason"] == "out_of_order_seq"

    rows = _esign_rows(history(cid))
    ignored = [row for row in rows if row["reason"] == "esign_ignored"]
    assert len(ignored) == 1, rows

    row = ignored[0]
    assert row["action"] == "event"
    assert row["actor_type"] == "service"
    assert row["actor"]["type"] == "service"
    assert row["changes"] == {}
    assert row["changed_fields"] == []
    assert row["before"] == row["after"]
    assert row["operation_id"] == "esign:EV-ORDER-LATE:ignored"
    assert row["created_at"].endswith("Z")
    assert row["seq"] > 0

    # the applied events still carry the external trigger, status and flow id
    applied = [row for row in rows if row["reason"] != "esign_ignored"]
    assert [row["reason"] for row in applied] == [
        "to_status=viewed;flow_id=FLOW-2026-0001",
        "to_status=sent;flow_id=FLOW-2026-0001",
    ]
    assert applied[0]["operation_id"] == "esign:EV-ORDER-2:applied"
    assert applied[0]["changes"] == {
        "esign_status": {"before": "sent", "after": "viewed"}
    }


def test_duplicate_delivery_does_not_grow_the_trail(
    client, h, make_contract, send_event, history
) -> None:
    contract = make_contract()
    cid = contract["id"]

    payload = {
        "event_id": "EV-DUP-1",
        "flow_id": "FLOW-DUP",
        "to_status": "signed",
        "seq": 3,
    }
    first = send_event(cid, **payload)
    assert first["applied"] is True and first["recorded"] is True

    second = send_event(cid, **payload)
    assert second["applied"] is False
    assert second["ignored_reason"] == "duplicate_delivery"
    assert second["recorded"] is True  # the *ignored* marker is recorded once
    assert second["deduplicated"] is False

    third = send_event(cid, **payload)
    assert third["recorded"] is False  # already recorded -> pure no-op
    assert third["deduplicated"] is True

    rows = _esign_rows(history(cid))
    assert len(rows) == 2, [row["reason"] for row in rows]
    assert sorted(row["reason"] or "" for row in rows) == [
        "esign_ignored",
        "to_status=signed;flow_id=FLOW-DUP",
    ]

    # state moved exactly once
    detail = history(cid)["items"][0]["after"]
    assert detail["esign_status"] == "signed"
    assert detail["esign_flow_id"] == "FLOW-DUP"

    # a deduplicated delivery must not consume a sequence number
    live = client.get(
        f"/api/crm/contracts/{cid}", headers=h("crm.contract.read")
    ).json()
    assert live["rev"] == len(history(cid)["items"]) == 3


def test_redelivering_an_already_ignored_event_adds_no_row(
    make_contract, send_event, history
) -> None:
    """When the first delivery was ignored, the ignored row already exists.

    Only an event whose first delivery *applied* grows a second (ignored) row on
    re-delivery; an ignored one is deduplicated straight away.
    """
    cid = make_contract()["id"]
    send_event(cid, event_id="EV-FWD-1", flow_id="FLOW-IG", to_status="viewed", seq=2)
    late = send_event(
        cid, event_id="EV-LATE-ONLY", flow_id="FLOW-IG", to_status="sent", seq=1
    )
    assert late["applied"] is False and late["recorded"] is True
    assert late["ignored_reason"] == "out_of_order_seq"

    again = send_event(
        cid, event_id="EV-LATE-ONLY", flow_id="FLOW-IG", to_status="sent", seq=1
    )
    assert again["applied"] is False
    assert again["ignored_reason"] == "duplicate_delivery"
    assert again["recorded"] is False and again["deduplicated"] is True

    rows = [
        row
        for row in history(cid)["items"]
        if (row["operation_id"] or "").startswith("esign:EV-LATE-ONLY")
    ]
    assert len(rows) == 1
    assert rows[0]["operation_id"] == "esign:EV-LATE-ONLY:ignored"


def test_same_status_event_is_ignored_as_noop(make_contract, send_event, history) -> None:
    cid = make_contract()["id"]
    send_event(cid, event_id="EV-NOOP-1", to_status="viewed", seq=2)
    noop = send_event(cid, event_id="EV-NOOP-2", to_status="viewed", seq=3)
    assert noop["applied"] is False
    assert noop["ignored_reason"] == "noop"

    ignored = [row for row in _esign_rows(history(cid)) if row["reason"] == "esign_ignored"]
    assert len(ignored) == 1
    assert ignored[0]["changes"] == {}


def test_terminal_state_is_not_downgraded(make_contract, send_event, history) -> None:
    cid = make_contract()["id"]
    send_event(cid, event_id="EV-T-1", to_status="signed", seq=5)
    downgrade = send_event(cid, event_id="EV-T-2", to_status="viewed", seq=6)
    assert downgrade["applied"] is False
    assert downgrade["ignored_reason"] == "out_of_order_status"
    assert downgrade["esign_status"] == "signed"


def test_event_validation_and_service_auth(client, h, make_contract) -> None:
    cid = make_contract()["id"]

    # unknown event id is irrelevant; a bad enum must be a JSON 422
    bad = client.post(
        f"/api/crm/contracts/{cid}/esign/events",
        json={"event_id": "EV-X", "flow_id": "F", "to_status": "not-a-status"},
        headers=h("crm.contract.esign"),
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "validation_error"

    # no esign permission and no service token -> fail closed
    denied = client.post(
        f"/api/crm/contracts/{cid}/esign/events",
        json={"event_id": "EV-Y", "flow_id": "F", "to_status": "sent"},
        headers=h("crm.contract.read"),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "permission_denied"

    # wrong service token -> 403
    wrong_token = client.post(
        f"/api/crm/contracts/{cid}/esign/events",
        json={"event_id": "EV-Z", "flow_id": "F", "to_status": "sent"},
        headers={
            "X-Org-Id": h("crm.contract.read")["X-Org-Id"],
            "X-Service-Token": "not-the-token",
        },
    )
    assert wrong_token.status_code == 403

    # correct service token works without the permission header
    ok = client.post(
        f"/api/crm/contracts/{cid}/esign/events",
        json={
            "event_id": f"EV-TOKEN-{uuid.uuid4().hex[:6]}",
            "flow_id": "FLOW-TOKEN",
            "to_status": "sent",
        },
        headers={
            "X-Org-Id": h("crm.contract.read")["X-Org-Id"],
            "X-Service-Token": "test-service-token",
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["applied"] is True
