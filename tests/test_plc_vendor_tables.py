import unittest

from core.plc_tags import parse_plc_tags, bind_plc_tags


class VendorTableTests(unittest.TestCase):
    xml = b"""<Symbolconfiguration><TypeList>
      <TypeSimple name="n" iecname="UINT" typeclass="UInt" size="2"/>
      <TypeArray name="a" basetype="n"><ArrayDim minrange="2" maxrange="3"/></TypeArray>
      <TypeUserDef name="s" pouclass="STRUCTURE"><UserDefElement iecname="Level" type="a" byteoffset="4"/></TypeUserDef>
      </TypeList><NodeList><Node name="Demo"><Node name="Tank" type="s" access="Read"/></Node></NodeList></Symbolconfiguration>"""
    header = "HOST\tNAME\tDATATYPE\tADDRESS\tCOMMENT\tTAGLINK\tRW\tPOU\r\n"

    def test_structure_members_arrays_offsets_and_access(self):
        p,q = parse_plc_tags(self.xml,suffix=".xml")
        self.assertEqual((q["address"],q["byte_offset"],q["type_class"],q["access"]),
                         ("Demo.Tank.Level[3]",6,"UInt","read_only"))
        self.assertEqual((p["byte_offset"],p["plc_data_type"]),(4,"UINT"))

    def test_xml_rejects_external_entities_and_cycles(self):
        for x in (b'<!DOCTYPE t [<!ENTITY x SYSTEM "file:///fixture">]>'+self.xml,
                  self.xml.replace(b'iecname="Level" type="a"',b'iecname="Level" type="s"')):
            with self.assertRaises(ValueError):
                parse_plc_tags(x,suffix=".xml")

    def test_large_structure_member_array_resolves_nonzero_lower_bound_and_stride(self):
        from core.plc_tags import _array_element
        xml = self.xml.replace(b'maxrange="3"', b'maxrange="60"')
        point, = parse_plc_tags(xml)
        self.assertEqual(point["array_bounds"], [(2, 60)])
        last, = _array_element([point], "Demo.Tank.Level[60]", "Bench")
        self.assertEqual(last["byte_offset"], 4 + (60 - 2) * 2)
        unknown, = parse_plc_tags(xml.replace(b'byteoffset="4"', b'byteoffset="-1"'))
        self.assertNotIn("byte_offset", unknown)

    def test_sysmac_detects_export_encoding_without_a_filename(self):
        data = self.header + "\tTraining.Value\tUDINT\t\t测试\tIN\tRW\t\n"
        for encoding in ("utf-8-sig", "utf-16", "gb18030"):
            with self.subTest(encoding=encoding):
                row, = parse_plc_tags(data.encode(encoding))
                self.assertEqual((row["address"], row["plc_data_type"], row["comment"]),
                                 ("VAR://Training.Value", "UDINT", "测试"))

    def test_sysmac_rows_keep_symbol_and_access_separate_from_mapped_address(self):
        data=self.header+"\tStatus\tDINT[0..1]\t%W4\t反馈\tOUT\tR\t\r\n"
        rows=parse_plc_tags(data.encode("utf-16"),suffix=".txt")
        self.assertEqual([p["address"] for p in rows],["VAR://Status[0]","VAR://Status[1]"])
        self.assertEqual(rows[0]["name"], "Status[0]")
        self.assertEqual((rows[1]["taglink"],rows[1]["plc_data_type"],rows[1]["comment"],
                          rows[1]["mapped_address"],rows[1]["access"]),("OUT","DINT","反馈","%W4","read_only"))

    def test_large_arrays_resolve_only_in_range_external_indices(self):
        data=self.header+"\tDemo.Readings\tREAL[2..40,0..3]\t\t\tTRUE\tRW\t\n"
        table={"tags":parse_plc_tags(data.encode(),suffix=".txt")}
        def bind(tag):
            return bind_plc_tags([dict(type="numeric",device="TestStation",tag=tag)],table=table)["widgets"][0]
        self.assertEqual(bind("Demo.Readings[33,2]")["address"],"VAR://Demo.Readings[33,2]")
        with self.assertRaises(ValueError):
            bind("Demo.Readings[41,2]")

    def test_invalid_array_or_header_is_rejected(self):
        for text in ("NAME\tCOMMENT\n",self.header+"\tDemo\tUINT[9..1]\t\t\tTRUE\tRW\t\n"):
            with self.assertRaises(ValueError):
                parse_plc_tags(text.encode(),suffix=".txt")
