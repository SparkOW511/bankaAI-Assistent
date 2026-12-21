"""Central, typed configuration loaded from environment variables / `.env`."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql://banka:banka_local_dev@localhost:5433/banka"
    test_database_url: str = "postgresql://banka:banka_local_dev@localhost:5433/banka_test"

    # LLM provider is swappable via .env (wired up in phase 3).
    llm_provider: Literal["azure_openai", "openai"] = "azure_openai"
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: SecretStr | None = None
    azure_openai_api_version: str | None = None
    azure_openai_deployment: str | None = None
    openai_api_key: SecretStr | None = None
    openai_model: str | None = None

    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"


@lru_cache
def get_settings() -> Settings:
    return Settings()
