"""Loopback diagnostics and outbound device telemetry, separate from browser launch."""

import argparse
import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sauli_pi.communication.backend_client import DeviceApiError, request_json
from sauli_pi.communication.esp32_serial import EspLink
from sauli_pi.config import Config, read_credential
from sauli_pi.hardware.controller import GPIOController
from sauli_pi.hx711_presence import (BENCH_DISABLED_SLOTS, HX711PresenceSession,
                                     slot_behind_door)
from sauli_pi.hx711_defaults import (MEDIUM_CHANGE_G, POCKET_CHANGE_G,
                                     RESTORE_G, SLOT_THRESHOLDS_G, STABLE_SAMPLES)
from sauli_pi.led_diagnostics import LedDiagnostics
from sauli_pi.weight_diagnostics import WeightDiagnostics
from sauli_pi.workflows.door import DoorWorkflow

LOG = logging.getLogger("sauli.hardware")
PRESENCE_SLOTS = {f"P-{number:02d}" for number in range(1, 9)} | {
    f"M-{number:02d}" for number in range(1, 5)}


class ExpectedSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^(P-0[1-8]|M-0[1-4])$")
    present: bool


class SimulatedPresence(BaseModel):
    """Operator-only logical test movement; no physical GPIO or ESP writes."""
    model_config = ConfigDict(extra="forbid")
    workflow_id: UUID
    assigned_slot: str = Field(pattern=r"^(P-0[1-8]|M-0[1-4])$")
    slot: str = Field(pattern=r"^(P-0[1-8]|M-0[1-4])$")
    action: Literal["target", "disturb", "restore", "undo_target"]


class DirectCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    device_id: UUID
    action: Literal["pulse_pocket", "pulse_medium", "capture_light_on", "capture_light_off"]
    expires_at: datetime | None = None
    transport: Literal["direct"]
    assigned_slot: str | None = Field(default=None, pattern=r"^(P-0[1-8]|M-0[1-4])$")
    expected_slots: list[ExpectedSlot] | None = Field(default=None, max_length=12)
    # Unlocks require this signed capability. Authenticated capture-light
    # commands are not door operations and remain backward compatible.
    grant: str | None = Field(default=None, min_length=80, max_length=8192)


def configure_logging() -> None:
    """Send controller events to stderr, which systemd captures in the journal."""
    LOG.setLevel(logging.INFO)
    if not LOG.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        LOG.addHandler(handler)
    LOG.propagate = False


def log_event(event: str, **fields: object) -> None:
    """Only call with explicitly selected, non-secret fields."""
    LOG.info("%s", json.dumps({"event": event, **fields}, sort_keys=True, separators=(",", ":")))


def load_hardware(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("mode") not in ("real", "simulation"):
        raise ValueError("Hardware mode must be explicitly real or simulation")
    value["sensor_simulation_enabled"] = value.get("sensor_simulation_enabled", False)
    if type(value["sensor_simulation_enabled"]) is not bool:
        raise ValueError("sensor_simulation_enabled must be true or false")
    if value["sensor_simulation_enabled"] and (value["mode"] != "real"
                                                or value.get("command_transport", "direct") != "direct"):
        raise ValueError("Sensor simulation requires real hardware in direct transport mode")
    # HX711 is the sole hardware item detector.
    for key, default, minimum, maximum in (
        ("hx711_pocket_change_threshold_g", POCKET_CHANGE_G, 3.0, 5.0),
        ("hx711_medium_change_threshold_g", MEDIUM_CHANGE_G, 3.0, 15.0),
        ("hx711_restore_threshold_g", RESTORE_G, 0.1, 3.0),
    ):
        number = value.get(key, default)
        if type(number) not in (int, float) or not minimum <= number <= maximum:
            raise ValueError(f"Invalid {key}")
        value[key] = float(number)
    if value["hx711_restore_threshold_g"] >= min(
        value["hx711_pocket_change_threshold_g"],
        value["hx711_medium_change_threshold_g"],
    ):
        raise ValueError("HX711 restore threshold must be below both change thresholds")
    stable = value.get("hx711_stable_telemetry_samples", STABLE_SAMPLES)
    if type(stable) is not int or not 2 <= stable <= 8:
        raise ValueError("Invalid hx711_stable_telemetry_samples")
    value["hx711_stable_telemetry_samples"] = stable
    baseline_wait = value.get("hx711_baseline_wait_seconds", 5.0)
    if type(baseline_wait) not in (int, float) or not 1.0 <= baseline_wait <= 5.0:
        raise ValueError("Invalid hx711_baseline_wait_seconds")
    value["hx711_baseline_wait_seconds"] = float(baseline_wait)
    overrides = value.get("hx711_slot_thresholds_g", SLOT_THRESHOLDS_G.copy())
    if (not isinstance(overrides, dict) or any(
            code not in PRESENCE_SLOTS or type(amount) not in (float, int)
            or not (3.0 <= amount <= 5.0 if code.startswith("P-")
                    else 3.0 <= amount <= 15.0)
            or amount <= value["hx711_restore_threshold_g"]
            for code, amount in overrides.items())):
        raise ValueError("Invalid hx711_slot_thresholds_g")
    value["hx711_slot_thresholds_g"] = overrides
    value["command_transport"] = value.get("command_transport", "direct")
    if value["command_transport"] != "direct":
        raise ValueError("HX711 requires direct command transport")
    if value.get("enable_actuators") and not value.get("output_polarity_verified"):
        raise ValueError("Verify output polarity before enabling actuators")
    test_channel = value.get("solenoid_led_test_channel")
    if test_channel not in (None, "pocket", "medium"):
        raise ValueError("solenoid_led_test_channel must be pocket, medium, or null")
    for key, default, minimum, maximum in (
        ("gpio_sample_seconds", 0.05, 0.02, 0.2),
        ("telemetry_interval_seconds", 0.5, 0.25, 30),
        ("telemetry_min_gap_seconds", 0.15, 0.1, 5),
        ("capture_light_max_seconds", 12, 3, 30),
        ("solenoid_max_hold_seconds", 300, 10, 900),
        ("door_open_timeout_seconds", 60, 5, 300),
        ("door_close_timeout_seconds", 120, 5, 600),
    ):
        try:
            number = float(value.get(key, default))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid {key}") from exc
        if not minimum <= number <= maximum:
            raise ValueError(f"{key} must be between {minimum} and {maximum}")
        value[key] = number
    for key in ("door_open_timeout_policy", "door_close_timeout_policy"):
        value[key] = value.get(key, "continue_waiting")
        if value[key] not in {"continue_waiting", "abort"}:
            raise ValueError(f"{key} must be continue_waiting or abort")
    if value["telemetry_min_gap_seconds"] > value["telemetry_interval_seconds"]:
        raise ValueError("telemetry_min_gap_seconds cannot exceed telemetry_interval_seconds")
    if value.get("mode") == "real":
        try:
            value["device_id"] = str(UUID(value["device_id"]))
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError("Real hardware requires the enrolled device UUID") from exc
        active_high = value.get("output_active_high") or {}
        if (active_high.get("pocket_solenoid") is not True
                or active_high.get("medium_solenoid") is not True):
            raise ValueError("Pocket and medium solenoids must be configured active-HIGH")
        if value["command_transport"] == "direct":
            token = value.get("direct_api_token")
            if not isinstance(token, str) or len(token) < 32:
                raise ValueError("Direct hardware transport requires a 32+ character API token")
            value.setdefault("direct_bind_host", "127.0.0.1")
            value.setdefault("direct_port", 8765)
            value.setdefault("direct_replay_file", "/var/lib/sauli/hardware-command-replay.json")
            value.setdefault("direct_incident_queue_file",
                             "/var/lib/sauli/hardware-incident-queue.json")
            value.setdefault("direct_completion_queue_file",
                             "/var/lib/sauli/hardware-completion-queue.json")
    return value


class HardwareService:
    def __init__(self, config: Config, settings: dict):
        self.config = config
        self.settings = settings
        self.gpio = GPIOController(
            simulation=settings["mode"] == "simulation",
            closed_level=settings["reed_closed_level"],
            active_high=settings["output_active_high"],
            max_hold_seconds=float(settings.get("solenoid_max_hold_seconds", 300)),
            allow_outputs=bool(settings.get("output_polarity_verified", False)))
        self.esp = EspLink(settings.get("esp_port", "/dev/serial0"),
                           int(settings.get("esp_baud", 115200)))
        self.backend = "unknown"
        self.events: list[dict] = []
        self._seen: set[str] = set()
        self._recent_commands: deque[str] = deque(maxlen=256)
        self._command_lock = asyncio.Lock()
        self._door_command_lock = asyncio.Lock()
        self._capture_command_lock = asyncio.Lock()
        self._telemetry_signal = asyncio.Event()
        replay_name = settings.get("direct_replay_file")
        self._replay_file = Path(replay_name) if replay_name else None
        self._command_results: dict[str, dict] = {}
        self._load_replay_results()
        self.credential: str | None = None
        self.ready = False
        self.fault: str | None = None
        self._ping_seq = 0
        self._last_door_states: dict[str, str] = {}
        self._last_raw_levels: dict[str, int | None] = {}
        self._door_state_dirty = True
        self._door_state_revision = 0
        self._last_door_state_sent = 0.0
        self._led_policy_lock = asyncio.Lock()
        # One current command per action; retries reuse its ID so firmware
        # duplicate suppression cannot restart the blink animation.
        self._led_unacked: dict[str, dict] = {}
        led_diagnostics_mode = os.getenv("SAULI_LED_DIAGNOSTICS", "off").lower()
        if led_diagnostics_mode not in {"off", "events"}:
            raise ValueError("SAULI_LED_DIAGNOSTICS must be off or events")
        self._led_diagnostics = LedDiagnostics(log_event, led_diagnostics_mode == "events")
        self._sequence = 0
        self._observed_at: str | None = None
        self._publish_signal = asyncio.Event()
        self._pending_acks: deque[dict] = deque()
        self._direct_events: deque[dict] = deque(maxlen=128)
        self._security_events: deque[dict] = deque(maxlen=64)
        self._direct_event_signal = asyncio.Event()
        self._completion_snapshot_pending = False
        self._boot_recovery_snapshot_pending = (
            settings.get("command_transport", "legacy") == "direct")
        self._last_unlock: dict | None = None
        incident_name = settings.get("direct_incident_queue_file")
        self._incident_queue_file = Path(incident_name) if incident_name else None
        completion_name = settings.get("direct_completion_queue_file")
        self._completion_queue_file = Path(completion_name) if completion_name else None
        self._local_operation: dict | None = None
        self._local_present: dict[str, bool] = {}
        # An explicit operator test overlay. Never active without a config opt-in.
        # Cleared at every new/synchronized workflow; does not touch ESP inputs.
        self._simulated_presence: dict[str, bool] = {}
        self._hx_session: HX711PresenceSession | None = None
        self._weight_monitor: HX711PresenceSession | None = None
        diagnostic_mode = os.getenv("SAULI_HX711_DIAGNOSTICS", "off").lower()
        self._weight_diagnostics = WeightDiagnostics(
            log_event, "events" if diagnostic_mode == "1" else diagnostic_mode)
        self._hx_monitor_error: str | None = None
        # Test-only wrong-lift incidents for empty alternative compartments.
        # These are warnings, NOT fabricated item-presence readings.
        self._simulated_wrong_lifts: set[str] = set()
        self._local_violations: dict[str, str] = {}
        self._local_provisional_ever = False
        self._local_provisional = False
        self._awaiting_backend_finalization = False
        self._finalization_error: str | None = None
        self._load_security_events()
        self._backend_guidance: dict[str, str] | None = None
        self._backend_buzzer = False
        self._last_guidance: dict | None = None
        self._last_guidance_sent = 0.0
        self._last_esp_connection = False
        self._esp_online = False
        self._buzzer_started: float | None = None
        # Short non-blocking acknowledgment after authorized solenoid activation.
        # An incident warning remains in control of the buzzer afterward.
        self._unlock_chime_until: float | None = None
        self._capture_light_deadline: float | None = None
        self._sample_seconds = float(settings.get("gpio_sample_seconds", 0.05))
        self._telemetry_seconds = float(settings.get("telemetry_interval_seconds", 0.5))
        self._min_gap_seconds = float(settings.get("telemetry_min_gap_seconds", 0.15))
        self.door_workflow = DoorWorkflow(
            open_timeout_seconds=float(settings.get("door_open_timeout_seconds", 60)),
            close_timeout_seconds=float(settings.get("door_close_timeout_seconds", 120)),
            open_timeout_policy=settings.get("door_open_timeout_policy", "continue_waiting"),
            close_timeout_policy=settings.get("door_close_timeout_policy", "continue_waiting"))
        self._load_direct_events()
        self.task: asyncio.Task | None = None

    @property
    def direct_mode(self) -> bool:
        return self.settings.get("command_transport", "legacy") == "direct"

    def _load_replay_results(self) -> None:
        if self._replay_file is None:
            return
        try:
            value = json.loads(self._replay_file.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("Invalid direct-command replay file")
            for command_id, result in value.items():
                UUID(command_id)
                if not isinstance(result, dict) or result.get("id") != command_id:
                    raise ValueError("Invalid direct-command replay entry")
                self._command_results[command_id] = result
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError("Cannot safely load direct-command replay file") from exc

    def _save_replay_results(self) -> bool:
        if self._replay_file is None:
            return True
        try:
            self._replay_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            pending = self._replay_file.with_suffix(self._replay_file.suffix + ".pending")
            pending.write_text(json.dumps(self._command_results, separators=(",", ":")),
                               encoding="utf-8")
            os.chmod(pending, 0o600)
            os.replace(pending, self._replay_file)
            return True
        except OSError:
            LOG.exception("Could not persist direct-command replay cache")
            return False

    def _load_security_events(self) -> None:
        if self._incident_queue_file is None:
            return
        try:
            rows = json.loads(self._incident_queue_file.read_text(encoding="utf-8"))
            if isinstance(rows, list):
                for row in rows[-64:]:
                    if isinstance(row, dict) and isinstance(row.get("snapshot"), dict):
                        self._security_events.append(row)
                if self._security_events:
                    self._direct_event_signal.set()
        except (OSError, ValueError, TypeError):
            self._security_events.clear()

    def _save_security_events(self) -> bool:
        if self._incident_queue_file is None:
            return True
        try:
            self._incident_queue_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            pending = self._incident_queue_file.with_suffix(
                self._incident_queue_file.suffix + ".pending")
            pending.write_text(json.dumps(list(self._security_events),
                                          separators=(",", ":")), encoding="utf-8")
            os.chmod(pending, 0o600)
            os.replace(pending, self._incident_queue_file)
            return True
        except OSError:
            LOG.exception("Could not persist direct security-event queue")
            return False

    def _load_direct_events(self) -> None:
        if self._completion_queue_file is None:
            return
        try:
            rows = json.loads(self._completion_queue_file.read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                return
            # A command has at most one immutable physical completion. Historical
            # queue files can contain duplicates from repeated reed transitions.
            seen_commands: set[str] = set()
            for row in rows[-32:]:
                snapshot = row.get("snapshot") if isinstance(row, dict) else None
                completion = snapshot.get("local_completion") if isinstance(snapshot, dict) else None
                if (isinstance(completion, dict) and completion.get("verified") is True
                        and isinstance(completion.get("command_id"), str)):
                    command_id = completion["command_id"]
                    if command_id in seen_commands:
                        LOG.warning("Ignoring duplicate persisted completion for command %s", command_id)
                        continue
                    seen_commands.add(command_id)
                    self._direct_events.append({"presence": None, "snapshot": snapshot,
                                                "durable": True})
            if self._direct_events:
                latest = self._direct_events[-1]["snapshot"]
                completion = latest["local_completion"]
                operation = completion.get("operation")
                expected = completion.get("expected_slots")
                present = completion.get("observed_slots")
                if (operation in {"deposit", "retrieval"}
                        and isinstance(expected, dict) and set(expected) == PRESENCE_SLOTS
                        and isinstance(present, dict) and set(present) == PRESENCE_SLOTS):
                    self._local_operation = {
                        "command_id": completion["command_id"],
                        "workflow_id": completion.get("workflow_id"),
                        "assigned_slot": completion.get("assigned_slot"),
                        "kind": operation,
                        "expected": expected,
                        "target_present": operation == "deposit",
                        "door": completion.get("door"),
                        "phase": "locally_completed",
                        "opened_at": completion.get("opened_at"),
                        "closed_at": completion.get("closed_at"),
                        "close_seq": completion.get("telemetry_sequence"),
                        "close_boot_id": completion.get("esp_boot_id"),
                    }
                    self._local_present = present
                    self._awaiting_backend_finalization = True
                    self._finalization_error = "SYNCHRONIZATION_PENDING"
                    self._last_unlock = latest.get("last_unlock")
                self._direct_event_signal.set()
        except (OSError, ValueError, TypeError, KeyError):
            self._direct_events.clear()

    def _save_direct_events(self) -> bool:
        if self._completion_queue_file is None:
            return True
        durable = [row for row in self._direct_events if row.get("durable") is True]
        try:
            self._completion_queue_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            pending = self._completion_queue_file.with_suffix(
                self._completion_queue_file.suffix + ".pending")
            pending.write_text(json.dumps(durable[-32:], separators=(",", ":")),
                               encoding="utf-8")
            os.chmod(pending, 0o600)
            os.replace(pending, self._completion_queue_file)
            return True
        except OSError:
            LOG.exception("Could not persist direct completion-event queue")
            return False

    def _queue_direct_event(self, snapshot: dict, *, durable: bool = False) -> bool:
        if durable:
            completion = snapshot.get("local_completion") or {}
            command_id = completion.get("command_id")
            if not isinstance(command_id, str):
                return False
            # Never create a second completion for the same physical operation.
            if any((entry.get("snapshot", {}).get("local_completion") or {}).get(
                    "command_id") == command_id for entry in self._direct_events
                    if entry.get("durable") is True):
                return True
        if len(self._direct_events) == self._direct_events.maxlen:
            if not durable:
                self.fault = "workflow_event_queue_full"
                return False
            # A verified completion must not be discarded behind transient
            # open/close snapshots; the completion itself contains their proof.
            removable = next((index for index, row in enumerate(self._direct_events)
                              if row.get("durable") is not True), None)
            if removable is None:
                self.fault = "completion_event_queue_full"
                return False
            del self._direct_events[removable]
        self._direct_events.append({"presence": None, "snapshot": snapshot,
                                    "durable": durable})
        if durable and not self._save_direct_events():
            self._direct_events.pop()
            self.fault = "completion_event_storage_unavailable"
            return False
        self._direct_event_signal.set()
        return True

    async def execute_direct_command(self, row: dict) -> dict:
        command_id = str(row.get("id", ""))
        async with self._command_lock:
            cached = self._command_results.get(command_id)
            if cached is not None:
                log_event("command_replayed", command_id=command_id,
                          status=cached.get("status"))
                return cached.copy()
            # Persist a fail-closed reservation before touching an output. A
            # process/power loss during the pulse can then never replay it.
            reservation = {"id": command_id, "status": "failed",
                           "code": "replay_state_unknown"}
            self._command_results[command_id] = reservation
            if not self._save_replay_results():
                result = {"id": command_id, "status": "failed",
                          "code": "replay_storage_unavailable"}
                self._command_results[command_id] = result
                return result
        # Baseline preparation can take five seconds. Keep replay-file writes
        # serialized, but let independent capture-light safety commands run.
        operation_lock = (self._door_command_lock if row.get("action") in
                          {"pulse_pocket", "pulse_medium"} else self._capture_command_lock)
        try:
            async with operation_lock:
                result = await self.handle_command(row)
        except asyncio.CancelledError:
            # Cancellation can occur only at an await before GPIO activation.
            # Persist a definitive no-actuation result for safe DB recovery.
            if not (self._last_unlock and self._last_unlock.get("command_id") == command_id
                    and self._last_unlock.get("activated_at")):
                async with self._command_lock:
                    self._command_results[command_id] = {
                        "id": command_id, "status": "failed", "code": "hx711_baseline_unstable"}
                    self._save_replay_results()
                log_event("command_failed", command_id=command_id,
                          code="hx711_baseline_unstable", reason="request_cancelled_before_activation")
            raise
        async with self._command_lock:
            self._command_results[command_id] = result.copy()
            self._save_replay_results()
            return result

    @staticmethod
    def _grant_decode(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    def _validate_unlock_grant(self, row: dict, door: str) -> dict:
        try:
            payload, supplied = row["grant"].split(".", 1)
            expected = base64.urlsafe_b64encode(hmac.new(
                self.settings["direct_api_token"].encode("utf-8"),
                payload.encode("ascii"), hashlib.sha256).digest()
            ).rstrip(b"=").decode("ascii")
            if not hmac.compare_digest(supplied, expected):
                raise ValueError("invalid_unlock_grant")
            claims = json.loads(self._grant_decode(payload))
            UUID(claims["jti"])
            UUID(claims["device_id"])
            UUID(claims["unit_id"])
            UUID(claims["workflow_id"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError, binascii.Error) as exc:
            raise ValueError("invalid_unlock_grant") from exc
        if claims.get("v") != 1:
            raise ValueError("invalid_unlock_grant")
        expected_rows = row.get("expected_slots")
        assigned = row.get("assigned_slot")
        operation = claims.get("operation")
        if (claims["jti"] != str(row.get("id"))
                or claims["device_id"] != str(self.settings.get("device_id"))
                or claims.get("door") != door
                or claims.get("slot") != assigned
                or operation not in {"deposit", "retrieval"}
                or claims.get("expected_slots") != expected_rows):
            raise ValueError("unlock_grant_claim_mismatch")
        return claims

    def _baseline_issue(self, door: str, assigned_slot: str) -> dict | None:
        telemetry = self.esp.snapshot().get("telemetry")
        last = self.esp.last_telemetry or {}
        monitor = self._weight_monitor
        age_ms = (round((time.monotonic() - self.esp.last_telemetry_at) * 1000, 1)
                  if self.esp.last_telemetry_at else None)
        shared = {"door": door, "assigned_slot": assigned_slot,
                  "telemetry_seq": last.get("seq"), "telemetry_age_ms": age_ms,
                  "monitor_seq": monitor.last_seq if monitor else None,
                  "boot_id_match": bool(monitor and monitor.boot_id == self.esp.boot_id)}
        if self.esp.boot_id is None or telemetry is None:
            return {**shared, "slot": assigned_slot, "reason": "telemetry_missing_or_stale",
                    "code": "hx711_sensor_not_ready"}
        if (monitor is None or monitor.invalid or monitor.boot_id != self.esp.boot_id
                or monitor.last_seq != last.get("seq")
                or monitor.partial_bench != self._uses_bench_mask(last)):
            return {**shared, "slot": assigned_slot, "reason": "monitor_not_synchronized",
                    "code": "hx711_baseline_unstable"}
        rows = {entry.get("code"): entry for entry in last.get("slots", [])
                if isinstance(entry, dict)}
        for code in sorted(PRESENCE_SLOTS):
            if code in BENCH_DISABLED_SLOTS or not slot_behind_door(code, door):
                continue
            state = monitor.slots.get(code)
            reading = rows.get(code)
            details = {**shared, "slot": code,
                       "settled_samples": state.settled_samples if state else None,
                       "required_samples": monitor.stable_samples,
                       "candidate": state.candidate if state else None,
                       "reference_delta_g": (round(state.last_reading - state.change_reference, 3)
                                             if state else None),
                       "sensor_fault": reading.get("fault") if reading else "missing"}
            if reading is None or not HX711PresenceSession._healthy(reading) or state is None:
                return {**details, "reason": "sensor_unready", "code": "hx711_sensor_not_ready"}
            if state.candidate is not None or state.settled_samples < monitor.stable_samples:
                return {**details, "reason": "unstable_resting_reference",
                        "code": "hx711_baseline_unstable"}
        return None

    def _validate_direct_unlock(self, row: dict, door: str, *, baseline: bool = True) -> None:
        if not self.ready:
            raise ValueError("hardware_not_ready")
        assigned_slot = row.get("assigned_slot")
        if (not isinstance(assigned_slot, str)
                or (door == "pocket" and not assigned_slot.startswith("P-"))
                or (door == "medium" and not assigned_slot.startswith("M-"))):
            raise ValueError("hardware_not_ready")
        # The four physically isolated bench positions must never be targeted.
        # Other slots' database occupancy is monitoring data, not a GPIO gate.
        if assigned_slot in BENCH_DISABLED_SLOTS:
            raise ValueError("hardware_not_ready")
        door_state = self.gpio.doors[door].snapshot()
        if door_state["door"] != "closed" or door_state["raw_level"] is None:
            raise ValueError("door_not_closed")
        if any(self.gpio.outputs[f"{name}_solenoid"] for name in ("pocket", "medium")):
            raise ValueError("hardware_not_ready")
        if (self._local_operation or {}).get("locked_on_close") and (
                self._local_operation or {}).get("phase") == "door_closed":
            # A closed, de-energized door can still have verification pending.
            # Never overwrite that operation with another physical unlock.
            raise ValueError("door_workflow_busy")
        if self.door_workflow.phase not in {"idle", "completed", "fault"}:
            raise ValueError("door_workflow_busy")
        if baseline:
            issue = self._baseline_issue(door, assigned_slot)
            if issue is not None:
                raise ValueError(issue["code"])

    async def _wait_for_baseline(self, row: dict, door: str) -> None:
        timeout = float(self.settings.get("hx711_baseline_wait_seconds", 5.0))
        deadline = time.monotonic() + timeout
        previous: tuple | None = None
        while True:
            # Recheck physical interlocks and signed authorization on every
            # wake. A door movement or expiring grant cannot be hidden by a
            # later stable sensor frame.
            self._validate_unlock_grant(row, door)
            self._validate_direct_unlock(row, door, baseline=False)
            self._telemetry_signal.clear()
            issue = self._baseline_issue(door, row["assigned_slot"])
            if issue is None:
                log_event("hx711_baseline_ready", command_id=str(row["id"]),
                          assigned_slot=row["assigned_slot"], door=door,
                          waited_ms=round((timeout - max(0, deadline - time.monotonic())) * 1000, 1))
                return
            signature = (issue.get("slot"), issue["reason"], issue.get("settled_samples"),
                         issue.get("telemetry_seq"))
            if signature != previous:
                log_event("hx711_baseline_wait", command_id=str(row["id"]), **issue)
                previous = signature
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log_event("hx711_baseline_timeout", command_id=str(row["id"]), **issue,
                          waited_ms=round(timeout * 1000, 1))
                raise ValueError(issue["code"])
            try:
                await asyncio.wait_for(self._telemetry_signal.wait(), min(remaining, 0.25))
            except TimeoutError:
                pass

    def _start_local_operation(self, row: dict, claims: dict | None = None) -> None:
        assigned = row["assigned_slot"]
        expected = {entry["code"]: entry["present"] for entry in
                    (row.get("expected_slots") or []) if isinstance(entry, dict)
                    and isinstance(entry.get("code"), str)
                    and type(entry.get("present")) is bool}
        baseline_complete = set(expected) == PRESENCE_SLOTS
        if assigned not in expected:
            expected[assigned] = claims is not None and claims.get("operation") == "retrieval"
        initial_present = expected[assigned]
        self._local_operation = {
            "command_id": str(row["id"]),
            "workflow_id": claims.get("workflow_id") if claims else None,
            "assigned_slot": assigned,
            "kind": "retrieval" if initial_present else "deposit",
            "expected": expected,
            "target_present": not initial_present,
            "door": "pocket" if assigned.startswith("P-") else "medium",
            "phase": "authorized",
            "opened_at": None,
            "closed_at": None,
            "close_seq": None,
            "close_boot_id": None,
        }
        self._hx_session = None
        self._hx_monitor_error = None if baseline_complete else "sensor_baseline_incomplete"
        current = self.esp.last_telemetry or {}
        if current.get("sensor_mode") == "hx711":
            try:
                self._initialize_hx_monitor(current)
            except Exception as exc:
                # Keep the failure visible to pre-unlock validation; an
                # unreliable monitor must never authorize physical access.
                self._hx_session = None
                self._hx_monitor_error = "hx711_monitor_initialization_failed"
                log_event("hx711_monitor_unavailable", reason=self._hx_monitor_error,
                          error_type=type(exc).__name__)

        self._local_present = expected.copy() if baseline_complete else {}
        self._simulated_presence = (expected.copy()
            if self.settings.get("sensor_simulation_enabled", False) else {})
        self._simulated_wrong_lifts.clear()
        self._local_violations = {}
        self._local_provisional_ever = False
        self._local_provisional = False
        self._awaiting_backend_finalization = False
        self._finalization_error = None
        self._changed()

    def _initialize_hx_monitor(self, telemetry: dict) -> None:
        operation = self._local_operation
        if operation is None or self._hx_session is not None:
            return
        try:
            monitor = self._weight_monitor
            if (monitor is not None and not monitor.invalid
                    and monitor.boot_id == (self.esp.boot_id or "")
                    and monitor.partial_bench == self._uses_bench_mask(telemetry)):
                monitor.attach(operation["expected"], telemetry,
                               workflow_door=operation["door"])
            else:
                monitor = self._new_weight_monitor(
                    telemetry, operation["expected"], workflow_door=operation["door"])
        except ValueError as exc:
            reason = str(exc)
            if self._hx_monitor_error != reason:
                log_event("hx711_monitor_unavailable", reason=reason,
                          assigned_slot=operation["assigned_slot"])
            self._hx_monitor_error = reason
            return
        self._hx_session = monitor
        self._weight_monitor = monitor
        self._hx_monitor_error = ("assigned_sensor_unavailable" if
                                  operation["assigned_slot"] not in monitor.slots else None)
        log_event("hx711_monitor_started", assigned_slot=operation["assigned_slot"],
                  monitored_slots=sorted(monitor.slots),
                  unavailable_slots=sorted(monitor.unavailable_slots))
        self._changed()

    def _new_weight_monitor(self, telemetry: dict,
                            expected: dict[str, bool] | None = None, *,
                            workflow_door: str | None = None) -> HX711PresenceSession:
        return HX711PresenceSession(
            expected, telemetry,
            threshold_g=float(self.settings.get("hx711_pocket_change_threshold_g", POCKET_CHANGE_G)),
            medium_threshold_g=float(self.settings.get("hx711_medium_change_threshold_g", MEDIUM_CHANGE_G)),
            restore_g=float(self.settings.get("hx711_restore_threshold_g", RESTORE_G)),
            stable_samples=int(self.settings.get("hx711_stable_telemetry_samples", STABLE_SAMPLES)),
            slot_thresholds_g=self.settings.get("hx711_slot_thresholds_g", SLOT_THRESHOLDS_G),
            boot_id=self.esp.boot_id or "",
            partial_bench=self._uses_bench_mask(telemetry),
            workflow_door=workflow_door)

    def _uses_bench_mask(self, telemetry: dict) -> bool:
        return (self.config.unit_code == "SAULI-LSPUSPCC-001"
                or HX711PresenceSession.is_partial_bench(telemetry))

    def _local_warning_snapshot(self) -> dict:
        operation = self._local_operation
        return {
            "monitoring": operation is not None,
            "active": bool(self._local_violations),
            "command_id": operation["command_id"] if operation else None,
            "assigned_slot": operation["assigned_slot"] if operation else None,
            "operation": operation["kind"] if operation else None,
            "workflow_id": operation.get("workflow_id") if operation else None,
            "local_phase": operation.get("phase") if operation else "idle",
            "locally_completed": bool(
                operation and operation.get("phase") in {"locally_completed", "synced"}),
            "sync_pending": bool(
                operation and operation.get("phase") == "locally_completed"),
            "provisional_success": self._local_provisional,
            "assigned_present": self._local_present.get(operation["assigned_slot"])
                if operation else None,
            "expected_present": operation["target_present"] if operation else None,
            "awaiting_finalization": self._awaiting_backend_finalization,
            "finalization_error": self._finalization_error,
            "violations": [
                {"slot": slot, "kind": kind}
                for slot, kind in sorted(self._local_violations.items())
            ],
        }

    def _queue_security_updates(self, updates: list[dict]) -> None:
        if not updates:
            return
        snapshot = self._direct_event_snapshot()
        snapshot["local_incident_updates"] = updates
        if len(self._security_events) == self._security_events.maxlen:
            # Never silently discard a durable correction/violation transition.
            self.fault = "security_event_queue_full"
            LOG.error("Direct security-event queue is full")
            return
        self._security_events.append({"presence": None, "snapshot": snapshot})
        self._save_security_events()
        self._direct_event_signal.set()

    def _recompute_local_security(self) -> bool:
        operation = self._local_operation
        if operation is None:
            return False
        previous = self._local_violations
        previous_provisional = self._local_provisional
        previous_phase = operation.get("phase")
        current: dict[str, str] = {}
        assigned = operation["assigned_slot"]
        target = operation["target_present"]
        assigned_present = self._local_present.get(assigned)
        retrieval_verified = (
            operation["kind"] != "retrieval"
            or self.settings.get("sensor_simulation_enabled", False)
            or self._hx_session is None
            or self._hx_session.retrieval_removal_verified(assigned))
        if assigned_present is target and retrieval_verified:
            self._local_provisional = True
            self._local_provisional_ever = True
        else:
            self._local_provisional = False
            if self._local_provisional_ever and assigned_present is not None:
                current[assigned] = (
                    "wrong_removal" if operation["kind"] == "deposit"
                    else "wrong_placement")
        for slot, expected in operation["expected"].items():
            if (slot == assigned or slot not in self._local_present
                    or not slot_behind_door(slot, operation["door"])):
                continue
            present = self._local_present[slot]
            if present != expected:
                current[slot] = "wrong_placement" if present else "wrong_removal"
        if self._hx_session is not None:
            for slot, state in self._hx_session.slots.items():
                if (state.unexpected_direction and slot in operation["expected"]
                        and slot_behind_door(slot, operation["door"])):
                    current[slot] = ("wrong_placement" if state.unexpected_direction == "increased"
                                     else "wrong_removal")
        # Operator-only demo: an empty alternative slot cannot physically
        # produce a removal edge. Keep a synthetic incident until Restore so
        # Pi buzzer/SOS and backend warnings use the existing security path.
        # Never change expected occupancy or completion evidence for this test.
        if (self.settings.get("sensor_simulation_enabled", False)
                and operation["kind"] == "retrieval"):
            for slot in self._simulated_wrong_lifts:
                if (slot != assigned and slot in operation["expected"]
                        and slot_behind_door(slot, operation["door"])):
                    current[slot] = "wrong_removal"
        updates = [
            {"slot": slot, "kind": kind, "active": False}
            for slot, kind in previous.items()
            if current.get(slot) != kind
        ]
        updates.extend(
            {"slot": slot, "kind": kind, "active": True}
            for slot, kind in current.items()
            if previous.get(slot) != kind
        )
        violation_changed = current != previous
        self._local_violations = current
        door_open = operation["door"] in self.gpio.doors and (
            self.gpio.doors[operation["door"]].snapshot()["door"] == "open")
        if operation.get("phase") not in {"door_closed", "locally_completed", "synced"}:
            if self._local_provisional and not current and door_open:
                operation["phase"] = "item_verified"
            elif door_open:
                operation["phase"] = "door_open"
        changed = (violation_changed or self._local_provisional != previous_provisional
                   or operation.get("phase") != previous_phase)
        if changed:
            self._changed()
        if violation_changed:
            self._queue_security_updates(updates)
        return changed

    async def simulate_presence(self, payload: SimulatedPresence) -> dict:
        """Inject a test-only logical reading into the existing local workflow.

        An actual reed-open transition is mandatory. This cannot unlock a door,
        bypass warnings, close a door or directly finalize a transaction.
        """
        if not self.settings.get("sensor_simulation_enabled", False) or not self.direct_mode:
            raise HTTPException(status_code=404, detail="Sensor simulation disabled")
        operation = self._local_operation
        if (not self.ready or operation is None or
                operation.get("workflow_id") != str(payload.workflow_id) or
                operation["assigned_slot"] != payload.assigned_slot or
                operation.get("phase") in {"authorized", "unlocked", "door_closed",
                                           "locally_completed", "synced", "fault"} or
                self.gpio.doors[operation["door"]].snapshot()["door"] != "open"):
            raise HTTPException(status_code=409, detail="No matching open-door workflow")
        if (payload.slot not in operation["expected"] or
                payload.slot.startswith("P-") != operation["assigned_slot"].startswith("P-")):
            raise HTTPException(status_code=409, detail="Slot is outside the authorized door bank")
        if payload.action in {"target", "undo_target"}:
            if payload.slot != operation["assigned_slot"]:
                raise HTTPException(status_code=409, detail="Only the assigned slot may be targeted")
            present = (operation["target_present"] if payload.action == "target"
                       else operation["expected"][payload.slot])
        else:
            if payload.slot == operation["assigned_slot"]:
                raise HTTPException(status_code=409, detail="Select another slot for the incident")
            if payload.action == "disturb":
                existing = operation["expected"][payload.slot]
                if operation["kind"] == "deposit" and existing:
                    raise HTTPException(status_code=409,
                        detail="For wrong placement select an empty compartment")
                if operation["kind"] == "retrieval" and not existing:
                    # An empty cabinet can still demonstrate a wrong lift:
                    # trigger a test-only incident, never fake an occupied item.
                    self._simulated_wrong_lifts.add(payload.slot)
            else:  # Restore clears the demo-only incident, if any.
                self._simulated_wrong_lifts.discard(payload.slot)
            present = (not operation["expected"][payload.slot]
                       if payload.action == "disturb" and payload.slot not in self._simulated_wrong_lifts
                       else operation["expected"][payload.slot])
        self._simulated_presence[payload.slot] = present
        await self._observe_local_presence(payload.slot, present)
        # Always log each operator action distinctly, including no-op repeats.
        log_event("sensor_simulation", slot=payload.slot, action=payload.action,
                  present=present, workflow_id=str(payload.workflow_id),
                  source="operator_simulation")
        return {"ok": True, "slot": payload.slot, "present": present,
                "source": "operator_simulation",
                "warning": self._local_warning_snapshot()}

    def _simulated_telemetry(self, telemetry: dict) -> dict:
        # Only the Pi detector may produce real logical occupancy. Old firmware
        # and missing/invalid HX telemetry must never masquerade as presence.
        copy = json.loads(json.dumps(telemetry))
        if copy.get("sensor_mode") != "hx711":
            return {**copy, "slots": []}
        for entry in copy.get("slots", []):
            if isinstance(entry, dict):
                entry["present"] = None
                entry["movement_status"] = "unavailable"
        if self._weight_monitor is not None:
            self._weight_monitor.overlay(copy)
        if self.settings.get("sensor_simulation_enabled", False):
            for entry in copy.get("slots", []):
                code = entry.get("code")
                if code in self._simulated_presence:
                    entry["present"] = self._simulated_presence[code]
        return copy

    async def _observe_local_presence(self, slot: str, present: bool) -> None:
        if (self._local_operation is None or slot not in self._local_operation["expected"]
                or not slot_behind_door(slot, self._local_operation["door"])):
            return
        self._local_present[slot] = present
        changed = self._recompute_local_security()
        if changed:
            await self._refresh_guidance()

    async def _observe_local_telemetry(self, telemetry: dict) -> None:
        if telemetry.get("sensor_mode") != "hx711":
            if self._hx_session is not None:
                self._hx_session.invalid = True
            self._hx_monitor_error = "hx711_mode_required"
            self._telemetry_signal.set()
            return
        if (self._local_operation is not None and telemetry.get("sensor_mode") == "hx711"
                and self._hx_session is None):
            # At unlock we may have caught the ESP before it finished startup
            # tare. Capture a fresh reference only while the door is still
            # CLOSED, before anybody can place or lift the item.
            if (self._local_operation.get("opened_at") is None
                    and self.gpio.doors[self._local_operation["door"]].snapshot()["door"] == "closed"):
                self._initialize_hx_monitor(telemetry)
        if telemetry.get("sensor_mode") == "hx711" and (
                self._weight_monitor is None or
                (self._weight_monitor.invalid and self._local_operation is None)):
            try:
                self._weight_monitor = self._new_weight_monitor(telemetry)
            except ValueError:
                self._weight_monitor = None
        if (self._local_operation is None and self._weight_monitor is not None
                and not self._weight_monitor.invalid
                and self._weight_monitor.unavailable_slots):
            recovered = self._weight_monitor.capture_late_ready(telemetry)
            if recovered:
                log_event("hx711_monitor_slots_ready", slots=recovered)
        if self._hx_session is not None and self._local_operation is not None:
            # A channel that was still boot-taring at unlock may join the
            # monitor later, but NEVER after the authorized door opens.
            operation = self._local_operation
            if (operation.get("opened_at") is None
                    and self.gpio.doors[operation["door"]].snapshot()["door"] == "closed"):
                recovered = self._hx_session.capture_late_ready(telemetry)
                if recovered:
                    log_event("hx711_monitor_slots_ready", slots=recovered)
                    if operation["assigned_slot"] in recovered:
                        self._hx_monitor_error = None
                    self._changed()
        if self._weight_monitor is not None and telemetry.get("sensor_mode") == "hx711":
            if self._local_operation is not None:
                # Keep passive diagnostics scoped even if attaching workflow
                # occupancy is temporarily blocked by an unstable sensor.
                self._weight_monitor.workflow_door = self._local_operation["door"]
            diagnostics_enabled = self._weight_diagnostics.mode != "off"
            before = ({code: {"reference": state.change_reference,
                              "candidate": state.candidate}
                       for code, state in self._weight_monitor.slots.items()}
                      if diagnostics_enabled else {})
            self._weight_monitor.observe(telemetry, self.esp.boot_id)
            self._telemetry_signal.set()
            if diagnostics_enabled:
                snapshot = self.esp.snapshot()
                self._weight_diagnostics.observe(
                    telemetry, self._weight_monitor, before, operation=self._local_operation,
                    connection=snapshot["connection"],
                    telemetry_age_s=(time.monotonic() - self.esp.last_telemetry_at
                                     if self.esp.last_telemetry_at else None),
                    frame_errors=snapshot["frame_errors"])
        if self._local_operation is None or (
                self._local_operation.get("locked_on_close")
                and self._local_operation.get("phase") == "fault"):
            return
        readings = self._simulated_telemetry(telemetry).get("slots")
        if not isinstance(readings, list):
            return
        for reading in readings:
            if (isinstance(reading, dict) and reading.get("ready") is True
                    and type(reading.get("present")) is bool
                    and reading.get("code") in self._local_operation["expected"]
                    and slot_behind_door(reading["code"], self._local_operation["door"])):
                self._local_present[reading["code"]] = reading["present"]
        changed = self._recompute_local_security()
        if changed:
            await self._refresh_guidance()

    def _local_completion_evidence(self, telemetry: dict) -> tuple[dict | None, str | None]:
        operation = self._local_operation
        if operation is None or operation.get("phase") != "door_closed":
            return None, "LOCAL_WORKFLOW_NOT_CLOSED"
        if set(operation["expected"]) != PRESENCE_SLOTS:
            return None, "SENSOR_DATA_INCOMPLETE"
        door = operation["door"]
        door_state = self.gpio.doors[door].snapshot()
        if door_state["door"] != "closed" or door_state["raw_level"] is None:
            return None, "DOOR_NOT_CLOSED"
        boot_id = self.esp.boot_id
        sequence = telemetry.get("seq")
        if not isinstance(boot_id, str) or not boot_id or type(sequence) is not int:
            return None, "ESP_IDENTITY_REQUIRED"
        if (boot_id == operation.get("close_boot_id")
                and type(operation.get("close_seq")) is int
                and sequence <= operation["close_seq"]):
            return None, "POST_CLOSE_SEQUENCE_REQUIRED"
        readings = self._simulated_telemetry(telemetry).get("slots")
        if not isinstance(readings, list) or len(readings) != 12:
            return None, "SENSOR_DATA_INCOMPLETE"
        observed = {row.get("code"): row for row in readings if isinstance(row, dict)}
        if set(observed) != PRESENCE_SLOTS:
            return None, "SENSOR_DATA_INCOMPLETE"
        monitor = self._hx_session
        if telemetry.get("sensor_mode") != "hx711" or monitor is None:
            return None, "SENSOR_DATA_INCOMPLETE"
        if monitor is not None and monitor.settling:
            return None, "SENSOR_SETTLING"
        bench_missing = (monitor.unavailable_slots if monitor is not None
                         and monitor.only_disabled_slots_missing() else set())
        # Only the four allowlisted slots may be excluded during the masked bench
        # build. Never treat any other failed or missing sensor as empty.
        if monitor is not None and (monitor.invalid or
                (monitor.unavailable_slots and not bench_missing)):
            return None, "SENSOR_DATA_INCOMPLETE"
        present: dict[str, bool | None] = {}
        for code, reading in observed.items():
            if code in bench_missing:
                if (code == operation["assigned_slot"] or operation["expected"][code]
                        or reading.get("fault") != "disabled" or
                        reading.get("ready") is not False):
                    return None, "SENSOR_DATA_INCOMPLETE"
                present[code] = None
                continue
            if (reading.get("ready") is not True or reading.get("fault") not in {None, ""}
                    or type(reading.get("present")) is not bool):
                return None, "SENSOR_DATA_INCOMPLETE"
            present[code] = reading["present"]
        self._local_present.update({code: state for code, state in present.items()
                                    if type(state) is bool})
        self._recompute_local_security()
        if (operation["kind"] == "retrieval"
                and not self.settings.get("sensor_simulation_enabled", False)
                and not monitor.retrieval_removal_verified(operation["assigned_slot"], final=True)):
            return None, "RETRIEVAL_REMOVAL_NOT_VERIFIED"
        expected = operation["expected"].copy()
        expected[operation["assigned_slot"]] = operation["target_present"]
        if (any(present[code] != value for code, value in expected.items()
                if code not in bench_missing)
                or self._local_violations or not self._local_provisional):
            return None, "LOCAL_SENSOR_STATE_INVALID"
        return {
            "verified": True,
            "command_id": operation["command_id"],
            "workflow_id": operation.get("workflow_id"),
            "operation": operation["kind"],
            "door": door,
            "assigned_slot": operation["assigned_slot"],
            "expected_slots": operation["expected"].copy(),
            "observed_slots": present.copy(),
            "unmonitored_slots": sorted(bench_missing),
            "opened_at": operation.get("opened_at"),
            "closed_at": operation.get("closed_at"),
            "verified_at": datetime.now(UTC).isoformat(),
            "esp_boot_id": boot_id,
            "telemetry_sequence": sequence,
            "sensor_source": ("operator_simulation"
                if self.settings.get("sensor_simulation_enabled", False)
                else "esp32_hx711_bench_partial" if bench_missing
                else "esp32_hx711"),
        }, None

    async def _try_local_completion(self, telemetry: dict) -> bool:
        evidence, error = self._local_completion_evidence(telemetry)
        if evidence is None:
            if error == "SENSOR_SETTLING":
                return False
            self._finalization_error = error
            self._changed()
            await self._refresh_guidance(force=True)
            return False
        operation = self._local_operation
        assert operation is not None
        self._deactivate_workflow_solenoid(operation["door"], "locally_verified_closed")
        evidence["completed_at"] = datetime.now(UTC).isoformat()
        operation["phase"] = "locally_completed"
        self._awaiting_backend_finalization = True
        self._finalization_error = "SYNCHRONIZATION_PENDING"
        self._completion_snapshot_pending = False
        self._boot_recovery_snapshot_pending = False
        self._changed()
        snapshot = self._direct_event_snapshot()
        snapshot["local_completion"] = evidence
        # Supersede non-durable open/close progress snapshots: they can no
        # longer change an operation whose physical completion is immutable.
        self._direct_events = deque((row for row in self._direct_events
                                     if row.get("durable") is True), maxlen=128)
        if not self._queue_direct_event(snapshot, durable=True):
            self._finalization_error = "COMPLETION_PERSISTENCE_FAILED"
            self._changed()
            return False
        await self._refresh_guidance(force=True)
        return True

    async def _finish_local_operation(self) -> None:
        door = (self._local_operation or {}).get("door") or self.door_workflow.door
        if door:
            self._deactivate_workflow_solenoid(door, "database_synchronized")
        if self._local_operation is not None:
            self._local_operation["phase"] = "synced"
        self._local_operation = None
        self._local_present = {}
        self._hx_session = None
        if self._weight_monitor is not None:
            self._weight_monitor.detach()
        self._hx_monitor_error = None
        self._simulated_presence = {}
        self._simulated_wrong_lifts.clear()
        self._local_violations = {}
        self._local_provisional = False
        self._local_provisional_ever = False
        self._awaiting_backend_finalization = False
        self._finalization_error = None
        self._changed()
        await self._refresh_guidance()

    def _deactivate_workflow_solenoid(self, door: str, reason: str) -> None:
        if not self.gpio.deactivate_solenoid(door):
            return
        command_id = self.door_workflow.command_id
        if self._last_unlock is not None and self._last_unlock.get("command_id") == command_id:
            self._last_unlock["deactivated_at"] = datetime.now(UTC).isoformat()
        self.event("output_deactivated", command_id)
        log_event("solenoid_hold", command_id=command_id, door=door,
                  gpio=GPIOController.OUTPUTS[f"{door}_solenoid"],
                  state="deactivated", reason=reason)

    def _abort_workflow(self, code: str) -> None:
        self._unlock_chime_until = None
        door = self.door_workflow.door
        if door:
            self._deactivate_workflow_solenoid(door, code)
        self.door_workflow.fail(code)
        self._awaiting_backend_finalization = False
        self._finalization_error = code.upper()
        if self._local_operation is not None:
            self._local_operation["phase"] = "fault"
        self._simulated_presence = {}
        self._simulated_wrong_lifts.clear()
        if self._last_unlock is not None:
            self._last_unlock["status"] = "failed"
            self._last_unlock["last_output_error"] = "hardware_failure"
        self.event("command_failed", self.door_workflow.command_id)
        self._changed()

    def event(self, kind: str, command_id: str | None = None) -> None:
        if kind == "esp_disconnected" and self._esp_online:
            self._esp_online = False
            log_event("esp_connection", state="disconnected", reason=self.esp.error or "connection_lost")
        entry = {"at": datetime.now(UTC).isoformat(), "kind": kind}
        if command_id:
            entry["command_id"] = command_id
        self.events = ([entry] + self.events)[:64]
        operation = self._local_operation
        if operation is not None and not (
                operation.get("locked_on_close") and operation.get("phase") == "fault"):
            door = operation["door"]
            other = "medium" if door == "pocket" else "pocket"
            if (kind == f"{other}_door_open"
                    and operation.get("phase") not in {"fault", "locally_completed", "synced"}):
                log_event("unauthorized_door_open", authorized_door=door,
                          opened_door=other, assigned_slot=operation["assigned_slot"])
                self._abort_workflow("unauthorized_door_open")
                if self.direct_mode:
                    self._queue_direct_event(self._direct_event_snapshot())
                return
            if (kind in {f"{door}_door_open", "workflow_door_opened"}
                    and operation.get("phase") not in {"locally_completed", "synced"}):
                if operation.get("locked_on_close"):
                    # Unexpected reopening after the release is not a new
                    # authorized open. Keep the output off and require review.
                    self._completion_snapshot_pending = False
                    self._abort_workflow("hardware_failure")
                    return
                operation["opened_at"] = operation.get("opened_at") or entry["at"]
                operation["closed_at"] = None
                operation["phase"] = (
                    "item_verified" if self._local_provisional
                    and not self._local_violations else "door_open")
                if self._hx_session is not None:
                    # Ignore the first fresh frames after the reed edge so a
                    # door-opening jolt cannot start a removal candidate.
                    # The detector retains its resting and empty references.
                    self._hx_session.ignore_frames(2)
                self._completion_snapshot_pending = False
                self._awaiting_backend_finalization = False
                self._finalization_error = None
            elif (kind in {f"{door}_door_closed", "workflow_door_closed"}
                  and operation.get("opened_at") is not None
                  and operation.get("phase") not in {"locally_completed", "synced"}):
                operation["closed_at"] = entry["at"]
                operation["phase"] = "door_closed"
                if self._hx_session is not None:
                    self._hx_session.ignore_frames(2)
                telemetry = self.esp.last_telemetry or {}
                operation["close_seq"] = telemetry.get("seq")
                operation["close_boot_id"] = self.esp.boot_id
                self._completion_snapshot_pending = True
                self._awaiting_backend_finalization = False
                self._finalization_error = "LOCAL_SENSOR_VERIFICATION_PENDING"
        if self.direct_mode and kind in {
            "workflow_door_opened", "workflow_door_closed",
            "workflow_open_timeout", "workflow_close_timeout",
        }:
            # Freeze the event-time view. In particular, the close event must
            # retain the pre-close telemetry sequence so a later ESP reading is
            # provably newer when the backend finalizes the transaction.
            self._queue_direct_event(self._direct_event_snapshot())
        if (kind == "workflow_door_closed" and operation is not None
                and operation.get("phase") == "door_closed"
                and command_id == operation["command_id"]
                and self.door_workflow.phase == "completed"
                and self._local_provisional and not self._local_violations):
            # The correct movement was already confirmed while open. Lock on
            # the debounced close edge, not after the post-close settling or
            # database round trip. Keep the later completion proof mandatory.
            monitor = self._hx_session
            door_state = self.gpio.doors[operation["door"]].snapshot()
            esp_state = self.esp.snapshot()
            current_rows = {row.get("code"): row for row in
                            (esp_state.get("telemetry") or {}).get("slots", [])
                            if isinstance(row, dict)}
            expected = {**operation["expected"],
                        operation["assigned_slot"]: operation["target_present"]}
            if (monitor is not None and not monitor.invalid
                    and (not monitor.unavailable_slots or monitor.only_disabled_slots_missing())
                    and set(expected) == PRESENCE_SLOTS
                    and all(self._local_present.get(code) is value
                            for code, value in expected.items()
                            if code not in monitor.unavailable_slots)
                    and esp_state.get("connection") == "online"
                    and set(current_rows) == PRESENCE_SLOTS
                    and all(monitor._healthy(current_rows[code]) for code in monitor.slots)
                    and door_state["door"] == "closed" and door_state["raw_level"] is not None):
                self._deactivate_workflow_solenoid(operation["door"], "confirmed_door_closed")
                operation["locked_on_close"] = True
        if self._weight_diagnostics.mode != "off":
            log_event("hx711_session_transition", kind=kind,
                      assigned_slot=operation.get("assigned_slot") if operation else None,
                      phase=operation.get("phase") if operation else None,
                      door=operation.get("door") if operation else None)
        self._changed()

    def _changed(self) -> None:
        self._sequence += 1
        self._observed_at = datetime.now(UTC).isoformat()
        self._publish_signal.set()

    def snapshot(self) -> dict:
        esp = (self.esp.snapshot() if self.settings["mode"] == "real" else
               {"connection": "simulated", "telemetry": None})
        if isinstance(esp.get("telemetry"), dict):
            esp["telemetry"] = self._simulated_telemetry(esp["telemetry"])
        return {"schema_version": 1, "unit_code": self.config.unit_code,
                "device_code": self.config.device_code,
                "recorded_at": datetime.now(UTC).isoformat(),
                "observed_at": self._observed_at, "sequence": self._sequence,
                "backend": self.backend, "pi": self.gpio.snapshot(),
                "esp": esp,
                "events": self.events[:64],
                "pending_presence_count": 0,
                "last_unlock": self._last_unlock,
                # Persisted pre-activation validator rejections. Recovery also
                # checks matching command, closed reeds and no actuation proof.
                "pre_activation_hx711_rejections": [
                    {"id": command_id,
                     # The installed recovery RPC recognizes this safe,
                     # pre-activation class without a schema migration.
                     "code": "hardware_not_ready" if result["code"] == "hx711_baseline_unstable"
                             else result["code"]}
                    for command_id, result in list(self._command_results.items())[-256:]
                    if result.get("status") == "failed"
                    and result.get("code") in {"hx711_sensor_not_ready", "hx711_baseline_unstable",
                                               "sensor_state_mismatch", "hardware_not_ready"}
                ],
                "local_warning": self._local_warning_snapshot(),
                "door_workflow": self.door_workflow.snapshot(),
                "sensor_simulation_active": bool(self._simulated_presence),
                "hx711_session_active": self._hx_session is not None,
                "hx711_monitor_error": self._hx_monitor_error,
                "hx711_monitored_slots": sorted(self._hx_session.slots) if self._hx_session else [],
                "hx711_unavailable_slots": sorted(self._hx_session.unavailable_slots) if self._hx_session else []}

    def _direct_event_snapshot(self) -> dict:
        """Detach queued evidence from mutable ESP/event dictionaries."""
        return json.loads(json.dumps(self.snapshot()))

    def record_door_changes(self) -> None:
        for name, door in self.gpio.doors.items():
            sample = door.snapshot()
            state = sample["door"]
            raw = sample["raw_level"]
            if name in self._last_raw_levels and raw != self._last_raw_levels[name]:
                self._changed()
            self._last_raw_levels[name] = raw
            previous = self._last_door_states.get(name)
            if previous != state:
                self._door_state_dirty = True
                self._door_state_revision += 1
                if previous is not None and state in {"open", "closed"}:
                    self._led_diagnostics.transition(name, previous, state)
            if previous is not None and state != previous and state in {"open", "closed"}:
                self.event(f"{name}_door_{state}")
                log_event("reed_transition", door=name, gpio=GPIOController.INPUTS[name],
                          previous=previous, current=state)
            self._last_door_states[name] = state
        if self.door_workflow.door:
            observed = self.gpio.doors[self.door_workflow.door].snapshot()["door"]
            transition = self.door_workflow.observe(observed)
            if transition:
                self.event(transition, self.door_workflow.command_id)
                if self.door_workflow.phase == "fault":
                    self._abort_workflow(self.door_workflow.fault or "hardware_failure")

    async def _send_door_states(self) -> None:
        async with self._led_policy_lock:
            doors = {name: self.gpio.doors[name].snapshot()["door"]
                     for name in ("pocket", "medium")}
            revision = self._door_state_revision
            was_dirty = self._door_state_dirty
            await self._send_led_command({
                "v": 1, "type": "command", "id": str(uuid4()),
                "action": "set_door_states", "doors": doors,
            })
            self._door_state_dirty = self._door_state_revision != revision
            self._last_door_state_sent = time.monotonic()
        if not self._door_state_dirty and (was_dirty or not self._last_esp_connection):
            # ESP firmware discards a closed bank's cached modes. Re-send the
            # policy only after the new door state has gone out on the UART.
            await self._refresh_guidance(force=True)

    async def _send_led_command(self, message: dict, *, retry: bool = False) -> None:
        started = time.monotonic()
        try:
            await self.esp.send(message)
        except ConnectionError:
            self._led_diagnostics.send_failed(message["id"], message["action"], started)
            raise
        if retry:
            return
        self._led_unacked[message["action"]] = {
            "message": message, "sent_at": time.monotonic(),
            "next_retry": time.monotonic() + 0.8, "attempts": 0,
        }
        if self._led_diagnostics.enabled:
            self._led_diagnostics.sent(
                message["id"], message["action"], started, time.monotonic(),
                doors=message.get("doors"),
                active_modes={slot: mode for slot, mode in message.get("modes", {}).items()
                              if mode != "OFF"} if "modes" in message else None)

    async def _retry_led_commands(self) -> None:
        now = time.monotonic()
        for action, entry in list(self._led_unacked.items()):
            if (entry["attempts"] >= 2 or now < entry["next_retry"]
                    or self._led_unacked.get(action) is not entry):
                continue
            if action == "set_door_states" and self._door_state_dirty:
                continue
            entry["attempts"] += 1
            entry["next_retry"] = now + 0.8
            self._led_diagnostics.retry(entry["message"]["id"], action, entry["attempts"])
            try:
                async with self._led_policy_lock:
                    if self._led_unacked.get(action) is entry:
                        await self._send_led_command(entry["message"], retry=True)
            except ConnectionError:
                self._led_unacked.pop(action, None)

    async def handle_command(self, row: dict) -> dict:
        command_id = str(row.get("id", ""))
        action = row.get("action")
        log_event("command_received", command_id=command_id,
                  action=action if isinstance(action, str) and action in {
                      "capture_light_on", "capture_light_off", "pulse_pocket", "pulse_medium"
                  } else "unsupported")
        if command_id in self._seen:
            log_event("command_failed", command_id=command_id, code="duplicate")
            return {"id": command_id, "status": "failed", "code": "duplicate"}
        if len(self._recent_commands) == self._recent_commands.maxlen:
            self._seen.discard(self._recent_commands[0])
        self._recent_commands.append(command_id)
        self._seen.add(command_id)
        try:
            if row.get("transport") != "direct" or action in {"capture_light_on", "capture_light_off"}:
                expiry = row.get("expires_at")
                if expiry is None or datetime.fromisoformat(expiry.replace("Z", "+00:00")) <= datetime.now(UTC):
                    raise ValueError("expired")
            if row.get("device_id") != self.settings.get("device_id"):
                raise ValueError("device_mismatch")
            if self.settings["mode"] != "real":
                raise ValueError("simulation_mode")
            if not self.settings.get("enable_actuators", False):
                raise ValueError("actuators_disabled")
            if not self.gpio.allow_outputs:
                raise ValueError("outputs_unverified")
            if action in {"capture_light_on", "capture_light_off"}:
                enabled = action == "capture_light_on"
                previous = self.gpio.outputs["main_light"]
                self.gpio.set_output("main_light", enabled)
                if previous != enabled:
                    log_event("gpio_output", output="main_light", gpio=GPIOController.OUTPUTS["main_light"],
                              previous=previous, current=enabled, command_id=command_id)
                self._capture_light_deadline = (time.monotonic() + float(self.settings.get("capture_light_max_seconds", 12))) if enabled else None
                self.event("command_completed", command_id)
                log_event("command_completed", command_id=command_id, code="light_updated")
                return {"id": command_id, "status": "acked", "code": "light_updated"}
            if action not in {"pulse_pocket", "pulse_medium"}:
                raise ValueError("unsupported_action")
            door = action.removeprefix("pulse_")
            grant_claims = None
            if row.get("transport") == "direct":
                grant_claims = self._validate_unlock_grant(row, door)
                self._validate_direct_unlock(row, door, baseline=False)
            test_channel = self.settings.get("solenoid_led_test_channel")
            if test_channel is not None and door != test_channel:
                raise ValueError("test_channel_not_allowed")
            if grant_claims is not None:
                await self._wait_for_baseline(row, door)
                self._validate_direct_unlock(row, door)
            self._last_unlock = {
                "command_id": command_id, "target_group": door,
                "status": "received", "accepted_at": None,
                "activated_at": None, "deactivated_at": None,
                "pulse_seconds": 0.0,
                "hold_max_seconds": self.gpio.max_hold_seconds,
                "last_output_error": None,
            }
            self.door_workflow.start(
                command_id, door, self.gpio.doors[door].snapshot()["door"])
            if row.get("transport") == "direct":
                self._start_local_operation(row, grant_claims)
                monitor = self._hx_session
                if monitor is None:
                    raise ValueError("hx711_baseline_unstable" if
                                     self._hx_monitor_error == "hx711_baseline_unstable" else
                                     "hx711_sensor_not_ready")
                if (monitor.invalid or
                        (monitor.unavailable_slots and not monitor.only_disabled_slots_missing()) or
                        row.get("assigned_slot") not in monitor.slots):
                    raise ValueError("hx711_sensor_not_ready")
            self._last_unlock["status"] = "accepted"
            self._last_unlock["accepted_at"] = datetime.now(UTC).isoformat()
            self.event("command_accepted", command_id)
            log_event("command_accepted", command_id=command_id, door=door)
            self.door_workflow.pulsing()
            self.gpio.activate_solenoid(door)
            self._last_unlock["activated_at"] = datetime.now(UTC).isoformat()
            self._unlock_chime_until = time.monotonic() + 0.65
            self._set_buzzer(bool(self._local_violations))
            # Acknowledge the *solenoid unlock*, immediately after successful
            # activation. Waiting for a reed-open transition delays the beep
            # and fails when the user has not yet opened the door.
            if self._local_operation is not None:
                self._local_operation["phase"] = "unlocked"
            self.event("output_activated", command_id)
            log_event("solenoid_hold", command_id=command_id, door=door,
                      gpio=GPIOController.OUTPUTS[f"{door}_solenoid"], state="activated")
            self.door_workflow.unlock_activated()
            self._last_unlock["status"] = "completed"
            self.event("command_completed", command_id)
            log_event("command_completed", command_id=command_id, code="unlock_held")
            return {"id": command_id, "status": "acked", "code": "unlock_held"}
        except (KeyError, ValueError, TypeError) as exc:
            if self._last_unlock is not None and self._last_unlock["command_id"] == command_id:
                self._last_unlock["status"] = "rejected"
            if (self.door_workflow.command_id == command_id
                    and self.door_workflow.phase in {"requested", "pulsing"}):
                door = self.door_workflow.door
                if door:
                    self._deactivate_workflow_solenoid(door, "command_rejected")
                self.door_workflow.fail("hardware_failure")
                if (self._local_operation is not None
                        and self._local_operation["command_id"] == command_id):
                    self._local_operation = None
                    self._local_present = {}
                    self._hx_session = None
                    self._simulated_presence = {}
                    self._simulated_wrong_lifts.clear()
                    self._local_violations = {}
            self.event("command_rejected", command_id)
            code = str(exc)
            if code not in {"expired", "device_mismatch", "simulation_mode",
                            "actuators_disabled", "outputs_unverified", "unsupported_action",
                            "test_channel_not_allowed",
                            "door_workflow_busy", "door_not_closed", "hardware_not_ready",
                            "sensor_state_mismatch", "hx711_sensor_not_ready",
                            "hx711_baseline_unstable",
                            "invalid_unlock_grant",
                            "unlock_grant_claim_mismatch"}:
                code = "invalid_command"
            log_event("command_failed", command_id=command_id, code=code)
            return {"id": command_id, "status": "failed", "code": code}
        except Exception as exc:
            log_event("command_failed", command_id=command_id, code="hardware_failure",
                      error_type=type(exc).__name__)
            if self._last_unlock is not None and self._last_unlock["command_id"] == command_id:
                self._last_unlock["status"] = "failed"
                self._last_unlock["last_output_error"] = "hardware_failure"
            if self.door_workflow.command_id == command_id:
                self.door_workflow.fail("hardware_failure")
                door = self.door_workflow.door
                if door:
                    self._deactivate_workflow_solenoid(door, "hardware_failure")
            if (self._local_operation is not None
                    and self._local_operation["command_id"] == command_id):
                self._local_operation = None
                self._local_present = {}
                self._hx_session = None
                self._simulated_presence = {}
                self._simulated_wrong_lifts.clear()
                self._local_violations = {}
            self.event("command_failed", command_id)
            return {"id": command_id, "status": "failed", "code": "hardware_failure"}

    async def _sample_loop(self) -> None:
        while True:
            if self._capture_light_deadline is not None and time.monotonic() >= self._capture_light_deadline:
                self._capture_light_deadline = None
                self._capture_light_off()
                self._changed()
            self.gpio.sample_inputs()
            self.record_door_changes()
            if (self._unlock_chime_until is not None
                    and time.monotonic() >= self._unlock_chime_until):
                # End only the unlock acknowledgment, not an active incident alarm.
                self._set_buzzer((self._backend_buzzer and not self.direct_mode)
                                 or bool(self._local_violations))
            door = self.door_workflow.door
            if (door and self.gpio.outputs[f"{door}_solenoid"]
                    and self.gpio.hold_limit_exceeded(door)):
                self._abort_workflow("solenoid_hold_timeout")
            await asyncio.sleep(self._sample_seconds)

    async def _esp_loop(self) -> None:
        next_connect = 0.0
        next_ping = 0.0
        while True:
            if self.esp.serial is None:
                if self._esp_online:
                    self.event("esp_disconnected")
                if time.monotonic() >= next_connect:
                    next_connect = time.monotonic() + 5
                    try:
                        await asyncio.to_thread(self.esp.connect)
                        self._led_unacked.clear()
                        await self.esp.send({"v": 1, "type": "identify"})
                        if not self._esp_online:
                            self._esp_online = True
                            log_event("esp_connection", state="connected", port=self.esp.port)
                        self._last_esp_connection = False
                        self._changed()
                    except (OSError, ImportError):
                        if self.esp.error != "serial_unavailable":
                            self.esp.error = "serial_unavailable"
                            log_event("esp_connection", state="unavailable", port=self.esp.port)
                            self._changed()
                await asyncio.sleep(0.25)
                continue
            # Door state is a safety gate for guidance. Send a newly debounced
            # reed state before consuming a potentially long telemetry frame.
            if self._door_state_dirty:
                try:
                    await self._send_door_states()
                except ConnectionError:
                    self.event("esp_disconnected")
                    continue
            messages = await self.esp.read()
            if self.esp.serial is None:
                if self._led_diagnostics.enabled and self.esp.error == "serial_read_failed":
                    log_event("led_uart_error", reason="serial_read_failed")
                self.event("esp_disconnected")
                continue
            for message in messages:
                if message["type"] in {"ack", "error"}:
                    self._led_diagnostics.acknowledge(message)
                    for action, entry in list(self._led_unacked.items()):
                        if entry["message"]["id"] == message.get("id"):
                            self._led_unacked.pop(action, None)
                if message["type"] == "hello":
                    self.event("esp_hello")
                    self._door_state_dirty = True
                    if self.direct_mode:
                        self._boot_recovery_snapshot_pending = True
                    if not self._esp_online:
                        self._esp_online = True
                        log_event("esp_connection", state="connected", port=self.esp.port)
                    self._last_esp_connection = False
                    try:
                        await self.esp.send({"v": 1, "type": "snapshot"})
                    except ConnectionError:
                        self.event("esp_disconnected")
                else:
                    self._changed()
                    if self.direct_mode and message["type"] == "telemetry":
                        await self._observe_local_telemetry(message)
                        if self._completion_snapshot_pending:
                            await self._try_local_completion(message)
                    if (self.direct_mode and message["type"] == "telemetry"
                            and self._boot_recovery_snapshot_pending
                            and not self._completion_snapshot_pending):
                        self._boot_recovery_snapshot_pending = False
                        self._queue_direct_event(self._direct_event_snapshot())
                if message["type"] == "ping":
                    try:
                        await self.esp.send({"v": 1, "type": "pong", "seq": message.get("seq", 0),
                                             "uptime_ms": int(time.monotonic() * 1000)})
                    except ConnectionError:
                        self.event("esp_disconnected")
            if self.esp.serial is not None and (
                    self._door_state_dirty
                    or time.monotonic() - self._last_door_state_sent >= 3):
                try:
                    await self._send_door_states()
                except ConnectionError:
                    self.event("esp_disconnected")
            if self.esp.serial is not None:
                await self._retry_led_commands()
            if self.esp.serial is not None and time.monotonic() >= next_ping:
                next_ping = time.monotonic() + 3
                self._ping_seq += 1
                try:
                    await self.esp.send({"v": 1, "type": "ping", "seq": self._ping_seq,
                                         "uptime_ms": int(time.monotonic() * 1000)})
                    if self.esp.boot_id is None:
                        await self.esp.send({"v": 1, "type": "identify"})
                except ConnectionError:
                    self.event("esp_disconnected")
            if (self.esp.last_seen and time.monotonic() - self.esp.last_seen > 10
                    and self.esp.error != "telemetry_stale"):
                self.esp.error = "telemetry_stale"
                self._changed()
            if not messages:
                # A partial telemetry frame is still progressing. Yield to GPIO
                # tasks without adding 50 ms for every UART fragment.
                await asyncio.sleep(0 if self.esp.last_read_had_bytes else 0.05)

    async def _direct_event_loop(self) -> None:
        """Publish only transaction/security transitions, never routine telemetry."""
        backoff = 1.0
        while True:
            operation = self._local_operation
            if operation is not None and operation.get("phase") not in {
                    "locally_completed", "synced", "fault"} and (
                    self.gpio.outputs.get(f"{operation.get('door')}_solenoid", False)
                    or (operation.get("locked_on_close") and operation.get("phase") == "door_closed")):
                # Physical control is entirely local. Do not introduce a
                # backend/database dependency while a gate output is active
                # or while an early-locked door is still being verified.
                # In particular, do not race transient event upload against
                # replacement of that queue by durable local completion.
                await asyncio.sleep(0.1)
                continue
            if not self._security_events and not self._direct_events:
                await self._direct_event_signal.wait()
                self._direct_event_signal.clear()
                continue
            security_event = bool(self._security_events)
            queued = (self._security_events if security_event else self._direct_events)[0]
            durable_completion = queued.get("durable") is True
            payload = {"snapshot": queued.get("snapshot") or self.snapshot(),
                       "presence": None}
            try:
                result = await asyncio.to_thread(
                    request_json, self.config.backend_url, "/api/hardware/workflow-event",
                    payload, self.credential,
                )
                finalized = (not security_event and (
                    result.get("finalized") is True or result.get("phase") == "completed"))
                if not security_event:
                    if finalized:
                        await self._finish_local_operation()
                    elif result.get("phase") == "requires_review":
                        reason = result.get("reason") or "REVIEW_REQUIRED"
                        if ((self._local_operation or {}).get("phase")
                                == "locally_completed"):
                            # Record synchronization failure is NOT a physical
                            # hardware failure. Preserve immutable completion
                            # and keep the MOSFET output inactive.
                            self._finalization_error = reason
                            self._changed()
                        else:
                            self._abort_workflow("hardware_failure")
                            self._finalization_error = reason
                    elif self._awaiting_backend_finalization:
                        self._finalization_error = (
                            result.get("reason") or "SYNCHRONIZATION_PENDING")
                        self._changed()
                if (not security_event and result.get("needs_fresh_snapshot")
                        and (self._local_operation or {}).get("phase")
                        not in {"locally_completed", "synced"}):
                    self._completion_snapshot_pending = True
                    if self.esp.serial is not None:
                        try:
                            await self.esp.send({"v": 1, "type": "snapshot"})
                        except ConnectionError:
                            pass
                if security_event:
                    self._security_events.popleft()
                    self._save_security_events()
                elif not durable_completion or finalized:
                    self._direct_events.popleft()
                    self._save_direct_events()
                if durable_completion and not finalized:
                    # Back off terminal/review responses rather than retrying
                    # the same immutable record twice per second forever.
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60.0)
                else:
                    backoff = 1.0
            except Exception:
                if self._awaiting_backend_finalization:
                    self._finalization_error = "BACKEND_UNAVAILABLE"
                    self._changed()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    async def _local_guidance_loop(self) -> None:
        """Refresh the ESP watchdog from cached guidance without a DB poll."""
        while True:
            await asyncio.sleep(1)
            await self._refresh_guidance()

    async def _publish_loop(self) -> None:
        last_attempt = 0.0
        last_success = 0.0
        published_sequence = -1
        retry_at = 0.0
        backoff = 1.0
        while True:
            now = time.monotonic()
            dirty = self._sequence != published_sequence
            next_due = min(last_success + self._telemetry_seconds,
                           last_attempt + self._min_gap_seconds if dirty else float("inf"))
            next_due = max(next_due, retry_at)
            if now < next_due:
                try:
                    await asyncio.wait_for(self._publish_signal.wait(), timeout=next_due - now)
                except TimeoutError:
                    pass
                self._publish_signal.clear()
                continue
            last_attempt = now
            operation = "heartbeat"
            operation_command_id: str | None = None
            operation_slot: str | None = None
            try:
                # A claimed command's acknowledgement is retried before claiming more work.
                while self._pending_acks:
                    operation = "command_ack"
                    operation_command_id = self._pending_acks[0]["id"]
                    result = await asyncio.to_thread(request_json, self.config.backend_url,
                                                     "/api/hardware/ack", self._pending_acks[0], self.credential)
                    log_event("command_acknowledgment", command_id=operation_command_id,
                              status=self._pending_acks[0]["status"],
                              accepted=isinstance(result, dict) and result.get("ok") is True)
                    self._pending_acks.popleft()
                sent_sequence = self._sequence
                operation = "heartbeat"
                operation_slot = None
                result = await asyncio.to_thread(
                    request_json, self.config.backend_url, "/api/hardware/heartbeat",
                    {"snapshot": self.snapshot()}, self.credential)
                if self.backend != "online":
                    self.backend = "online"
                    self._changed()
                    log_event("backend_connection", state="online")
                published_sequence = sent_sequence
                last_success = time.monotonic()
                backoff = 1.0
                retry_at = 0.0
                await self._apply_guidance(result.get("guidance") or {})
                # UPDATE ... RETURNING in the backend claim RPC does not preserve
                # creation order. Apply queued light transitions in request order.
                for row in sorted(result.get("commands", []),
                                  key=lambda command: (command.get("created_at") or "",
                                                       command.get("id") or "")):
                    ack = await self.handle_command(row)
                    self._pending_acks.append(ack)
                while self._pending_acks:
                    operation = "command_ack"
                    operation_command_id = self._pending_acks[0]["id"]
                    result = await asyncio.to_thread(request_json, self.config.backend_url,
                                                     "/api/hardware/ack", self._pending_acks[0], self.credential)
                    log_event("command_acknowledgment", command_id=operation_command_id,
                              status=self._pending_acks[0]["status"],
                              accepted=isinstance(result, dict) and result.get("ok") is True)
                    self._pending_acks.popleft()
            except DeviceApiError as exc:
                self._set_buzzer(False)
                self._capture_light_deadline = None
                self._capture_light_off()
                await self._clear_guidance()
                if self.backend != "offline":
                    self.backend = "offline"
                    self.event("backend_unavailable")
                    log_event("backend_communication_error", operation=operation,
                              command_id=operation_command_id, slot=operation_slot,
                              status_code=exc.status_code)
                retry_at = time.monotonic() + backoff
                backoff = min(backoff * 2, 30)
            except Exception as exc:
                self._set_buzzer(False)
                self._capture_light_deadline = None
                self._capture_light_off()
                await self._clear_guidance()
                if self.backend != "offline":
                    self.backend = "offline"
                    self.event("backend_unavailable")
                    log_event("backend_communication_error", operation=operation,
                              command_id=operation_command_id, slot=operation_slot,
                              error_type=type(exc).__name__)
                retry_at = time.monotonic() + backoff
                backoff = min(backoff * 2, 30)

    def _capture_light_off(self) -> None:
        self._capture_light_deadline = None
        if self.gpio.allow_outputs and self.gpio.outputs["main_light"]:
            self.gpio.set_output("main_light", False)
            log_event("gpio_output", output="main_light", gpio=GPIOController.OUTPUTS["main_light"],
                      previous=True, current=False, reason="automatic_off")
            self._changed()

    def _set_buzzer(self, requested: bool) -> None:
        if not self.settings.get("enable_actuators", False) or not self.gpio.allow_outputs:
            return
        now = time.monotonic()
        if (self._unlock_chime_until is not None
                and now >= self._unlock_chime_until):
            self._unlock_chime_until = None
        requested = requested or self._unlock_chime_until is not None
        maximum = float(self.settings.get("buzzer_max_seconds", 10))
        if requested and self._buzzer_started is None:
            self._buzzer_started = now
        enabled = requested and self._buzzer_started is not None and now - self._buzzer_started < maximum
        if not requested:
            self._buzzer_started = None
        if self.gpio.outputs["buzzer"] != enabled:
            previous = self.gpio.outputs["buzzer"]
            self.gpio.set_output("buzzer", enabled)
            log_event("gpio_output", output="buzzer", gpio=GPIOController.OUTPUTS["buzzer"],
                      previous=previous, current=enabled)
            self._changed()

    async def _clear_guidance(self) -> None:
        self._backend_guidance = None
        self._backend_buzzer = False
        await self._refresh_guidance(force=True)

    async def _refresh_guidance(self, *, force: bool = False) -> None:
        slots = {f"P-{number:02d}" for number in range(1, 9)}
        slots.update(f"M-{number:02d}" for number in range(1, 5))
        if self.direct_mode:
            modes = {slot: "OFF" for slot in slots}
            operation = self._local_operation
            if operation is not None:
                for slot, expected in operation["expected"].items():
                    if expected:
                        modes[slot] = "STEADY_ON"
                assigned = operation["assigned_slot"]
                assigned_present = self._local_present.get(assigned)
                if assigned_present is operation["target_present"]:
                    modes[assigned] = "STEADY_ON" if assigned_present else "OFF"
                else:
                    modes[assigned] = "NORMAL_BLINK"
        else:
            modes = (self._backend_guidance.copy() if self._backend_guidance is not None
                     else {slot: "OFF" for slot in slots})
        for slot in self._local_violations:
            modes[slot] = "SOS_BLINK"
        self._set_buzzer((self._backend_buzzer and not self.direct_mode)
                         or bool(self._local_violations))
        if self.esp.serial is not None and self._door_state_dirty:
            try:
                await self._send_door_states()
            except ConnectionError:
                self._last_esp_connection = False
            return
        if self.esp.serial is not None:
            async with self._led_policy_lock:
                if not self._door_state_dirty and (
                        force or modes != self._last_guidance or not self._last_esp_connection or
                        time.monotonic() - self._last_guidance_sent >= 5):
                    try:
                        await self._send_led_command({"v": 1, "type": "command", "id": str(uuid4()),
                                                      "action": "set_all_lights", "modes": modes})
                        self._last_guidance = modes.copy()
                        self._last_esp_connection = True
                        self._last_guidance_sent = time.monotonic()
                    except ConnectionError:
                        self._last_esp_connection = False

    async def _apply_guidance(self, guidance: dict) -> None:
        modes = guidance.get("modes")
        expected_slots = {f"P-{number:02d}" for number in range(1, 9)}
        expected_slots.update(f"M-{number:02d}" for number in range(1, 5))
        if not isinstance(modes, dict) or set(modes) != expected_slots or any(
                mode not in {"OFF", "STEADY_ON", "NORMAL_BLINK", "SOS_BLINK"}
                for mode in modes.values()):
            await self._clear_guidance()
            return
        self._backend_guidance = modes.copy()
        self._backend_buzzer = bool(guidance.get("buzzer"))
        await self._refresh_guidance()

    async def run(self) -> None:
        if self.settings["mode"] == "real":
            try:
                self.credential = read_credential(self.config.credential_file)
            except (OSError, PermissionError):
                self.fault = "device_credential_unavailable"
                LOG.exception("Hardware device credential unavailable")
                return
        try:
            self.gpio.open()
            self.gpio.sample_inputs()
            self.record_door_changes()
            self.ready = True
        except Exception:
            self.fault = "gpio_start_failed"
            LOG.exception("Hardware GPIO startup failed")
            return
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self._sample_loop())
                if self.settings["mode"] == "real":
                    tasks.create_task(self._esp_loop())
                    if self.direct_mode:
                        tasks.create_task(self._direct_event_loop())
                        tasks.create_task(self._local_guidance_loop())
                    else:
                        tasks.create_task(self._publish_loop())
        except Exception:
            self.fault = "hardware_loop_failed"
            LOG.exception("Hardware monitoring stopped")
        finally:
            self.ready = False
            self._unlock_chime_until = None
            self._set_buzzer(False)
            self._capture_light_off()
            await self._clear_guidance()
            self.esp.close()
            self.gpio.close()


def create_app(config: Config, settings: dict) -> FastAPI:
    service = HardwareService(config, settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(service.run())
        service.task = task
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="SAULI Pi local hardware", lifespan=lifespan)

    def authenticate_direct(authorization: str | None) -> None:
        if not service.direct_mode:
            raise HTTPException(status_code=404, detail="Direct transport is disabled")
        expected = settings.get("direct_api_token", "")
        supplied = authorization.removeprefix("Bearer ") if authorization else ""
        if not expected or not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=403, detail="Direct hardware authentication failed")

    @app.get("/health")
    def health():
        return {"ok": service.ready and service.task is not None and not service.task.done(),
                "mode": settings["mode"], "fault": service.fault}

    @app.get("/state")
    def state():
        return service.snapshot()

    @app.get("/v1/state")
    def direct_state(authorization: str | None = Header(default=None)):
        authenticate_direct(authorization)
        return service.snapshot()

    @app.post("/v1/sensor-simulation")
    async def sensor_simulation(payload: SimulatedPresence,
                                authorization: str | None = Header(default=None)):
        authenticate_direct(authorization)
        return await service.simulate_presence(payload)

    @app.post("/v1/commands")
    async def direct_command(command: DirectCommand,
                             authorization: str | None = Header(default=None)):
        authenticate_direct(authorization)
        result = await service.execute_direct_command(command.model_dump(mode="json"))
        return {**result, "snapshot": service.snapshot()}

    return app


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("/etc/sauli/controller.json"))
    parser.add_argument("--hardware", type=Path, default=Path("/etc/sauli/hardware.json"))
    args = parser.parse_args()
    import uvicorn
    settings = load_hardware(args.hardware)
    uvicorn.run(create_app(Config.load(args.config), settings),
                host=settings.get("direct_bind_host", "127.0.0.1"),
                port=int(settings.get("direct_port", 8765)), workers=1, reload=False)


if __name__ == "__main__":
    main()
