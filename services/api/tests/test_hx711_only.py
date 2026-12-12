"""Exercise the real hardware router without requiring Ollama or live Supabase."""
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.auth.kiosk import get_device
from app.core.errors import ServiceError
from app.routes.hardware import router


def test_hx711_only_router_preserves_evidence_and_retires_legacy_events():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_device] = lambda: {"id": "device"}
    calls = []

    async def workflow(device, snapshot, presence):
        calls.append(snapshot)
        return {"finalized": True}

    app.state.kiosks = SimpleNamespace(hardware_workflow_event=workflow)

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, error: ServiceError):
        return JSONResponse({"code": error.code}, status_code=error.status_code)

    data = {"pi": {"mode": "real", "doors": {}, "outputs": {}},
            "esp": {"connection": "online", "telemetry": {
                "v": 1, "type": "telemetry", "sensor_mode": "hx711", "seq": 1,
                "uptime_ms": 100, "slots": [{"code": "P-01", "ready": True,
                    "movement_status": "increased", "weight_change_g": 5,
                    "baseline_g": 0, "present": True}]}},
            "local_completion": {"verified": True, "sensor_source": "esp32_hx711_bench_partial"}}
    with TestClient(app) as client:
        assert client.post('/api/hardware/workflow-event', json={'snapshot': data}).status_code == 200
        assert calls[0]['esp']['telemetry']['sensor_mode'] == 'hx711'
        assert calls[0]['esp']['telemetry']['slots'][0]['movement_status'] == 'increased'
        assert calls[0]['local_completion'] == data['local_completion']
        assert client.post('/api/hardware/presence', json={}).status_code == 410
        assert client.post('/api/hardware/heartbeat', json={'snapshot': data}).status_code == 410
        assert client.post('/api/hardware/workflow-event', json={'snapshot': data, 'presence': {'present': True}}).status_code == 410
        data['esp']['telemetry']['sensor_mode'] = 'switch'
        assert client.post('/api/hardware/workflow-event', json={'snapshot': data}).status_code == 422
    assert len(calls) == 1
