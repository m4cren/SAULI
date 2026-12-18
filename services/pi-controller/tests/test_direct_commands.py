"""Mocked GPIO proof for authenticated direct command delivery."""

import asyncio
import copy
import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from sauli_pi.config import Config
from sauli_pi.hardware.controller import GPIOController
from sauli_pi.hardware_service import HardwareService, create_app
import sauli_pi.hardware_service as hardware_service_module


TOKEN = "direct-test-token-with-at-least-32-characters"


def make_service(tmp_path, device_id: str, *, mismatch: bool = False):
    config = Config("https://api.example.test", "https://app.example.test",
                    "KIOSK-A", "SAULI-A", tmp_path / "credential")
    settings = {
        "mode": "real", "command_transport": "direct", "device_id": device_id,
        "direct_api_token": TOKEN,
        "direct_replay_file": str(tmp_path / "replay.json"),
        "direct_incident_queue_file": str(tmp_path / "incidents.json"),
        "direct_completion_queue_file": str(tmp_path / "completions.json"),
        "reed_closed_level": {"pocket": 0, "medium": 0},
        "output_active_high": {name: True for name in GPIOController.OUTPUTS},
        "enable_actuators": True, "output_polarity_verified": True,
        "hx711_baseline_wait_seconds": 0.02,
    }
    service = HardwareService(config, settings)
    service.gpio = GPIOController(
        simulation=True, closed_level={"pocket": 0, "medium": 0},
        active_high={name: True for name in GPIOController.OUTPUTS},
        max_hold_seconds=300, allow_outputs=True,
    )
    service.gpio.open()
    for door in ("pocket", "medium"):
        service.gpio.set_simulated_door(door, 0)
        service.gpio.doors[door].update(0, now=time.monotonic() + 0.1)
    service.ready = True
    service.esp.serial = object()
    service.esp.boot_id = "boot-direct"
    service.esp.last_seen = time.monotonic()
    service.esp.last_telemetry_at = service.esp.last_seen
    service.esp.telemetry_at = datetime.now(UTC).isoformat()
    slots = [
        {"code": f"P-{number:02d}", "ready": True, "fault": None,
         "present": mismatch and number == 1}
        for number in range(1, 9)
    ] + [
        {"code": f"M-{number:02d}", "ready": True, "fault": None,
         "present": False}
        for number in range(1, 5)
    ]
    for row in slots:
        row.update(grams=0.0, tare_ready=True, calibrated=True)
    service.esp.last_telemetry = {
        "v": 1, "type": "telemetry", "seq": 1,
        "uptime_ms": 100, "sensor_mode": "hx711", "slots": slots,
    }
    service._weight_monitor = service._new_weight_monitor(service.esp.last_telemetry)
    for seq in (2, 3):
        service.esp.last_telemetry["seq"] = seq
        service._weight_monitor.observe(service.esp.last_telemetry, service.esp.boot_id)
    return service, settings


def command(device_id: str, door: str, operation: str = "deposit") -> dict:
    result = {
        "id": str(uuid4()), "device_id": device_id,
        "action": f"pulse_{door}",
        "transport": "direct",
        "assigned_slot": "P-01" if door == "pocket" else "M-01",
        "expected_slots": [
            {"code": f"P-{number:02d}", "present": False} for number in range(1, 9)
        ] + [
            {"code": f"M-{number:02d}", "present": False} for number in range(1, 5)
        ],
    }
    assigned = result["assigned_slot"]
    for row in result["expected_slots"]:
        if row["code"] == assigned:
            row["present"] = operation == "retrieval"
    claims = {
        "v": 1, "jti": result["id"], "device_id": device_id,
        "unit_id": str(uuid4()), "workflow_id": str(uuid4()),
        "operation": operation, "door": door,
        "slot": result["assigned_slot"],
        "expected_slots": result["expected_slots"],
    }
    encoded = base64.urlsafe_b64encode(json.dumps(
        claims, sort_keys=True, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signature = base64.urlsafe_b64encode(hmac.new(
        TOKEN.encode(), encoded.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    result["grant"] = f"{encoded}.{signature}"
    return result


def set_door(service, door: str, state: str) -> None:
    level = 1 if state == "open" else 0
    now = time.monotonic()
    service.gpio.set_simulated_door(door, level)
    service.gpio.doors[door].update(level, now=now)
    service.gpio.doors[door].update(level, now=now + 0.1)
    service.record_door_changes()


async def feed_weight(service, payload, *, moved=True, count=4):
    """Feed distinct HX711 measurements through the actual Pi detector."""
    assigned = payload["assigned_slot"]
    initial = next(row["present"] for row in payload["expected_slots"]
                   if row["code"] == assigned)
    for _ in range(count):
        telemetry = copy.deepcopy(service.esp.last_telemetry)
        telemetry["seq"] += 1
        for row in telemetry["slots"]:
            row["present"] = None  # no raw firmware occupancy
            if row["code"] == assigned and moved:
                movement = 20.0 if assigned.startswith("M-") else 10.0
                row["grams"] = -movement if initial else movement
        service.esp.last_seen = time.monotonic()
        service.esp.last_telemetry_at = service.esp.last_seen
        service.esp.telemetry_at = datetime.now(UTC).isoformat()
        service.esp.last_telemetry = telemetry
        await service._observe_local_telemetry(telemetry)
    return telemetry


def rewrite_grant(payload: dict, **changes) -> dict:
    """Return a command whose grant is validly signed with changed claims."""
    encoded, _signature = payload["grant"].split(".", 1)
    claims = json.loads(base64.urlsafe_b64decode(
        encoded + "=" * (-len(encoded) % 4)))
    claims.update(changes)
    encoded = base64.urlsafe_b64encode(json.dumps(
        claims, sort_keys=True, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signature = base64.urlsafe_b64encode(hmac.new(
        TOKEN.encode(), encoded.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    return {**payload, "grant": f"{encoded}.{signature}"}


async def capture_guidance(service):
    sent = []

    async def send(message):
        sent.append(message)

    service.esp.send = send
    return sent


@pytest.mark.parametrize("door,pin", [("pocket", 27), ("medium", 23)])
def test_authorized_direct_unlock_holds_exact_gpio_once(tmp_path, door, pin):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    payload = command(device_id, door)

    async def exercise():
        first = await service.execute_direct_command(payload)
        await asyncio.sleep(0.4)
        second = await service.execute_direct_command(payload)
        return first, second

    first, second = asyncio.run(exercise())
    assert first == second
    assert first["status"] == "acked"
    assert first["code"] == "unlock_held"
    assert GPIOController.OUTPUTS[f"{door}_solenoid"] == pin
    assert service.gpio.outputs[f"{door}_solenoid"] is True
    other = "medium" if door == "pocket" else "pocket"
    assert service.gpio.outputs[f"{other}_solenoid"] is False
    assert service._last_unlock["deactivated_at"] is None


@pytest.mark.parametrize("door,pin", [("pocket", 27), ("medium", 23)])
@pytest.mark.parametrize("operation", ["deposit", "retrieval"])
@pytest.mark.parametrize("pi_clock_days", [-365, 365])
def test_direct_unlock_activates_with_pi_clock_far_from_api_clock(
    tmp_path, monkeypatch, door, pin, operation, pi_clock_days,
):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    payload = command(device_id, door, operation)
    assert "expires_at" not in payload
    encoded = payload["grant"].split(".", 1)[0]
    claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    assert "iat" not in claims and "exp" not in claims

    class SkewedPiClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=pi_clock_days)

    monkeypatch.setattr(hardware_service_module, "datetime", SkewedPiClock)
    result = asyncio.run(service.execute_direct_command(payload))
    assert result["status"] == "acked"
    assert GPIOController.OUTPUTS[f"{door}_solenoid"] == pin
    assert service.gpio.outputs[f"{door}_solenoid"] is True


def test_direct_replay_store_keeps_old_ids_beyond_previous_limit(tmp_path):
    device_id = str(uuid4())
    payload = command(device_id, "pocket")
    old_result = {"id": payload["id"], "status": "acked", "code": "unlock_held"}
    results = {payload["id"]: old_result}
    results.update({str(uuid4()): {"id": "placeholder"} for _ in range(300)})
    results = {key: {**value, "id": key} for key, value in results.items()}
    (tmp_path / "replay.json").write_text(json.dumps(results), encoding="utf-8")
    service, _settings = make_service(tmp_path, device_id)
    assert asyncio.run(service.execute_direct_command(payload)) == old_result
    assert service.gpio.outputs["pocket_solenoid"] is False


def test_corrupt_direct_replay_history_prevents_startup(tmp_path):
    (tmp_path / "replay.json").write_text("{", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Cannot safely load direct-command replay file"):
        make_service(tmp_path, str(uuid4()))


@pytest.mark.parametrize("door", ["pocket", "medium"])
def test_pi_ignores_legacy_expired_fields_on_signed_unlock(tmp_path, door):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    payload = command(device_id, door)
    payload = rewrite_grant(payload, iat=4_000_000_000, exp=1)
    payload["expires_at"] = "2000-01-01T00:00:00+00:00"
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    assert service.gpio.outputs[f"{door}_solenoid"] is True


def test_authorized_solenoid_unlock_beeps_immediately_not_on_reed_open(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "medium")

    service.record_door_changes()  # closed baseline, no beep at startup
    assert service.gpio.outputs["buzzer"] is False
    assert service._unlock_chime_until is None

    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    assert service.gpio.outputs["medium_solenoid"] is True
    assert service.gpio.outputs["buzzer"] is True  # before reed switch opens
    until = service._unlock_chime_until
    assert until is not None and 0 < until - time.monotonic() <= 0.65

    set_door(service, "medium", "open")
    assert service._unlock_chime_until == until  # reed must not retrigger chime

    service._unlock_chime_until = time.monotonic() - 0.1
    service._set_buzzer(False)
    assert service.gpio.outputs["buzzer"] is False
    set_door(service, "medium", "closed")
    assert service.gpio.outputs["buzzer"] is False


def test_failed_unlock_never_starts_chime(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    service.record_door_changes()
    set_door(service, "pocket", "open")
    result = asyncio.run(service.execute_direct_command(
        command(service.settings["device_id"], "pocket")))
    assert result["status"] == "failed"
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert service.gpio.outputs["buzzer"] is False
    assert service._unlock_chime_until is None


def test_unlock_chime_cannot_silence_an_active_wrong_item_alarm(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    until = service._unlock_chime_until
    service.record_door_changes()
    set_door(service, "pocket", "open")
    assert service.gpio.outputs["buzzer"] is True
    assert service._unlock_chime_until == until

    service._local_violations = {"P-02": "wrong_removal"}
    service._unlock_chime_until = time.monotonic() - 0.1
    service._set_buzzer(bool(service._local_violations))
    assert service.gpio.outputs["buzzer"] is True
    service._local_violations = {}
    service._set_buzzer(False)
    assert service.gpio.outputs["buzzer"] is False


def test_direct_endpoint_rejects_unauthenticated_command(tmp_path):
    device_id = str(uuid4())
    service, settings = make_service(tmp_path, device_id)
    app = create_app(service.config, settings)
    app.state_service = service
    with TestClient(app) as client:
        response = client.post("/v1/commands", json=command(device_id, "pocket"))
    assert response.status_code == 403


@pytest.mark.parametrize("condition", ["mismatch", "missing", "stale", "fault", "hx711_unready"])
@pytest.mark.parametrize("door", ["pocket", "medium"])
@pytest.mark.parametrize("operation", ["deposit", "retrieval"])
def test_direct_unlock_requires_ready_reference_before_solenoid(tmp_path, condition, door, operation):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id, mismatch=True)
    if condition == "missing":
        service.esp.last_telemetry = None
        service.esp.boot_id = None
        service.esp.serial = None
    elif condition == "stale":
        service.esp.last_telemetry_at = time.monotonic() - 10
    elif condition == "fault":
        service.esp.last_telemetry["slots"][0].update(ready=False, fault="disconnected")
    elif condition == "hx711_unready":
        service.esp.last_telemetry["slots"][0]["tare_ready"] = False
    result = asyncio.run(service.execute_direct_command(command(device_id, door, operation)))
    if (condition == "mismatch" or
            (condition in {"fault", "hx711_unready"} and door == "medium")):
        # HX711 absolute occupancy is never taken from firmware booleans.
        assert result["status"] == "acked"
        assert service.gpio.outputs[f"{door}_solenoid"]
    else:
        assert result["status"] == "failed"
        assert not service.gpio.outputs[f"{door}_solenoid"]
    other = "medium" if door == "pocket" else "pocket"
    assert not service.gpio.outputs[f"{other}_solenoid"]


def test_missing_monitoring_baseline_vetoes_gpio(tmp_path):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    service.esp.serial = None
    service.esp.last_telemetry = None
    payload = command(device_id, "pocket")
    payload["expected_slots"] = None
    payload = rewrite_grant(payload, expected_slots=None)
    result = asyncio.run(service.execute_direct_command(payload))
    assert result == {"id": payload["id"], "status": "failed", "code": "hx711_sensor_not_ready"}
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert service._local_operation is None


@pytest.mark.parametrize("door,slot,shift", [("medium", "M-03", 6.0),
                                             ("pocket", "P-02", 2.0)])
def test_logged_unstable_reference_rejects_unlock_until_quiet_samples(
        tmp_path, door, slot, shift):
    device_id = str(uuid4())
    service, _ = make_service(tmp_path, device_id)
    payload = command(device_id, door)
    payload["assigned_slot"] = slot
    payload = rewrite_grant(payload, slot=slot)
    telemetry = copy.deepcopy(service.esp.last_telemetry)
    telemetry["seq"] += 1
    next(row for row in telemetry["slots"] if row["code"] == slot)["grams"] = shift
    service.esp.last_telemetry = telemetry
    service._weight_monitor.observe(telemetry, service.esp.boot_id)
    result = asyncio.run(service.execute_direct_command(payload))
    assert result["code"] == "hx711_baseline_unstable"
    assert not service.gpio.outputs[f"{door}_solenoid"]
    assert service._local_operation is None
    for _ in range(2):
        telemetry["seq"] += 1
        service._weight_monitor.observe(telemetry, service.esp.boot_id)
    retry = command(device_id, door)
    retry["assigned_slot"] = slot
    retry = rewrite_grant(retry, slot=slot)
    assert asyncio.run(service.execute_direct_command(retry))["status"] == "acked"


@pytest.mark.parametrize("door,slot,operation", [
    ("pocket", "P-07", "retrieval"), ("pocket", "P-02", "retrieval"),
    ("medium", "M-03", "retrieval"), ("pocket", "P-05", "deposit"),
    ("medium", "M-01", "deposit")])
def test_unstable_preunlock_recovers_on_fresh_telemetry_without_duplicate_pulse(
        tmp_path, monkeypatch, door, slot, operation):
    device_id = str(uuid4())
    service, _ = make_service(tmp_path, device_id)
    service.settings["hx711_baseline_wait_seconds"] = 0.25
    captured = []
    monkeypatch.setattr(hardware_service_module, "log_event",
                        lambda event, **fields: captured.append({"event": event, **fields}))
    service._weight_monitor.slots[slot].settled_samples = 0
    payload = command(device_id, door, operation)
    payload["assigned_slot"] = slot
    for entry in payload["expected_slots"]:
        entry["present"] = operation == "retrieval" and entry["code"] == slot
    payload = rewrite_grant(payload, slot=slot, expected_slots=payload["expected_slots"])

    async def exercise():
        unlock = asyncio.create_task(service.execute_direct_command(payload))
        await asyncio.sleep(0.01)
        assert not unlock.done()
        assert not service.gpio.outputs[f"{door}_solenoid"]
        for _ in range(2):
            frame = copy.deepcopy(service.esp.last_telemetry)
            frame["seq"] += 1
            service.esp.last_telemetry = frame
            service.esp.last_telemetry_at = time.monotonic()
            await service._observe_local_telemetry(frame)
            await asyncio.sleep(0.005)
        result = await unlock
        assert result["status"] == "acked"
        assert service.gpio.outputs[f"{door}_solenoid"]
        assert service._hx_session is service._weight_monitor
        replay = await service.execute_direct_command(payload)
        assert replay == result
        assert sum(event["event"] == "solenoid_hold" and
                   event.get("state") == "activated" for event in captured) == 1

    asyncio.run(exercise())
    waits = [event for event in captured if event["event"] == "hx711_baseline_wait"]
    assert waits and waits[0]["slot"] == slot
    assert waits[0]["settled_samples"] == 0
    assert waits[0]["telemetry_age_ms"] is not None
    assert any(event["event"] == "hx711_baseline_ready" for event in captured)


def test_persistent_unstable_baseline_times_out_without_actuation_and_can_retry(tmp_path):
    device_id = str(uuid4())
    service, _ = make_service(tmp_path, device_id)
    service.settings["hx711_baseline_wait_seconds"] = 0.03
    service._weight_monitor.slots["P-07"].settled_samples = 0
    payload = command(device_id, "pocket", "retrieval")
    payload["assigned_slot"] = "P-07"
    for entry in payload["expected_slots"]:
        entry["present"] = entry["code"] == "P-07"
    payload = rewrite_grant(payload, slot="P-07", expected_slots=payload["expected_slots"])
    result = asyncio.run(service.execute_direct_command(payload))
    assert result["code"] == "hx711_baseline_unstable"
    assert not service.gpio.outputs["pocket_solenoid"]
    assert service._local_operation is None
    assert service.door_workflow.phase == "idle"
    assert {"id": payload["id"], "code": "hardware_not_ready"} in (
        service.snapshot()["pre_activation_hx711_rejections"])
    for _ in range(2):
        frame = copy.deepcopy(service.esp.last_telemetry)
        frame["seq"] += 1
        service.esp.last_telemetry = frame
        service._weight_monitor.observe(frame, service.esp.boot_id)
    retry = command(device_id, "pocket", "retrieval")
    retry["assigned_slot"] = "P-07"
    for entry in retry["expected_slots"]:
        entry["present"] = entry["code"] == "P-07"
    retry = rewrite_grant(retry, slot="P-07", expected_slots=retry["expected_slots"])
    assert asyncio.run(service.execute_direct_command(retry))["status"] == "acked"


def test_temporarily_unready_sensor_rejoins_idle_monitor_before_unlock(tmp_path):
    device_id = str(uuid4())
    service, _ = make_service(tmp_path, device_id)
    service.settings["hx711_baseline_wait_seconds"] = 0.25
    slot = next(row for row in service.esp.last_telemetry["slots"]
                if row["code"] == "P-07")
    slot["ready"] = False
    slot["fault"] = "temporarily_unready"
    service._weight_monitor = service._new_weight_monitor(service.esp.last_telemetry)
    assert "P-07" in service._weight_monitor.unavailable_slots
    payload = command(device_id, "pocket", "retrieval")
    payload["assigned_slot"] = "P-07"
    for entry in payload["expected_slots"]:
        entry["present"] = entry["code"] == "P-07"
    payload = rewrite_grant(payload, slot="P-07", expected_slots=payload["expected_slots"])

    async def exercise():
        unlock = asyncio.create_task(service.execute_direct_command(payload))
        await asyncio.sleep(0.005)
        assert not service.gpio.outputs["pocket_solenoid"]
        slot["ready"] = True
        slot["fault"] = None
        for _ in range(3):
            frame = copy.deepcopy(service.esp.last_telemetry)
            frame["seq"] += 1
            service.esp.last_telemetry = frame
            service.esp.last_telemetry_at = time.monotonic()
            await service._observe_local_telemetry(frame)
            await asyncio.sleep(0.005)
        assert (await unlock)["status"] == "acked"
        assert "P-07" in service._weight_monitor.slots
        assert service._weight_monitor.slots["P-07"].expected is True

    asyncio.run(exercise())


def test_second_authorization_cannot_unlock_while_first_waits(tmp_path):
    device_id = str(uuid4())
    service, _ = make_service(tmp_path, device_id)
    service.settings["hx711_baseline_wait_seconds"] = 0.2
    service._weight_monitor.slots["P-07"].settled_samples = 0
    first = command(device_id, "pocket", "retrieval")
    first["assigned_slot"] = "P-07"
    for entry in first["expected_slots"]:
        entry["present"] = entry["code"] == "P-07"
    first = rewrite_grant(first, slot="P-07", expected_slots=first["expected_slots"])
    second = command(device_id, "pocket", "retrieval")
    second["assigned_slot"] = "P-07"
    for entry in second["expected_slots"]:
        entry["present"] = entry["code"] == "P-07"
    second = rewrite_grant(second, slot="P-07", expected_slots=second["expected_slots"])

    async def exercise():
        one = asyncio.create_task(service.execute_direct_command(first))
        await asyncio.sleep(0.005)
        two = asyncio.create_task(service.execute_direct_command(second))
        for _ in range(2):
            frame = copy.deepcopy(service.esp.last_telemetry)
            frame["seq"] += 1
            service.esp.last_telemetry = frame
            service.esp.last_telemetry_at = time.monotonic()
            await service._observe_local_telemetry(frame)
            await asyncio.sleep(0.005)
        assert (await one)["status"] == "acked"
        assert (await two)["code"] in {"door_workflow_busy", "hardware_not_ready"}

    asyncio.run(exercise())
    assert service.gpio.outputs["pocket_solenoid"]
    assert len([event for event in service.events if event.get("kind") == "output_activated"]) == 1


@pytest.mark.parametrize(
    "mutation,expected_code",
    [
        ("invalid_signature", "invalid_unlock_grant"),
        ("wrong_device", "unlock_grant_claim_mismatch"),
        ("wrong_door", "unlock_grant_claim_mismatch"),
    ],
)
def test_pi_rejects_invalid_unlock_grants_without_gpio(tmp_path, mutation, expected_code):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    payload = command(device_id, "pocket")
    if mutation == "invalid_signature":
        payload["grant"] = payload["grant"][:-1] + (
            "A" if payload["grant"][-1] != "A" else "B")
    elif mutation == "wrong_device":
        payload = rewrite_grant(payload, device_id=str(uuid4()))
    else:
        payload = rewrite_grant(payload, door="medium")

    result = asyncio.run(service.execute_direct_command(payload))

    assert result["status"] == "failed"
    assert result["code"] == expected_code
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert service.gpio.outputs["medium_solenoid"] is False


def test_delayed_manual_open_recovers_without_releasing_gpio27(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    service.door_workflow.deadline = time.monotonic() - 1
    assert service.door_workflow.observe("closed") == "workflow_open_timeout"
    assert service.door_workflow.phase == "awaiting_open"
    assert service.door_workflow.fault is None
    assert service.gpio.outputs["pocket_solenoid"] is True
    assert service.door_workflow.observe("open") == "workflow_door_opened"
    assert service.door_workflow.phase == "awaiting_close"
    assert service.gpio.outputs["pocket_solenoid"] is True


def test_local_deposit_success_is_provisional_and_reversal_warns_until_corrected(
        tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["code"] == "unlock_held"
    assert service.gpio.outputs["pocket_solenoid"] is True
    # Fast-forward only the unlock acknowledgment; this test exercises the
    # independent, longer-lived wrong-item alarm, not the short unlock beep.
    service._unlock_chime_until = time.monotonic() - 0.1
    service._set_buzzer(False)

    async def exercise():
        sent = await capture_guidance(service)
        await service._refresh_guidance(force=True)
        assert sent[-1]["modes"]["P-01"] == "NORMAL_BLINK"
        await service._observe_local_presence("P-01", True)
        assert service._local_warning_snapshot()["provisional_success"] is True
        assert service._local_violations == {}
        assert service.gpio.outputs["pocket_solenoid"] is True
        await service._observe_local_presence("P-01", False)
        assert service._local_violations == {"P-01": "wrong_removal"}
        assert service.gpio.outputs["buzzer"] is True
        assert sent[-1]["modes"]["P-01"] == "SOS_BLINK"
        service.event("workflow_door_closed", payload["id"])
        assert service.gpio.outputs["pocket_solenoid"] is True
        assert service._local_violations == {"P-01": "wrong_removal"}
        await service._observe_local_presence("P-01", True)
        assert service._local_violations == {}
        assert service.gpio.outputs["buzzer"] is False
        assert sent[-1]["modes"]["P-01"] == "STEADY_ON"
        assert service.gpio.outputs["pocket_solenoid"] is True

    asyncio.run(exercise())
    updates = [row["snapshot"]["local_incident_updates"]
               for row in service._security_events]
    assert updates == [
        [{"slot": "P-01", "kind": "wrong_removal", "active": True}],
        [{"slot": "P-01", "kind": "wrong_removal", "active": False}],
    ]


def test_local_retrieval_reversal_and_multiple_wrong_slots_clear_independently(
        tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    service.settings["sensor_simulation_enabled"] = True
    payload = command(service.settings["device_id"], "pocket")
    payload["expected_slots"][0]["present"] = True
    payload["expected_slots"][8]["present"] = True
    service._start_local_operation(payload)

    async def exercise():
        sent = await capture_guidance(service)
        await service._observe_local_presence("P-01", False)
        assert service._local_provisional is True
        await service._observe_local_presence("P-01", True)
        await service._observe_local_presence("P-02", True)
        await service._observe_local_presence("M-01", False)
        assert service._local_violations == {
            "P-01": "wrong_placement", "P-02": "wrong_placement",
        }
        assert service._local_present["M-01"] is True
        assert all(sent[-1]["modes"][slot] == "SOS_BLINK"
                   for slot in ("P-01", "P-02"))
        await service._observe_local_presence("P-02", False)
        assert "P-02" not in service._local_violations
        assert set(service._local_violations) == {"P-01"}
        await service._observe_local_presence("M-01", True)
        await service._observe_local_presence("P-01", False)
        assert service._local_violations == {}
        assert service._local_provisional is True

    asyncio.run(exercise())


def test_local_security_queue_survives_backend_outage(tmp_path, monkeypatch):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    service._start_local_operation(payload)
    service.credential = "credential"

    async def prepare():
        await capture_guidance(service)
        await service._observe_local_presence("P-02", True)

    asyncio.run(prepare())
    persisted = service._incident_queue_file.read_text(encoding="utf-8")
    assert '"wrong_placement"' in persisted

    attempts = []

    def unavailable(*_args):
        attempts.append(True)
        raise OSError("backend unavailable")

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", unavailable)

    async def exercise():
        task = asyncio.create_task(service._direct_event_loop())
        try:
            async with asyncio.timeout(1):
                while not attempts:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert len(service._security_events) == 1
    assert service._local_violations == {"P-02": "wrong_placement"}
    assert service.gpio.outputs["buzzer"] is True


@pytest.mark.parametrize("door,pin", [("pocket", 27), ("medium", 23)])
@pytest.mark.parametrize("operation", ["deposit", "retrieval"])
@pytest.mark.parametrize("bench", [False, True])
def test_correct_close_lowers_gpio_before_post_close_verification(
        tmp_path, door, pin, operation, bench):
    service, _settings = make_service(tmp_path, str(uuid4()))
    asyncio.run(capture_guidance(service))
    if bench:
        for row in service.esp.last_telemetry["slots"]:
            if row["code"] in {"P-06", "P-08", "M-02", "M-04"}:
                row.update(ready=False, tare_ready=False, fault="disabled", grams=None, present=None)
        service._weight_monitor = service._new_weight_monitor(service.esp.last_telemetry)
        for seq in (4, 5):
            service.esp.last_telemetry["seq"] = seq
            service._weight_monitor.observe(service.esp.last_telemetry, service.esp.boot_id)
    payload = command(service.settings["device_id"], door, operation)
    if operation == "retrieval":
        next(row for row in service.esp.last_telemetry["slots"]
             if row["code"] == payload["assigned_slot"])["present"] = True
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    assert GPIOController.OUTPUTS[f"{door}_solenoid"] == pin
    set_door(service, door, "open")
    assigned = payload["assigned_slot"]
    target = operation == "deposit"

    async def exercise():
        await feed_weight(service, payload)
        assert service._local_operation["phase"] == "item_verified"
        set_door(service, door, "closed")
        assert service._local_operation["phase"] == "door_closed"
        assert service.gpio.outputs[f"{door}_solenoid"] is False
        assert service._last_unlock["deactivated_at"] is not None
        assert service._local_warning_snapshot()["locally_completed"] is False
        assert service._local_warning_snapshot()["finalization_error"] == "LOCAL_SENSOR_VERIFICATION_PENDING"
        assert not any(row.get("durable") for row in service._direct_events)
        telemetry = await feed_weight(service, payload, count=4)
        await service._observe_local_telemetry(telemetry)
        assert await service._try_local_completion(telemetry) is True

    asyncio.run(exercise())
    assert service.gpio.outputs[f"{door}_solenoid"] is False
    assert service._local_operation["phase"] == "locally_completed"
    assert service._local_warning_snapshot()["sync_pending"] is True
    assert service._last_unlock["deactivated_at"] is not None
    persisted = json.loads(service._completion_queue_file.read_text(encoding="utf-8"))[0]["snapshot"]
    completion = persisted["local_completion"]
    assert completion["closed_at"] <= persisted["last_unlock"]["deactivated_at"] <= completion["verified_at"]


def test_early_locked_pending_verification_does_not_upload_or_accept_new_unlock(tmp_path, monkeypatch):
    service, _ = make_service(tmp_path, str(uuid4()))
    asyncio.run(capture_guidance(service))
    payload = command(service.settings["device_id"], "pocket")
    asyncio.run(service.execute_direct_command(payload))
    set_door(service, "pocket", "open")
    asyncio.run(feed_weight(service, payload))
    set_door(service, "pocket", "closed")
    assert not service.gpio.outputs["pocket_solenoid"]
    service.credential = "credential"
    attempts = []
    monkeypatch.setattr("sauli_pi.hardware_service.request_json", lambda *_: attempts.append(True))

    async def exercise():
        task = asyncio.create_task(service._direct_event_loop())
        try:
            await asyncio.sleep(0.15)
            assert attempts == []
            new = await service.execute_direct_command(command(service.settings["device_id"], "medium"))
            assert new["status"] == "failed"
            assert new["code"] == "door_workflow_busy"
            assert not service.gpio.outputs["medium_solenoid"]
            set_door(service, "pocket", "open")
            assert service._local_operation["phase"] == "fault"
            assert not service.gpio.outputs["pocket_solenoid"]
            assert not service._local_warning_snapshot()["locally_completed"]
            set_door(service, "pocket", "closed")
            frame = await feed_weight(service, payload, count=4)
            assert not await service._try_local_completion(frame)
            assert service._local_operation["phase"] == "fault"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(exercise())


def test_backend_outage_after_local_completion_keeps_gpio_low_and_event_durable(
        tmp_path, monkeypatch):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    asyncio.run(service.execute_direct_command(payload))
    set_door(service, "pocket", "open")

    async def complete():
        await feed_weight(service, payload)
        set_door(service, "pocket", "closed")
        telemetry = await feed_weight(service, payload, count=4)
        await service._observe_local_telemetry(telemetry)
        await service._try_local_completion(telemetry)

    asyncio.run(complete())
    service.credential = "credential"
    attempts = []

    def unavailable(*_args):
        attempts.append(True)
        raise OSError("backend unavailable")

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", unavailable)

    async def exercise():
        task = asyncio.create_task(service._direct_event_loop())
        try:
            async with asyncio.timeout(1):
                while not attempts:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert any(row.get("durable") for row in service._direct_events)
    restarted, _ = make_service(tmp_path, service.settings["device_id"])
    assert restarted._local_warning_snapshot()["locally_completed"] is True
    assert any(row.get("durable") for row in restarted._direct_events)

    uploads = []

    def synchronized(_origin, path, payload, _credential):
        uploads.append((path, payload))
        return {"phase": "completed", "finalized": True}

    async def discard_uart(_message):
        return None

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", synchronized)
    restarted.credential = "credential"
    restarted.esp.send = discard_uart

    async def synchronize():
        task = asyncio.create_task(restarted._direct_event_loop())
        try:
            async with asyncio.timeout(1):
                while restarted._direct_events:
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(synchronize())
    assert len(uploads) == 1
    assert restarted._local_operation is None
    assert json.loads(restarted._completion_queue_file.read_text(encoding="utf-8")) == []


def test_direct_event_uploader_never_calls_backend_while_gate_is_high(
        tmp_path, monkeypatch):
    service, _settings = make_service(tmp_path, str(uuid4()))
    service.credential = "credential"
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    service._direct_events.clear()
    service._queue_direct_event(service._direct_event_snapshot())
    attempts = []

    def record_attempt(*_args):
        attempts.append(True)
        return {"phase": "awaiting_door_open", "finalized": False}

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", record_attempt)

    async def exercise():
        task = asyncio.create_task(service._direct_event_loop())
        try:
            await asyncio.sleep(0.15)
            assert attempts == []
            assert service.gpio.outputs["pocket_solenoid"] is True
            service._abort_workflow("operator_abort")
            async with asyncio.timeout(1):
                while not attempts:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert attempts == [True]


def test_solenoid_hold_limit_aborts_safely_and_closed_retry_can_reauthorize(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    service.gpio._solenoid_started["pocket"] = time.monotonic() - 301
    assert service.gpio.hold_limit_exceeded("pocket") is True
    service._abort_workflow("solenoid_hold_timeout")
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert service.door_workflow.fault == "solenoid_hold_timeout"
    # A retry needs a fresh quiet reference after the aborted transaction.
    service._weight_monitor.detach()
    for seq in (4, 5):
        service.esp.last_telemetry["seq"] = seq
        service._weight_monitor.observe(service.esp.last_telemetry, service.esp.boot_id)
    retry = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(retry))["status"] == "acked"
    assert service.gpio.outputs["pocket_solenoid"] is True


def test_close_event_freezes_pre_close_telemetry_for_freshness_proof(tmp_path):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    payload = command(device_id, "pocket")
    asyncio.run(service.execute_direct_command(payload))
    set_door(service, "pocket", "open")
    service.esp.last_telemetry["seq"] = 10
    service._direct_events.clear()

    set_door(service, "pocket", "closed")
    service.esp.last_telemetry["seq"] = 11

    queued = service._direct_events[0]["snapshot"]
    assert queued["esp"]["telemetry"]["seq"] == 10
    assert service.snapshot()["esp"]["telemetry"]["seq"] == 11
    assert service._completion_snapshot_pending is True
    assert service._local_operation["close_seq"] == 10


def test_post_close_snapshot_recovers_with_new_esp_boot_id(tmp_path):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    service._direct_events.clear()
    # A Pi restart loses the in-memory post-close flag. Direct mode's one-shot
    # boot recovery snapshot must still reach reconciliation.
    service._completion_snapshot_pending = False
    service._boot_recovery_snapshot_pending = True
    batches = ["hello", "telemetry"]
    sent = []

    async def read():
        if not batches:
            await asyncio.sleep(0.01)
            return []
        kind = batches.pop(0)
        service.esp.last_seen = time.monotonic()
        if kind == "hello":
            service.esp.boot_id = "boot-recovered"
            service.esp.last_telemetry = None
            service.esp.last_telemetry_at = 0
            service.esp.telemetry_at = None
            return [{"v": 1, "type": "hello", "boot_id": "boot-recovered"}]
        service.esp.last_telemetry = {
            "v": 1, "type": "telemetry", "seq": 1,
            "uptime_ms": 10, "slots": [],
        }
        service.esp.last_telemetry_at = service.esp.last_seen
        service.esp.telemetry_at = datetime.now(UTC).isoformat()
        return [service.esp.last_telemetry]

    async def send(message):
        sent.append(message)

    service.esp.read = read
    service.esp.send = send

    async def exercise():
        task = asyncio.create_task(service._esp_loop())
        try:
            async with asyncio.timeout(1):
                while not service._direct_events:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    queued = service._direct_events[0]["snapshot"]
    assert queued["esp"]["boot_id"] == "boot-recovered"
    assert queued["esp"]["telemetry"]["seq"] == 1
    assert service._completion_snapshot_pending is False
    assert service._boot_recovery_snapshot_pending is False
    assert any(message["type"] == "snapshot" for message in sent)


def test_pi_restart_requests_identity_from_already_running_esp(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    service.esp.serial = None
    service.esp.boot_id = None
    sent = []
    hello_sent = False

    def connect():
        service.esp.serial = object()

    async def send(message):
        sent.append(message)

    async def read():
        nonlocal hello_sent
        if not hello_sent and any(row.get("type") == "identify" for row in sent):
            hello_sent = True
            service.esp.boot_id = "boot-already-running"
            service.esp.last_seen = time.monotonic()
            return [{"v": 1, "type": "hello", "boot_id": "boot-already-running"}]
        await asyncio.sleep(0.01)
        return []

    service.esp.connect = connect
    service.esp.send = send
    service.esp.read = read

    async def exercise():
        task = asyncio.create_task(service._esp_loop())
        try:
            async with asyncio.timeout(1):
                while service.esp.boot_id != "boot-already-running":
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert sent[0] == {"v": 1, "type": "identify"}
    assert service.esp.boot_id == "boot-already-running"


def test_failed_finalization_requests_another_fresh_esp_snapshot(
        monkeypatch, tmp_path):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    service.credential = "device-credential"
    service._direct_events.append({"presence": None,
                                   "snapshot": service._direct_event_snapshot()})
    sent = []

    def request(_origin, path, _payload, _credential):
        assert path == "/api/hardware/workflow-event"
        return {"phase": "awaiting_door_close", "finalized": False,
                "needs_fresh_snapshot": True, "guidance": {}}

    async def send(message):
        sent.append(message)

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", request)
    service.esp.send = send

    async def exercise():
        task = asyncio.create_task(service._direct_event_loop())
        try:
            async with asyncio.timeout(1):
                while service._direct_events:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert service._completion_snapshot_pending is True
    assert {"v": 1, "type": "snapshot"} in sent


def test_direct_workflow_events_are_delivered_in_frozen_fifo_order(
        monkeypatch, tmp_path):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    service.credential = "device-credential"
    service._direct_events.clear()
    command_id = str(uuid4())
    service.esp.last_telemetry["seq"] = 20
    service.event("workflow_door_opened", command_id)
    service.esp.last_telemetry["seq"] = 21
    service.event("workflow_door_closed", command_id)
    delivered = []

    def request(_origin, _path, payload, _credential):
        delivered.append(payload["snapshot"])
        return {"phase": "door_open", "finalized": False, "guidance": {}}

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", request)

    async def exercise():
        task = asyncio.create_task(service._direct_event_loop())
        try:
            async with asyncio.timeout(1):
                while service._direct_events:
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert [snapshot["esp"]["telemetry"]["seq"] for snapshot in delivered] == [20, 21]
    assert delivered[0]["events"][0]["kind"] == "workflow_door_opened"
    assert delivered[1]["events"][0]["kind"] == "workflow_door_closed"



def test_reopened_reed_after_local_completion_never_generates_second_record(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    set_door(service, "pocket", "open")

    async def complete():
        await feed_weight(service, payload)
        set_door(service, "pocket", "closed")
        telemetry = await feed_weight(service, payload, count=4)
        assert await service._try_local_completion(telemetry)
        return [row for row in service._direct_events if row.get("durable")]

    rows = asyncio.run(complete())
    assert len(rows) == 1
    original = rows[0]["snapshot"]["local_completion"]
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert service._last_unlock["status"] == "completed"
    assert service._local_operation["phase"] == "locally_completed"
    set_door(service, "pocket", "open")
    set_door(service, "pocket", "closed")
    assert service._local_operation["phase"] == "locally_completed"
    assert service._completion_snapshot_pending is False
    assert len([row for row in service._direct_events if row.get("durable")]) == 1
    assert not service._queue_direct_event(rows[0]["snapshot"], durable=True) is False
    assert len([row for row in service._direct_events if row.get("durable")]) == 1
    assert service._direct_events[0]["snapshot"]["local_completion"] == original
    assert len(json.loads(service._completion_queue_file.read_text())) == 1


def test_review_response_preserves_proven_local_completion_and_gate_low(tmp_path, monkeypatch):
    service, _settings = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    set_door(service, "pocket", "open")

    async def complete():
        await feed_weight(service, payload)
        set_door(service, "pocket", "closed")
        telemetry = await feed_weight(service, payload, count=4)
        assert await service._try_local_completion(telemetry)

    asyncio.run(complete())
    service.credential = "credential"
    results = []

    def review(*_args):
        results.append(True)
        return {"phase": "requires_review", "finalized": False,
                "reason": "TRANSACTION_NOT_FOUND"}

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", review)

    async def exercise():
        task = asyncio.create_task(service._direct_event_loop())
        try:
            async with asyncio.timeout(1):
                while service._finalization_error != "TRANSACTION_NOT_FOUND":
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert results
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert service._local_operation["phase"] == "locally_completed"
    assert service._last_unlock["status"] == "completed"
    assert service.door_workflow.phase == "completed"
    assert len(json.loads(service._completion_queue_file.read_text())) == 1


def test_operator_simulation_is_disabled_by_default_and_requires_open_reed(tmp_path):
    from fastapi import HTTPException
    from sauli_pi.hardware_service import SimulatedPresence

    device_id = str(uuid4())
    service, settings = make_service(tmp_path, device_id)
    payload = command(device_id, "pocket", "deposit")
    workflow_id = json.loads(base64.urlsafe_b64decode(
        payload["grant"].split(".")[0] + "=="))["workflow_id"]
    change = SimulatedPresence(workflow_id=workflow_id, assigned_slot="P-01",
                               slot="P-01", action="target")
    with pytest.raises(HTTPException) as denied:
        asyncio.run(service.simulate_presence(change))
    assert denied.value.status_code == 404

    settings["sensor_simulation_enabled"] = True
    assert asyncio.run(service.handle_command(payload))["status"] == "acked"
    with pytest.raises(HTTPException) as closed:
        asyncio.run(service.simulate_presence(change))
    assert closed.value.status_code == 409
    set_door(service, "pocket", "open")
    wrong_workflow = SimulatedPresence(workflow_id=uuid4(), assigned_slot="P-01",
                                      slot="P-01", action="target")
    with pytest.raises(HTTPException) as mismatch:
        asyncio.run(service.simulate_presence(wrong_workflow))
    assert mismatch.value.status_code == 409
    with pytest.raises(HTTPException) as other_bank:
        asyncio.run(service.simulate_presence(SimulatedPresence(
            workflow_id=workflow_id, assigned_slot="P-01", slot="M-01", action="disturb")))
    assert other_bank.value.status_code == 409


def test_operator_simulation_uses_pi_warning_and_postclose_rules(tmp_path):
    from sauli_pi.hardware_service import SimulatedPresence
    device_id = str(uuid4())
    service, settings = make_service(tmp_path, device_id)
    settings["sensor_simulation_enabled"] = True
    # Mock UART delivery, otherwise a real Serial.write on the test sentinel
    # intentionally tears down its connection during guidance refresh.
    async def mock_send(_message):
        pass
    service.esp.send = mock_send
    # The boot-tared P-02 reading does not imply occupancy; the signed retrieval says it is occupied.
    payload = command(device_id, "pocket", "retrieval")
    payload["assigned_slot"] = "P-02"
    payload["expected_slots"][0]["present"] = False
    payload["expected_slots"][1]["present"] = True
    payload["expected_slots"][2]["present"] = True  # P-03 contains a different item.
    # Regenerate a signed authorization that matches the requested P-02 slot.
    payload = rewrite_grant(payload, slot="P-02", expected_slots=payload["expected_slots"])
    claims = json.loads(base64.urlsafe_b64decode(payload["grant"].split(".")[0] + "=="))
    workflow_id = claims["workflow_id"]
    assert asyncio.run(service.handle_command(payload))["status"] == "acked"
    set_door(service, "pocket", "open")
    assert service._simulated_presence["P-02"] is True

    def press(slot, action):
        return asyncio.run(service.simulate_presence(SimulatedPresence(
            workflow_id=workflow_id, assigned_slot="P-02", slot=slot, action=action)))

    assert press("P-03", "disturb")["warning"]["active"] is True
    assert service._local_violations == {"P-03": "wrong_removal"}
    assert press("P-03", "restore")["warning"]["active"] is False
    assert press("P-02", "target")["warning"]["provisional_success"] is True
    assert service._simulated_presence["P-02"] is False
    physical = service.esp.last_telemetry
    assert physical["slots"][1]["present"] is False  # Pi never writes ESP frames
    # The mock GPIO setup does not run the live serial reader; refresh the
    # telemetry freshness timestamp before inspecting the public Pi snapshot.
    service.esp.last_telemetry_at = time.monotonic()
    snap = service.snapshot()
    assert snap["sensor_simulation_active"] is True
    assert snap["esp"]["telemetry"]["slots"][1]["present"] is False
    # Finish only after actual door closure and a fresh ESP sequence.
    set_door(service, "pocket", "closed")
    telemetry = asyncio.run(feed_weight(service, payload, moved=False, count=4))
    evidence, error = service._local_completion_evidence(telemetry)
    assert error is None and evidence["sensor_source"] == "operator_simulation"
    assert evidence["observed_slots"]["P-02"] is False


def test_operator_simulated_deposit_warns_then_recovers_without_bypassing_reed(tmp_path):
    from fastapi import HTTPException
    from sauli_pi.hardware_service import SimulatedPresence
    device_id = str(uuid4())
    service, settings = make_service(tmp_path, device_id)
    settings["sensor_simulation_enabled"] = True
    async def mock_send(_message):
        pass
    service.esp.send = mock_send
    payload = command(device_id, "medium", "deposit")
    claims = json.loads(base64.urlsafe_b64decode(payload["grant"].split(".")[0] + "=="))
    workflow_id = claims["workflow_id"]
    assert asyncio.run(service.handle_command(payload))["status"] == "acked"
    set_door(service, "medium", "open")

    def press(slot, action):
        return asyncio.run(service.simulate_presence(SimulatedPresence(
            workflow_id=workflow_id, assigned_slot="M-01", slot=slot, action=action)))

    assert press("M-02", "disturb")["warning"]["active"] is True
    assert service._local_violations == {"M-02": "wrong_placement"}
    assert press("M-02", "restore")["warning"]["active"] is False
    assert press("M-01", "target")["warning"]["provisional_success"] is True
    # An open reed must not issue finalized evidence even after pressing success.
    evidence, reason = service._local_completion_evidence({**service.esp.last_telemetry, "seq": 2})
    assert evidence is None and reason == "LOCAL_WORKFLOW_NOT_CLOSED"
    set_door(service, "medium", "closed")
    telemetry = asyncio.run(feed_weight(service, payload, moved=False, count=4))
    evidence, reason = service._local_completion_evidence(telemetry)
    assert reason is None and evidence["observed_slots"]["M-01"] is True
    assert evidence["sensor_source"] == "operator_simulation"
    with pytest.raises(HTTPException):
        press("M-01", "undo_target")


def test_operator_wrong_lift_empty_slot_warns_and_blocks_until_restored(tmp_path):
    """A supervised cabinet demo can warn even if its other slots are empty."""
    from sauli_pi.hardware_service import SimulatedPresence

    device_id = str(uuid4())
    service, settings = make_service(tmp_path, device_id)
    settings["sensor_simulation_enabled"] = True
    sent = []

    async def mock_send(message):
        sent.append(message)

    service.esp.send = mock_send
    payload = command(device_id, "pocket", "retrieval")
    claims = json.loads(base64.urlsafe_b64decode(payload["grant"].split(".")[0] + "=="))
    workflow_id = claims["workflow_id"]
    assert payload["expected_slots"][1] == {"code": "P-02", "present": False}
    assert asyncio.run(service.handle_command(payload))["status"] == "acked"
    set_door(service, "pocket", "open")
    # Finish the unlock acknowledgment before testing warning restoration.
    service._unlock_chime_until = time.monotonic() - 0.1
    service._set_buzzer(False)

    def press(slot, action):
        return asyncio.run(service.simulate_presence(SimulatedPresence(
            workflow_id=workflow_id, assigned_slot="P-01", slot=slot, action=action)))

    wrong = press("P-02", "disturb")
    assert wrong["warning"]["active"] is True
    assert service._local_violations == {"P-02": "wrong_removal"}
    assert service._simulated_presence["P-02"] is False  # No invented item.
    assert any({"slot": "P-02", "kind": "wrong_removal", "active": True}
               in event["snapshot"].get("local_incident_updates", [])
               for event in service._security_events)  # Backend warning queued.
    assert service.gpio.outputs["buzzer"] is True
    assert any(msg.get("action") == "set_all_lights"
               and msg["modes"]["P-02"] == "SOS_BLINK" for msg in sent)

    # Genuine ESP telemetry must not silently clear the synthetic incident.
    asyncio.run(service._observe_local_telemetry(service.esp.last_telemetry))
    assert service._local_violations == {"P-02": "wrong_removal"}
    assert service.gpio.outputs["buzzer"] is True

    # Even a correct assigned-slot removal does not override the active warning.
    correct = press("P-01", "target")
    assert correct["warning"]["active"] is True
    assert service._local_provisional is True
    assert service._local_operation["phase"] != "item_verified"

    restored = press("P-02", "restore")
    assert restored["warning"]["active"] is False
    assert service._local_violations == {}
    assert service._simulated_wrong_lifts == set()
    assert any({"slot": "P-02", "kind": "wrong_removal", "active": False}
               in event["snapshot"].get("local_incident_updates", [])
               for event in service._security_events)  # Resolution queued.
    assert service.gpio.outputs["buzzer"] is False
    assert service._local_operation["phase"] == "item_verified"
    assert any(msg.get("action") == "set_all_lights"
               and msg["modes"]["P-02"] == "OFF" for msg in sent)


def test_hx711_unready_blocks_authorized_door(tmp_path):
    device_id = str(uuid4())
    service, _settings = make_service(tmp_path, device_id)
    readings = service.esp.last_telemetry["slots"]
    service.esp.last_telemetry.update(sensor_mode="hx711")
    for row in readings:
        row.update(ready=False, calibrated=False, tare_ready=False,
                   grams=None, present=None, fault="not_ready")
    payload = command(device_id, "medium")
    result = asyncio.run(service.execute_direct_command(payload))
    assert result["status"] == "failed"
    assert service.gpio.outputs["medium_solenoid"] is False
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert service._hx_session is None
    assert service._local_operation is None


def test_hx711_unready_door_still_requires_valid_signed_grant_and_closed_reed(tmp_path):
    service, _settings = make_service(tmp_path, str(uuid4()))
    service.esp.last_telemetry.update(sensor_mode="hx711")
    payload = command(service.settings["device_id"], "pocket")
    set_door(service, "pocket", "open")
    result = asyncio.run(service.execute_direct_command(payload))
    assert result["status"] == "failed"
    assert result["code"] == "door_not_closed"
    assert service.gpio.outputs["pocket_solenoid"] is False


@pytest.mark.parametrize("reported_mode", [None, "switch", "hx711"])
def test_raw_boolean_without_weight_change_cannot_finalize(tmp_path, reported_mode):
    service, _ = make_service(tmp_path, str(uuid4()))
    payload = command(service.settings["device_id"], "pocket")
    assert asyncio.run(service.execute_direct_command(payload))["status"] == "acked"
    set_door(service, "pocket", "open")
    frame = copy.deepcopy(service.esp.last_telemetry)
    frame["sensor_mode"] = reported_mode
    for seq in (2, 3):
        frame["seq"] = seq
        frame["slots"][0]["present"] = True
        asyncio.run(service._observe_local_telemetry(frame))
    assert not service._local_provisional
    set_door(service, "pocket", "closed")
    assert service._local_completion_evidence(frame)[0] is None
    assert service.gpio.outputs["pocket_solenoid"] is True
