FROM ollama/ollama:0.32.15

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /app/requirements.txt

COPY handler.py startup.py start.sh verify_licenses.py /app/
RUN chmod 755 /app/start.sh \
    && /opt/venv/bin/python /app/verify_licenses.py > /app/PYTHON-LICENSES.txt

ENV OLLAMA_HOST=127.0.0.1:11434 \
    OLLAMA_KEEP_ALIVE=-1 \
    OLLAMA_MODEL=qwen3.5:9b-q8_0 \
    OLLAMA_MODELS=/runpod-volume/ollama/models

ENTRYPOINT []
CMD ["/app/start.sh"]
