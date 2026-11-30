"""Workflow-scoped HX711 changes. Never infer occupancy from boot-tared zero.

This is independent of door authorization and the switch code path.
The door can open without HX711 readiness. Only stable weight changes can
prove item movement, never a zero reading after boot tare. Bench estimates
are approximate, not sensor-specific calibrated grams.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class SlotChange:
    baseline: float
    expected: bool
    present: bool
    candidate: bool | None = None
    samples: int = 0
    delta: float = 0.0


class HX711PresenceSession:
    """Convert stable signed changes into the existing boolean presence contract."""

    def __init__(self, expected: dict[str, bool], telemetry: dict, *,
                 threshold_g: float = 4.0, medium_threshold_g: float = 8.0,
                 restore_g: float = 2.0,
                 stable_samples: int = 2, boot_id: str,
                 slot_thresholds_g: dict[str, float] | None = None,
                 partial_bench: bool = False):
        self.boot_id = boot_id
        self.threshold_g = threshold_g
        self.medium_threshold_g = medium_threshold_g
        self.slot_thresholds_g = slot_thresholds_g or {}
        self.restore_g = restore_g
        self.stable_samples = stable_samples
        self.last_seq: int | None = None
        self.invalid = False
        self.partial_bench = partial_bench
        rows = telemetry.get("slots")
        if telemetry.get("sensor_mode") != "hx711" or not isinstance(rows, list):
            raise ValueError("hx711_mode_required")
        measurements = {row.get("code"): row for row in rows if isinstance(row, dict)}
        if set(measurements) != set(expected):
            raise ValueError("hx711_sensor_data_incomplete")
        self.slots: dict[str, SlotChange] = {}
        self.unavailable_slots: set[str] = set()
        self._expected_unavailable: dict[str, bool] = {}
        for code, present in expected.items():
            row = measurements[code]
            reading = self._reading(row)
            if not self._healthy(row):
                if partial_bench:
                    # Bench mode: a bad channel cannot silence all connected
                    # sensors. It remains unverified, never an item event.
                    self.unavailable_slots.add(code)
                    self._expected_unavailable[code] = present
                    continue
                raise ValueError("hx711_sensor_not_ready")
            self.slots[code] = SlotChange(float(reading), present, present)
        if not self.slots:
            raise ValueError("hx711_no_usable_sensors")

    @staticmethod
    def is_partial_bench(telemetry: dict) -> bool:
        rows = telemetry.get("slots")
        if telemetry.get("sensor_mode") != "hx711" or not isinstance(rows, list):
            return False
        disabled = {row.get("code") for row in rows if isinstance(row, dict)
                    and row.get("fault") == "disabled"}
        return disabled == {"M-02", "M-04"}

    @staticmethod
    def _reading(row: dict) -> float | None:
        # Prefer proper grams if supplied; otherwise the ESP's boot-tared
        # bench estimate lets us detect positive/negative movement with no
        # saved per-cell calibration. Its g units are approximate.
        grams = row.get("grams")
        return grams if HX711PresenceSession._valid_number(grams) else row.get("bench_estimated_grams")

    @classmethod
    def _healthy(cls, row: dict) -> bool:
        return (row.get("ready") is True and row.get("tare_ready") is True
                and row.get("fault") in (None, "")
                and cls._valid_number(cls._reading(row)))

    @staticmethod
    def _valid_number(value: object) -> bool:
        return type(value) in (float, int) and math.isfinite(value)

    def _change_threshold(self, code: str) -> float:
        # Use the same category-wide minimum change for deposits, retrievals,
        # and wrong-compartment detection. Per-slot calibration can override it.
        default = self.threshold_g if code.startswith("P-") else self.medium_threshold_g
        return self.slot_thresholds_g.get(code, default)

    def observe(self, telemetry: dict, boot_id: str | None) -> None:
        if self.invalid:
            return
        if boot_id != self.boot_id or telemetry.get("sensor_mode") != "hx711":
            self.invalid = True
            return
        sequence = telemetry.get("seq")
        if type(sequence) is not int:
            self.invalid = True
            return
        if self.last_seq is not None and sequence <= self.last_seq:
            return
        self.last_seq = sequence
        rows = telemetry.get("slots")
        if not isinstance(rows, list):
            return
        measurements = {row.get("code"): row for row in rows if isinstance(row, dict)}
        for code, state in self.slots.items():
            row = measurements.get(code, {})
            grams = self._reading(row)
            if not self._healthy(row):
                state.candidate = None
                state.samples = 0
                continue
            state.delta = float(grams) - state.baseline
            # Positive change means placement, negative means removal.
            # A return near the original baseline explicitly restores state.
            if abs(state.delta) <= self.restore_g:
                desired = state.expected
            elif not state.expected and state.delta >= self._change_threshold(code):
                desired = True
            elif state.expected and state.delta <= -self._change_threshold(code):
                desired = False
            else:
                state.candidate = None
                state.samples = 0
                continue
            if desired == state.present:
                state.candidate = None
                state.samples = 0
            else:
                if state.candidate == desired:
                    state.samples += 1
                else:
                    state.candidate = desired
                    state.samples = 1
                if state.samples >= self.stable_samples:
                    state.present = desired
                    state.candidate = None
                    state.samples = 0

    def capture_late_ready(self, telemetry: dict) -> list[str]:
        """Recover a boot-tared channel while the door is still closed.

        Caller must establish that no authorized door has opened yet; after
        opening, the baseline might already include the user's item movement.
        """
        if self.invalid:
            return []
        rows = {row.get("code"): row for row in telemetry.get("slots", [])
                if isinstance(row, dict)}
        recovered = []
        for code in sorted(self.unavailable_slots):
            row = rows.get(code, {})
            if self._healthy(row):
                expected = self._expected_unavailable[code]
                self.slots[code] = SlotChange(float(self._reading(row)), expected, expected)
                recovered.append(code)
        self.unavailable_slots.difference_update(recovered)
        return recovered

    def only_disabled_slots_missing(self) -> bool:
        """Bench finalization requires every live channel healthy."""
        return (self.partial_bench and self.unavailable_slots == {"M-02", "M-04"}
                and not self.invalid)

    def overlay(self, telemetry: dict) -> dict:
        """Decorate a copied telemetry frame; do not alter raw ESP data."""
        for row in telemetry.get("slots", []):
            state = self.slots.get(row.get("code"))
            if state is None:
                # Disabled bench channels have no observation. Do not reuse a
                # stale presence value or pretend they were verified.
                row["present"] = None
                continue
            row["baseline_g"] = state.baseline
            if self.invalid:
                row.update(ready=False, present=None, fault="hx711_restarted")
                row["weight_change_g"] = None
                row["movement"] = None
                continue
            grams = self._reading(row)
            healthy = self._healthy(row)
            row["weight_change_g"] = (round(float(grams) - state.baseline, 3)
                                      if healthy else None)
            row["present"] = state.present if healthy else None
            # Debug UI only: expose *confirmed* workflow changes after debounce.
            # Do not infer a movement from an isolated raw weight spike.
            row["movement"] = ("placed" if state.present else "lifted") if (
                healthy and state.present != state.expected) else None
        return telemetry
