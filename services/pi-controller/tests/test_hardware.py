"""Hardware boundaries must stay deterministic without claiming real pins."""

import asyncio
import json
import logging
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from sauli_pi.communication.esp32_serial import EspLink
from sauli_pi.communication.backend_client import DeviceApiError
from sauli_pi.communication.protocol import FrameDecoder, FrameError, encode_frame
from sauli_pi.config import Config
from sauli_pi.hardware.controller import DoorInput, GPIOController
from sauli_pi.led_diagnostics import LedDiagnostics, PENDING_LIMIT
from sauli_pi.hardware_service import (
    HardwareService,
    configure_logging,
    load_hardware,
)
from sauli_pi.workflows.door import DoorWorkflow


def hardware_log_events(caplog) -> list[dict]:
    return [json.loads(record.getMessage()) for record in caplog.records
            if record.name == "sauli.hardware" and record.levelno == logging.INFO]


@pytest.fixture
def hardware_caplog(caplog):
    logger = logging.getLogger("sauli.hardware")
    logger.addHandler(caplog.handler)
    previous_level = logger.level
    previous_propagate = logger.propagate
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield caplog
    finally:
        logger.removeHandler(caplog.handler)
        logger.setLevel(previous_level)
        logger.propagate = previous_propagate


def test_hardware_logger_has_single_journal_stream_handler(monkeypatch):
    logger = logging.Logger("test.sauli.hardware")
    monkeypatch.setattr("sauli_pi.hardware_service.LOG", logger)
    configure_logging()
    configure_logging()
    assert logger.level == logging.INFO
    assert logger.propagate is False
    assert len(logger.handlers) == 1
    assert isinstance(logger.handlers[0], logging.StreamHandler)


def test_frames_handle_partial_combined_boot_chatter_and_oversize():
    decoder = FrameDecoder()
    first = encode_frame({"v": 1, "type": "ping", "seq": 1})
    second = encode_frame({"v": 1, "type": "pong", "seq": 1})
    assert decoder.feed(b"ESP-ROM:boot\n" + first[:5]) == []
    assert [m["type"] for m in decoder.feed(first[5:] + second)] == ["ping", "pong"]
    assert decoder.dropped == 1
    assert decoder.feed(b"x" * 4097) == []
    assert decoder.dropped == 2
    with pytest.raises(FrameError):
        encode_frame({"v": 2, "type": "ping"})


def test_serial_write_failure_disconnects_without_stopping_reconnect_loop():
    class BrokenSerial:
        def write(self, _payload):
            raise OSError("device disconnected")

        def close(self):
            raise OSError("device already gone")

    link = EspLink()
    link.serial = BrokenSerial()
    with pytest.raises(ConnectionError, match="serial write failed"):
        asyncio.run(link.send({"v": 1, "type": "ping", "seq": 1}))
    assert link.serial is None
    assert link.snapshot()["connection"] == "offline"
    assert link.snapshot()["error"] == "serial_write_failed"


def test_short_uart_write_is_failure_not_a_sent_command():
    class ShortSerial:
        def write(self, payload):
            return len(payload) - 1

        def close(self):
            pass

    link = EspLink()
    link.serial = ShortSerial()
    with pytest.raises(ConnectionError, match="serial write failed"):
        asyncio.run(link.send({"v": 1, "type": "ping", "seq": 1}))
    assert link.serial is None and link.error == "serial_write_failed"


def test_uart_reads_use_short_timeout_and_keep_partial_frame_decoder(monkeypatch):
    opened = []

    def open_serial(*_args, **kwargs):
        opened.append(kwargs)
        return object()

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=open_serial))
    link = EspLink()
    link.connect()
    assert opened[0]["timeout"] == 0.05
    assert link.decoder.feed(b'{"v":1,"type":') == []
    assert link.decoder.feed(b'"ack","id":"x"}\n')[0]["type"] == "ack"


def test_partial_uart_frames_are_marked_as_progress_without_waiting_for_next_sample():
    class Frames:
        chunks = [b'{"v":1,"type":', b'"ack","id":"x"}\n', b'']

        def read(self, _size):
            return self.chunks.pop(0)

    async def exercise():
        link = EspLink()
        link.serial = Frames()
        assert await link.read() == []
        assert link.last_read_had_bytes
        assert (await link.read())[0]["type"] == "ack"
        assert link.last_read_had_bytes
        assert await link.read() == []
        assert not link.last_read_had_bytes

    asyncio.run(exercise())


def test_led_diagnostics_records_ack_latency_and_bounds_missing_acks(monkeypatch):
    emitted = []
    diagnostics = LedDiagnostics(lambda event, **fields: emitted.append({"event": event, **fields}), True)
    diagnostics.sent("door-1", "set_door_states", 1.0, 1.01,
                     doors={"pocket": "open", "medium": "closed"})
    monkeypatch.setattr("sauli_pi.led_diagnostics.time.monotonic", lambda: 1.08)
    diagnostics.acknowledge({"type": "ack", "id": "door-1", "code": "door_states_updated"})
    assert emitted[-1]["latency_ms"] == 80.0
    assert emitted[-1]["event"] == "led_command_ack"
    for index in range(PENDING_LIMIT + 1):
        diagnostics.sent(f"guidance-{index}", "set_all_lights", 2.0, 2.01)
    assert len(diagnostics.pending) == 1
    assert any(row["event"] == "led_command_superseded" for row in emitted)
    diagnostics.acknowledge({"type": "ack", "id": {}, "code": []})
    assert len(diagnostics.pending) == 1
    monkeypatch.setattr("sauli_pi.led_diagnostics.time.monotonic", lambda: 8.0)
    diagnostics.acknowledge({"type": "ack", "id": "missing", "code": "lights_updated"})
    assert not diagnostics.pending
    assert any(row.get("reason") == "ack_timeout" for row in emitted)


def test_late_led_ack_is_recorded_as_ack_not_timeout(monkeypatch):
    emitted = []
    diagnostics = LedDiagnostics(lambda event, **fields: emitted.append({"event": event, **fields}), True)
    diagnostics.sent("late", "set_all_lights", 1.0, 1.01)
    monkeypatch.setattr("sauli_pi.led_diagnostics.time.monotonic", lambda: 6.1)
    diagnostics.acknowledge({"type": "ack", "id": "late", "code": "lights_updated"})
    assert emitted[-1]["event"] == "led_command_ack"
    assert emitted[-1]["late"] is True
    assert not any(row.get("reason") == "ack_timeout" for row in emitted)


def test_led_retry_reuses_id_and_stops_after_ack(tmp_path: Path):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.DRIVEN_OUTPUTS}}
    service = HardwareService(config, settings)
    service.esp.serial = object()
    sent = []

    async def send(message):
        sent.append(message)

    service.esp.send = send

    async def exercise():
        await service._send_door_states()
        entry = service._led_unacked["set_door_states"]
        for _ in range(4):
            entry["next_retry"] = 0
            await service._retry_led_commands()
        door_commands = [message for message in sent if message["action"] == "set_door_states"]
        assert len(door_commands) == 3  # initial send plus two bounded retries
        assert len({message["id"] for message in door_commands}) == 1
        await service._send_door_states()
        newest = service._led_unacked["set_door_states"]
        assert newest["message"]["id"] != entry["message"]["id"]
        newest["next_retry"] = time.monotonic() + 100
        service._led_unacked.pop("set_all_lights", None)
        await service._retry_led_commands()
        assert len([message for message in sent if message["action"] == "set_door_states"]) == 4

    asyncio.run(exercise())


def test_led_diagnostics_are_off_by_default():
    emitted = []
    diagnostics = LedDiagnostics(lambda event, **fields: emitted.append((event, fields)))
    diagnostics.transition("pocket", "closed", "open")
    diagnostics.sent("id", "set_all_lights", 1.0, 1.01)
    diagnostics.acknowledge({"type": "ack", "id": "id", "code": "lights_updated"})
    assert emitted == [] and not diagnostics.pending


def test_stale_telemetry_is_not_displayed_as_current_sensor_data():
    link = EspLink()
    link.serial = object()
    link.last_seen = time.monotonic()
    link.last_telemetry = {"type": "telemetry", "slots": [{"code": "P-01", "present": True}]}
    link.last_telemetry_at = link.last_seen - 6
    assert link.snapshot()["connection"] == "online"
    assert link.snapshot()["telemetry"] is None


def test_esp_reboot_invalidates_prior_sensor_snapshot():
    class Frames:
        def __init__(self):
            self.frames = [
                encode_frame({"v": 1, "type": "hello", "boot_id": "boot-a"}) +
                encode_frame({"v": 1, "type": "telemetry", "sensor_mode": "hx711", "seq": 7, "slots": []}),
                encode_frame({"v": 1, "type": "hello", "boot_id": "boot-b"}),
            ]

        def read(self, _size):
            return self.frames.pop(0)

    async def exercise():
        link = EspLink()
        link.serial = Frames()
        await link.read()
        assert link.snapshot()["telemetry"] is not None
        assert link.snapshot()["boot_id"] == "boot-a"
        await link.read()
        assert link.snapshot()["telemetry"] is None
        assert link.snapshot()["telemetry_at"] is None
        assert link.snapshot()["boot_id"] == "boot-b"

    asyncio.run(exercise())


def test_reed_polarity_and_debounce():
    door = DoorInput(closed_level=0, debounce_seconds=0.05)
    door.update(1, now=1.0)
    assert door.snapshot() == {"raw_level": 1, "door": "open"}
    door.update(0, now=2.0)
    assert door.snapshot() == {"raw_level": 0, "door": "open"}
    door.update(0, now=2.06)
    assert door.snapshot()["door"] == "closed"


def test_obsolete_bcm16_bcm20_light_gates_remain_high_impedance():
    gpio = GPIOController(
        simulation=True, closed_level={"pocket": 0, "medium": 0},
        active_high={name: True for name in GPIOController.DRIVEN_OUTPUTS},
    )
    assert GPIOController.OBSOLETE_HIGH_Z == {
        "pocket_light_gate": 16, "medium_light_gate": 20}
    assert not set(GPIOController.OBSOLETE_HIGH_Z) & set(GPIOController.DRIVEN_OUTPUTS)
    assert gpio.outputs["pocket_light_gate"] is False
    assert gpio.outputs["medium_light_gate"] is False
    with pytest.raises(ValueError, match="not allowlisted"):
        gpio.set_output("pocket_light_gate", True)


def test_pi_sends_both_reed_states_to_esp_over_existing_uart(tmp_path: Path):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation",
                "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {
                    name: True for name in GPIOController.DRIVEN_OUTPUTS}}
    service = HardwareService(config, settings)
    service.gpio.open()
    service.gpio.set_simulated_door("pocket", 0)
    service.gpio.doors["pocket"].update(0, now=time.monotonic() + 0.1)
    service.record_door_changes()
    sent = []

    async def send(message):
        sent.append(message)

    service.esp.send = send
    asyncio.run(service._send_door_states())
    assert len(sent) == 1
    assert sent[0]["type"] == "command"
    assert sent[0]["action"] == "set_door_states"
    assert sent[0]["doors"] == {"pocket": "closed", "medium": "open"}
    assert service._door_state_dirty is False


def test_debounced_door_command_precedes_guidance_and_logs_ack(
        monkeypatch, tmp_path: Path, hardware_caplog):
    monkeypatch.setenv("SAULI_LED_DIAGNOSTICS", "events")
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.DRIVEN_OUTPUTS}}
    service = HardwareService(config, settings)
    service.gpio.open()
    service.record_door_changes()
    service.gpio.set_simulated_door("pocket", 0)
    service.gpio.doors["pocket"].update(0, now=time.monotonic() + 0.1)
    service.record_door_changes()
    service.esp.serial = object()
    sent = []

    async def send(message):
        sent.append(message)

    service.esp.send = send
    modes = {**{f"P-{n:02d}": "OFF" for n in range(1, 9)},
             **{f"M-{n:02d}": "OFF" for n in range(1, 5)}}
    modes["M-01"] = "NORMAL_BLINK"

    async def exercise():
        await service._apply_guidance({"modes": modes})
        assert [row["action"] for row in sent] == ["set_door_states", "set_all_lights"]
        await service._apply_guidance({"modes": modes})
        assert len(sent) == 2

    asyncio.run(exercise())
    service._led_diagnostics.acknowledge({"type": "ack", "id": sent[0]["id"],
                                          "code": "door_states_updated"})
    service._led_diagnostics.acknowledge({"type": "ack", "id": sent[1]["id"],
                                          "code": "lights_updated"})
    events = hardware_log_events(hardware_caplog)
    assert any(row["event"] == "led_door_debounced" and row["door"] == "pocket"
               for row in events)
    assert [row["action"] for row in events if row["event"] == "led_command_sent"] == [
        "set_door_states", "set_all_lights"]
    assert len([row for row in events if row["event"] == "led_command_ack"]) == 2


def test_door_change_during_uart_write_is_not_lost(tmp_path: Path):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.DRIVEN_OUTPUTS}}
    service = HardwareService(config, settings)
    service.gpio.open()
    service.record_door_changes()
    service.esp.serial = object()
    sent = []

    async def send(message):
        sent.append(message)
        if message["action"] == "set_door_states" and len(sent) == 1:
            service.gpio.set_simulated_door("pocket", 0)
            service.gpio.doors["pocket"].update(0, now=time.monotonic() + 0.1)
            service.record_door_changes()

    service.esp.send = send

    async def exercise():
        await service._send_door_states()
        assert service._door_state_dirty
        assert [row["action"] for row in sent] == ["set_door_states"]
        await service._send_door_states()
        assert not service._door_state_dirty

    asyncio.run(exercise())
    assert sent[1]["doors"]["pocket"] == "closed"
    assert sent[2]["action"] == "set_all_lights"


def test_led_serial_failure_is_logged_without_clearing_pending_door_state(
        monkeypatch, tmp_path: Path, hardware_caplog):
    monkeypatch.setenv("SAULI_LED_DIAGNOSTICS", "events")
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.DRIVEN_OUTPUTS}}
    service = HardwareService(config, settings)
    service.esp.serial = object()

    async def broken_send(_message):
        raise ConnectionError("serial write failed")

    service.esp.send = broken_send
    asyncio.run(service._refresh_guidance(force=True))
    assert service._door_state_dirty
    assert any(row["event"] == "led_command_failed" and row.get("reason") == "serial_write_failed"
               for row in hardware_log_events(hardware_caplog))


def test_simulated_gpio_holds_one_solenoid_until_explicit_release():
    gpio = GPIOController(simulation=True, closed_level={"pocket": 0, "medium": 0},
                          active_high={name: True for name in GPIOController.OUTPUTS},
                          max_hold_seconds=10)
    gpio.open()
    gpio.activate_solenoid("pocket")
    assert gpio.outputs["pocket_solenoid"] is True
    with pytest.raises(ValueError, match="another_solenoid_active"):
        gpio.activate_solenoid("medium")
    assert gpio.hold_limit_exceeded("pocket", now=time.monotonic() + 11) is True
    assert gpio.deactivate_solenoid("pocket") is True
    assert gpio.outputs["pocket_solenoid"] is False
    gpio.close()
    with pytest.raises(ValueError):
        GPIOController(simulation=True, closed_level={"pocket": 0, "medium": 0},
                       active_high={name: True for name in GPIOController.OUTPUTS},
                       max_hold_seconds=2)


def test_simulation_rejects_real_command_and_expired_command(tmp_path: Path):
    device = str(uuid4())
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "device_id": device,
                "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS},
                "enable_actuators": True}
    service = HardwareService(config, settings)
    row = {"id": str(uuid4()), "device_id": device, "action": "pulse_pocket",
           "expires_at": (datetime.now(UTC) + timedelta(seconds=5)).isoformat()}
    assert asyncio.run(service.handle_command(row))["code"] == "simulation_mode"
    assert service.gpio.outputs["pocket_solenoid"] is False
    assert asyncio.run(service.handle_command(row))["code"] == "duplicate"
    row["id"] = str(uuid4())
    row["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    assert asyncio.run(service.handle_command(row))["code"] == "expired"


@pytest.mark.parametrize("door,pin", [("pocket", 27), ("medium", 23)])
def test_led_test_allowlist_pulses_only_selected_solenoid(
        tmp_path: Path, hardware_caplog, door: str, pin: int):
    device = str(uuid4())
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "real", "device_id": device,
                "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS},
                "enable_actuators": True, "output_polarity_verified": True,
                "solenoid_led_test_channel": door}
    service = HardwareService(config, settings)
    service.gpio = GPIOController(simulation=True,
                                  closed_level={"pocket": 0, "medium": 0},
                                  active_high={name: True for name in GPIOController.OUTPUTS},
                                  max_hold_seconds=300, allow_outputs=True)
    service.gpio.open()
    service.gpio.sample_inputs()
    service.gpio.set_simulated_door(door, 0)
    service.gpio.doors[door].update(0, now=time.monotonic() + 0.1)
    expiry = (datetime.now(UTC) + timedelta(seconds=5)).isoformat()
    other_door = "medium" if door == "pocket" else "pocket"

    async def exercise():
        denied = await service.handle_command({"id": str(uuid4()), "device_id": device,
                                               "action": f"pulse_{other_door}", "expires_at": expiry})
        assert denied["code"] == "test_channel_not_allowed"
        assert not service.gpio.outputs[f"{other_door}_solenoid"]
        accepted = await service.handle_command({"id": str(uuid4()), "device_id": device,
                                                 "action": f"pulse_{door}", "expires_at": expiry})
        assert accepted["code"] == "unlock_held"
        assert service.gpio.outputs[f"{door}_solenoid"] is True
        assert service.gpio.outputs[f"{other_door}_solenoid"] is False
        service._abort_workflow("test_complete")
        assert not service.gpio.outputs["pocket_solenoid"]
        assert not service.gpio.outputs["medium_solenoid"]

    asyncio.run(exercise())
    service.gpio.close()
    events = hardware_log_events(hardware_caplog)
    assert any(event["event"] == "command_failed" and
               event["code"] == "test_channel_not_allowed" for event in events)
    assert [(event["gpio"], event["state"]) for event in events
            if event["event"] == "solenoid_hold"] == [
                (pin, "activated"), (pin, "deactivated")]
    assert any(event["event"] == "command_completed" and
               event["code"] == "unlock_held" for event in events)


def test_main_light_and_buzzer_log_only_state_changes(tmp_path: Path, hardware_caplog):
    device = str(uuid4())
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "real", "device_id": device,
                "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS},
                "enable_actuators": True, "output_polarity_verified": True}
    service = HardwareService(config, settings)
    service.gpio = GPIOController(simulation=True,
                                  closed_level={"pocket": 0, "medium": 0},
                                  active_high={name: True for name in GPIOController.OUTPUTS},
                                  allow_outputs=True)
    service.gpio.open()
    expiry = (datetime.now(UTC) + timedelta(seconds=5)).isoformat()

    async def exercise():
        for action in ("capture_light_on", "capture_light_on", "capture_light_off",
                       "capture_light_on"):
            result = await service.handle_command({
                "id": str(uuid4()), "device_id": device, "action": action,
                "expires_at": expiry, "secret": "credential-never-log"})
            assert result["status"] == "acked"
        service._capture_light_off()
        service._set_buzzer(True)
        service._set_buzzer(True)
        service._set_buzzer(False)

    asyncio.run(exercise())
    service.gpio.close()
    outputs = [event for event in hardware_log_events(hardware_caplog)
               if event["event"] == "gpio_output"]
    assert [(event["gpio"], event["previous"], event["current"]) for event in outputs] == [
        (24, False, True), (24, True, False), (24, False, True),
        (24, True, False), (17, False, True), (17, True, False)]
    assert outputs[3]["reason"] == "automatic_off"
    assert "credential-never-log" not in hardware_caplog.text


def test_real_config_requires_enrolled_uuid_and_explicit_polarity(tmp_path: Path):
    file = tmp_path / "hardware.json"
    file.write_text('{"mode":"real","device_id":"not-a-uuid"}', encoding="utf-8")
    with pytest.raises(ValueError, match="enrolled device UUID"):
        load_hardware(file)
    file.write_text('{"mode":"simulation","enable_actuators":true}', encoding="utf-8")
    with pytest.raises(ValueError, match="polarity"):
        load_hardware(file)


def test_simulation_starts_without_device_credential(tmp_path: Path):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential-does-not-exist")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS}}
    service = HardwareService(config, settings)

    async def exercise():
        task = asyncio.create_task(service.run())
        await asyncio.sleep(0.02)
        assert service.ready is True
        assert service.credential is None
        assert service.backend == "unknown"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert service.ready is False
        assert not any(service.gpio.outputs.values())

    asyncio.run(exercise())


def test_reed_changes_are_recorded_after_debounce(tmp_path: Path, hardware_caplog):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS}}
    service = HardwareService(config, settings)
    service.gpio.open()
    service.record_door_changes()
    assert service.events == []
    pocket = service.gpio.doors["pocket"]
    pocket.update(0, now=1.0)
    service.record_door_changes()
    assert service.events == []
    pocket.update(0, now=1.1)
    service.record_door_changes()
    assert service.events[0]["kind"] == "pocket_door_closed"
    service.record_door_changes()
    assert [event for event in hardware_log_events(hardware_caplog)
            if event["event"] == "reed_transition"] == [
                {"event": "reed_transition", "door": "pocket", "gpio": 7,
                 "previous": "open", "current": "closed"}]


def test_door_workflow_requires_closed_door_and_observes_both_transitions():
    workflow = DoorWorkflow(open_timeout_seconds=2, close_timeout_seconds=5)
    with pytest.raises(ValueError, match="door_not_closed"):
        workflow.start(str(uuid4()), "pocket", "unknown")
    command_id = str(uuid4())
    workflow.start(command_id, "pocket", "closed")
    workflow.pulsing()
    workflow.pulse_finished(now=10)
    assert workflow.observe("closed", now=10.5) is None
    with pytest.raises(ValueError, match="door_workflow_busy"):
        workflow.start(str(uuid4()), "medium", "closed")
    assert workflow.observe("open", now=11) == "workflow_door_opened"
    assert workflow.observe("closed", now=12) == "workflow_door_closed"
    assert workflow.snapshot() == {"command_id": command_id, "door": "pocket",
                                   "phase": "completed", "fault": None}


def test_door_open_during_unlock_pulse_is_preserved():
    workflow = DoorWorkflow(open_timeout_seconds=2, close_timeout_seconds=5)
    command_id = str(uuid4())
    workflow.start(command_id, "pocket", "closed")
    workflow.pulsing()
    assert workflow.observe("open", now=10) == "workflow_door_opened"
    workflow.pulse_finished(now=10.2)
    assert workflow.snapshot()["phase"] == "awaiting_close"
    assert workflow.observe("closed", now=11) == "workflow_door_closed"
    assert workflow.snapshot()["command_id"] == command_id


def test_closed_reed_during_unlock_pulse_does_not_timeout():
    workflow = DoorWorkflow(open_timeout_seconds=2, close_timeout_seconds=5)
    workflow.start(str(uuid4()), "pocket", "closed")
    workflow.pulsing()
    assert workflow.observe("closed", now=10) is None
    assert workflow.snapshot()["phase"] == "pulsing"
    workflow.pulse_finished(now=10.2)
    assert workflow.observe("closed", now=10.5) is None
    assert workflow.snapshot()["phase"] == "awaiting_open"


def test_door_workflow_reports_delays_without_blocking_late_recovery():
    workflow = DoorWorkflow(open_timeout_seconds=2, close_timeout_seconds=5)
    workflow.start(str(uuid4()), "medium", "closed")
    workflow.pulse_finished(now=10)
    assert workflow.observe("closed", now=12) == "workflow_open_timeout"
    assert workflow.snapshot()["fault"] is None
    assert workflow.snapshot()["phase"] == "awaiting_open"
    assert workflow.observe("open", now=20) == "workflow_door_opened"
    assert workflow.observe("open", now=25) == "workflow_close_timeout"
    assert workflow.snapshot()["fault"] is None
    assert workflow.observe("closed", now=30) == "workflow_door_closed"
    aborting = DoorWorkflow(open_timeout_seconds=2, close_timeout_seconds=5,
                            open_timeout_policy="abort", close_timeout_policy="abort")
    aborting.start(str(uuid4()), "medium", "closed")
    aborting.pulse_finished(now=10)
    assert aborting.observe("closed", now=12) == "workflow_open_timeout"
    assert aborting.snapshot()["fault"] == "door_open_timeout"


def test_timing_config_rejects_invalid_values(tmp_path: Path):
    file = tmp_path / "hardware.json"
    file.write_text('{"mode":"simulation","telemetry_interval_seconds":0}', encoding="utf-8")
    with pytest.raises(ValueError, match="telemetry_interval_seconds"):
        load_hardware(file)
    file.write_text('{"mode":"simulation","telemetry_interval_seconds":0.5,'
                    '"telemetry_min_gap_seconds":0.75}', encoding="utf-8")
    with pytest.raises(ValueError, match="cannot exceed"):
        load_hardware(file)
    file.write_text('{"mode":"simulation"}', encoding="utf-8")
    assert load_hardware(file)["telemetry_interval_seconds"] == 0.5


def test_gpio_and_workflow_continue_during_blocked_heartbeat(monkeypatch, tmp_path: Path):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS},
                "gpio_sample_seconds": 0.02, "telemetry_interval_seconds": 0.05,
                "telemetry_min_gap_seconds": 0.02}
    service = HardwareService(config, settings)
    started = threading.Event()
    release = threading.Event()
    active = 0
    maximum = 0
    calls = []

    def slow_request(_origin, path, payload, _credential):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        calls.append((path, payload))
        started.set()
        release.wait(timeout=2)
        active -= 1
        return {"commands": []}

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", slow_request)

    async def exercise():
        service.gpio.open()
        level = [0]
        service.gpio.sample_inputs = lambda: service.gpio.doors["pocket"].update(level[0])
        service.gpio.doors["pocket"].update(0, now=time.monotonic() - 1)
        service.gpio.sample_inputs()
        service.record_door_changes()
        service.door_workflow.start("test-command", "pocket", "closed")
        service.door_workflow.close_timeout_policy = "abort"
        service.door_workflow.pulse_finished()
        sampler = asyncio.create_task(service._sample_loop())
        publisher = asyncio.create_task(service._publish_loop())
        try:
            assert await asyncio.to_thread(started.wait, 1)
            level[0] = 1
            deadline = time.monotonic() + 0.5
            while service.door_workflow.snapshot()["phase"] != "awaiting_close" and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert service.door_workflow.snapshot()["phase"] == "awaiting_close"
            assert any(event["kind"] == "pocket_door_open" for event in service.events)
            # A blocked backend cannot cause a second in-flight request.
            assert maximum == 1
            service.door_workflow.deadline = time.monotonic() - 1
            deadline = time.monotonic() + 0.2
            while service.door_workflow.snapshot()["phase"] != "fault" and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert service.door_workflow.snapshot()["fault"] == "door_close_timeout"
            release.set()
            await asyncio.sleep(0.1)
            assert any(event["kind"] == "workflow_door_opened" for event in service.events)
            assert any(any(e["kind"] == "pocket_door_open" for e in call[1]["snapshot"]["events"])
                       for call in calls if call[0] == "/api/hardware/heartbeat")
        finally:
            release.set()
            sampler.cancel()
            publisher.cancel()
            await asyncio.gather(sampler, publisher, return_exceptions=True)
            service.gpio.close()

    asyncio.run(exercise())
    assert maximum == 1


def test_failed_ack_is_retried_without_reexecuting_command(monkeypatch, tmp_path: Path, hardware_caplog):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS},
                "telemetry_interval_seconds": 0.05, "telemetry_min_gap_seconds": 0.02}
    service = HardwareService(config, settings)
    commands = [
        {"id": str(uuid4()), "created_at": "2026-11-09T12:00:02Z"},
        {"id": str(uuid4()), "created_at": "2026-11-09T12:00:01Z"},
    ]
    requests = []
    executions = []

    def fake_request(_origin, path, _payload, _credential):
        requests.append(path)
        if path == "/api/hardware/heartbeat":
            return {"commands": commands if requests.count(path) == 1 else []}
        if requests.count("/api/hardware/ack") == 1:
            from sauli_pi.communication.backend_client import DeviceApiError
            raise DeviceApiError("private-provider-response-never-log")
        return {"ok": True}

    async def fake_command(row):
        executions.append(row["id"])
        return {"id": row["id"], "status": "acked", "code": "pulse_completed"}

    monkeypatch.setattr("sauli_pi.hardware_service.request_json", fake_request)
    service.handle_command = fake_command

    async def exercise():
        task = asyncio.create_task(service._publish_loop())
        await asyncio.sleep(1.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    assert executions == [row["id"] for row in reversed(commands)]
    assert requests[:5] == ["/api/hardware/heartbeat", "/api/hardware/ack",
                            "/api/hardware/ack", "/api/hardware/ack", "/api/hardware/heartbeat"]
    events = hardware_log_events(hardware_caplog)
    assert len([event for event in events if event["event"] == "backend_communication_error"]) == 1
    assert [event["state"] for event in events if event["event"] == "backend_connection"] == [
        "online", "online"]
    assert [event["command_id"] for event in events
            if event["event"] == "command_acknowledgment"] == executions
    assert "private-provider-response-never-log" not in hardware_caplog.text


def test_silent_esp_read_does_not_block_gpio_sampling(tmp_path: Path):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "real", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS},
                "gpio_sample_seconds": 0.02}
    service = HardwareService(config, settings)
    service.esp.serial = object()
    reads = 0
    samples = 0

    async def silent_read():
        nonlocal reads
        reads += 1
        await asyncio.sleep(0.25)
        return []

    async def silent_send(_message):
        return None

    def sample():
        nonlocal samples
        samples += 1

    service.esp.read = silent_read
    service.esp.send = silent_send
    service.gpio.sample_inputs = sample

    async def exercise():
        sampler = asyncio.create_task(service._sample_loop())
        serial = asyncio.create_task(service._esp_loop())
        await asyncio.sleep(0.12)
        sampler.cancel()
        serial.cancel()
        await asyncio.gather(sampler, serial, return_exceptions=True)

    asyncio.run(exercise())
    assert reads == 1
    assert samples >= 4


def test_guidance_clears_lights_and_buzzer_on_invalid_or_lost_backend(tmp_path: Path):
    config = Config("https://api.example.test", "https://app.example.test", "KIOSK-A",
                    "SAULI-A", tmp_path / "credential")
    settings = {"mode": "simulation", "reed_closed_level": {"pocket": 0, "medium": 0},
                "output_active_high": {name: True for name in GPIOController.OUTPUTS},
                "enable_actuators": True}
    service = HardwareService(config, settings)
    service.gpio.allow_outputs = True
    service.esp.serial = object()
    sent = []

    async def send(message):
        sent.append(message)

    service.esp.send = send
    modes = {f"P-{number:02d}": "OFF" for number in range(1, 9)}
    modes.update({f"M-{number:02d}": "OFF" for number in range(1, 5)})
    modes["P-01"] = "NORMAL_BLINK"
    modes["P-02"] = "SOS_BLINK"

    async def exercise():
        await service._apply_guidance({"modes": modes, "buzzer": True})
        assert service.gpio.outputs["buzzer"] is True
        assert sent[-1]["modes"] == modes
        wrong_slot_modes = {**modes, "P-01": "OFF", "P-99": "SOS_BLINK"}
        wrong_slot_modes.pop("P-02")
        await service._apply_guidance({"modes": wrong_slot_modes, "buzzer": True})
        assert service.gpio.outputs["buzzer"] is False
        assert set(sent[-1]["modes"].values()) == {"OFF"}
        await service._apply_guidance({"modes": modes, "buzzer": True})
        await service._apply_guidance({"modes": {"P-01": "STEADY_ON"}})
        assert service.gpio.outputs["buzzer"] is False
        assert set(sent[-1]["modes"].values()) == {"OFF"}
        assert len(sent[-1]["modes"]) == 12
        await service._apply_guidance({"modes": modes, "buzzer": True})
        await service._clear_guidance()
        assert sent[-1]["modes"]["P-02"] == "OFF"

    asyncio.run(exercise())


def test_identify_frame_is_supported_for_repeatable_esp_boot_handshake():
    assert encode_frame({"v": 1, "type": "identify"}) == b'{"v":1,"type":"identify"}\n'


def test_retired_item_event_frames_and_non_hx_telemetry_are_not_presence():
    event = b'{"v":1,"type":"event","kind":"ITEM_PRESENT","present":true}\n'
    decoder = FrameDecoder()
    assert decoder.feed(event) == []
    assert decoder.dropped == 1

    class Frames:
        def read(self, _size):
            return encode_frame({"v": 1, "type": "telemetry", "sensor_mode": "switch",
                                 "seq": 1, "slots": [{"code": "P-01", "present": True}]})

    link = EspLink()
    link.serial = Frames()
    asyncio.run(link.read())
    assert link.snapshot()["telemetry"] is None
    assert link.error == "hx711_mode_required"


def test_legacy_transport_config_is_not_supported(tmp_path):
    file = tmp_path / "hardware.json"
    file.write_text('{"mode":"simulation","command_transport":"legacy"}')
    with pytest.raises(ValueError, match="HX711 requires direct"):
        load_hardware(file)
