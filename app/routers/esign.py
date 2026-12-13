"""E-sign callback endpoint (service-to-service).

Auth: either the ``crm.contract.esign`` permission code (S2-IAM, stub via
``X-Actor-Permissions``) or the shared ``X-Service-Token`` header matching
``CRM_ESIGN_SERVICE_TOKEN``. Both fail closed.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..config import get_settings
from ..deps import Scope, get_session, require_esign
from ..esign import apply_event
from ..schemas import EsignEventIn
from ..service import load_contract, lock_contract_for_write

router = APIRouter(prefix="/api/crm/contracts", tags=["esign"])


@router.post("/{contract_id}/esign/events")
def receive_esign_event(
    contract_id: uuid.UUID,
    payload: EsignEventIn,
    scope: Scope = Depends(require_esign),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    lock_contract_for_write(session, scope.org_id, contract_id)
    contract = load_contract(session, scope.org_id, contract_id, for_update=True)
    result = apply_event(
        session,
        scope,
        contract,
        payload,
        get_settings().default_service_actor_id,
    )
    result["request_id"] = scope.request_id
    # Explicit commit before the response leaves the handler.
    session.commit()
    return result
