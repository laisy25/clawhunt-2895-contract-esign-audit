"""Registry / health endpoints (no business data, still scope-checked for meta)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..deps import Scope, require_read
from ..fields import TRACKED_FIELDS, tracked_fields_doc

router = APIRouter(prefix="/api/crm/meta", tags=["meta"])


@router.get("/tracked-fields")
def get_tracked_fields(scope: Scope = Depends(require_read)) -> dict[str, Any]:
    return {
        "object_type": "contract",
        "tracked_fields": list(TRACKED_FIELDS),
        "fields": tracked_fields_doc(),
        "request_id": scope.request_id,
    }
