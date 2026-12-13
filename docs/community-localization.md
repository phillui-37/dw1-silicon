# Community Localization Guide

`dw1-silicon` supports two complementary localization workflows:

1. **Build-time text selection (`DW1_LANG=<key>`)** — compiles translated strings from `decomp/text/**/*.yaml` into the native executable (see [README.md](../README.md#community-localization-i18n)).
2. **Runtime font & language packs (`DWF1` + `pack.json`)** — replaces the `12×11` dialogue font table at runtime without rebuilding the executable or modifying the disc image, and optionally applies equal-length patches to disc script files (`\SCN\DG.SCN`).

Technical background on the PS1 JP font layout and glyph coverage is documented in [i18n-font-notes.md](i18n-font-notes.md).

---

## Quick Start (Runtime Language Pack)

A runtime pack is a folder placed under `<save_dir>/packs/<lang_id>/` (or pointed to directly with `DW1_LANG_PACK=/path/to/pack`):

```text
<save_dir>/packs/zh_hant/
├── pack.json
└── font.dwf1
```

Activate it in either of two ways:

- **Persistent setting (`settings.txt`)**:
  ```ini
  language = zh_hant
  ```
  Reset to built-in text/font with `language = default`.
- **Single-run environment overrides**:
  - `DW1_LANG_RUNTIME=zh_hant` — selects `<save_dir>/packs/zh_hant/` for one run.
  - `DW1_LANG_PACK=/path/to/my-pack` — loads a pack folder directly.
  - `DW1_FONT_PACK=/path/to/font.dwf1` — overrides only the font pack.

---

## `DWF1` Binary Font Pack Format

Little-endian, 24-byte header followed by the codepoint table, packed `12×11` 1bpp glyph rows (`bit == 0` means ink, bits 15..4 are columns 0..11), and an optional 16-entry PS1 BGR555 CLUT:

| Offset | Type | Field | Notes |
|---|---|---|---|
| `0..4` | `[u8; 4]` | `magic` | `"DWF1"` |
| `4..6` | `u16` | `format_version` | `1` |
| `6..8` | `u16` | `num_glyphs` | `1..=65535`; last glyph is the fallback tofu box |
| `8..12` | `u32` | `table_off` | `num_glyphs * 2` bytes (`u16` codepoints) |
| `12..16` | `u32` | `glyph_off` | `num_glyphs * 22` bytes (`11 * u16` rows per glyph) |
| `16..20` | `u32` | `clut_off` | `0` to keep built-in CLUT, else 32 bytes (`16 * u16`) |
| `20` | `u8` | `encoding` | `0` = Shift-JIS (`u16`), `1` = Big5, `2` = UTF-16LE |
| `21..24` | `[u8; 3]` | `reserved` | `[0, 0, 0]` |

Because the native runtime compiles `font.c` directly, installing a `DWF1` pack via `dw1_set_custom_font` builds a 64K direct lookup table (`O(1)` per glyph) and bypasses both the 992-glyph retail cap and the duplicate copy in `/MOV_REL.BIN`.

---

## Building a Font Pack & Checking Coverage

Starter files live in [`docs/localization-template/`](localization-template/):

- [`font-sample.json`](localization-template/font-sample.json) — `12×11` `#`/`.` bitmap source
- [`pack.json`](localization-template/pack.json) — runtime pack manifest template
- [`text-sample.yaml`](localization-template/text-sample.yaml) — YAML entry template for `decomp/text/**/*.yaml`

Compile a `DWF1` font pack and verify every character in your translation YAML is covered:

```sh
python3 tools/build_font_pack.py docs/localization-template/font-sample.json \
  -o my-pack/font.dwf1 \
  --check-text docs/localization-template/text-sample.yaml \
  --lang zh_hant
```

If any character in `--check-text` is missing from your font or unencodable under the pack's encoding, `build_font_pack.py` exits non-zero and prints every missing character and codepoint.

---

## Runtime Disc Script Patches (`script_patches`)

`pack.json` may include equal-length byte replacements applied in memory via `psyq::libcd::patch_file` (never mutating the disc image on disk):

```json
{
  "format": 1,
  "id": "zh_hant",
  "name": "Traditional Chinese",
  "font": "font.dwf1",
  "script_patches": [
    {
      "file": "\\SCN\\DG.SCN",
      "find_hex": "82A082A2",
      "replace_hex": "82A08140"
    }
  ]
}
```

`find_hex` and `replace_hex` must have identical byte lengths (pad shorter strings with full-width spaces `8140`) so script bytecode offsets stay intact. Mismatched lengths are rejected at load time.
