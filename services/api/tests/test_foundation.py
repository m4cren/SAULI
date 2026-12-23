from datetime import datetime, timedelta, timezone
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app
from app.schemas.search import SearchRequest
from app.auth.dependencies import get_claimant_user
from app.schemas.auth import UserResponse
from fastapi import HTTPException


class FakeAuthClient:
    def __init__(self, response: httpx.Response | Exception):
        self.response = response
        self.url = None
        self.headers = None

    async def get(self, url: str, *, headers: dict[str, str]):
        self.url = url
        self.headers = headers
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeOllama:
    def __init__(self, result: list[str] | Exception):
        self.result = result

    async def list_model_names(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def make_app():
    return create_app(Settings(
        supabase_url="https://project.supabase.co",
        supabase_publishable_key="public-key",
    ))


def test_search_rejects_future_last_seen_time():
    future = datetime.now(timezone.utc) + timedelta(days=1)
    try:
        SearchRequest(description="Silver wristwatch", last_seen_at=future)
    except ValidationError as error:
        assert "Last-seen time cannot be in the future" in str(error)
    else:
        raise AssertionError("Future last-seen time was accepted")

    past = datetime.now(timezone.utc) - timedelta(days=1)
    assert SearchRequest(description="Silver wristwatch", last_seen_at=past).last_seen_at == past


def test_legacy_ollama_timeout_is_raised_for_vision():
    assert Settings(ollama_timeout_seconds=5).ollama_timeout_seconds == 180
    assert Settings(ollama_timeout_seconds=240).ollama_timeout_seconds == 240


def test_deployed_frontend_origin_is_normalized_for_cors_and_links():
    settings = Settings(
        frontend_origin="https://sauli-system.vercel.app/",
        frontend_base_url="https://sauli-system.vercel.app/",
        environment="production",
        retrieval_token_pepper="a" * 32,
    )
    assert settings.cors_origins == ("https://sauli-system.vercel.app",)
    assert settings.frontend_base_url == "https://sauli-system.vercel.app"
    with TestClient(create_app(settings)) as client:
        response = client.options(
            "/api/storage-slots",
            headers={
                "Origin": "https://sauli-system.vercel.app",
                "Access-Control-Request-Method": "GET",
            },
        )
    assert response.headers["access-control-allow-origin"] == (
        "https://sauli-system.vercel.app"
    )


def test_local_frontend_can_preflight_found_item_analysis_in_development():
    settings = Settings(frontend_origin="https://sauli-system.vercel.app")
    assert settings.cors_origins == (
        "https://sauli-system.vercel.app",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    )
    with TestClient(create_app(settings)) as client:
        for origin in ("http://localhost:3000", "http://127.0.0.1:3000"):
            response = client.options(
                "/api/found-items/analyze",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            assert response.status_code == 200
            assert response.headers["access-control-allow-origin"] == origin


def test_production_cors_does_not_allow_localhost():
    settings = Settings(
        environment="production",
        retrieval_token_pepper="a" * 32,
    )
    with TestClient(create_app(settings)) as client:
        response = client.options(
            "/api/found-items/analyze",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
            },
        )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_health_starts_without_supabase_or_ollama():
    with TestClient(create_app(Settings(supabase_url="", supabase_publishable_key="", supabase_service_role_key=""))) as client:
        assert client.get("/livez").json() == {"status": "ok"}
        assert client.get("/health").status_code == 401
        health = client.get("/readyz").json()
        assert health["status"] == "degraded"
        assert health["supabase_database"] == "unavailable"


def test_anonymous_search_rejected_before_inference():
    app = create_app(Settings())
    with TestClient(app) as client:
        response = client.post("/api/matches/search", json={"description": "black wallet"},
                               headers={"X-Idempotency-Key": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"})
    assert response.status_code == 401


@pytest.mark.parametrize("reservation,expected", [
    ("processing", 409), ("conflict", 409), ("rate_limited", 429), ("busy", 429)])
def test_search_reservation_blocks_paid_inference(reservation, expected):
    class Reservations:
        async def reserve_search(self, *_args):
            return reservation
    app = create_app(Settings())
    app.state.items = Reservations()
    app.dependency_overrides[get_claimant_user] = lambda: UserResponse(
        id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", auth_provider="google")
    with TestClient(app) as client:
        response = client.post("/api/matches/search", json={"description": "black wallet"},
                               headers={"X-Idempotency-Key": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"})
    assert response.status_code == expected


def test_production_disallows_simulation_and_api_docs():
    with pytest.raises(ValidationError):
        Settings(environment="production", retrieval_token_pepper="a" * 32,
                 simulation_enabled=True)
    with TestClient(create_app(Settings(environment="production", retrieval_token_pepper="a" * 32))) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/livez").status_code == 200


def test_missing_or_invalid_bearer_token():
    app = make_app()
    with TestClient(app) as client:
        assert client.get("/api/v1/me").status_code == 401
        assert client.get("/api/v1/me", headers={"Authorization": "Basic value"}).status_code == 401
        app.state.auth_http = FakeAuthClient(httpx.Response(401))
        assert client.get("/api/v1/me", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_me_uses_supabase_auth_user_endpoint():
    app = make_app()
    with TestClient(app) as client:
        auth = FakeAuthClient(httpx.Response(200, json={
            "id": "user-1", "email": None,
            "app_metadata": {"provider": "facebook"},
            "user_metadata": {"full_name": "Alex"},
        }))
        app.state.auth_http = auth
        result = client.get("/api/v1/me", headers={"Authorization": "Bearer app-access-token"})
        assert result.status_code == 200
        assert result.json() == {"id": "user-1", "email": None, "name": "Alex", "avatar_url": None, "role": None, "auth_provider": "facebook", "auth_providers": []}
        assert auth.url == "https://project.supabase.co/auth/v1/user"
        assert auth.headers == {"apikey": "public-key", "Authorization": "Bearer app-access-token"}


def test_google_and_legacy_linked_claimants_keep_access_without_admin_privileges():
    for user in (
        UserResponse(id="google", auth_provider="google"),
        UserResponse(id="facebook", auth_provider="facebook"),
        UserResponse(id="linked", auth_provider="email", auth_providers=["facebook", "google"]),
    ):
        assert asyncio.run(get_claimant_user(user)) is user
    for user in (
        UserResponse(id="email", auth_provider="email"),
        UserResponse(id="admin", role="admin", auth_provider="google"),
    ):
        try:
            asyncio.run(get_claimant_user(user))
        except HTTPException as error:
            assert error.status_code == 403
        else:
            raise AssertionError("Unauthorized account gained claimant access")


def test_supabase_trusted_linked_providers_are_read_without_user_metadata_roles():
    app = make_app()
    with TestClient(app) as client:
        app.state.auth_http = FakeAuthClient(httpx.Response(200, json={
            "id": "linked", "app_metadata": {"provider": "facebook", "providers": ["facebook", "google"]},
            "user_metadata": {"sauli_role": "admin", "providers": ["email"]},
        }))
        response = client.get("/api/v1/me", headers={"Authorization": "Bearer token"})
        assert response.status_code == 200
        assert response.json()["auth_providers"] == ["facebook", "google"]
        assert response.json()["role"] is None


def test_sauli_admin_role_uses_trusted_app_metadata_without_changing_supabase_role():
    app = make_app()
    with TestClient(app) as client:
        app.state.auth_http = FakeAuthClient(httpx.Response(200, json={
            "id": "admin-1", "app_metadata": {"role": "authenticated", "sauli_role": "admin"},
        }))
        result = client.get("/api/v1/me", headers={"Authorization": "Bearer app-access-token"})
        assert result.status_code == 200
        assert result.json()["role"] == "admin"
        assert result.json()["auth_provider"] is None

        app.state.auth_http = FakeAuthClient(httpx.Response(200, json={
            "id": "user-1", "app_metadata": {"role": "authenticated"},
            "user_metadata": {"sauli_role": "admin"},
        }))
        result = client.get("/api/v1/me", headers={"Authorization": "Bearer app-access-token"})
        assert result.status_code == 200
        assert result.json()["role"] is None


def test_auth_service_failure_is_not_reported_as_bad_credentials():
    app = make_app()
    with TestClient(app) as client:
        app.state.auth_http = FakeAuthClient(httpx.ConnectError("private endpoint"))
        result = client.get("/api/v1/me", headers={"Authorization": "Bearer token"})
        assert result.status_code == 503
        assert "private endpoint" not in result.text


def test_ollama_status_success_and_connection_failure():
    app = make_app()
    with TestClient(app) as client:
        app.state.auth_http = FakeAuthClient(httpx.Response(200, json={"id": "user-1"}))
        app.state.ollama = FakeOllama(["model-one:latest"])
        headers = {"Authorization": "Bearer token"}
        result = client.get("/api/v1/ollama/status", headers=headers)
        assert result.status_code == 200
        assert result.json() == {"status": "connected", "models": ["model-one:latest"]}

        app.state.ollama = FakeOllama(ConnectionError("private host"))
        result = client.get("/api/v1/ollama/status", headers=headers)
        assert result.status_code == 503
        assert "private host" not in result.text

        app.state.ollama = FakeOllama(httpx.ReadTimeout("private host"))
        result = client.get("/api/v1/ollama/status", headers=headers)
        assert result.status_code == 504
        assert "private host" not in result.text
