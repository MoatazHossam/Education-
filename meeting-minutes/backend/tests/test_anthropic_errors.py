"""Claude API errors reach the person as messages they can act on (observed on a new account:
a valid key, no credit, and the page said only that the language model had failed)."""

import anthropic
import httpx
import pytest

from mahdar.pipeline.llm import LlmError, LlmRequest
from mahdar.pipeline.llm.anthropic_provider import AnthropicClient
from mahdar.pipeline.orchestrator import _llm_message

CREDIT = "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits."


def _bad_request(message: str) -> anthropic.BadRequestError:
    response = httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    return anthropic.BadRequestError(
        message,
        response=response,
        body={"type": "error", "error": {"type": "invalid_request_error", "message": message}},
    )


def _client(monkeypatch, exc: Exception) -> AnthropicClient:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    c = AnthropicClient(model="claude-opus-5-5")

    def stream(*args, **kwargs):
        raise exc

    monkeypatch.setattr(c.client.beta.messages, "stream", stream)
    monkeypatch.setattr(c.client.messages, "stream", stream)
    return c


REQ = LlmRequest(stage="analysis", system="s", user="u", schema={"type": "object"}, max_tokens=100)


def test_no_credit_is_its_own_error_with_an_arabic_next_step(monkeypatch):
    with pytest.raises(LlmError) as err:
        _client(monkeypatch, _bad_request(CREDIT)).generate_json(REQ)
    assert err.value.kind == "billing" and not err.value.retryable
    msg = _llm_message(err.value)
    assert "رصيد" in msg and "Plans & Billing" in msg and "استئناف المعالجة" in msg


def test_other_bad_requests_keep_the_api_message_for_the_log(monkeypatch):
    with pytest.raises(LlmError) as err:
        _client(monkeypatch, _bad_request("output_config.format.schema: unsupported keyword")).generate_json(REQ)
    assert err.value.kind == "bad_request" and "unsupported keyword" in str(err.value)
