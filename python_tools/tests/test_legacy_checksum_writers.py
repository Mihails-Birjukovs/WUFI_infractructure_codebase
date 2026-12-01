"""Offline regression for legacy optimizer checksum writers.

Extract only the relevant functions from the executable scripts: importing the
whole optimizer would introduce unrelated dependencies and top-level setup.
No licensed solver or private project data is needed.
"""
import ast
from pathlib import Path
import tempfile
import unittest
import math
import re
import shutil
import xml.etree.ElementTree as ET
from python_tools.wufi_project_serializer import canonical_checksum, crc32_mpeg2, parse_model, thickness as validate_thickness, validate_layer_thickness

ROOT = Path(__file__).resolve().parents[1]
WRITERS = (
    "WUFI_Wall_Construction_Optimisation/WUFI_Automated_Run_v1.0.py",
    "WUFI_optimisation_simplex_testing/WUFI_Automated_Run_v1.0.py",
    "WUFI_Wall_Construction_Optimisation/WUFI_Layer_Thickness_Optimisation_v1.0.py",
)

def reference_crc(data):
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
    return crc

def load_writer(path):
    tree = ast.parse(path.read_bytes(), filename=str(path))
    names = {"comp_wufi_file_dirs", "create_checksum_files", "create_comp_xml_files", "xml_number", "count_valid_monitors"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    if {n.name for n in nodes} != names or len(nodes) != len(names):
        raise AssertionError("Unexpected writer function layout")
    ns = {"Path": Path, "canonical_checksum": canonical_checksum, "crc32_mpeg2": crc32_mpeg2, "parse_model": parse_model, "validate_thickness": validate_thickness, "validate_layer_thickness": validate_layer_thickness, "math": math, "re": re, "shutil": shutil, "ET": ET}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    return ns

class ChecksumWriterTests(unittest.TestCase):
    def test_native_style_checksum_bytes(self):
        self.assertEqual(reference_crc(b"123456789"), 0x0376E6E7)
        fixtures = {7: b"123456789"}
        for n in range(4096):
            raw = f"<WUFI><!-- synthetic {n} --></WUFI>".encode("ascii")
            value = reference_crc(raw)
            width = len(f"{value:X}")
            if width in (6, 8):
                fixtures.setdefault(width, raw)
            if set(fixtures) == {6, 7, 8}:
                break
        self.assertEqual(set(fixtures), {6, 7, 8})
        for rel in WRITERS:
            with self.subTest(writer=rel), tempfile.TemporaryDirectory() as tmp:
                ns = load_writer(ROOT / rel)
                folder = Path(tmp)
                for width, raw in fixtures.items():
                    case = folder / str(width)
                    case.mkdir()
                    (case / "wufi1d.xml").write_bytes(raw)
                    self.assertEqual(ns["crc32_mpeg2"](raw), reference_crc(raw))
                ns["create_checksum_files"](folder)
                for width, raw in fixtures.items():
                    case = folder / str(width)
                    expected = f"wufi1d.xml={reference_crc(raw):X}\n".encode("ascii")
                    self.assertEqual((case / "~Checksum").read_bytes(), expected)
                    self.assertEqual((case / "wufi1d.xml").read_bytes(), raw)


    def test_geometry_and_file_IC_guard(self):
        xml = b'<WUFI><Cases><Case><Component><Layers><Layer Index="1"><Scalars><Scalar name="Thickness" value="0.025"/></Scalars><Material><Thickness>0.025</Thickness></Material></Layer></Layers></Component></Case></Cases></WUFI>'
        for rel in WRITERS:
            with self.subTest(writer=rel), tempfile.TemporaryDirectory() as tmp:
                ns = load_writer(ROOT / rel)
                folder = Path(tmp)
                source = folder / "source"
                out = folder / "out"
                source.mkdir()
                out.mkdir()
                project = source / "wufi1d.xml"
                project.write_bytes(xml)
                with self.assertRaises(ValueError):
                    ns["create_comp_xml_files"](source, 1, [0.0009], "Thickness", 1, out)
                self.assertEqual(list(out.iterdir()), [])
                made = ns["create_comp_xml_files"](source, 1, [0.026], "Thickness", 1, out)
                layer = ET.parse(made[0]).find("./Cases/Case/Component/Layers/Layer")
                self.assertEqual(str(validate_layer_thickness(layer)), "0.026")
                self.assertEqual(project.read_bytes(), xml)
                project.write_bytes(xml.replace(b"<Layers>", b"<FileInitialRH>initial.asc</FileInitialRH><Layers>"))
                with self.assertRaises(ValueError):
                    ns["create_comp_xml_files"](source, 1, [0.027], "Thickness", 1, out)
                invalid = xml.replace(b"<Thickness>0.025</Thickness>", b"<Thickness>0.026</Thickness>")
                project.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    ns["create_comp_xml_files"](source, 1, [0.028], "Thickness", 1, out)

if __name__ == "__main__":
    unittest.main()
