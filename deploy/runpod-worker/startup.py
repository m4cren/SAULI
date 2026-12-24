"""Prepare the existing volume-backed Ollama model before accepting jobs."""

import json
import subprocess
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

from handler import MODEL


OLLAMA_URL = "http://127.0.0.1:11434"


def read_json(path: str, payload: dict | None = None, timeout: float = 10) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(OLLAMA_URL + path, data=data,
                      headers={"Content-Type": "application/json"} if data is not None else {},
                      method="POST" if data is not None else "GET")
    with urlopen(request, timeout=timeout) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        raise RuntimeError("Invalid Ollama startup response")
    return result


def wait_for_ollama(seconds: float = 120) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            read_json("/api/version", timeout=2)
            return
        except (URLError, TimeoutError, OSError):
            time.sleep(0.5)
    raise RuntimeError("Ollama did not become ready")


def prepare_model() -> None:
    wait_for_ollama()
    models = read_json("/api/tags").get("models", [])
    if not isinstance(models, list):
        raise RuntimeError("Invalid Ollama model list")
    if not any(isinstance(item, dict) and item.get("name") == MODEL for item in models):
        print(f"Model absent from mounted store; pulling {MODEL}", flush=True)
        subprocess.run(["ollama", "pull", MODEL], check=True)
    else:
        print(f"Using cached model {MODEL}", flush=True)
    ready = read_json("/api/generate", {"model": MODEL, "prompt": "", "stream": False,
                                        "keep_alive": -1}, timeout=600)
    if ready.get("model") != MODEL or ready.get("done") is not True:
        raise RuntimeError("Ollama model preload failed")
    print(f"Model preloaded: {MODEL}", flush=True)


if __name__ == "__main__":
    prepare_model()
