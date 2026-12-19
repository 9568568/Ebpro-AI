"""Lightweight client connection, independent of the desktop service and renderer."""
import os
from pathlib import Path
import secrets

from core.runtime_paths import api_key_path
from core.tool_catalog import (
    CORE_INSTRUCTIONS, HIDDEN_TOOLS, MCP_INSTRUCTIONS, TOOL_PROFILE_HEADER,
    resolve_tool_profile, visible_tool_names,
)

HOST = '127.0.0.1'
PORT = int(os.environ.get('MAII_PORT','18888'))


def client_env(name: str) -> str:
    return os.environ.get('MAII_' + name, '').strip() or os.environ.get('WEINTEK_' + name, '').strip()


def load_or_create_api_key(path: Path | None = None) -> str:
    path = path or api_key_path()
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        with path.open('x',encoding='utf-8') as output:
            output.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    key = path.read_text(encoding='utf-8').strip()
    if not key:
        raise ValueError('本地 API Key 文件为空，请删除该文件后重新启动。')
    return key


async def run_stdio_bridge(*, tool_profile=None):
    from mcp import ClientSession
    from mcp.client.sse import sse_client
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    profile = resolve_tool_profile(tool_profile, default=None)
    key = client_env('API_KEY') or load_or_create_api_key()
    url = client_env('MCP_URL') or f'http://{HOST}:{PORT}/mcp/'
    headers = {"X-API-Key": key}
    if profile:
        headers[TOOL_PROFILE_HEADER] = profile
    async with sse_client(url, headers=headers) as streams:
        async with ClientSession(*streams) as session:
            initialized = await session.initialize()
            instructions = initialized.instructions
            if profile:
                instructions = CORE_INSTRUCTIONS if profile == "core" else MCP_INSTRUCTIONS
            server = Server("maii-studio-bridge", instructions=instructions)

            @server.list_tools()
            async def list_tools():
                # Older services ignore the profile header. Filter their
                # listing locally as well, without filtering tools/call.
                visible = visible_tool_names(profile) if profile else None
                return [tool for tool in (await session.list_tools()).tools
                        if tool.name not in HIDDEN_TOOLS and (visible is None or tool.name in visible)]

            @server.call_tool(validate_input=False)
            async def call_tool(name: str,arguments: dict):
                return await session.call_tool(name,arguments)

            async with stdio_server() as (read,write):
                await server.run(read,write,server.create_initialization_options())
