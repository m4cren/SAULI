"""Offline tests for SAULI's independently implemented RunPod worker."""

import base64
import io
import json
from urllib.error import HTTPError

import pytest

import handler
import startup


MODEL = "qwen3.5:9b-q8_0"
SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
OPTIONS = {"temperature": 0, "num_ctx": 12288, "num_predict": 3072}


def sample_job(images=None):
    return {"input": {"model": MODEL, "messages": [{"role": "user", "content": "Identify the item",
                                                      "images": images or []}],
                      "format": SCHEMA, "options": OPTIONS, "think": False, "stream": False}}


def test_two_images_schema_options_and_false_think_reach_ollama(monkeypatch):
    images = [base64.b64encode(data).decode("ascii") for data in (b"front", b"back")]
    sent = []
    result = {"model": MODEL, "done": True, "done_reason": "stop",
              "message": {"content": '{"name":"wallet"}'}}

    def fake_open(request, timeout):
        sent.append((request, timeout))
        return io.BytesIO(json.dumps(result).encode("utf-8"))

    monkeypatch.setattr(handler, "urlopen", fake_open)
    assert handler.handler(sample_job(images)) == [result]
    assert len(sent) == 1
    request, timeout = sent[0]
    assert request.full_url == "http://127.0.0.1:11434/api/chat"
    assert timeout == 3600
    body = json.loads(request.data)
    assert body == {"model": MODEL, "messages": sample_job(images)["input"]["messages"],
                    "format": SCHEMA, "options": OPTIONS, "think": False, "stream": False}
    assert body["messages"][0]["images"] == images


def test_text_only_request_preserves_structured_contract():
    assert handler.ollama_payload(sample_job()) == {"model": MODEL,
        "messages": sample_job()["input"]["messages"], "format": SCHEMA,
        "options": OPTIONS, "think": False, "stream": False}


@pytest.mark.parametrize("change", [
    {"model": "other"}, {"think": True}, {"stream": True},
    {"messages": [{"role": "user", "content": "x", "images": [base64.b64encode(b"one").decode()]}]},
    {"messages": [{"role": "user", "content": "x", "images": ["private invalid image", "also private"]}]},
    {"format": "json"}, {"options": None},
])
def test_invalid_request_is_rejected_without_echoing_images(change):
    job = sample_job()
    job["input"].update(change)
    with pytest.raises(ValueError) as caught:
        handler.ollama_payload(job)
    assert "private" not in str(caught.value)


def test_ollama_failure_does_not_expose_response_body(monkeypatch):
    def fake_open(request, timeout):
        raise HTTPError(request.full_url, 500, "private image content", {}, io.BytesIO(b"private image content"))

    monkeypatch.setattr(handler, "urlopen", fake_open)
    with pytest.raises(RuntimeError, match="Ollama returned HTTP 500") as caught:
        handler.handler(sample_job())
    assert "private" not in str(caught.value)


def test_cached_model_is_preloaded_without_pull(monkeypatch):
    calls = []
    monkeypatch.setattr(startup, "wait_for_ollama", lambda: None)
    monkeypatch.setattr(startup.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected pull"))

    def fake_read(path, payload=None, timeout=10):
        calls.append((path, payload, timeout))
        return {"models": [{"name": MODEL}]} if path == "/api/tags" else {"model": MODEL, "done": True}

    monkeypatch.setattr(startup, "read_json", fake_read)
    startup.prepare_model()
    assert calls == [("/api/tags", None, 10),
                     ("/api/generate", {"model": MODEL, "prompt": "", "stream": False,
                                        "keep_alive": -1}, 600)]


def test_missing_model_is_pulled_into_configured_store_then_preloaded(monkeypatch):
    pulled = []
    monkeypatch.setattr(startup, "wait_for_ollama", lambda: None)
    monkeypatch.setattr(startup.subprocess, "run", lambda *args, **kwargs: pulled.append((args, kwargs)))
    monkeypatch.setattr(startup, "read_json", lambda path, payload=None, timeout=10:
                        {"models": []} if path == "/api/tags" else {"model": MODEL, "done": True})
    startup.prepare_model()
    assert pulled == [((["ollama", "pull", MODEL],), {"check": True})]
