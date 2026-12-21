# One image, three roles (chosen by the command):
#   banka-mcp --transport streamable-http --host 0.0.0.0     MCP server (default)
#   streamlit run ui/app.py ...                               agent + UI
#   seed-db                                                   demo database reset
# No secrets are baked in: configuration comes from environment variables at runtime
# (see .dockerignore, and deploy/azure for where they come from in the cloud).

FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev

FROM python:3.12-slim-bookworm
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=build /app /app
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none
USER 10001
EXPOSE 8000 8501
CMD ["banka-mcp", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
