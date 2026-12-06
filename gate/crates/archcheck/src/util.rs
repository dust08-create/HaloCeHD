//! Helpers shared by the checks, written to behave like the Python they replace (text mode reads, `str.strip`,
//! `os.walk` order, the `path:function reason` allowlist format).

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

/// A file read the way Python's `open(path, encoding='utf-8', errors='replace').read()` does: invalid UTF-8 replaced,
/// universal newlines (`\r\n` and a lone `\r` become `\n`).
///
/// # Errors
/// The file cannot be read.
pub fn read_text(path: &Path) -> std::io::Result<String> {
    let bytes = fs::read(path)?;
    Ok(normalize_newlines(&String::from_utf8_lossy(&bytes)))
}

#[must_use]
pub fn normalize_newlines(s: &str) -> String {
    if !s.contains('\r') {
        return s.to_owned();
    }
    s.replace("\r\n", "\n").replace('\r', "\n")
}

/// Python's `str.isspace` (Rust's `char::is_whitespace` lacks U+001C..U+001F).
#[must_use]
pub fn py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// Python's regex `\w` for `str` patterns.
#[must_use]
pub fn py_word(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

/// Python's `str.strip()`.
#[must_use]
pub fn py_strip(s: &str) -> &str {
    s.trim_matches(py_space)
}

/// Python's `int(s, base)` for base 10 or 16: single underscores between digits, an optional 0x prefix in base 16;
/// None where Python raises `ValueError` (or the value does not fit 128 bits).
#[must_use]
pub fn py_int(s: &str, base: u32) -> Option<u128> {
    let mut body = s;
    let mut after_prefix = false;
    if base == 16 && (body.starts_with("0x") || body.starts_with("0X")) {
        body = &body[2..];
        after_prefix = true;
    }
    if body.is_empty() || body.ends_with('_') || body.contains("__") || (body.starts_with('_') && !after_prefix) {
        return None;
    }
    let digits: String = body.chars().filter(|&c| c != '_').collect();
    if digits.is_empty() || !digits.chars().all(|c| c.is_digit(base)) {
        return None;
    }
    u128::from_str_radix(&digits, base).ok()
}

/// A `path:function reason` allowlist / baseline file.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Allow {
    /// `path:function` -> reason
    pub allow: BTreeMap<String, String>,
    /// (1-based line number, stripped text) of lines without a reason
    pub bad: Vec<(usize, String)>,
}

/// Loads an allowlist the way `load_allow` did: `#` comments and blank lines skipped, the key is the text before the
/// first space, a key without `:` or without a reason is a bad line. A missing file is empty.
#[must_use]
pub fn load_allow(path: &Path) -> Allow {
    let mut out = Allow::default();
    let Ok(text) = read_text(path) else { return out };
    for (i, line) in text.split_inclusive('\n').enumerate() {
        let s = py_strip(line);
        if s.is_empty() || s.starts_with('#') {
            continue;
        }
        let (key, reason) = s.split_once(' ').unwrap_or((s, ""));
        let reason = py_strip(reason);
        if !key.contains(':') || reason.is_empty() {
            out.bad.push((i + 1, s.to_owned()));
        } else {
            out.allow.insert(key.to_owned(), reason.to_owned());
        }
    }
    out
}

/// The repository-relative form of `path`, `/` separated.
#[must_use]
pub fn rel_of(path: &Path, root: &Path) -> String {
    let rel = path.strip_prefix(root).unwrap_or(path);
    rel.components().map(|c| c.as_os_str().to_string_lossy().into_owned()).collect::<Vec<_>>().join("/")
}

/// Files under `root/src` in `os.walk` order (a directory's files sorted, then its subdirectories sorted; any
/// directory named `gen` pruned; symlinked directories listed but not entered), filtered by suffix.
#[must_use]
pub fn walk_src(root: &Path, suffixes: &[&str]) -> Vec<PathBuf> {
    let mut out = Vec::new();
    walk_dir(&root.join("src"), suffixes, &mut out);
    out
}

fn walk_dir(dir: &Path, suffixes: &[&str], out: &mut Vec<PathBuf>) {
    let Ok(rd) = fs::read_dir(dir) else { return };
    let mut files = Vec::new();
    let mut dirs = Vec::new();
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        let p = e.path();
        if fs::metadata(&p).is_ok_and(|m| m.is_dir()) {
            if name != "gen" {
                let link = fs::symlink_metadata(&p).is_ok_and(|m| m.file_type().is_symlink());
                dirs.push((name, p, link));
            }
        } else {
            files.push((name, p));
        }
    }
    files.sort();
    dirs.sort();
    for (name, p) in files {
        if suffixes.iter().any(|s| name.ends_with(s)) {
            out.push(p);
        }
    }
    for (_, p, link) in dirs {
        if !link {
            walk_dir(&p, suffixes, out);
        }
    }
}

/// Python `glob.glob(os.path.join(root, pattern), recursive=True)`: existing paths, `*` not matching a leading dot.
#[must_use]
pub fn py_glob(root: &Path, pattern: &str) -> Vec<PathBuf> {
    let full = format!("{}/{}", glob::Pattern::escape(&root.to_string_lossy()), pattern);
    let opts = glob::MatchOptions { case_sensitive: true, require_literal_separator: true, require_literal_leading_dot: true };
    glob::glob_with(&full, opts).map(|paths| paths.flatten().collect()).unwrap_or_default()
}

/// Number of `\n` in `chars[..end]`, plus one: the 1-based line of offset `end`.
#[must_use]
pub fn line_of(chars: &[char], end: usize) -> usize {
    chars[..end.min(chars.len())].iter().filter(|&&c| c == '\n').count() + 1
}

/// The nearest preceding asm label for each offset: labels are `^([A-Za-z_]\w*)\s*:` (multi-line), '<top>' before
/// any. Offsets are char indices into `chars`.
#[must_use]
pub fn asm_labels(chars: &[char]) -> Vec<(usize, String)> {
    let n = chars.len();
    let mut out = Vec::new();
    let mut i = 0;
    while i < n {
        let bol = i == 0 || chars[i - 1] == '\n';
        if bol && (chars[i].is_ascii_alphabetic() || chars[i] == '_') {
            let mut j = i + 1;
            while j < n && py_word(chars[j]) {
                j += 1;
            }
            let mut k = j;
            while k < n && py_space(chars[k]) {
                k += 1;
            }
            if k < n && chars[k] == ':' {
                out.push((i, chars[i..j].iter().collect()));
                i = k + 1;
                continue;
            }
        }
        i += 1;
    }
    out
}

/// The label in force at offset `p` (the last label starting at or before `p`).
#[must_use]
pub fn label_at(labels: &[(usize, String)], p: usize) -> String {
    let mut name = "<top>";
    for (start, lab) in labels {
        if *start > p {
            break;
        }
        name = lab;
    }
    name.to_owned()
}

#[cfg(test)]
pub(crate) mod testutil {
    use std::fs;
    use std::path::{Path, PathBuf};
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// A real temporary directory tree, removed on drop.
    pub(crate) struct TempTree(pub PathBuf);

    impl TempTree {
        pub(crate) fn new(tag: &str) -> Self {
            static N: AtomicUsize = AtomicUsize::new(0);
            let p = std::env::temp_dir().join(format!("archcheck-{tag}-{}-{}", std::process::id(), N.fetch_add(1, Ordering::SeqCst)));
            let _ = fs::remove_dir_all(&p);
            fs::create_dir_all(&p).unwrap();
            TempTree(p)
        }
        pub(crate) fn write(&self, rel: &str, text: &str) {
            let p = self.0.join(rel);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(p, text).unwrap();
        }
    }

    impl Drop for TempTree {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    /// The repository this crate is in (gate/crates/archcheck/../../..).
    pub(crate) fn repo_root() -> PathBuf {
        let p = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        // Windows: canonicalize gives a `//?/` verbatim path that never equals the plain paths a glob returns
        match p.to_str().and_then(|s| s.strip_prefix(r"\\?\")) {
            Some(plain) => PathBuf::from(plain),
            None => p,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn py_int_rules() {
        assert_eq!(py_int("165", 10), Some(165));
        assert_eq!(py_int("0165", 10), Some(165));
        assert_eq!(py_int("1_65", 10), Some(165));
        assert_eq!(py_int("_165", 10), None);
        assert_eq!(py_int("A5", 16), Some(165));
        assert_eq!(py_int("0xA5", 16), Some(165));
        assert_eq!(py_int("0x_A5", 16), Some(165));
        assert_eq!(py_int("", 16), None);
        assert_eq!(py_int("wr", 10), None);
    }

    #[test]
    fn newlines_are_universal() {
        assert_eq!(normalize_newlines("a\r\nb\rc\n"), "a\nb\nc\n");
    }
}
