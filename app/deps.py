"""Request scoping dependency (S2-IAM stub) + DB session dependency.

Fail-closed rules:
* missing / malformed ``X-Org-Id``      -> 403 / 400, never "all orgs"
* missing permission code              -> 403
* over-long or NUL-bearing header      -> 400 (screened before any parsing)
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Iterator

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_session_factory
from .errors import ApiError

_PERMISSION_SPLIT = ", \t"


@dataclass(frozen=True)
class Scope:
    org_id: uuid.UUID
    actor_id: str
    actor_type: str
    permissions: frozenset[str]
    request_id: str
    is_service: bool = False


def _header(request: Request, name: str) -> str | None:
    value = request.headers.get(name)
    if value is None:
        return None
    if len(value) > get_settings().max_header_length:
        raise ApiError(
            400,
            "invalid_header",
            f"header {name} is longer than the allowed "
            f"{get_settings().max_header_length} characters",
        )
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ApiError(
            400, "invalid_header", f"header {name} must not contain control characters"
        )
    return value


def get_scope(request: Request) -> Scope:
    settings = get_settings()
    request_id = getattr(request.state, "request_id", "") or ""

    raw_org = _header(request, "x-org-id")
    if raw_org is None or not raw_org.strip():
        # Fail closed: no data scope means no access, never a global query.
        raise ApiError(
            403,
            "data_scope_missing",
            "X-Org-Id header is required to resolve the data scope",
        )
    try:
        org_id = uuid.UUID(raw_org.strip())
    except (ValueError, AttributeError, TypeError) as exc:
        raise ApiError(
            400, "invalid_data_scope", "X-Org-Id must be a UUID"
        ) from exc

    actor_id = _header(request, "x-actor-id") or "unknown-actor"
    if len(actor_id) > 128:
        raise ApiError(400, "invalid_header", "X-Actor-Id is too long")

    raw_permissions = _header(request, "x-actor-permissions") or ""
    permissions = {
        item for item in raw_permissions.replace(",", " ").split() if item
    }

    is_service = False
    service_token = _header(request, "x-service-token")
    if service_token:
        if not settings.esign_service_token:
            raise ApiError(
                403,
                "service_token_disabled",
                "this deployment has no esign service token configured",
            )
        if service_token != settings.esign_service_token:
            raise ApiError(403, "invalid_service_token", "service token mismatch")
        is_service = True
        permissions = permissions | {settings.permission_esign}

    return Scope(
        org_id=org_id,
        actor_id=actor_id,
        actor_type="service" if is_service else "user",
        permissions=frozenset(permissions),
        request_id=request_id,
        is_service=is_service,
    )


def require(permission_name: str):
    """Dependency factory: require a named permission code from settings."""

    def _dependency(scope: Scope = Depends(get_scope)) -> Scope:
        permission = getattr(get_settings(), permission_name)
        if permission not in scope.permissions:
            raise ApiError(
                403,
                "permission_denied",
                f"missing permission code: {permission}",
                [{"required": permission}],
            )
        return scope

    return _dependency


require_read = require("permission_read")
require_write = require("permission_write")
require_esign = require("permission_esign")


def get_session(scope: Scope = Depends(get_scope)) -> Iterator[Session]:
    session = get_session_factory()()
    # Scope and trace id travel with the session so the shared
    # record_change() stub can fill org_id / request_id without extra params.
    session.info["org_id"] = scope.org_id
    session.info["request_id"] = scope.request_id
    try:
        yield session
    finally:
        session.close()
