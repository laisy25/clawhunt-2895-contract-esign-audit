"""Runtime configuration.

All configuration comes from environment variables only (no secrets or
endpoints in code, per the project-wide technical convention).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

# 64-bit signed integer ceiling; PostgreSQL BIGINT / SQLite INTEGER storage.
MAX_INT64 = 9_223_372_036_854_775_807


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class Settings:
    database_url: str
    env: str
    esign_service_token: str
    max_header_length: int
    max_string_length: int
    # Permission codes owned by this ticket (S2-IAM issues them).
    permission_read: str = "crm.contract.read"
    permission_write: str = "crm.contract.write"
    permission_esign: str = "crm.contract.esign"
    # Object type registered in the shared change history.
    tracked_object_type: str = "contract"
    default_service_actor_id: str = "esign-gateway"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        database_url=os.environ.get(
            "CRM_DATABASE_URL", "sqlite+pysqlite:///./crm_local.db"
        ),
        env=os.environ.get("CRM_ENV", "local"),
        esign_service_token=os.environ.get("CRM_ESIGN_SERVICE_TOKEN", ""),
        max_header_length=_int_env("CRM_MAX_HEADER_LENGTH", 512),
        max_string_length=_int_env("CRM_MAX_STRING_LENGTH", 512),
    )


def reset_settings_cache() -> None:
    get_settings.cache_clear()
