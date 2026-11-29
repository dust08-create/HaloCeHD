//! `lang` (D-proc-81): host tooling is Rust, console code stays C. Checked on base...head without rename detection
//! (a rename is a delete plus an add), extensions compared case-insensitively:
//!
//! - an added file is deny-by-default: Rust (.rs, .toml), C / assembly / headers, a shell wrapper of at most 20 lines,
//!   or a listed data / document type; anything else fails (Python `.py*`, scripts, other languages, an
//!   extensionless file with a `#!` line, an unknown type);
//! - tests/fixtures/ may hold data of any type, but not Python, a script or an executable file;
//! - a modified host script must not grow, and any shell file over 20 lines fails, added or modified; a line added
//!   to a .sh that feeds an interpreter inline (`python3 - <<`, `python -c`, `node -e` ...) fails;
//! - a Python file may grow only while the range's Python as a whole shrinks (lines moved out of retired files);
//! - every Python file in the tree is named in `gate/python_baseline.txt` and every name there still exists;
//! - an added file under the console source roots (`src`, pinned, plus those the build pipeline names) is C,
//!   assembly, a header or data, and the pipeline must still name `src`;
//! - a file the check cannot read at head fails the check (never a count of 0).

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use crate::git;

/// The committed list of the Python files that predate D-proc-81 (generated from main).
pub const BASELINE: &str = "gate/python_baseline.txt";
/// The decision every failure cites.
pub const WHY: &str = "D-proc-81: host tooling is Rust (gate/), console code is C/asm";
/// A shell file at most this long is a wrapper, not tooling.
pub const SH_LINES: usize = 20;
/// Console source roots that hold whatever the pipeline says (the build compiles `src/` and nasm includes `src/asm`).
pub const PINNED_ROOTS: [&str; 2] = ["src", "src/asm"];

/// Interpreted languages other than Python and sh (all fail when added).
const SCRIPTS: [&str; 25] = [
    "ps1", "psm1", "psd1", "js", "mjs", "cjs", "jsx", "ts", "mts", "cts", "tsx", "rb", "pl", "pm", "lua", "bash", "zsh", "fish", "ksh",
    "csh", "bat", "cmd", "vbs", "php", "tcl",
];
/// What the console build compiles: C, headers, assembly and its includes (C is also the hot-path language of tests,
/// D-proc-70).
const CONSOLE_CODE: [&str; 5] = ["c", "h", "asm", "inc", "s"];
/// Plain data and documents (not a language).
const DATA: [&str; 26] = [
    "md", "txt", "tsv", "csv", "json", "jsonl", "yaml", "yml", "xml", "css", "svg", "png", "jpg", "jpeg", "gif", "bmp", "dds", "tga",
    "bin", "xbe", "map", "nm", "log", "lock", "diff", "patch",
];

fn ext(path: &str) -> String {
    let name = path.rsplit('/').next().unwrap_or(path);
    name.rfind('.').filter(|&i| i > 0).map_or_else(String::new, |i| name[i + 1..].to_ascii_lowercase())
}

fn shebang(text: &str) -> Option<&str> {
    text.lines().next().filter(|l| l.starts_with("#!"))
}

fn is_fixture(path: &str) -> bool {
    path.starts_with("tests/fixtures/")
}

/// What a file is, from its name and (for an extensionless file) its first line.
#[derive(Debug, PartialEq, Eq)]
enum Class {
    Python,
    Shell,
    Script(String),
    Rust,
    Console,
    Data,
    Other(String),
}

impl Class {
    fn host_script(&self) -> bool {
        matches!(self, Class::Python | Class::Shell | Class::Script(_))
    }
}

fn classify(path: &str, text: &str) -> Class {
    let e = ext(path);
    if e.starts_with("py") {
        return Class::Python;
    }
    match e.as_str() {
        "sh" => Class::Shell,
        "rs" | "toml" => Class::Rust,
        _ if SCRIPTS.contains(&e.as_str()) => Class::Script(format!(".{e}")),
        _ if CONSOLE_CODE.contains(&e.as_str()) => Class::Console,
        _ if DATA.contains(&e.as_str()) => Class::Data,
        "" => match shebang(text) {
            Some(l) if l.contains("python") => Class::Python,
            Some(l) => Class::Script(format!("`{l}`")),
            None => Class::Data,
        },
        _ => Class::Other(format!(".{e}")),
    }
}

/// An added .sh line that runs an interpreter on inline code.
fn inline_interpreter(line: &str) -> bool {
    static RE: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(
            r"(?i)\b(?:python[0-9.]*|node|perl|ruby|php|lua|deno|bun|pwsh|powershell)\b[^|;&]*?(?:\s-\s*<<|<<|\s-[ce]\b|\s-command\b)",
        )
        .expect("static regex")
    });
    RE.is_match(line)
}

/// The console source roots: the first path segment of every C or assembly path literal in the build pipeline
/// (tools/build.py and `tools/build_c.py`: `'src/hal/rt.c'`, `'src/halo720.asm'` ...), so a new source tree the build
/// starts to compile is covered too. The check adds [`PINNED_ROOTS`] and fails when this no longer holds `src`.
#[must_use]
pub fn console_roots(pipeline: &[Option<String>]) -> BTreeSet<String> {
    let lit = regex::Regex::new(r#"['"]([A-Za-z0-9_][\w./-]*)\.(?:c|asm|h)['"]"#).expect("static regex");
    pipeline
        .iter()
        .flatten()
        .flat_map(|t| lit.captures_iter(t).map(|c| c[1].to_owned()).collect::<Vec<_>>())
        .filter_map(|p| p.split_once('/').map(|(r, _)| r.to_owned()))
        .collect()
}

/// The facts the verdict needs, gathered from git (or a test).
pub struct Facts<'a> {
    /// `git diff --name-status --no-renames base...head`: (status letter, path)
    pub changes: &'a [(char, String)],
    /// every file tracked at head
    pub tracked: &'a BTreeSet<String>,
    /// the files tracked at head with the executable bit
    pub exec: &'a BTreeSet<String>,
    /// `gate/python_baseline.txt` at head (None: missing)
    pub baseline: Option<&'a str>,
    /// a file's text at head; an error fails the check
    pub head: &'a dyn Fn(&str) -> Result<String, String>,
    /// a file's text at the merge base (None: absent there)
    pub base: &'a dyn Fn(&str) -> Option<String>,
    /// the roots the build pipeline names (see [`console_roots`])
    pub derived_roots: &'a BTreeSet<String>,
}

/// The baseline file names (one path per line; blank lines and `#` comments ignored).
#[must_use]
pub fn baseline_names(text: &str) -> BTreeSet<String> {
    text.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).map(str::to_owned).collect()
}

fn count(text: &str) -> usize {
    text.lines().count()
}

/// Every violation, one line each.
#[must_use]
#[allow(clippy::too_many_lines)]
pub fn violations(f: &Facts) -> Vec<String> {
    let mut out = Vec::new();
    let Some(baseline) = f.baseline.map(baseline_names) else {
        return vec![format!("{BASELINE} missing")];
    };
    if !f.derived_roots.contains("src") {
        out.push("the build pipeline no longer names src/ as console source: the console roots cannot be derived".into());
    }
    let roots: BTreeSet<&str> = f.derived_roots.iter().map(String::as_str).chain(PINNED_ROOTS).collect();
    let under_root = |p: &str| roots.iter().any(|r| p.starts_with(&format!("{r}/")));
    let mut texts: BTreeMap<&str, String> = BTreeMap::new();
    let read = |p: &str, out: &mut Vec<String>| -> Option<String> {
        match (f.head)(p) {
            Ok(t) => Some(t),
            Err(e) => {
                out.push(format!("cannot read {p} at head: {e}"));
                None
            }
        }
    };
    let mut python_delta: i64 = 0;
    let mut python_grown: Vec<String> = Vec::new();
    for (status, path) in f.changes {
        let p = path.as_str();
        if *status == 'D' {
            if let Some(old) = (f.base)(p).filter(|t| classify(p, t) == Class::Python) {
                python_delta -= i64::try_from(count(&old)).unwrap_or(i64::MAX);
            }
            continue;
        }
        let Some(text) = read(p, &mut out) else { continue };
        let class = classify(p, &text);
        let exec = f.exec.contains(p);
        let lines = count(&text);
        let old = if *status == 'A' { None } else { (f.base)(p) };
        if *status != 'A' && old.is_none() {
            out.push(format!("cannot read {p} at the merge base ({status})"));
        }
        if *status == 'A' {
            if is_fixture(p) {
                if (class.host_script() || exec) && !(class == Class::Python && baseline.contains(p)) {
                    out.push(format!("fixture {p} is a script or executable, not data (tests/fixtures holds data only)"));
                }
            } else {
                match &class {
                    Class::Python if !baseline.contains(p) => out.push(format!("new Python file {p} (port it to Rust under gate/)")),
                    Class::Script(what) => out.push(format!("new host script {p} ({what}; host tooling is Rust under gate/)")),
                    Class::Other(what) => {
                        out.push(format!(
                            "new file {p} of an unlisted type ({what}): host tooling is Rust, add a data type to lang.rs DATA"
                        ));
                    }
                    _ => {}
                }
                if exec && matches!(class, Class::Data) {
                    out.push(format!("new executable {p} is not a listed script or data file"));
                }
            }
            if under_root(p) && !matches!(class, Class::Console | Class::Data) {
                out.push(format!("new console file {p} is not C, assembly or a header ({})", ext(p)));
            }
        }
        if class.host_script() {
            let before = old.as_deref().map_or(0, count);
            if class == Class::Python {
                python_delta += i64::try_from(lines).unwrap_or(i64::MAX) - i64::try_from(before).unwrap_or(0);
                if old.is_some() && lines > before {
                    python_grown.push(format!("{p} {before} -> {lines}"));
                }
            } else if old.is_some() && lines > before {
                out.push(format!("host script {p} grew from {before} to {lines} lines (existing scripts only shrink)"));
            }
        }
        if class == Class::Shell || matches!(&class, Class::Script(w) if w.starts_with('`') && (w.contains("sh") || w.contains("bash"))) {
            if lines > SH_LINES {
                out.push(format!("shell file {p}: {lines} lines, over the {SH_LINES}-line wrapper cap (host tooling is Rust under gate/)"));
            }
            let had: BTreeSet<&str> = old.as_deref().map(|t| t.lines().collect()).unwrap_or_default();
            for (i, l) in text.lines().enumerate() {
                if !had.contains(l) && inline_interpreter(l) {
                    out.push(format!("{p}:{}: inline interpreter code in a shell file: {}", i + 1, l.trim()));
                }
            }
        }
        texts.insert(p, text);
    }
    if !python_grown.is_empty() && python_delta >= 0 {
        out.push(format!(
            "Python grew: {} (the range adds {python_delta} Python lines; Python may only grow by lines moved out of retired Python files)",
            python_grown.join(", ")
        ));
    }
    // every Python file in the tree (by extension, or an extensionless file whose #! names python)
    let mut head_py: BTreeSet<&str> = BTreeSet::new();
    for p in f.tracked {
        let e = ext(p);
        if e.starts_with("py") {
            head_py.insert(p);
        } else if e.is_empty() {
            let text = match texts.get(p.as_str()) {
                Some(t) => Some(t.clone()),
                None => read(p, &mut out),
            };
            if text.is_some_and(|t| classify(p, &t) == Class::Python) {
                head_py.insert(p);
            }
        }
    }
    for p in head_py.iter().filter(|p| !baseline.contains(**p)) {
        if !out.iter().any(|o| o.contains(*p)) {
            out.push(format!("Python file {p} is not in {BASELINE}"));
        }
    }
    for p in baseline.iter().filter(|p| !head_py.contains(p.as_str())) {
        out.push(format!("{BASELINE} names {p}, which is gone: drop the line"));
    }
    out
}

/// The `lang` check on `merge_base...head`: (ok, one-line note, the violations).
///
/// # Errors
/// git fails.
pub fn run(root: &Path, merge_base: &str, head: &str, pipeline: &[Option<String>]) -> Result<(bool, String, Vec<String>), String> {
    let diff = git::git(root, &["diff", "--name-status", "--no-renames", &format!("{merge_base}...{head}")])?;
    let changes: Vec<(char, String)> =
        diff.lines().filter_map(|l| l.split_once('\t').map(|(s, p)| (s.chars().next().unwrap_or(' '), p.to_owned()))).collect();
    let listing = git::git(root, &["ls-tree", "-r", head])?;
    let mut tracked = BTreeSet::new();
    let mut exec = BTreeSet::new();
    for l in listing.lines() {
        let Some((meta, path)) = l.split_once('\t') else { return Err(format!("git ls-tree: unexpected line {l}")) };
        if meta.starts_with("100755") {
            exec.insert(path.to_owned());
        }
        tracked.insert(path.to_owned());
    }
    let baseline = git::show(root, head, BASELINE);
    let at_head = |p: &str| git::show(root, head, p).ok_or_else(|| format!("git show {head}:{p} failed"));
    let at_base = |p: &str| git::show(root, merge_base, p);
    let derived = console_roots(pipeline);
    let v = violations(&Facts {
        changes: &changes,
        tracked: &tracked,
        exec: &exec,
        baseline: baseline.as_deref(),
        head: &at_head,
        base: &at_base,
        derived_roots: &derived,
    });
    let note = match v.first() {
        None => format!(
            "no new Python or host script, none grew; {} baseline Python file(s); console roots {} ({WHY})",
            baseline.as_deref().map_or(0, |b| baseline_names(b).len()),
            derived.iter().map(String::as_str).chain(PINNED_ROOTS).collect::<BTreeSet<_>>().into_iter().collect::<Vec<_>>().join(",")
        ),
        Some(first) => format!("{first}{} ({WHY})", if v.len() > 1 { format!(" (+{} more)", v.len() - 1) } else { String::new() }),
    };
    Ok((v.is_empty(), note, v))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A synthetic range: `head` files (path, text), `base` files, the changes, executable paths and the baseline.
    struct Range {
        head: Vec<(&'static str, String)>,
        base: Vec<(&'static str, String)>,
        changes: Vec<(char, &'static str)>,
        exec: Vec<&'static str>,
        baseline: String,
        pipeline: String,
        unreadable: Vec<&'static str>,
    }

    fn lines(n: usize) -> String {
        (0..n).fold(String::new(), |mut s, i| {
            s.push_str("echo ");
            s.push_str(&i.to_string());
            s.push('\n');
            s
        })
    }

    /// The tree every test starts from: two baselined Python files and a short wrapper.
    fn range() -> Range {
        Range {
            head: vec![("tools/build.py", lines(10)), ("tools/hw.py", lines(10)), ("tools/run.sh", lines(5))],
            base: vec![("tools/build.py", lines(10)), ("tools/hw.py", lines(10)), ("tools/run.sh", lines(5))],
            changes: vec![],
            exec: vec![],
            baseline: "tools/build.py\ntools/hw.py\n".into(),
            pipeline: "LAYER_SRC = ['src/hal/rt.c']\n# nasm 'src/halo720.asm'".into(),
            unreadable: vec![],
        }
    }

    impl Range {
        fn add(mut self, path: &'static str, text: impl Into<String>) -> Self {
            self.head.retain(|(p, _)| *p != path);
            self.head.push((path, text.into()));
            self.changes.push(('A', path));
            self
        }
        fn modify(mut self, path: &'static str, text: impl Into<String>) -> Self {
            self.head.retain(|(p, _)| *p != path);
            self.head.push((path, text.into()));
            self.changes.push(('M', path));
            self
        }
        fn delete(mut self, path: &'static str) -> Self {
            self.head.retain(|(p, _)| *p != path);
            self.changes.push(('D', path));
            self
        }
        fn check(&self) -> Vec<String> {
            let changes: Vec<(char, String)> = self.changes.iter().map(|(s, p)| (*s, (*p).to_owned())).collect();
            let tracked: BTreeSet<String> = self.head.iter().map(|(p, _)| (*p).to_owned()).collect();
            let exec: BTreeSet<String> = self.exec.iter().map(|p| (*p).to_owned()).collect();
            let head = |p: &str| {
                if self.unreadable.contains(&p) {
                    return Err("git show failed".to_owned());
                }
                self.head.iter().find(|(q, _)| *q == p).map(|(_, t)| t.clone()).ok_or_else(|| format!("{p} absent"))
            };
            let base = |p: &str| self.base.iter().find(|(q, _)| *q == p).map(|(_, t)| t.clone());
            let roots = console_roots(&[Some(self.pipeline.clone())]);
            violations(&Facts {
                changes: &changes,
                tracked: &tracked,
                exec: &exec,
                baseline: Some(&self.baseline),
                head: &head,
                base: &base,
                derived_roots: &roots,
            })
        }
    }

    fn fails(r: &Range, needle: &str) {
        let v = r.check();
        assert!(v.iter().any(|l| l.contains(needle)), "expected '{needle}' in {v:?}");
    }

    fn passes(r: &Range) {
        let v = r.check();
        assert!(v.is_empty(), "{v:?}");
    }

    #[test]
    fn roots_come_from_the_pipeline() {
        let r = console_roots(&[Some("FEATURE_SRC = ['src/features/shadows.c']\nX = 'lib/x.asm'".into()), None]);
        assert_eq!(r, BTreeSet::from(["lib".to_string(), "src".to_string()]));
        assert!(console_roots(&[]).is_empty());
    }

    #[test]
    fn clean_range_passes() {
        passes(
            &range()
                .modify("tools/hw.py", lines(8))
                .add("src/hal/new.c", "int x;\n")
                .add("src/x.h", "")
                .add("gate/crates/x/src/lib.rs", "")
                .add("gate/crates/x/Cargo.toml", "")
                .add("docs/x.md", "")
                .add("LICENSE", "MIT\n"),
        );
    }

    #[test]
    fn new_python_fails_in_any_case_and_any_py_extension() {
        for p in ["tools/new_tool.py", "tools/NEW.PY", "tools/n.Py", "tools/gui.pyw", "tools/stub.pyi"] {
            fails(&range().add(p, "x = 1\n"), &format!("new Python file {p}"));
        }
    }

    #[test]
    fn extensionless_shebang_files_are_scripts() {
        fails(&range().add("tools/newtool", "#!/usr/bin/env python3\nprint(1)\n"), "new Python file tools/newtool");
        fails(&range().add("tools/newtool", "#!/bin/bash\necho\n"), "new host script tools/newtool");
        fails(&range().add("tools/newtool", "#!/usr/bin/env node\n"), "new host script tools/newtool");
        // an existing extensionless Python file must be baselined too
        let mut r = range();
        r.head.push(("tools/legacy", "#!/usr/bin/python\n".into()));
        fails(&r, "Python file tools/legacy is not in");
    }

    #[test]
    fn host_scripts_and_other_languages_are_denied_by_default() {
        for p in [
            "tools/x.ps1",
            "tools/x.PS1",
            "tools/x.js",
            "tools/x.mjs",
            "tools/x.cjs",
            "tools/x.ts",
            "tools/x.rb",
            "tools/x.pl",
            "tools/x.bash",
            "tools/x.zsh",
            "tools/x.bat",
            "tools/x.cmd",
            "tools/x.lua",
        ] {
            fails(&range().add(p, "x\n"), &format!("new host script {p}"));
        }
        for p in ["tools/x.cpp", "tests/x.go", "tools/x.java", "tools/x.weird"] {
            fails(&range().add(p, "x\n"), &format!("new file {p} of an unlisted type"));
        }
        passes(&range().add("tools/run2.sh", lines(SH_LINES)));
        fails(&range().add("tools/run2.sh", lines(SH_LINES + 1)), "over the 20-line wrapper cap");
    }

    #[test]
    fn renamed_python_is_a_new_file() {
        // --no-renames: tools/hw.py -> tools/hw2.py is D + A
        let r = range().delete("tools/hw.py").add("tools/hw2.py", lines(10));
        fails(&r, "new Python file tools/hw2.py");
        fails(&r, "names tools/hw.py, which is gone");
    }

    #[test]
    fn python_deleted_while_still_in_the_baseline_fails() {
        let r = range().delete("tools/hw.py");
        assert_eq!(r.check(), [format!("{BASELINE} names tools/hw.py, which is gone: drop the line")]);
        let mut ok = range().delete("tools/hw.py");
        ok.baseline = "tools/build.py\n".into();
        passes(&ok);
    }

    #[test]
    fn rust_under_gate_is_allowed() {
        passes(&range().add("gate/crates/gate/src/lang.rs", lines(400)).add("gate/crates/x/Cargo.toml", ""));
    }

    #[test]
    fn fixtures_hold_data_not_scripts() {
        passes(&range().add("tests/fixtures/x.json", "{}").add("tests/fixtures/dump.weird", "\0").add("tests/fixtures/notes", "data\n"));
        fails(&range().add("tests/fixtures/y.py", "x\n"), "fixture tests/fixtures/y.py is a script");
        fails(&range().add("tests/fixtures/run.sh", "echo\n"), "fixture tests/fixtures/run.sh is a script");
        fails(&range().add("tests/fixtures/x.js", "x\n"), "fixture tests/fixtures/x.js is a script");
        let mut ex = range().add("tests/fixtures/blob.bin", "x");
        ex.exec.push("tests/fixtures/blob.bin");
        fails(&ex, "fixture tests/fixtures/blob.bin is a script or executable");
        let mut listed = range().add("tests/fixtures/y.py", "x\n");
        listed.baseline.push_str("tests/fixtures/y.py\n");
        passes(&listed);
    }

    #[test]
    fn existing_scripts_must_not_grow_and_wrappers_stay_short() {
        passes(&range().modify("tools/run.sh", lines(4)));
        fails(&range().modify("tools/run.sh", lines(6)), "host script tools/run.sh grew from 5 to 6");
        let mut long = range();
        long.base.push(("tools/old.sh", lines(40)));
        long.head.push(("tools/old.sh", lines(40)));
        let long = long.modify("tools/old.sh", lines(39));
        fails(&long, "tools/old.sh: 39 lines, over the 20-line wrapper cap");
        let mut ps = range();
        ps.base.push(("tools/x.ps1", lines(3)));
        fails(&ps.modify("tools/x.ps1", lines(4)), "host script tools/x.ps1 grew");
    }

    #[test]
    fn python_grows_only_by_lines_moved_out_of_retired_files() {
        fails(&range().modify("tools/hw.py", lines(12)), "Python grew: tools/hw.py 10 -> 12");
        let mut moved = range();
        moved.base.push(("tests/host/test_old.py", lines(30)));
        passes(&moved.modify("tools/hw.py", lines(12)).delete("tests/host/test_old.py"));
    }

    #[test]
    fn inline_interpreter_lines_in_shell_fail() {
        for l in
            ["python3 - <<'EOF'", "python -c 'print(1)'", "  python3.12 -c \"x\"", "node -e 'x'", "perl -e 1", "cat x | python3 - << EOF"]
        {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "inline interpreter code");
        }
        // a line already there is not new
        let mut old = range();
        old.base = vec![("tools/run.sh", "python3 -c 1\n".into())];
        passes(&old.modify("tools/run.sh", "python3 -c 1\n"));
        passes(&range().modify("tools/run.sh", "cargo run -p gate -- check\npython3 tools/build.py x --force\n"));
    }

    #[test]
    fn non_c_console_file_fails() {
        fails(&range().add("src/hal/fast.cpp", "x"), "new console file src/hal/fast.cpp is not C");
        fails(&range().add("src/hal/gen.rs", "x"), "new console file src/hal/gen.rs");
        fails(&range().add("src/asm/x.py", "x"), "new console file src/asm/x.py");
        passes(&range().add("src/asm/x.asm", "x").add("src/x.inc", "x").add("src/features/t.json", "{}").add("src/hal/X.C", "x"));
    }

    #[test]
    fn console_roots_fail_closed_and_stay_pinned() {
        let mut r = range();
        r.pipeline = "nothing compiled here".into();
        fails(&r, "no longer names src/");
        // pinned: still a console root without the pipeline naming it
        fails(&r.add("src/hal/fast.go", "x"), "new console file src/hal/fast.go");
    }

    #[test]
    fn an_unreadable_file_fails_the_check() {
        let mut r = range().add("tools/run3.sh", "echo\n");
        r.unreadable.push("tools/run3.sh");
        fails(&r, "cannot read tools/run3.sh at head");
        let mut m = range().modify("tools/hw.py", lines(9));
        m.base.retain(|(p, _)| *p != "tools/hw.py");
        fails(&m, "cannot read tools/hw.py at the merge base");
    }

    #[test]
    fn an_unlisted_python_file_fails_and_a_missing_baseline_fails() {
        let mut r = range();
        r.head.push(("tools/sneaky.py", "x\n".into()));
        assert_eq!(r.check(), [format!("Python file tools/sneaky.py is not in {BASELINE}")]);
        let none = violations(&Facts {
            changes: &[],
            tracked: &BTreeSet::new(),
            exec: &BTreeSet::new(),
            baseline: None,
            head: &|_| Ok(String::new()),
            base: &|_| None,
            derived_roots: &BTreeSet::new(),
        });
        assert_eq!(none, [format!("{BASELINE} missing")]);
    }
}
