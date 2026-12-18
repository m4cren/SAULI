"""Passive journal diagnostics cover every live bench channel."""

import pytest

from sauli_pi.hx711_presence import HX711PresenceSession
from sauli_pi.weight_diagnostics import WeightDiagnostics
from test_hx711_presence import CODES, bench_frame, get


ACTIVE = ("P-01", "P-02", "P-03", "P-04", "P-05", "P-07", "M-01", "M-03")
DISABLED = ("P-06", "P-08", "M-02", "M-04")


@pytest.mark.parametrize("slot", ACTIVE)
def test_unexpected_change_captures_all_active_slots_with_bounded_history(slot):
    events = []
    now = [0.0]
    diagnostics = WeightDiagnostics(lambda event, **fields: events.append({"event": event, **fields}),
                                    "events", clock=lambda: now[0])
    initial = bench_frame()
    detector = HX711PresenceSession({code: False for code in CODES}, initial,
                                    boot_id="boot", partial_bench=True)
    for seq in range(2, 5):
        now[0] += 1
        frame = bench_frame(seq=seq)
        if seq >= 3:
            get(frame, slot)["bench_estimated_grams"] = 20.0
        before = {code: {"reference": state.change_reference, "candidate": state.candidate}
                  for code, state in detector.slots.items()}
        detector.observe(frame, "boot")
        diagnostics.observe(frame, detector, before)
    assert any(e["event"] == "hx711_weight_decision" and e["slot"] == slot
               and e["decision"] == "accepted" and e["classification"] == "unexpected"
               for e in events)
    assert any(e["event"] == "hx711_capture_sample" and e["period"] == "before"
               and any(item["slot"] == slot for item in e["slots"]) for e in events)
    assert set(detector.slots) == set(ACTIVE)
    assert not any(e.get("slot") in DISABLED and e["event"] == "hx711_weight_decision"
                   for e in events)
    assert not any(item["slot"] in DISABLED for e in events
                   if e["event"] == "hx711_capture_sample" for item in e["slots"])
    assert len(diagnostics.history) <= 512


@pytest.mark.parametrize("slot", DISABLED)
def test_disabled_channel_never_emits_weight_change(slot):
    events = []
    frame = bench_frame()
    detector = HX711PresenceSession({code: False for code in CODES}, frame,
                                    boot_id="boot", partial_bench=True)
    diagnostics = WeightDiagnostics(lambda event, **fields: events.append({"event": event, **fields}),
                                    "events")
    get(frame, slot)["raw"] = 999999
    detector.observe(frame, "boot")
    diagnostics.observe(frame, detector, {})
    assert any(e["event"] == "hx711_sensor_condition" and e["slot"] == slot
               and e["condition"] == "intentionally_disabled" for e in events)
    assert not any(e["event"] == "hx711_weight_decision" and e["slot"] == slot for e in events)


def test_off_mode_keeps_no_history_or_events():
    events = []
    detector = HX711PresenceSession({code: False for code in CODES}, bench_frame(),
                                    boot_id="boot", partial_bench=True)
    diagnostics = WeightDiagnostics(lambda event, **fields: events.append(event))
    diagnostics.observe(bench_frame(seq=2), detector, {})
    assert not diagnostics.history and not events


def test_expected_workflow_change_also_captures_before_and_after():
    events = []
    now = [0.0]
    diagnostics = WeightDiagnostics(lambda event, **fields: events.append({"event": event, **fields}),
                                    "events", clock=lambda: now[0])
    frame = bench_frame()
    detector = HX711PresenceSession({code: False for code in CODES}, frame,
                                    boot_id="boot", partial_bench=True)
    operation = {"assigned_slot": "P-07", "phase": "door_open"}
    for seq, grams in ((2, 0.0), (3, 12.0), (4, 12.0), (5, 12.0)):
        now[0] += 1
        frame = bench_frame(seq=seq)
        get(frame, "P-07")["bench_estimated_grams"] = grams
        before = {code: {"reference": state.change_reference, "candidate": state.candidate}
                  for code, state in detector.slots.items()}
        detector.observe(frame, "boot")
        diagnostics.observe(frame, detector, before, operation=operation)
    assert any(e["event"] == "hx711_weight_decision" and e.get("slot") == "P-07"
               and e.get("classification") == "expected_workflow_change" for e in events)
    assert any(e["event"] == "hx711_capture_sample" and e["period"] == "before" for e in events)
    assert any(e["event"] == "hx711_capture_sample" and e["period"] == "after" for e in events)


def test_closed_other_door_stays_in_diagnostics_without_weight_event():
    events = []
    diagnostics = WeightDiagnostics(
        lambda event, **fields: events.append({"event": event, **fields}), "events")
    initial = bench_frame()
    expected = {code: code == "P-01" for code in CODES}
    detector = HX711PresenceSession(expected, initial, boot_id="doors",
                                    partial_bench=True, workflow_door="medium")
    for seq in (2, 3, 4, 5):
        frame = bench_frame(seq=seq)
        get(frame, "P-01")["bench_estimated_grams"] = 5.0
        get(frame, "M-03")["bench_estimated_grams"] = 20.0 if seq >= 4 else 0.0
        before = {code: {"reference": state.change_reference, "candidate": state.candidate}
                  for code, state in detector.slots.items()}
        detector.observe(frame, "doors")
        diagnostics.observe(frame, detector, before,
                            operation={"assigned_slot": "M-03", "phase": "door_open"})
    assert not any(e["event"] == "hx711_weight_decision" and e.get("slot") == "P-01"
                   and e["decision"] == "accepted" for e in events)
    assert any(e["event"] == "hx711_weight_decision" and e.get("slot") == "M-03"
               and e["decision"] == "accepted" and e["reason"] == "stable_threshold_change"
               for e in events)
    assert any(item["slot"] == "P-01" and item["raw"] is not None
               and item["reason"] == "outside_authorized_door_group"
               for e in events if e["event"] == "hx711_capture_sample"
               for item in e["slots"])
