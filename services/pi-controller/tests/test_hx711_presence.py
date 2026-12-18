"""HX711 migration regression tests: boot tare != empty, only workflow delta counts."""
import copy
import csv
import re
from pathlib import Path

import pytest

from sauli_pi.hx711_presence import BENCH_DISABLED_SLOTS, HX711PresenceSession

CODES = [f"P-{x:02}" for x in range(1, 9)] + [f"M-{x:02}" for x in range(1, 5)]


def reading(initial=0.0, *, sequence=1):
    return {"type": "telemetry", "sensor_mode": "hx711", "seq": sequence,
            "slots": [{"code": code, "grams": initial, "ready": True,
                       "calibrated": True, "tare_ready": True,
                       "fault": "", "raw": 1000} for code in CODES]}


def update(telemetry, code, grams, seq):
    changed = copy.deepcopy(telemetry)
    changed["seq"] = seq
    next(s for s in changed["slots"] if s["code"] == code)["grams"] = grams
    return changed


def get(telemetry, code):
    return next(s for s in telemetry["slots"] if s["code"] == code)


def test_boot_tared_occupied_retrieval_is_negative_change():
    expected = {code: code == "P-01" for code in CODES}
    initial = reading()  # Already-occupied 120 g wallet is zero-tared after reboot
    session = HX711PresenceSession(expected, initial, boot_id="abc")
    assert session.overlay(copy.deepcopy(initial))["slots"][0]["present"] is True
    session.observe(update(initial, "P-01", -120, 2), "abc")
    assert session.slots["P-01"].present is True  # no single-frame false positive
    moved = update(initial, "P-01", -119, 3)
    session.observe(moved, "abc")
    assert get(session.overlay(moved), "P-01")["present"] is False
    assert get(session.overlay(moved), "P-01")["weight_change_g"] == -119


def test_m03_logged_closure_vibration_keeps_provisional_removal_but_requires_final_evidence():
    fixture = Path(__file__).parent / "fixtures" / "m03_retrieval_144635.csv"
    expected = {code: code == "M-03" for code in CODES}
    initial = update(reading(sequence=3309), "M-03", 15.583, 3309)
    session = HX711PresenceSession(expected, initial, boot_id="m03", workflow_door="medium")
    with fixture.open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    for row in rows:
        seq = int(row["seq"])
        frame = update(initial, "M-03", float(row["grams"]), seq)
        session.observe(frame, "m03")
        if seq == 3323:
            assert session.slots["M-03"].present is False
            assert session.retrieval_removal_verified("M-03", final=True)
        if seq == 3336:
            assert session.slots["M-03"].present is False
            assert session.retrieval_removal_verified("M-03")
            assert not session.retrieval_removal_verified("M-03", final=True)
        if seq == 3345:
            assert session.retrieval_removal_verified("M-03", final=True)
    for seq in (3346, 3347):
        session.observe(update(initial, "M-03", 15.5, seq), "m03")
    assert session.slots["M-03"].present is True
    assert not session.retrieval_removal_verified("M-03")


def test_m03_logged_closure_vibration_does_not_start_pi_buzzer(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        service, settings = make_service(tmp_path, str(uuid4()))
        async def noop(_message):
            return None
        service.esp.send = noop
        service._weight_monitor = None
        initial = update(reading(sequence=3309), "M-03", 15.583, 3309)
        service.esp.last_telemetry = initial
        payload = command(settings["device_id"], "medium", "retrieval")
        payload["assigned_slot"] = "M-03"
        for entry in payload["expected_slots"]:
            entry["present"] = entry["code"] == "M-03"
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "medium", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "medium", "open")
        service._unlock_chime_until = None
        fixture = Path(__file__).parent / "fixtures" / "m03_retrieval_144635.csv"
        with fixture.open(newline="", encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
        for row in rows:
            seq = int(row["seq"])
            if row["phase"] == "door_closed" and service.gpio.doors["medium"].snapshot()["door"] != "closed":
                set_door(service, "medium", "closed")
            frame = update(initial, "M-03", float(row["grams"]), seq)
            service.esp.last_telemetry = frame
            await service._observe_local_telemetry(frame)
            if seq == 3336:
                assert service._local_provisional
                assert not service._local_violations
                assert not service.gpio.outputs["buzzer"]
        assert service._hx_session.retrieval_removal_verified("M-03", final=True)

    asyncio.run(run())


def test_sustained_m03_change_below_configured_threshold_is_not_placement():
    initial = update(reading(), "M-03", -1.058, 1)
    session = HX711PresenceSession({code: False for code in CODES}, initial, boot_id="m03")
    for seq in range(2, 12):
        session.observe(update(initial, "M-03", 12.95, seq), "m03")
    assert session.slots["M-03"].present is False
    for seq in (12, 13):
        session.observe(update(initial, "M-03", 14.599, seq), "m03")
    assert session.slots["M-03"].present is True


def test_placement_and_wrong_compartment_restoration():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="boot")
    for seq in (2, 3):
        session.observe(update(initial, "P-03", 25, seq), "boot")
    assert session.slots["P-03"].present is True
    for seq in (4, 5):
        session.observe(update(initial, "P-03", 0.5, seq), "boot")
    assert session.slots["P-03"].present is False
    for seq in (6, 7):
        session.observe(update(initial, "P-02", 12, seq), "boot")
    assert session.slots["P-02"].present is True


def test_noise_and_stale_frames_do_not_generate_events():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="boot")
    for seq, grams in ((2, 1), (3, 3.5), (4, 8), (5, 2), (6, 8), (7, 0)):
        session.observe(update(initial, "P-03", grams, seq), "boot")
    assert session.slots["P-03"].present is False
    moved = update(initial, "P-03", 10, 9)
    session.observe(moved, "boot")
    session.observe(moved, "boot")  # repeat same seq cannot count twice
    assert session.slots["P-03"].present is False
    session.observe(update(initial, "P-03", 11, 10), "boot")
    assert session.slots["P-03"].present is True


@pytest.mark.parametrize("occupied", [False, True])
def test_slow_drift_past_four_grams_stays_ready(occupied):
    initial = reading()
    session = HX711PresenceSession({c: occupied for c in CODES}, initial, boot_id="drift")
    for seq in range(2, 103):
        frame = update(initial, "P-01", (seq - 1) * 0.05, seq)
        session.observe(frame, "drift")
    assert session.slots["P-01"].present is occupied
    assert session.slots["P-01"].change_reference > 4.5
    assert session.slots["P-01"].baseline == 0.0
    assert get(session.overlay(frame), "P-01")["movement_status"] == "ready"


@pytest.mark.parametrize("resting", [23.5, -18.0])
def test_stable_nonzero_resting_weight_is_ready(resting):
    initial = reading(resting)
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="rest")
    for seq in range(2, 8):
        frame = update(initial, "M-01", resting + 0.05, seq)
        session.observe(frame, "rest")
    slot = get(session.overlay(frame), "M-01")
    assert slot["movement_status"] == "ready"
    assert slot["present"] is False


def test_slow_legitimate_placement_is_confirmed_without_absorbing_it():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="slow")
    for seq in range(2, 19):
        frame = update(initial, "P-01", min(4.5, (seq - 1) * 0.3), seq)
        session.observe(frame, "slow")
    assert session.slots["P-01"].present is True
    assert get(session.overlay(frame), "P-01")["movement_status"] == "increased"
    assert session.slots["P-01"].baseline == 0.0
    assert session.slots["P-01"].change_reference == 4.5


def test_wrong_direction_on_empty_slot_warns_then_restores():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="wrong")
    for seq in (2, 3):
        session.observe(update(initial, "P-02", -5, seq), "wrong")
    assert session.slots["P-02"].unexpected_direction == "decreased"
    assert session.slots["P-02"].present is False
    for seq in (4, 5):
        session.observe(update(initial, "P-02", 0, seq), "wrong")
    assert session.slots["P-02"].unexpected_direction is None
    assert session.slots["P-02"].present is False


@pytest.mark.parametrize("door", ["pocket", "medium"])
def test_workflow_attach_waits_for_fresh_stable_idle_reference(door):
    initial = reading()
    monitor = HX711PresenceSession(None, initial, boot_id="stable")
    expected = {code: code == ("P-02" if door == "pocket" else "M-03")
                for code in CODES}
    monitor.observe(reading(sequence=2), "stable")
    with pytest.raises(ValueError, match="hx711_baseline_unstable"):
        monitor.attach(expected, reading(sequence=3), workflow_door=door)
    monitor.observe(reading(sequence=3), "stable")
    monitor.attach(expected, reading(sequence=4), workflow_door=door)
    assert monitor.slots["P-02" if door == "pocket" else "M-03"].baseline == 0.0


def test_m03_transient_at_unlock_cannot_become_empty_slot_removal_baseline():
    initial = reading()
    session = HX711PresenceSession(None, initial, boot_id="m03-idle")
    for seq in (2, 3):
        session.observe(update(initial, "M-03", 0.1, seq), "m03-idle")
    expected = {code: code == "P-03" for code in CODES}
    with pytest.raises(ValueError, match="hx711_baseline_unstable"):
        session.attach(expected, update(initial, "M-03", 15.2, 4))
    session.attach(expected, update(initial, "M-03", 0.1, 5))
    assert session.slots["M-03"].baseline == 0.1
    for seq, weight in enumerate((-0.2, 0.3, -0.6, 0.2, -0.3, 0.1), 6):
        frame = update(initial, "M-03", weight, seq)
        session.observe(frame, "m03-idle")
        assert session.slots["M-03"].present is False
        assert session.slots["M-03"].unexpected_direction is None
    for seq in (12, 13):
        session.observe(update(initial, "P-03", -20.0, seq), "m03-idle")
    assert session.slots["P-03"].present is False
    assert session.slots["M-03"].present is False


def test_pi_diagnostics_and_workflow_share_one_movement_monitor(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "shared"
        service._weight_monitor = None
        initial = bench_frame()
        service.esp.last_telemetry = initial
        await service._observe_local_telemetry(initial)
        monitor = service._weight_monitor
        assert monitor is not None
        assert get(service._simulated_telemetry(copy.deepcopy(initial)), "P-01")[
            "movement_status"] == "ready"
        for seq in (2, 3):
            stable = bench_frame(seq=seq)
            await service._observe_local_telemetry(stable)
        service.esp.last_telemetry = stable
        payload = command(device_id, "pocket", "deposit")
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        assert service._hx_session is monitor
        for seq in (4, 5):
            frame = bench_frame(seq=seq)
            get(frame, "P-01")["bench_estimated_grams"] = 5.0
            await service._observe_local_telemetry(frame)
        service.esp.last_telemetry = frame
        snapshot = service.snapshot()
        assert get(snapshot["esp"]["telemetry"], "P-01")[
            "movement_status"] == "increased"
        assert snapshot["local_warning"]["assigned_present"] is True
        assert not snapshot["local_warning"]["active"]
    asyncio.run(run())


def test_pi_retrieval_ignores_other_door_m03_baseline_and_keeps_debug_in_sync(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "m03-workflow"
        service._weight_monitor = None
        initial = bench_frame()
        service.esp.last_telemetry = initial
        await service._observe_local_telemetry(initial)
        monitor = service._weight_monitor
        for seq in (2, 3):
            stable = bench_frame(seq=seq)
            await service._observe_local_telemetry(stable)
        payload = command(device_id, "pocket", "retrieval")
        payload["assigned_slot"] = "P-03"
        for entry in payload["expected_slots"]:
            entry["present"] = entry["code"] == "P-03"
        noisy = bench_frame(seq=4)
        get(noisy, "M-03")["bench_estimated_grams"] = 15.2
        service.esp.last_telemetry = noisy
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        assert service._hx_session is monitor
        assert service._hx_monitor_error is None
        normal = bench_frame(seq=5)
        await service._observe_local_telemetry(normal)
        assert service._hx_session is monitor
        assert get(service._simulated_telemetry(copy.deepcopy(normal)), "M-03")[
            "movement_status"] == "ready"
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        for seq, weight in enumerate((-0.5, 0.2, -0.8, 0.1), 6):
            frame = bench_frame(seq=seq)
            get(frame, "M-03")["bench_estimated_grams"] = weight
            await service._observe_local_telemetry(frame)
            assert not service._local_violations
        for seq in (10, 11):
            frame = bench_frame(seq=seq)
            get(frame, "P-03")["bench_estimated_grams"] = -20.0
            await service._observe_local_telemetry(frame)
        assert service._local_present["P-03"] is False
        assert service._local_present["M-03"] is False
        assert not service._local_violations

    asyncio.run(run())


def test_esp_bench_mask_pi_and_sql_use_same_disabled_slots():
    root = Path(__file__).resolve().parents[3]
    platformio = (root / "firmware/esp32-weight/platformio.ini").read_text()
    mask = int(re.search(r"SAULI_HX711_ENABLED_MASK=(0x[0-9A-Fa-f]+)", platformio).group(1), 16)
    firmware_disabled = {code for index, code in enumerate(CODES)
                         if mask & (1 << index) == 0}
    assert firmware_disabled == BENCH_DISABLED_SLOTS
    completion = (root / "supabase/migrations/202612120001_sauli_eight_sensor_bench_completion.sql").read_text()
    isolation = (root / "supabase/migrations/202612120005_sauli_isolate_disabled_bench_slots.sql").read_text()
    for code in BENCH_DISABLED_SLOTS:
        assert f"'{code}'" in completion
        assert f"'{code}'" in isolation
    reservation = (root / "supabase/migrations/202611020001_sauli_multi_unit_foundation.sql").read_text()
    assert "status = 'available' and is_active" in reservation


def test_target_unit_never_monitors_disabled_slots_with_full_sensor_frame(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from test_direct_commands import make_service

    service, _ = make_service(tmp_path, str(uuid4()))
    service.config = replace(service.config, unit_code="SAULI-LSPUSPCC-001")
    service.esp.boot_id = "full-frame"
    monitor = service._new_weight_monitor(reading(), {c: False for c in CODES})
    assert monitor.partial_bench
    assert monitor.unavailable_slots == BENCH_DISABLED_SLOTS
    assert not any(code in monitor.slots for code in BENCH_DISABLED_SLOTS)
    # Full-firmware readings cannot masquerade as the required disabled fault.
    assert get(monitor.overlay(reading()), "P-06")["present"] is None


def test_reboot_during_workflow_fails_closed():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="first")
    session.observe(update(initial, "P-01", 50, 2), "second")
    after = session.overlay(update(initial, "P-01", 51, 3))
    assert session.invalid
    assert all(s["present"] is None and s["ready"] is False for s in after["slots"])
    session.observe(update(initial, "P-01", 52, 4), "first")
    assert session.invalid


@pytest.mark.parametrize("change", ["unready", "no_tare", "missing_slot"])
def test_refuse_unsafe_baseline(change):
    t = reading()
    if change == "unready":
        t["slots"][0]["ready"] = False
    elif change == "no_tare":
        t["slots"][0]["tare_ready"] = False
    else:
        t["slots"].pop()
    with pytest.raises(ValueError):
        HX711PresenceSession({c: False for c in CODES}, t, boot_id="abc")


def test_sensor_dropout_cannot_be_counted_as_removal():
    expected = {c: c == "P-04" for c in CODES}
    initial = reading()
    session = HX711PresenceSession(expected, initial, boot_id="first")
    invalid = update(initial, "P-04", -80, 2)
    get(invalid, "P-04")["ready"] = False
    get(invalid, "P-04")["fault"] = "not_ready"
    session.observe(invalid, "first")
    assert session.slots["P-04"].present is True
    assert get(session.overlay(invalid), "P-04")["present"] is None


def test_pi_direct_workflow_hx711_wrong_compartment_buzzer_and_completion(tmp_path):
    """Exercise the existing Pi buzzer/warning/completion, not only the detector."""
    import asyncio
    from uuid import uuid4

    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _settings = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        payload = command(device_id, "pocket", "retrieval")
        t = reading()
        service.esp.boot_id = "hx-test"
        service._weight_monitor = None
        service.esp.last_telemetry = t
        # HX711 never advertises absolute occupancy after tare.
        for row in t["slots"]:
            row["present"] = None
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        # P-03 is occupied too, so lifting it is an unauthorized decrease.
        # Expected slots must be reflected before the operation starts.
        assert service._local_operation["assigned_slot"] == "P-01"
        assert service._hx_session is not None
        assert service._local_present["P-01"] is True
        for seq in (2, 3, 4, 5):
            t = update(t, "P-01", -120, seq)
            await service._observe_local_telemetry(t)
        assert service._local_provisional
        assert service._local_present["P-01"] is False
        # Simulate unauthorized placement in an EMPTY alternative slot.
        for seq in (6, 7):
            t = update(t, "P-03", 40, seq)
            await service._observe_local_telemetry(t)
        assert service._local_violations["P-03"] == "wrong_placement"
        assert service.gpio.outputs["buzzer"] is True
        # Return the unauthorized item; warning must clear.
        for seq in (8, 9):
            t = update(t, "P-03", 0, seq)
            await service._observe_local_telemetry(t)
        assert "P-03" not in service._local_violations
        assert service.gpio.outputs["buzzer"] is False
        set_door(service, "pocket", "closed")
        for seq in (10, 11, 12, 13):
            final = update(t, "P-01", -120, seq)
            await service._observe_local_telemetry(final)
        evidence, error = service._local_completion_evidence(final)
        assert error is None
        assert evidence["verified"] is True
        assert evidence["sensor_source"] == "esp32_hx711"
        assert evidence["observed_slots"]["P-01"] is False
    asyncio.run(run())


def test_per_slot_detection_threshold_without_changing_switch_state():
    initial = reading()
    session = HX711PresenceSession(
        {c: False for c in CODES}, initial, boot_id="test",
        threshold_g=5, restore_g=1, slot_thresholds_g={"P-02": 2.0})
    for seq in (2, 3):
        sample = update(initial, "P-02", 3.0, seq)
        session.observe(sample, "test")
    assert session.slots["P-02"].present
    assert not session.slots["P-03"].present
    for seq in (4, 5):
        sample = update(initial, "P-02", 0.2, seq)
        session.observe(sample, "test")
    assert not session.slots["P-02"].present


def test_wrong_item_lift_and_return_is_detectable_after_boot_tare():
    expected = {code: code in ("P-01", "P-02") for code in CODES}
    initial = reading()  # Both stored items were zero-tared at boot
    session = HX711PresenceSession(expected, initial, boot_id="rebooted")
    for seq in (2, 3):
        session.observe(update(initial, "P-02", -38, seq), "rebooted")
    assert session.slots["P-02"].present is False
    assert session.slots["P-01"].present is True
    for seq in (4, 5):
        session.observe(update(initial, "P-02", 0.3, seq), "rebooted")
    assert session.slots["P-02"].present is True


def test_movement_status_appears_only_after_stable_workflow_change():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="test")
    assert get(session.overlay(copy.deepcopy(initial)), "P-02")["movement_status"] == "ready"
    first = update(initial, "P-02", 12, 2)
    session.observe(first, "test")
    assert get(session.overlay(first), "P-02")["movement_status"] == "ready"
    second = update(initial, "P-02", 13, 3)
    session.observe(second, "test")
    assert get(session.overlay(second), "P-02")["movement_status"] == "increased"
    assert get(session.overlay(second), "P-01")["movement_status"] == "ready"
    restored = update(initial, "P-02", 0.1, 4)
    session.observe(restored, "test")
    session.observe(update(initial, "P-02", 0.2, 5), "test")
    assert get(session.overlay(restored), "P-02")["movement_status"] == "decreased"

def test_debug_reports_confirmed_lift_and_reboot_invalidates_it():
    initial = reading()
    expected = {c: c == "P-01" for c in CODES}
    session = HX711PresenceSession(expected, initial, boot_id="old")
    for seq in (2, 3):
        sample = update(initial, "P-01", -70, seq)
        session.observe(sample, "old")
    assert get(session.overlay(sample), "P-01")["movement_status"] == "decreased"
    session.observe(update(initial, "P-01", -69, 4), "new")
    assert get(session.overlay(sample), "P-01")["movement_status"] == "unavailable"


def test_global_pocket_change_threshold_four_grams_both_directions():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="pocket")
    for seq in (2, 3):
        session.observe(update(initial, "P-01", 3.9, seq), "pocket")
    assert not session.slots["P-01"].present  # below pocket tolerance
    for seq in (4, 5):
        session.observe(update(initial, "P-01", 4.0, seq), "pocket")
    assert session.slots["P-01"].present
    for seq in (6, 7):
        session.observe(update(initial, "P-01", 0.1, seq), "pocket")
    assert not session.slots["P-01"].present  # restored to baseline


def test_global_medium_change_threshold_fifteen_grams_both_directions():
    initial = reading()
    expected = {c: c == "M-01" for c in CODES}
    session = HX711PresenceSession(expected, initial, boot_id="medium")
    for seq in (2, 3):
        session.observe(update(initial, "M-01", -14.9, seq), "medium")
    assert session.slots["M-01"].present  # below medium tolerance
    for seq in (4, 5):
        session.observe(update(initial, "M-01", -15.0, seq), "medium")
    assert not session.slots["M-01"].present
    for seq in (6, 7):
        session.observe(update(initial, "M-01", -0.2, seq), "medium")
    assert session.slots["M-01"].present  # wrong item returned


def test_stationary_m03_diagnostic_capture_rejects_false_changes_at_fifteen_grams():
    import json
    from pathlib import Path

    samples = json.loads((Path(__file__).parent / "fixtures" /
                          "m03_stationary_replay.json").read_text(encoding="utf-8"))["samples"]
    assert len(samples) == 524
    initial = update(reading(), "M-03", samples[0]["bench_estimated_g"], samples[0]["seq"])

    def replay(medium_threshold):
        session = HX711PresenceSession(
            {code: code == "M-03" for code in CODES}, initial,
            boot_id="captured", medium_threshold_g=medium_threshold)
        changes = []
        for sample in samples[1:]:
            state = session.slots["M-03"]
            before = (state.present, state.unexpected_direction)
            session.observe(update(initial, "M-03", sample["bench_estimated_g"],
                                   sample["seq"]), "captured")
            after = (state.present, state.unexpected_direction)
            if after != before:
                changes.append(sample["seq"])
        return session, changes

    _, old_changes = replay(4.0)
    new_session, new_changes = replay(15.0)
    assert old_changes  # The same captured readings triggered the former detector.
    assert not new_changes
    assert new_session.slots["M-03"].present is True


def test_p07_retrieval_retains_verified_empty_reference_and_rejects_pressure_release():
    initial = update(reading(), "P-07", 2.316, 1)
    empty = {code: False for code in CODES}
    session = HX711PresenceSession(empty, initial, boot_id="p07")
    for seq in (2, 3):
        session.observe(update(initial, "P-07", 14.454, seq), "p07")
    assert session.slots["P-07"].present is True
    assert session.slots["P-07"].empty_reference == 2.316
    session.detach()
    occupied = {**empty, "P-07": True}
    for seq in (4, 5):
        session.observe(update(initial, "P-07", 14.454, seq), "p07")
    session.attach(occupied, update(initial, "P-07", 14.454, 6))
    assert session.slots["P-07"].empty_reference == 2.316
    session.ignore_frames(2)  # Fresh telemetry after the pocket door opens.
    for seq in (7, 8):
        session.observe(update(initial, "P-07", 14.454, seq), "p07")
    for seq in (9, 10):
        session.observe(update(initial, "P-07", 10.074, seq), "p07")
    assert session.slots["P-07"].present is True
    for seq in (11, 12):
        session.observe(update(initial, "P-07", 2.156, seq), "p07")
    assert session.slots["P-07"].present is False


def test_p07_dip_keeps_retrieval_guidance_blinking_until_real_lift(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        service, settings = make_service(tmp_path, str(uuid4()))
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "p07"
        initial = update(reading(), "P-07", 2.316, 1)
        monitor = HX711PresenceSession({code: False for code in CODES}, initial, boot_id="p07")
        for seq in (2, 3):
            monitor.observe(update(initial, "P-07", 14.454, seq), "p07")
        monitor.detach()
        for seq in (4, 5):
            monitor.observe(update(initial, "P-07", 14.454, seq), "p07")
        service._weight_monitor = monitor
        service.esp.last_telemetry = update(initial, "P-07", 14.454, 6)
        payload = command(settings["device_id"], "pocket", "retrieval")
        payload["assigned_slot"] = "P-07"
        for row in payload["expected_slots"]:
            row["present"] = row["code"] == "P-07"
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        assert service._hx_session._ignore_frames == 2
        await service._refresh_guidance(force=True)
        assert service._last_guidance["P-07"] == "NORMAL_BLINK"
        # Even a full empty-looking jolt during the door edge is ignored.
        for seq in (7, 8):
            await service._observe_local_telemetry(update(initial, "P-07", 2.156, seq))
        assert service._local_present["P-07"] is True
        for seq in (9, 10):
            await service._observe_local_telemetry(update(initial, "P-07", 10.074, seq))
        assert service._local_present["P-07"] is True
        assert service._local_operation["phase"] == "door_open"
        assert not service._local_provisional
        assert service._last_guidance["P-07"] == "NORMAL_BLINK"
        for seq in (11, 12):
            await service._observe_local_telemetry(update(initial, "P-07", 2.156, seq))
        assert service._local_present["P-07"] is False
        assert service._local_operation["phase"] == "item_verified"
        assert service._last_guidance["P-07"] == "OFF"

    asyncio.run(run())


def test_idle_resting_reference_catches_up_to_logged_p01_plateau():
    initial = bench_frame()
    get(initial, "P-01")["bench_estimated_grams"] = 67.684
    monitor = HX711PresenceSession(None, initial, boot_id="p01", partial_bench=True)
    for seq in (2, 3, 4):
        frame = bench_frame(seq=seq)
        get(frame, "P-01")["bench_estimated_grams"] = 71.244
        monitor.observe(frame, "p01")
    assert monitor.slots["P-01"].change_reference == 71.244
    assert monitor.slots["P-01"].last_direction is None


def test_ignored_other_door_change_does_not_follow_into_next_transaction():
    initial = bench_frame()
    expected = {code: code == "P-01" for code in CODES}
    monitor = HX711PresenceSession(expected, initial, boot_id="handoff",
                                   partial_bench=True, workflow_door="medium")
    for seq in (2, 3, 4):
        frame = bench_frame(seq=seq)
        get(frame, "P-01")["bench_estimated_grams"] = 5.0
        monitor.observe(frame, "handoff")
    assert monitor.slots["P-01"].present is True
    assert monitor.slots["P-01"].candidate is None
    assert monitor.slots["P-01"].unexpected_direction is None
    monitor.detach()
    for seq in (5, 6):
        resting = bench_frame(seq=seq)
        get(resting, "P-01")["bench_estimated_grams"] = 5.0
        monitor.observe(resting, "handoff")
    next_frame = bench_frame(seq=7)
    get(next_frame, "P-01")["bench_estimated_grams"] = 5.0
    monitor.attach(expected, next_frame, workflow_door="pocket")
    for seq in (8, 9):
        frame = bench_frame(seq=seq)
        get(frame, "P-01")["bench_estimated_grams"] = 5.0
        monitor.observe(frame, "handoff")
    assert monitor.slots["P-01"].present is True
    assert monitor.slots["P-01"].unexpected_direction is None
    for seq in (10, 11):
        monitor.observe(bench_frame(seq=seq), "handoff")
    assert monitor.slots["P-01"].present is False


def test_logged_p01_rise_is_ignored_during_m03_placement(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        service, settings = make_service(tmp_path, str(uuid4()))
        service.esp.boot_id = "p01-log"
        service._weight_monitor = None
        initial = bench_frame()
        get(initial, "P-01")["bench_estimated_grams"] = 67.684
        await service._observe_local_telemetry(initial)
        assert service._weight_monitor.slots["P-01"].change_reference == 67.684
        for seq in (2, 3):
            stable = bench_frame(seq=seq)
            get(stable, "P-01")["bench_estimated_grams"] = 67.684
            await service._observe_local_telemetry(stable)
        before_open = bench_frame(seq=4)
        get(before_open, "P-01")["bench_estimated_grams"] = 71.244
        service.esp.last_telemetry = before_open
        payload = command(settings["device_id"], "medium", "deposit")
        payload["assigned_slot"] = "M-03"
        next(row for row in payload["expected_slots"] if row["code"] == "P-01")["present"] = True
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        assert service._hx_session is service._weight_monitor
        assert service._hx_session.workflow_door == "medium"
        service.door_workflow.start(payload["id"], "medium", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "medium", "open")
        for seq, p01, m03 in ((5, 71.244, 0), (6, 71.244, 0),
                              (7, 71.703, 0), (8, 71.703, 0),
                              (9, 71.703, 20), (10, 71.703, 20)):
            frame = bench_frame(seq=seq)
            get(frame, "P-01")["bench_estimated_grams"] = p01
            get(frame, "M-03")["bench_estimated_grams"] = m03
            await service._observe_local_telemetry(frame)
            assert service._local_present["P-01"] is True
            assert "P-01" not in service._local_violations
        assert service._local_provisional
        assert service._local_present["M-03"] is True
        debug_p01 = get(service._simulated_telemetry(copy.deepcopy(frame)), "P-01")
        assert debug_p01["bench_estimated_grams"] == 71.703
        assert debug_p01["present"] is True
        set_door(service, "medium", "closed")
        for seq in (11, 12, 13, 14):
            frame = bench_frame(seq=seq)
            get(frame, "P-01")["bench_estimated_grams"] = 71.703
            get(frame, "M-03")["bench_estimated_grams"] = 20
            await service._observe_local_telemetry(frame)
        evidence, error = service._local_completion_evidence(frame)
        assert error is None and evidence["verified"]
        assert evidence["observed_slots"]["P-01"] is True
        assert evidence["observed_slots"]["M-03"] is True

    asyncio.run(run())


@pytest.mark.parametrize("door,operation,other,change", [
    ("pocket", "deposit", "M-01", 20.0),
    ("pocket", "retrieval", "M-01", -20.0),
    ("medium", "deposit", "P-01", 5.0),
    ("medium", "retrieval", "P-01", -5.0),
])
def test_other_closed_door_cannot_change_workflow_occupancy(
        tmp_path, door, operation, other, change):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        service, settings = make_service(tmp_path, str(uuid4()))
        service.esp.boot_id = "door-group"
        initial = bench_frame()
        service.esp.last_telemetry = initial
        payload = command(settings["device_id"], door, operation)
        next(row for row in payload["expected_slots"] if row["code"] == other)["present"] = operation == "retrieval"
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], door, "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, door, "open")
        for seq in (2, 3, 4, 5):
            frame = bench_frame(seq=seq)
            get(frame, other)["bench_estimated_grams"] = change
            await service._observe_local_telemetry(frame)
        assert service._local_present[other] is (operation == "retrieval")
        assert not service._local_violations
        assert not service._local_provisional
        target = payload["assigned_slot"]
        movement = (5.0 if door == "pocket" else 20.0) * (-1 if operation == "retrieval" else 1)
        for seq in (6, 7):
            frame = bench_frame(seq=seq)
            get(frame, other)["bench_estimated_grams"] = change
            get(frame, target)["bench_estimated_grams"] = movement
            await service._observe_local_telemetry(frame)
        assert service._local_provisional
        set_door(service, door, "closed")
        for seq in (8, 9, 10, 11):
            frame = bench_frame(seq=seq)
            get(frame, other)["bench_estimated_grams"] = change
            get(frame, target)["bench_estimated_grams"] = movement
            await service._observe_local_telemetry(frame)
        evidence, error = service._local_completion_evidence(frame)
        assert error is None and evidence["verified"]
        assert evidence["observed_slots"][other] is (operation == "retrieval")

    asyncio.run(run())


@pytest.mark.parametrize("door,wrong,occupied,change,warning", [
    ("pocket", "P-02", False, 5.0, "wrong_placement"),
    ("medium", "M-03", True, -20.0, "wrong_removal"),
])
def test_wrong_slot_behind_authorized_door_still_warns_and_restores(
        tmp_path, door, wrong, occupied, change, warning):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        service, settings = make_service(tmp_path, str(uuid4()))
        service.esp.boot_id = "same-group"
        service.esp.last_telemetry = bench_frame()
        payload = command(settings["device_id"], door, "deposit")
        next(row for row in payload["expected_slots"] if row["code"] == wrong)["present"] = occupied
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], door, "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, door, "open")
        for seq in (2, 3, 4, 5):
            frame = bench_frame(seq=seq)
            get(frame, wrong)["bench_estimated_grams"] = change
            await service._observe_local_telemetry(frame)
        assert service._local_violations == {wrong: warning}
        for seq in (6, 7):
            await service._observe_local_telemetry(bench_frame(seq=seq))
        assert service._local_present[wrong] is occupied
        assert not service._local_violations

    asyncio.run(run())


@pytest.mark.parametrize("door,other", [("pocket", "medium"), ("medium", "pocket")])
def test_other_door_open_is_separate_security_fault(tmp_path, monkeypatch, door, other):
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door
    import sauli_pi.hardware_service as hardware_service_module

    events = []
    monkeypatch.setattr(hardware_service_module, "log_event",
                        lambda event, **fields: events.append((event, fields)))
    service, settings = make_service(tmp_path, str(uuid4()))
    service.esp.last_telemetry = bench_frame()
    payload = command(settings["device_id"], door, "deposit")
    service._start_local_operation(payload, {"workflow_id": str(uuid4())})
    service.door_workflow.start(payload["id"], door, "closed")
    service.door_workflow.pulsing()
    service.door_workflow.unlock_activated()
    set_door(service, door, "open")
    set_door(service, other, "open")
    assert service._local_operation["phase"] == "fault"
    assert service.door_workflow.fault == "unauthorized_door_open"
    assert service._local_violations == {}
    assert any(event == "unauthorized_door_open" and fields["opened_door"] == other
               for event, fields in events)
    assert service._local_completion_evidence(bench_frame(seq=2))[1] == "LOCAL_WORKFLOW_NOT_CLOSED"


def test_category_thresholds_apply_to_wrong_compartment_events():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="wrong")
    for seq in (2, 3):
        t = update(update(initial, "P-02", 4.5, seq), "M-03", 3.5, seq)
        session.observe(t, "wrong")
    assert session.slots["P-02"].present  # wrong placement at pocket
    assert not session.slots["M-03"].present  # medium below threshold
    for seq in (4, 5):
        t = update(initial, "M-03", 15.5, seq)
        session.observe(t, "wrong")
    assert session.slots["M-03"].present


def test_hardware_threshold_configuration_defaults_and_bounds(tmp_path):
    import json
    from sauli_pi.hardware_service import load_hardware

    def config(**changes):
        path = tmp_path / "hardware.json"
        path.write_text(json.dumps({"mode": "simulation", **changes}))
        return load_hardware(path)

    settings = config(hx711_change_threshold_g=5)  # legacy key must not supersede new defaults
    assert settings["hx711_pocket_change_threshold_g"] == 4.0
    assert settings["hx711_medium_change_threshold_g"] == 15.0
    assert settings["hx711_baseline_wait_seconds"] == 5.0
    detector = HX711PresenceSession({code: False for code in CODES}, reading(), boot_id="defaults")
    assert detector.threshold_g == settings["hx711_pocket_change_threshold_g"]
    assert detector.medium_threshold_g == settings["hx711_medium_change_threshold_g"]
    assert detector.restore_g == settings["hx711_restore_threshold_g"]
    assert detector.stable_samples == settings["hx711_stable_telemetry_samples"]
    assert detector.slot_thresholds_g == settings["hx711_slot_thresholds_g"] == {}
    assert config(hx711_pocket_change_threshold_g=3.0)["hx711_pocket_change_threshold_g"] == 3.0
    assert config(hx711_medium_change_threshold_g=15.0)["hx711_medium_change_threshold_g"] == 15.0
    with pytest.raises(ValueError):
        config(hx711_pocket_change_threshold_g=2.9)
    with pytest.raises(ValueError):
        config(hx711_medium_change_threshold_g=15.1)
    assert config(hx711_slot_thresholds_g={"M-03": 15.0})["hx711_slot_thresholds_g"]["M-03"] == 15.0
    with pytest.raises(ValueError):
        config(hx711_slot_thresholds_g={"M-03": 15.1})
    assert config(hx711_slot_thresholds_g={"M-03": 3.0})["hx711_slot_thresholds_g"]["M-03"] == 3.0
    with pytest.raises(ValueError):
        config(hx711_slot_thresholds_g={"M-03": 2.9})
    with pytest.raises(ValueError):
        config(hx711_slot_thresholds_g={"P-01": 8.0})
    with pytest.raises(ValueError):
        config(hx711_baseline_wait_seconds=0)
    with pytest.raises(ValueError):
        config(hx711_baseline_wait_seconds=6)


def test_boot_tared_uncalibrated_bench_weight_changes_are_accepted():
    t = reading()
    for row in t["slots"]:
        row["calibrated"] = False
        row["grams"] = None
        row["bench_estimated_grams"] = 0.0
    session = HX711PresenceSession({c: False for c in CODES}, t, boot_id="bench")
    for seq in (2, 3):
        moved = copy.deepcopy(t)
        moved["seq"] = seq
        get(moved, "P-01")["bench_estimated_grams"] = 6.0
        session.observe(moved, "bench")
    assert session.slots["P-01"].present is True
    for seq in (4, 5):
        moved = copy.deepcopy(t)
        moved["seq"] = seq
        get(moved, "P-01")["bench_estimated_grams"] = 0.0
        session.observe(moved, "bench")
    assert session.slots["P-01"].present is False


def test_partial_bench_never_invents_readings_for_disabled_slots():
    t = reading()
    for row in t["slots"]:
        row["calibrated"] = False
        row["grams"] = None
        row["bench_estimated_grams"] = 0.0
    for disabled in ("M-02", "M-04", "P-06", "P-08"):
        r = get(t, disabled)
        r.update(ready=False, fault="disabled", bench_estimated_grams=None)
    assert HX711PresenceSession.is_partial_bench(t)
    session = HX711PresenceSession({c: False for c in CODES}, t,
                                   boot_id="bench", partial_bench=True)
    assert set(session.slots) == set(CODES) - {"M-02", "M-04", "P-06", "P-08"}
    observed = session.overlay(copy.deepcopy(t))
    assert get(observed, "M-02")["present"] is None
    assert get(observed, "M-04")["present"] is None


def bench_frame(*, seq=1, missing=("M-02", "M-04", "P-06", "P-08"), extra_unready=()):
    """Real bench reports all 12 slots, with four disabled channels."""
    t = reading(sequence=seq)
    for slot in t["slots"]:
        slot.update(grams=None, calibrated=False, bench_estimated_grams=0.0,
                    present=None)
        if slot["code"] in missing:
            slot.update(ready=False, fault="disabled", tare_ready=False,
                        bench_estimated_grams=None)
        if slot["code"] in extra_unready:
            slot.update(ready=False, fault="not_ready", tare_ready=False,
                        bench_estimated_grams=None)
    return t


def test_partial_bench_live_sensors_still_work_if_one_other_enabled_sensor_is_unready():
    t = bench_frame(extra_unready=("P-07",))
    session = HX711PresenceSession({c: False for c in CODES}, t,
                                   boot_id="bench", partial_bench=True)
    assert "M-01" in session.slots
    assert session.unavailable_slots == {"M-02", "M-04", "P-06", "P-07", "P-08"}
    assert not session.only_disabled_slots_missing()
    for seq in (2, 3):
        t = bench_frame(seq=seq, extra_unready=("P-07",))
        get(t, "M-01")["bench_estimated_grams"] = 23.0
        session.observe(t, "bench")
    assert get(session.overlay(copy.deepcopy(t)), "M-01")["present"] is True
    assert get(session.overlay(copy.deepcopy(t)), "P-07")["present"] is None


def test_pi_bench_medium_weight_change_and_missing_slots_do_not_block_local_evidence(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        payload = command(device_id, "medium", "deposit")
        service.esp.boot_id = "bench-boot"
        service._weight_monitor = None
        service.esp.last_telemetry = bench_frame()
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        assert service._hx_session is not None
        assert service._hx_session.only_disabled_slots_missing()
        assert service._hx_monitor_error is None
        service.door_workflow.start(payload["id"], "medium", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "medium", "open")
        for seq in (2, 3):
            t = bench_frame(seq=seq)
            get(t, "M-01")["bench_estimated_grams"] = 20.0
            await service._observe_local_telemetry(t)
        assert not service._local_provisional
        for seq in (4, 5):
            t = bench_frame(seq=seq)
            get(t, "M-01")["bench_estimated_grams"] = 20.0
            await service._observe_local_telemetry(t)
        assert service._local_provisional
        assert service._local_present["M-01"] is True
        assert not service._local_violations
        set_door(service, "medium", "closed")
        for seq in (6, 7, 8, 9):
            t = bench_frame(seq=seq)
            get(t, "M-01")["bench_estimated_grams"] = 20.0
            await service._observe_local_telemetry(t)
        evidence, error = service._local_completion_evidence(t)
        assert error is None
        assert evidence["verified"]
        assert evidence["unmonitored_slots"] == ["M-02", "M-04", "P-06", "P-08"]
        assert evidence["observed_slots"]["M-02"] is None
        assert evidence["observed_slots"]["M-04"] is None
        assert evidence["observed_slots"]["P-06"] is None
        assert evidence["observed_slots"]["P-08"] is None
        assert evidence["observed_slots"]["M-01"] is True
        assert evidence["sensor_source"] == "esp32_hx711_bench_partial"

    asyncio.run(run())


@pytest.mark.parametrize("operation,target_grams", [("deposit", 5.0), ("retrieval", -5.0)])
def test_ready_unrelated_sensors_do_not_block_completion(tmp_path, operation, target_grams):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "bench-ready"
        payload = command(device_id, "pocket", operation)
        initial = bench_frame()
        get(initial, "P-02")["bench_estimated_grams"] = 18.0
        get(initial, "M-03")["bench_estimated_grams"] = -12.0
        service.esp.last_telemetry = initial
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        for seq in (2, 3, 4, 5):
            frame = copy.deepcopy(initial)
            frame["seq"] = seq
            get(frame, "P-01")["bench_estimated_grams"] = target_grams
            await service._observe_local_telemetry(frame)
        assert service._local_provisional
        assert not service._local_violations
        rows = service._simulated_telemetry(copy.deepcopy(frame))["slots"]
        assert get({"slots": rows}, "P-02")["movement_status"] == "ready"
        assert get({"slots": rows}, "M-03")["movement_status"] == "ready"
        assert get({"slots": rows}, "P-01")["movement_status"] == (
            "increased" if operation == "deposit" else "decreased")
        set_door(service, "pocket", "closed")
        for seq in (6, 7, 8, 9):
            frame["seq"] = seq
            await service._observe_local_telemetry(frame)
        evidence, error = service._local_completion_evidence(frame)
        assert error is None
        assert evidence["verified"] is True
        assert evidence["observed_slots"]["P-01"] is (operation == "deposit")
    asyncio.run(run())


def test_wrong_item_removal_and_restoration_drive_warning_from_confirmed_edges(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "wrong-item"
        initial = bench_frame()
        service.esp.last_telemetry = initial
        payload = command(device_id, "pocket", "retrieval")
        next(row for row in payload["expected_slots"] if row["code"] == "P-02")["present"] = True
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        for seq in (2, 3, 4, 5):
            frame = bench_frame(seq=seq)
            get(frame, "P-02")["bench_estimated_grams"] = -5.0
            await service._observe_local_telemetry(frame)
        assert service._local_violations == {"P-02": "wrong_removal"}
        assert get(service._simulated_telemetry(copy.deepcopy(frame)), "P-02")[
            "movement_status"] == "decreased"
        for seq in (6, 7):
            frame = bench_frame(seq=seq)
            await service._observe_local_telemetry(frame)
        assert not service._local_violations
        assert service._local_present["P-02"] is True
        assert get(service._simulated_telemetry(copy.deepcopy(frame)), "P-02")[
            "movement_status"] == "increased"
    asyncio.run(run())


def test_door_closing_vibration_neither_warns_nor_verifies_early(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "vibration"
        initial = bench_frame()
        service.esp.last_telemetry = initial
        payload = command(device_id, "pocket", "deposit")
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        for seq in (2, 3):
            frame = bench_frame(seq=seq)
            get(frame, "P-01")["bench_estimated_grams"] = 5.0
            await service._observe_local_telemetry(frame)
        set_door(service, "pocket", "closed")
        for seq in (4, 5):
            frame = bench_frame(seq=seq)
            get(frame, "P-01")["bench_estimated_grams"] = 5.0
            get(frame, "P-02")["bench_estimated_grams"] = 5.0
            await service._observe_local_telemetry(frame)
            assert not service._local_violations
            assert service._local_completion_evidence(frame)[1] == "SENSOR_SETTLING"
        for seq in (6, 7, 8):
            frame = bench_frame(seq=seq)
            get(frame, "P-01")["bench_estimated_grams"] = 5.0
            await service._observe_local_telemetry(frame)
        assert not service._local_violations
        assert service._local_completion_evidence(frame)[1] is None
    asyncio.run(run())


def test_open_door_slow_placement_reaches_workflow_without_warning(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "slow-workflow"
        service.esp.last_telemetry = bench_frame()
        payload = command(device_id, "pocket", "deposit")
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        for seq in range(2, 20):
            frame = bench_frame(seq=seq)
            get(frame, "P-01")["bench_estimated_grams"] = min(4.5, (seq - 1) * 0.3)
            await service._observe_local_telemetry(frame)
        assert service._local_present["P-01"] is True
        assert service._local_provisional
        assert not service._local_violations
    asyncio.run(run())


def test_unrelated_open_door_drift_does_not_create_warning(tmp_path):
    import asyncio
    from uuid import uuid4
    from test_direct_commands import make_service, command, set_door

    async def run():
        device_id = str(uuid4())
        service, _ = make_service(tmp_path, device_id)
        async def noop(_message):
            return None
        service.esp.send = noop
        service.esp.boot_id = "drift-workflow"
        service.esp.last_telemetry = bench_frame()
        payload = command(device_id, "pocket", "deposit")
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        for seq in range(2, 103):
            frame = bench_frame(seq=seq)
            get(frame, "P-02")["bench_estimated_grams"] = (seq - 1) * 0.05
            await service._observe_local_telemetry(frame)
        assert not service._local_violations
        assert service._local_present["P-02"] is False
        assert get(service._simulated_telemetry(copy.deepcopy(frame)), "P-02")[
            "movement_status"] == "ready"
    asyncio.run(run())


def test_pi_bench_unready_assigned_sensor_does_not_prove_placement(tmp_path):
    from uuid import uuid4
    from test_direct_commands import make_service, command
    device_id = str(uuid4())
    service, _ = make_service(tmp_path, device_id)
    service.esp.boot_id = "bench-boot"
    service.esp.last_telemetry = bench_frame(extra_unready=("M-01",))
    payload = command(device_id, "medium", "deposit")
    service._start_local_operation(payload, None)
    assert service._hx_session is not None
    assert "M-01" not in service._hx_session.slots
    assert service._hx_monitor_error == "assigned_sensor_unavailable"
    assert not service._local_provisional


def test_bench_late_ready_channel_can_join_before_door_opens():
    expected = {c: False for c in CODES}
    t = bench_frame(extra_unready=("M-01",))
    session = HX711PresenceSession(expected, t, boot_id="boot", partial_bench=True)
    assert "M-01" not in session.slots
    recovered = bench_frame(seq=2)
    assert session.capture_late_ready(recovered) == ["M-01"]
    assert session.unavailable_slots == {"M-02", "M-04", "P-06", "P-08"}
    assert session.only_disabled_slots_missing()
    for seq in (3, 4):
        changed = bench_frame(seq=seq)
        get(changed, "M-01")["bench_estimated_grams"] = 35
        session.observe(changed, "boot")
    assert session.slots["M-01"].present


@pytest.mark.parametrize("disabled", ["P-06", "P-08", "M-02", "M-04"])
def test_masked_slot_cannot_be_authorized_as_target(tmp_path, disabled):
    from uuid import uuid4
    from test_direct_commands import make_service, command
    service, settings = make_service(tmp_path, str(uuid4()))
    service.esp.last_telemetry = bench_frame()
    door = "pocket" if disabled.startswith("P-") else "medium"
    payload = command(settings["device_id"], door)
    payload["assigned_slot"] = disabled
    with pytest.raises(ValueError, match="hardware_not_ready"):
        service._validate_direct_unlock(payload, door)


def test_unrelated_occupancy_does_not_block_authorized_door(tmp_path):
    from uuid import uuid4
    from test_direct_commands import make_service, command
    service, settings = make_service(tmp_path, str(uuid4()))
    payload = command(settings["device_id"], "medium")
    next(row for row in payload["expected_slots"] if row["code"] == "P-08")["present"] = True
    service._validate_direct_unlock(payload, "medium")


def test_unexpected_extra_mask_is_not_approved():
    from sauli_pi.hx711_presence import BENCH_DISABLED_SLOTS
    assert not HX711PresenceSession.is_partial_bench(
        bench_frame(missing=(*BENCH_DISABLED_SLOTS, "P-07")))
    assert not HX711PresenceSession.is_partial_bench(bench_frame(missing=("M-02", "M-04")))


def test_disabled_channel_never_recovers_within_masked_session():
    session = HX711PresenceSession({c: False for c in CODES}, bench_frame(),
                                   boot_id="bench", partial_bench=True)
    assert session.capture_late_ready(reading(sequence=2)) == []
    assert session.only_disabled_slots_missing()
    assert "P-06" not in session.slots
