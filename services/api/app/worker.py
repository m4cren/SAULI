"""Dedicated queue process: python -m app.worker."""

import asyncio

from app.config import Settings
from app.integrations.ollama import OllamaGateway
from app.integrations.runpod import RunPodGateway
from app.repositories.supabase_found_items import SupabaseFoundItemRepository
from app.services.email_notifications import EmailJSClient, run_worker


async def main() -> None:
    settings = Settings.from_env()
    if not (settings.matching_worker_enabled or settings.email_worker_enabled):
        raise RuntimeError("Enable MATCHING_WORKER_ENABLED or EMAIL_WORKER_ENABLED")
    repo = SupabaseFoundItemRepository(settings)
    repo.require()
    gateway = (RunPodGateway(settings.runpod_endpoint_id, settings.runpod_api_key,
               settings.runpod_timeout_seconds, settings.runpod_poll_seconds)
               if settings.ai_provider == "runpod" else
               OllamaGateway(settings.ollama_base_url, settings.ollama_timeout_seconds))
    sender = EmailJSClient(settings)
    try:
        await run_worker(repo, gateway, settings, sender)
    finally:
        await sender.close()
        await gateway.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
