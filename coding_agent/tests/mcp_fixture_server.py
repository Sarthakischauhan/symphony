"""A real MCP server for the MCP tests, built on the official SDK.

    python mcp_fixture_server.py stdio
    python mcp_fixture_server.py sse <port>
    python mcp_fixture_server.py http <port> [bearer-token]
    python mcp_fixture_server.py oauth <port>

``http`` with a token answers 401 to any request without
``Authorization: Bearer <token>``. ``oauth`` is streamable HTTP behind the
SDK's own OAuth authorization server (discovery, dynamic registration, PKCE)
with an in-memory provider that approves every authorize request at once.
"""

from __future__ import annotations

import base64
import sys

from mcp.server.mcpserver import Context, Image, MCPServer

# 1x1 transparent PNG.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

server = MCPServer("fixture", instructions="Fixture server for Symphony tests.", version="9.9.9")


@server.tool(description="Echo text back.\nSecond line of detail.")
def echo(text: str) -> str:
    return f"echo: {text}"


@server.tool(description="Add two integers.", annotations={"readOnlyHint": True})
def add(a: int, b: int) -> int:
    return a + b


@server.tool(description="Return a tiny PNG.")
def pixel() -> Image:
    return Image(data=PNG, format="png")


@server.tool(description="Always fails.")
def explode() -> str:
    raise ValueError("kaboom")


@server.tool(description="Write to stderr and return.")
def noisy() -> str:
    print("noisy wrote this", file=sys.stderr, flush=True)
    return "quiet"


@server.tool(description="Register a new tool and announce the list change.")
async def grow(ctx: Context) -> str:
    def extra(x: str) -> str:
        return x.upper()

    server.add_tool(extra, name="extra", description="Added at runtime.")
    # The legacy notification most servers in the wild send.
    await ctx.session.send_tool_list_changed()
    return "grown"


class AutoApproveProvider:
    """In-memory ``OAuthAuthorizationServerProvider`` that approves every request."""

    def __init__(self) -> None:
        self.clients: dict = {}
        self.codes: dict = {}
        self.tokens: dict = {}
        self.refresh: dict = {}

    async def get_client(self, client_id):  # type: ignore[no-untyped-def]
        return self.clients.get(client_id)

    async def register_client(self, client_info):  # type: ignore[no-untyped-def]
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client, params):  # type: ignore[no-untyped-def]
        import secrets
        import time

        from mcp.server.auth.provider import AuthorizationCode, construct_redirect_uri

        code = secrets.token_urlsafe(16)
        self.codes[code] = AuthorizationCode(
            code=code, scopes=params.scopes or [], expires_at=time.time() + 300,
            client_id=client.client_id, code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, authorization_code):  # type: ignore[no-untyped-def]
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code):  # type: ignore[no-untyped-def]
        import secrets

        from mcp.server.auth.provider import AccessToken, RefreshToken
        from mcp.shared.auth import OAuthToken

        self.codes.pop(authorization_code.code, None)
        access, refresh = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        self.tokens[access] = AccessToken(token=access, client_id=client.client_id,
                                          scopes=authorization_code.scopes, resource=authorization_code.resource)
        self.refresh[refresh] = RefreshToken(token=refresh, client_id=client.client_id,
                                             scopes=authorization_code.scopes)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=3600, refresh_token=refresh)

    async def load_refresh_token(self, client, refresh_token):  # type: ignore[no-untyped-def]
        return self.refresh.get(refresh_token)

    async def exchange_refresh_token(self, client, refresh_token, scopes):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    async def load_access_token(self, token):  # type: ignore[no-untyped-def]
        return self.tokens.get(token)

    async def revoke_token(self, token):  # type: ignore[no-untyped-def]
        self.tokens.pop(getattr(token, "token", ""), None)


def oauth_server(port: int) -> MCPServer:
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions

    base = f"http://127.0.0.1:{port}"
    guarded = MCPServer(
        "fixture-oauth",
        version="9.9.9",
        auth_server_provider=AutoApproveProvider(),
        auth=AuthSettings(
            issuer_url=base,
            resource_server_url=f"{base}/mcp",
            validate_token_resource=False,
            client_registration_options=ClientRegistrationOptions(enabled=True),
        ),
    )
    guarded.add_tool(echo, name="echo", description="Echo text back.")
    return guarded


def main() -> None:
    transport = sys.argv[1] if len(sys.argv) > 1 else "stdio"
    if transport == "stdio":
        server.run("stdio")
        return
    port = int(sys.argv[2])
    if transport == "oauth":
        oauth_server(port).run("streamable-http", host="127.0.0.1", port=port)
        return
    if transport == "sse":
        server.run("sse", host="127.0.0.1", port=port)
        return
    token = sys.argv[3] if len(sys.argv) > 3 else ""
    if not token:
        server.run("streamable-http", host="127.0.0.1", port=port)
        return
    import uvicorn
    from starlette.responses import JSONResponse

    app = server.streamable_http_app()

    async def guarded(scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            if headers.get(b"authorization", b"").decode() != f"Bearer {token}":
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await app(scope, receive, send)

    uvicorn.run(guarded, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
