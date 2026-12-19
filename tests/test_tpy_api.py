from pathlib import Path
from tempfile import TemporaryDirectory
import asyncio
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.ebpro_executor import EBProExecutor
from server.api_mcp_server import create_app


class TwinCATImportAPITests(unittest.TestCase):
    def test_import_preflight_and_generation_use_project_symbol_and_device(self):
        symbol = "TrainingStand.Indicator"
        sample = (
            "<PlcProjectInfo><DataTypes/><Symbols><Symbol>"
            f"<Name>{symbol}</Name><Type>BOOL</Type><Comment>训练指示</Comment>"
            "</Symbol></Symbols></PlcProjectInfo>"
        )
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "training.tpy").write_text(sample, encoding="utf-8")
            executor = EBProExecutor()
            executor.asset_inbox = root
            app = create_app(executor, "test-tpy-key")
            with TestClient(app, base_url="http://127.0.0.1", headers={"X-API-Key": "test-tpy-key"}) as client:
                source = {"file_path": "training.tpy"}
                table = client.post("/api/tags/import", json=source)
                self.assertEqual(table.status_code, 200, table.text)
                self.assertEqual(table.json()["total"], 1)
                mcp = asyncio.run(app.state.mcp.call_tool("import_plc_tags", source))
                self.assertIn(table.json()["table_id"], str(mcp))
                widget = dict(type="bit_lamp", x=30, y=40, width=64, height=40,
                              tag=symbol, device="训练台")
                request = {"widgets": [widget], "tag_table": table.json()["table_id"]}
                checked = client.post("/api/layout/validate", json=request)
                self.assertEqual(checked.status_code, 200, checked.text)
                binding, = checked.json()["tag_bindings"]
                self.assertEqual((binding["address"], binding["device"], binding["symbolic"]),
                                 (symbol, "训练台", True))
                with patch.object(executor, "place_widgets", return_value={"count": 1, "paste_index": 1}) as place:
                    generated = client.post("/api/generate", json=request)
                self.assertEqual(generated.status_code, 200, generated.text)
                actual, = place.call_args.args[0]
                self.assertEqual((actual["device"], actual["address"]), ("训练台", symbol))
                self.assertIsNone(actual.get("blob_properties"))
