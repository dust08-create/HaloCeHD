//! selfcheck - D-proc-79: no unsafe code in the gate, with the compiler as the authority.
//!
//! 1. gate/Cargo.toml (parsed as TOML) sets `[workspace.lints.rust] unsafe_code = "forbid"`.
//! 2. `cargo metadata --no-deps` lists the workspace members; each member's manifest (parsed as TOML) has
//!    `[lints] workspace = true`, so rustc itself forbids unsafe code in every target of every member.
//! 3. Every Cargo.toml under gate/ (gate/target skipped) that has a `[package]` table is a workspace member, so no
//!    crate escapes the workspace lints.
//! 4. Second layer: every target root cargo reports (`targets[].src_path`, whatever `[lib] path` says) starts with
//!    `#![forbid(unsafe_code)]` before its first item; comments, including nested block comments, are skipped as
//!    rustc skips them.
//!
//! 5. `cargo metadata` with dependencies: every package outside the workspace with no source (a path or local
//!    package, which the workspace lints and `-F unsafe_code` do not reach) FAILS; so does a git source that
//!    gate/deny.toml `[sources] allow-git` does not list. Registry packages are left to `cargo deny`.
//!
//! The gate's clippy job also passes `-F unsafe_code`.

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use crate::Report;
use crate::util::{read_text, rel_of};

const ATTR: &str = "#![forbid(unsafe_code)]";

/// Whether `#![forbid(... unsafe_code ...)]` is an inner attribute before the first item: whitespace, line comments
/// and (nested) block comments are skipped; any other token ends the attribute section.
#[must_use]
pub fn forbids_unsafe(text: &str) -> bool {
    let c: Vec<char> = text.chars().collect();
    let n = c.len();
    let at = |i: usize, s: &str| s.chars().enumerate().all(|(k, ch)| c.get(i + k) == Some(&ch));
    let mut i = 0;
    loop {
        while i < n && c[i].is_whitespace() {
            i += 1;
        }
        if at(i, "//") {
            while i < n && c[i] != '\n' {
                i += 1;
            }
        } else if at(i, "/*") {
            let mut depth = 0usize;
            loop {
                if i >= n {
                    return false; // unterminated comment: rustc rejects the file
                }
                if at(i, "/*") {
                    depth += 1;
                    i += 2;
                } else if at(i, "*/") {
                    depth -= 1;
                    i += 2;
                    if depth == 0 {
                        break;
                    }
                } else {
                    i += 1;
                }
            }
        } else if at(i, "#![") {
            let start = i + 3;
            let mut depth = 1usize;
            let mut j = start;
            while j < n && depth > 0 {
                match c[j] {
                    '[' => depth += 1,
                    ']' => depth -= 1,
                    _ => {}
                }
                j += 1;
            }
            if depth > 0 {
                return false;
            }
            let inner: String = c[start..j - 1].iter().filter(|ch| !ch.is_whitespace()).collect();
            if let Some(list) = inner.strip_prefix("forbid(").and_then(|r| r.strip_suffix(')'))
                && list.split(',').any(|l| l == "unsafe_code")
            {
                return true;
            }
            i = j;
        } else {
            return false;
        }
    }
}

fn parse_toml(path: &Path) -> Result<toml::Table, String> {
    let text = read_text(path).map_err(|e| format!("{}: {e}", path.display()))?;
    text.parse::<toml::Table>().map_err(|e| format!("{}: not TOML: {}", path.display(), e.message()))
}

/// `[workspace.lints.rust] unsafe_code = "forbid"` (a plain level or `{ level = "forbid", ... }`).
fn workspace_forbids(ws: &toml::Table) -> bool {
    let lint = ws.get("workspace").and_then(|w| w.get("lints")).and_then(|l| l.get("rust")).and_then(|r| r.get("unsafe_code"));
    match lint {
        Some(toml::Value::String(s)) => s == "forbid",
        Some(toml::Value::Table(t)) => t.get("level").and_then(toml::Value::as_str) == Some("forbid"),
        _ => false,
    }
}

/// Every Cargo.toml under `dir`, gate/target and hidden directories skipped.
fn manifests(dir: &Path, out: &mut Vec<PathBuf>) {
    if dir.join("Cargo.toml").is_file() {
        out.push(dir.join("Cargo.toml"));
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
        manifests(&s, out);
    }
}

struct Package {
    manifest: PathBuf,
    roots: Vec<PathBuf>,
}

/// A git source (`git+URL?query#sha`) is allowed when deny.toml's `[sources] allow-git` lists its URL.
fn git_allowed(source: &str, deny: Option<&toml::Table>) -> bool {
    let norm = |u: &str| u.trim_end_matches('/').trim_end_matches(".git").to_owned();
    let Some(url) = source.strip_prefix("git+") else { return false };
    let url = norm(url.split(['?', '#']).next().unwrap_or_default());
    let allowed = deny.and_then(|d| d.get("sources")).and_then(|s| s.get("allow-git")).and_then(toml::Value::as_array);
    allowed.into_iter().flatten().filter_map(toml::Value::as_str).any(|a| norm(a) == url)
}

/// The packages outside the workspace that the lints and `-F unsafe_code` do not reach: a non-member with no source
/// (a path or local package) always, a git source unless deny.toml allows it. Registry packages are cargo deny's.
fn outsiders(v: &serde_json::Value, members: &BTreeSet<&str>, deny: Option<&toml::Table>) -> Vec<String> {
    let mut out = Vec::new();
    for p in v["packages"].as_array().into_iter().flatten() {
        if p["id"].as_str().is_some_and(|id| members.contains(id)) {
            continue;
        }
        let what = format!(
            "{} {} ({})",
            p["name"].as_str().unwrap_or("?"),
            p["version"].as_str().unwrap_or("?"),
            p["manifest_path"].as_str().unwrap_or("?")
        );
        match p["source"].as_str() {
            None => out.push(format!("{what}: a path dependency outside the workspace (its unsafe code is not forbidden)")),
            Some(s) if s.starts_with("git+") && !git_allowed(s, deny) => {
                out.push(format!("{what}: git source {s} not allowed in gate/deny.toml [sources] allow-git"));
            }
            Some(_) => {}
        }
    }
    out
}

/// The workspace members and their target roots, and the dependencies outside the lints' reach, from
/// `cargo metadata` (with dependencies, offline: Cargo.lock decides).
fn metadata(workspace: &Path, deny: Option<&toml::Table>) -> Result<(Vec<Package>, Vec<String>), String> {
    let cargo = std::env::var("CARGO").unwrap_or_else(|_| "cargo".into());
    let mut cmd = Command::new(&cargo);
    cmd.args(["metadata", "--format-version", "1", "--offline"]);
    // Windows (#393): offline, cargo cannot read the manifests of crates it never downloaded (libc, only for other targets'
    // cpufeatures); limiting the graph to this host's dependencies is what a build there uses anyway
    if cfg!(windows)
        && let Some(host) = host_triple()
    {
        cmd.args(["--filter-platform", &host]);
    }
    let out = cmd.arg("--manifest-path").arg(workspace).output().map_err(|e| format!("{cargo} metadata: {e}"))?;
    if !out.status.success() {
        return Err(format!("cargo metadata: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    let v: serde_json::Value = serde_json::from_slice(&out.stdout).map_err(|e| format!("cargo metadata: {e}"))?;
    let members: BTreeSet<&str> =
        v["workspace_members"].as_array().map(|a| a.iter().filter_map(serde_json::Value::as_str).collect()).unwrap_or_default();
    let mut pkgs = Vec::new();
    for p in v["packages"].as_array().into_iter().flatten() {
        if !p["id"].as_str().is_some_and(|id| members.contains(id)) {
            continue;
        }
        let manifest = PathBuf::from(p["manifest_path"].as_str().unwrap_or_default());
        let roots = p["targets"].as_array().into_iter().flatten().filter_map(|t| t["src_path"].as_str()).map(PathBuf::from).collect();
        pkgs.push(Package { manifest, roots });
    }
    Ok((pkgs, outsiders(&v, &members, deny)))
}

/// The `host:` line of `rustc -vV`.
fn host_triple() -> Option<String> {
    let rustc = std::env::var("RUSTC").unwrap_or_else(|_| "rustc".into());
    let out = Command::new(rustc).arg("-vV").output().ok()?;
    String::from_utf8_lossy(&out.stdout).lines().find_map(|l| l.strip_prefix("host: ").map(|h| h.trim().to_owned()))
}

fn canon(p: &Path) -> PathBuf {
    p.canonicalize().unwrap_or_else(|_| p.to_path_buf())
}

/// The check over `root/gate`.
#[must_use]
pub fn run(root: &Path) -> Report {
    let mut r = Report::default();
    let root = canon(root);
    let ws_path = root.join("gate/Cargo.toml");
    let fail = |r: &mut Report, s: String| r.lines.push(format!("FAIL {s}"));
    match parse_toml(&ws_path) {
        Ok(ws) if workspace_forbids(&ws) => {}
        Ok(_) => fail(&mut r, "gate/Cargo.toml: [workspace.lints.rust] unsafe_code is not \"forbid\"".into()),
        Err(e) => fail(&mut r, e),
    }
    let deny_path = root.join("gate/deny.toml");
    let deny = if deny_path.is_file() {
        match parse_toml(&deny_path) {
            Ok(t) => Some(t),
            Err(e) => {
                fail(&mut r, e);
                None
            }
        }
    } else {
        None
    };
    let (pkgs, outside) = match metadata(&ws_path, deny.as_ref()) {
        Ok(p) => p,
        Err(e) => {
            fail(&mut r, e);
            r.lines.push("selfcheck: FAILED".into());
            return r;
        }
    };
    for o in outside {
        fail(&mut r, o);
    }
    let member_manifests: BTreeSet<PathBuf> = pkgs.iter().map(|p| canon(&p.manifest)).collect();
    let mut roots = 0;
    for p in &pkgs {
        let rel = rel_of(&canon(&p.manifest), &root);
        match parse_toml(&p.manifest) {
            Ok(t) if t.get("lints").and_then(|l| l.get("workspace")).and_then(toml::Value::as_bool) == Some(true) => {}
            Ok(_) => fail(&mut r, format!("{rel}: no `[lints] workspace = true` (the workspace unsafe_code = \"forbid\" would not apply)")),
            Err(e) => fail(&mut r, e),
        }
        for src in &p.roots {
            roots += 1;
            if !read_text(src).is_ok_and(|t| forbids_unsafe(&t)) {
                fail(&mut r, format!("{}: crate root without {ATTR} before its first item", rel_of(&canon(src), &root)));
            }
        }
    }
    let mut all = Vec::new();
    manifests(&root.join("gate"), &mut all);
    for m in all {
        let rel = rel_of(&m, &root);
        match parse_toml(&m) {
            Ok(t) if t.contains_key("package") && !member_manifests.contains(&canon(&m)) => {
                fail(&mut r, format!("{rel}: a package that is not a workspace member (the workspace lints do not reach it)"));
            }
            Ok(_) => {}
            Err(e) => fail(&mut r, e),
        }
    }
    if pkgs.is_empty() {
        fail(&mut r, "no workspace member under gate/".into());
    }
    if r.lines.is_empty() {
        r.lines.push(format!(
            "selfcheck: {} crate(s), {roots} target root(s): workspace forbids unsafe_code, every member inherits it, every root {ATTR}, no path or unallowed git package outside",
            pkgs.len()
        ));
        r.ok = true;
    } else {
        r.lines.push("selfcheck: FAILED".into());
    }
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::testutil::{TempTree, repo_root};

    const WS: &str = "[workspace]\nresolver = \"3\"\nmembers = [\"a\"]\n\n[workspace.lints.rust]\nunsafe_code = \"forbid\"\n";
    const PKG_A: &str = "[package]\nname = \"a\"\nversion = \"0.1.0\"\nedition = \"2024\"\n\n[lints]\nworkspace = true\n";

    fn good_tree() -> TempTree {
        let t = TempTree::new("self");
        t.write("gate/Cargo.toml", WS);
        t.write("gate/a/Cargo.toml", PKG_A);
        t.write("gate/a/src/lib.rs", "//! a\n#![forbid(unsafe_code)]\npub fn f() {}\n");
        t
    }

    fn fails_with(t: &TempTree, what: &str) {
        let r = run(&t.0);
        assert!(!r.ok, "passed:\n{}", r.text());
        assert!(r.text().contains(what), "{what} not in:\n{}", r.text());
    }

    #[test]
    fn attribute_position() {
        assert!(forbids_unsafe("//! doc\n/* x\n y */\n#![allow(x)]\n#![forbid(unsafe_code)]\nfn main() {}\n"));
        assert!(forbids_unsafe("#![ forbid( missing_docs, unsafe_code ) ]\n"));
        assert!(!forbids_unsafe("fn main() {}\n#![forbid(unsafe_code)]\n"));
        assert!(!forbids_unsafe("//! #![forbid(unsafe_code)]\nfn main() {}\n"));
        assert!(!forbids_unsafe("#![deny(unsafe_code)]\n"));
    }

    #[test]
    fn bypass_nested_block_comment_fails() {
        assert!(!forbids_unsafe("/* a /* b */ #![forbid(unsafe_code)] */\nfn main() {}\n"));
        let t = good_tree();
        t.write("gate/a/src/lib.rs", "/* a /* b */ #![forbid(unsafe_code)] */\npub fn f() {}\n");
        fails_with(&t, "gate/a/src/lib.rs: crate root without");
    }

    #[test]
    fn bypass_package_header_with_comment_fails() {
        let t = good_tree();
        // not a member: found by the TOML parse, not by a line match
        t.write("gate/b/Cargo.toml", "[package] # x\nname = \"b\"\nversion = \"0.1.0\"\nedition = \"2024\"\n");
        t.write("gate/b/src/lib.rs", "pub fn g() {}\n");
        fails_with(&t, "gate/b/Cargo.toml: a package that is not a workspace member");
        // a member that does not inherit the workspace lints
        t.write("gate/Cargo.toml", &WS.replace("[\"a\"]", "[\"a\", \"b\"]"));
        fails_with(&t, "gate/b/Cargo.toml: no `[lints] workspace = true`");
    }

    #[test]
    fn bypass_lib_path_elsewhere_fails() {
        let t = good_tree();
        t.write("gate/a/Cargo.toml", &format!("{PKG_A}\n[lib]\npath=\"other/x.rs\"\n"));
        t.write("gate/a/other/x.rs", "pub fn f() {}\n");
        fails_with(&t, "gate/a/other/x.rs: crate root without");
    }

    #[test]
    fn bypass_path_dependency_outside_gate_fails() {
        let t = good_tree();
        t.write("gate/a/Cargo.toml", &format!("{PKG_A}\n[dependencies]\next = {{ path = \"../../ext\" }}\n"));
        t.write("ext/Cargo.toml", "[package]\nname = \"ext\"\nversion = \"0.1.0\"\nedition = \"2024\"\n");
        t.write("ext/src/lib.rs", "pub fn r(x: u8) -> u8 { unsafe { *(&raw const x) } }\n");
        fails_with(&t, "ext 0.1.0");
        fails_with(&t, "a path dependency outside the workspace");
    }

    #[test]
    fn git_sources_need_deny_allow() {
        let deny: toml::Table = "[sources]\nallow-git = [\"https://github.com/o/r\"]\n".parse().unwrap();
        assert!(git_allowed("git+https://github.com/o/r?rev=1#abc", Some(&deny)));
        assert!(git_allowed("git+https://github.com/o/r.git#abc", Some(&deny)));
        assert!(!git_allowed("git+https://github.com/o/other#abc", Some(&deny)));
        assert!(!git_allowed("git+https://github.com/o/r#abc", None));
        let v = serde_json::json!({"packages": [
            {"id": "m", "name": "m", "version": "1", "source": null},
            {"id": "g", "name": "g", "version": "1", "source": "git+https://github.com/o/x#1"},
            {"id": "ok", "name": "ok", "version": "1", "source": "git+https://github.com/o/r#1"},
            {"id": "reg", "name": "reg", "version": "1", "source": "registry+https://github.com/rust-lang/crates.io-index"}
        ]});
        let got = outsiders(&v, &BTreeSet::from(["m"]), Some(&deny));
        assert_eq!(got.len(), 1, "{got:?}");
        assert!(got[0].starts_with("g 1"), "{got:?}");
    }

    #[test]
    fn workspace_level_forbid_required() {
        let t = good_tree();
        t.write("gate/Cargo.toml", &WS.replace("forbid", "deny"));
        fails_with(&t, "unsafe_code is not \"forbid\"");
    }

    #[test]
    fn good_tree_passes() {
        let t = good_tree();
        let r = run(&t.0);
        assert!(r.ok, "{}", r.text());
    }

    #[test]
    fn real_tree_passes() {
        let r = run(&repo_root());
        assert!(r.ok, "{}", r.text());
    }
}
