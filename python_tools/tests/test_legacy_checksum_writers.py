"""Offline regression for legacy optimizer checksum writers.

Extract only the relevant functions from the executable scripts: importing the
whole optimizer would introduce unrelated dependencies and top-level setup.
No licensed solver or private project data is needed.
"""
import ast
from pathlib import Path
import tempfile
import unittest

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
    names = {"crc32_mpeg2", "comp_wufi_file_dirs", "create_checksum_files"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    if {n.name for n in nodes} != names or len(nodes) != len(names):
        raise AssertionError("Unexpected writer function layout")
    ns = {"Path": Path, "POLYNOMIAL": 0x04C11DB7}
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

if __name__ == "__main__":
    unittest.main()
