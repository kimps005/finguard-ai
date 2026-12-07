import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import time

import httpx
import pytest
from redis.exceptions import RedisError

from backend import dart_rag, health, main
from backend.broker.kis import BrokerSettings, Credentials, KisAccount
from backend.main import app
from backend.toss_broker import TossAccount, TossSettings


class FakeRedis:
    def __init__(self, behavior="ok"):
        self.behavior = behavior

    async def ping(self):
        if self.behavior == "error":
            raise RedisError("redis://:SECRET@host")
        if self.behavior == "hang":
            await asyncio.sleep(10)
        return True


def fake_db(monkeypatch, behavior="ok"):
    class Conn:
        async def execute(self, *args, **kwargs):
            if behavior == "error":
                raise RuntimeError("postgresql://user:SECRET@host/db")
            if behavior == "hang":
                await asyncio.sleep(10)

    @asynccontextmanager
    async def connection(*, row_factory=None):
        yield Conn()

    monkeypatch.setattr(health.db, "connection", connection)


def toss_broker(client_id="id", client_secret="secret", redis=None):
    return SimpleNamespace(account=TossAccount(None, TossSettings(client_id, client_secret)),
                           redis=redis or FakeRedis())


def kis_broker(live_ok, virtual_ok, is_virtual):
    def creds(ok):
        return Credentials("key", "secret", "12345678") if ok else Credentials("", "", "")

    settings = BrokerSettings(creds(live_ok), creds(virtual_ok), is_virtual)
    return SimpleNamespace(account=KisAccount(None), settings=settings, redis=FakeRedis())


@pytest.fixture(autouse=True)
def clean_state():
    # Starlette State rejects monkeypatch's repeated set/del, so snapshot and restore it whole.
    saved = dict(app.state._state)
    yield
    app.state._state.clear()
    app.state._state.update(saved)


@pytest.fixture
def ready_env(monkeypatch):
    fake_db(monkeypatch)
    setattr(app.state, "broker", toss_broker())
    setattr(app.state, "models_warmup", "ready")
    monkeypatch.setattr(health, "CHECK_TIMEOUT", 0.05)
    monkeypatch.setattr(dart_rag._models, "cache_info", lambda: SimpleNamespace(currsize=0), raising=False)
    return monkeypatch


def get(path):
    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.get(path)

    return asyncio.run(request())


def test_liveness_ok():
    response = get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_all_ok(ready_env):
    response = get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {
        "database": "ok", "redis": "ok", "broker": "ok", "models": "ready"}}
    assert response.headers["Cache-Control"] == "no-store"


def test_ready_db_error(ready_env):
    fake_db(ready_env, "error")
    response = get("/health/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["database"] == "error"
    assert response.json()["status"] == "not_ready"


def test_ready_db_hang_reports_timeout(ready_env):
    fake_db(ready_env, "hang")
    start = time.monotonic()
    response = get("/health/ready")
    assert time.monotonic() - start < 1
    assert response.status_code == 503
    assert response.json()["checks"]["database"] == "timeout"


def test_ready_redis_error(ready_env):
    setattr(app.state, "broker", toss_broker(redis=FakeRedis("error")))
    response = get("/health/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["redis"] == "error"


def test_ready_redis_timeout(ready_env):
    setattr(app.state, "broker", toss_broker(redis=FakeRedis("hang")))
    response = get("/health/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["redis"] == "timeout"


def test_ready_hides_error_detail(ready_env):
    fake_db(ready_env, "error")
    setattr(app.state, "broker", toss_broker(redis=FakeRedis("error")))
    response = get("/health/ready")
    assert response.status_code == 503
    assert "SECRET" not in response.text


def test_ready_toss_not_configured(ready_env):
    setattr(app.state, "broker", toss_broker("", ""))
    response = get("/health/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["broker"] == "not_configured"


def test_kis_checks_active_mode_only():
    assert health.broker_configured(kis_broker(True, False, False)) is True
    assert health.broker_configured(kis_broker(True, False, True)) is False
    assert health.broker_configured(kis_broker(False, True, True)) is True


def test_broker_configured_none():
    assert health.broker_configured(None) is False


def test_models_loading_is_not_ready(ready_env):
    setattr(app.state, "models_warmup", "loading")
    response = get("/health/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["models"] == "loading"


def test_models_failed_stays_ready(ready_env):
    setattr(app.state, "models_warmup", "failed")
    response = get("/health/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["models"] == "failed"


def test_models_ready_after_lazy_load(ready_env):
    setattr(app.state, "models_warmup", "failed")
    fake = SimpleNamespace(cache_info=lambda: SimpleNamespace(currsize=1))
    ready_env.setattr(health.dart_rag, "_models", fake)
    response = get("/health/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["models"] == "ready"


def test_ready_without_state_is_503(ready_env):
    app.state._state.pop("broker", None)
    app.state._state.pop("models_warmup", None)
    response = get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["redis"] == "error"
    assert body["checks"]["broker"] == "not_configured"
    assert body["checks"]["models"] == "loading"


@pytest.mark.parametrize("outcome, expected", [(None, "ready"), (RuntimeError("no gpu"), "failed")])
def test_warm_models_records_state(monkeypatch, outcome, expected):
    async def warm_up():
        if outcome:
            raise outcome

    monkeypatch.setattr(main.dart_rag, "warm_up", warm_up)
    state = SimpleNamespace()
    asyncio.run(main.warm_models(state))
    assert state.models_warmup == expected
