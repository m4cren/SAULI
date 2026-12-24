import asyncio
import base64
import json
import logging

import httpx
import pytest
from pydantic import BaseModel

from app.core.errors import ServiceError
from app.integrations.runpod import RunPodGateway


class Answer(BaseModel):
    name: str


def test_runpod_maps_images_schema_and_completed_job():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/run"):
            body = json.loads(request.content)
            assert body["input"]["model"] == "qwen3.5:9b-q8_0"
            assert body["input"]["messages"][0]["images"] == [
                base64.b64encode(b"front").decode(), base64.b64encode(b"back").decode()]
            assert body["input"]["format"] == Answer.model_json_schema()
            assert body["input"]["think"] is False
            assert body["input"]["stream"] is False
            assert body["input"]["options"] == {"temperature": 0, "num_ctx": 12288, "num_predict": 3072}
            return httpx.Response(200, json={"id": "job-1", "status": "COMPLETED",
                                             "output": [{"model": "qwen3.5:9b-q8_0", "done": True,
                                                         "done_reason": "stop", "message": {"content": '{"name":"wallet"}'}}]})
        raise AssertionError("Unexpected status poll")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = RunPodGateway("endpoint", "secret", client=client)
            assert await gateway.structured("qwen3.5:9b-q8_0", "Identify", Answer, [b"front", b"back"]) == Answer(name="wallet")
    asyncio.run(exercise())
    assert len(seen) == 1


def test_runpod_does_not_resubmit_after_ambiguous_timeout():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("ambiguous", request=request)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = RunPodGateway("endpoint", "secret", client=client)
            with pytest.raises(ServiceError, match="AI_PROVIDER_TIMEOUT"):
                await gateway.structured("model", "prompt", Answer)
    asyncio.run(exercise())
    assert len(calls) == 1


def test_runpod_rejects_unexpected_model_without_retry():
    def handler(request):
        return httpx.Response(200, json={"id": "job-2", "status": "COMPLETED",
                                         "output": {"model": "other-model", "message": {"content": '{"name":"wallet"}'}}})
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = RunPodGateway("endpoint", "secret", client=client)
            with pytest.raises(ServiceError, match="AI_MODEL_MISMATCH"):
                await gateway.structured("qwen3.5:9b-q8_0", "Identify", Answer)
    asyncio.run(exercise())


def test_runpod_cancels_known_job_when_caller_is_cancelled():
    calls = []
    submitted = asyncio.Event()

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/run"):
            submitted.set()
            return httpx.Response(200, json={"id": "job-3", "status": "IN_QUEUE"})
        if request.url.path.endswith("/cancel/job-3"):
            return httpx.Response(200, json={"id": "job-3", "status": "CANCELLED"})
        return httpx.Response(200, json={"id": "job-3", "status": "IN_QUEUE"})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = RunPodGateway("endpoint", "secret", poll_seconds=10, client=client)
            task = asyncio.create_task(gateway.structured("model", "prompt", Answer))
            await submitted.wait()
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    asyncio.run(exercise())
    assert calls.count("/v2/endpoint/run") == 1
    assert "/v2/endpoint/cancel/job-3" in calls


def test_runpod_polls_existing_job_without_resubmission():
    calls = []
    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/run"):
            return httpx.Response(200, json={"id": "job-4", "status": "IN_QUEUE"})
        return httpx.Response(200, json={"id": "job-4", "status": "COMPLETED",
                                         "output": [{"model": "model", "message": {"content": '{"name":"key"}'}}]})
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = RunPodGateway("endpoint", "secret", poll_seconds=0, client=client)
            assert await gateway.structured("model", "prompt", Answer) == Answer(name="key")
    asyncio.run(exercise())
    assert calls == ["/v2/endpoint/run", "/v2/endpoint/status/job-4"]


@pytest.mark.parametrize("output,code", [
    ([{"model": "model", "done": True, "done_reason": "length", "eval_count": 3072,
       "message": {"content": '{"name":"partial"}'}}], "AI_OUTPUT_TRUNCATED"),
    ([{"model": "model", "done": False, "message": {"content": '{"name":"partial"}'}}], "AI_OUTPUT_TRUNCATED"),
    ([{"model": "model", "done": True, "message": {"content": '{"wrong":"shape"}'}}], "MALFORMED_AI_RESPONSE"),
    ([{"model": "model", "done": True, "message": {"thinking": "private thought", "content": "{"}}], "MALFORMED_AI_RESPONSE"),
    ([{"model": "model", "done": True, "message": {"thinking": '{"name":"wallet"}', "content": ""}}], "MALFORMED_AI_RESPONSE"),
    ([{"model": "model", "done_reason": "secret private image data", "eval_count": "secret private image data",
       "message": {"content": "{"}}], "MALFORMED_AI_RESPONSE"),
    ([{"error": "secret private image data"}], "MALFORMED_AI_RESPONSE"),
    ([], "MALFORMED_AI_RESPONSE"),
    ([{"model": "model", "message": {"content": '{"name":"wallet"}'}},
      {"model": "model", "message": {"content": '{"name":"other"}'}}], "MALFORMED_AI_RESPONSE"),
])
def test_runpod_rejects_incomplete_or_invalid_output_without_retry_or_leaking_payload(output, code, caplog):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"id": "job-5", "status": "COMPLETED", "output": output})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = RunPodGateway("endpoint", "secret", client=client)
            with pytest.raises(ServiceError) as caught:
                await gateway.structured("model", "prompt", Answer)
            assert caught.value.code == code

    with caplog.at_level(logging.WARNING, logger="sauli.runpod"):
        asyncio.run(exercise())
    assert calls == ["/v2/endpoint/run"]
    assert "secret" not in caplog.text
    assert "private image data" not in caplog.text
    assert "private thought" not in caplog.text


def test_runpod_logs_http_failure_without_response_body(caplog):
    def handler(request):
        return httpx.Response(502, text="secret private image data")

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = RunPodGateway("endpoint", "secret", client=client)
            with pytest.raises(ServiceError) as caught:
                await gateway.structured("model", "prompt", Answer)
            assert caught.value.code == "AI_PROVIDER_UNAVAILABLE"

    with caplog.at_level(logging.WARNING, logger="sauli.runpod"):
        asyncio.run(exercise())
    assert "status=502" in caplog.text
    assert "secret" not in caplog.text
    assert "private image data" not in caplog.text
