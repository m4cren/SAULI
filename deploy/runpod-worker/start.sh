#!/bin/sh
set -eu

export OLLAMA_HOST=127.0.0.1:11434
export OLLAMA_KEEP_ALIVE=-1
export OLLAMA_MODEL=qwen3.5:9b-q8_0
export OLLAMA_MODELS=/runpod-volume/ollama/models

if [ ! -d /runpod-volume ] || [ ! -w /runpod-volume ]; then
    echo "The existing RunPod network volume is not mounted and writable" >&2
    exit 1
fi

mkdir -p "$OLLAMA_MODELS"
ollama serve &
/opt/venv/bin/python /app/startup.py
exec /opt/venv/bin/python -u /app/handler.py
