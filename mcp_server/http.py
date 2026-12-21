"""The MCP server over streamable HTTP, for running it as its own service (Azure).

    MCP_AUTH_TOKEN=... uv run banka-mcp --transport streamable-http --host 0.0.0.0

Design:
  * Stateless: every request is handled on its own, with no in-memory MCP sessions. A
    restart or scale-to-zero therefore never strands the agent's long-lived client.
  * Database pools and the ECB cache are opened once per process (`open_app_context`),
    not per request.
  * Every MCP request must carry `Authorization: Bearer <MCP_AUTH_TOKEN>`. The network
    already keeps the server internal; the token means that being inside the network is
    not enough to move money (defence in depth). `/healthz` is the only open path and
    returns nothing but "ok".
  * The Host header is checked against MCP_ALLOWED_HOSTS (DNS-rebinding protection).
"""

import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_server.server import AppContext, build_server, open_app_context
from shared.config import Settings

HEALTH_PATH = "/healthz"
_LOCAL_HOSTS = ["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"]


class BearerTokenMiddleware:
    """Reject any HTTP request without the exact bearer token (constant-time compare)."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        if not token:
            raise ValueError("bearer token must not be empty")
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            supplied = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self._expected):
                response = JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def allowed_hosts(settings: Settings) -> list[str]:
    configured = [h.strip() for h in settings.mcp_allowed_hosts.split(",") if h.strip()]
    return _LOCAL_HOSTS + configured


def build_http_app(settings: Settings) -> Starlette:
    if settings.mcp_auth_token is None or not settings.mcp_auth_token.get_secret_value():
        raise SystemExit("MCP_AUTH_TOKEN must be set to serve MCP over HTTP")

    shared: dict[str, AppContext] = {}
    mcp = build_server(
        settings,
        context=lambda: shared["app"],
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=allowed_hosts(settings)
        ),
    )
    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with open_app_context(settings) as app:
            shared["app"] = app
            async with mcp.session_manager.run():
                yield

    async def health(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return Starlette(
        routes=[
            Route(HEALTH_PATH, health, methods=["GET"]),
            Mount(
                "/",
                app=BearerTokenMiddleware(mcp_app, settings.mcp_auth_token.get_secret_value()),
            ),
        ],
        lifespan=lifespan,
    )
