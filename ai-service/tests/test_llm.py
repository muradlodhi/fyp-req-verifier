"""Unit tests for ai-service/llm.py using a fake OpenAI-compatible client (no network)."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from openai import APITimeoutError, RateLimitError

import llm
from schemas import RequirementList


def _fake_response(content: str) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class FakeCompletions:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        # Snapshot messages because run_llm mutates the list across retries.
        snapshot = dict(kwargs)
        snapshot["messages"] = [dict(m) for m in kwargs["messages"]]
        self.calls.append(snapshot)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return _fake_response(outcome)


class FakeClient:
    def __init__(self, outcomes: list[object]) -> None:
        self.completions = FakeCompletions(outcomes)
        self.chat = SimpleNamespace(completions=self.completions)


@pytest.fixture(autouse=True)
def _no_shared_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    # The rate-limit pause is shared module state; one test's 429 must not delay the next.
    monkeypatch.setattr(llm, "_pause_until", 0.0)
    monkeypatch.setattr(llm, "_budget", llm._TokenBudget())
    monkeypatch.delenv("LLM_TOKENS_PER_MINUTE", raising=False)


@pytest.fixture
def llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "test-secret-key-12345")
    monkeypatch.setenv("LLM_MODEL", "test-model-v1")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)


def _valid_payload() -> str:
    return json.dumps(
        {
            "summary": "Brief specifies user login.",
            "assumptions": ["Email is unique."],
            "requirements": [
                {
                    "id": "REQ-001",
                    "source_quote": "Users must log in with email.",
                    "chunk_id": "c001",
                    "text": "The system shall authenticate users via email.",
                    "type": "functional",
                    "priority": "must",
                    "ambiguities": [],
                    "clarifying_questions": [],
                    "assumptions": [],
                    "verification_method": "test",
                    "status": "clear",
                    "version": 1,
                }
            ],
        }
    )


def test_run_llm_valid_json_passes(llm_env) -> None:
    client = FakeClient([_valid_payload()])
    result = llm.run_llm("summarizer_v1", {"raw_text": "Users must log in with email."}, RequirementList, client=client)
    assert isinstance(result, RequirementList)
    assert result.requirements[0].id == "REQ-001"
    assert len(client.completions.calls) == 1
    call = client.completions.calls[0]
    assert call["model"] == "test-model-v1"
    assert call["response_format"] == {"type": "json_object"}


def test_run_llm_invalid_json_retries_with_validation_error(llm_env) -> None:
    client = FakeClient(["not valid json {", _valid_payload()])
    result = llm.run_llm(
        "summarizer_v1",
        {"raw_text": "Users must log in with email."},
        RequirementList,
        max_retries=2,
        client=client,
    )
    assert isinstance(result, RequirementList)
    assert len(client.completions.calls) == 2
    retry_messages = client.completions.calls[1]["messages"]
    assert retry_messages[-2] == {"role": "assistant", "content": "not valid json {"}
    assert retry_messages[-1]["role"] == "user"
    assert "validation" in retry_messages[-1]["content"].lower()


def test_run_llm_schema_mismatch_retries_and_adds_field_error(llm_env) -> None:
    bad_schema = json.dumps({"summary": "Missing requirements field?", "requirements": [{"id": "REQ-1"}]})
    client = FakeClient([bad_schema, _valid_payload()])
    result = llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, max_retries=1, client=client)
    assert len(result.requirements) == 1
    assert len(client.completions.calls) == 2
    assert "source_quote" in client.completions.calls[1]["messages"][-1]["content"]


def test_run_llm_repeated_failure_raises_llm_output_error(llm_env) -> None:
    client = FakeClient(["bad1", "bad2", "bad3"])
    with pytest.raises(llm.LLMOutputError, match="failed validation after 3 attempts"):
        llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, max_retries=2, client=client)
    assert len(client.completions.calls) == 3


def test_run_llm_missing_env_vars_raises_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("LLM_MODEL", "test-model")
    with pytest.raises(llm.LLMConfigError, match="LLM_API_KEY"):
        llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=FakeClient([]))

    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    with pytest.raises(llm.LLMConfigError, match="LLM_MODEL"):
        llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=FakeClient([]))


def test_run_llm_missing_prompt_raises_clear_error(llm_env) -> None:
    with pytest.raises(llm.LLMConfigError, match="Prompt file not found"):
        llm.run_llm("nonexistent_prompt_v99", {"raw_text": "hello"}, RequirementList, client=FakeClient([]))


def test_run_llm_handles_rate_limit_with_backoff(llm_env, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(s))

    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    resp = httpx.Response(429, request=req)
    rate_err = RateLimitError("rate limited", response=resp, body=None)

    client = FakeClient([rate_err, _valid_payload()])
    result = llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert len(result.requirements) == 1
    assert sleeps == [1.0]
    assert len(client.completions.calls) == 2


def test_run_llm_timeout_raises_llm_output_error(llm_env) -> None:
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    # Every attempt times out: the first try plus MAX_TIMEOUT_RETRIES more, then a clear error.
    client = FakeClient([APITimeoutError(request=req)] * (llm.MAX_TIMEOUT_RETRIES + 1))
    with pytest.raises(llm.LLMOutputError, match="timed out"):
        llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert len(client.completions.calls) == llm.MAX_TIMEOUT_RETRIES + 1


def test_run_llm_retries_a_timed_out_request(llm_env) -> None:
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    client = FakeClient([APITimeoutError(request=req), _valid_payload()])
    result = llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert len(result.requirements) == 1
    assert len(client.completions.calls) == 2


def test_token_budget_waits_instead_of_overrunning_the_per_minute_limit(monkeypatch) -> None:
    clock = {"t": 0.0}
    sleeps: list[float] = []

    def fake_sleep(s: float) -> None:
        sleeps.append(s)
        clock["t"] += s

    monkeypatch.setattr(llm.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(llm.time, "sleep", fake_sleep)
    budget = llm._TokenBudget()
    assert budget.acquire(5000) == (None, 0.0)  # no limit known yet: no waiting

    budget.learn_limit(8000)
    first, waited = budget.acquire(5000)
    assert waited == 0.0
    clock["t"] = 10.0
    second, waited = budget.acquire(5000)  # 5000 + 5000 > 8000: wait until the first leaves the window
    assert waited == pytest.approx(50.0)
    assert clock["t"] == pytest.approx(60.0)

    budget.settle(second, 1000)  # it really used only 1000 tokens
    third, waited = budget.acquire(5000)  # 1000 + 5000 fits
    assert waited == 0.0


def test_429_teaches_the_budget_its_limit(llm_env, monkeypatch) -> None:
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    headers = {"retry-after": "1", "x-ratelimit-limit-tokens": "8000"}
    client = FakeClient([_status_error(429, headers=headers), _valid_payload()])
    llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert llm._budget.limit == 8000


def test_env_sets_the_token_limit(monkeypatch) -> None:
    monkeypatch.setenv("LLM_TOKENS_PER_MINUTE", "12000")
    assert llm._TokenBudget().limit == 12000


def test_run_llm_never_logs_api_key_or_document_text(llm_env, caplog: pytest.LogCaptureFixture) -> None:
    secret_doc = "CONFIDENTIAL_DOC_BODY_SHOULD_NEVER_APPEAR_IN_LOGS"
    client = FakeClient(["not json", "still not json"])
    with caplog.at_level(logging.DEBUG, logger="llm"):
        with pytest.raises(llm.LLMOutputError):
            llm.run_llm("summarizer_v1", {"raw_text": secret_doc}, RequirementList, max_retries=1, client=client)
    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "test-secret-key-12345" not in combined
    assert secret_doc not in combined


def _status_error(status: int, body: dict | None = None, headers: dict | None = None):
    from openai import APIStatusError, BadRequestError

    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    resp = httpx.Response(status, request=req, headers=headers or {})
    cls = {400: BadRequestError, 429: RateLimitError}.get(status, APIStatusError)
    return cls("provider error", response=resp, body=body)


def test_run_llm_honours_retry_after_header(llm_env, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(s))
    client = FakeClient([_status_error(429, headers={"retry-after": "7"}), _valid_payload()])
    llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert sleeps == [7.0]


def test_run_llm_retries_provider_invalid_json_400(llm_env) -> None:
    bad = _status_error(400, body={"code": "json_validate_failed", "message": "Failed to generate JSON"})
    client = FakeClient([bad, _valid_payload()])
    result = llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert len(result.requirements) == 1
    assert "not valid JSON" in client.completions.calls[1]["messages"][-1]["content"]


def test_run_llm_invalid_json_400_every_time_raises_validation_error(llm_env) -> None:
    bad = _status_error(400, body={"code": "json_validate_failed"})
    client = FakeClient([bad, bad, bad])
    with pytest.raises(llm.LLMValidationError):
        llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)


def test_run_llm_other_400_reports_status_and_code(llm_env) -> None:
    client = FakeClient([_status_error(400, body={"code": "model_decommissioned"})])
    with pytest.raises(llm.LLMOutputError, match=r"HTTP 400, model_decommissioned"):
        llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)


def test_run_llm_413_raises_too_large(llm_env) -> None:
    client = FakeClient([_status_error(413)])
    with pytest.raises(llm.LLMRequestTooLargeError):
        llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)


# ---- speed: reasoning effort, shared rate-limit pause, timing logs ----
@pytest.mark.parametrize(
    "model,env,expected",
    [
        ("openai/gpt-oss-120b", None, "low"),  # reasoning model: low by default
        ("llama-3.3-70b-versatile", None, None),  # not a reasoning model: send nothing
        ("openai/gpt-oss-120b", "high", "high"),
        ("llama-3.3-70b-versatile", "medium", "medium"),
        ("openai/gpt-oss-120b", "default", None),  # opt out: provider default
    ],
)
def test_reasoning_effort_choice(monkeypatch, model, env, expected) -> None:
    if env is None:
        monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)
    else:
        monkeypatch.setenv("LLM_REASONING_EFFORT", env)
    assert llm.reasoning_effort(model) == expected


def test_reasoning_effort_is_sent_only_when_chosen(llm_env, monkeypatch) -> None:
    client = FakeClient([_valid_payload()])
    llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert "reasoning_effort" not in client.completions.calls[0]

    monkeypatch.setenv("LLM_MODEL", "openai/gpt-oss-120b")
    client = FakeClient([_valid_payload()])
    llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert client.completions.calls[0]["reasoning_effort"] == "low"


def test_rate_limit_pauses_the_next_call_too(llm_env, monkeypatch) -> None:
    clock = {"t": 100.0}
    sleeps: list[float] = []

    def fake_sleep(s: float) -> None:
        sleeps.append(s)

    monkeypatch.setattr(llm.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(llm.time, "sleep", fake_sleep)

    # First call: 429 with retry-after 10. Its own retry sleeps 10 s.
    client = FakeClient([_status_error(429, headers={"retry-after": "10"}), _valid_payload()])
    llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert sleeps == [10.0]

    # Another call 3 s later (e.g. a parallel batch) waits out the remaining 7 s first.
    clock["t"] += 3
    client = FakeClient([_valid_payload()])
    llm.run_llm("summarizer_v1", {"raw_text": "hello"}, RequirementList, client=client)
    assert sleeps == [10.0, 7.0]


def test_rate_limit_log_shows_provider_limits_but_no_secrets(llm_env, monkeypatch, caplog) -> None:
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    headers = {"retry-after": "1", "x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "0"}
    client = FakeClient([_status_error(429, headers=headers), _valid_payload()])
    with caplog.at_level(logging.INFO, logger="llm"):
        llm.run_llm("summarizer_v1", {"raw_text": "SECRET_DOC_TEXT"}, RequirementList, client=client)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "limit-tokens=8000" in text and "remaining-tokens=0" in text
    assert "took" in text  # timing line for the successful call
    assert "SECRET_DOC_TEXT" not in text and "test-secret-key-12345" not in text
