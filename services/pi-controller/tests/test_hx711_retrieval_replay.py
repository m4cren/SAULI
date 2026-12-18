"""Replay the P-02 field incident with session-relative removal evidence."""

import asyncio
import csv
from pathlib import Path
from uuid import uuid4

import pytest

from sauli_pi.hx711_presence import HX711PresenceSession
from test_direct_commands import command, make_service, set_door
from test_hx711_presence import CODES, bench_frame, get, reading, update


CAPTURE = Path(__file__).parent / "fixtures" / "p02_retrieval_134226.csv"


def captured_readings():
    with CAPTURE.open(newline="", encoding="utf-8") as stream:
        return [(int(row["seq"]), float(row["grams"]), row["phase"])
                for row in csv.DictReader(stream)]


@pytest.mark.parametrize("trusted_empty", [None, -0.225])
def test_p02_captured_retrieval_rejects_loaded_pressure_release(trusted_empty):
    initial = update(reading(), "P-02", 89.087, 16718)
    session = HX711PresenceSession(
        {code: code == "P-02" for code in CODES}, initial,
        boot_id="p02", restore_g=3.0)
    slot = session.slots["P-02"]
    slot.empty_reference = trusted_empty
    saw_correction_and_removal = False
    for seq, grams, _phase in captured_readings():
        session.observe(update(initial, "P-02", grams, seq), "p02")
        if seq == 16729:  # -0.191 g, after the 98.484 g warning
            assert slot.unexpected_direction is None
            assert slot.present is False
            assert slot.violation_clear_reason == "confirmed_reverse_movement"
            assert slot.transition_reason == (
                "removal_after_violation_clear" if trusted_empty is not None
                else "removal_after_violation_clear_relative")
            assert session.retrieval_removal_verified("P-02")
            saw_correction_and_removal = True
        if seq == 16958:  # 71.651 g: pressure release, item still loaded
            assert not session.retrieval_removal_verified("P-02")
            assert slot.present is True
        assert slot.baseline == 89.087
        assert slot.empty_reference == trusted_empty
    assert saw_correction_and_removal
    assert session.retrieval_removal_verified("P-02")
    assert slot.occupied_reference < slot.baseline  # Stable returned-item level.


def test_p02_replay_completes_only_after_actual_removal_and_close(tmp_path):
    async def exercise():
        service, settings = make_service(tmp_path, str(uuid4()))

        async def noop(_message):
            return None

        service.esp.send = noop
        service.esp.boot_id = "p02"
        initial = bench_frame(seq=16718)
        get(initial, "P-02")["bench_estimated_grams"] = 89.087
        service.esp.last_telemetry = initial
        payload = command(settings["device_id"], "pocket", "retrieval")
        payload["assigned_slot"] = "P-02"
        for row in payload["expected_slots"]:
            row["present"] = row["code"] == "P-02"
        service._start_local_operation(payload, {"workflow_id": str(uuid4())})
        service.door_workflow.start(payload["id"], "pocket", "closed")
        service.door_workflow.pulsing()
        service.door_workflow.unlock_activated()
        set_door(service, "pocket", "open")
        assert service._hx_session.slots["P-02"].empty_reference is None
        for seq, grams, phase in captured_readings():
            if phase == "door_closed" and service._local_operation["phase"] != "door_closed":
                set_door(service, "pocket", "closed")
            frame = bench_frame(seq=seq)
            get(frame, "P-02")["bench_estimated_grams"] = grams
            await service._observe_local_telemetry(frame)
            if seq == 16958:
                assert not service._local_provisional
                assert service._local_operation["phase"] != "item_verified"
        evidence, error = service._local_completion_evidence(frame)
        assert error is None
        assert evidence["observed_slots"]["P-02"] is False
        assert service._local_operation["phase"] == "door_closed"

    asyncio.run(exercise())


def test_pressure_and_release_cannot_verify_retrieval_without_empty_reference():
    initial = update(reading(), "P-02", 89.087, 1)
    session = HX711PresenceSession(
        {code: code == "P-02" for code in CODES}, initial, boot_id="pressure")
    for seq, grams in enumerate((130.0, 130.0, 89.2, 89.1, 89.0), 2):
        session.observe(update(initial, "P-02", grams, seq), "pressure")
    slot = session.slots["P-02"]
    assert slot.empty_reference is None
    assert slot.baseline == 89.087
    assert slot.occupied_reference == 89.087
    assert slot.present is True
    assert slot.unexpected_direction is None
    assert not session.retrieval_removal_verified("P-02")


def test_removal_then_return_cannot_complete_retrieval():
    initial = update(reading(), "P-02", 89.087, 1)
    session = HX711PresenceSession(
        {code: code == "P-02" for code in CODES}, initial, boot_id="return")
    for seq, grams in enumerate((-0.2, -0.2), 2):
        session.observe(update(initial, "P-02", grams, seq), "return")
    assert session.retrieval_removal_verified("P-02")
    for seq, grams in enumerate((89.0, 89.0, 89.0), 4):
        session.observe(update(initial, "P-02", grams, seq), "return")
    assert session.slots["P-02"].present is True
    assert not session.retrieval_removal_verified("P-02")


def test_unsettled_return_and_second_lift_require_reconciliation():
    initial = update(reading(), "P-02", 89.087, 1)
    session = HX711PresenceSession(
        {code: code == "P-02" for code in CODES}, initial, boot_id="ambiguous")
    # The item returns only partway before another lift, so there is no
    # trustworthy resting occupied level for the second removal.
    for seq, grams in enumerate((-0.2, -0.2, 40.0, 40.0, -0.2, -0.2), 2):
        session.observe(update(initial, "P-02", grams, seq), "ambiguous")
    assert session.slots["P-02"].ambiguous_movement
    assert not session.retrieval_removal_verified("P-02")


def test_controller_restart_uses_new_relative_reference_and_reconciles_interruption(tmp_path):
    async def exercise():
        device_id = str(uuid4())
        interrupted, _ = make_service(tmp_path, device_id)
        interrupted.esp.boot_id = "old-boot"
        interrupted.esp.last_telemetry = bench_frame()
        payload = command(device_id, "pocket", "retrieval")
        interrupted._start_local_operation(payload, {"workflow_id": str(uuid4())})
        assert interrupted._local_operation is not None

        restarted, _ = make_service(tmp_path, device_id)
        assert restarted._local_operation is None
        assert restarted._boot_recovery_snapshot_pending
        assert not any(row.get("durable") for row in restarted._direct_events)

        async def noop(_message):
            return None

        restarted.esp.send = noop
        restarted.esp.boot_id = "new-boot"
        initial = bench_frame()
        restarted.esp.last_telemetry = initial
        await restarted._observe_local_telemetry(initial)
        for seq in (2, 3):
            stable = bench_frame(seq=seq)
            restarted.esp.last_telemetry = stable
            await restarted._observe_local_telemetry(stable)
        # A new authorized command supplies the database's occupied state.
        restarted._start_local_operation(payload, {"workflow_id": str(uuid4())})
        assert restarted._hx_session is restarted._weight_monitor
        slot = restarted._hx_session.slots[payload["assigned_slot"]]
        assert slot.expected is True and slot.empty_reference is None
        assert slot.baseline == 0.0
        restarted.door_workflow.start(payload["id"], "pocket", "closed")
        restarted.door_workflow.pulsing()
        restarted.door_workflow.unlock_activated()
        set_door(restarted, "pocket", "open")
        for seq in range(4, 8):
            frame = bench_frame(seq=seq)
            get(frame, payload["assigned_slot"])["bench_estimated_grams"] = -20.0
            restarted.esp.last_telemetry = frame
            await restarted._observe_local_telemetry(frame)
        assert restarted._local_provisional
        set_door(restarted, "pocket", "closed")
        assert restarted._local_completion_evidence(frame)[1] == "POST_CLOSE_SEQUENCE_REQUIRED"
        for seq in range(8, 14):
            frame = bench_frame(seq=seq)
            get(frame, payload["assigned_slot"])["bench_estimated_grams"] = -20.0
            restarted.esp.last_telemetry = frame
            await restarted._observe_local_telemetry(frame)
        evidence, error = restarted._local_completion_evidence(frame)
        assert error is None
        assert evidence["observed_slots"][payload["assigned_slot"]] is False

    asyncio.run(exercise())
