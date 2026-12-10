"""OpenAI-compatible LLM wrapper with schema validation, retry, timeout, and 429 backoff."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, TypeVar

from openai import APITimeoutError, APIStatusError, OpenAI, OpenAIError, RateLimitError
from pydantic import BaseModel, ValidationError

log = logging.getLogger("llm")

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_TIMEOUT_SECONDS = 60.0
MAX_TIMEOUT_RETRIES = 2  # a timed-out request is sent again this many times before giving up
MAX_RATE_LIMIT_RETRIES = 6  # waits 1+2+4+8+16+32 s: enough to outlast a per-minute token limit
OUTPUT_TOKEN_ALLOWANCE = 2000  # expected reply size when estimating a request's token cost
CHARS_PER_TOKEN = 3.5
MAX_RETRY_AFTER_SECONDS = 60.0
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_PROMPT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
REASONING_EFFORTS = ("low", "medium", "high")
_RATE_LIMIT_HEADERS = (
    "x-ratelimit-limit-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-remaining-tokens",
    "x-ratelimit-reset-tokens",
)

# Shared rate-limit pause: when one call gets HTTP 429, calls running in other
# threads wait too instead of all hitting the limit again at the same moment.
_gate_lock = threading.Lock()
_pause_until = 0.0


class _TokenBudget:
    """Client-side tokens-per-minute limiter, shared by all threads.

    Free plans limit tokens per minute (Groq: 8,000 on the free tier). Sending more
    only produces HTTP 429 errors and long retry waits. The limit is learned from the
    provider's x-ratelimit-limit-tokens header on the first 429 (or LLM_TOKENS_PER_MINUTE).
    From then on each request waits until its estimated cost fits in the last 60 seconds'
    budget, so requests flow at the allowed rate instead of failing.
    """

    WINDOW = 60.0
    MAX_WAITS = 30  # safety net: never loop forever

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._limit: int | None = None
        self._events: list[list[float]] = []  # [timestamp, tokens]

    @property
    def limit(self) -> int | None:
        env = os.getenv("LLM_TOKENS_PER_MINUTE", "").strip()
        if env.isdigit() and int(env) > 0:
            return int(env)
        return self._limit

    def learn_limit(self, tokens_per_minute: int) -> None:
        if tokens_per_minute > 0:
            with self._lock:
                self._limit = tokens_per_minute if self._limit is None else min(self._limit, tokens_per_minute)

    def _used(self, now: float) -> float:
        self._events = [e for e in self._events if now - e[0] < self.WINDOW]
        return sum(e[1] for e in self._events)

    def acquire(self, estimate: int) -> tuple[list[float] | None, float]:
        """Wait until `estimate` tokens fit; returns (reservation, seconds waited)."""
        waited = 0.0
        for _ in range(self.MAX_WAITS):
            limit = self.limit
            with self._lock:
                now = time.monotonic()
                if not limit:
                    return None, waited
                used = self._used(now)
                if used + estimate <= limit or not self._events:
                    event = [now, float(estimate)]
                    self._events.append(event)
                    return event, waited
                # Wait until enough of the oldest usage leaves the window.
                need = used + estimate - limit
                freed, wake = 0.0, self._events[-1][0] + self.WINDOW
                for t, tok in self._events:
                    freed += tok
                    if freed >= need:
                        wake = t + self.WINDOW
                        break
                delay = min(max(wake - now, 0.5), self.WINDOW)
            time.sleep(delay)
            waited += delay
        return None, waited

    def settle(self, event: list[float] | None, actual_tokens: float) -> None:
        """Replace the estimate with what the request really used (0 if it was refused)."""
        if event is not None:
            with self._lock:
                event[1] = float(actual_tokens)


_budget = _TokenBudget()

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Base error for LLM configuration or output failures."""


class LLMConfigError(LLMError, ValueError):
    """Raised when required LLM configuration or prompt files are missing/invalid."""


class LLMOutputError(LLMError):
    """Raised when the LLM fails to return valid schema-conforming JSON."""


class LLMValidationError(LLMOutputError):
    """The model kept returning invalid JSON or JSON that does not match the schema."""


class LLMInvalidJSONError(LLMValidationError):
    """HTTP 400 json_validate_failed: the provider rejected the model's own output as invalid JSON."""


class LLMRequestTooLargeError(LLMOutputError):
    """HTTP 413: the request is larger than the provider allows. Send less text per call."""


def _load_prompt(prompt_name: str) -> str:
    if not prompt_name or not _PROMPT_NAME_RE.match(prompt_name):
        raise LLMConfigError(f"Invalid prompt name: {prompt_name!r}")
    path = PROMPTS_DIR / f"{prompt_name}.txt"
    if not path.is_file():
        raise LLMConfigError(f"Prompt file not found: {path.name}")
    return path.read_text(encoding="utf-8")


def _get_config() -> tuple[str, str, str, float]:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key:
        raise LLMConfigError("LLM_API_KEY environment variable is required")
    model = os.getenv("LLM_MODEL", "").strip()
    if not model:
        raise LLMConfigError(
            "LLM_MODEL environment variable is required (no hard-coded model default)"
        )
    base_url = os.getenv("LLM_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    raw_timeout = os.getenv("LLM_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)).strip()
    try:
        timeout = float(raw_timeout)
    except ValueError as exc:
        raise LLMConfigError(f"Invalid LLM_TIMEOUT_SECONDS: {raw_timeout!r}") from exc
    if timeout <= 0:
        raise LLMConfigError("LLM_TIMEOUT_SECONDS must be positive")
    return api_key, model, base_url, timeout


def reasoning_effort(model: str) -> str | None:
    """The reasoning_effort to send, or None to send none.

    LLM_REASONING_EFFORT=low|medium|high sets it; "default" sends nothing. When it is
    not set, reasoning models (gpt-oss) use "low": requirement extraction needs little
    reasoning, and reasoning tokens are most of the time and token budget of a call.
    """
    raw = os.getenv("LLM_REASONING_EFFORT", "").strip().lower()
    if raw in REASONING_EFFORTS:
        return raw
    if raw:
        return None
    return "low" if "gpt-oss" in model.lower() else None


def _wait_for_shared_pause() -> None:
    with _gate_lock:
        remaining = _pause_until - time.monotonic()
    if remaining > 0:
        time.sleep(min(remaining, MAX_RETRY_AFTER_SECONDS))


def _set_shared_pause(delay: float) -> None:
    global _pause_until
    with _gate_lock:
        _pause_until = max(_pause_until, time.monotonic() + delay)


def _rate_limit_info(exc: Exception) -> str:
    """The provider's rate-limit headers (limits and remaining budget; no secrets)."""
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if not headers:
        return ""
    parts = [f"{h[12:]}={headers.get(h)}" for h in _RATE_LIMIT_HEADERS if headers.get(h) is not None]
    return " ".join(parts)


def _build_client(api_key: str, base_url: str, timeout: float) -> OpenAI:
    return OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)


def _is_rate_limit_error(exc: Exception) -> bool:
    if isinstance(exc, RateLimitError):
        return True
    return isinstance(exc, APIStatusError) and getattr(exc, "status_code", None) == 429


def _retry_after_seconds(exc: Exception) -> float | None:
    """The provider's Retry-After header (seconds), if it sent one."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    try:
        value = float(headers.get("retry-after", ""))
    except (TypeError, ValueError):
        return None
    return min(max(value, 0.5), MAX_RETRY_AFTER_SECONDS) if value >= 0 else None


def _call_with_backoff(
    client: Any,
    *,
    prompt_name: str,
    model: str,
    messages: list[dict[str, str]],
    timeout: float,
) -> Any:
    extra: dict[str, Any] = {}
    effort = reasoning_effort(model)
    if effort:
        extra["reasoning_effort"] = effort
    started = time.monotonic()
    waited = 0.0
    estimate = int(sum(len(m["content"]) for m in messages) / CHARS_PER_TOKEN) + OUTPUT_TOKEN_ALLOWANCE
    rl_attempt = 0
    timeout_attempt = 0
    while True:
        if rl_attempt == 0:
            t0 = time.monotonic()
            _wait_for_shared_pause()
            waited += time.monotonic() - t0
        reservation, budget_wait = _budget.acquire(estimate)
        waited += budget_wait
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                response_format={"type": "json_object"},
                timeout=timeout,
                **extra,
            )
            usage = getattr(response, "usage", None)
            total = getattr(usage, "total_tokens", None)
            _budget.settle(reservation, total if isinstance(total, (int, float)) else estimate)
            log.info(
                "LLM call prompt=%s took %.1fs (rate-limit wait %.1fs, tokens in=%s out=%s)",
                prompt_name,
                time.monotonic() - started,
                waited,
                getattr(usage, "prompt_tokens", "?"),
                getattr(usage, "completion_tokens", "?"),
            )
            return response
        except Exception as exc:
            if _is_rate_limit_error(exc):
                _budget.settle(reservation, 0)  # refused: it used none of the budget
                headers = getattr(getattr(exc, "response", None), "headers", None) or {}
                limit = str(headers.get("x-ratelimit-limit-tokens", "")).strip()
                if limit.isdigit():
                    _budget.learn_limit(int(limit))
                if rl_attempt < MAX_RATE_LIMIT_RETRIES:
                    delay = _retry_after_seconds(exc) or float(2**rl_attempt)
                    rl_attempt += 1
                    log.warning(
                        "LLM rate-limited (HTTP 429) for prompt=%s; retrying in %.1fs (%d/%d) %s",
                        prompt_name,
                        delay,
                        rl_attempt,
                        MAX_RATE_LIMIT_RETRIES,
                        _rate_limit_info(exc),
                    )
                    _set_shared_pause(delay)
                    time.sleep(delay)
                    waited += delay
                    continue
                raise LLMOutputError(
                    f"LLM rate limit (HTTP 429) exceeded after {MAX_RATE_LIMIT_RETRIES} retries"
                ) from exc
            if isinstance(exc, (APITimeoutError, TimeoutError)) and timeout_attempt < MAX_TIMEOUT_RETRIES:
                timeout_attempt += 1
                log.warning(
                    "LLM request timed out after %ss for prompt=%s; sending again (%d/%d)",
                    timeout,
                    prompt_name,
                    timeout_attempt,
                    MAX_TIMEOUT_RETRIES,
                )
                continue
            status = getattr(exc, "status_code", None)
            code = getattr(exc, "code", None)
            if isinstance(exc, APIStatusError) and status == 413:
                raise LLMRequestTooLargeError("LLM request too large (HTTP 413)") from exc
            if isinstance(exc, APIStatusError) and status == 400 and code == "json_validate_failed":
                # The model produced invalid JSON (often a reply cut off at its length limit).
                raise LLMInvalidJSONError("LLM output was not valid JSON (HTTP 400 json_validate_failed)") from exc
            if isinstance(exc, (APITimeoutError, TimeoutError)):
                raise LLMOutputError(f"LLM request timed out after {timeout}s") from exc
            if isinstance(exc, OpenAIError):
                # Never log API keys or request payloads.
                # Never log API keys or request payloads. Status and provider error code are safe.
                detail = ", ".join(str(x) for x in (f"HTTP {status}" if status else None, code) if x)
                raise LLMOutputError(
                    f"LLM API request failed: {type(exc).__name__}" + (f" ({detail})" if detail else "")
                ) from exc
            raise


def run_llm(
    prompt_name: str,
    inputs: dict[str, Any],
    schema: type[T],
    max_retries: int = 2,
    *,
    client: Any = None,
) -> T:
    """Call an OpenAI-compatible chat completions API and validate JSON output locally.

    Loads prompts/{prompt_name}.txt, requests JSON output (without relying on
    provider-side schema enforcement), and validates with `schema.model_validate_json`.
    Retries up to `max_retries` times by appending validation errors to the conversation.
    """
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0")

    prompt_text = _load_prompt(prompt_name)
    api_key, model, base_url, timeout = _get_config()
    active_client = client if client is not None else _build_client(api_key, base_url, timeout)

    messages: list[dict[str, str]] = [
        {"role": "system", "content": prompt_text},
        {"role": "user", "content": json.dumps(inputs, ensure_ascii=False)},
    ]

    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            response = _call_with_backoff(
                active_client,
                prompt_name=prompt_name,
                model=model,
                messages=messages,
                timeout=timeout,
            )
        except LLMInvalidJSONError as exc:
            last_error = exc
            log.warning(
                "LLM returned invalid JSON (prompt=%s attempt=%d/%d)", prompt_name, attempt + 1, max_retries + 1
            )
            if attempt < max_retries:
                messages.append(
                    {
                        "role": "user",
                        "content": "Your previous reply was not valid JSON. Return ONLY one complete, valid JSON "
                        "object matching the required structure. Keep text fields short.",
                    }
                )
            continue
        choices = getattr(response, "choices", None) or []
        raw_content = ""
        if choices:
            message = getattr(choices[0], "message", None)
            raw_content = getattr(message, "content", None) or ""

        try:
            if not raw_content.strip():
                raise ValueError("LLM returned an empty response")
            return schema.model_validate_json(raw_content)
        except (ValidationError, ValueError) as exc:
            last_error = exc
            log.warning(
                "LLM validation failed (prompt=%s attempt=%d/%d error=%s)",
                prompt_name,
                attempt + 1,
                max_retries + 1,
                type(exc).__name__,
            )
            if attempt < max_retries:
                if raw_content:
                    messages.append({"role": "assistant", "content": raw_content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your previous response failed JSON/schema validation with this error:\n"
                            f"{exc}\n"
                            "Fix the output and return ONLY valid JSON matching the required schema."
                        ),
                    }
                )

    raise LLMValidationError(
        f"LLM output for '{prompt_name}' failed validation after {max_retries + 1} attempts: {last_error}"
    )
