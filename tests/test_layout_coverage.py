"""Project-bound evidence for the rows in actual, independently audited pages."""
from unittest import TestCase
from unittest.mock import patch
from server.layout_coverage import AuditReceipts


class CoverageTests(TestCase):
    def setUp(self):
        self.receipts = AuditReceipts()
        self.table = {"tags": [{"name": "RunFlag"}, {"name": "MotorCmd"}]}
        self.rows = [dict(device="Bench", address="M-0", tag_name="RunFlag"),
                     dict(device="Bench", address="M-1", tag_name="MotorCmd")]
        self.widgets = [dict(type="bit_lamp", device="Bench", address="M-0"),
                        dict(type="bit_switch", device="Bench", address="M-1", mode="复归型")]

    def record(self, page, *indices, project="A"):
        return self.receipts.record(project, self.table, page, [self.widgets[i] for i in indices],
                                    [self.rows[i] for i in indices])

    def test_repeated_indicators_are_valid_across_pages_but_writers_need_review(self):
        first, second = self.record(10, 0), self.record(11, 0, 1)
        merged = self.receipts.coverage([first, second])
        self.assertTrue(merged["ok"])
        self.assertEqual(merged["coverage"]["cross_page_count"], 1)
        self.assertEqual(merged["coverage"]["binding_count"], 3)
        self.assertNotIn("RunFlag", repr(merged))
        self.assertNotIn("M-1", repr(merged))
        result = self.receipts.coverage([first, second, self.record(12, 1)])
        self.assertFalse(result["ok"])
        self.assertEqual(result["coverage"]["multiple_writer_rows"], [2])
        report = self.receipts.coverage([self.record(13, 0, 0)])["coverage"]
        self.assertEqual(report["repeated_on_page_rows"], [1])
        self.assertEqual(report["missing_rows"], [2])

    def test_unmatched_device_or_alias_cannot_claim_coverage(self):
        self.widgets[1]["device"] = "Other"
        result = self.receipts.coverage([self.record(10, 0, 1)])
        self.assertFalse(result["ok"])
        self.assertEqual(result["coverage"]["unmatched_count"], 1)
        self.assertEqual(result["coverage"]["missing_rows"], [2])
        self.table["tags"].append(dict(name="RunFlag"))
        result = self.receipts.coverage([self.record(11, 0)])
        self.assertEqual(result["coverage"]["covered_count"], 0)

    def test_reject_mixed_tables_editors_duplicate_pages_and_expired_receipts(self):
        first = self.record(10, 0)
        for other in (self.record(11, 1, project="B"), self.record(10, 1), first):
            with self.assertRaises(ValueError):
                self.receipts.coverage([first, other])
        self.table["tags"][0]["address"] = "M-4"
        with self.assertRaises(ValueError):
            self.receipts.coverage([first, self.record(11, 1)])
        with patch("server.layout_coverage.monotonic", return_value=float("inf")):
            with self.assertRaises(ValueError):
                self.receipts.coverage([first])
