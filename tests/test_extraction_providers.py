"""Providers: request building per capability, response formats, error mapping. The transport is faked."""

import json

import pytest

from app.extraction.errors import (
    ModelConfigError,
    ProviderAuthError,
    ProviderConnectionError,
    ProviderRateLimitError,
    ProviderRequestError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from app.extraction.providers import (
    AnthropicProvider,
    HttpResult,
    LlmMessage,
    LlmRequest,
    OpenAIChatProvider,
    create_provider,
)
from tests.extraction_helpers import hosted_config, make_config

REQUEST = LlmRequest(system="SYS", messages=[LlmMessage("user", "hello")], json_schema={"type": "object"})


class Recorder:
    def __init__(self, status=200, body=None, headers=None, error=None):
        self.result = HttpResult(status, headers or {}, body if isinstance(body, str) else json.dumps(body or {}))
        self.error, self.calls = error, []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, dict(headers), json.loads(body), timeout))
        if self.error:
            raise self.error
        return self.result


OPENAI_OK = {
    "model": "gpt-test-2025",
    "system_fingerprint": "fp_1",
    "choices": [{"message": {"content": '{"items": []}'}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 11, "completion_tokens": 7},
}


def test_openai_json_schema_request_and_response():
    transport = Recorder(body=OPENAI_OK)
    provider = OpenAIChatProvider(hosted_config(), "KEY", transport)
    response = provider.complete(REQUEST)
    url, headers, payload, timeout = transport.calls[0]
    assert url == "https://api.openai.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer KEY"
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["max_completion_tokens"] == 1024 and payload["temperature"] == 0.0
    assert payload["messages"][0] == {"role": "system", "content": "SYS"}
    assert timeout == 60.0
    assert (response.text, response.model, response.model_version) == ('{"items": []}', "gpt-test-2025", "fp_1")
    assert (response.input_tokens, response.output_tokens, response.finish_reason) == (11, 7, "stop")


def test_json_mode_prompt_only_and_unsupported_parameters():
    cases = {"json_mode": {"type": "json_object"}, "none": None}
    for mode, expected in cases.items():
        transport = Recorder(body=OPENAI_OK)
        OpenAIChatProvider(make_config(structured_output=mode), None, transport).complete(REQUEST)
        _, headers, payload, _ = transport.calls[0]
        assert payload.get("response_format") == expected
        assert "Authorization" not in headers  # local model, no key
        assert "max_tokens" in payload  # compatible servers use max_tokens

    transport = Recorder(body=OPENAI_OK)
    config = make_config(supports_temperature=False, extra_params={"seed": 1, "bad": 2}, unsupported_params=["bad"])
    OpenAIChatProvider(config, None, transport).complete(REQUEST)
    payload = transport.calls[0][2]
    assert "temperature" not in payload and payload["seed"] == 1 and "bad" not in payload


def test_anthropic_request_and_response_format():
    config = make_config(
        id="claude", provider="anthropic", deployment="hosted", api_key_env="ANTHROPIC_API_KEY",
        structured_output="none", model="claude-test",
    )
    body = {
        "model": "claude-test-1",
        "content": [{"type": "text", "text": '{"items": []}'}],
        "stop_reason": "max_tokens",
        "usage": {"input_tokens": 5, "output_tokens": 9},
    }
    transport = Recorder(body=body)
    response = AnthropicProvider(config, "KEY", transport).complete(REQUEST)
    url, headers, payload, _ = transport.calls[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "KEY" and "anthropic-version" in headers
    assert payload["system"] == "SYS" and payload["max_tokens"] == 1024 and "response_format" not in payload
    assert (response.text, response.model, response.finish_reason, response.output_tokens) == (
        '{"items": []}', "claude-test-1", "length", 9,
    )


@pytest.mark.parametrize(
    "status, headers, error",
    [
        (429, {"Retry-After": "7"}, ProviderRateLimitError),
        (401, {}, ProviderAuthError),
        (403, {}, ProviderAuthError),
        (504, {}, ProviderTimeoutError),
        (500, {}, ProviderConnectionError),
        (400, {}, ProviderRequestError),
    ],
)
def test_http_errors_map_to_provider_errors(status, headers, error):
    provider = OpenAIChatProvider(hosted_config(), "KEY", Recorder(status=status, body="nope", headers=headers))
    with pytest.raises(error) as raised:
        provider.complete(REQUEST)
    if status == 429:
        assert raised.value.retry_after == 7.0
    assert "KEY" not in str(raised.value)
    assert raised.value.retryable == (error not in (ProviderAuthError, ProviderRequestError))


@pytest.mark.parametrize(
    "body", ["not json", "[]", {"choices": []}, {"choices": [{"message": {"content": None}}]}, {"nothing": 1}]
)
def test_malformed_provider_responses(body):
    provider = OpenAIChatProvider(hosted_config(), "KEY", Recorder(body=body))
    with pytest.raises(ProviderResponseError):
        provider.complete(REQUEST)


def test_transport_failures_propagate():
    provider = OpenAIChatProvider(hosted_config(), "KEY", Recorder(error=ProviderTimeoutError("slow")))
    with pytest.raises(ProviderTimeoutError):
        provider.complete(REQUEST)


def test_factory_reads_the_key_from_the_environment_and_hides_it():
    provider = create_provider(hosted_config(), {"TEST_LLM_KEY": "top-secret"}, Recorder(body=OPENAI_OK))
    assert isinstance(provider, OpenAIChatProvider)
    assert "top-secret" not in repr(provider)
    with pytest.raises(ModelConfigError, match="TEST_LLM_KEY"):
        create_provider(hosted_config(), {})
    assert isinstance(create_provider(make_config(), {}), OpenAIChatProvider)  # local: no key needed


def test_bedrock_request_and_response_format():
    from app.extraction.providers import BedrockProvider

    config = make_config(id="bedrock-x", provider="bedrock", deployment="hosted", structured_output="none", model="us.some.model-v1:0")
    seen = []

    class FakeRuntime:
        def converse(self, **kwargs):
            seen.append(kwargs)
            return {
                "output": {"message": {"role": "assistant", "content": [{"text": '{"items": []}'}]}},
                "usage": {"inputTokens": 8, "outputTokens": 2},
                "stopReason": "max_tokens",
            }

    request = LlmRequest(
        system="SYS", messages=[LlmMessage("user", "hello"), LlmMessage("assistant", "bad"), LlmMessage("user", "fix")]
    )
    response = BedrockProvider(config, {}, FakeRuntime()).complete(request)
    sent = seen[0]
    assert sent["modelId"] == "us.some.model-v1:0" and sent["system"] == [{"text": "SYS"}]
    assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user"]
    assert sent["inferenceConfig"] == {"maxTokens": config.max_output_tokens, "temperature": 0.0}
    assert (response.text, response.input_tokens, response.output_tokens, response.finish_reason) == ('{"items": []}', 8, 2, "length")

    class EmptyRuntime:
        def converse(self, **kwargs):
            return {"output": {"message": {"content": []}}}

    with pytest.raises(ProviderResponseError):
        BedrockProvider(config, {}, EmptyRuntime()).complete(request)
    with pytest.raises(ValueError, match="no JSON mode"):
        make_config(provider="bedrock", deployment="hosted", structured_output="json_mode")


def test_bedrock_errors_are_mapped_and_a_profile_is_required():
    from botocore.exceptions import ClientError

    from app.extraction.providers import BedrockProvider

    config = make_config(id="bedrock-x", provider="bedrock", deployment="hosted", structured_output="none", model="m")

    def failing(code):
        class Runtime:
            def converse(self, **kwargs):
                raise ClientError({"Error": {"Code": code, "Message": "nope"}}, "Converse")

        return BedrockProvider(config, {}, Runtime())

    for code, expected in [
        ("ThrottlingException", ProviderRateLimitError),
        ("ExpiredTokenException", ProviderAuthError),
        ("ModelTimeoutException", ProviderTimeoutError),
        ("ServiceUnavailableException", ProviderConnectionError),
        ("ValidationException", ProviderRequestError),
    ]:
        with pytest.raises(expected):
            failing(code).complete(REQUEST)
    with pytest.raises(ModelConfigError, match="AWS_PROFILE"):
        config.check_ready({})
    config.check_ready({"AWS_PROFILE": "dev"})
    assert isinstance(create_provider(config, {"AWS_PROFILE": "dev"}), BedrockProvider)


def _validation_error(message):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": "ValidationException", "Message": message}}, "Converse")


class _RefusingRuntime:
    """Refuses each field in `refusals` once it is present, with the message Bedrock gives for it."""

    OK = {"output": {"message": {"content": [{"text": "pong"}]}}, "usage": {"inputTokens": 1, "outputTokens": 1}, "stopReason": "end_turn"}

    def __init__(self, refusals):
        self.refusals, self.seen = refusals, []

    def converse(self, **kwargs):
        self.seen.append(kwargs)
        sent = {"temperature": "temperature" in kwargs["inferenceConfig"], "topP": "topP" in kwargs["inferenceConfig"], "system": "system" in kwargs}
        for field, message in self.refusals.items():
            if sent[field]:
                raise _validation_error(message)
        return self.OK


def test_bedrock_drops_a_field_the_model_refuses_and_remembers_it():
    from app.extraction.providers import BedrockProvider

    config = make_config(id="bedrock-astra", provider="bedrock", deployment="hosted", structured_output="none", model="us.test.astra-refuses-temperature")
    runtime = _RefusingRuntime({"temperature": "This model doesn't support the temperature field. Remove temperature and try again."})
    response = BedrockProvider(config, {}, runtime).complete(REQUEST)
    assert response.text == "pong" and response.extra == {"omitted_fields": ["temperature"]}
    assert "temperature" in runtime.seen[0]["inferenceConfig"] and "temperature" not in runtime.seen[1]["inferenceConfig"]
    assert runtime.seen[1]["inferenceConfig"] == {"maxTokens": config.max_output_tokens}

    # the next provider for the same model starts without the field: one call, no wasted round trip
    again = _RefusingRuntime({"temperature": "This model doesn't support the temperature field."})
    BedrockProvider(config, {}, again).complete(REQUEST)
    assert len(again.seen) == 1 and "temperature" not in again.seen[0]["inferenceConfig"]


def test_bedrock_drops_a_sampling_parameter_the_model_calls_deprecated():
    from app.extraction.providers import BedrockProvider

    config = make_config(id="bedrock-deprecated", provider="bedrock", deployment="hosted", structured_output="none", model="us.test.temperature-deprecated")
    runtime = _RefusingRuntime({"temperature": "The model returned the following errors: `temperature` is deprecated for this model."})
    response = BedrockProvider(config, {}, runtime).complete(REQUEST)
    assert response.text == "pong" and response.extra == {"omitted_fields": ["temperature"]}
    assert "temperature" not in runtime.seen[-1]["inferenceConfig"]


def test_bedrock_adapts_to_models_without_system_prompts_or_with_one_sampling_parameter():
    from app.extraction.providers import BedrockProvider

    base = dict(provider="bedrock", deployment="hosted", structured_output="none")
    no_system = make_config(id="bedrock-a", model="test.no-system-prompt", **base)
    runtime = _RefusingRuntime({"system": "This model doesn't support system messages."})
    BedrockProvider(no_system, {}, runtime).complete(REQUEST)
    assert "system" not in runtime.seen[1]
    assert runtime.seen[1]["messages"][0]["content"][0]["text"] == "SYS\n\nhello"

    both = make_config(id="bedrock-b", model="test.one-sampling-parameter", top_p=0.9, **base)
    runtime = _RefusingRuntime({"topP": "`temperature` and `top_p` cannot both be specified for this model. Please use only one."})
    BedrockProvider(both, {}, runtime).complete(REQUEST)
    assert runtime.seen[1]["inferenceConfig"] == {"maxTokens": both.max_output_tokens, "temperature": 0.0}


def test_bedrock_other_validation_errors_are_not_retried():
    from app.extraction.providers import BedrockProvider

    config = make_config(id="bedrock-c", provider="bedrock", deployment="hosted", structured_output="none", model="test.other-validation-error")

    class Runtime:
        calls = 0

        def converse(self, **kwargs):
            self.calls += 1
            raise _validation_error("The provided model identifier is invalid.")

    runtime = Runtime()
    with pytest.raises(ProviderRequestError):
        BedrockProvider(config, {}, runtime).complete(REQUEST)
    assert runtime.calls == 1


def test_bedrock_models_are_discovered_for_the_model_menu():
    from app.extraction.bedrock import list_bedrock_models

    class FakeBedrock:
        def list_foundation_models(self, **kwargs):
            assert kwargs == {"byOutputModality": "TEXT"}
            return {"modelSummaries": [
                {"modelId": "amazon.direct-v1:0", "modelName": "Direct", "providerName": "Amazon",
                 "inputModalities": ["TEXT"], "inferenceTypesSupported": ["ON_DEMAND"]},
                {"modelId": "anthropic.profiled-v1:0", "modelName": "Profiled", "providerName": "Anthropic",
                 "inputModalities": ["TEXT"], "inferenceTypesSupported": ["INFERENCE_PROFILE"]},
                {"modelId": "anthropic.no-profile-v1:0", "modelName": "Unusable", "providerName": "Anthropic",
                 "inputModalities": ["TEXT"], "inferenceTypesSupported": ["INFERENCE_PROFILE"]},
            ]}

        def list_inference_profiles(self, **kwargs):
            arn = "arn:aws:bedrock:us-west-2::foundation-model/anthropic.profiled-v1:0"
            return {"inferenceProfileSummaries": [
                {"inferenceProfileId": "global.anthropic.profiled-v1:0", "status": "ACTIVE", "models": [{"modelArn": arn}]},
                {"inferenceProfileId": "us.anthropic.profiled-v1:0", "status": "ACTIVE", "models": [{"modelArn": arn}]},
            ]}

    configs = list_bedrock_models(FakeBedrock())
    assert [(c.id, c.model) for c in configs] == [
        ("bedrock-amazon.direct-v1-0", "amazon.direct-v1:0"),
        ("bedrock-us.anthropic.profiled-v1-0", "us.anthropic.profiled-v1:0"),
    ]
    assert all(c.provider == "bedrock" and c.api_key_env is None for c in configs)


def test_bedrock_discovery_falls_back_to_the_region_prefix_when_profiles_cannot_be_listed():
    from app.extraction.bedrock import list_bedrock_models

    class DeniedProfiles:
        def list_foundation_models(self, **kwargs):
            return {"modelSummaries": [
                {"modelId": "anthropic.profiled-v1:0", "modelName": "P", "providerName": "Anthropic",
                 "inputModalities": ["TEXT"], "inferenceTypesSupported": ["INFERENCE_PROFILE"]},
                {"modelId": "cohere.rerank-v3-5:0", "modelName": "R", "providerName": "Cohere",
                 "inputModalities": ["TEXT"], "inferenceTypesSupported": ["ON_DEMAND"]},
            ]}

        def list_inference_profiles(self, **kwargs):
            raise RuntimeError("AccessDenied")

    assert [c.model for c in list_bedrock_models(DeniedProfiles(), "us-west-2")] == ["us.anthropic.profiled-v1:0"]
    assert list_bedrock_models(DeniedProfiles(), "eu-west-1") == []


def test_bedrock_models_are_listed_from_most_expensive_to_lightest():
    from app.extraction.bedrock import list_bedrock_models

    def summary(model_id):
        return {"modelId": model_id, "modelName": model_id, "providerName": "X", "inputModalities": ["TEXT"], "inferenceTypesSupported": ["ON_DEMAND"]}

    class Fake:
        def list_foundation_models(self, **kwargs):
            ids = ["amazon.nova-micro-v1:0", "anthropic.claude-haiku-4-5-v1:0", "anthropic.claude-opus-5", "anthropic.claude-sonnet-5"]
            return {"modelSummaries": [summary(i) for i in ids]}

        def list_inference_profiles(self, **kwargs):
            return {"inferenceProfileSummaries": []}

    assert [c.model for c in list_bedrock_models(Fake())] == [
        "anthropic.claude-opus-5", "anthropic.claude-sonnet-5", "anthropic.claude-haiku-4-5-v1:0", "amazon.nova-micro-v1:0",
    ]
