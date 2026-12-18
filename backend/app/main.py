import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import advice, health, me, plaid, spending, webhooks
from app.api.routes import settings as settings_routes
from app.config import get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestIDMiddleware, SecurityHeadersMiddleware
from app.db.session import close_database

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    if not settings.auth_test_mode and not settings.auth0_is_configured:
        logger.warning("Auth0 is not configured; authenticated endpoints will return 503")
    if not settings.plaid_is_configured:
        logger.warning("Plaid is not configured; bank connection endpoints will return 503")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await close_database()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        docs_url="/docs" if settings.is_local_or_test else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.is_local_or_test else None,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Retry-After"],
        max_age=600,
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts=settings.app_env in {"staging", "production"},
        allow_docs=settings.is_local_or_test,
    )
    app.add_middleware(RequestIDMiddleware)

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(advice.router)
    app.include_router(plaid.router)
    app.include_router(settings_routes.router)
    app.include_router(spending.router)
    app.include_router(webhooks.router)
    register_exception_handlers(app)
    return app


app = create_app()
