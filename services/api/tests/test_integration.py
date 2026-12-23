import asyncio
import json
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from ollama import ResponseError
from PIL import Image

from app.config import Settings
from app.core.errors import ServiceError
from app.integrations.ollama import OllamaGateway, first_json_object, response_payload
from app.main import create_app as create_application
from app.auth.kiosk import get_kiosk_session
from app.auth.dependencies import get_claimant_user
from app.schemas.auth import UserResponse
from app.repositories.supabase_found_items import SupabaseFoundItemRepository
from app.schemas.found_items import FoundItemAnalysis
from app.schemas.view_consistency import ViewConsistency
from app.schemas.search import CandidateBatch, CandidateComparison, QueryAnalysis, SearchRequest
from app.services.analysis import reconcile, safe_analysis, scrub_private
from app.services.found_items import confirm_item, public_details
from app.services.images import validate_image
from app.services.matching import candidate_evidence, eligible, mapped_result, readable_search_summary, run_search, score
from app.services.sensitive_previews import (PREVIEW_CACHE, claimant_preview,
                                             pixelated_preview, physical_description)

TEST_UNIT_ID = uuid4()


def create_app(settings):
    app = create_application(settings)
    app.dependency_overrides[get_kiosk_session] = lambda: {"id": str(uuid4()), "unit_id": str(TEST_UNIT_ID)}
    return app


def png(width=2, height=2):
    stream = BytesIO()
    Image.new("RGB", (width, height), "blue").save(stream, format="PNG")
    return stream.getvalue()


def analysis():
    return FoundItemAnalysis.model_validate({
        "views_consistent": True, "generic_name": "bottle", "object_name": "Blue bottle",
        "alternative_names": [], "object_count": 1, "component_counts": [], "count_is_estimate": False,
        "count_confidence": "high", "counting_notes": [], "category": "drinkware", "subcategory": "bottle",
        "document_kind": "none", "document_owner_name": None, "colors": ["blue"], "material": ["metal"],
        "brand": None, "model_or_variant": None, "visible_markings": [], "functional_components": [],
        "condition": "good", "condition_visibility": "two sides", "condition_confidence": "medium",
        "surface_assessments": [], "condition_details": [], "patterns": [], "distinctive_features": [],
        "likely_use": "carrying water", "short_description": "Blue bottle", "storage_size": "medium", "confidence": "medium",
        "needs_review": False, "uncertainty_notes": [], "extraction_summary": "Blue metal bottle",
        "received_view_count": 2,
        "view_observations": [{"image_index": index, "visible_region": "side", "image_quality": "clear",
                               "damage_observations": [], "notes": []} for index in (1, 2)],
    })


class FakeGateway:
    def __init__(self, answer=None, comparison=None):
        self.answer = answer or analysis()
        self.comparison = comparison or ViewConsistency(
            verdict="same", image_1_features=["blue body", "metal cap"],
            image_2_features=["blue body", "metal cap"],
            matching_features=["blue body", "metal cap"], conflicting_features=[],
            reason="The same body and cap are visible from two angles.")
        self.images = None
        self.calls = 0

    async def structured(self, _model, _prompt, schema, images=None):
        self.calls += 1
        self.images = images
        return self.comparison if schema is ViewConsistency else self.answer


class FakeRepo:
    def __init__(self):
        self.items = {}
        self.uploaded = []
        self.removed = []
        self.fail_upload_at = None
        self.fail_insert = False
        self.rows = []
        self.search_row = None
        self.audits = []
        self.slot = None

    async def find_by_key(self, key):
        return self.items.get(str(key))

    async def upload(self, path, data, mime):
        if len(self.uploaded) + 1 == self.fail_upload_at:
            raise ServiceError("STORAGE_UPLOAD_FAILED", "Upload failed", 503)
        self.uploaded.append((path, data, mime))

    async def remove(self, paths):
        self.removed.extend(paths)

    async def reserve_item(self, row, size, unit_id, device_id=None):
        if self.fail_insert:
            raise ServiceError("DATABASE_INSERT_FAILED", "Insert failed", 503)
        row = {**row, "unit_id": str(unit_id), "storage_size": size, "placement_status": "reserved"}
        self.items[row["idempotency_key"]] = row
        self.slot = {"code": "P-01" if size == "pocket" else "M-01", "size_class": size, "status": "reserved"}
        return {"item": row, "slot": self.slot}

    async def get_slot_for_item(self, _item_id):
        return self.slot

    async def find_search_by_key(self, _key):
        return None

    async def eligible_items(self, _last_seen, _limit):
        return self.rows

    async def create_search(self, row, candidates):
        self.search_row, self.audits = row, candidates

    async def signed_url(self, _path):
        return None


def test_image_validation_rejects_mismatch_damage_limits_and_animation():
    settings = Settings(max_image_bytes=1000, max_image_pixels=4)
    assert validate_image(png(), "image/png", settings).extension == "png"
    for data, mime, code in ((png(), "image/jpeg", "INVALID_IMAGE"), (b"bad", "image/png", "INVALID_IMAGE"),
                             (png(), "image/gif", "UNSUPPORTED_FORMAT"), (b"x" * 1001, "image/png", "IMAGE_TOO_LARGE"),
                             (png(3, 3), "image/png", "EXCESSIVE_DIMENSIONS")):
        with pytest.raises(ServiceError) as error:
            validate_image(data, mime, settings)
        assert error.value.code == code
    stream = BytesIO()
    Image.new("RGB", (2, 2), "red").save(stream, format="WEBP", save_all=True,
        append_images=[Image.new("RGB", (2, 2), "blue")], duration=100, loop=0)
    with pytest.raises(ServiceError, match="INVALID_IMAGE"):
        validate_image(stream.getvalue(), "image/webp", Settings())


def test_ollama_wrappers_repair_and_timeout():
    assert first_json_object('prefix ```json\n{"a":1}\n```')["a"] == 1
    assert response_payload({"message": {"content": "", "thinking": '{"a":2}'}})["a"] == 2

    class Client:
        calls = 0
        async def chat(self, **_kwargs):
            self.calls += 1
            return {"message": {"content": "bad" if self.calls == 1 else analysis().model_dump_json()}}

    gateway = OllamaGateway("http://localhost:11434", 1)
    gateway.client = Client()
    result = asyncio.run(gateway.structured("model", "prompt", FoundItemAnalysis, [b"front", b"back"]))
    assert result.object_name == "Blue bottle" and gateway.client.calls == 2

    class MissingSize:
        calls = 0
        async def chat(self, **_kwargs):
            self.calls += 1
            return {"message": {"content": analysis().model_dump_json(exclude={"storage_size"})}}
    gateway.client = MissingSize()
    with pytest.raises(ServiceError, match="MALFORMED_AI_RESPONSE"):
        asyncio.run(gateway.structured("model", "prompt", FoundItemAnalysis))
    assert gateway.client.calls == 2

    class Timeout:
        async def chat(self, **_kwargs):
            raise httpx.ReadTimeout("private host")
    gateway.client = Timeout()
    with pytest.raises(ServiceError, match="OLLAMA_TIMEOUT"):
        asyncio.run(gateway.structured("model", "prompt", FoundItemAnalysis))

    class MissingModel:
        async def chat(self, **_kwargs):
            raise ResponseError("private model detail", 404)
    gateway.client = MissingModel()
    with pytest.raises(ServiceError, match="OLLAMA_MODEL_MISSING"):
        asyncio.run(gateway.structured("model", "prompt", FoundItemAnalysis))

    class Disconnected:
        async def chat(self, **_kwargs):
            raise ConnectionError("private host")
    gateway.client = Disconnected()
    with pytest.raises(ServiceError, match="OLLAMA_UNAVAILABLE"):
        asyncio.run(gateway.structured("model", "prompt", FoundItemAnalysis))

    class Invalid:
        calls = 0
        async def chat(self, **_kwargs):
            self.calls += 1
            return {"message": {"content": "not JSON"}}
    gateway.client = Invalid()
    with pytest.raises(ServiceError, match="MALFORMED_AI_RESPONSE"):
        asyncio.run(gateway.structured("model", "prompt", FoundItemAnalysis))
    assert gateway.client.calls == 2


def test_analyze_api_preserves_order_and_safe_missing_images():
    app = create_app(Settings())
    with TestClient(app) as client:
        gateway = FakeGateway()
        app.state.ollama = gateway
        missing = client.post("/api/found-items/analyze", data={"found_location": "Library"})
        assert missing.status_code == 400 and missing.json()["error"]["code"] == "MISSING_IMAGE"
        front, back = png(), png(3, 3)
        result = client.post("/api/found-items/analyze", data={"found_location": "Library"}, files={
            "front_image": ("front.png", front, "image/png"), "back_image": ("back.png", back, "image/png")})
        assert result.status_code == 200
        assert gateway.images == [front, back]
        assert gateway.calls == 2
        assert result.json()["analysis"]["storage_size"] == "medium"
        extra = client.post("/api/found-items/analyze", data={"found_location": "Library"}, files={
            "front_image": ("front.png", front, "image/png"), "back_image": ("back.png", back, "image/png"),
            "third_image": ("third.png", front, "image/png")})
        assert extra.status_code == 422 and extra.json()["error"]["code"] == "INVALID_REQUEST"
        missing_back = client.post("/api/found-items/analyze", data={"found_location": "Library"},
            files={"front_image": ("front.png", front, "image/png")})
        assert missing_back.json()["error"]["code"] == "MISSING_IMAGE"


def test_analyze_repairs_missing_view_metadata_without_inventing_image_details():
    app = create_app(Settings())
    incomplete = analysis().model_copy(update={"received_view_count": 1,
                                               "view_observations": analysis().view_observations[:1]})
    with TestClient(app) as client:
        app.state.ollama = FakeGateway(answer=incomplete)
        response = client.post("/api/found-items/analyze", data={"found_location": "Canteen"}, files={
            "front_image": ("front.png", png(), "image/png"),
            "back_image": ("back.png", png(), "image/png")})
    assert response.status_code == 200
    result = response.json()["analysis"]
    assert result["received_view_count"] == 2
    assert [view["image_index"] for view in result["view_observations"]] == [1, 2]
    assert result["view_observations"][1]["damage_observations"] == []
    assert result["view_observations"][1]["notes"] == []
    assert result["needs_review"] is True


@pytest.mark.parametrize("verdict,matches,conflicts", [
    ("different", ["both are key sets"], ["different fob shape"]),
    ("uncertain", ["both are key sets"], []),
    ("same", ["same fob"], ["different blade shape"]),
])
def test_analysis_rejects_different_uncertain_or_conflicting_items(verdict, matches, conflicts):
    app = create_app(Settings())
    with TestClient(app) as client:
        gateway = FakeGateway(comparison=ViewConsistency(
            verdict=verdict, image_1_features=["black fob", "three blades"],
            image_2_features=["round fob", "four blades"],
            matching_features=matches, conflicting_features=conflicts,
            reason="The key sets cannot be verified as the same physical set."))
        app.state.ollama = gateway
        response = client.post("/api/found-items/analyze", data={"found_location": "Canteen"}, files={
            "front_image": ("front.png", png(), "image/png"),
            "back_image": ("back.png", png(), "image/png")})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VIEW_MISMATCH"
        assert gateway.calls == 1


@pytest.mark.parametrize("matches", [[], ["same fob"], ["same fob", "same fob"]])
@pytest.mark.parametrize("identical_bytes", [True, False])
def test_same_perspective_does_not_require_two_distinct_matches(matches, identical_bytes):
    app = create_app(Settings())
    front = png()
    back = front if identical_bytes else png(width=3)
    with TestClient(app) as client:
        gateway = FakeGateway(comparison=ViewConsistency(
            verdict="same", image_1_features=["black fob"],
            image_2_features=["black fob"], matching_features=matches,
            conflicting_features=[], reason="Both photos show the same side of the item."))
        app.state.ollama = gateway
        response = client.post("/api/found-items/analyze", data={"found_location": "Canteen"}, files={
            "front_image": ("front.png", front, "image/png"),
            "back_image": ("back.png", back, "image/png")})
    assert response.status_code == 200
    assert gateway.calls == 2
    assert gateway.images == [front, back]
    assert response.json()["analysis"]["received_view_count"] == 2



def test_empty_capture_keeps_no_item_feedback():
    app = create_app(Settings())
    with TestClient(app) as client:
        app.state.ollama = FakeGateway(comparison=ViewConsistency(
            verdict="no_item", image_1_features=[], image_2_features=[],
            matching_features=[], conflicting_features=[], reason="One image is empty."))
        response = client.post("/api/found-items/analyze", data={"found_location": "Canteen"}, files={
            "front_image": ("front.png", png(), "image/png"),
            "back_image": ("back.png", png(), "image/png")})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "NO_ITEM_DETECTED"


def test_viewpoint_change_with_matching_details_continues_to_full_analysis():
    app = create_app(Settings())
    with TestClient(app) as client:
        gateway = FakeGateway(comparison=ViewConsistency(
            verdict="same", image_1_features=["black fob", "three distinct blades"],
            image_2_features=["black fob rotated", "same three blades seen edge-on"],
            matching_features=["same fob shape", "same three blade shapes"],
            conflicting_features=[], reason="Rotation accounts for the different silhouette."))
        app.state.ollama = gateway
        response = client.post("/api/found-items/analyze", data={"found_location": "Canteen"}, files={
            "front_image": ("front.png", png(), "image/png"),
            "back_image": ("back.png", png(), "image/png")})
        assert response.status_code == 200
        assert gateway.calls == 2


def test_full_analysis_cannot_override_failed_view_comparison():
    app = create_app(Settings())
    with TestClient(app) as client:
        gateway = FakeGateway(answer=analysis().model_copy(update={"views_consistent": False}))
        app.state.ollama = gateway
        response = client.post("/api/found-items/analyze", data={"found_location": "Canteen"}, files={
            "front_image": ("front.png", png(), "image/png"),
            "back_image": ("back.png", png(), "image/png")})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "VIEW_MISMATCH"


def test_inconsistent_views_cannot_be_corrected_or_stored():
    from app.schemas.found_items import ReconcileRequest

    inconsistent = analysis().model_copy(update={"views_consistent": False})
    front = validate_image(png(), "image/png", Settings())
    repo = FakeRepo()
    with pytest.raises(ServiceError, match="VIEW_MISMATCH"):
        asyncio.run(confirm_item(repo, uuid4(), front, front, "Library", None, inconsistent, "pocket", TEST_UNIT_ID))
    assert repo.uploaded == []
    with pytest.raises(ServiceError, match="VIEW_MISMATCH"):
        asyncio.run(reconcile(FakeGateway(), "model", ReconcileRequest(
            analysis=inconsistent, found_location="Library", correction_notes="Same item")))


def test_confirmation_idempotency_and_cleanup(caplog):
    repo = FakeRepo()
    front = validate_image(png(), "image/png", Settings())
    key = uuid4()
    saved = asyncio.run(confirm_item(repo, key, front, front, "Library", None, analysis(), "pocket", TEST_UNIT_ID))
    duplicate = asyncio.run(confirm_item(repo, key, front, front, "Library", None, analysis(), "pocket", TEST_UNIT_ID))
    assert saved.item_id == duplicate.item_id and len(repo.uploaded) == 2
    repo = FakeRepo()
    repo.fail_upload_at = 2
    with pytest.raises(ServiceError, match="STORAGE_UPLOAD_FAILED"):
        asyncio.run(confirm_item(repo, uuid4(), front, front, "Library", None, analysis(), "pocket", TEST_UNIT_ID))
    assert len(repo.removed) == 1
    repo = FakeRepo()
    repo.fail_insert = True
    with pytest.raises(ServiceError, match="DATABASE_INSERT_FAILED"):
        asyncio.run(confirm_item(repo, uuid4(), front, front, "Library", None, analysis(), "pocket", TEST_UNIT_ID))
    assert len(repo.removed) == 2
    class CleanupFails(FakeRepo):
        async def remove(self, _paths):
            raise OSError("private cleanup error")
    repo = CleanupFails()
    repo.fail_upload_at = 2
    with pytest.raises(ServiceError, match="STORAGE_UPLOAD_FAILED"):
        asyncio.run(confirm_item(repo, uuid4(), front, front, "Library", None, analysis(), "pocket", TEST_UNIT_ID))
    assert "cleanup failed" in caplog.text.lower()


def test_confirm_and_store_route_accepts_reviewed_analysis():
    app = create_app(Settings())
    repo = FakeRepo()
    app.state.items = repo
    class Kiosks:
        calls = 0

        async def enqueue_workflow_unlock(self, _kiosk, *, item_id, **_options):
            assert item_id
            self.calls += 1
            return {"status": "pending"}

    kiosks = Kiosks()
    app.state.kiosks = kiosks
    key = str(uuid4())

    def submit(client):
        return client.post("/api/found-items/confirm-and-store", headers={"X-Idempotency-Key": key},
            data={"found_location": "Canteen", "notes": "Minor dent on top", "analysis_json": analysis().model_dump_json(), "storage_size": "pocket"},
            files={"front_image": ("front.png", png(), "image/png"),
                   "back_image": ("back.png", png(), "image/png")})

    with TestClient(app) as client:
        first = submit(client)
        repeated = submit(client)

    assert first.status_code == repeated.status_code == 200
    assert first.json()["item_id"] == repeated.json()["item_id"]
    assert first.json()["unlock_status"] == repeated.json()["unlock_status"] == "queued"
    assert kiosks.calls == 2
    assert len(repo.uploaded) == 2


def test_confirmed_item_survives_unlock_transport_failure():
    app = create_app(Settings())
    repo = FakeRepo()
    app.state.items = repo

    class Kiosks:
        async def enqueue_workflow_unlock(self, _kiosk, *, item_id, **_options):
            assert item_id
            raise OSError("transport unavailable")

    app.state.kiosks = Kiosks()
    with TestClient(app) as client:
        response = client.post("/api/found-items/confirm-and-store", headers={"X-Idempotency-Key": str(uuid4())},
            data={"found_location": "Canteen", "analysis_json": analysis().model_dump_json(), "storage_size": "pocket"},
            files={"front_image": ("front.png", png(), "image/png"),
                   "back_image": ("back.png", png(), "image/png")})

    assert response.status_code == 200
    assert response.json()["unlock_status"] == "unavailable"
    assert response.json()["placement_status"] == "reserved"
    assert len(repo.items) == 1


def test_correction_rejects_unchanged_result_and_redacts_documents():
    from app.schemas.found_items import ReconcileRequest
    current = analysis()
    request = ReconcileRequest(analysis=current, found_location="Library", correction_notes="It is green, not blue")
    with pytest.raises(ServiceError, match="INVALID_ANALYSIS"):
        asyncio.run(reconcile(FakeGateway(current), "model", request))
    revised = current.model_copy(update={"colors": ["green"], "extraction_summary": "Green metal bottle"})
    result = asyncio.run(reconcile(FakeGateway(revised), "model", request))
    assert result.summary == "Green metal bottle"
    document = current.model_copy(update={"document_kind": "school ID", "document_owner_name": "Jane Doe",
        "visible_markings": ["123456789"], "extraction_summary": "Jane Doe school ID 123456789"})
    protected = safe_analysis(document)
    assert "Jane" not in protected.model_dump_json() and "123456789" not in protected.model_dump_json()


@pytest.mark.parametrize("returned_indices", [(1,), (), (1, 1)])
def test_correction_keeps_both_captured_views_when_model_drops_one(returned_indices):
    from app.schemas.found_items import ReconcileRequest

    current = analysis()
    current.view_observations[1].damage_observations = ["No dents observed"]
    current.view_observations[1].notes = ["Looks plastic"]
    updated_views = [current.view_observations[index - 1].model_copy(deep=True) for index in returned_indices]
    revised = current.model_copy(update={
        "material": ["metal"],
        "condition_details": ["Finder reports a minor dent on top"],
        "extraction_summary": "Blue metal bottle with a minor dent on top",
        "received_view_count": len(returned_indices),
        "view_observations": updated_views,
    })
    request = ReconcileRequest(analysis=current, found_location="Canteen", correction_notes="It is metal and has a minor dent on top")
    result = asyncio.run(reconcile(FakeGateway(revised), "model", request))

    assert result.analysis.received_view_count == 2
    assert [view.image_index for view in result.analysis.view_observations] == [1, 2]
    assert result.analysis.material == ["metal"]
    assert "dent on top" in result.summary
    if 2 not in returned_indices:
        assert result.analysis.view_observations[1].damage_observations == []
        assert result.analysis.view_observations[1].notes == []


def test_correction_repairs_missing_original_capture_view():
    from app.schemas.found_items import ReconcileRequest

    current = analysis().model_copy(update={"received_view_count": 1,
                                            "view_observations": analysis().view_observations[:1]})
    revised = analysis().model_copy(deep=True, update={"extraction_summary": "Corrected bottle"})
    revised.view_observations[1].notes = ["Invented image detail"]
    request = ReconcileRequest(analysis=current, found_location="Canteen", correction_notes="It has a dent")
    result = asyncio.run(reconcile(FakeGateway(revised), "model", request))
    assert result.summary == "Corrected bottle"
    assert result.analysis.received_view_count == 2
    assert [view.image_index for view in result.analysis.view_observations] == [1, 2]
    assert result.analysis.view_observations[1].notes == []
    assert result.analysis.view_observations[1].visible_region == "Captured view not described by model"
    assert result.analysis.needs_review is True
    app = create_app(Settings())
    with TestClient(app) as client:
        app.state.ollama = FakeGateway(revised)
        response = client.post("/api/found-items/reconcile-review", json=request.model_dump(mode="json"))
    assert response.status_code == 200
    assert response.json()["analysis"]["view_observations"][1]["notes"] == []


def test_correction_does_not_count_repaired_view_metadata_as_a_change():
    from app.schemas.found_items import ReconcileRequest

    current = analysis()
    current.view_observations[1].notes = ["Blue cap"]
    dropped_view = current.model_copy(update={"received_view_count": 1,
                                              "view_observations": current.view_observations[:1]})
    request = ReconcileRequest(analysis=current, found_location="Canteen", correction_notes="It is not plastic")
    with pytest.raises(ServiceError, match="INVALID_ANALYSIS"):
        asyncio.run(reconcile(FakeGateway(dropped_view), "model", request))


def test_public_details_allowlist_and_private_image_fallback():
    class DetailsRepo:
        async def get_item(self, item_id):
            return {"id": str(item_id), "status": "available", "object_name": "school ID",
                "extraction_summary": "school ID; sensitive identifying details withheld.", "category": "Document",
                "colors": ["blue"], "visible_markings": [], "condition": "good", "found_location": "Library",
                "found_at": datetime.now(timezone.utc).isoformat(), "front_image_path": "private/front.png",
                "document_kind": "school ID", "analysis_json": {"private": "123456789"}}
        async def signed_url(self, _path):
            raise AssertionError("Sensitive document image must not be signed")
    details = asyncio.run(public_details(DetailsRepo(), uuid4())).model_dump()
    assert details["front_image_url"] is None and "analysis_json" not in details


def test_sensitive_preview_hides_source_detail_and_public_description_is_allowlisted():
    from base64 import b64decode
    source = Image.new("RGB", (720, 480), "blue")
    # Fine marks represent text. A claimant preview must not retain these pixels.
    for x in range(0, 720, 2):
        for y in range(160, 320):
            source.putpixel((x, y), (0, 0, 0))
    raw = BytesIO()
    source.save(raw, "PNG")
    preview = pixelated_preview(raw.getvalue())
    assert preview and preview.startswith("data:image/jpeg;base64,")
    with Image.open(BytesIO(b64decode(preview.split(",", 1)[1]))) as image:
        assert image.size == (360, 240)
        # Every 30x30 block represents many source pixels; no original text survives.
        assert image.getpixel((10, 10)) == image.getpixel((20, 20))
    description = physical_description({"document_kind": "school ID", "colors": ["blue", "Alice Smith"],
                                        "condition": "good"})
    assert "Blue school ID" in description and "good condition" in description
    assert "Alice" not in description


def test_sensitive_details_returns_only_redacted_image_bytes():
    class DetailsRepo:
        async def get_item(self, item_id):
            return {"id": str(item_id), "status": "available", "object_name": "Alice Smith school ID",
                    "extraction_summary": "Alice Smith 123456789", "category": "Document",
                    "colors": ["blue"], "visible_markings": ["Alice Smith"], "condition": "good",
                    "found_location": "Library", "found_at": datetime.now(timezone.utc).isoformat(),
                    "front_image_path": "private/front.png", "back_image_path": None,
                    "document_kind": "school ID"}
        async def download(self, path):
            assert path == "private/front.png"
            image = Image.new("RGB", (120, 80), "blue")
            output = BytesIO()
            image.save(output, "PNG")
            return output.getvalue()
        async def signed_url(self, _path):
            raise AssertionError("original image must not be signed")
    details = asyncio.run(public_details(DetailsRepo(), uuid4())).model_dump()
    assert details["front_image_url"].startswith("data:image/jpeg;base64,")
    assert details["name"] == "school ID"
    assert "Alice" not in str(details)


def test_sensitive_search_result_excludes_original_identifiers():
    class Repo:
        async def signed_url(self, _path):
            raise AssertionError("original must not be signed")
    row = {"id": str(uuid4()), "object_name": "Alice Smith school ID",
           "document_kind": "school ID", "extraction_summary": "Alice Smith 123456789",
           "colors": ["blue", "Alice Smith"], "visible_markings": ["Alice Smith"],
           "found_location": "Library", "found_at": datetime.now(timezone.utc).isoformat(),
           "front_image_path": None, "condition": "good"}
    candidate = {"id": str(uuid4()), "rank": 1, "rank_score": 86.0,
                 "matched_attributes": ["Alice Smith"], "differences": ["123456789"],
                 "explanation": "Alice Smith 123456789", "score_breakdown": {
                     "ai_similarity": 0.9, "deterministic_features": 0.8,
                     "location_similarity": 0.7, "time_proximity": 0.6}}
    assert "Alice" not in str(candidate_evidence(row))
    result = asyncio.run(mapped_result(Repo(), row, candidate)).model_dump()
    assert result["name"] == "school ID"
    assert "Blue school ID" in result["summary"]
    assert "Alice" not in str(result) and "123456789" not in str(result)


def test_sensitive_preview_cache_keeps_only_redacted_output():
    class Repo:
        settings = SimpleNamespace(supabase_storage_bucket="test-bucket")
        calls = 0

        async def download(self, _path):
            self.calls += 1
            image = Image.new("RGB", (100, 60), "red")
            output = BytesIO()
            image.save(output, "PNG")
            return output.getvalue()

    PREVIEW_CACHE.clear()
    repo = Repo()
    first = asyncio.run(claimant_preview(repo, "private/cache-test.png"))
    assert asyncio.run(claimant_preview(repo, "private/cache-test.png")) == first
    assert repo.calls == 1
    assert len(PREVIEW_CACHE) == 1
    assert all(value.startswith("data:image/jpeg;base64,") for _, value in PREVIEW_CACHE.values())
    PREVIEW_CACHE.clear()


def test_signed_url_is_short_lived_and_failure_returns_placeholder():
    class Bucket:
        fail = False
        def create_signed_url(self, path, ttl):
            assert path == "private/front.png" and ttl == 900
            if self.fail:
                raise OSError("private storage failure")
            return {"signedURL": "https://example.invalid/signed"}
    bucket = Bucket()
    class Storage:
        def from_(self, _name): return bucket
    class Client:
        storage = Storage()
    repo = SupabaseFoundItemRepository(Settings())
    repo.client = Client()
    assert asyncio.run(repo.signed_url("private/front.png")) == "https://example.invalid/signed"
    bucket.fail = True
    assert asyncio.run(repo.signed_url("private/front.png")) is None


@pytest.mark.parametrize("response", [None, SimpleNamespace(data={"id": "existing"})])
def test_optional_supabase_lookups_handle_no_row(response):
    class Query:
        def select(self, _columns): return self
        def eq(self, _column, _value): return self
        def maybe_single(self): return self
        def execute(self): return response

    class Client:
        def table(self, _name): return Query()

    repo = SupabaseFoundItemRepository(Settings())
    repo.client = Client()
    expected = response.data if response is not None else None
    assert asyncio.run(repo.find_by_key(uuid4())) == expected
    assert asyncio.run(repo.get_item(uuid4())) == ({**expected, "slot_status": None} if expected else None)
    assert asyncio.run(repo.find_search_by_key(uuid4())) == expected


def test_search_hard_eligibility_limit_and_audit():
    now = datetime.now(timezone.utc).isoformat()
    last_seen = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert not eligible({"status": "claimed", "found_at": now}, last_seen)
    assert not eligible({"status": "available", "created_at": "2025-01-01T00:00:00+00:00"}, last_seen)
    candidate_id = uuid4()
    comparison = CandidateComparison(candidate_id=candidate_id, similarity=0.9, matched_attributes=["blue"],
                                     differences=[], explanation="Blue bottle matches", plausible=True)
    repo = FakeRepo()
    repo.rows = [{"id": str(candidate_id), "status": "available", "placement_status": "placed", "slot_status": "occupied", "created_at": now, "found_at": now, "generic_name": "bottle",
                  "object_name": "Blue bottle", "category": "drinkware", "colors": ["blue"], "materials": ["metal"],
                  "found_location": "Library", "extraction_summary": "Blue bottle", "document_kind": "none",
                  "front_image_path": "private/front.png"},
                 {"id": str(uuid4()), "status": "claimed", "created_at": now, "found_at": now}]

    class SearchGateway:
        async def structured(self, _model, _prompt, schema, images=None):
            if schema is QueryAnalysis:
                return QueryAnalysis(generic_name="bottle", specific_description="blue bottle", alternative_names=[],
                    category="drinkware", colors=["blue"], material=[], brand=None, model=None, markings=[],
                    distinctive_features=[], condition=[], damage=[], components=[], location="Library",
                    last_seen_at=None, searchable_summary="Blue bottle", uncertainty=[])
            return comparison

    request = SearchRequest(description="I lost a blue bottle", last_seen_location="Library", last_seen_at=last_seen)
    result = asyncio.run(run_search(repo, SearchGateway(), "model", request, uuid4()))
    assert len(result.results) == len(repo.audits) == 1
    assert result.results[0].rank_score == repo.audits[0]["rank_score"]
    assert repo.search_row["query_analysis"]["generic_name"] == "bottle"
    value, _ = score(comparison, 1, 1, 1)
    assert value == 92.0


@pytest.mark.parametrize("omit_last_from_batch", [False, True])
def test_qwen_compares_all_eligible_items_before_ranking(omit_last_from_batch):
    now = datetime.now(timezone.utc).isoformat()
    item_ids = [uuid4() for _ in range(6)]
    repo = FakeRepo()
    repo.rows = [{"id": str(item_id), "status": "available", "placement_status": "placed", "slot_status": "occupied", "created_at": now, "found_at": now,
                  "generic_name": "watch" if index < 5 else "timepiece",
                  "object_name": "Gold watch" if index < 5 else "Seiko diver",
                  "category": "accessory", "colors": ["gold"] if index < 5 else [],
                  "found_location": "Canteen", "extraction_summary": "Watch",
                  "document_kind": "none", "front_image_path": None}
                 for index, item_id in enumerate(item_ids)]

    class RankingGateway:
        def __init__(self):
            self.compared = []

        async def structured(self, _model, prompt, schema, images=None):
            if schema is QueryAnalysis:
                return QueryAnalysis(generic_name="watch", specific_description="gold Seiko watch",
                    alternative_names=[], category="accessory", colors=["gold"], material=[], brand="Seiko",
                    model=None, markings=[], distinctive_features=[], condition=[], damage=[], components=[],
                    location=None, last_seen_at=None, searchable_summary="Gold Seiko watch", uncertainty=[])
            assert "gold Seiko watch lost" in prompt
            if schema is CandidateBatch:
                candidates = json.loads(prompt.split("\nCandidates JSON:\n", 1)[1])
                if omit_last_from_batch:
                    candidates = candidates[:-1]
            else:
                assert schema is CandidateComparison
                candidates = [json.loads(prompt.split("\nCandidate JSON:\n", 1)[1])]
            self.compared.extend(item["id"] for item in candidates)
            comparisons = [CandidateComparison(
                candidate_id=UUID(item["id"]), similarity=0.95 if item["id"] == str(item_ids[-1]) else 0.1,
                matched_attributes=["Seiko"] if item["id"] == str(item_ids[-1]) else [],
                differences=[], explanation="Model comparison", plausible=False) for item in candidates]
            return CandidateBatch(comparisons=comparisons) if schema is CandidateBatch else comparisons[0]

    gateway = RankingGateway()
    result = asyncio.run(run_search(repo, gateway, "qwen", SearchRequest(description="gold Seiko watch lost"), uuid4()))
    assert set(gateway.compared) == {str(item_id) for item_id in item_ids}
    assert str(result.results[0].item_id) == str(item_ids[-1])
    assert len(result.results) == len(repo.audits) == 1


def test_search_date_uses_database_registration_time_including_timezone_boundary():
    row = {"status": "available", "placement_status": "placed", "slot_status": "occupied", "created_at": "2026-10-10T09:00:00+08:00",
           "found_at": "2026-10-11T09:00:00+08:00"}
    assert eligible(row, datetime.fromisoformat("2026-10-10T01:00:00+00:00"))
    assert not eligible(row, datetime.fromisoformat("2026-10-10T01:00:01+00:00"))
    assert not eligible({**row, "created_at": "invalid"}, None)


def test_search_summary_preserves_dates_and_redacts_contact_details():
    summary = "Blue tumbler at canteen on 2026-10-14T06:34:00Z; call 0917-123-4567"
    assert scrub_private(summary) == "Blue tumbler at canteen on 2026-10-14T06:34:00Z; call [redacted]"
    assert scrub_private("2026-10-14T14:34:00+08:00, email me@example.com") == (
        "2026-10-14T14:34:00+08:00, email [redacted]"
    )

    class SearchGateway:
        async def structured(self, _model, _prompt, _schema, images=None):
            return QueryAnalysis(generic_name="tumbler", specific_description="blue tumbler",
                alternative_names=[], category=None, colors=["blue"], material=[], brand=None,
                model=None, markings=[], distinctive_features=[], condition=[], damage=[],
                components=[], location="canteen", last_seen_at="2026-10-14T06:34:00Z",
                searchable_summary=summary, uncertainty=[])

    repo = FakeRepo()
    result = asyncio.run(run_search(repo, SearchGateway(), "qwen",
        SearchRequest(description="blue tumbler at canteen", last_seen_at=datetime.fromisoformat("2026-10-14T06:34:00+00:00")),
        uuid4()))
    expected = "Blue tumbler at canteen at 2:34pm on October 14, 2026; call [redacted]"
    assert result.query["summary"] == expected
    assert repo.search_row["search_summary"] == expected
    assert repo.search_row["query_analysis"]["searchable_summary"] == expected
    assert repo.search_row["query_analysis"]["last_seen_at"] == "2026-10-14T06:34:00Z"
    assert readable_search_summary("2021-08-21T06:30:00Z") == "2:30pm on August 21, 2021"


def test_supabase_search_prefilters_by_database_registration_time():
    calls = []

    class Query:
        def __init__(self, name):
            self.name = name

        def select(self, fields):
            calls.append(("select", fields))
            return self

        def eq(self, field, value):
            calls.append(("eq", field, value))
            return self

        def in_(self, field, values):
            calls.append(("in", field, values))
            return self

        def gte(self, field, value):
            calls.append(("gte", field, value))
            return self

        def order(self, field, desc=False):
            calls.append(("order", field, desc))
            return self

        def limit(self, value):
            calls.append(("limit", value))
            return self

        def execute(self):
            rows = [{"current_found_item_id": "candidate"}] if self.name == "storage_slots" else [{"id": "candidate"}]
            return SimpleNamespace(data=rows)

    class Client:
        def table(self, name):
            calls.append(("table", name))
            return Query(name)

    repo = SupabaseFoundItemRepository(Settings())
    repo.client = Client()
    timestamp = "2026-10-10T01:00:01+00:00"
    assert asyncio.run(repo.eligible_items(timestamp)) == [{"id": "candidate", "slot_status": "occupied"}]
    assert ("gte", "created_at", timestamp) in calls
    assert ("eq", "status", "available") in calls
    assert ("order", "created_at", True) in calls
    assert any("created_at" in call[1] for call in calls if call[0] == "select")


def test_search_api_accepts_browser_iso_last_seen_time():
    class QueryGateway:
        async def structured(self, _model, _prompt, _schema, images=None):
            return QueryAnalysis(generic_name="watch", specific_description="gold Seiko watch", alternative_names=[],
                category="accessory", colors=["gold"], material=["metal"], brand="Seiko", model=None,
                markings=[], distinctive_features=[], condition=[], damage=[], components=[], location=None,
                last_seen_at=None, searchable_summary="Gold Seiko watch", uncertainty=[])

    app = create_app(Settings())
    app.dependency_overrides[get_claimant_user] = lambda: UserResponse(id=str(uuid4()), auth_provider="google")
    repo = FakeRepo()
    app.state.items = repo
    with TestClient(app) as client:
        app.state.ollama = QueryGateway()
        response = client.post("/api/matches/search", headers={"X-Idempotency-Key": str(uuid4())}, json={
            "description": "gold seiko watch", "last_seen_location": "Canteen",
            "last_seen_at": "2026-10-10T08:00:00.000Z",
        })

    assert response.status_code == 200
    assert response.json()["results"] == []
    assert repo.search_row["last_seen_at"] == "2026-10-10T08:00:00+00:00"
    assert repo.search_row["last_seen_location"] == "Canteen"
    assert repo.search_row["category"] is None and repo.search_row["color"] is None
    assert repo.search_row["filters"] == {}
