"""Bounded, opt-in timing records for Pi-to-ESP compartment guidance."""

import time
from collections import OrderedDict

ACK_CODES = {"door_states_updated", "lights_updated", "light_updated", "duplicate_ignored",
             "invalid_door_states", "invalid_modes", "invalid_mode"}
PENDING_LIMIT = 32
ACK_TIMEOUT_SECONDS = 5.0


class LedDiagnostics:
    def __init__(self, emit, enabled: bool = False):
        self.emit = emit
        self.enabled = enabled
        self.pending: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def transition(self, door: str, previous: str | None, current: str) -> None:
        if self.enabled:
            self.emit("led_door_debounced", door=door, previous=previous, current=current)

    def _expire(self, now: float) -> None:
        expired = [command_id for command_id, (_, started) in self.pending.items()
                   if now - started >= ACK_TIMEOUT_SECONDS]
        for command_id in expired:
            action, started = self.pending.pop(command_id)
            self.emit("led_command_failed", command_id=command_id, action=action, reason="ack_timeout",
                      latency_ms=round((now - started) * 1000, 1))

    def sent(self, command_id: str, action: str, started: float,
             finished: float, *, doors: dict | None = None,
             active_modes: dict | None = None) -> None:
        if not self.enabled:
            return
        self._expire(finished)
        if len(self.pending) >= PENDING_LIMIT:
            evicted_id, (evicted_action, _) = self.pending.popitem(last=False)
            self.emit("led_command_failed", command_id=evicted_id,
                      action=evicted_action, reason="pending_limit")
        self.pending[command_id] = (action, started)
        fields = {"command_id": command_id, "action": action,
                  "write_latency_ms": round((finished - started) * 1000, 1)}
        if doors is not None:
            fields["doors"] = doors
        if active_modes is not None:
            fields["active_modes"] = active_modes
        self.emit("led_command_sent", **fields)

    def send_failed(self, command_id: str, action: str, started: float) -> None:
        if self.enabled:
            self.emit("led_command_failed", command_id=command_id, action=action,
                      reason="serial_write_failed",
                      latency_ms=round((time.monotonic() - started) * 1000, 1))

    def acknowledge(self, message: dict) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        self._expire(now)
        command_id = message.get("id")
        if not isinstance(command_id, str):
            return
        tracked = self.pending.pop(command_id, None)
        if tracked is None:
            return
        action, started = tracked
        code = message.get("code")
        code = code if isinstance(code, str) and code in ACK_CODES else "unknown"
        event = "led_command_ack" if message.get("type") == "ack" else "led_command_failed"
        self.emit(event, command_id=command_id, action=action, code=code,
                  latency_ms=round((now - started) * 1000, 1))
