"""Shared-secret check between the Next.js proxy and this API.

The proxy sends X-Internal-Token on every backend call; any other local process is rejected.
"""

from collections.abc import Mapping
import hashlib
import hmac
import os

from starlette.responses import JSONResponse


TOKEN_HEADER = "X-Internal-Token"
TOKEN_ENV = "BACKEND_INTERNAL_TOKEN"
MIN_TOKEN_LENGTH = 32
# /health/ready is the compose healthcheck, which runs without the token.
PUBLIC_PATHS = frozenset({"/health", "/health/ready"})
_HEADER_KEY = TOKEN_HEADER.lower().encode("latin-1")


class InternalTokenError(RuntimeError):
    pass


def configured_token(environ: Mapping[str, str] = os.environ) -> str:
    token = (environ.get(TOKEN_ENV) or "").strip()
    if len(token) < MIN_TOKEN_LENGTH:
        raise InternalTokenError(
            f"{TOKEN_ENV}가 없거나 {MIN_TOKEN_LENGTH}자보다 짧아 서버를 시작하지 않습니다. "
            f'다음 명령으로 만든 값을 .env에 설정하세요: python -c "import secrets; print(secrets.token_urlsafe(32))"'
        )
    return token


def token_matches(supplied: str | None, expected: str | None) -> bool:
    if not supplied or not expected:
        return False
    # Hash both sides so the comparison length never depends on the secret.
    return hmac.compare_digest(
        hashlib.sha256(supplied.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


class InternalTokenMiddleware:
    """Pure ASGI so streaming bodies (SSE) pass through unbuffered."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or (scope["type"] == "http" and scope["path"] in PUBLIC_PATHS):
            await self.app(scope, receive, send)
            return
        supplied = next((value for key, value in scope["headers"] if key == _HEADER_KEY), b"")
        # Read the secret per request so it can be changed without rebuilding the app (tests), and judge it
        # by the startup rules: the same stripped value, and none at all when it is too short.
        try:
            expected = configured_token()
        except InternalTokenError:
            expected = None
        if token_matches(supplied.decode("utf-8", "replace"), expected):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = JSONResponse({"detail": "Invalid internal token"}, status_code=401,
                                headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)
