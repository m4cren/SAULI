from typing import Annotated
from uuid import UUID
from hashlib import sha256
import asyncio

from fastapi import APIRouter, Depends, Header, Request

from app.auth.dependencies import get_current_user, get_claimant_user
from app.core.errors import ServiceError
from app.routes.found_items import required_key
from app.schemas.auth import UserResponse
from app.schemas.search import ClaimDecisionResponse, SearchRequest, SearchResponse
from app.services.matching import run_search

router = APIRouter(prefix="/api/matches", tags=["matches"])


@router.post("/search", response_model=SearchResponse)
async def search(request: Request, payload: SearchRequest, x_idempotency_key: str | None = Header(None),
                 user: Annotated[UserResponse, Depends(get_claimant_user)] = None):
    repo = request.app.state.items
    key, user_id = required_key(x_idempotency_key), UUID(user.id)
    if hasattr(repo, "reserve_search"):
        settings = request.app.state.settings
        digest = sha256(payload.model_dump_json().encode()).hexdigest()
        reservation = await repo.reserve_search(key, user_id, digest,
            settings.search_hourly_limit, settings.search_concurrency_limit)
        if reservation == "conflict":
            raise ServiceError("SEARCH_KEY_CONFLICT", "This request key belongs to different search details or an account.", 409)
        if reservation == "rate_limited":
            raise ServiceError("SEARCH_RATE_LIMIT", "Search limit reached. Please try again later.", 429)
        if reservation == "busy":
            raise ServiceError("SEARCH_BUSY", "Search is busy. Please try again shortly.", 429)
        if reservation == "processing":
            raise ServiceError("SEARCH_IN_PROGRESS", "This search is already running.", 409)
        if reservation == "uncertain" and not await repo.find_search_by_key(key):
            raise ServiceError("SEARCH_OUTCOME_UNKNOWN", "This search needs review before it can be repeated.", 409)
    else:
        reservation = "unmanaged"  # Existing in-memory test repositories.
    try:
        result = await asyncio.wait_for(run_search(repo, request.app.state.ollama,
                                     request.app.state.settings.ollama_model, payload, key, user_id),
                                     timeout=(request.app.state.settings.ai_request_timeout_seconds
                                              if request.app.state.settings.ai_provider == "runpod" else None))
    except TimeoutError as exc:
        if reservation == "reserved":
            await repo.finish_search_reservation(key, user_id, "uncertain")
        raise ServiceError("AI_REQUEST_TIMEOUT", "Search took too long. Please try again later.", 504) from exc
    except Exception:
        if reservation == "reserved":
            await repo.finish_search_reservation(key, user_id, "uncertain")
        raise
    if reservation in {"reserved", "uncertain"}:
        await repo.finish_search_reservation(key, user_id, "completed")
    return result


@router.post("/{candidate_id}/confirm", response_model=ClaimDecisionResponse)
async def confirm_match(request: Request, candidate_id: UUID,
                        user: Annotated[UserResponse, Depends(get_current_user)]):
    result = await request.app.state.items.decide_match(candidate_id, UUID(user.id), "accepted")
    return ClaimDecisionResponse(match_candidate_id=candidate_id, decision="accepted",
        item_id=UUID(str(result["candidate"]["found_item_id"])))


@router.post("/{candidate_id}/reject", response_model=ClaimDecisionResponse)
async def reject_match(request: Request, candidate_id: UUID,
                       user: Annotated[UserResponse, Depends(get_current_user)]):
    await request.app.state.items.decide_match(candidate_id, UUID(user.id), "rejected")
    return ClaimDecisionResponse(match_candidate_id=candidate_id, decision="rejected")
