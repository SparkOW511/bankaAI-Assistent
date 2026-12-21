"""Chat model factory. The provider is chosen in `.env` (LLM_PROVIDER)."""

from langchain_core.language_models import BaseChatModel

from shared.config import Settings, get_settings


class LLMConfigError(RuntimeError):
    pass


def _require(value, name: str):
    if not value:
        raise LLMConfigError(f"{name} is not set; see .env.example")
    return value


def get_chat_model(settings: Settings | None = None) -> BaseChatModel:
    s = settings or get_settings()
    if s.llm_provider == "azure_openai":
        from langchain_openai import AzureChatOpenAI

        return AzureChatOpenAI(
            azure_endpoint=_require(s.azure_openai_endpoint, "AZURE_OPENAI_ENDPOINT"),
            azure_deployment=_require(s.azure_openai_deployment, "AZURE_OPENAI_DEPLOYMENT"),
            api_version=_require(s.azure_openai_api_version, "AZURE_OPENAI_API_VERSION"),
            api_key=_require(s.azure_openai_api_key, "AZURE_OPENAI_API_KEY"),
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
