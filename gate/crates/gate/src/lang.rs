//! `lang` (D-proc-81): host tooling is Rust, console code stays C. On base...head without rename detection (a rename
//! is a delete plus an add): no new .py anywhere, no new host script (.ps1 .js .ts .rb .pl, or a .sh over 20 lines),
//! every Python file still in the tree is named in `gate/python_baseline.txt` and every name there still exists, and a
//! file added under the console source roots (derived from the build pipeline) is C, assembly, a header or data.
//! tests/fixtures/ holds data and is exempt; Rust under gate/ is the intended tooling.

use std::collections::BTreeSet;
use std::path::Path;

use crate::git;

/// The committed list of the Python files that predate D-proc-81 (generated from main).
pub const BASELINE: &str = "gate/python_baseline.txt";
/// The decision every failure cites.
pub const WHY: &str = "D-proc-81: host tooling is Rust (gate/), console code is C/asm";
/// A new .sh at most this long is a wrapper, not tooling.
pub const SH_LINES: usize = 20;

const SCRIPTS: [&str; 5] = ["ps1", "js", "ts", "rb", "pl"];
/// What the console build compiles: C, headers, assembly and its includes.
const CONSOLE_CODE: [&str; 6] = ["c", "h", "asm", "inc", "s", "S"];
/// Data the build may read next to the code (not a language).
const CONSOLE_DATA: [&str; 5] = ["json", "md", "txt", "tsv", "bin"];

fn ext(path: &str) -> &str {
    let name = path.rsplit('/').next().unwrap_or(path);
    name.rfind('.').filter(|&i| i > 0).map_or("", |i| &name[i + 1..])
}

fn exempt(path: &str) -> bool {
    path.starts_with("tests/fixtures/")
}

/// The console source roots: the first path segment of every C or assembly path literal in the build pipeline
/// (tools/build.py and `tools/build_c.py`: `'src/hal/rt.c'`, `'src/halo720.asm'` ...), so a new source tree the build
/// starts to compile is covered too. `src` when the pipeline names none.
#[must_use]
pub fn console_roots(pipeline: &[Option<String>]) -> BTreeSet<String> {
    let lit = regex::Regex::new(r#"['"]([A-Za-z0-9_][\w./-]*)\.(?:c|asm|h)['"]"#).expect("static regex");
    let mut roots: BTreeSet<String> = pipeline
        .iter()
        .flatten()
        .flat_map(|t| lit.captures_iter(t).map(|c| c[1].to_owned()).collect::<Vec<_>>())
        .filter_map(|p| p.split_once('/').map(|(r, _)| r.to_owned()))
        .collect();
    if roots.is_empty() {
        roots.insert("src".into());
    }
    roots
}

/// The facts the verdict needs, gathered from git (or a test).
pub struct Facts<'a> {
    /// `git diff --name-status --no-renames base...head`: (status letter, path)
    pub changes: &'a [(char, String)],
    /// the Python files tracked at head
    pub head_py: &'a BTreeSet<String>,
    /// `gate/python_baseline.txt` at head (None: missing)
    pub baseline: Option<&'a str>,
    /// line count of a file at head
    pub lines: &'a dyn Fn(&str) -> usize,
    pub roots: &'a BTreeSet<String>,
}

/// The baseline file names (one path per line; blank lines and `#` comments ignored).
#[must_use]
pub fn baseline_names(text: &str) -> BTreeSet<String> {
    text.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).map(str::to_owned).collect()
}

/// Every violation, one line each.
#[must_use]
pub fn violations(f: &Facts) -> Vec<String> {
    let mut out = Vec::new();
    let Some(baseline) = f.baseline.map(baseline_names) else {
        return vec![format!("{BASELINE} missing")];
    };
    for (status, path) in f.changes {
        if *status != 'A' || exempt(path) {
            continue;
        }
        let e = ext(path);
        if e == "py" {
            out.push(format!("new Python file {path} (port it to Rust under gate/)"));
        } else if SCRIPTS.contains(&e) {
            out.push(format!("new host script {path} (.{e}; host tooling is Rust under gate/)"));
        } else if e == "sh" && (f.lines)(path) > SH_LINES {
            out.push(format!("new shell script {path}: {} lines, over {SH_LINES} (host tooling is Rust under gate/)", (f.lines)(path)));
        }
        let root = path.split_once('/').map_or("", |(r, _)| r);
        if f.roots.contains(root) && !CONSOLE_CODE.contains(&e) && !CONSOLE_DATA.contains(&e) {
            out.push(format!("new console file {path} is not C, assembly or a header (.{e})"));
        }
    }
    for p in f.head_py.iter().filter(|p| !exempt(p) && !baseline.contains(*p)) {
        if !out.iter().any(|o| o.contains(p.as_str())) {
            out.push(format!("Python file {p} is not in {BASELINE}"));
        }
    }
    for p in baseline.iter().filter(|p| !f.head_py.contains(*p)) {
        out.push(format!("{BASELINE} names {p}, which is gone: drop the line"));
    }
    out
}

/// The `lang` check on a range: (ok, one-line note, the violations).
///
/// # Errors
/// git fails.
pub fn run(root: &Path, base: &str, head: &str, pipeline: &[Option<String>]) -> Result<(bool, String, Vec<String>), String> {
    let diff = git::git(root, &["diff", "--name-status", "--no-renames", &format!("{base}...{head}")])?;
    let changes: Vec<(char, String)> =
        diff.lines().filter_map(|l| l.split_once('\t').map(|(s, p)| (s.chars().next().unwrap_or(' '), p.to_owned()))).collect();
    let tracked = git::git(root, &["ls-tree", "-r", "--name-only", head])?;
    let head_py: BTreeSet<String> = tracked.lines().filter(|p| ext(p) == "py").map(str::to_owned).collect();
    let baseline = git::show(root, head, BASELINE);
    let lines = |p: &str| git::show(root, head, p).map_or(0, |t| t.lines().count());
    let roots = console_roots(pipeline);
    let v = violations(&Facts { changes: &changes, head_py: &head_py, baseline: baseline.as_deref(), lines: &lines, roots: &roots });
    let note = match v.first() {
        None => format!(
            "no new Python or host script; {} baseline Python file(s); console roots {} ({WHY})",
            head_py.len(),
            roots.iter().cloned().collect::<Vec<_>>().join(",")
        ),
        Some(first) => format!("{first}{} ({WHY})", if v.len() > 1 { format!(" (+{} more)", v.len() - 1) } else { String::new() }),
    };
    Ok((v.is_empty(), note, v))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn facts_check(changes: &[(char, &str)], head_py: &[&str], baseline: &str, lines: usize) -> Vec<String> {
        let changes: Vec<(char, String)> = changes.iter().map(|(s, p)| (*s, (*p).to_owned())).collect();
        let head_py: BTreeSet<String> = head_py.iter().map(|s| (*s).to_owned()).collect();
        let roots = console_roots(&[Some("LAYER_SRC = ['src/hal/rt.c']\n# nasm 'src/halo720.asm'".into())]);
        let n = move |_: &str| lines;
        violations(&Facts { changes: &changes, head_py: &head_py, baseline: Some(baseline), lines: &n, roots: &roots })
    }

    const BASE: &str = "tools/build.py\ntools/hw.py\n";

    #[test]
    fn roots_come_from_the_pipeline() {
        let r = console_roots(&[Some("FEATURE_SRC = ['src/features/shadows.c']\nX = 'lib/x.asm'".into()), None]);
        assert_eq!(r, BTreeSet::from(["lib".to_string(), "src".to_string()]));
        assert_eq!(console_roots(&[]), BTreeSet::from(["src".to_string()]));
    }

    #[test]
    fn clean_range_passes() {
        let v = facts_check(
            &[('M', "tools/hw.py"), ('A', "src/hal/new.c"), ('A', "src/x.h"), ('D', "tests/host/test_old.py")],
            &["tools/build.py", "tools/hw.py"],
            BASE,
            5,
        );
        assert!(v.is_empty(), "{v:?}");
    }

    #[test]
    fn new_python_fails() {
        let v = facts_check(&[('A', "tools/new_tool.py")], &["tools/build.py", "tools/hw.py", "tools/new_tool.py"], BASE, 5);
        assert_eq!(v, ["new Python file tools/new_tool.py (port it to Rust under gate/)"]);
    }

    #[test]
    fn renamed_python_is_a_new_file() {
        // --no-renames: tools/hw.py -> tools/hw2.py is D + A
        let v = facts_check(&[('D', "tools/hw.py"), ('A', "tools/hw2.py")], &["tools/build.py", "tools/hw2.py"], BASE, 5);
        assert!(v.iter().any(|l| l.starts_with("new Python file tools/hw2.py")), "{v:?}");
        assert!(v.iter().any(|l| l.contains("names tools/hw.py, which is gone")), "{v:?}");
    }

    #[test]
    fn python_deleted_while_still_in_the_baseline_fails() {
        let v = facts_check(&[('D', "tools/hw.py")], &["tools/build.py"], BASE, 5);
        assert_eq!(v, [format!("{BASELINE} names tools/hw.py, which is gone: drop the line")]);
        assert_eq!(facts_check(&[('D', "tools/hw.py")], &["tools/build.py"], "tools/build.py\n", 5), [] as [std::string::String; 0]);
    }

    #[test]
    fn rust_under_gate_is_allowed() {
        let v = facts_check(
            &[('A', "gate/crates/gate/src/lang.rs"), ('A', "gate/crates/x/Cargo.toml")],
            &["tools/build.py", "tools/hw.py"],
            BASE,
            400,
        );
        assert!(v.is_empty(), "{v:?}");
    }

    #[test]
    fn host_scripts_fail_short_wrappers_and_fixtures_pass() {
        let py = ["tools/build.py", "tools/hw.py"];
        for f in ["tools/x.ps1", "tools/x.js", "tools/x.ts", "tools/x.rb", "tools/x.pl"] {
            assert_eq!(facts_check(&[('A', f)], &py, BASE, 3).len(), 1, "{f}");
        }
        assert_eq!(facts_check(&[('A', "tools/run.sh")], &py, BASE, SH_LINES), [] as [std::string::String; 0]);
        assert_eq!(facts_check(&[('A', "tools/run.sh")], &py, BASE, SH_LINES + 1).len(), 1);
        assert_eq!(
            facts_check(
                &[('A', "tests/fixtures/x.js"), ('A', "tests/fixtures/y.py")],
                &[&py[..], &["tests/fixtures/y.py"]].concat(),
                BASE,
                99
            ),
            [] as [std::string::String; 0]
        );
    }

    #[test]
    fn non_c_console_file_fails() {
        let py = ["tools/build.py", "tools/hw.py"];
        let v = facts_check(&[('A', "src/hal/fast.cpp")], &py, BASE, 3);
        assert_eq!(v, ["new console file src/hal/fast.cpp is not C, assembly or a header (.cpp)"]);
        let v = facts_check(&[('A', "src/hal/gen.rs")], &py, BASE, 3);
        assert_eq!(v.len(), 1);
        assert_eq!(
            facts_check(&[('A', "src/asm/x.asm"), ('A', "src/x.inc"), ('A', "src/features/t.json")], &py, BASE, 3),
            [] as [std::string::String; 0]
        );
    }

    #[test]
    fn an_unlisted_python_file_fails_and_a_missing_baseline_fails() {
        let v = facts_check(&[], &["tools/build.py", "tools/hw.py", "tools/sneaky.py"], BASE, 3);
        assert_eq!(v, [format!("Python file tools/sneaky.py is not in {BASELINE}")]);
        let none = violations(&Facts { changes: &[], head_py: &BTreeSet::new(), baseline: None, lines: &|_| 0, roots: &BTreeSet::new() });
        assert_eq!(none, [format!("{BASELINE} missing")]);
    }
}
