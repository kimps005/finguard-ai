import asyncio
import logging

from backend import dart_rag, db
from backend.toss_broker import TossAccount

logger = logging.getLogger(__name__)

# Per-check budget; the compose healthcheck gives the whole request 3s.
CHECK_TIMEOUT: float = 2.0


async def _run(name, awaitable) -> str:
    try:
        await asyncio.wait_for(awaitable, CHECK_TIMEOUT)
    except asyncio.TimeoutError:
        logger.warning("Readiness %s check timed out", name)
        return "timeout"
    except Exception as exc:
        # Only the type is logged: messages can carry connection URLs with credentials.
        logger.warning("Readiness %s check failed (%s)", name, type(exc).__name__)
        return "error"
    return "ok"


async def check_database() -> str:
    async def probe():
        async with db.connection() as conn:
            await conn.execute("SELECT 1")

    return await _run("database", probe())


async def check_redis(redis) -> str:
    if redis is None:
        return "error"
    return await _run("redis", redis.ping())


def broker_configured(broker) -> bool:
    if broker is None:
        return False
    account = getattr(broker, "account", None)
    if isinstance(account, TossAccount):
        settings = account.settings
        return bool(settings.client_id and settings.client_secret)
    settings = broker.settings
    credentials = settings.virtual if settings.is_virtual else settings.live
    return bool(credentials.app_key and credentials.app_secret and credentials.account_no)


def models_state(warmup: str) -> str:
    # A request-time lazy load fills the cache even after a failed warm-up.
    if dart_rag._models.cache_info().currsize >= 1:
        return "ready"
    return warmup


async def readiness(state) -> tuple[int, dict]:
    broker = getattr(state, "broker", None)
    database, redis = await asyncio.gather(
        check_database(), check_redis(getattr(broker, "redis", None)))
    checks = {
        "database": database,
        "redis": redis,
        "broker": "ok" if broker_configured(broker) else "not_configured",
        "models": models_state(getattr(state, "models_warmup", "loading")),
    }
    ready = (database == "ok" and redis == "ok" and checks["broker"] == "ok"
             and checks["models"] != "loading")
    return (200 if ready else 503), {"status": "ready" if ready else "not_ready", "checks": checks}
