"""FastAPI application factory.

Request id middleware runs outermost so even 4xx/5xx envelopes carry a trace id.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool  # noqa: F401  (kept for clarity)

from .errors import install_error_handlers
from .routers import contracts, esign, meta

MAX_REQUEST_ID_LENGTH = 64


def _new_request_id(incoming: str | None) -> str:
    if incoming:
        candidate = incoming.strip()
        if (
            candidate
            and len(candidate) <= MAX_REQUEST_ID_LENGTH
            and all(0x20 < ord(char) < 0x7F for char in candidate)
        ):
            return candidate
    return uuid.uuid4().hex


def create_app() -> FastAPI:
    app = FastAPI(
        title="Member-space CRM · contract e-sign audit",
        description=(
            "Contract tracked-field registration, e-sign event trail "
            "(idempotent), file-version and history endpoints."
        ),
        version="1.0.0",
    )

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next: Any):
        request_id = _new_request_id(request.headers.get("x-request-id"))
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response

    install_error_handlers(app)
    app.include_router(contracts.router)
    app.include_router(esign.router)
    app.include_router(meta.router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
