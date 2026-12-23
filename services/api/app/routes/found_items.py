"""Two-image analysis, correction, explicit save and safe item details."""

import logging
import asyncio

from uuid import UUID

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Header, Request, UploadFile
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.core.errors import ServiceError
from app.auth.kiosk import get_kiosk_session
from app.schemas.found_items import (AnalysisResponse, ConfirmedItemResponse, FoundItemDetailsResponse, SimulatePlacementRequest,
                                      ReconcileRequest, normalize_location_notes, strict_analysis_json)
from app.services.analysis import analyze, reconcile, safe_analysis
from app.services.found_items import confirm_item, public_details
from app.services.images import read_upload

router = APIRouter(prefix="/api/found-items", tags=["found-items"])
log = logging.getLogger(__name__)
Kiosk = Annotated[dict, Depends(get_kiosk_session)]


async def dispatch_placement(request: Request, kiosk: dict, result: ConfirmedItemResponse) -> ConfirmedItemResponse:
    if result.placement_status != "reserved":
        return result
    try:
        delivered = await request.app.state.kiosks.enqueue_workflow_unlock(
            kiosk, item_id=str(result.item_id), authorization=result.authorization)
        return result.model_copy(update={"unlock_status": "queued" if delivered["status"] in
            {"acked", "pending", "claimed"} else "unavailable"})
    except ServiceError as exc:
        log.warning("Placement unlock rejected: %s", exc.code,
                    extra={"item_id": str(result.item_id)})
        return result.model_copy(update={"unlock_status": "unavailable",
                                         "unlock_error_code": exc.code})
    except Exception:
        log.exception("Placement unlock transport failed")
        return result.model_copy(update={"unlock_status": "unavailable",
                                         "unlock_error_code": "HARDWARE_UNAVAILABLE"})


def location_notes(location: str, notes: str | None) -> tuple[str, str | None]:
    try:
        return normalize_location_notes(location, notes)
    except ValueError as exc:
        raise ServiceError("INVALID_REQUEST", str(exc), 422) from exc


def required_key(value: str | None) -> UUID:
    try:
        if value is None:
            raise ValueError("Missing key")
        return UUID(value)
    except ValueError as exc:
        raise ServiceError("INVALID_REQUEST", "A valid UUID X-Idempotency-Key is required.", 422) from exc


async def exact_image_pair(request: Request) -> None:
    form = await request.form()
    names = [name for name, value in form.multi_items() if isinstance(value, StarletteUploadFile)]
    if len(names) != 2 or sorted(names) != ["back_image", "front_image"]:
        if "front_image" not in names:
            raise ServiceError("MISSING_IMAGE", "The front image is required.", 400)
        if "back_image" not in names:
            raise ServiceError("MISSING_IMAGE", "The back image is required.", 400)
        raise ServiceError("INVALID_REQUEST", "Submit exactly one front image and one back image.", 422)


@router.post("/analyze", response_model=AnalysisResponse)
async def analyze_item(request: Request, kiosk: Kiosk, front_image: UploadFile | None = File(None), back_image: UploadFile | None = File(None),
                       found_location: str = Form(""), notes: str | None = Form(None)):
    location, normalized_notes = location_notes(found_location, notes)
    await exact_image_pair(request)
    settings = request.app.state.settings
    front = await read_upload(front_image, "front", settings)
    back = await read_upload(back_image, "back", settings)
    try:
        return await asyncio.wait_for(analyze(request.app.state.ollama, settings.ollama_model,
                                              front, back, location, normalized_notes),
                                      timeout=settings.ai_request_timeout_seconds if settings.ai_provider == "runpod" else None)
    except TimeoutError as exc:
        raise ServiceError("AI_REQUEST_TIMEOUT", "Analysis took too long. Please try again later.", 504) from exc


@router.post("/reconcile-review", response_model=AnalysisResponse)
async def reconcile_item(request: Request, payload: ReconcileRequest, kiosk: Kiosk):
    settings = request.app.state.settings
    try:
        return await asyncio.wait_for(reconcile(request.app.state.ollama, settings.ollama_model, payload),
                                      timeout=settings.ai_request_timeout_seconds if settings.ai_provider == "runpod" else None)
    except TimeoutError as exc:
        raise ServiceError("AI_REQUEST_TIMEOUT", "Review took too long. Please try again later.", 504) from exc


@router.post("/confirm-and-store", response_model=ConfirmedItemResponse)
async def confirm_and_store(request: Request, kiosk: Kiosk, front_image: UploadFile | None = File(None), back_image: UploadFile | None = File(None),
                            found_location: str = Form(""), notes: str | None = Form(None), analysis_json: str = Form(""),
                            storage_size: str = Form(""),
                            x_idempotency_key: str | None = Header(None)):
    key = required_key(x_idempotency_key)
    location, normalized_notes = location_notes(found_location, notes)
    existing = await request.app.state.items.find_by_key(key)
    if existing:
        if str(existing.get("unit_id")) != kiosk["unit_id"]:
            raise ServiceError("CROSS_UNIT_ITEM", "This item belongs to another SAULI unit.", 403)
        from app.services.found_items import confirmed
        slot = await request.app.state.items.get_slot_for_item(UUID(str(existing["id"])))
        if not slot:
            raise ServiceError("STORAGE_STATE_CONFLICT", "The assigned position is unavailable. Please try again.", 409)
        result = confirmed(existing, slot)
        return await dispatch_placement(request, kiosk, result)
    await exact_image_pair(request)
    settings = request.app.state.settings
    front = await read_upload(front_image, "front", settings)
    back = await read_upload(back_image, "back", settings)
    try:
        analysis = safe_analysis(strict_analysis_json(analysis_json))
    except (ValueError, TypeError) as exc:
        raise ServiceError("INVALID_ANALYSIS", "The item analysis is incomplete or invalid. Please analyze it again.", 422) from exc
    result = await confirm_item(request.app.state.items, key, front, back, location,
        normalized_notes, analysis, storage_size, UUID(kiosk["unit_id"]),
        UUID(kiosk["id"]) if request.app.state.settings.hardware_transport == "direct" else None)
    return await dispatch_placement(request, kiosk, result)


@router.post("/{item_id}/request-unlock")
async def retry_placement_unlock(request: Request, item_id: UUID, kiosk: Kiosk):
    result = await request.app.state.kiosks.enqueue_workflow_unlock(
        kiosk, item_id=str(item_id))
    return {"status": result["status"]}


@router.post("/{item_id}/simulate-placement", response_model=ConfirmedItemResponse)
async def simulate_placement(request: Request, item_id: UUID, payload: SimulatePlacementRequest, kiosk: Kiosk):
    if not request.app.state.settings.simulation_enabled:
        raise ServiceError("SIMULATION_DISABLED", "Placement simulation is disabled.", 403)
    from app.services.found_items import confirmed
    result = await request.app.state.items.simulate_placement(item_id, payload.slot_code, UUID(kiosk["unit_id"]))
    return confirmed(result["item"], result["slot"])


@router.get("/{item_id}", response_model=FoundItemDetailsResponse)
async def get_found_item(request: Request, item_id: UUID):
    return await public_details(request.app.state.items, item_id)
