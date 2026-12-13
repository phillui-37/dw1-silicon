//! Community localization runtime: `DWF1` custom font pack loader and runtime language packs.
//!
//! - `DWF1` binary font pack format (little-endian, 24-byte header):
//!   - `[0..4]`   magic `"DWF1"`
//!   - `[4..6]`   `u16` format_version (`1`)
//!   - `[6..8]`   `u16` `num_glyphs` (`1..=65535`; last entry is the tofu fallback glyph)
//!   - `[8..12]`  `u32` `table_off` (`num_glyphs * 2` bytes of `u16` codepoints)
//!   - `[12..16]` `u32` `glyph_off` (`num_glyphs * 22` bytes; `11 * u16` rows per glyph, 0 = ink)
//!   - `[16..20]` `u32` `clut_off` (`0` = keep built-in CLUT, else 32 bytes of `16 * u16` BGR555)
//!   - `[20]`     `u8`  `encoding` (`0` = Shift-JIS u16, `1` = Big5, `2` = UTF-16LE)
//!   - `[21..24]` reserved (`[0, 0, 0]`)
//!
//! - Runtime language packs live under `<save_dir>/packs/<id>/` (or an explicit directory via
//!   `DW1_LANG_PACK=<dir>`), with a `pack.json` manifest naming an optional `font` (`.dwf1`)
//!   and optional equal-length disc script patches (`script_patches`). Standalone font packs can
//!   also be loaded directly via `DW1_FONT_PACK=<file.dwf1>`.

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::Deserialize;

pub const FONT_MAGIC: &[u8; 4] = b"DWF1";
pub const FONT_VERSION: u16 = 1;
pub const FONT_HEADER_LEN: usize = 24;
pub const GLYPH_ROWS: usize = 11;
pub const CLUT_ENTRIES: usize = 16;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum FontEncoding {
    ShiftJis = 0,
    Big5 = 1,
    Utf16Le = 2,
}

impl FontEncoding {
    fn from_byte(b: u8) -> Result<Self, String> {
        match b {
            0 => Ok(Self::ShiftJis),
            1 => Ok(Self::Big5),
            2 => Ok(Self::Utf16Le),
            other => Err(format!("unsupported font encoding id {other}")),
        }
    }
}

/// A validated `DWF1` font pack whose buffers can be handed directly to `font.c`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FontPack {
    pub encoding: FontEncoding,
    pub table: Vec<u16>,
    pub glyphs: Vec<u16>,
    pub clut: Option<[u16; CLUT_ENTRIES]>,
}

impl FontPack {
    pub fn num_glyphs(&self) -> usize {
        self.table.len()
    }

    pub fn parse(bytes: &[u8]) -> Result<Self, String> {
        if bytes.len() < FONT_HEADER_LEN {
            return Err(format!(
                "font pack too short ({} bytes, need at least {FONT_HEADER_LEN})",
                bytes.len()
            ));
        }
        if &bytes[0..4] != FONT_MAGIC {
            return Err("not a DWF1 font pack (bad magic)".to_string());
        }
        let u16_at = |off: usize| u16::from_le_bytes([bytes[off], bytes[off + 1]]);
        let u32_at = |off: usize| {
            u32::from_le_bytes([bytes[off], bytes[off + 1], bytes[off + 2], bytes[off + 3]])
        };
        let version = u16_at(4);
        if version != FONT_VERSION {
            return Err(format!(
                "unsupported DWF1 format version {version} (expected {FONT_VERSION})"
            ));
        }
        let num_glyphs = u16_at(6) as usize;
        if num_glyphs == 0 {
            return Err("DWF1 font pack has zero glyphs".to_string());
        }
        let table_off = u32_at(8) as usize;
        let glyph_off = u32_at(12) as usize;
        let clut_off = u32_at(16) as usize;
        let encoding = FontEncoding::from_byte(bytes[20])?;

        let table_bytes = num_glyphs
            .checked_mul(2)
            .ok_or_else(|| "table size overflow".to_string())?;
        let glyph_bytes = num_glyphs
            .checked_mul(GLYPH_ROWS * 2)
            .ok_or_else(|| "glyph size overflow".to_string())?;

        let table_slice = bytes
            .get(table_off..table_off.saturating_add(table_bytes))
            .filter(|s| s.len() == table_bytes)
            .ok_or_else(|| "DWF1 codepoint table extends past end of file".to_string())?;
        let glyph_slice = bytes
            .get(glyph_off..glyph_off.saturating_add(glyph_bytes))
            .filter(|s| s.len() == glyph_bytes)
            .ok_or_else(|| "DWF1 glyph data extends past end of file".to_string())?;

        let table: Vec<u16> = table_slice
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();
        let glyphs: Vec<u16> = glyph_slice
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();

        let clut = if clut_off == 0 {
            None
        } else {
            let clut_bytes = CLUT_ENTRIES * 2;
            let clut_slice = bytes
                .get(clut_off..clut_off.saturating_add(clut_bytes))
                .filter(|s| s.len() == clut_bytes)
                .ok_or_else(|| "DWF1 CLUT extends past end of file".to_string())?;
            let mut arr = [0u16; CLUT_ENTRIES];
            for (dst, chunk) in arr.iter_mut().zip(clut_slice.chunks_exact(2)) {
                *dst = u16::from_le_bytes([chunk[0], chunk[1]]);
            }
            Some(arr)
        };

        Ok(Self {
            encoding,
            table,
            glyphs,
            clut,
        })
    }

    pub fn load_file(path: &Path) -> Result<Self, String> {
        let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
        Self::parse(&bytes).map_err(|e| format!("{}: {e}", path.display()))
    }

    #[cfg(test)]
    pub fn encode(&self) -> Vec<u8> {
        assert!(!self.table.is_empty() && self.table.len() <= u16::MAX as usize);
        assert_eq!(self.glyphs.len(), self.table.len() * GLYPH_ROWS);
        let table_off = FONT_HEADER_LEN as u32;
        let glyph_off = table_off + (self.table.len() * 2) as u32;
        let clut_off = if self.clut.is_some() {
            glyph_off + (self.glyphs.len() * 2) as u32
        } else {
            0
        };
        let mut out = Vec::new();
        out.extend_from_slice(FONT_MAGIC);
        out.extend_from_slice(&FONT_VERSION.to_le_bytes());
        out.extend_from_slice(&(self.table.len() as u16).to_le_bytes());
        out.extend_from_slice(&table_off.to_le_bytes());
        out.extend_from_slice(&glyph_off.to_le_bytes());
        out.extend_from_slice(&clut_off.to_le_bytes());
        out.push(self.encoding as u8);
        out.extend_from_slice(&[0u8; 3]);
        for &code in &self.table {
            out.extend_from_slice(&code.to_le_bytes());
        }
        for &row in &self.glyphs {
            out.extend_from_slice(&row.to_le_bytes());
        }
        if let Some(clut) = self.clut {
            for entry in clut {
                out.extend_from_slice(&entry.to_le_bytes());
            }
        }
        out
    }
}

#[derive(Debug, Deserialize)]
struct PackManifest {
    format: u32,
    id: String,
    #[serde(default)]
    name: Option<String>,
    #[serde(default)]
    font: Option<String>,
    #[serde(default)]
    script_patches: Vec<ScriptPatchSpec>,
}

#[derive(Debug, Deserialize)]
struct ScriptPatchSpec {
    file: String,
    find_hex: String,
    replace_hex: String,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ScriptPatch {
    pub file: String,
    pub find: Vec<u8>,
    pub replace: Vec<u8>,
}

#[derive(Clone, Debug)]
pub struct LangPack {
    pub id: String,
    pub name: String,
    pub font: Option<FontPack>,
    pub script_patches: Vec<ScriptPatch>,
}

fn decode_hex(raw: &str) -> Result<Vec<u8>, String> {
    let clean: String = raw.chars().filter(|c| !c.is_whitespace()).collect();
    if clean.is_empty() || !clean.len().is_multiple_of(2) {
        return Err(format!("invalid hex string length ({})", clean.len()));
    }
    let mut out = Vec::with_capacity(clean.len() / 2);
    for i in (0..clean.len()).step_by(2) {
        let byte = u8::from_str_radix(&clean[i..i + 2], 16)
            .map_err(|_| format!("invalid hex byte `{}`", &clean[i..i + 2]))?;
        out.push(byte);
    }
    Ok(out)
}

fn safe_relative(dir: &Path, rel: &str) -> Result<PathBuf, String> {
    let p = Path::new(rel);
    if p.is_absolute()
        || p.components()
            .any(|c| matches!(c, std::path::Component::ParentDir))
    {
        return Err(format!("pack path must stay inside pack directory: {rel:?}"));
    }
    Ok(dir.join(p))
}

impl LangPack {
    pub fn load(dir: &Path) -> Result<Self, String> {
        let manifest_path = dir.join("pack.json");
        let text = std::fs::read_to_string(&manifest_path)
            .map_err(|e| format!("{}: {e}", manifest_path.display()))?;
        let manifest: PackManifest = serde_json::from_str(&text)
            .map_err(|e| format!("{}: {e}", manifest_path.display()))?;
        if manifest.format != 1 {
            return Err(format!(
                "{}: unsupported pack manifest format {} (expected 1)",
                manifest_path.display(),
                manifest.format
            ));
        }
        if manifest.id.is_empty()
            || !manifest
                .id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        {
            return Err(format!(
                "{}: invalid language pack id {:?}",
                manifest_path.display(),
                manifest.id
            ));
        }
        let font = match manifest.font.as_deref() {
            Some(rel) if !rel.is_empty() => {
                let font_path = safe_relative(dir, rel)?;
                Some(FontPack::load_file(&font_path)?)
            }
            _ => None,
        };
        let mut script_patches = Vec::with_capacity(manifest.script_patches.len());
        for (idx, patch) in manifest.script_patches.iter().enumerate() {
            let find = decode_hex(&patch.find_hex)
                .map_err(|e| format!("script_patches[{idx}].find_hex: {e}"))?;
            let replace = decode_hex(&patch.replace_hex)
                .map_err(|e| format!("script_patches[{idx}].replace_hex: {e}"))?;
            if find.len() != replace.len() {
                return Err(format!(
                    "script_patches[{idx}] ({}) length mismatch: find {} bytes vs replace {} bytes",
                    patch.file,
                    find.len(),
                    replace.len()
                ));
            }
            script_patches.push(ScriptPatch {
                file: patch.file.clone(),
                find,
                replace,
            });
        }
        Ok(Self {
            name: manifest.name.unwrap_or_else(|| manifest.id.clone()),
            id: manifest.id,
            font,
            script_patches,
        })
    }
}

unsafe extern "C" {
    fn dw1_set_custom_font(
        table: *const u16,
        glyphs: *const u16,
        num_glyphs: i32,
        clut: *const u16,
    );
    fn dw1_reset_custom_font();
    #[cfg(test)]
    fn dw1_custom_font_glyph_count() -> i32;
    #[cfg(test)]
    fn dw1_lookup_glyph_rows(code: u16) -> *const u16;
}

/// Holds the active custom `FontPack` so the raw pointers registered with `font.c` remain valid
/// until replaced or reset.
static ACTIVE_FONT: Mutex<Option<Box<FontPack>>> = Mutex::new(None);

/// Installs `pack` into `font.c` at runtime. Safe to call repeatedly to switch languages.
pub fn install_font_pack(pack: FontPack) {
    let mut guard = ACTIVE_FONT.lock().unwrap();
    // Detach pointers in C before dropping any previous backing buffer.
    unsafe { dw1_reset_custom_font() };
    let boxed = Box::new(pack);
    let table_ptr = boxed.table.as_ptr();
    let glyphs_ptr = boxed.glyphs.as_ptr();
    let count = boxed.table.len() as i32;
    let clut_ptr = boxed
        .clut
        .as_ref()
        .map_or(std::ptr::null(), |c| c.as_ptr());
    unsafe { dw1_set_custom_font(table_ptr, glyphs_ptr, count, clut_ptr) };
    *guard = Some(boxed);
}

/// Restores the compiled-in font table in `font.c`.
pub fn reset_font_pack() {
    let mut guard = ACTIVE_FONT.lock().unwrap();
    unsafe { dw1_reset_custom_font() };
    *guard = None;
}

fn apply_script_patches(patches: &[ScriptPatch]) {
    if patches.is_empty() || !psyq::libcd::disc_inserted() {
        return;
    }
    let mut by_file: std::collections::BTreeMap<&str, Vec<&ScriptPatch>> =
        std::collections::BTreeMap::new();
    for patch in patches {
        by_file.entry(patch.file.as_str()).or_default().push(patch);
    }
    for (file, file_patches) in by_file {
        let mut applied = 0usize;
        let result = psyq::libcd::patch_file(file, |data| {
            let mut edits = Vec::new();
            for patch in &file_patches {
                for (offset, window) in data.windows(patch.find.len()).enumerate() {
                    if window == patch.find.as_slice() {
                        edits.push((offset, patch.replace.clone()));
                        applied += 1;
                    }
                }
            }
            edits
        });
        match result {
            Ok(_) => eprintln!("dw1: i18n: applied {applied} patch(es) to {file}"),
            Err(e) => eprintln!("dw1: i18n: could not patch {file}: {e}"),
        }
    }
}

/// Resolves `<save_dir>/packs/<lang>` for a configured language id.
pub fn pack_dir_for(save_dir: &Path, lang: &str) -> PathBuf {
    save_dir.join("packs").join(lang)
}

/// Loads and applies a runtime language pack from `dir`, or resets to built-in defaults if `None`.
pub fn switch_language_dir(dir: Option<&Path>) -> Result<(), String> {
    let Some(dir) = dir else {
        reset_font_pack();
        return Ok(());
    };
    let pack = LangPack::load(dir)?;
    if let Some(font) = pack.font {
        let glyphs = font.num_glyphs();
        install_font_pack(font);
        eprintln!(
            "dw1: i18n: loaded font pack for {} ({}, {glyphs} glyphs)",
            pack.name, pack.id
        );
    } else {
        reset_font_pack();
    }
    apply_script_patches(&pack.script_patches);
    Ok(())
}

/// Applies runtime localization overrides at startup (after disc insertion):
/// 1. `DW1_LANG_PACK=<dir>` loads the pack directory directly.
/// 2. Else if `settings_lang` is not `"default"`, loads `<save_dir>/packs/<settings_lang>/`.
/// 3. `DW1_FONT_PACK=<file.dwf1>` (if set) overrides the font pack on top.
pub fn apply_at_startup(settings_lang: &str) {
    if let Some(dir) = std::env::var_os("DW1_LANG_PACK").filter(|v| !v.is_empty()) {
        if let Err(e) = switch_language_dir(Some(Path::new(&dir))) {
            eprintln!("dw1: DW1_LANG_PACK: {e}");
        }
    } else if !settings_lang.is_empty() && settings_lang != "default" {
        if let Some(save_dir) = crate::save_dir() {
            let dir = pack_dir_for(&save_dir, settings_lang);
            if let Err(e) = switch_language_dir(Some(&dir)) {
                eprintln!("dw1: language `{settings_lang}`: {e}");
            }
        }
    }

    if let Some(font_path) = std::env::var_os("DW1_FONT_PACK").filter(|v| !v.is_empty()) {
        match FontPack::load_file(Path::new(&font_path)) {
            Ok(font) => {
                let count = font.num_glyphs();
                install_font_pack(font);
                eprintln!(
                    "dw1: DW1_FONT_PACK: loaded {} ({count} glyphs)",
                    Path::new(&font_path).display()
                );
            }
            Err(e) => eprintln!("dw1: DW1_FONT_PACK: {e}"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    static FFI_TEST_LOCK: Mutex<()> = Mutex::new(());

    fn sample_font() -> FontPack {
        // Two glyphs: 0x82A0 ('あ') with row pattern 0xAAA0, and fallback 0x0000 with 0x5550.
        let mut glyphs = Vec::with_capacity(2 * GLYPH_ROWS);
        glyphs.extend([0xAAA0u16; GLYPH_ROWS]);
        glyphs.extend([0x5550u16; GLYPH_ROWS]);
        FontPack {
            encoding: FontEncoding::ShiftJis,
            table: vec![0x82A0, 0x0000],
            glyphs,
            clut: Some([0x0000, 0x7FFF, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
        }
    }

    #[test]
    fn dwf1_font_pack_round_trips_and_rejects_malformed() {
        let pack = sample_font();
        let bytes = pack.encode();
        assert_eq!(FontPack::parse(&bytes).unwrap(), pack);

        assert!(FontPack::parse(b"SHORT").is_err());
        let mut bad_magic = bytes.clone();
        bad_magic[0] = b'X';
        assert!(FontPack::parse(&bad_magic).unwrap_err().contains("magic"));

        let mut bad_ver = bytes.clone();
        bad_ver[4] = 9;
        assert!(FontPack::parse(&bad_ver).unwrap_err().contains("version"));

        let truncated = &bytes[..bytes.len() - 4];
        assert!(FontPack::parse(truncated).is_err());
    }

    #[test]
    fn custom_font_hook_switches_and_resets_in_c() {
        let _lock = FFI_TEST_LOCK.lock().unwrap();
        reset_font_pack();
        assert_eq!(unsafe { dw1_custom_font_glyph_count() }, 0);
        assert!(unsafe { dw1_lookup_glyph_rows(0x82A0) }.is_null());

        install_font_pack(sample_font());
        assert_eq!(unsafe { dw1_custom_font_glyph_count() }, 2);
        let mapped = unsafe { dw1_lookup_glyph_rows(0x82A0) };
        assert!(!mapped.is_null());
        let mapped_rows = unsafe { std::slice::from_raw_parts(mapped, GLYPH_ROWS) };
        assert_eq!(mapped_rows, &[0xAAA0u16; GLYPH_ROWS]);

        // Unmapped codepoint resolves to the last (fallback) glyph.
        let unmapped = unsafe { dw1_lookup_glyph_rows(0x9999) };
        assert!(!unmapped.is_null());
        let fallback_rows = unsafe { std::slice::from_raw_parts(unmapped, GLYPH_ROWS) };
        assert_eq!(fallback_rows, &[0x5550u16; GLYPH_ROWS]);

        reset_font_pack();
        assert_eq!(unsafe { dw1_custom_font_glyph_count() }, 0);
        assert!(unsafe { dw1_lookup_glyph_rows(0x82A0) }.is_null());
    }

    #[test]
    fn lang_pack_validates_manifest_and_switches_runtime() {
        let _lock = FFI_TEST_LOCK.lock().unwrap();
        let dir = std::env::temp_dir().join(format!("dw1-i18n-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();

        let font = sample_font();
        std::fs::write(dir.join("font.dwf1"), font.encode()).unwrap();
        std::fs::write(
            dir.join("pack.json"),
            r#"{
                "format": 1,
                "id": "zh_hant",
                "name": "Traditional Chinese",
                "font": "font.dwf1",
                "script_patches": [
                    { "file": "\\SCN\\DG.SCN", "find_hex": "82A082A2", "replace_hex": "82A08140" }
                ]
            }"#,
        )
        .unwrap();

        let loaded = LangPack::load(&dir).unwrap();
        assert_eq!(loaded.id, "zh_hant");
        assert_eq!(loaded.font.as_ref().unwrap().num_glyphs(), 2);
        assert_eq!(loaded.script_patches.len(), 1);

        // Runtime switch installs font and None resets it cleanly.
        switch_language_dir(Some(&dir)).unwrap();
        assert_eq!(unsafe { dw1_custom_font_glyph_count() }, 2);
        switch_language_dir(None).unwrap();
        assert_eq!(unsafe { dw1_custom_font_glyph_count() }, 0);

        // Reject unequal-length script patches (would desync script bytecode offsets).
        std::fs::write(
            dir.join("pack.json"),
            r#"{
                "format": 1,
                "id": "zh_hant",
                "script_patches": [
                    { "file": "\\SCN\\DG.SCN", "find_hex": "82A0", "replace_hex": "82A08140" }
                ]
            }"#,
        )
        .unwrap();
        assert!(LangPack::load(&dir).unwrap_err().contains("length mismatch"));

        // Reject path traversal in font path.
        std::fs::write(
            dir.join("pack.json"),
            r#"{ "format": 1, "id": "zh_hant", "font": "../escape.dwf1" }"#,
        )
        .unwrap();
        assert!(LangPack::load(&dir).unwrap_err().contains("stay inside"));

        std::fs::remove_dir_all(&dir).unwrap();
    }
}
