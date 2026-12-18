"""Passive, bounded HX711 journal evidence. Never changes detector decisions."""

from collections import deque
from datetime import UTC, datetime
import math
import time

from sauli_pi.hx711_presence import BENCH_DISABLED_SLOTS, slot_behind_door


class WeightDiagnostics:
    def __init__(self, emit, mode: str = "off", *, clock=time.monotonic):
        self.emit = emit
        self.mode = mode if mode in {"events", "trace"} else "off"
        self.clock = clock
        # At 2 Hz this holds >30 s; maxlen also bounds memory during frame floods.
        self.history = deque(maxlen=512)
        self.post_until = 0.0
        self.last_condition: dict[str, str] = {}

    @staticmethod
    def number(value):
        return round(value, 3) if type(value) in (int, float) and math.isfinite(value) else None

    def observe(self, telemetry, detector, before, *, operation=None, connection="online",
                telemetry_age_s=None, frame_errors=0):
        if self.mode == "off":
            return
        now = self.clock()
        rows = {row.get("code"): row for row in telemetry.get("slots", []) if isinstance(row, dict)}
        frame = []
        confirmed = []
        for code in sorted(rows.keys() | detector.slots.keys() | detector.unavailable_slots):
            row = rows.get(code, {})
            state = detector.slots.get(code)
            disabled = detector.partial_bench and code in BENCH_DISABLED_SLOTS
            if disabled:
                condition = "intentionally_disabled"
            elif state is None or detector.invalid or not detector._healthy(row):
                condition = "active_sensor_unavailable"
            else:
                condition = "ready"
            if self.last_condition.get(code) != condition:
                self.emit("hx711_sensor_condition", slot=code, condition=condition,
                          fault=row.get("fault"), ready=row.get("ready"),
                          tare_ready=row.get("tare_ready"))
            self.last_condition[code] = condition
            if disabled:
                continue  # No movement evidence can originate from a disabled channel.
            reading = detector._reading(row) if state else None
            previous = before.get(code)
            delta = (float(reading) - state.baseline if state and self.number(reading) is not None else None)
            reference_delta = (float(reading) - state.change_reference if state and self.number(reading) is not None else None)
            accepted = bool(state and previous and previous["candidate"] and
                            (state.violation_clear_reason is not None
                             or state.transition_reason not in (None, "pressure_release_rejected")
                             or (state.last_direction and
                                 abs(state.change_reference - previous["reference"])
                                 >= detector._change_threshold(code))))
            if condition != "ready":
                reason = "sensor_unavailable"
            elif (detector.workflow_door is not None
                    and not slot_behind_door(code, detector.workflow_door)):
                reason = "outside_authorized_door_group"
            elif accepted:
                reason = "stable_threshold_change"
            elif detector._ignore_frames or detector._post_close_stable_frames == 0:
                reason = "door_settling_debounce"
            elif state.candidate:
                reason = "awaiting_stable_samples"
            elif reference_delta is not None and abs(reference_delta) < detector._change_threshold(code):
                reason = "below_threshold_or_resting"
            else:
                reason = "rejected_or_suppressed_by_shared_detector"
            item = dict(slot=code, sequence=telemetry.get("seq"), raw=self.number(row.get("raw")),
                        calibrated_g=self.number(row.get("grams")),
                        bench_estimated_g=self.number(row.get("bench_estimated_grams")),
                        filtered_g=self.number(reading), resting_baseline_g=self.number(state.change_reference) if state else None,
                        session_baseline_g=self.number(state.baseline) if state else None,
                        delta_g=self.number(delta), reference_delta_g=self.number(reference_delta),
                        threshold_g=detector._change_threshold(code), restore_threshold_g=detector.restore_g,
                        candidate=state.candidate if state else None, stable_samples=state.samples if state else 0,
                        required_samples=detector.stable_samples, settling=detector.settling,
                        expected_occupied=state.expected if state else None,
                        detected_occupied=state.present if state and condition == "ready" else None,
                        empty_reference_g=self.number(state.empty_reference) if state else None,
                        occupied_reference_g=self.number(state.occupied_reference) if state else None,
                        empty_stable_samples=state.empty_stable_samples if state else 0,
                        retrieval_removal_verified=(detector.retrieval_removal_verified(code)
                                                     if state else False),
                        retrieval_final_verified=(detector.retrieval_removal_verified(code, final=True)
                                                  if state else False),
                        return_settling=state.return_settling if state else False,
                        ambiguous_movement=state.ambiguous_movement if state else False,
                        occupancy_transition_reason=state.transition_reason if state else None,
                        violation_clearing_reason=state.violation_clear_reason if state else None,
                        last_direction=state.last_direction if state else None,
                        unexpected_direction=state.unexpected_direction if state else None,
                        sensor_condition=condition, fault=row.get("fault"),
                        ready=row.get("ready"), tare_ready=row.get("tare_ready"),
                        connection=connection, telemetry_age_s=self.number(telemetry_age_s),
                        frame_errors=frame_errors, decision="accepted" if accepted else "rejected",
                        reason=reason, workflow_phase=operation.get("phase") if operation else None,
                        assigned_slot=operation.get("assigned_slot") if operation else None)
            frame.append(item)
            if accepted:
                unexpected = (operation is None or code != operation.get("assigned_slot")
                              or state.unexpected_direction is not None)
                confirmed.append((item, unexpected))
            elif previous and previous["candidate"] and not state.candidate:
                self.emit("hx711_weight_decision", **item)
        if not frame:
            return
        stamp = datetime.now(UTC).isoformat()
        self.history.append((now, stamp, frame))
        while self.history and now - self.history[0][0] > 30:
            self.history.popleft()
        # Capture expected workflow changes too: a false provisional removal
        # can otherwise leave no before/after evidence.
        triggered = bool(confirmed)
        if triggered and now >= self.post_until:
            self.emit("hx711_capture_start", timestamp=stamp, pre_seconds=30, post_seconds=30)
            for _, captured_at, items in list(self.history):
                self.emit("hx711_capture_sample", timestamp=captured_at, period="before", slots=items)
        if triggered:
            self.post_until = max(self.post_until, now + 30)
        for item, unexpected in confirmed:
            self.emit("hx711_weight_decision", timestamp=stamp,
                      classification="unexpected" if unexpected else "expected_workflow_change",
                      **item)
        if self.mode == "trace" or (now < self.post_until and not triggered):
            self.emit("hx711_capture_sample", timestamp=stamp,
                      period="trace" if self.mode == "trace" else "after", slots=frame)
