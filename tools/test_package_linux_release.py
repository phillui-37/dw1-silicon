#!/usr/bin/env python3
"""Unit tests for tools/package_linux_release.py."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import package_linux_release as pkg


SAMPLE_READELF = """
Version needs section '.gnu.version_r' contains 3 entries:
  0x0000: Version: 1  File: libc.so.6  Cnt: 6
  0x0010:   Name: GLIBC_2.2.5  Flags: none  Version: 14
  0x0020:   Name: GLIBC_2.3.4  Flags: none  Version: 13
  0x0030:   Name: GLIBC_2.17  Flags: none  Version: 11
  0x0040:   Name: GLIBC_2.34  Flags: none  Version: 8
  0x0050:   Name: GLIBC_2.35  Flags: none  Version: 7
  0x0060: Version: 1  File: libgcc_s.so.1  Cnt: 1
  0x0070:   Name: GCC_3.3  Flags: none  Version: 12
"""


class PackageLinuxReleaseTests(unittest.TestCase):
    def test_parse_max_glibc_uses_numeric_comparison(self):
        self.assertEqual(pkg.parse_max_glibc(SAMPLE_READELF), (2, 35))
        self.assertEqual(pkg.parse_max_glibc("GLIBC_2.9 GLIBC_2.17 GLIBC_2.3.4"), (2, 17))
        with self.assertRaises(ValueError):
            pkg.parse_max_glibc("no glibc symbols here")

    def test_check_glibc_ceiling_accepts_baseline_and_rejects_newer(self):
        pkg.check_glibc_ceiling((2, 35), (2, 35))
        pkg.check_glibc_ceiling((2, 34), (2, 35))
        with self.assertRaises(RuntimeError) as ctx:
            pkg.check_glibc_ceiling((2, 43), (2, 35))
        self.assertIn("GLIBC_2.43", str(ctx.exception))
        self.assertIn("GLIBC_2.35", str(ctx.exception))

    def test_format_runtime_txt_reports_detected_glibc_and_ldd(self):
        text = pkg.format_runtime_txt((2, 35), "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6\n")
        self.assertIn("Highest required glibc symbol version: GLIBC_2.35", text)
        self.assertIn("glibc 2.35 or newer", text)
        self.assertIn("libc.so.6 => /lib/x86_64-linux-gnu/libc.so.6", text)

    def test_format_source_and_readme_txt_match_disc_target(self):
        src = pkg.format_source_txt("0.1.2", "v0.1.2", "deadbeef", "phillui-37/dw1-silicon", "jp_rev1")
        self.assertIn("Disc target: jp_rev1 (Japan, Rev 1)", src)
        self.assertIn("Tag: v0.1.2", src)
        readme = pkg.format_readme_txt("0.1.2", "jp_rev1")
        self.assertIn("Digimon World (Japan) (Rev 1)", readme)
        self.assertIn("RUNTIME.txt", readme)


if __name__ == "__main__":
    unittest.main()
