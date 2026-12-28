"""A stdio MCP server for the harness MCP tests."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

server = MCPServer("harness-fixture")


@server.tool(description="Add two integers.", annotations={"readOnlyHint": True})
def add(a: int, b: int) -> int:
    return a + b


@server.tool(description="Always fails.")
def explode() -> str:
    raise ValueError("kaboom")


if __name__ == "__main__":
    server.run("stdio")
