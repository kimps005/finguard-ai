import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from backend import main, server
from backend.internal_auth import InternalTokenError, configured_token
from internal_headers import INTERNAL_HEADERS, TEST_TOKEN


SEARCH = "/api/v1/stocks/search?q=삼성"
FOUND = [{"code": "005930", "name": "삼성전자"}]


def request(path, headers=None):
    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            return await client.get(path, headers=headers)

    return asyncio.run(call())


@pytest.fixture
def search(monkeypatch):
    spy = AsyncMock(return_value=FOUND)
    monkeypatch.setattr(main, "search_stocks", spy)
    return spy


def test_api_rejects_missing_token(search):
    response = request(SEARCH)
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid internal token"}
    assert response.headers["cache-control"] == "no-store"
    search.assert_not_called()


@pytest.mark.parametrize("token", ["", "wrong", TEST_TOKEN[:-1], TEST_TOKEN + "x"])
def test_api_rejects_wrong_token(search, token):
    assert request(SEARCH, {"X-Internal-Token": token}).status_code == 401
    search.assert_not_called()


def test_api_accepts_right_token(search):
    response = request(SEARCH, INTERNAL_HEADERS)
    assert response.status_code == 200
    assert response.json() == FOUND


def test_api_rejects_when_backend_token_unset(search, monkeypatch):
    monkeypatch.delenv("BACKEND_INTERNAL_TOKEN")
    assert request(SEARCH, INTERNAL_HEADERS).status_code == 401


def test_api_compares_the_token_the_startup_check_accepted(search, monkeypatch):
    # A CRLF env file leaves "\r" on the value; fetch's Headers.set strips it on the proxy side.
    monkeypatch.setenv("BACKEND_INTERNAL_TOKEN", f" {TEST_TOKEN}\r\n")
    assert request(SEARCH, INTERNAL_HEADERS).status_code == 200


def test_api_rejects_a_token_too_short_to_start_with(search, monkeypatch):
    monkeypatch.setenv("BACKEND_INTERNAL_TOKEN", "short")
    assert request(SEARCH, {"X-Internal-Token": "short"}).status_code == 401
    search.assert_not_called()


def test_health_needs_no_token():
    assert request("/health").status_code == 200


def test_readiness_needs_no_token():
    # The compose healthcheck calls /health/ready without the token; 503 is fine, 401 is not.
    assert request("/health/ready").status_code != 401


@pytest.mark.parametrize("path", ["/health/", "/HEALTH", "/health/ready/", "//api/v1/account", "/docs", "/openapi.json"])
def test_only_exact_health_paths_are_public(path):
    assert request(path).status_code == 401


def test_websocket_without_token_is_closed():
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "websocket", "path": "/api/v1/ws", "headers": []}
    asyncio.run(main.app(scope, receive, send))
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_configured_token_rules():
    for environ in ({}, {"BACKEND_INTERNAL_TOKEN": "  "}, {"BACKEND_INTERNAL_TOKEN": "x" * 31}):
        with pytest.raises(InternalTokenError, match="BACKEND_INTERNAL_TOKEN"):
            configured_token(environ)
    assert configured_token({"BACKEND_INTERNAL_TOKEN": "x" * 32}) == "x" * 32


def test_lifespan_refuses_to_start_without_token(monkeypatch):
    monkeypatch.delenv("BACKEND_INTERNAL_TOKEN")
    monkeypatch.setattr(main.BrokerConnector, "from_env", MagicMock(side_effect=AssertionError("broker created")))

    async def enter():
        async with main.app.router.lifespan_context(main.app):
            pass

    with pytest.raises(InternalTokenError):
        asyncio.run(enter())


def test_server_main_exits_without_token(monkeypatch, capsys):
    monkeypatch.delenv("BACKEND_INTERNAL_TOKEN")
    run = MagicMock()
    monkeypatch.setattr(server.uvicorn, "run", run)
    with pytest.raises(SystemExit) as exit_info:
        server.main([])
    assert exit_info.value.code == 2
    run.assert_not_called()
    assert "BACKEND_INTERNAL_TOKEN" in capsys.readouterr().err
