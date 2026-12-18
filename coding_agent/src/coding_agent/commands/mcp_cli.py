"""``symphony mcp``: add, remove, check and sign in to MCP servers.

Servers live under ``mcp.servers`` in ``~/.symphony/config.json``. Nothing
here loads the TUI.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Sequence

from pydantic import ValidationError

from coding_agent.commands.cli_support import Context, Outcome, Parser, run_command
from coding_agent.commands.cli_support import main as run_main
from coding_agent.commands.installed import saved_config
from coding_agent.config.config import McpConfig, McpServerConfig, ensure_spawn_settings
from coding_agent.mcp_client.manager import McpManager
from coding_agent.mcp_client.report import servers_report


def build_parser(prog: str = "symphony mcp") -> Parser:
    parser = Parser(prog=prog, description="MCP servers the agent can use through its mcp tool.")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    listing = commands.add_parser("list", help="connect to every server and show its status and tools")
    listing.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for connections")
    add = commands.add_parser(
        "add",
        help="add a server: add NAME [--env K=V] -- COMMAND [ARGS...] (stdio) or add NAME --url URL",
    )
    add.add_argument("name")
    add.add_argument("--url", help="remote server URL (streamable HTTP unless --transport sse)")
    add.add_argument("--transport", choices=("stdio", "sse", "http"), help="force the transport")
    add.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="stdio environment variable")
    add.add_argument("--header", action="append", default=[], metavar="KEY: VALUE", help="HTTP header for a remote server")
    add.add_argument("--no-oauth", action="store_true", help="never start an OAuth sign-in for this server")
    # ``-- COMMAND ARGS...`` is rewritten to these before parsing (see _split_command):
    # argparse cannot take a remainder that starts with "-" after a subcommand.
    add.add_argument("--command", dest="stdio_command", help=argparse.SUPPRESS)
    add.add_argument("--arg", dest="stdio_args", action="append", default=[], help=argparse.SUPPRESS)
    commands.add_parser("remove", help="remove a server").add_argument("name")
    commands.add_parser("enable", help="enable a server").add_argument("name")
    commands.add_parser("disable", help="disable a server without removing it").add_argument("name")
    login = commands.add_parser("login", help="sign in to a remote server with OAuth (opens a browser)")
    login.add_argument("name")
    login.add_argument("--timeout", type=float, default=300.0)
    commands.add_parser("logout", help="forget a server's OAuth tokens").add_argument("name")
    return parser


def _pairs(values: Sequence[str], separator: str, label: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for value in values:
        key, found, rest = value.partition(separator)
        if not found or not key.strip():
            raise ValueError(f"{label} must look like KEY{separator}VALUE: {value!r}")
        pairs[key.strip()] = rest.strip() if separator == ":" else rest
    return pairs


def _save(workspace: Path, mcp: McpConfig) -> None:
    config = saved_config(workspace)
    ensure_spawn_settings(workspace, config=config.model_copy(update={"mcp": mcp}))


def _servers(workspace: Path) -> McpConfig:
    return saved_config(workspace).mcp


def add_server(workspace: Path, name: str, server: McpServerConfig) -> McpConfig:
    current = _servers(workspace)
    servers = {**current.servers, name: server}
    mcp = McpConfig.model_validate({**current.model_dump(), "servers": {k: v.model_dump() for k, v in servers.items()}})
    _save(workspace, mcp)
    return mcp


def _require(mcp: McpConfig, name: str) -> McpServerConfig:
    server = mcp.servers.get(name)
    if server is None:
        known = ", ".join(sorted(mcp.servers)) or "none"
        raise ValueError(f"no MCP server named {name!r} (servers: {known})")
    return server


async def _connect_all(workspace: Path, mcp: McpConfig, timeout: float) -> str:
    manager = McpManager(mcp, workspace=workspace)
    try:
        manager.start()
        await manager.wait_settled(timeout)
        return servers_report(manager.summaries())
    finally:
        await manager.aclose()


async def _login(workspace: Path, mcp: McpConfig, name: str, timeout: float) -> tuple[str, bool]:
    async def announce(url: str) -> None:
        print(f"Opening your browser to sign in to {name}. If it does not open, visit:\n{url}", flush=True)

    manager = McpManager(mcp, workspace=workspace, opener=None)
    connection = manager.connections[name]
    original = connection.opener

    async def opener(url: str) -> None:
        await announce(url)
        from coding_agent.mcp_client.auth import open_in_browser

        await (original or open_in_browser)(url)

    connection.opener = opener
    try:
        status = await manager.login(name, timeout=timeout)
        if status.state == "connected":
            return f"Signed in to {name} · {len(status.tools)} tools", True
        return f"error: {name} is {status.state}: {status.error}", False
    finally:
        await manager.aclose()


def execute(arguments: argparse.Namespace, context: Context) -> Outcome:
    workspace = context.workspace
    match arguments.command:
        case "list":
            mcp = _servers(workspace)
            if not mcp.servers:
                return Outcome(servers_report([]))
            return Outcome(asyncio.run(_connect_all(workspace, mcp, arguments.timeout)))
        case "add":
            argv = [arguments.stdio_command, *arguments.stdio_args] if arguments.stdio_command else []
            if arguments.url and argv:
                raise ValueError("give either --url or -- COMMAND, not both")
            if not arguments.url and not argv:
                raise ValueError("give --url URL for a remote server or -- COMMAND [ARGS...] for a stdio server")
            fields: dict = {"oauth": not arguments.no_oauth}
            if arguments.url:
                fields.update(url=arguments.url, type=arguments.transport or "http",
                              headers=_pairs(arguments.header, ":", "--header"))
            else:
                fields.update(command=argv[0], args=argv[1:], env=_pairs(arguments.env, "=", "--env"))
                if arguments.transport:
                    fields["type"] = arguments.transport
            try:
                server = McpServerConfig.model_validate(fields)
                add_server(workspace, arguments.name, server)
            except ValidationError as exc:
                message = exc.errors()[0]["msg"] if exc.errors() else str(exc)
                raise ValueError(message.removeprefix("Value error, ")) from None
            return Outcome(f"Added MCP server {arguments.name} ({server.transport}).", changed=True)
        case "remove":
            mcp = _servers(workspace)
            _require(mcp, arguments.name)
            servers = {k: v for k, v in mcp.servers.items() if k != arguments.name}
            _save(workspace, mcp.model_copy(update={"servers": servers}))
            return Outcome(f"Removed MCP server {arguments.name}.", changed=True)
        case "enable" | "disable":
            mcp = _servers(workspace)
            server = _require(mcp, arguments.name)
            enabled = arguments.command == "enable"
            servers = {**mcp.servers, arguments.name: server.model_copy(update={"enabled": enabled})}
            _save(workspace, mcp.model_copy(update={"servers": servers}))
            return Outcome(f"{'Enabled' if enabled else 'Disabled'} MCP server {arguments.name}.", changed=True)
        case "login":
            mcp = _servers(workspace)
            server = _require(mcp, arguments.name)
            if server.transport == "stdio":
                raise ValueError(f"{arguments.name} is a stdio server; it has no sign-in")
            text, ok = asyncio.run(_login(workspace, mcp, arguments.name, arguments.timeout))
            return Outcome(text, ok=ok)
        case "logout":
            mcp = _servers(workspace)
            _require(mcp, arguments.name)
            manager = McpManager(mcp, workspace=workspace)
            removed = manager.logout(arguments.name)
            return Outcome(f"Signed out of {arguments.name}." if removed else f"No saved sign-in for {arguments.name}.")
    raise ValueError(f"unknown command {arguments.command!r}")


def _split_command(argv: Sequence[str]) -> list[str]:
    """``add NAME ... -- npx -y pkg`` becomes ``add NAME ... --command npx --arg=-y --arg=pkg``."""
    argv = list(argv)
    if not argv or argv[0] != "add" or "--" not in argv:
        return argv
    cut = argv.index("--")
    head, tail = argv[:cut], argv[cut + 1:]
    if not tail:
        return head
    return [*head, f"--command={tail[0]}", *(f"--arg={item}" for item in tail[1:])]


def run(argv: Sequence[str], context: Context) -> Outcome:
    return run_command(_split_command(argv), context, build_parser, execute)


def main(argv: Sequence[str]) -> int:
    return run_main(_split_command(argv), build_parser, execute)


__all__ = ["add_server", "build_parser", "execute", "main", "run"]
