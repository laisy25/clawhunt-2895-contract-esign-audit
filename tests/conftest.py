"""Pytest fixtures.

The database URL is set *before* importing the app so the engine is built from
the throw-away SQLite file created here. The schema is created by running the
real Alembic migration, so the test suite also proves the migration is valid.
"""

from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_TMP_DIR = Path(tempfile.mkdtemp(prefix="crm2895-"))
DB_PATH = _TMP_DIR / "crm_test.db"

os.environ.setdefault("CRM_ENV", "test")
os.environ["CRM_DATABASE_URL"] = f"sqlite+pysqlite:///{DB_PATH.as_posix()}"
os.environ["CRM_ESIGN_SERVICE_TOKEN"] = "test-service-token"

from fastapi.testclient import TestClient  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.main import create_app  # noqa: E402

READ = "crm.contract.read"
WRITE = "crm.contract.write"
ESIGN = "crm.contract.esign"


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> Path:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", os.environ["CRM_DATABASE_URL"])
    config.set_main_option("prepend_sys_path", str(PROJECT_ROOT))
    command.upgrade(config, "head")
    return DB_PATH


@pytest.fixture()
def client(migrated_database: Path):
    app = create_app()
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture()
def org() -> uuid.UUID:
    """Every test gets its own tenant, so tests never share rows."""
    return uuid.uuid4()


@pytest.fixture()
def h(org: uuid.UUID):
    def _headers(*permissions: str, actor: str = "u-tester-001") -> dict[str, str]:
        return {
            "X-Org-Id": str(org),
            "X-Actor-Id": actor,
            "X-Actor-Permissions": ",".join(permissions),
        }

    return _headers


@pytest.fixture()
def make_contract(client: TestClient, h):
    def _make(**overrides) -> dict:
        body = {
            "contract_no": f"HT-{uuid.uuid4().hex[:10].upper()}",
            "amount_fen": 1_280_000,
            "party_a_name": "会员空间（虚构）有限公司",
            "party_a_uscc": "91110000TEST00001X",
            "party_b_name": "示例会员企业（虚构）有限公司",
            "party_b_uscc": "91310000TEST00002Y",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "status": "draft",
        }
        body.update(overrides)
        response = client.post("/api/crm/contracts", json=body, headers=h(WRITE))
        assert response.status_code == 201, response.text
        return response.json()

    return _make


@pytest.fixture()
def send_event(client: TestClient, h):
    def _send(contract_id: str, **payload) -> dict:
        body = {
            "event_id": f"EV-{uuid.uuid4().hex[:12]}",
            "flow_id": "FLOW-2026-0001",
            "to_status": "sent",
        }
        body.update(payload)
        response = client.post(
            f"/api/crm/contracts/{contract_id}/esign/events",
            json=body,
            headers=h(ESIGN, actor="esign-gateway"),
        )
        assert response.status_code == 200, response.text
        return response.json()

    return _send


@pytest.fixture()
def history(client: TestClient, h):
    def _history(contract_id: str, limit: int = 100, cursor: str | None = None) -> dict:
        params: dict[str, object] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get(
            f"/api/crm/contracts/{contract_id}/history",
            params=params,
            headers=h(READ),
        )
        assert response.status_code == 200, response.text
        return response.json()

    return _history
