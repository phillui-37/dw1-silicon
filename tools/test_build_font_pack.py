#!/usr/bin/env python3
"""Unit tests for tools/build_font_pack.py."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_font_pack as bfp


SAMPLE_SPEC = {
    "encoding": "sjis",
    "clut": [0x0000, 0x7FFF] + [0] * 14,
    "glyphs": [
        {
            "char": "体",
            "rows": [
                ".....##.....",
                "....##......",
                "...########.",
                "....##.##...",
                "...##..##...",
                "..##...##...",
                ".##.######..",
                "....##.##...",
                "....##.##...",
                "....##.##...",
                "............",
            ],
        },
        {
            "code": "0x0000",
            "rows": [
                "############",
                "#..........#",
                "#..........#",
                "#..........#",
                "#..........#",
                "#..........#",
                "#..........#",
                "#..........#",
                "#..........#",
                "#..........#",
                "############",
            ],
        },
    ],
}


class BuildFontPackTests(unittest.TestCase):
    def test_encode_row_pattern_uses_zero_for_ink(self):
        # All dots -> 0xFFFF (no ink); all '#' -> 0x000F (top 12 bits cleared, low 4 pad bits 1).
        self.assertEqual(bfp.encode_row_pattern("." * 12), 0xFFFF)
        self.assertEqual(bfp.encode_row_pattern("#" * 12), 0x000F)
        self.assertEqual(bfp.encode_row_pattern("#" + "." * 11), 0x7FFF)

    def test_build_dwf1_header_and_payload(self):
        enc, table, words, clut = bfp.parse_glyph_spec(SAMPLE_SPEC)
        blob = bfp.build_dwf1(enc, table, words, clut)
        magic, ver, count, table_off, glyph_off, clut_off, enc_id = struct.unpack_from(
            "<4sHHIIIB", blob, 0
        )
        self.assertEqual(magic, b"DWF1")
        self.assertEqual(ver, 1)
        self.assertEqual(count, 2)
        self.assertEqual(table_off, 24)
        self.assertEqual(glyph_off, 24 + 4)
        self.assertEqual(clut_off, 24 + 4 + 44)
        self.assertEqual(enc_id, 0)
        self.assertEqual(len(blob), 24 + 4 + 44 + 32)

    def test_coverage_check_fails_loudly_on_missing_glyph(self):
        enc, table, _, _ = bfp.parse_glyph_spec(SAMPLE_SPEC)
        self.assertEqual(bfp.find_missing_glyphs(["体"], set(table), enc), [])
        missing = bfp.find_missing_glyphs(["体力"], set(table), enc)
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0][0], "力")

    def test_cli_compiles_template_sample(self):
        repo = Path(__file__).resolve().parent.parent
        sample = repo / "docs/localization-template/font-sample.json"
        if not sample.exists():
            self.skipTest("template font-sample.json not present")
        with tempfile.TemporaryDirectory(prefix="dw1-font-test-") as tmp:
            out = Path(tmp) / "font.dwf1"
            rc = bfp.main([str(sample), "-o", str(out)])
            self.assertEqual(rc, 0)
            self.assertTrue(out.read_bytes().startswith(b"DWF1"))


if __name__ == "__main__":
    unittest.main()
