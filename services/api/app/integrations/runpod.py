"""RunPod queue-based Ollama worker adapter. Never resubmit an ambiguous job."""

import asyncio
import base64
import json
import logging
from time import monotonic
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.errors import ServiceError
from app.integrations.ollama import response_payload

Model = TypeVar("Model", bound=BaseModel)
log = logging.getLogger("sauli.runpod")


class RunPodGateway:
    def __init__(self, endpoint_id: str, api_key: str, timeout: float = 240,
                 poll_seconds: float = 2, client: httpx.AsyncClient | None = None):
        self.base_url = f"https://api.runpod.ai/v2/{endpoint_id}"
        self.timeout = timeout
        self.poll_seconds = poll_seconds
        self.client = client or httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False)
        self.owns_client = client is None

    async def close(self) -> None:
        if self.owns_client:
            await self.client.aclose()

    async def list_model_names(self) -> list[str]:
        # Queue health cannot attest the loaded model and must not wake a GPU.
        return []

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = await self.client.request(method, self.base_url + path, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.TimeoutException as exc:
            raise ServiceError("AI_PROVIDER_TIMEOUT", "Analysis timed out. Please try again later.", 504) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceError("AI_PROVIDER_UNAVAILABLE", "Analysis is unavailable. Please try again later.", 503) from exc

    async def structured(self, model: str, prompt: str, schema: type[Model],
                         images: list[bytes] | None = None) -> Model:
        # The official worker accepts Ollama chat fields inside RunPod's input.
        # Explicit model prevents an endpoint default from silently changing quality.
        message = {"role": "user", "content": prompt,
                   "images": [base64.b64encode(data).decode("ascii") for data in (images or [])]}
        payload = {"input": {"model": model, "messages": [message],
                             "format": schema.model_json_schema(), "stream": False,
                             "options": {"temperature": 0, "num_ctx": 12288, "num_predict": 3072}}}
        if len(json.dumps(payload, separators=(",", ":")).encode("utf-8")) > 9_500_000:
            raise ServiceError("AI_INPUT_TOO_LARGE", "The photos are too large for analysis. Retake them at a lower resolution.", 413)
        # No automatic POST retry: RunPod may have queued a job before a timeout.
        submitted = await self._request("POST", "/run", json=payload)
        job_id = submitted.get("id")
        if not isinstance(job_id, str) or not job_id:
            raise ServiceError("AI_SUBMISSION_UNKNOWN", "Analysis submission could not be verified. Please contact support before retrying.", 503)
        log.info("RunPod job submitted", extra={"job_id": job_id, "operation": schema.__name__})
        try:
            return await self._poll(submitted, job_id, model, schema)
        except asyncio.CancelledError:
            try:
                await self._request("POST", f"/cancel/{job_id}")
            except ServiceError:
                log.warning("RunPod cancel failed", extra={"job_id": job_id})
            raise

    async def _poll(self, submitted: dict, job_id: str, model: str,
                    schema: type[Model]) -> Model:
        deadline = monotonic() + self.timeout
        while True:
            status = str(submitted.get("status", "")).upper()
            if status == "COMPLETED":
                try:
                    output = submitted["output"]
                    if isinstance(output, list) and len(output) == 1:
                        output = output[0]
                    if not isinstance(output, dict) or output.get("model") != model:
                        raise ServiceError("AI_MODEL_MISMATCH", "The configured analysis model was not used.", 503,
                                           {"job_id": job_id})
                    return schema.model_validate(response_payload(output), strict=True)
                except ServiceError:
                    raise
                except (KeyError, TypeError, ValueError, ValidationError, AttributeError, json.JSONDecodeError) as exc:
                    raise ServiceError("MALFORMED_AI_RESPONSE", "Analysis returned unusable details. Please try again.", 502,
                                       {"job_id": job_id}) from exc
            if status in {"FAILED", "ERROR", "CANCELLED", "TIMED_OUT"}:
                raise ServiceError("AI_JOB_FAILED", "Analysis could not finish. Please try again later.", 503,
                                   {"job_id": job_id, "job_status": status})
            if status not in {"IN_QUEUE", "IN_PROGRESS"}:
                raise ServiceError("AI_JOB_UNKNOWN", "Analysis status is unavailable.", 503, {"job_id": job_id})
            if monotonic() >= deadline:
                # The ID survives in the error so operators can inspect the original job.
                raise ServiceError("AI_JOB_PENDING", "Analysis is taking longer than expected. Please try again later.", 504,
                                   {"job_id": job_id})
            await asyncio.sleep(min(self.poll_seconds, max(0, deadline - monotonic())))
            try:
                submitted = await self._request("GET", f"/status/{job_id}")
            except ServiceError as exc:
                raise ServiceError(exc.code, exc.message, exc.status_code, {"job_id": job_id}) from exc
