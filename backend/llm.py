"""Provider selection and failure isolation for the portfolio graph and evaluation."""

import asyncio
from contextvars import ContextVar
import json
import logging
import os
import re
import traceback
from typing import Literal
from weakref import WeakKeyDictionary

from google.genai.types import HarmBlockThreshold, HarmCategory
from httpx import TimeoutException
from langchain_core.callbacks import get_usage_metadata_callback
from langchain_core.exceptions import OutputParserException
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from openai import APITimeoutError
from pydantic import ValidationError

from backend import metrics
from backend.timing import timed


Role = Literal["analyst", "answer", "judge"]
DEFAULTS = {"analyst": "qwen3.7-plus", "answer": "qwen4-35b-a3b",
            "fallback": "gemini-3.8-flash", "judge": "qwen3.8-max"}
BASE_URL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
# Reasoning-token cap per role: the analyst must fit its 60s window (2048 took ~45s, 1024 ~25s).
# qwen3.8-max thinks by default; the offline judge is capped to stay inside the free token allowance.
# qwen3.7-flash spent the whole answer budget (2048 took 25-31s against the 30s cap, 1024 ~17s); qwen4-35b-a3b
# replaced it when its free quota ran out: 1024 answered a short question in 4.4s (2026-12-04).
QWEN_THINKING_BUDGET = {"analyst": 1024, "answer": 1024, "judge": 1024}
# A Gemini call that follows a DashScope failure never waits longer than this.
FALLBACK_TIMEOUT = 30
# Hard limits of one chat answer: the first model, then the Gemini call that replaces a failed DashScope one.
ANSWER_TIMEOUT = 30
ANSWER_FALLBACK_TIMEOUT = 15
logger = logging.getLogger(__name__)
# DashScope clients per event loop and settings. LangChain gives every ChatOpenAI its own async HTTP pool, so a
# client built per call paid a fresh TCP+TLS handshake (0.4-0.55s to dashscope-intl, measured 2026-11-26).
# Pools belong to the loop that opened them, hence one cache per loop.
_dashscope_clients: WeakKeyDictionary = WeakKeyDictionary()
# The model that produced the last successful invoke() in this context: the role's DashScope model,
# or the Gemini model it fell back to. Callers that log the answering model read it right after awaiting.
last_model: ContextVar[str | None] = ContextVar("last_model", default=None)


class LLMUnavailable(Exception):
    """Safe boundary for missing credentials, provider failures and invalid responses."""

    def __init__(self, message: str, *, reason: str = "LLM 호출 오류"):
        super().__init__(message)
        self.reason = reason


def model_name(role: Role | Literal["fallback"]) -> str:
    return os.getenv(f"{role.upper()}_MODEL", "").strip() or DEFAULTS[role]


def gemini(model=None, *, timeout=15):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise LLMUnavailable("Gemini API key is missing", reason="API키 미설정")
    return ChatGoogleGenerativeAI(google_api_key=key, model=model or model_name("fallback"),
                                  vertexai=False, temperature=0, timeout=timeout, max_retries=1)


def http_status(exc):
    while exc is not None:
        for status in (getattr(exc, "status_code", None),
                       getattr(getattr(exc, "response", None), "status_code", None),
                       getattr(exc, "code", None)):
            if isinstance(status, int) and 400 <= status <= 599:
                return status
        exc = exc.__cause__
    return None


def quota_error(exc):
    if http_status(exc) in (403, 429):
        return True
    code = getattr(exc, "code", "") or getattr(exc, "body", "")
    return bool(re.search(r"quota|free.?tier|free.?allocation|allocation.{0,15}exhaust",
                          f"{code} {exc}", re.IGNORECASE))


def failure_reason(exc):
    if isinstance(exc, LLMUnavailable):
        return exc.reason
    status = http_status(exc)
    if status:
        return {
            401: "401 인증 오류",
            403: "403 접근 거부",
            404: "404 모델오류",
            429: "429 한도초과",
            503: "503 공급자 서비스 지연",
            504: "504 응답 시간초과",
        }.get(status, f"{status} 공급자 오류")
    if quota_error(exc):
        return "한도초과"
    while exc is not None:
        if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
            return "응답 시간초과"
        exc = exc.__cause__
    return "LLM 호출 오류"


def log_failure(role, model, exc):
    # Provider tracebacks can contain authentication headers or credential-bearing URLs.
    detail = "".join(traceback.format_exception(exc))
    for name in ("DASHSCOPE_API_KEY", "GEMINI_API_KEY"):
        if key := os.getenv(name, "").strip():
            detail = detail.replace(key, "[REDACTED]")
    logger.exception("%s LLM failed for %s [%s]\n%s",
                     role, model, failure_reason(exc), detail, exc_info=False)


async def invoke_gemini(role, model, messages, schema, *, timeout=30):
    client = await asyncio.to_thread(gemini, model, timeout=timeout)
    options = {}
    if role == "answer":
        options["safety_settings"] = {
            HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT: HarmBlockThreshold.BLOCK_NONE,
        }
    result = await client.with_structured_output(schema, include_raw=True).ainvoke(messages, **options)
    raw = result["raw"]
    metadata = raw.response_metadata
    finish = metadata.get("finish_reason")
    block = (metadata.get("prompt_feedback") or {}).get("block_reason")
    if (block and block != "BLOCK_REASON_UNSPECIFIED") or finish in {
        "SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII",
    }:
        raise LLMUnavailable(f"Gemini response blocked (prompt={block}, finish={finish})", reason="응답 안전 필터")
    parsed = result["parsed"]
    if parsed is not None:
        return parsed

    text = raw.text.strip()
    if not text:
        raise LLMUnavailable(f"Gemini returned no answer (finish={finish})", reason="빈 응답")
    try:
        return schema.model_validate_json(text)
    except ValidationError as exc:
        raise LLMUnavailable(
            f"Gemini response could not be parsed (finish={finish})", reason="응답 형식 오류",
        ) from (result["parsing_error"] or exc)


async def invoke_dashscope(role, model, key, messages, schema, *, timeout):
    if not key:
        raise LLMUnavailable("DashScope API key is missing", reason="API키 미설정")
    options = {}
    if model in (DEFAULTS["analyst"], DEFAULTS["answer"], DEFAULTS["judge"]) and role in QWEN_THINKING_BUDGET:
        options["extra_body"] = {"thinking_budget": QWEN_THINKING_BUDGET[role]}
    base_url = os.getenv("DASHSCOPE_BASE_URL", "").strip() or BASE_URL
    clients = _dashscope_clients.setdefault(asyncio.get_running_loop(), {})
    budget = options.get("extra_body", {}).get("thinking_budget")
    cache_key = (ChatOpenAI, key, base_url, model, timeout, budget)
    if (client := clients.get(cache_key)) is None:
        client = clients[cache_key] = await asyncio.to_thread(
            ChatOpenAI, api_key=key, base_url=base_url,
            model=model, temperature=0, timeout=timeout, max_retries=0, **options,
        )
    instruction = f"다음 스키마에 맞는 JSON 객체를 반환하라.\n{json.dumps(schema.model_json_schema(), ensure_ascii=False)}"
    json_messages = [("system", f"{messages[0][1]}\n\n{instruction}"), *messages[1:]]
    try:
        answer = await client.with_structured_output(schema, method="json_mode").ainvoke(json_messages)
        return schema.model_validate(answer)
    except (OutputParserException, ValidationError) as exc:
        raise LLMUnavailable("DashScope returned invalid structured output", reason="응답 형식 오류") from exc


def timed_out(exc):
    while exc is not None:
        if isinstance(exc, (APITimeoutError, TimeoutException, TimeoutError)):
            return True
        exc = exc.__cause__
    return False


def fallback_error(exc):
    status = http_status(exc)
    return quota_error(exc) or timed_out(exc) or (status is not None and status >= 500)


def fallback_kind(exc) -> Literal["quota", "timeout", "server_error"]:
    """Fixed-vocabulary reason a DashScope failure switched to Gemini, for the request metrics."""
    if quota_error(exc):
        return "quota"
    return "timeout" if timed_out(exc) else "server_error"


async def invoke(role: Role, instruction: str, context: str, schema, *, timeout: float = 30):
    """Use the same structured schema and sanitized messages on both providers.

    An answer keeps its own time limits whatever `timeout` is, enforced here: a client's own timeout
    restarts on its retries and between received bytes.
    """
    cap = None
    if role == "answer":
        timeout = cap = ANSWER_TIMEOUT
    messages = [("system", instruction), ("human", context)]
    key = os.getenv("DASHSCOPE_API_KEY", "").strip()
    model = model_name(role)
    try:
        if not model.startswith("gemini") and key:
            try:
                with timed("llm", role=role, model=model), get_usage_metadata_callback() as usage:
                    try:
                        async with asyncio.timeout(cap):
                            result = await invoke_dashscope(role, model, key, messages, schema, timeout=timeout)
                    finally:
                        metrics.tokens(model, usage.usage_metadata)
                last_model.set(model)
                return result
            except Exception as exc:
                if not fallback_error(exc):
                    raise
                log_failure(role, model, exc)
                metrics.fallback(fallback_kind(exc))
            model = model_name("fallback")
            if role == "answer":
                timeout = cap = ANSWER_FALLBACK_TIMEOUT
            else:
                timeout = min(timeout, FALLBACK_TIMEOUT)
        elif not model.startswith("gemini"):
            metrics.fallback("no_dashscope_key")
            model = model_name("fallback")
        with timed("llm", role=role, model=model), get_usage_metadata_callback() as usage:
            try:
                async with asyncio.timeout(cap):
                    result = await invoke_gemini(role, model, messages, schema, timeout=timeout)
            finally:
                metrics.tokens(model, usage.usage_metadata)
        last_model.set(model)
        return result
    except Exception as exc:
        log_failure(role, model, exc)
        raise LLMUnavailable(f"{role} unavailable", reason=failure_reason(exc)) from exc
