"""Local selections on a 421s page containing a project PLC device table."""
from pathlib import Path
import struct
from unittest import TestCase
from zipfile import ZipFile

from core import local_part_batch as batch
from core.local_selection import PLAIN, header_size, local_export, selection, verify_prefix
from tests import test_local_lamp_batch as native


def fixture_table(family, filename, size):
    with ZipFile(Path(__file__).parent / "fixtures" / f"421s_plc_{family}.zip") as archive:
        raw = archive.read(filename)
    if header_size(raw) != size:
        raise AssertionError("Unexpected 421s fixture header")
    return raw[82:size-2]


def exported(raw, table):
    # Keep the independently encoded page count, bounds and records intact.
    return raw[:14] + struct.pack("<H", 10) + raw[16:82] + table + raw[PLAIN-2:]


class LocalProjectDeviceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s7 = fixture_table("profile_mw", "DemoA.verify.page", 115)
        cls.xd = fixture_table("baton4", "XD0.page", 127)
        cls.multi = fixture_table("baton4", "Guard0.page", 201)

    def setUp(self):
        self.mock = native.LocalLampBatchTests()
        self.addCleanup(self.mock.doCleanups)
        self.mock.setUp()
        self.ex = self.mock.executor

    def test_rectangles_in_plc_project_confirmed_in_one_rest_paste(self):
        from fastapi.testclient import TestClient
        from server.api_mcp_server import create_app

        items = [dict(type="rectangle", x=i*30, y=15, width=25, height=20) for i in range(15)]
        expected = selection(batch.prepare(self.ex, items))
        with TestClient(create_app(self.ex, "fixture"), headers={"X-API-Key": "fixture"}) as client:
            for table in (self.s7, self.xd, self.multi):
                with self.subTest(size=len(table)):
                    self.mock.read.return_value = exported(expected, table)
                    self.mock.send.reset_mock()
                    response = client.post("/api/generate", json=dict(
                        widgets=items, window_no=10, reset_cascade=True))
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["local_selection_count"], 15)
                    self.mock.send.assert_called_once()
                    sent, = self.mock.send.call_args.args[2]
                    self.assertEqual(sent[24:], expected[24:])

    def test_three_groups_and_an_intervening_ordinary_record(self):
        items = native.points(45)
        items[2].update(type="meter", address="LW-200", width=22, blob_properties={"needle_width": 5})
        blobs = [self.ex._prepare_payloads(w, stamp_clipboard_id=False)[0][1] for w in items]
        entries = [(b[120], *struct.unpack_from("<4i", b, 24)) for b in blobs]
        self.mock.geometry.side_effect = [[], entries[:3]]
        self.mock.read.side_effect = [exported(selection(blobs[:n]), self.multi) for n in (2, 3, 43, 45)]
        receipt = self.mock.place(items)
        self.assertEqual((receipt["local_selection_batches"], receipt["local_selection_count"]), (3, 44))
        self.assertEqual((self.mock.send.call_count, self.ex.paste_index), (4, 45))

    def test_changed_device_signature_stops_before_next_group(self):
        items = native.points(81)
        blobs = batch.prepare(self.ex, items)
        changed = self.xd.replace(b"\x50\x02\x00", b"\x42\x00\x00")
        self.mock.read.side_effect = [exported(selection(blobs[:40]), self.xd),
                                      exported(selection(blobs[:80]), changed)]
        with self.assertRaisesRegex(RuntimeError, "此前已确认 40 件.*设备表"):
            self.mock.place(items)
        self.assertEqual((self.mock.send.call_count, self.ex.paste_index), (2, 40))
        self.ex._register_addresses.assert_called_once()

    def test_combo_button_readback_uses_the_adjusted_record_offset(self):
        items = [dict(type="combo_button", x=x, y=10, width=110, height=46,
                      blob_properties={}) for x in (10, 150)]
        blobs = batch.prepare(self.ex, items)
        ranges = []
        source = selection(blobs, spans=ranges)
        stable = bytearray(selection(blobs, actual=source))
        for i, (_, start, _) in enumerate(ranges):
            stable[start+189] = 75+i
        raw = exported(bytes(stable), self.multi)
        self.mock.read.side_effect = [raw, raw]
        self.assertEqual(self.mock.place(items)["local_selection_count"], 2)
        self.assertEqual(self.mock.read.call_count, 2)

    def test_malformed_tables_are_not_removed_by_looking_for_a_class_marker(self):
        raw = selection(batch.prepare(self.ex, native.points(3)))
        for table in (self.xd[:-1], self.xd + b"\0", self.xd.replace(b"BenchXD", b"BenchS7"),
                      self.xd.replace(b"Local HMI", b"Other HMI"), self.xd.replace(b"BenchS7", b"\xffenchS7"),
                      b"\x04"+self.xd[1:], self.xd[:-1] + b"\x01"):
            with self.subTest(table=table), self.assertRaises(ValueError):
                local_export(exported(raw, table))

    def test_unconfirmed_first_group_is_not_retried_or_counted(self):
        items = native.points(41)
        raw = selection(batch.prepare(self.ex, items[:40]))
        self.mock.read.return_value = exported(raw, self.xd[:-1])
        with self.assertRaisesRegex(RuntimeError, "此前已确认 0 件.*本组可能已写入窗口 10.*资源表边界"):
            self.mock.place(items)
        self.mock.send.assert_called_once()
        self.ex._register_addresses.assert_not_called()
        self.assertEqual(self.ex.paste_index, 0)

    def test_page_geometry_count_and_records_are_still_checked(self):
        items = native.points(3)
        raw = selection(batch.prepare(self.ex, items))
        export = exported(raw, self.s7)
        batch._verify_page(10, export, raw, items)
        for offset in (0, 6, 14, 24, 40, 75, 113, 150, len(export)-1):
            broken = bytearray(export)
            broken[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises((ValueError, RuntimeError)):
                batch._verify_page(10, bytes(broken), raw, items)
        first = exported(selection(batch.prepare(self.ex, items[:2])), self.s7)
        for other in (self.xd, self.multi):
            with self.assertRaisesRegex(RuntimeError, "设备表"):
                verify_prefix(exported(raw, other), 10, 3, first)
        with self.assertRaisesRegex(RuntimeError, "已确认"):
            verify_prefix(export.replace("100".encode("utf-16-le"), "999".encode("utf-16-le")), 10, 3, first)
