"""Acceptance 2 -- file versions are derived from the tracked ``file_key`` trail."""

from __future__ import annotations

import uuid

from .conftest import WRITE


def _patch(client, h, cid: str, **body) -> dict:
    response = client.patch(f"/api/crm/contracts/{cid}", json=body, headers=h(WRITE))
    assert response.status_code == 200, response.text
    return response.json()


def test_three_file_key_changes_produce_three_versions(client, h, make_contract) -> None:
    contract = make_contract(file_key="s3/contracts/f0.pdf")
    cid = contract["id"]

    for index in (1, 2, 3):
        _patch(client, h, cid, file_key=f"s3/contracts/f{index}.pdf")

    response = client.get(
        f"/api/crm/contracts/{cid}/file-versions", headers=h("crm.contract.read")
    )
    assert response.status_code == 200, response.text
    versions = response.json()

    assert isinstance(versions, list)
    assert len(versions) == 3
    assert [item["version"] for item in versions] == [1, 2, 3]
    assert [item["file_key"] for item in versions] == [
        "s3/contracts/f1.pdf",
        "s3/contracts/f2.pdf",
        "s3/contracts/f3.pdf",
    ]
    assert [item["is_current"] for item in versions] == [False, False, True]
    assert sum(1 for item in versions if item["is_current"]) == 1
    assert versions[-1]["file_key"] == "s3/contracts/f3.pdf"
    for item in versions:
        assert set(item) == {
            "version",
            "file_key",
            "uploaded_at",
            "uploaded_by",
            "is_current",
        }
        assert item["uploaded_at"].endswith("Z")
        assert item["uploaded_by"] == "u-tester-001"


def test_no_initial_file_still_three_versions(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    for index in (1, 2, 3):
        _patch(client, h, cid, file_key=f"vault/a{index}.docx")

    versions = client.get(
        f"/api/crm/contracts/{cid}/file-versions", headers=h("crm.contract.read")
    ).json()
    assert len(versions) == 3
    assert [item["is_current"] for item in versions] == [False, False, True]


def test_identical_file_key_patch_is_not_a_new_version(
    client, h, make_contract
) -> None:
    cid = make_contract(file_key="vault/same.pdf")["id"]
    body = _patch(client, h, cid, file_key="vault/same.pdf")
    assert body["changed"] is False

    versions = client.get(
        f"/api/crm/contracts/{cid}/file-versions", headers=h("crm.contract.read")
    ).json()
    assert len(versions) == 1
    assert versions[0]["is_current"] is True
    assert versions[0]["file_key"] == "vault/same.pdf"


def test_contract_without_any_file_has_no_versions(client, h, make_contract) -> None:
    cid = make_contract()["id"]
    versions = client.get(
        f"/api/crm/contracts/{cid}/file-versions", headers=h("crm.contract.read")
    ).json()
    assert versions == []


def test_clearing_the_file_does_not_emit_a_null_version(
    client, h, make_contract
) -> None:
    """``PATCH {"file_key": null}`` ends the sequence; it is not a version."""
    cid = make_contract(file_key="vault/keep.pdf")["id"]
    _patch(client, h, cid, file_key="vault/next.pdf")
    cleared = _patch(client, h, cid, file_key=None)
    assert cleared["file_key"] is None

    versions = client.get(
        f"/api/crm/contracts/{cid}/file-versions", headers=h("crm.contract.read")
    ).json()
    assert versions, "the real versions stay traceable after the file is cleared"
    assert all(item["file_key"] is not None for item in versions)
    assert [item["version"] for item in versions] == list(
        range(1, len(versions) + 1)
    )
    assert not any(item["is_current"] for item in versions), (
        "no file is current once it was cleared"
    )


def test_file_versions_require_read_permission(client, h, make_contract) -> None:
    cid = make_contract(file_key="vault/x.pdf")["id"]
    response = client.get(
        f"/api/crm/contracts/{cid}/file-versions", headers=h(WRITE)
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


def test_file_versions_cross_org_is_404(client, h, make_contract) -> None:
    cid = make_contract(file_key="vault/x.pdf")["id"]
    other_org = {
        "X-Org-Id": str(uuid.uuid4()),
        "X-Actor-Id": "intruder",
        "X-Actor-Permissions": "crm.contract.read",
    }
    response = client.get(f"/api/crm/contracts/{cid}/file-versions", headers=other_org)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "contract_not_found"
