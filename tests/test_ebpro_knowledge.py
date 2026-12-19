"""Unit tests for the offline EasyBuilder Pro knowledge base (core/ebpro_knowledge.py)."""
from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core.ebpro_knowledge import list_docs, read_doc, search_docs


class TestEBProKnowledge(unittest.TestCase):
    def test_list_docs_returns_local_markdown(self):
        result = list_docs()
        self.assertTrue(result["available"])
        self.assertGreaterEqual(result["count"], 8)
        self.assertNotIn("source", result)
        paths = {d["path"] for d in result["docs"]}
        self.assertIn("references/objects.md", paths)
        self.assertIn("references/macros.md", paths)
        self.assertIn("references/addressing-system-registers.md", paths)

    def test_control_aliases_find_verified_chinese_index(self):
        from core.ebpro_knowledge import query_docs
        for query, canonical in (("数值输入", "numeric"), ("数值显示", "numeric"), ("Numeric Display", "numeric"),
                                 ("位状态灯", "bit_lamp"), ("Bit Lamp", "bit_lamp")):
            hit = search_docs(query, limit=1)["hits"][0]
            self.assertEqual(hit["path"], "references/objects.md")
            self.assertIn(canonical, hit["snippet"])
        full = query_docs(doc_name="references/objects.md")["content"]
        self.assertIn("Maii 已验证", full)
        self.assertIn("手册可查", full)
        self.assertIn("EasyBuilder Pro 官方资料", full)

    def test_search_docs_finds_system_registers_and_macros(self):
        res = search_docs("LW-9000", limit=5)
        self.assertTrue(res["available"])
        self.assertGreater(res["count"], 0)
        self.assertNotIn("source", res)
        self.assertTrue(any("addressing" in h["path"] for h in res["hits"]))

    def test_multi_term_search_prefers_full_matches_then_ranks_partial_matches(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "a.md").write_text("alarm alarm alarm alarm alarm\n", encoding="utf-8")
            (root / "b.md").write_text("alarm history\n", encoding="utf-8")
            (root / "c.md").write_text("alarm alarm history\n", encoding="utf-8")
            query = "  alarm history\treset "
            result = search_docs(query, kb_root=root)
            self.assertEqual([item["path"] for item in result["hits"]], ["c.md", "b.md", "a.md"])
            (root / "d.md").write_text("alarm history reset\n", encoding="utf-8")
            result = search_docs(query, kb_root=root)
            self.assertEqual([item["path"] for item in result["hits"]], ["d.md"])

    def test_read_doc_returns_content_and_blocks_traversal(self):
        doc = read_doc("references/macros.md", start_line=1, max_lines=30)
        self.assertEqual(doc["path"], "references/macros.md")
        self.assertIn("Macro", doc["content"])
        self.assertNotIn("source", doc)
        with self.assertRaises(ValueError):
            read_doc("../../main.py")
        with self.assertRaises(ValueError):
            read_doc("nonexistent.md")


if __name__ == "__main__":
    unittest.main()
