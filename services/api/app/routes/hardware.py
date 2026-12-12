"""Device-scoped hardware telemetry and a public, sanitized read-only view."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth.dependencies import get_admin_user
from app.auth.kiosk import get_device, get_kiosk_session
from app.core.errors import ServiceError
from app.schemas.auth import UserResponse

router = APIRouter(prefix="/api/hardware", tags=["hardware"])
Device = Annotated[dict, Depends(get_device)]
Kiosk = Annotated[dict, Depends(get_kiosk_session)]
Admin = Annotated[UserResponse, Depends(get_admin_user)]


class DoorState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    raw_level: Literal[0, 1] | None = None
    door: Literal["open", "closed", "unknown"] = "unknown"


class PiState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["real"]
    doors: dict[Literal["medium", "pocket"], DoorState]
    outputs: dict[Literal["main_light", "buzzer", "medium_solenoid", "pocket_solenoid", "pocket_light_gate", "medium_light_gate"], bool]
    lock_feedback: Literal["unavailable"] = "unavailable"


class SlotReading(BaseModel):
    model_config = ConfigDict(extra="ignore")
    code: str = Field(pattern=r"^(P-0[1-8]|M-0[1-4])$")
    ready: bool = False
    raw: int | None = None
    grams: float | None = None
    present: bool | None = None
    calibrated: bool = False
    tare_ready: bool = False
    bench_estimated_grams: float | None = None
    baseline_g: float | None = None
    weight_change_g: float | None = None
    movement_status: Literal["ready", "increased", "decreased", "unavailable"] | None = None
    light_command: bool = False
    fault: str | None = Field(default=None, max_length=40)


class Telemetry(BaseModel):
    model_config = ConfigDict(extra="ignore")
    v: Literal[1]
    type: Literal["telemetry"]
    sensor_mode: Literal["hx711"] | None = None
    seq: int = Field(ge=0)
    uptime_ms: int = Field(ge=0)
    slots: list[SlotReading] = Field(max_length=12)


class EspState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    connection: Literal["online", "stale", "offline"]
    frame_errors: int = Field(default=0, ge=0)
    error: str | None = Field(default=None, max_length=40)
    telemetry: Telemetry | None = None
    boot_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    telemetry_at: datetime | None = None


class HardwareEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")
    at: datetime
    kind: Literal[
        "esp_hello", "esp_disconnected", "backend_unavailable",
        "command_accepted", "command_completed", "command_rejected", "command_failed",
        "output_activated", "output_deactivated", "workflow_door_opened",
        "workflow_door_closed", "workflow_open_timeout", "workflow_close_timeout",
        "medium_door_open", "medium_door_closed",
        "pocket_door_open", "pocket_door_closed",
    ]
    command_id: UUID | None = None


class DoorWorkflowState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    command_id: UUID | None = None
    door: Literal["medium", "pocket"] | None = None
    phase: Literal["idle", "requested", "pulsing", "awaiting_open",
                   "awaiting_close", "completed", "fault"] = "idle"
    fault: Literal["door_open_timeout", "door_close_timeout", "solenoid_hold_timeout",
                   "hardware_failure"] | None = None


class LastUnlockState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    command_id: UUID
    target_group: Literal["pocket", "medium"]
    status: Literal["received", "accepted", "completed", "rejected", "failed"]
    accepted_at: datetime | None = None
    activated_at: datetime | None = None
    deactivated_at: datetime | None = None
    pulse_seconds: float = Field(ge=0, le=10)
    last_output_error: Literal["hardware_failure"] | None = None


class LocalViolation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot: str = Field(pattern=r"^(P-0[1-8]|M-0[1-4])$")
    kind: Literal["wrong_placement", "wrong_removal"]


class LocalWarningState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monitoring: bool = False
    active: bool = False
    command_id: UUID | None = None
    assigned_slot: str | None = Field(
        default=None, pattern=r"^(P-0[1-8]|M-0[1-4])$")
    operation: Literal["deposit", "retrieval"] | None = None
    # Direct Pi workflow metadata must survive validation before reconciliation.
    workflow_id: UUID | None = None
    local_phase: Literal["idle", "authorized", "unlocked", "door_open",
                         "item_verified", "door_closed", "locally_completed",
                         "synced", "fault"] = "idle"
    locally_completed: bool = False
    sync_pending: bool = False
    provisional_success: bool = False
    assigned_present: bool | None = None
    expected_present: bool | None = None
    awaiting_finalization: bool = False
    finalization_error: str | None = Field(default=None, max_length=80)
    violations: list[LocalViolation] = Field(default_factory=list, max_length=12)


class LocalIncidentUpdate(LocalViolation):
    active: bool


class HardwareSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sequence: int | None = Field(default=None, ge=0)
    observed_at: datetime | None = None
    recorded_at: datetime | None = None
    pi: PiState
    esp: EspState
    events: list[HardwareEvent] = Field(default_factory=list, max_length=64)
    door_workflow: DoorWorkflowState = Field(default_factory=DoorWorkflowState)
    last_unlock: LastUnlockState | None = None
    pending_presence_count: int | None = Field(default=None, ge=0, le=128)
    local_warning: LocalWarningState = Field(default_factory=LocalWarningState)
    # Preserve Pi-verified post-close evidence for the local completion RPC.
    local_completion: dict[str, object] | None = None
    local_incident_updates: list[LocalIncidentUpdate] = Field(
        default_factory=list, max_length=24)


class Heartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: HardwareSnapshot


class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    status: Literal["acked", "failed"]
    code: str = Field(pattern=r"^[a-z0-9_]{1,40}$")


class TestCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: UUID
    action: Literal["pulse_pocket", "pulse_medium"]


class WorkflowEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: HardwareSnapshot
    # Old queued events are explicitly refused, never interpreted as movement.
    presence: dict[str, object] | None = None


class SensorSimulationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workflow_id: UUID
    assigned_slot: str = Field(pattern=r"^(P-0[1-8]|M-0[1-4])$")
    slot: str = Field(pattern=r"^(P-0[1-8]|M-0[1-4])$")
    action: Literal["target", "disturb", "restore", "undo_target"]


class CaptureLightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@router.post("/heartbeat")
async def heartbeat(request: Request, payload: Heartbeat, device: Device):
    raise ServiceError("LEGACY_HARDWARE_TRANSPORT_DISABLED",
                       "Periodic hardware transport has been retired.", 410)


@router.post("/presence")
async def presence(device: Device):
    raise ServiceError("LEGACY_HARDWARE_TRANSPORT_DISABLED",
                       "Legacy item presence events have been retired.", 410)


@router.post("/workflow-event")
async def workflow_event(request: Request, payload: WorkflowEvent, device: Device):
    if payload.presence is not None:
        raise ServiceError("LEGACY_HARDWARE_TRANSPORT_DISABLED",
                           "Legacy item presence events have been retired.", 410)
    result = await request.app.state.kiosks.hardware_workflow_event(
        device, payload.snapshot.model_dump(mode="json"), None,
    )
    if result.get("error"):
        raise ServiceError("HARDWARE_EVENT_REJECTED",
                           "The workflow event could not be reconciled.", 422)
    return result


@router.get("/workflow")
async def workflow(request: Request, kiosk: Kiosk, item_id: UUID | None = None,
                   session_id: UUID | None = None):
    if (item_id is None) == (session_id is None):
        raise ServiceError("INVALID_WORKFLOW", "Select one active workflow.", 422)
    return await request.app.state.kiosks.hardware_workflow(
        kiosk, item_id=str(item_id) if item_id else None,
        session_id=str(session_id) if session_id else None)


@router.post("/simulate-presence")
async def sensor_simulation(request: Request, payload: SensorSimulationRequest,
                            kiosk: Kiosk):
    settings = request.app.state.settings
    if not (settings.hardware_sensor_simulation_enabled and
            settings.hardware_transport == "direct"):
        raise ServiceError("SENSOR_SIMULATION_DENIED", "Operator sensor simulation is unavailable.", 403)
    # Pi independently checks the active signed workflow, open reed and bank;
    # the browser can never select another unit's hardware endpoint.
    return await request.app.state.hardware.simulate_presence(kiosk["id"],
        payload.model_dump(mode="json"))


@router.post("/capture-light", status_code=202)
async def capture_light(request: Request, payload: CaptureLightRequest, kiosk: Kiosk):
    return await request.app.state.kiosks.enqueue_capture_light(kiosk, payload.enabled)


@router.post("/ack")
async def acknowledge(request: Request, payload: Ack, device: Device):
    raise ServiceError("LEGACY_HARDWARE_TRANSPORT_DISABLED",
                       "Database command acknowledgments have been retired.", 410)


@router.get("/public")
async def public_status(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return await request.app.state.kiosks.public_hardware_status()


@router.post("/admin/test-command", status_code=201)
async def test_command(request: Request, payload: TestCommand, _admin: Admin):
    if not request.app.state.settings.hardware_test_enabled:
        raise ServiceError("HARDWARE_TEST_DISABLED", "Hardware test commands are disabled.", 403)
    return await request.app.state.kiosks.enqueue_hardware_test(
        str(payload.device_id), payload.action)
