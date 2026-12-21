import pytest
from langchain_openai import AzureChatOpenAI, ChatOpenAI

from shared.config import Settings
from shared.llm import LLMConfigError, azure_v1_base_url, get_chat_model

AZURE = {
    "llm_provider": "azure_openai",
    "azure_openai_endpoint": "https://res.openai.azure.com/",
    "azure_openai_deployment": "gpt-dep",
    "azure_openai_api_key": "k",
}


def settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def test_azure_v1_endpoint_when_no_api_version():
    model = get_chat_model(settings(**AZURE, azure_openai_api_version=None))
    assert type(model) is ChatOpenAI
    assert model.model_name == "gpt-dep"
    assert model.openai_api_base == "https://res.openai.azure.com/openai/v1"


def test_azure_classic_when_api_version_set():
    model = get_chat_model(settings(**AZURE, azure_openai_api_version="2024-10-21"))
    assert isinstance(model, AzureChatOpenAI)


def test_openai_provider():
    model = get_chat_model(
        settings(llm_provider="openai", openai_model="gpt-5.4-mini", openai_api_key="k")
    )
    assert type(model) is ChatOpenAI and model.model_name == "gpt-5.4-mini"


def test_missing_settings_fail_with_clear_message():
    with pytest.raises(LLMConfigError, match="OPENAI_API_KEY"):
        get_chat_model(settings(llm_provider="openai", openai_model="m", openai_api_key=None))


@pytest.mark.parametrize(
    "endpoint",
    ["https://res.openai.azure.com", "https://res.openai.azure.com/",
     "https://res.openai.azure.com/openai/v1/"],
)  # fmt: skip
def test_v1_base_url_normalization(endpoint):
    assert azure_v1_base_url(endpoint) == "https://res.openai.azure.com/openai/v1"


def _rate_limit(message: str):
    import httpx
    import openai

    response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/x"))
    return openai.RateLimitError(message, response=response, body=None)


def test_describe_provider_error_unwraps_groups_and_causes():
    from shared.llm import describe_provider_error

    inner = _rate_limit("You have no credits remaining.")
    wrapped = RuntimeError("node failed")
    wrapped.__cause__ = inner
    group = ExceptionGroup("task group", [wrapped])
    assert "no credits" in describe_provider_error(group)
    assert "rate limiting" in describe_provider_error(_rate_limit("slow down"))
    assert describe_provider_error(ValueError("unrelated")) is None
