"""Chat model factory. The provider is chosen in `.env` (LLM_PROVIDER).

Supported:
  * azure_openai, v1 endpoint (default when AZURE_OPENAI_API_VERSION is empty):
    the OpenAI-compatible `https://<resource>.openai.azure.com/openai/v1/` API, called
    through ChatOpenAI with `model` = deployment name. No api-version needed.
  * azure_openai, classic API (when AZURE_OPENAI_API_VERSION is set): AzureChatOpenAI.
  * openai: ChatOpenAI against api.openai.com.
"""

from langchain_core.language_models import BaseChatModel

from shared.config import Settings, get_settings


class LLMConfigError(RuntimeError):
    pass


def _require(value, name: str):
    if not value:
        raise LLMConfigError(f"{name} is not set; see .env.example")
    return value


def azure_v1_base_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    return base if base.endswith("/openai/v1") else f"{base}/openai/v1"


def get_chat_model(settings: Settings | None = None) -> BaseChatModel:
    s = settings or get_settings()
    if s.llm_provider == "azure_openai":
        endpoint = _require(s.azure_openai_endpoint, "AZURE_OPENAI_ENDPOINT")
        deployment = _require(s.azure_openai_deployment, "AZURE_OPENAI_DEPLOYMENT")
        api_key = _require(s.azure_openai_api_key, "AZURE_OPENAI_API_KEY")
        if not s.azure_openai_api_version:
            from langchain_openai import ChatOpenAI

            return ChatOpenAI(
                model=deployment,
                base_url=azure_v1_base_url(endpoint),
                api_key=api_key,
                temperature=0,
                max_retries=2,
            )
        from langchain_openai import AzureChatOpenAI

        return AzureChatOpenAI(
            azure_endpoint=endpoint,
            azure_deployment=deployment,
            api_version=s.azure_openai_api_version,
            api_key=api_key,
            temperature=0,
            max_retries=2,
        )
    if s.llm_provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=_require(s.openai_model, "OPENAI_MODEL"),
            api_key=_require(s.openai_api_key, "OPENAI_API_KEY"),
            temperature=0,
            max_retries=2,
        )
    raise LLMConfigError(f"unsupported LLM_PROVIDER {s.llm_provider!r}")


def describe_provider_error(exc: BaseException) -> str | None:
    """A short, user-facing description of an LLM provider failure, or None if `exc` is not
    one. Walks exception groups and causes (anyio/LangGraph wrap the original error)."""
    import openai

    pending = [exc]
    while pending:
        e = pending.pop()
        if isinstance(e, BaseExceptionGroup):
            pending.extend(e.exceptions)
            continue
        if isinstance(e, openai.RateLimitError):
            body = str(e)
            if "credits" in body or "quota" in body:
                return "the LLM provider rejected the request: no credits/quota left on the account"
            return "the LLM provider is rate limiting requests; try again shortly"
        if isinstance(e, openai.AuthenticationError):
            return "the LLM provider rejected the API key (check .env)"
        if isinstance(e, openai.APIConnectionError):
            return "could not reach the LLM provider (network)"
        if isinstance(e, openai.APIError):
            return f"the LLM provider returned an error: {type(e).__name__}"
        if e.__cause__ is not None:
            pending.append(e.__cause__)
    return None
