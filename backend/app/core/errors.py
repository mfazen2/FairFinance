import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import get_settings
from app.core.logging import request_id_ctx

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Application error with an explicit safe API code and status."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers or {}


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", request_id_ctx.get())


def error_payload(code: str, message: str, request_id: str) -> dict[str, dict[str, str]]:
    return {
        "error": {
            "code": code,
            "message": message,
            "request_id": request_id,
        }
    }


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        rid = _request_id(request)
        headers = dict(exc.headers)
        headers.setdefault("X-Request-ID", rid)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.code, exc.message, rid),
            headers=headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        if exc.status_code == 401:
            code = "unauthorized"
        elif exc.status_code == 403:
            code = "forbidden"
        elif exc.status_code == 429:
            code = "rate_limited"
        elif exc.status_code == 503:
            code = "service_unavailable"
        message = str(exc.detail) if isinstance(exc.detail, str) else "Request failed."
        rid = _request_id(request)
        headers = dict(exc.headers or {})
        headers.setdefault("X-Request-ID", rid)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(code, message, rid),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Never echo request input; it may contain financial or identity data.
        fields = [
            {
                "location": ".".join(str(part) for part in error.get("loc", [])),
                "message": str(error.get("msg", "Invalid value.")),
                "type": str(error.get("type", "value_error")),
            }
            for error in exc.errors()
        ]
        rid = _request_id(request)
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Request validation failed.",
                    "request_id": rid,
                    "fields": fields,
                }
            },
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        if get_settings().is_local_or_test:
            logger.error("Unhandled exception", exc_info=exc)
        else:
            logger.error(
                "Unhandled exception",
                extra={"error_type": type(exc).__name__, "path": request.url.path},
            )
        rid = _request_id(request)
        return JSONResponse(
            status_code=500,
            content=error_payload("internal_error", "An unexpected error occurred.", rid),
            headers={"X-Request-ID": rid},
        )
