"""Azure OpenAI error handling: 429 rate limit, timeouts, 5xx, content filter; token usage."""
import httpx
import openai
import pytest

from app.llm import AzureLLM, ContentFilteredError, LLMUnavailableError, Usage

from conftest import FakeClient, chat_response, make_settings

REQ = httpx.Request("POST", "https://example.openai.azure.com/openai/deployments/chat-test/chat/completions")


def rate_limit(retry_after="2"):
    return openai.RateLimitError("Too Many Requests", response=httpx.Response(429, headers={"retry-after": retry_after},
                                                                               request=REQ), body=None)


def timeout():
    return openai.APITimeoutError(request=REQ)


def server_error():
    return openai.InternalServerError("Service Unavailable", response=httpx.Response(503, request=REQ), body=None)


def content_filter_400():
    return openai.BadRequestError("The response was filtered due to the prompt triggering Azure OpenAI's content "
                                  "management policy.", response=httpx.Response(400, request=REQ),
                                  body={"code": "content_filter", "message": "filtered",
                                        "innererror": {"code": "ResponsibleAIPolicyViolation"}})


def make(responses):
    sleeps = []
    llm = AzureLLM(make_settings(), client=FakeClient(responses), sleep=sleeps.append)
    return llm, sleeps


def call(llm, usage=None):
    return llm.chat([{"role": "user", "content": "hi"}], temperature=0.1, top_p=0.9, max_tokens=50, purpose="test",
                    usage=usage)


def test_429_is_retried_with_retry_after_then_succeeds():
    llm, sleeps = make([rate_limit("2"), rate_limit("1"), chat_response("ok")])
    result = call(llm)
    assert result.content == "ok"
    assert result.attempts == 3
    assert sleeps == [2.0, 1.0]  # honours Retry-After


def test_429_exhausted_returns_clear_error():
    llm, sleeps = make([rate_limit("0.1")] * 4)
    with pytest.raises(LLMUnavailableError) as exc:
        call(llm)
    assert exc.value.code == "AI_RATE_LIMITED" and exc.value.status_code == 429
    assert len(sleeps) == 3  # max_retries = 3


def test_timeout_retried_with_exponential_backoff():
    sleeps = []
    llm = AzureLLM(make_settings(llm_backoff_base_seconds=1.0), client=FakeClient([timeout(), timeout(),
                                                                                  chat_response("ok")]),
                   sleep=sleeps.append)
    assert call(llm).content == "ok"
    assert len(sleeps) == 2
    assert 1.0 <= sleeps[0] < 1.3 and 2.0 <= sleeps[1] < 2.3  # 1s, 2s (+ jitter)


def test_timeout_exhausted_maps_to_504():
    llm, _ = make([timeout()] * 4)
    with pytest.raises(LLMUnavailableError) as exc:
        call(llm)
    assert exc.value.status_code == 504 and exc.value.code == "AI_TIMEOUT"


def test_server_error_retried():
    llm, sleeps = make([server_error(), chat_response("ok")])
    assert call(llm).content == "ok" and len(sleeps) == 1


def test_prompt_content_filter_not_retried():
    llm, sleeps = make([content_filter_400(), chat_response("never")])
    with pytest.raises(ContentFilteredError) as exc:
        call(llm)
    assert exc.value.where == "prompt" and sleeps == []


def test_response_content_filter_detected():
    llm, _ = make([chat_response(None, finish="content_filter")])
    with pytest.raises(ContentFilteredError) as exc:
        call(llm)
    assert exc.value.where == "response"


def test_token_usage_read_from_api_usage_field():
    usage = Usage()
    llm, _ = make([chat_response("a", pt=100, ct=40), chat_response("b", pt=50, ct=10)])
    call(llm, usage)
    call(llm, usage)
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens, usage.llm_calls) == (150, 50, 200, 2)
    s = make_settings(price_input_per_1m=0.15, price_output_per_1m=0.60)
    assert usage.cost_usd(s) == pytest.approx(150 / 1e6 * 0.15 + 50 / 1e6 * 0.60)


def test_parameters_are_passed_to_azure():
    client = FakeClient([chat_response("{}")])
    llm = AzureLLM(make_settings(), client=client, sleep=lambda _: None)
    llm.chat([{"role": "user", "content": "x"}], temperature=0.0, top_p=0.5, max_tokens=77, json_mode=True,
             purpose="t")
    sent = client.completions.calls[0]
    assert sent["model"] == "chat-test" and sent["temperature"] == 0.0 and sent["top_p"] == 0.5
    assert sent["max_tokens"] == 77 and sent["response_format"] == {"type": "json_object"}


def test_embeddings_can_use_a_separate_azure_resource():
    same = AzureLLM(make_settings())
    assert same.embed_client is same.client  # default: one resource for chat + embeddings
    other = AzureLLM(make_settings(embedding_endpoint="https://emb-sweden.openai.azure.com/",
                                   embedding_api_key="k2"))
    assert other.embed_client is not other.client
    assert "emb-sweden" in str(other.embed_client.base_url)


def unsupported(param, code="unsupported_parameter"):
    return openai.BadRequestError(f"Unsupported {param}", response=httpx.Response(400, request=REQ),
                                  body={"code": code, "param": param, "message": f"'{param}' is not supported"})


def test_reasoning_model_parameters_are_adapted_once():
    client = FakeClient([unsupported("max_tokens"), unsupported("temperature", "unsupported_value"),
                         chat_response("ok"), chat_response("again")])
    llm = AzureLLM(make_settings(), client=client, sleep=lambda _: None)
    assert call(llm).content == "ok"
    sent = client.completions.calls[-1]
    assert "max_tokens" not in sent and sent["max_completion_tokens"] == 50
    assert "temperature" not in sent and "top_p" not in sent
    assert llm.sampling_supported is False
    call(llm)                                      # learned: next call needs no adaptation round-trips
    assert len(client.completions.calls) == 4
