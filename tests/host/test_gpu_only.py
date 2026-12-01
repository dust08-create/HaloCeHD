"""#212: EMU_GPU_ONLY parsing (tests/gpu_only.py), and that tests/emu_gpu.py lists every section name the selector knows."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from gpu_only import parse_only  # noqa: E402

KNOWN = ("aa1", "seam", "030", "156")


class ParseOnly(unittest.TestCase):
    def test_unset_and_empty_run_everything(self):
        self.assertEqual(parse_only(None, KNOWN), set())
        self.assertEqual(parse_only("", KNOWN), set())
        self.assertEqual(parse_only(" , ", KNOWN), set())

    def test_single_and_comma_list(self):
        self.assertEqual(parse_only("030", KNOWN), {"030"})
        self.assertEqual(parse_only("030, 156,,seam", KNOWN), {"030", "156", "seam"})

    def test_unknown_name_fails_loudly(self):
        with self.assertRaises(ValueError) as cm:
            parse_only("030,03O", KNOWN)
        self.assertIn("03O", str(cm.exception))
        self.assertIn("156", str(cm.exception))

    def test_emu_gpu_declares_the_same_names(self):
        src = (ROOT / "tests" / "emu_gpu.py").read_text()
        m = re.search(r"^ONLY_SECTIONS = \(([^)]*)\)", src, re.M)
        self.assertIsNotNone(m)
        self.assertEqual(tuple(re.findall(r"'([^']+)'", m.group(1))), KNOWN)


if __name__ == "__main__":
    unittest.main()
