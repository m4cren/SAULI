"""SAULI's queue worker for the existing Ollama-backed RunPod endpoint."""

import base64
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


MODEL = "qwen3.5:9b-q8_0"
OLLAMA_CHAT_URL = "http://127.0.0.1:11434/api/chat"
MAX_ENCODED_IMAGES = 10_000_000


def ollama_payload(job: dict) -> dict:
    """Accept the SAULI API contract without changing image or schema data."""
    data = job.get("input") if isinstance(job, dict) else None
    if not isinstance(data, dict):
        raise ValueError("Expected a RunPod input object")
    if data.get("model") != MODEL:
        raise ValueError("Unexpected model")
    if data.get("stream", False) is not False:
        raise ValueError("Streaming is not supported by this worker")
    if data.get("think", False) is not False:
        raise ValueError("Thinking must be disabled")

    messages = data.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 16:
        raise ValueError("Expected chat messages")
    image_count = 0
    encoded_size = 0
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"user", "system", "assistant"}:
            raise ValueError("Invalid chat message")
        if not isinstance(message.get("content"), str):
            raise ValueError("Invalid chat content")
        images = message.get("images", [])
        if not isinstance(images, list):
            raise ValueError("Invalid image array")
        image_count += len(images)
        for encoded in images:
            if not isinstance(encoded, str) or not encoded:
                raise ValueError("Invalid image encoding")
            encoded_size += len(encoded)
            if encoded_size > MAX_ENCODED_IMAGES:
                raise ValueError("Images exceed worker limit")
            try:
                base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise ValueError("Invalid image encoding") from exc
    if image_count not in {0, 2}:
        raise ValueError("Expected zero or two images")

    schema = data.get("format")
    if not isinstance(schema, dict):
        raise ValueError("Expected a JSON schema")
    options = data.get("options")
    if not isinstance(options, dict):
        raise ValueError("Expected Ollama options")
    return {"model": MODEL, "messages": messages, "format": schema,
            "options": options, "think": False, "stream": False}


def handler(job: dict) -> list[dict]:
    payload = ollama_payload(job)
    request = Request(OLLAMA_CHAT_URL, data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=3600) as response:
            result = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Ollama returned HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError):
        raise RuntimeError("Ollama is unavailable") from None
    except (ValueError, TypeError):
        raise RuntimeError("Ollama returned invalid JSON") from None
    if not isinstance(result, dict) or result.get("model") != MODEL or not isinstance(result.get("message"), dict):
        raise RuntimeError("Ollama returned an invalid chat response")
    # Returning one element preserves the RunPod output array expected by the
    # existing FastAPI adapter. That adapter validates the structured content.
    return [result]


if __name__ == "__main__":
    import runpod

    runpod.serverless.start({"handler": handler})
