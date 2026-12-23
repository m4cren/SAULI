import logging
import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import Settings
from app.core.errors import ServiceError
from app.integrations.ollama import OllamaGateway
from app.integrations.runpod import RunPodGateway
from app.integrations.direct_hardware import DirectHardwareGateway
from app.repositories.supabase_found_items import SupabaseFoundItemRepository
from app.repositories.supabase_kiosks import SupabaseKioskRepository
from app.routes import found_items, hardware, health, kiosk_devices, matches, me, missing_reports, ollama, retrieval_sessions, storage_slots, units
from app.services.email_notifications import EmailJSClient, run_worker

log = logging.getLogger("sauli.api")


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as auth_http:
            gateway = (RunPodGateway(config.runpod_endpoint_id, config.runpod_api_key,
                       config.runpod_timeout_seconds, config.runpod_poll_seconds)
                       if config.ai_provider == "runpod" else
                       OllamaGateway(config.ollama_base_url, config.ollama_timeout_seconds))
            app.state.auth_http = auth_http
            app.state.ollama = gateway
            sender = EmailJSClient(config)
            live_repo = isinstance(app.state.items, SupabaseFoundItemRepository) and app.state.items.client is not None
            worker = asyncio.create_task(run_worker(app.state.items, gateway, config, sender)) if (
                live_repo and (config.matching_worker_enabled or config.email_worker_enabled)) else None
            try:
                yield
            finally:
                if worker:
                    worker.cancel()
                    try:
                        await worker
                    except asyncio.CancelledError:
                        pass
                await sender.close()
                await gateway.close()
                await app.state.hardware.close()

    app = FastAPI(title="SAULI API", lifespan=lifespan,
                  docs_url=None if config.environment == "production" else "/docs",
                  redoc_url=None if config.environment == "production" else "/redoc",
                  openapi_url=None if config.environment == "production" else "/openapi.json")
    app.state.settings = config
    app.state.items = SupabaseFoundItemRepository(config)
    app.state.hardware = DirectHardwareGateway(config)
    app.state.kiosks = SupabaseKioskRepository(
        app.state.items, hardware=app.state.hardware,
        hardware_transport=config.hardware_transport,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(config.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Idempotency-Key", "X-Retrieval-Action", "X-Kiosk-Session"],
    )
    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, exc: ServiceError):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message, **(exc.details or {})}}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError):
        return JSONResponse({"error": {"code": "INVALID_REQUEST", "message": "Check the submitted fields and try again."}}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(_request: Request, _exc: Exception):
        log.exception("Unexpected API error")
        return JSONResponse({"error": {"code": "INTERNAL_SERVICE_FAILURE", "message": "The service could not complete the request. Please try again."}}, status_code=500)

    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(ollama.router)
    app.include_router(found_items.router)
    app.include_router(matches.router)
    app.include_router(missing_reports.router)
    app.include_router(storage_slots.router)
    app.include_router(retrieval_sessions.router)
    app.include_router(units.router)
    app.include_router(kiosk_devices.router)
    app.include_router(hardware.router)
    return app


app = create_app()
