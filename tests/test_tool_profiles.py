"""Exercise discovery, direct dispatch and the bridge against an isolated MCP service."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

import anyio
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.shared.memory import create_client_server_memory_streams
from PySide6.QtWidgets import QApplication

from core.plc_tags import PLCTagStore
from core.tool_catalog import CORE_INSTRUCTIONS, CORE_TOOLS, HIDDEN_TOOLS, MCP_INSTRUCTIONS, TOOL_ROUTES
from server.api_mcp_server import ServerThread, create_app
from server.stdio_client import run_stdio_bridge


ROOT = Path(__file__).resolve().parents[1]
FULL = TOOL_ROUTES.keys() - HIDDEN_TOOLS


def cli(*args, profile="", **env):
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "mcp_cli.py"), *args],
        env={**os.environ, "MAII_MCP_PROFILE": profile, **env},
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
    )
    if result.returncode:
        raise AssertionError(result.stderr.decode("utf8", errors="replace"))
    return json.loads(result.stdout)


class ToolProfiles(unittest.TestCase):
    def test_portable_core_startup_and_short_workflow(self):
        from mcp_cli import _launch_ui_service

        template = ROOT / "packaging" / "deepseek-folder"
        launcher = (template / "03-启动MaiiAI-core.cmd").read_text(encoding="utf8")
        self.assertIn("MAII_MCP_PROFILE=core", launcher)
        self.assertIn("MaiiStudioUI.exe", launcher)
        prompt = (template / "Docs" / "推荐工作流提示词.txt").read_text(encoding="utf8")
        self.assertLessEqual(len(prompt.splitlines()), 25)
        for term in ("get_ebpro_environment", "select_ebpro_instance", "generate_project_from_tags",
                     "read_active_canvas", "inspect_plc_bindings", "503", "needs_review"):
            self.assertIn(term, prompt)
        with patch.dict(os.environ, MAII_MCP_PROFILE="full"), patch("mcp_cli.subprocess.Popen") as launch:
            _launch_ui_service(18888, tool_profile="core")
            self.assertEqual(launch.call_args.kwargs["env"]["MAII_MCP_PROFILE"], "core")
            self.assertEqual(os.environ["MAII_MCP_PROFILE"], "full")
            self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_cli_defaults_and_explicit_precedence(self):
        for env, flag, expected in (("", None, FULL), ("core", None, CORE_TOOLS),
                                    ("full", "core", CORE_TOOLS), ("core", "full", FULL)):
            with self.subTest(env=env, flag=flag):
                args = ["--tool-profile", flag] if flag else []
                tools = cli("--list-tools", *args, profile=env)["tools"]
                self.assertEqual([tool["name"] for tool in tools], [n for n in TOOL_ROUTES if n in expected])

    def test_only_discovery_changes_and_descriptions_point_to_generic_tools(self):
        key = secrets.token_urlsafe()
        with patch.dict(os.environ, MAII_MCP_PROFILE="core"):
            core = create_app(Mock(), key).state.mcp
            full = create_app(Mock(), key, tool_profile="full").state.mcp
        with patch.dict(os.environ, MAII_MCP_PROFILE="invalid"):
            with self.assertRaisesRegex(ValueError, "MAII_MCP_PROFILE"):
                create_app(Mock(), key)
        tools = {t.name: t for t in asyncio.run(full.list_tools())}
        compact = {t.name: t for t in asyncio.run(core.list_tools())}
        self.assertEqual(len(tools), 35)
        self.assertEqual(tools.keys(), FULL)
        self.assertTrue(14 <= len(compact) <= 16)
        self.assertEqual(compact, {name: tools[name] for name in CORE_TOOLS})
        self.assertTrue({"get_ebpro_environment", "select_ebpro_instance", "read_active_canvas",
                         "apply_hmi_change", "apply_batch_update", "get_batch_update_status"} <= compact.keys())
        self.assertFalse({"split_reference_image", "upsert_ebpro_macro", "update_window_properties",
                          "get_window_properties", "preview_s7_bindings", "plan_s7_rebind"} & compact.keys())
        self.assertEqual({t.name for t in core._tool_manager.list_tools()}, TOOL_ROUTES.keys())
        for name in ("inspect_plc_bindings", "import_plc_tags", "generate_project_from_tags",
                     "plan_hmi_change", "plan_batch_update"):
            self.assertIn("跨驱动", compact[name].description)
        self.assertIn("inspect_plc_bindings", tools["preview_s7_bindings"].description)
        self.assertIn("plan_hmi_change", tools["plan_s7_rebind"].description)
        self.assertIn("plan_batch_update", tools["plan_s7_rebind"].description)

    def test_every_hidden_name_dispatches_to_the_same_tool_in_both_profiles(self):
        # Stop at the registered handler. Exercising the name lookup must
        # never clear a page, import assets or edit macros on the desktop.
        from mcp.server.fastmcp.tools import Tool

        async def identify(tool, arguments, **kwargs):
            return tool.name

        async def targets(profile):
            server = create_app(Mock(), secrets.token_urlsafe(), tool_profile=profile).state.mcp
            names = sorted(TOOL_ROUTES.keys() - CORE_TOOLS)
            arguments = {"upsert_ebpro_macro": {"name": "RunFlag", "code": "macro_command main()\nend macro_command"}}
            return {name: await server.call_tool(name, arguments.get(name, {})) for name in names}

        with patch.object(Tool, "run", identify):
            core = asyncio.run(targets("core"))
            self.assertEqual(core, asyncio.run(targets("full")))
        self.assertEqual(set(core), TOOL_ROUTES.keys() - CORE_TOOLS)
        self.assertEqual(core["generate_hmi_widgets"], "generate_hmi_layout")

    def test_authenticated_sse_cli_and_stdio_can_call_hidden_names(self):
        qt = QApplication.instance() or QApplication([])
        key = secrets.token_urlsafe()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "demo.csv").write_text("Name,Address,Type,Access\nRunFlag,DB1.DBX0.1,BOOL,RO\n", encoding="utf8")
            table = PLCTagStore(root).import_file("demo.csv", driver="s7", target_device="BenchA")
            request = dict(device="BenchA", tag_table=table["table_id"], addressing="absolute",
                           controls=[dict(type="bit_lamp", tag="RunFlag")])
            executor = Mock(asset_inbox=root)
            executor.plan_s7_rebind.return_value = {"state": "planned"}
            thread = ServerThread(executor, key, port=0, tool_profile="core")
            thread.start_service()
            try:
                deadline = time.monotonic() + 10
                while not thread.is_listening and time.monotonic() < deadline:
                    qt.processEvents()
                    time.sleep(.02)
                self.assertTrue(thread.is_listening)
                url = f"http://127.0.0.1:{thread.port}/mcp/"
                env = {"MAII_API_KEY": key, "MAII_MCP_URL": url, "MAII_MCP_PROFILE": ""}
                preview = cli("--call", "preview_s7_bindings", "--args-json", json.dumps(request),
                              "--tool-profile", "core", **env)
                self.assertEqual(preview["rows"][0]["address"], "DBnBit-100001")

                async def bridge(profile):
                    async with create_client_server_memory_streams() as (client, transport):
                        @asynccontextmanager
                        async def stdio():
                            yield transport

                        async def run():
                            await run_stdio_bridge(tool_profile=profile)

                        with patch("mcp.server.stdio.stdio_server", stdio):
                            async with anyio.create_task_group() as group:
                                group.start_soon(run)
                                async with ClientSession(*client) as session:
                                    initialized = await session.initialize()
                                    names = {tool.name for tool in (await session.list_tools()).tools}
                                    self.assertEqual(names, FULL if profile == "full" else CORE_TOOLS)
                                    self.assertEqual(initialized.instructions,
                                                     MCP_INSTRUCTIONS if profile == "full" else CORE_INSTRUCTIONS)
                                    result = await session.call_tool("preview_s7_bindings", request)
                                    self.assertFalse(result.isError, result.content)
                                    self.assertEqual(json.loads(result.content[0].text), preview)
                                group.cancel_scope.cancel()

                async def exercise():
                    async with sse_client(url, headers={"X-API-Key": key}) as streams:
                        async with ClientSession(*streams) as session:
                            self.assertEqual((await session.initialize()).instructions, CORE_INSTRUCTIONS)
                            self.assertEqual({t.name for t in (await session.list_tools()).tools}, CORE_TOOLS)
                            plan = dict(device="BenchA", tag_table=table["table_id"], snapshot="demo",
                                        bindings=[dict(canvas_index=1, binding_tag="RunFlag", address="DBnBit-100001")])
                            result = await session.call_tool("plan_s7_rebind", plan)
                            self.assertFalse(result.isError, result.content)
                            self.assertEqual(json.loads(result.content[0].text)["state"], "planned")
                            self.assertFalse((await session.call_tool("list_ebpro_docs", {})).isError)
                            with patch.dict(os.environ, env), anyio.fail_after(20):
                                await bridge(None)  # Inherit the existing core service.
                                await bridge("full")
                            self.assertEqual({t.name for t in (await session.list_tools()).tools}, CORE_TOOLS)

                asyncio.run(exercise())
                executor.plan_s7_rebind.assert_called_once()
            finally:
                thread.stop_service()
                self.assertTrue(thread.wait(10000))
                qt.processEvents()
