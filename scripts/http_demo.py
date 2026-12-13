"""End-to-end HTTP demonstration against a live uvicorn process.

Usage (server must already be running and migrated)::

    CRM_DATABASE_URL=sqlite+pysqlite:///./demo.db python -m alembic upgrade head
    CRM_DATABASE_URL=sqlite+pysqlite:///./demo.db python -m uvicorn app.main:app --port 8123
    python scripts/http_demo.py http://127.0.0.1:8123

It prints the full request/response transcript that is stored in
``evidence/http-demo.log``. Only fictional data is used.
"""

from __future__ import annotations

import json
import sys
import uuid

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8123"
ORG = str(uuid.UUID("11111111-2222-3333-4444-555555555555"))

READ_HEADERS = {
    "X-Org-Id": ORG,
    "X-Actor-Id": "u-sales-007",
    "X-Actor-Permissions": "crm.contract.read",
}
WRITE_HEADERS = {
    "X-Org-Id": ORG,
    "X-Actor-Id": "u-sales-007",
    "X-Actor-Permissions": "crm.contract.read,crm.contract.write",
}
ESIGN_HEADERS = {
    "X-Org-Id": ORG,
    "X-Actor-Id": "esign-gateway",
    "X-Actor-Permissions": "crm.contract.esign",
}

# trust_env=False: the demo talks to loopback only and must ignore ambient
# HTTP(S)_PROXY settings of the machine running it.
client = httpx.Client(base_url=BASE, timeout=10.0, trust_env=False)


def show(method: str, path: str, *, headers=None, json_body=None, note: str = "") -> dict:
    response = client.request(method, path, headers=headers, json=json_body)
    print(f"\n### {method} {path}")
    if note:
        print(f"    # {note}")
    if json_body is not None:
        print(f"    -> {json.dumps(json_body, ensure_ascii=False)}")
    print(f"    <- {response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        payload = response.text
    print("    " + json.dumps(payload, ensure_ascii=False, indent=2)[:4000])
    return {"status": response.status_code, "body": payload}


def main() -> int:
    print(f"# HTTP demo against {BASE}  (fictional data only)")
    health = client.get("/healthz")
    print(f"\n### GET /healthz\n    <- {health.status_code} {health.text}")

    created = show(
        "POST",
        "/api/crm/contracts",
        headers=WRITE_HEADERS,
        json_body={
            "contract_no": "HT-2026-DEMO-001",
            "amount_fen": 4_500_000,
            "party_a_name": "会员空间运营（虚构）有限公司",
            "party_a_uscc": "91110000DEMO0001XA",
            "party_b_name": "示例会员企业（虚构）有限公司",
            "party_b_uscc": "91310000DEMO0002YB",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "status": "active",
            "file_key": "vault/contracts/demo-v0.pdf",
        },
        note="会员合同建单（初始文件 demo-v0.pdf）",
    )
    contract_id = created["body"]["id"]

    for index in (1, 2, 3):
        show(
            "PATCH",
            f"/api/crm/contracts/{contract_id}",
            headers=WRITE_HEADERS,
            json_body={
                "file_key": f"vault/contracts/demo-v{index}.pdf",
                "change_reason": f"第 {index} 次用印版本回传",
            },
            note="file_key 第 %d 次变更" % index,
        )

    versions = show(
        "GET",
        f"/api/crm/contracts/{contract_id}/file-versions",
        headers=READ_HEADERS,
        note="文件版本：3 次变更 -> 3 个版本，仅最后一个 is_current=true",
    )
    assert len(versions["body"]) == 3, versions
    assert [item["is_current"] for item in versions["body"]] == [False, False, True]

    show(
        "POST",
        f"/api/crm/contracts/{contract_id}/esign/events",
        headers=ESIGN_HEADERS,
        json_body={
            "event_id": "EV-DEMO-0001",
            "flow_id": "FLOW-DEMO-2026",
            "to_status": "sent",
            "seq": 1,
            "occurred_at": "2026-12-01T02:00:00Z",
        },
        note="正常事件：已发送",
    )
    show(
        "POST",
        f"/api/crm/contracts/{contract_id}/esign/events",
        headers=ESIGN_HEADERS,
        json_body={
            "event_id": "EV-DEMO-0002",
            "flow_id": "FLOW-DEMO-2026",
            "to_status": "viewed",
            "seq": 2,
        },
        note="正常事件：乙方已查看",
    )
    show(
        "POST",
        f"/api/crm/contracts/{contract_id}/esign/events",
        headers=ESIGN_HEADERS,
        json_body={
            "event_id": "EV-DEMO-0003-LATE",
            "flow_id": "FLOW-DEMO-2026",
            "to_status": "sent",
            "seq": 1,
        },
        note="乱序事件（seq=1 迟到）-> 忽略，但写一条 reason=esign_ignored 的留痕",
    )
    show(
        "POST",
        f"/api/crm/contracts/{contract_id}/esign/events",
        headers=ESIGN_HEADERS,
        json_body={
            "event_id": "EV-DEMO-0004",
            "flow_id": "FLOW-DEMO-2026",
            "to_status": "signed",
            "seq": 3,
            "file_key": "vault/contracts/demo-signed.pdf",
        },
        note="正常事件：双方签署完成，回传签署件",
    )
    show(
        "POST",
        f"/api/crm/contracts/{contract_id}/esign/events",
        headers=ESIGN_HEADERS,
        json_body={
            "event_id": "EV-DEMO-0004",
            "flow_id": "FLOW-DEMO-2026",
            "to_status": "signed",
            "seq": 3,
            "file_key": "vault/contracts/demo-signed.pdf",
        },
        note="同一事件重复投递 -> 幂等：不再新增 applied 记录",
    )
    show(
        "POST",
        f"/api/crm/contracts/{contract_id}/esign/events",
        headers=ESIGN_HEADERS,
        json_body={
            "event_id": "EV-DEMO-0004",
            "flow_id": "FLOW-DEMO-2026",
            "to_status": "signed",
            "seq": 3,
            "file_key": "vault/contracts/demo-signed.pdf",
        },
        note="第三次投递 -> 去重命中，记录数不再增长",
    )

    page1 = show(
        "GET",
        f"/api/crm/contracts/{contract_id}/history?limit=3",
        headers=READ_HEADERS,
        note="历史第一页（游标分页，默认 20、最大 100）",
    )
    if page1["body"].get("next_cursor"):
        show(
            "GET",
            f"/api/crm/contracts/{contract_id}/history?limit=3&cursor={page1['body']['next_cursor']}",
            headers=READ_HEADERS,
            note="历史第二页",
        )

    show(
        "POST",
        f"/api/crm/contracts/{contract_id}/terminate",
        headers=WRITE_HEADERS,
        json_body={
            "terminate_reason": "会员企业提前退租，双方协商一致解除",
            "terminated_at": "2026-12-10T09:30:00Z",
        },
        note="终止合同 -> status + terminate_reason 进入留痕",
    )
    final = show(
        "GET",
        f"/api/crm/contracts/{contract_id}/history?limit=100",
        headers=READ_HEADERS,
        note="完整留痕（谁 / 何时 / 从什么状态到什么状态 / 由哪个外部事件触发）",
    )
    ignored = [
        row for row in final["body"]["items"] if row["reason"] == "esign_ignored"
    ]
    terminate = [row for row in final["body"]["items"] if row["action"] == "terminate"]
    ignored_ops = sorted(row["operation_id"] for row in ignored)
    print(
        f"\n# 断言：留痕共 {len(final['body']['items'])} 条；esign_ignored {len(ignored)} 条"
        f"（operation_id={ignored_ops}，changes 均为空："
        f"{[row['changes'] for row in ignored]}）；terminate {len(terminate)} 条，"
        f"终止变更字段 {terminate[0]['changed_fields'] if terminate else None}"
    )
    assert all(row["changes"] == {} for row in ignored)
    assert "esign:EV-DEMO-0003-LATE:ignored" in ignored_ops  # out-of-order
    assert "esign:EV-DEMO-0004:ignored" in ignored_ops  # duplicate delivery
    assert terminate and "status" in terminate[0]["changes"]
    assert "terminate_reason" in terminate[0]["changes"]

    show(
        "GET",
        f"/api/crm/contracts/{contract_id}/file-versions",
        headers=READ_HEADERS,
        note="签署件回传后版本序列（4 个版本，签署件为当前版本）",
    )

    print("\n# 对抗性输入（都必须 4xx + 统一 JSON 信封，绝不 500）")
    show("POST", "/api/crm/contracts", headers=WRITE_HEADERS, json_body={"contract_no": "X", "amount_fen": 9_223_372_036_854_775_808}, note="超 BIGINT")
    show("POST", "/api/crm/contracts", headers={"X-Org-Id": "a" * 8000, "X-Actor-Permissions": "crm.contract.write"}, json_body={"contract_no": "X"}, note="超长 header")
    show("POST", "/api/crm/contracts", headers=WRITE_HEADERS, json_body={"contract_no": "X", "party_a_name": "a\u0000b"}, note="含 NUL 的文本")
    show("POST", "/api/crm/contracts", headers=WRITE_HEADERS, json_body={"contract_no": "X", "start_date": "9999-12-31", "end_date": "0001-01-01"}, note="日历两端反转")
    show("GET", f"/api/crm/contracts/{contract_id}/history?limit=abc", headers=READ_HEADERS, note="limit 非数字")
    show("POST", "/api/crm/contracts", json_body={"contract_no": "X"}, note="缺数据范围 X-Org-Id")
    show("GET", "/api/crm/not-a-route", headers=READ_HEADERS, note="404 信封")
    show("GET", "/api/crm/contracts", headers=READ_HEADERS, note="405 信封")
    show("GET", f"/api/crm/contracts/{contract_id}/history?cursor=%00", headers=READ_HEADERS, note="查询串含 NUL")

    print("\n# DEMO OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
