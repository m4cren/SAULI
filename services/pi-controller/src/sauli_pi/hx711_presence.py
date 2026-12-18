"""Workflow-scoped HX711 changes. Never infer occupancy from boot-tared zero.

This is independent of door authorization.
The door unlocks only after HX711 readiness. Only stable weight changes can
prove item movement, never a zero reading after boot tare. Bench estimates
are approximate, not sensor-specific calibrated grams.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from sauli_pi.hx711_defaults import (MEDIUM_CHANGE_G, POCKET_CHANGE_G,
                                     RESTORE_G, SLOT_THRESHOLDS_G, STABLE_SAMPLES)

# Fixed allowlist for the reduced-capacity bench firmware.
BENCH_DISABLED_SLOTS = frozenset({"P-06", "P-08", "M-02", "M-04"})


def slot_behind_door(code: str, door: str) -> bool:
    """Whether a mapped HX711 channel is reachable through this door."""
    return code.startswith("P-") if door == "pocket" else code.startswith("M-")


@dataclass
class SlotChange:
    # The authorized session's starting reference stays fixed until detach.
    baseline: float
    expected: bool | None
    present: bool | None
    candidate: str | None = None
    samples: int = 0
    delta: float = 0.0
    # Stable resting reference for directional changes, never a peak load.
    change_reference: float = 0.0
    # Trusted empty level from a verified-empty workflow start. A load that
    # remains above it is not removed merely because hand pressure was released.
    empty_reference: float | None = None
    occupied_reference: float | None = None
    transition_reason: str | None = None
    violation_clear_reason: str | None = None
    empty_stable_samples: int = 0
    return_settling: bool = False
    return_stable_samples: int = 0
    ambiguous_movement: bool = False
    occupied_restore_samples: int = 0
    last_reading: float = 0.0
    last_direction: str | None = None
    unexpected_direction: str | None = None
    settled_samples: int = 0


class HX711PresenceSession:
    """Convert stable signed changes into the existing boolean presence contract."""

    def __init__(self, expected: dict[str, bool] | None, telemetry: dict, *,
                 threshold_g: float = POCKET_CHANGE_G,
                 medium_threshold_g: float = MEDIUM_CHANGE_G,
                 restore_g: float = RESTORE_G,
                 stable_samples: int = STABLE_SAMPLES, boot_id: str,
                 slot_thresholds_g: dict[str, float] | None = None,
                 partial_bench: bool = False, workflow_door: str | None = None):
        if workflow_door not in (None, "pocket", "medium"):
            raise ValueError("invalid_workflow_door")
        self.boot_id = boot_id
        self.workflow_door = workflow_door
        self._monitor_only = expected is None
        self.threshold_g = threshold_g
        self.medium_threshold_g = medium_threshold_g
        self.slot_thresholds_g = dict(slot_thresholds_g or SLOT_THRESHOLDS_G)
        self.restore_g = restore_g
        self.stable_samples = stable_samples
        self.last_seq: int | None = None
        self.invalid = False
        self.partial_bench = partial_bench
        self._ignore_frames = 0
        self._post_close_stable_frames: int | None = None
        rows = telemetry.get("slots")
        if telemetry.get("sensor_mode") != "hx711" or not isinstance(rows, list):
            raise ValueError("hx711_mode_required")
        measurements = {row.get("code"): row for row in rows if isinstance(row, dict)}
        if expected is not None and set(measurements) != set(expected):
            raise ValueError("hx711_sensor_data_incomplete")
        self.slots: dict[str, SlotChange] = {}
        self.unavailable_slots: set[str] = set()
        self._expected_unavailable: dict[str, bool] = {}
        for code in (expected if expected is not None else measurements):
            row = measurements[code]
            reading = self._reading(row)
            if not self._healthy(row) or (partial_bench and code in BENCH_DISABLED_SLOTS):
                if partial_bench or expected is None:
                    # Bench mode: a bad channel cannot silence all connected
                    # sensors. It remains unverified, never an item event.
                    self.unavailable_slots.add(code)
                    self._expected_unavailable[code] = (expected or {}).get(code, False)
                    continue
                raise ValueError("hx711_sensor_not_ready")
            present = expected[code] if expected is not None else None
            self.slots[code] = SlotChange(
                float(reading), present, present, change_reference=float(reading),
                last_reading=float(reading),
                empty_reference=float(reading) if present is False else None,
                occupied_reference=float(reading) if present is True else None)
        if not self.slots:
            raise ValueError("hx711_no_usable_sensors")

    @staticmethod
    def is_partial_bench(telemetry: dict) -> bool:
        rows = telemetry.get("slots")
        if telemetry.get("sensor_mode") != "hx711" or not isinstance(rows, list):
            return False
        disabled = {row.get("code") for row in rows if isinstance(row, dict)
                    and row.get("fault") == "disabled"}
        return disabled == BENCH_DISABLED_SLOTS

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

    def retrieval_removal_verified(self, code: str, *, final: bool = False) -> bool:
        """Keep a confirmed lift latched; demand full evidence after closure."""
        state = self.slots.get(code)
        if (state is None or state.expected is not True or state.present is not False
                or state.return_settling or state.ambiguous_movement
                or state.unexpected_direction is not None
                or state.occupied_reference is None):
            return False
        if not final:
            # Occupancy changes only after stable reverse samples. A short
            # cabinet vibration must not revoke that confirmed movement.
            return True
        if (state.baseline - state.last_reading < self._change_threshold(code)
                or state.occupied_reference - state.last_reading
                < self._change_threshold(code)):
            return False
        # A verified empty level from an earlier transaction is useful extra
        # evidence, but boot-tared occupied slots have no such reference.
        return (state.empty_reference is None
                or abs(state.last_reading - state.empty_reference) <= self.restore_g)

    def attach(self, expected: dict[str, bool], telemetry: dict, *,
               workflow_door: str | None = None) -> None:
        """Attach workflow occupancy to the same detector used by diagnostics."""
        if workflow_door not in (None, "pocket", "medium"):
            raise ValueError("invalid_workflow_door")
        rows = {row.get("code"): row for row in telemetry.get("slots", [])
                if isinstance(row, dict)}
        if set(rows) != set(expected) or self.invalid:
            raise ValueError("hx711_sensor_data_incomplete")
        sequence = telemetry.get("seq")
        if (self.last_seq is not None and
                (type(sequence) is not int or sequence < self.last_seq)):
            raise ValueError("hx711_baseline_stale")
        references: dict[str, float] = {}
        for code, state in self.slots.items():
            current = self._reading(rows[code])
            if not self._healthy(rows[code]) or current is None:
                continue
            value = float(current)
            if workflow_door is not None and not slot_behind_door(code, workflow_door):
                # The other closed door cannot create a workflow movement.
                # Refresh its reference without treating a stale offset as a
                # reason to reject the authorized group's session.
                references[code] = value
                continue
            if self.last_seq is not None:
                # The debug monitor already has a resting reference. Do not
                # rebase it onto one noisy unlock-time sample: when that
                # sample falls back, an empty slot looks like a removal.
                if (state.candidate is not None
                        or (state.expected is None
                            and state.settled_samples < self.stable_samples)
                        or abs(value - state.change_reference) >= self._change_threshold(code)):
                    raise ValueError("hx711_baseline_unstable")
                references[code] = state.change_reference
            else:
                references[code] = value
        self.workflow_door = workflow_door
        for code, state in self.slots.items():
            if code not in references:
                continue
            state.expected = expected[code]
            state.present = expected[code]
            state.baseline = references[code]
            state.change_reference = references[code]
            # A verified empty level observed before placement survives a
            # later occupied retrieval session on this same live monitor.
            # Boot-tared zero alone never creates an empty reference.
            state.empty_reference = (references[code] if not expected[code]
                                     else state.empty_reference)
            state.occupied_reference = (references[code] if expected[code]
                                        else state.occupied_reference)
            state.last_reading = float(self._reading(rows[code]))
            state.candidate = None
            state.samples = 0
            state.last_direction = None
            state.unexpected_direction = None
            state.transition_reason = None
            state.violation_clear_reason = None
            state.empty_stable_samples = 0
            state.return_settling = False
            state.return_stable_samples = 0
            state.ambiguous_movement = False
            state.occupied_restore_samples = 0
            state.settled_samples = 0
        self._expected_unavailable = {code: expected[code]
                                      for code in self.unavailable_slots}

    def detach(self) -> None:
        """Keep diagnostic movement history without retaining workflow occupancy."""
        self.workflow_door = None
        for state in self.slots.values():
            state.expected = None
            state.present = None
            state.unexpected_direction = None
            state.candidate = None
            state.samples = 0
            state.settled_samples = 0
        self._post_close_stable_frames = None

    def ignore_frames(self, count: int) -> None:
        """Discard short reed-edge vibrations without changing occupancy."""
        self._ignore_frames = max(self._ignore_frames, count)
        self._post_close_stable_frames = 0
        for state in self.slots.values():
            state.candidate = None
            state.samples = 0

    @property
    def settling(self) -> bool:
        return (self._ignore_frames > 0
                or (self._post_close_stable_frames is not None
                    and self._post_close_stable_frames < 2)
                or any(state.candidate is not None for state in self.slots.values()))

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
        unstable = False
        for code, state in self.slots.items():
            row = measurements.get(code, {})
            grams = self._reading(row)
            if not self._healthy(row):
                unstable = True
                state.candidate = None
                state.samples = 0
                state.empty_stable_samples = 0
                continue
            current = float(grams)
            previous_reading = state.last_reading
            state.transition_reason = None
            state.violation_clear_reason = None
            if (abs(current - state.last_reading) > 0.5
                    and (self.workflow_door is None
                         or slot_behind_door(code, self.workflow_door))):
                unstable = True
            state.delta = current - state.baseline
            if self._ignore_frames:
                state.candidate = None
                state.samples = 0
                state.empty_stable_samples = 0
                state.last_reading = current
                continue
            if (state.empty_reference is not None
                    and abs(current - state.empty_reference) <= self.restore_g):
                state.empty_stable_samples = min(
                    self.stable_samples, state.empty_stable_samples + 1)
            else:
                state.empty_stable_samples = 0
            if (self.workflow_door is not None
                    and not slot_behind_door(code, self.workflow_door)):
                # Keep raw readings and a current resting anchor for debug and
                # the next transaction, but never change workflow occupancy.
                state.candidate = None
                state.samples = 0
                state.unexpected_direction = None
                state.last_direction = None
                self._track_resting(state, current, unrestricted=True)
                state.last_reading = current
                continue
            threshold = self._change_threshold(code)
            displaced = (state.expected is not None and state.present != state.expected)
            active = displaced or state.unexpected_direction is not None
            reverse_threshold = max(self.restore_g, threshold - 0.25)
            reference = state.change_reference
            active_direction = state.unexpected_direction
            if active_direction is None and displaced:
                active_direction = "decreased" if state.expected else "increased"
            difference = current - reference
            limit = reverse_threshold if active and (
                (active_direction == "increased" and difference < 0) or
                (active_direction == "decreased" and difference > 0)) else threshold
            direction = ("increased" if difference >= limit else
                         "decreased" if difference <= -limit else None)
            # Once movement has been confirmed, more force in that direction
            # is not a new occupancy event. Likewise, releasing pressure on
            # a newly placed item is not removal while its relative load is
            # still above the empty-level hysteresis band. Diagnostics uses
            # this same rule without claiming absolute occupancy.
            known_loaded = (state.present is True or
                            (state.expected is None and state.last_direction == "increased"))
            near_empty = (state.empty_reference is not None
                          and abs(current - state.empty_reference) <= self.restore_g)
            pressure_reference = (state.empty_reference if state.empty_reference is not None
                                  else state.baseline if state.expected is None else None)
            near_occupied = (state.occupied_reference is not None
                             and abs(current - state.occupied_reference) <= self.restore_g)
            below_occupied = (state.occupied_reference is not None
                              and state.occupied_reference - current >= threshold)
            if state.expected is True and state.present is False and near_occupied:
                state.occupied_restore_samples = min(
                    self.stable_samples, state.occupied_restore_samples + 1)
                if state.occupied_restore_samples >= self.stable_samples:
                    state.present = True
                    state.return_settling = False
                    state.ambiguous_movement = False
                    state.transition_reason = "occupied_reference_restored"
                    state.unexpected_direction = None
                    state.candidate = None
                    state.samples = 0
                    state.change_reference = current
                    state.last_direction = "increased"
                    state.last_reading = current
                    continue
            else:
                state.occupied_restore_samples = 0
            pressure_release = (
                direction == "decreased" and known_loaded
                and state.unexpected_direction is None
                and ((pressure_reference is not None
                      and current - pressure_reference > self.restore_g)
                     or near_occupied))
            same_direction = (direction is not None and
                              (direction == active_direction
                               or (state.return_settling and direction == "increased")))
            if pressure_release or same_direction:
                state.candidate = None
                state.samples = 0
                # Settle to the actual resting reading, not the largest or
                # smallest reading reached while a hand is on the platform.
                if abs(current - state.last_reading) <= 0.5:
                    state.settled_samples += 1
                    if state.settled_samples >= self.stable_samples:
                        state.change_reference = current
                        state.settled_samples = 0
                else:
                    # This is the first sample of a new resting plateau.
                    state.settled_samples = 1
            elif direction is None:
                state.candidate = None
                state.samples = 0
                # An idle monitor can follow a stable subthreshold offset;
                # active workflow slots retain the tighter 1 g guard so a
                # gradual lightweight placement is not absorbed.
                self._track_resting(state, current,
                                    unrestricted=state.expected is None)
            else:
                state.settled_samples = 0
                if state.candidate == direction:
                    state.samples += 1
                else:
                    state.candidate = direction
                    state.samples = 1
                if state.samples >= self.stable_samples:
                    state.last_direction = direction
                    if state.expected is not None:
                        if state.unexpected_direction is not None:
                            if direction != state.unexpected_direction:
                                state.unexpected_direction = None
                                state.violation_clear_reason = "confirmed_reverse_movement"
                                # A return can also be a real placement after
                                # an erroneous downward load on an empty slot.
                                if (not state.present and direction == "increased"
                                        and state.empty_reference is not None
                                        and current - state.empty_reference >= threshold):
                                    state.present = True
                                    state.occupied_reference = current
                                    state.transition_reason = "placement_after_violation_clear"
                                elif state.present and direction == "decreased":
                                    # The reverse edge can be both a correction
                                    # and the assigned item's actual removal.
                                    # Compare with the occupied resting level;
                                    # a known empty level adds another guard.
                                    if below_occupied and (near_empty or state.empty_reference is None):
                                        state.present = False
                                        state.transition_reason = (
                                            "removal_after_violation_clear" if near_empty
                                            else "removal_after_violation_clear_relative")
                                    else:
                                        state.transition_reason = "pressure_release_rejected"
                        elif state.present == state.expected:
                            if (direction == "increased") == (not state.expected):
                                if (state.expected is True and
                                        (not below_occupied or
                                         (state.empty_reference is not None
                                          and not near_empty))):
                                    state.transition_reason = "pressure_release_rejected"
                                else:
                                    state.present = not state.expected
                                    state.transition_reason = (
                                        "placement_confirmed" if state.present
                                        else "removal_confirmed" if near_empty
                                        else "removal_confirmed_relative")
                                    if state.present:
                                        state.occupied_reference = current
                                    elif state.return_settling:
                                        state.ambiguous_movement = True
                                        state.return_settling = False
                            else:
                                state.unexpected_direction = direction
                                state.violation_clear_reason = None
                        elif (direction == "increased") == state.expected:
                            state.present = state.expected
                            state.transition_reason = (
                                "item_returned" if state.present else "item_removed_again")
                            if state.present:
                                state.return_settling = True
                                state.return_stable_samples = 0
                                state.ambiguous_movement = False
                    state.change_reference = current
                    state.candidate = None
                    state.samples = 0
                else:
                    unstable = True
            state.last_reading = current
            if state.return_settling and state.present is True:
                if abs(current - previous_reading) <= 0.15:
                    state.return_stable_samples += 1
                    if (state.return_stable_samples >= max(4, self.stable_samples * 2)
                            and current <= state.baseline + self.restore_g):
                        state.occupied_reference = current
                        state.return_settling = False
                        state.return_stable_samples = 0
                        state.transition_reason = "occupied_return_settled"
                else:
                    state.return_stable_samples = 0
        if self._ignore_frames:
            self._ignore_frames -= 1
        elif self._post_close_stable_frames is not None:
            self._post_close_stable_frames = (
                0 if unstable else self._post_close_stable_frames + 1)

    def _track_resting(self, state: SlotChange, current: float, *,
                       unrestricted: bool) -> None:
        difference = abs(current - state.change_reference)
        if (abs(current - state.last_reading) <= 0.15
                and (unrestricted or difference < 1.0)):
            state.settled_samples += 1
            if state.settled_samples >= 2:
                if state.expected is None:
                    state.baseline = current
                state.change_reference = current
        else:
            state.settled_samples = 0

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
            if (not self.partial_bench or code not in BENCH_DISABLED_SLOTS) and self._healthy(row):
                # An idle diagnostic monitor has no authoritative occupancy.
                # Only an attached workflow may restore its expected state.
                expected = (self._expected_unavailable[code]
                            if not self._monitor_only or self.workflow_door is not None else None)
                reading = float(self._reading(row))
                self.slots[code] = SlotChange(
                    reading, expected, expected, change_reference=reading,
                    last_reading=reading,
                    empty_reference=reading if expected is False else None,
                    occupied_reference=reading if expected is True else None)
                recovered.append(code)
        self.unavailable_slots.difference_update(recovered)
        return recovered

    def only_disabled_slots_missing(self) -> bool:
        """Bench finalization requires every live channel healthy."""
        return (self.partial_bench and self.unavailable_slots == BENCH_DISABLED_SLOTS
                and not self.invalid)

    def overlay(self, telemetry: dict) -> dict:
        """Decorate a copied telemetry frame; do not alter raw ESP data."""
        for row in telemetry.get("slots", []):
            state = self.slots.get(row.get("code"))
            if state is None:
                # Disabled bench channels have no observation. Do not reuse a
                # stale presence value or pretend they were verified.
                row["present"] = None
                row["movement_status"] = "unavailable"
                continue
            row["baseline_g"] = state.baseline
            if self.invalid:
                row.update(ready=False, present=None, fault="hx711_restarted")
                row["weight_change_g"] = None
                row["movement_status"] = "unavailable"
                continue
            grams = self._reading(row)
            healthy = self._healthy(row)
            row["weight_change_g"] = (round(float(grams) - state.baseline, 3)
                                      if healthy else None)
            row["present"] = state.present if healthy else None
            row["movement_status"] = (
                state.last_direction or "ready") if healthy else "unavailable"
        return telemetry
