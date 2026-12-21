"""Central, typed configuration loaded from environment variables / `.env`."""

from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_LOCAL = "localhost:5433"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Admin/owner connection: schema management and seeding only.
    database_url: str = f"postgresql://banka:banka_local_dev@{_LOCAL}/banka"
    test_database_name: str = "banka_test"

    # Least-privilege application roles (see shared/db/grants.sql).
    mcp_reader_database_url: str = f"postgresql://bank_mcp_reader:reader_local_dev@{_LOCAL}/banka"
    mcp_writer_database_url: str = f"postgresql://bank_mcp_writer:writer_local_dev@{_LOCAL}/banka"
    approver_database_url: str = f"postgresql://bank_approver:approver_local_dev@{_LOCAL}/banka"
    # LangGraph checkpoints, in their own `agent` schema owned by this role.
    agent_state_database_url: str = f"postgresql://bank_agent:agent_local_dev@{_LOCAL}/banka"

    # "Today" for relative periods (this_month, last_30_days, ...). Pinned to the seed's
    # default as-of date so demos and evals are reproducible. Unset to use the real date.
    reference_date: date | None = date(2026, 12, 20)

    # Payment guardrails enforced by the MCP server.
    max_payment_amount: Decimal = Decimal("5000.00")

    # External data
    ecb_rates_url: str = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
    ecb_cache_ttl_seconds: int = 3600
    # Dotted path "module:Class" of the FuelPriceForecaster implementation.
    fuel_forecaster: str = "mcp_server.fuel:SampleDataForecaster"

    # MCP over HTTP, used in the cloud deployment. With MCP_SERVER_URL unset the agent
    # spawns the server itself over stdio (local default).
    mcp_server_url: str | None = None
    # Shared bearer token between agent and MCP server; required by the HTTP server.
    mcp_auth_token: SecretStr | None = None
    # Comma-separated Host header values the HTTP server accepts (DNS-rebinding
    # protection). Empty: only localhost names.
    mcp_allowed_hosts: str = ""

    # Public demo protection for the Streamlit UI. Unset = off (local development).
    ui_password: SecretStr | None = None
    ui_max_messages_per_session: int | None = None
    # Across all sessions of one UI process, a cap on the LLM bill.
    ui_max_messages_per_hour: int | None = None

    # Agent loop limits
    agent_max_tool_steps: int = 6

    # LLM provider is swappable via .env.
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
    # Tag traces by environment (e.g. "dev", "eval") to keep evals apart from demos.
    langfuse_environment: str = "dev"

    def for_database(self, dbname: str) -> "Settings":
        """Same credentials, different database (used to point everything at banka_test)."""
        from shared.db import with_dbname

        return self.model_copy(
            update={
                "database_url": with_dbname(self.database_url, dbname),
                "mcp_reader_database_url": with_dbname(self.mcp_reader_database_url, dbname),
                "mcp_writer_database_url": with_dbname(self.mcp_writer_database_url, dbname),
                "approver_database_url": with_dbname(self.approver_database_url, dbname),
                "agent_state_database_url": with_dbname(self.agent_state_database_url, dbname),
            }
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
