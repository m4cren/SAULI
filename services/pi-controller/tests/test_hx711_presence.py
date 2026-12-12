"""HX711 migration regression tests: boot tare != empty, only workflow delta counts."""
import copy

import pytest

from sauli_pi.hx711_presence import HX711PresenceSession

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
        service.esp.last_telemetry = t
        # HX711 never advertises absolute occupancy after tare.
        for row in t["slots"]:
            row["present"] = None
        service._validate_direct_unlock(payload, "pocket")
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
        for seq in (2, 3):
            t = update(t, "P-01", -120, seq)
            await service._observe_local_telemetry(t)
        assert service._local_provisional
        assert service._local_present["P-01"] is False
        # Simulate unauthorized placement in an EMPTY alternative slot.
        for seq in (4, 5):
            t = update(t, "P-03", 40, seq)
            await service._observe_local_telemetry(t)
        assert service._local_violations["P-03"] == "wrong_placement"
        assert service.gpio.outputs["buzzer"] is True
        # Return the unauthorized item; warning must clear.
        for seq in (6, 7):
            t = update(t, "P-03", 0, seq)
            await service._observe_local_telemetry(t)
        assert "P-03" not in service._local_violations
        assert service.gpio.outputs["buzzer"] is False
        set_door(service, "pocket", "closed")
        final = update(t, "P-01", -120, 8)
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


def test_debug_movement_appears_only_after_stable_workflow_change():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="test")
    assert get(session.overlay(copy.deepcopy(initial)), "P-02")["movement"] is None
    first = update(initial, "P-02", 12, 2)
    session.observe(first, "test")
    assert get(session.overlay(first), "P-02")["movement"] is None
    second = update(initial, "P-02", 13, 3)
    session.observe(second, "test")
    assert get(session.overlay(second), "P-02")["movement"] == "placed"
    assert get(session.overlay(second), "P-01")["movement"] is None
    restored = update(initial, "P-02", 0.1, 4)
    session.observe(restored, "test")
    session.observe(update(initial, "P-02", 0.2, 5), "test")
    assert get(session.overlay(restored), "P-02")["movement"] is None

def test_debug_reports_confirmed_lift_and_reboot_invalidates_it():
    initial = reading()
    expected = {c: c == "P-01" for c in CODES}
    session = HX711PresenceSession(expected, initial, boot_id="old")
    for seq in (2, 3):
        sample = update(initial, "P-01", -70, seq)
        session.observe(sample, "old")
    assert get(session.overlay(sample), "P-01")["movement"] == "lifted"
    session.observe(update(initial, "P-01", -69, 4), "new")
    assert get(session.overlay(sample), "P-01")["movement"] is None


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


def test_global_medium_change_threshold_four_grams_both_directions():
    initial = reading()
    expected = {c: c == "M-01" for c in CODES}
    session = HX711PresenceSession(expected, initial, boot_id="medium")
    for seq in (2, 3):
        session.observe(update(initial, "M-01", -3.9, seq), "medium")
    assert session.slots["M-01"].present  # below medium tolerance
    for seq in (4, 5):
        session.observe(update(initial, "M-01", -4.0, seq), "medium")
    assert not session.slots["M-01"].present
    for seq in (6, 7):
        session.observe(update(initial, "M-01", -0.2, seq), "medium")
    assert session.slots["M-01"].present  # wrong item returned


def test_category_thresholds_apply_to_wrong_compartment_events():
    initial = reading()
    session = HX711PresenceSession({c: False for c in CODES}, initial, boot_id="wrong")
    for seq in (2, 3):
        t = update(update(initial, "P-02", 4.5, seq), "M-03", 3.5, seq)
        session.observe(t, "wrong")
    assert session.slots["P-02"].present  # wrong placement at pocket
    assert not session.slots["M-03"].present  # medium below threshold
    for seq in (4, 5):
        t = update(initial, "M-03", 4.5, seq)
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
    assert settings["hx711_medium_change_threshold_g"] == 4.0
    assert config(hx711_pocket_change_threshold_g=3.0)["hx711_pocket_change_threshold_g"] == 3.0
    assert config(hx711_medium_change_threshold_g=10.0)["hx711_medium_change_threshold_g"] == 10.0
    with pytest.raises(ValueError):
        config(hx711_pocket_change_threshold_g=2.9)
    with pytest.raises(ValueError):
        config(hx711_medium_change_threshold_g=10.1)
    assert config(hx711_slot_thresholds_g={"M-03": 3.0})["hx711_slot_thresholds_g"]["M-03"] == 3.0
    with pytest.raises(ValueError):
        config(hx711_slot_thresholds_g={"M-03": 2.9})
    with pytest.raises(ValueError):
        config(hx711_slot_thresholds_g={"P-01": 8.0})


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
        service.esp.last_telemetry = bench_frame()
        service._validate_direct_unlock(payload, "medium")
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
            get(t, "M-01")["bench_estimated_grams"] = 5.0
            await service._observe_local_telemetry(t)
        assert service._local_provisional
        assert service._local_present["M-01"] is True
        assert not service._local_violations
        set_door(service, "medium", "closed")
        t = bench_frame(seq=4)
        get(t, "M-01")["bench_estimated_grams"] = 5.0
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


def test_disabled_occupied_expectation_is_rejected(tmp_path):
    from uuid import uuid4
    from test_direct_commands import make_service, command
    service, settings = make_service(tmp_path, str(uuid4()))
    service.esp.last_telemetry = bench_frame()
    payload = command(settings["device_id"], "medium")
    next(row for row in payload["expected_slots"] if row["code"] == "P-08")["present"] = True
    with pytest.raises(ValueError, match="hardware_not_ready"):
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
