"""Dependency-free scaffold smoke test."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cdrf


class ScaffoldTest(unittest.TestCase):
    def test_version(self):
        self.assertEqual(cdrf.__version__, "0.1.0")


if __name__ == "__main__":
    unittest.main()
