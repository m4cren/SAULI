"""Regression tests: restoration is a stable reverse weight change, not baseline equality."""

import asyncio
from uuid import uuid4

from sauli_pi.hx711_presence import HX711PresenceSession
from test_hx711_presence import CODES, reading, update


def _session(occupied: set[str], boot: str = "edge"):
    return HX711PresenceSession(
        {code: code in occupied for code in CODES},
        reading(), boot_id=boot, stable_samples=2,
    )


def _observe(session, slot, values, first_seq=2, boot="edge"):
    source = reading()
    for seq, value in enumerate(values, first_seq):
        session.observe(update(source, slot, value, seq), boot)


def test_wrong_medium_lift_then_return_detects_reverse_change_without_original_weight():
    session = _session({"M-01", "M-03"})
    _observe(session, "M-03", [-24.0, -24.5])
    assert session.slots["M-03"].present is False
    # Different load distribution: item comes back but stays -9 g from
    # the original baseline. This must still be a confirmed return.
    _observe(session, "M-03", [-9.5, -9.1], first_seq=4)
    assert session.slots["M-03"].present is True
    assert session.slots["M-03"].baseline == 0.0
    assert session.slots["M-03"].delta == -9.1


def test_medium_reverse_edge_requires_two_samples_at_14_75_grams():
    session = _session({"M-03"})
    _observe(session, "M-03", [-25.0, -25.0])
    assert session.slots["M-03"].present is False
    _observe(session, "M-03", [-10.4, -10.4], first_seq=4)
    assert session.slots["M-03"].present is False  # 14.6 g is below reverse edge.
    _observe(session, "M-03", [-10.2, -10.2], first_seq=6)
    assert session.slots["M-03"].present is True  # 14.8 g, stable twice.


def test_continued_lift_adopts_stable_lower_reference_before_return():
    session = _session({"M-03"})
    _observe(session, "M-03", [-9, -9.2, -25, -25.5], first_seq=2)
    assert session.slots["M-03"].present is False
    assert session.slots["M-03"].change_reference == -25.5
    # The return has positive movement from the actual lifted position,
    # although it still sits far below the original workflow reference.
    _observe(session, "M-03", [-10.5, -10.3], first_seq=6)
    assert session.slots["M-03"].present is True


def test_one_sample_or_subthreshold_reverse_noise_cannot_clear_warning():
    session = _session({"M-03"})
    _observe(session, "M-03", [-30, -30], first_seq=2)
    assert session.slots["M-03"].present is False
    _observe(session, "M-03", [-28, -27, -26.5], first_seq=4)
    assert session.slots["M-03"].present is False
    # One spike beyond the reverse threshold is insufficient.
    _observe(session, "M-03", [-14.5], first_seq=7)
    assert session.slots["M-03"].present is False
    session.observe(update(reading(), "M-03", -14.5, 7), "edge")
    assert session.slots["M-03"].present is False
    _observe(session, "M-03", [-14.3], first_seq=8)
    assert session.slots["M-03"].present is True


def test_new_edge_reference_allows_second_lift_after_return():
    session = _session({"M-03"})
    _observe(session, "M-03", [-22, -22], first_seq=2)
    assert session.slots["M-03"].present is False
    _observe(session, "M-03", [-6, -5.5], first_seq=4)
    assert session.slots["M-03"].present is True
    _observe(session, "M-03", [-22, -23], first_seq=6)
    assert session.slots["M-03"].present is False


def test_wrong_pocket_placement_survives_pressure_release_then_clears_on_removal():
    session = _session(set())
    _observe(session, "P-03", [25, 25.2], first_seq=2)
    assert session.slots["P-03"].present is True
    _observe(session, "P-03", [19.5, 19.2], first_seq=4)
    assert session.slots["P-03"].present is True
    assert session.slots["P-03"].last_direction == "increased"
    # A real removal need not return to exactly zero.
    _observe(session, "P-03", [1.5, 1.2], first_seq=6)
    assert session.slots["P-03"].present is False
    assert session.slots["P-03"].last_direction == "decreased"


def test_p05_safety_glasses_replay_keeps_four_gram_safeguard():
    # Selected stable values from the P-05 field capture. They are ESP bench
    # estimates, not a known-mass calibration of this compartment.
    session = _session(set())
    _observe(session, "P-05", [2.977, 2.954, 2.948, 3.006, 3.309, 3.592,
                               3.229, 3.427], first_seq=2)
    assert session.slots["P-05"].present is False
    _observe(session, "P-05", [6.241, 6.196], first_seq=10)
    assert session.slots["P-05"].present is True


def test_pi_wrong_item_return_clears_warning_and_buzzer_after_single_return(tmp_path):
    from test_direct_commands import make_service, command, set_door

    async def exercise():
        service, settings = make_service(tmp_path, str(uuid4()))

        async def noop(_message):
            return None

        service.esp.send = noop
        payload = command(settings["device_id"], "medium", "retrieval")
        payload["expected_slots"] = [
            {**row, "present": row["present"] or row["code"] == "M-03"}
            for row in payload["expected_slots"]
        ]
        t = reading()
        service.esp.boot_id = "edge"
        service.esp.last_telemetry = t
        for row in t["slots"]:
            row["present"] = None
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "medium", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "medium", "open")

        for seq in (2, 3, 4, 5):
            await service._observe_local_telemetry(update(t, "M-03", -24.0, seq))
        assert service._local_violations == {"M-03": "wrong_removal"}
        assert service.gpio.outputs["buzzer"] is True

        # A stable 16 g reverse movement still clears without exact baseline equality.
        for seq in (6, 7):
            await service._observe_local_telemetry(update(t, "M-03", -8.0, seq))
        assert service._local_violations == {}
        assert service.gpio.outputs["buzzer"] is False
        assert service._local_present["M-03"] is True

    asyncio.run(exercise())


def test_pressure_release_keeps_p05_occupied_and_return_rearms_it():
    session = _session(set())
    _observe(session, "P-05", [25, 25, 30, 30, 13.8, 13.8])
    slot = session.slots["P-05"]
    assert slot.present is True
    assert slot.change_reference == 13.8
    assert slot.last_direction == "increased"
    _observe(session, "P-05", [0.3, 0.3], first_seq=8)
    assert slot.present is False
    assert slot.last_direction == "decreased"
    # Return with a different resting weight; no exact-weight match.
    _observe(session, "P-05", [10.0, 10.1], first_seq=10)
    assert slot.present is True
    assert slot.last_direction == "increased"
    assert slot.unexpected_direction is None


def test_pressure_release_uses_relative_nonzero_tare():
    session = HX711PresenceSession({c: False for c in CODES},
                                   reading(-4.9), boot_id="edge")
    initial = reading(-4.9)
    for seq, weight in enumerate([20.1, 20.1, -0.7, -0.7], 2):
        session.observe(update(initial, "P-05", weight, seq), "edge")
    slot = session.slots["P-05"]
    assert slot.present is True  # +4.2 g, even though the raw reading is negative.
    for seq in (6, 7):
        session.observe(update(initial, "P-05", -4.8, seq), "edge")
    assert slot.present is False
    for seq in (8, 9):
        session.observe(update(initial, "P-05", 0.0, seq), "edge")
    assert slot.present is True
    assert all(not state.present for code, state in session.slots.items() if code != "P-05")


def test_empty_slot_downward_excursion_then_real_placement_updates_occupancy():
    session = _session(set())
    _observe(session, "P-05", [-5, -5])
    slot = session.slots["P-05"]
    assert slot.present is False
    assert slot.unexpected_direction == "decreased"
    _observe(session, "P-05", [13.8, 13.8], first_seq=4)
    assert slot.present is True
    assert slot.unexpected_direction is None


def test_idle_debug_pressure_release_keeps_increased_status():
    session = HX711PresenceSession(None, reading(), boot_id="edge")
    _observe(session, "P-05", [25, 25, 13.8, 13.8])
    slot = session.slots["P-05"]
    assert slot.present is None  # diagnostics does not invent occupancy
    assert slot.last_direction == "increased"
    _observe(session, "P-05", [0.3, 0.3], first_seq=6)
    assert slot.last_direction == "decreased"


def test_pi_p05_pressure_release_no_warning_and_real_lift_return(tmp_path):
    from test_direct_commands import make_service, command, set_door

    async def exercise():
        service, settings = make_service(tmp_path, str(uuid4()))

        async def noop(_message):
            return None

        service.esp.send = noop
        payload = command(settings["device_id"], "pocket", "deposit")
        payload["assigned_slot"] = "P-05"
        t = reading()
        service.esp.boot_id = "edge"
        service.esp.last_telemetry = t
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        for seq, weight in enumerate([25, 25, 13.8, 13.8], 2):
            await service._observe_local_telemetry(update(t, "P-05", weight, seq))
        assert service._local_present["P-05"] is True
        assert service._local_violations == {}
        assert service._local_provisional
        for seq in (6, 7):
            await service._observe_local_telemetry(update(t, "P-05", 0.3, seq))
        assert service._local_violations == {"P-05": "wrong_removal"}
        for seq in (8, 9):
            await service._observe_local_telemetry(update(t, "P-05", 10.0, seq))
        assert service._local_violations == {}
        assert service._local_present["P-05"] is True
        assert not service.gpio.outputs["buzzer"]
        set_door(service, "pocket", "closed")
        for seq in range(10, 16):
            frame = update(t, "P-05", 10.0, seq)
            await service._observe_local_telemetry(frame)
        evidence, error = service._local_completion_evidence(frame)
        assert error is None
        assert evidence["observed_slots"]["P-05"] is True

    asyncio.run(exercise())


def test_pressure_without_item_cannot_remain_verified_after_release():
    session = _session(set())
    _observe(session, "P-05", [25, 25, 0.3, 0.3])
    assert session.slots["P-05"].present is False


def test_pressure_release_with_lightweight_four_gram_item():
    session = _session(set())
    _observe(session, "P-05", [25, 25, 4, 4, 18, 18, 4, 4])
    assert session.slots["P-05"].present is True
    assert session.slots["P-05"].last_direction == "increased"
    _observe(session, "P-05", [0.1, 0.1], first_seq=10)
    assert session.slots["P-05"].present is False
