import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

_BEARER_PATTERN = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_PLAID_TOKEN_PATTERN = re.compile(
    r"(?:access|public|link|processor)-(?:sandbox|development|production)-[A-Za-z0-9-]+"
)
_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(client_secret|access_token|api_key|authorization)\s*[=:]\s*\S+"
)


def _scrub_secrets(text: str) -> str:
    scrubbed = _BEARER_PATTERN.sub("Bearer [REDACTED]", text)
    scrubbed = _PLAID_TOKEN_PATTERN.sub("[REDACTED]", scrubbed)
    return _SECRET_ASSIGNMENT_PATTERN.sub(r"\1=[REDACTED]", scrubbed)


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per log line without request bodies or headers."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": _scrub_secrets(record.getMessage()),
            "request_id": request_id_ctx.get(),
        }
        if record.exc_info:
            payload["exception"] = _scrub_secrets(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack"] = _scrub_secrets(record.stack_info)
        return json.dumps(payload, default=str)


class SensitiveDataFilter(logging.Filter):
    """Best-effort scrub for credentials that accidentally reach a log message."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = _scrub_secrets(message)
        record.args = None
        return True


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if getattr(root, "_finance_dashboard_configured", False):
        root.setLevel(level.upper())
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(SensitiveDataFilter())

    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Uvicorn loggers should use the same structured handler.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True

    # Third-party clients can log full URLs; keep them quiet by default.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    root._finance_dashboard_configured = True  # type: ignore[attr-defined]
