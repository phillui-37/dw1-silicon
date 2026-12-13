#!/usr/bin/env python3
"""Compile a DWF1 binary font pack and optionally check glyph coverage against translation YAMLs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import struct
import sys

FONT_MAGIC = b"DWF1"
FONT_VERSION = 1
FONT_HEADER_LEN = 24
GLYPH_WIDTH = 12
GLYPH_HEIGHT = 11
CLUT_ENTRIES = 16

ENCODINGS = {
    "sjis": 0,
    "big5": 1,
    "utf16le": 2,
}


def encode_row_pattern(row: str) -> int:
    """Encode a 12-char '#' (ink) / '.' (empty) row into font.c's 1bpp u16 (bit 0 = ink)."""
    if len(row) != GLYPH_WIDTH:
        raise ValueError(f"glyph row must be {GLYPH_WIDTH} chars wide, got {len(row)}: {row!r}")
    word = 0xFFFF
    for col, ch in enumerate(row):
        if ch == "#":
            word &= ~(1 << (15 - col))
        elif ch in (".", " "):
            pass
        else:
            raise ValueError(f"invalid glyph pixel char {ch!r} (expected '#' or '.')")
    return word


def encode_char_codepoint(char: str, encoding: str) -> int:
    if len(char) != 1:
        raise ValueError(f"expected single character, got {char!r}")
    if encoding == "sjis":
        raw = char.encode("cp932")
    elif encoding == "big5":
        raw = char.encode("big5")
    elif encoding == "utf16le":
        raw = char.encode("utf-16-le")
        return struct.unpack("<H", raw)[0]
    else:
        raise ValueError(f"unsupported encoding {encoding!r}")
    if len(raw) == 1:
        return raw[0]
    if len(raw) == 2:
        return (raw[0] << 8) | raw[1]
    raise ValueError(f"character {char!r} did not encode to 1-2 bytes under {encoding}")


def parse_glyph_spec(spec: dict) -> tuple[str, list[int], list[int], list[int] | None]:
    """Parse a JSON glyph definition into (encoding, table, flattened_glyph_words, optional_clut)."""
    encoding = spec.get("encoding", "sjis")
    if encoding not in ENCODINGS:
        raise ValueError(f"unknown encoding {encoding!r}; expected one of {sorted(ENCODINGS)}")

    glyphs_in = spec.get("glyphs")
    if not isinstance(glyphs_in, list) or not glyphs_in:
        raise ValueError("font spec must contain a non-empty 'glyphs' list")

    table: list[int] = []
    words: list[int] = []
    for idx, entry in enumerate(glyphs_in):
        if "code" in entry:
            code = int(entry["code"], 0) if isinstance(entry["code"], str) else int(entry["code"])
        elif "char" in entry:
            code = encode_char_codepoint(entry["char"], encoding)
        else:
            raise ValueError(f"glyphs[{idx}] must define either 'code' or 'char'")
        if not (0 <= code <= 0xFFFF):
            raise ValueError(f"glyphs[{idx}] codepoint out of u16 range: {code:#x}")

        rows = entry.get("rows")
        if not isinstance(rows, list) or len(rows) != GLYPH_HEIGHT:
            raise ValueError(f"glyphs[{idx}] must have exactly {GLYPH_HEIGHT} rows")
        for row in rows:
            words.append(encode_row_pattern(row))
        table.append(code)

    clut = None
    if "clut" in spec and spec["clut"] is not None:
        raw_clut = spec["clut"]
        if not isinstance(raw_clut, list) or len(raw_clut) != CLUT_ENTRIES:
            raise ValueError(f"clut must have exactly {CLUT_ENTRIES} entries")
        clut = [int(v, 0) if isinstance(v, str) else int(v) for v in raw_clut]
        for v in clut:
            if not (0 <= v <= 0xFFFF):
                raise ValueError(f"clut entry out of u16 range: {v:#x}")

    return encoding, table, words, clut


def build_dwf1(encoding: str, table: list[int], words: list[int], clut: list[int] | None) -> bytes:
    num_glyphs = len(table)
    if num_glyphs == 0 or num_glyphs > 0xFFFF:
        raise ValueError(f"invalid glyph count: {num_glyphs}")
    if len(words) != num_glyphs * GLYPH_HEIGHT:
        raise ValueError("glyph word count mismatch")

    table_off = FONT_HEADER_LEN
    glyph_off = table_off + num_glyphs * 2
    clut_off = (glyph_off + len(words) * 2) if clut is not None else 0

    header = struct.pack(
        "<4sHHIIIB3s",
        FONT_MAGIC,
        FONT_VERSION,
        num_glyphs,
        table_off,
        glyph_off,
        clut_off,
        ENCODINGS[encoding],
        b"\x00\x00\x00",
    )
    body = bytearray()
    for code in table:
        body.extend(struct.pack("<H", code))
    for w in words:
        body.extend(struct.pack("<H", w))
    if clut is not None:
        for c in clut:
            body.extend(struct.pack("<H", c))
    return header + bytes(body)


def find_missing_glyphs(
    texts: list[str],
    available_codes: set[int],
    encoding: str,
) -> list[tuple[str, int | None]]:
    """Return sorted unique (char, code_or_none) pairs absent from available_codes."""
    missing: dict[str, int | None] = {}
    for text in texts:
        for ch in text:
            if ch in ("\n", "\r", "\t", " ", "\u3000"):
                continue
            try:
                code = encode_char_codepoint(ch, encoding)
            except (UnicodeEncodeError, ValueError):
                missing[ch] = None
                continue
            if code not in available_codes:
                missing[ch] = code
    return sorted(missing.items(), key=lambda item: item[0])


def collect_yaml_texts(path: Path, lang: str) -> list[str]:
    import yaml  # PyYAML is already required by decomp/tools/gen_text.py

    files = [path] if path.is_file() else sorted(path.rglob("*.yaml"))
    texts: list[str] = []
    for f in files:
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            continue
        for block in data.values():
            if not isinstance(block, dict):
                continue
            for entry in block.get("entries", []) or []:
                if not isinstance(entry, dict) or lang not in entry:
                    continue
                val = entry[lang]
                if isinstance(val, str):
                    texts.append(val)
                elif isinstance(val, list):
                    texts.extend(v for v in val if isinstance(v, str))
    return texts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Input JSON glyph specification")
    parser.add_argument("-o", "--output", type=Path, required=True, help="Output .dwf1 file")
    parser.add_argument(
        "--check-text",
        type=Path,
        default=None,
        help="Optional YAML file or directory to verify glyph coverage against",
    )
    parser.add_argument(
        "--lang",
        default="zh_hant",
        help="Language key in YAML files when --check-text is set (default: zh_hant)",
    )
    args = parser.parse_args(argv)

    spec = json.loads(args.input.read_text(encoding="utf-8"))
    encoding, table, words, clut = parse_glyph_spec(spec)

    if args.check_text is not None:
        texts = collect_yaml_texts(args.check_text, args.lang)
        missing = find_missing_glyphs(texts, set(table), encoding)
        if missing:
            lines = [
                f"  {ch!r} ({f'{code:#06x}' if code is not None else 'unencodable'})"
                for ch, code in missing
            ]
            print(
                f"ERROR: {len(missing)} character(s) for lang={args.lang!r} missing from font pack:\n"
                + "\n".join(lines),
                file=sys.stderr,
            )
            return 1

    blob = build_dwf1(encoding, table, words, clut)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(blob)
    print(f"wrote {args.output} ({len(blob)} bytes, {len(table)} glyphs, encoding={encoding})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
