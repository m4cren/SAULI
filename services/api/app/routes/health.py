import logging
import asyncio
from time import monotonic

from fastapi import APIRouter, Depends, Request
from app.auth.dependencies import get_admin_user

router = APIRouter()


log = logging.getLogger("sauli.health")


@router.get("/livez")
async def livez() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> dict[str, str]:
    cached = getattr(request.app.state, "readiness_cache", None)
    now = monotonic()
    if cached and cached[0] > now:
        return cached[1]
    database, storage = await asyncio.gather(
        request.app.state.items.database_health(), request.app.state.items.storage_health())
    result = {"status": "ready" if database and storage else "degraded",
              "supabase_database": "ready" if database else "unavailable",
              "supabase_storage": "ready" if storage else "unavailable"}
    request.app.state.readiness_cache = (now + 30, result)
    return result


@router.get("/health", dependencies=[Depends(get_admin_user)])
async def health(request: Request) -> dict[str, str]:
    settings = request.app.state.settings
    if settings.ai_provider == "runpod":
        readiness = await readyz(request)
        return {**readiness, "api": "ready", "ai_provider": "runpod",
                "ai_model": settings.ollama_model, "ai_model_status": "not_probed"}
    try:
        models = await request.app.state.ollama.list_model_names()
        ollama = "ready"
        model = "ready" if settings.ollama_model in models else "missing"
    except Exception:
        log.warning("Ollama health failed", exc_info=True)
        ollama, model = "unavailable", "unavailable"
    database = "ready" if await request.app.state.items.database_health() else "unavailable"
    storage = "ready" if await request.app.state.items.storage_health() else "unavailable"
    return {"status": "ok" if all(value == "ready" for value in (ollama, model, database, storage)) else "degraded",
            "api": "ready", "ollama": ollama, "ollama_model": settings.ollama_model,
            "ollama_model_status": model, "supabase_database": database,
            "supabase_storage": storage, "storage_bucket": settings.supabase_storage_bucket}
