"""Unified JSON error envelope.

Every non-2xx response -- 4xx validation, 403/404/405, and even the last-resort
500 -- goes through this module so the API never leaks Starlette's plain-text
"Not Found" / "Method Not Allowed" bodies.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("crm.contract.error")

STATUS_CODES = {
    400: "invalid_request",
    401: "unauthenticated",
    403: "permission_denied",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    500: "internal_error",
    503: "service_unavailable",
}


class ApiError(Exception):
    """Raised by services to produce a deterministic JSON error response."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []
        self.headers = headers or {}


def _request_id(request: Request | None) -> str:
    if request is None:
        return ""
    return getattr(request.state, "request_id", "") or ""


def envelope(
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
    request_id: str = "",
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = {
        "error": {
            "code": code,
            "message": message,
            "details": details or [],
        },
        "request_id": request_id,
    }
    response_headers = dict(headers or {})
    if request_id:
        # A 500 is handled by the outermost (server-error) middleware, i.e. by the
        # time it renders, the request-id middleware that normally stamps the
        # response has already been unwound. Set the header here so the body's
        # request_id and X-Request-Id always agree, on every error path.
        response_headers.setdefault("X-Request-Id", request_id)
    return JSONResponse(
        status_code=status_code, content=body, headers=response_headers or None
    )


def _sanitize_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only JSON-safe parts of pydantic errors (``ctx`` may hold exceptions)."""
    clean: list[dict[str, Any]] = []
    for err in errors:
        loc = [str(part) for part in err.get("loc", ())]
        clean.append(
            {
                "loc": loc,
                "type": str(err.get("type", "invalid")),
                "msg": str(err.get("msg", "invalid value")),
            }
        )
    return clean


async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return envelope(
        exc.status_code,
        exc.code,
        exc.message,
        exc.details,
        _request_id(request),
        exc.headers,
    )


async def _validation_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    details = _sanitize_errors(list(exc.errors()))
    return envelope(
        422,
        "validation_error",
        "request payload or parameters are invalid",
        details,
        _request_id(request),
    )


async def _http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    status = exc.status_code
    code = STATUS_CODES.get(status, "http_error")
    detail = exc.detail
    message = detail if isinstance(detail, str) else "http error"
    headers = dict(exc.headers or {})
    return envelope(status, code, message, [], _request_id(request), headers)


async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
    # Last resort: never let a traceback escape as an unenveloped 500 body.
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return envelope(
        500,
        "internal_error",
        "internal server error",
        [],
        _request_id(request),
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(Exception, _unhandled_handler)
