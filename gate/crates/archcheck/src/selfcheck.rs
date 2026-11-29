//! selfcheck - D-proc-79: every crate root under gate/ starts with `#![forbid(unsafe_code)]`.
//!
//! A crate is a directory under gate/ (gate/target skipped) whose Cargo.toml has a `[package]`. Its roots are
//! src/lib.rs, src/main.rs, src/bin/*.rs, tests/*.rs, examples/*.rs, benches/*.rs and build.rs, where present. The
//! attribute must come before the first item (only comments, blank lines and other inner attributes above it).

use std::fs;
use std::path::{Path, PathBuf};

use crate::Report;
use crate::util::{read_text, rel_of};

const ATTR: &str = "#![forbid(unsafe_code)]";

fn crates(dir: &Path, out: &mut Vec<PathBuf>) {
    let manifest = dir.join("Cargo.toml");
    if read_text(&manifest).is_ok_and(|t| t.lines().any(|l| l.trim() == "[package]")) {
        out.push(dir.to_path_buf());
    }
    let Ok(rd) = fs::read_dir(dir) else { return };
    let mut subs: Vec<PathBuf> = rd
        .flatten()
        .filter(|e| e.file_type().is_ok_and(|t| t.is_dir()))
        .map(|e| e.path())
        .filter(|p| p.file_name().is_some_and(|n| n != "target" && !n.to_string_lossy().starts_with('.')))
        .collect();
    subs.sort();
    for s in subs {
        crates(&s, out);
    }
}

fn rs_in(dir: &Path) -> Vec<PathBuf> {
    let Ok(rd) = fs::read_dir(dir) else { return vec![] };
    let mut v: Vec<PathBuf> = rd.flatten().map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "rs")).collect();
    v.sort();
    v
}

/// The crate root files of one crate directory.
#[must_use]
pub fn roots(krate: &Path) -> Vec<PathBuf> {
    let mut v: Vec<PathBuf> = ["src/lib.rs", "src/main.rs", "build.rs"].iter().map(|r| krate.join(r)).filter(|p| p.is_file()).collect();
    for d in ["src/bin", "tests", "examples", "benches"] {
        v.extend(rs_in(&krate.join(d)));
    }
    v
}

/// Whether the attribute is present before the first item.
#[must_use]
pub fn forbids_unsafe(text: &str) -> bool {
    let mut in_block = false;
    for line in text.lines() {
        let l = line.trim();
        if in_block {
            in_block = !l.contains("*/");
            continue;
        }
        if l.is_empty() || l.starts_with("//") {
            continue;
        }
        if l.starts_with("/*") {
            in_block = !l.contains("*/");
            continue;
        }
        if l == ATTR {
            return true;
        }
        if !l.starts_with("#![") {
            return false;
        }
    }
    false
}

/// The check over `root/gate`.
#[must_use]
pub fn run(root: &Path) -> Report {
    let mut r = Report::default();
    let mut ks = Vec::new();
    crates(&root.join("gate"), &mut ks);
    let mut n = 0;
    let mut bad = 0;
    for k in &ks {
        for f in roots(k) {
            n += 1;
            if !read_text(&f).is_ok_and(|t| forbids_unsafe(&t)) {
                bad += 1;
                r.lines.push(format!("FAIL {}: crate root without {ATTR} before its first item", rel_of(&f, root)));
            }
        }
    }
    if ks.is_empty() {
        r.lines.push("FAIL selfcheck: no crate found under gate/".into());
        return r;
    }
    if bad > 0 {
        r.lines.push(format!("selfcheck: FAILED ({bad} crate root(s) without {ATTR})"));
        return r;
    }
    r.lines.push(format!("selfcheck: {n} crate root(s) in {} crate(s), all {ATTR}", ks.len()));
    r.ok = true;
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::testutil::{TempTree, repo_root};

    #[test]
    fn attribute_position() {
        assert!(forbids_unsafe("//! doc\n/* x\n y */\n#![allow(x)]\n#![forbid(unsafe_code)]\nfn main() {}\n"));
        assert!(!forbids_unsafe("fn main() {}\n#![forbid(unsafe_code)]\n"));
        assert!(!forbids_unsafe("//! #![forbid(unsafe_code)]\nfn main() {}\n"));
    }

    #[test]
    fn a_crate_without_it_fails() {
        let t = TempTree::new("self");
        t.write("gate/Cargo.toml", "[workspace]\nmembers = [\"a\"]\n");
        t.write("gate/a/Cargo.toml", "[package]\nname = \"a\"\n");
        t.write("gate/a/src/lib.rs", "#![forbid(unsafe_code)]\n");
        t.write("gate/a/tests/it.rs", "#[test]\nfn t() {}\n");
        t.write("gate/target/x/Cargo.toml", "[package]\n");
        let r = run(&t.0);
        assert!(!r.ok);
        assert!(r.text().contains("FAIL gate/a/tests/it.rs"), "{}", r.text());
        t.write("gate/a/tests/it.rs", "#![forbid(unsafe_code)]\n#[test]\nfn t() {}\n");
        assert!(run(&t.0).ok);
    }

    #[test]
    fn real_tree_passes() {
        let r = run(&repo_root());
        assert!(r.ok, "{}", r.text());
    }
}
