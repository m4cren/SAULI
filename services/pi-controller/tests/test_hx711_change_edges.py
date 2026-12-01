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
    # Different load distribution: item comes back but stays -13 g from
    # the original baseline. This must still be a confirmed return.
    _observe(session, "M-03", [-13.5, -13.1], first_seq=4)
    assert session.slots["M-03"].present is True
    assert session.slots["M-03"].baseline == 0.0
    assert session.slots["M-03"].delta == -13.1


def test_continued_lift_tracks_lowest_reading_before_return():
    session = _session({"M-03"})
    _observe(session, "M-03", [-9, -9.2, -25, -25.5], first_seq=2)
    assert session.slots["M-03"].present is False
    assert session.slots["M-03"].change_reference == -25.5
    # The return has positive movement from the actual lifted position,
    # although it still sits far below the original workflow reference.
    _observe(session, "M-03", [-16.5, -16.3], first_seq=6)
    assert session.slots["M-03"].present is True


def test_one_sample_or_subthreshold_reverse_noise_cannot_clear_warning():
    session = _session({"M-03"})
    _observe(session, "M-03", [-30, -30], first_seq=2)
    assert session.slots["M-03"].present is False
    _observe(session, "M-03", [-26, -25, -22.5], first_seq=4)
    assert session.slots["M-03"].present is False
    # One spike beyond 8 g is insufficient, regardless of sample replay.
    _observe(session, "M-03", [-20], first_seq=7)
    assert session.slots["M-03"].present is False
    session.observe(update(reading(), "M-03", -20, 7), "edge")
    assert session.slots["M-03"].present is False
    _observe(session, "M-03", [-20.5], first_seq=8)
    assert session.slots["M-03"].present is True


def test_new_edge_reference_allows_second_lift_after_return():
    session = _session({"M-03"})
    _observe(session, "M-03", [-22, -22], first_seq=2)
    assert session.slots["M-03"].present is False
    _observe(session, "M-03", [-12, -11.5], first_seq=4)
    assert session.slots["M-03"].present is True
    _observe(session, "M-03", [-22, -23], first_seq=6)
    assert session.slots["M-03"].present is False


def test_wrong_pocket_placement_clears_after_reverse_decrease_not_zero():
    session = _session(set())
    _observe(session, "P-03", [25, 25.2], first_seq=2)
    assert session.slots["P-03"].present is True
    _observe(session, "P-03", [19.5, 19.2], first_seq=4)
    assert session.slots["P-03"].present is False
    assert abs(session.slots["P-03"].delta) > session.restore_g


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

        for seq in (2, 3):
            await service._observe_local_telemetry(update(t, "M-03", -24.0, seq))
        assert service._local_violations == {"M-03": "wrong_removal"}
        assert service.gpio.outputs["buzzer"] is True

        # Returning to -13 g instead of 0 must still clear on first return.
        for seq in (4, 5):
            await service._observe_local_telemetry(update(t, "M-03", -13.0, seq))
        assert service._local_violations == {}
        assert service.gpio.outputs["buzzer"] is False
        assert service._local_present["M-03"] is True

    asyncio.run(exercise())
