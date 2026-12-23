"""Claimant QR lifecycle, kiosk simulation, and administrator retrieval logs."""

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from app.auth.dependencies import get_admin_user, get_current_user
from app.auth.kiosk import get_kiosk_session
from app.core.errors import ServiceError
from app.schemas.auth import UserResponse
from app.schemas.retrieval_sessions import (
    CreateRetrievalRequest,
    IssuedRetrievalResponse,
    RetrievalLogResponse,
    PublicRetrievalHistory,
    RetrievalStatusResponse,
    SimulatedRetrievalResponse,
    ValidatedRetrievalResponse,
    ValidateQrRequest,
)
from app.services.retrieval_sessions import checked, issue, replace, simulate, validate

router = APIRouter(prefix="/api/retrieval-sessions", tags=["retrieval-sessions"])
log = logging.getLogger(__name__)


async def with_unit(repo, row: dict, user_id: UUID) -> dict:
    if row.get("error") or not hasattr(repo, "retrieval_unit"):
        return row
    try:
        return {**row, "unit": await repo.retrieval_unit(UUID(row["id"]), user_id)}
    except Exception:
        # QR issuance and status must remain usable if only the public station
        # address lookup is temporarily unavailable.
        log.warning("Retrieval station location lookup unavailable", exc_info=True)
        return {**row, "unit": None}


@router.post("", response_model=IssuedRetrievalResponse)
async def create_session(
    request: Request,
    payload: CreateRetrievalRequest,
    user: Annotated[UserResponse, Depends(get_current_user)],
):
    row = await issue(
        request.app.state.items,
        request.app.state.settings,
        payload.match_candidate_id,
        UUID(user.id),
        user.name or user.email,
    )
    return await with_unit(request.app.state.items, row, UUID(user.id))


@router.post("/validate", response_model=ValidatedRetrievalResponse)
async def validate_qr(request: Request, payload: ValidateQrRequest,
                      kiosk: Annotated[dict, Depends(get_kiosk_session)]):
    result = await validate(
        request.app.state.items, request.app.state.settings, payload.qr_payload,
        UUID(kiosk["unit_id"]),
        UUID(kiosk["id"]) if request.app.state.settings.hardware_transport == "direct" else None)
    authorization = result.pop("authorization", None)
    try:
        delivered = await request.app.state.kiosks.enqueue_workflow_unlock(
            kiosk, session_id=str(result["id"]), authorization=authorization)
        return {**result, "unlock_status": "queued" if delivered["status"] in
                {"acked", "pending", "claimed"} else "unavailable"}
    except ServiceError as exc:
        log.warning("Retrieval unlock rejected: %s", exc.code,
                    extra={"session_id": str(result["id"])})
        return {**result, "unlock_status": "unavailable",
                "unlock_error_code": exc.code}
    except Exception:
        log.exception("Retrieval unlock transport failed")
        return {**result, "unlock_status": "unavailable",
                "unlock_error_code": "HARDWARE_UNAVAILABLE"}


@router.post("/{session_id}/request-unlock")
async def retry_retrieval_unlock(
    request: Request, session_id: UUID,
    kiosk: Annotated[dict, Depends(get_kiosk_session)],
):
    result = await request.app.state.kiosks.enqueue_workflow_unlock(
        kiosk, session_id=str(session_id))
    return {"status": result["status"]}


@router.get("/admin/logs", response_model=list[RetrievalLogResponse])
async def admin_logs(
    request: Request, _admin: Annotated[UserResponse, Depends(get_admin_user)]
):
    return await request.app.state.items.retrieval_logs()


@router.get("/history", response_model=list[RetrievalLogResponse])
async def claimant_history(
    request: Request, user: Annotated[UserResponse, Depends(get_current_user)]
):
    return await request.app.state.items.claimant_retrieval_logs(UUID(user.id))


@router.get("/public/history", response_model=PublicRetrievalHistory)
async def public_history(request: Request, offset: int = Query(0, ge=0),
                         limit: int = Query(20, ge=1, le=50),
                         month: str | None = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
                         search_date: date | None = Query(None)):
    manila = timezone(timedelta(hours=8))
    start_at = end_at = None
    try:
        if search_date is not None:
            start = datetime.combine(search_date, time.min, tzinfo=manila)
            end = start + timedelta(days=1)
            start_at, end_at = start.isoformat(), end.isoformat()
        elif month is not None:
            year, number = map(int, month.split("-"))
            start = datetime(year, number, 1, tzinfo=manila)
            end = datetime(year + (number == 12), number % 12 + 1, 1, tzinfo=manila)
            start_at, end_at = start.isoformat(), end.isoformat()
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail="Invalid history date") from exc
    return await request.app.state.items.public_retrieval_history(
        offset, limit, start_at=start_at, end_at=end_at)


@router.get("/{session_id}", response_model=RetrievalStatusResponse)
async def get_session(
    request: Request,
    session_id: UUID,
    user: Annotated[UserResponse, Depends(get_current_user)],
):
    row = checked(
        await request.app.state.items.retrieval_status(session_id, UUID(user.id))
    )
    return await with_unit(request.app.state.items, row, UUID(user.id))


@router.post("/{session_id}/replace", response_model=IssuedRetrievalResponse)
async def replace_session(
    request: Request,
    session_id: UUID,
    user: Annotated[UserResponse, Depends(get_current_user)],
):
    row = await replace(
        request.app.state.items, request.app.state.settings, session_id, UUID(user.id)
    )
    return await with_unit(request.app.state.items, row, UUID(user.id))


async def simulation(
    request: Request, session_id: UUID, action_token: str | None, event: str, kiosk: dict
):
    if not request.app.state.settings.simulation_enabled:
        raise ServiceError("SIMULATION_DISABLED", "Retrieval simulation is disabled.", 403)
    return await simulate(
        request.app.state.items,
        request.app.state.settings,
        session_id,
        action_token or "",
        event,
        UUID(kiosk["unit_id"]),
    )


@router.post(
    "/{session_id}/simulate-completion", response_model=SimulatedRetrievalResponse
)
async def simulate_completion(
    request: Request, session_id: UUID, kiosk: Annotated[dict, Depends(get_kiosk_session)], x_retrieval_action: str | None = Header(None)
):
    return await simulation(
        request, session_id, x_retrieval_action, "correct_item_lifted", kiosk
    )


@router.post(
    "/{session_id}/simulate-wrong-item", response_model=SimulatedRetrievalResponse
)
async def simulate_wrong_item(
    request: Request, session_id: UUID, kiosk: Annotated[dict, Depends(get_kiosk_session)], x_retrieval_action: str | None = Header(None)
):
    return await simulation(
        request, session_id, x_retrieval_action, "wrong_item_lifted", kiosk
    )


@router.post(
    "/{session_id}/simulate-item-returned", response_model=SimulatedRetrievalResponse
)
async def simulate_item_returned(
    request: Request, session_id: UUID, kiosk: Annotated[dict, Depends(get_kiosk_session)], x_retrieval_action: str | None = Header(None)
):
    return await simulation(request, session_id, x_retrieval_action, "item_returned", kiosk)
