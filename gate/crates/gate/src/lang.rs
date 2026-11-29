//! `lang` (D-proc-81): host tooling is Rust, console code stays C. Checked on base...head without rename detection
//! (a rename is a delete plus an add), extensions compared case-insensitively:
//!
//! - an added file is deny-by-default: Rust (.rs, .toml), C / assembly / headers or a listed data / document type;
//!   anything else fails (Python `.py*`, shell and other scripts, other languages, an extensionless file with a `#!`
//!   line, an unknown type); an added data or extensionless file outside docs/ and tests/fixtures/ whose lines read
//!   as code (`import `, `from x import`, `def `, `#!`, `function `) fails;
//! - tests/fixtures/ may hold data of any type, but not Python, a script or an executable file;
//! - a modified file must not newly gain the executable bit;
//! - a modified host script must not grow, per file. The one exception: lines added to a Python file under
//!   tests/host/ that appear word for word (whitespace aside) in a Python file deleted in the same range (moved tests);
//!   anything else needs an owner waiver on the ticket;
//! - host scripts are shrink-only (048h review round 2, D-proc-81: shell scripts are host tooling too): any added line
//!   (backslash-continued lines joined) of a shell file or other non-Python script, a Makefile / `*.mk`, a justfile, a
//!   `CMake` file, a package.json `scripts` entry or a YAML `run` / `script` value fails ([`command_lines`]); a new
//!   one fails the same way; deleting lines passes;
//! - every Python file in the tree is named in `gate/python_baseline.txt`, every name there still exists, and the
//!   baseline only shrinks: a name the merge-base baseline (or, before there was one, the merge-base tree's Python)
//!   lacks fails;
//! - an added file under the console source roots (`src`, `src/asm`, pinned, plus those the build pipeline names) is
//!   C, assembly, a header or data, and the pipeline must still name `src`;
//! - a file the check cannot read fails the check (never a count of 0).

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use crate::git;

/// The committed list of the Python files that predate D-proc-81 (generated from main).
pub const BASELINE: &str = "gate/python_baseline.txt";
/// The decision every failure cites.
pub const WHY: &str = "D-proc-81: host tooling is Rust (gate/), console code is C/asm";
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
    fn shell(&self) -> bool {
        *self == Class::Shell || matches!(self, Class::Script(w) if w.starts_with('`') && w.contains("sh"))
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

/// The first line of a data file that reads as code, if any.
fn code_line(text: &str) -> Option<(usize, &str)> {
    static RE: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"^\s*(?:import\s+\S|from\s+\S+\s+import\s|def\s+\w+\s*\(|#!|function\s+\w)").expect("static regex")
    });
    text.lines().enumerate().find(|(_, l)| RE.is_match(l)).map(|(i, l)| (i + 1, l))
}

/// The code of a shell line: a `#` that starts a word outside quotes ends it (`echo "a #b"` keeps its `#b`).
fn shell_code(line: &str) -> &str {
    let (mut quote, mut escaped, mut prev_space) = (None::<char>, false, true);
    for (i, c) in line.char_indices() {
        if escaped {
            escaped = false;
        } else if let Some(q) = quote {
            if c == q {
                quote = None;
            } else if c == '\\' && q == '"' {
                escaped = true;
            }
        } else if c == '\\' {
            escaped = true;
        } else if c == '\'' || c == '"' {
            quote = Some(c);
        } else if c == '#' && prev_space {
            return &line[..i];
        }
        prev_space = c.is_whitespace() && quote.is_none();
    }
    line
}

/// What every added host-script line fails with.
pub const SHRINK: &str = "D-proc-81: host scripts may only shrink; write it in Rust (gate/)";

/// Whether a file runs command lines although it is no shell script: a Makefile (`Makefile`, `GNUmakefile`, `*.mk`),
/// a CI / YAML file (`*.yml`, `*.yaml`), a justfile, `CMakeLists.txt` / `*.cmake` or a `package.json`.
fn runs_commands(path: &str) -> bool {
    let name = path.rsplit('/').next().unwrap_or(path);
    matches!(name, "Makefile" | "makefile" | "GNUmakefile" | "justfile" | "Justfile" | ".justfile" | "CMakeLists.txt" | "package.json")
        || matches!(ext(path).as_str(), "mk" | "yml" | "yaml" | "just" | "cmake")
}

/// The logical lines of a command file: a physical line whose code ends in an unescaped backslash continues on the
/// next (the backslash and newline dropped, as the shell does). Each is (first line index, joined text, whether any
/// physical line of it is in `fresh`).
fn logical_lines(text: &str, fresh: &[&str]) -> Vec<(usize, String, bool)> {
    let mut out: Vec<(usize, String, bool)> = Vec::new();
    let mut open = false;
    for (i, l) in text.lines().enumerate() {
        let code = shell_code(l);
        let cont = (code.len() - code.trim_end_matches('\\').len()) % 2 == 1;
        let piece = if cont { &code[..code.len() - 1] } else { l };
        let added = fresh.contains(&l);
        match out.last_mut() {
            Some(last) if open => {
                last.1.push_str(piece);
                last.2 |= added;
            }
            _ => out.push((i, piece.to_owned(), added)),
        }
        open = cont;
    }
    out
}

/// The lines of a command file that hold commands (an added one fails, [`SHRINK`]): every line of a shell file or
/// another host script (`all`), a Makefile / `*.mk`, a justfile and a `CMake` file; in a package.json the lines of
/// its `"scripts"` object; in YAML the value of a `run` / `script` / `shell` / `command` / `cmd` / `entrypoint` /
/// `before_script` / `after_script` key and the more-indented lines of a block or list under one.
fn command_lines(path: &str, text: &str, all: bool) -> BTreeSet<usize> {
    static KEY: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"^(\s*)(?:-\s+)?(?:run|script|shell|command|cmd|entrypoint|before_script|after_script)\s*:\s*(.*)$")
            .expect("static regex")
    });
    let name = path.rsplit('/').next().unwrap_or(path);
    let e = ext(path);
    let indent = |l: &str| l.len() - l.trim_start().len();
    let (mut out, mut block, mut depth) = (BTreeSet::new(), None::<usize>, None::<i32>);
    for (i, l) in text.lines().enumerate() {
        let take = if all || runs_commands(path) && !matches!(e.as_str(), "yml" | "yaml") && name != "package.json" {
            true
        } else if name == "package.json" {
            // from the `"scripts"` key to its closing brace
            if depth.is_none() && l.contains("\"scripts\"") {
                depth = Some(0);
            }
            let inside = depth.is_some();
            if let Some(d) = depth.as_mut() {
                *d += i32::try_from(l.matches('{').count()).unwrap_or(i32::MAX) - i32::try_from(l.matches('}').count()).unwrap_or(0);
                if *d <= 0 && l.contains('}') {
                    depth = None;
                }
            }
            inside
        } else if block.is_some_and(|b| l.trim().is_empty() || indent(l) > b) {
            true
        } else if let Some(c) = KEY.captures(l) {
            block = Some(c[1].len());
            true
        } else {
            block = None;
            false
        };
        if take {
            out.insert(i);
        }
    }
    out
}
/// The console source roots: the first path segment of every C or assembly path literal in the build pipeline
/// (the Rust build crate since 048h: `"src/hal/rt.c"`, `"src/halo720.asm"` ...), so a new source tree the build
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
    /// every file tracked at the merge base
    pub base_tracked: &'a BTreeSet<String>,
    /// the files tracked at the merge base with the executable bit
    pub base_exec: &'a BTreeSet<String>,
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

/// The non-whitespace bytes of a text (a script grows when its code does, however the lines are packed).
fn code_bytes(text: &str) -> usize {
    text.bytes().filter(|b| !b.is_ascii_whitespace()).count()
}

/// A line with all whitespace removed (the "word for word" comparison of moved test lines).
fn squash(l: &str) -> String {
    l.split_whitespace().collect()
}

/// The lines of `new` that `old` does not account for (multiset difference), blank lines skipped.
fn added_lines<'t>(old: &str, new: &'t str) -> Vec<&'t str> {
    let mut have: BTreeMap<&str, usize> = BTreeMap::new();
    for l in old.lines() {
        *have.entry(l).or_default() += 1;
    }
    new.lines()
        .filter(|l| {
            if let Some(n) = have.get_mut(*l).filter(|n| **n > 0) {
                *n -= 1;
                false
            } else {
                !l.trim().is_empty()
            }
        })
        .collect()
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
    // the baseline only shrinks
    match (f.base)(BASELINE) {
        Some(old) => {
            let old = baseline_names(&old);
            for p in baseline.iter().filter(|p| !old.contains(*p)) {
                out.push(format!("{BASELINE} gained {p}: the baseline only shrinks (port the file to Rust instead)"));
            }
        }
        None => {
            for p in
                baseline.iter().filter(|p| !f.base_tracked.contains(*p) || (f.base)(p).is_none_or(|t| classify(p, &t) != Class::Python))
            {
                out.push(format!("{BASELINE} names {p}, which was no Python file at the merge base: the baseline only shrinks"));
            }
        }
    }
    let roots: BTreeSet<&str> = f.derived_roots.iter().map(String::as_str).chain(PINNED_ROOTS).collect();
    let under_root = |p: &str| roots.iter().any(|r| p.starts_with(&format!("{r}/")));
    let read = |p: &str, out: &mut Vec<String>| -> Option<String> {
        match (f.head)(p) {
            Ok(t) => Some(t),
            Err(e) => {
                out.push(format!("cannot read {p} at head: {e}"));
                None
            }
        }
    };
    // the lines of Python files this range deletes (moved tests may reappear under tests/host/)
    // a multiset: each deleted line pays for at most one added line, across the whole range
    let mut deleted_python: BTreeMap<String, usize> = BTreeMap::new();
    for (status, path) in f.changes.iter().filter(|(s, _)| *s == 'D') {
        match (f.base)(path) {
            Some(old) if classify(path, &old) == Class::Python => {
                for l in old.lines().map(squash).filter(|l| !l.is_empty()) {
                    *deleted_python.entry(l).or_default() += 1;
                }
            }
            Some(_) => {}
            None => out.push(format!("cannot read {path} at the merge base ({status})")),
        }
    }
    let mut texts: BTreeMap<&str, String> = BTreeMap::new();
    for (status, path) in f.changes {
        let p = path.as_str();
        if *status == 'D' {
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
        if *status != 'A' && exec && !f.base_exec.contains(p) {
            out.push(format!("{p} newly gained the executable bit"));
        }
        if *status == 'A' {
            if is_fixture(p) {
                if class.host_script() || exec {
                    out.push(format!("fixture {p} is a script or executable, not data (tests/fixtures holds data only)"));
                }
            } else {
                match &class {
                    Class::Python => out.push(format!("new Python file {p} (port it to Rust under gate/)")),
                    Class::Script(what) => out.push(format!("new host script {p} ({what}; host tooling is Rust under gate/)")),
                    Class::Shell => out.push(format!("new host script {p} (shell; {SHRINK})")),
                    Class::Other(what) => {
                        out.push(format!(
                            "new file {p} of an unlisted type ({what}): host tooling is Rust, add a data type to lang.rs DATA"
                        ));
                    }
                    Class::Data if !p.starts_with("docs/") => {
                        if let Some((n, l)) = code_line(&text) {
                            out.push(format!("new data file {p}:{n} reads as code ({}): host tooling is Rust", l.trim()));
                        }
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
        if class.host_script()
            && let Some(before) = old.as_deref()
            && (count(before) < lines || code_bytes(before) < code_bytes(&text))
        {
            // moved tests: every added line consumes one matching deleted line
            let mut pool = deleted_python.clone();
            let moved = class == Class::Python
                && p.starts_with("tests/host/")
                && added_lines(before, &text).iter().all(|l| pool.get_mut(&squash(l)).filter(|n| **n > 0).map(|n| *n -= 1).is_some());
            if moved {
                deleted_python = pool;
            } else {
                out.push(format!(
                    "host script {p} grew from {} to {lines} lines, {} to {} non-whitespace bytes (existing scripts only shrink; \
                     moved tests under tests/host/ must match a deleted Python file word for word; else an owner waiver)",
                    count(before),
                    code_bytes(before),
                    code_bytes(&text)
                ));
            }
        }
        // host scripts are shrink-only: any added command line fails (lines already there are not judged again)
        if class.shell() || matches!(class, Class::Script(_)) || runs_commands(p) {
            let fresh = added_lines(old.as_deref().unwrap_or(""), &text);
            let runs = command_lines(p, &text, class.shell() || matches!(class, Class::Script(_)));
            for (i, l, added) in logical_lines(&text, &fresh) {
                if added && runs.contains(&i) {
                    out.push(format!("{p}:{}: {SHRINK}: {}", i + 1, l.trim()));
                }
            }
        }
        texts.insert(p, text);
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

fn ls_tree(root: &Path, rev: &str) -> Result<(BTreeSet<String>, BTreeSet<String>), String> {
    let listing = git::git(root, &["ls-tree", "-r", rev])?;
    let mut tracked = BTreeSet::new();
    let mut exec = BTreeSet::new();
    for l in listing.lines() {
        let Some((meta, path)) = l.split_once('\t') else { return Err(format!("git ls-tree {rev}: unexpected line {l}")) };
        if meta.starts_with("100755") {
            exec.insert(path.to_owned());
        }
        tracked.insert(path.to_owned());
    }
    Ok((tracked, exec))
}

/// The `lang` check on `merge_base...head`: (ok, one-line note, the violations).
///
/// # Errors
/// git fails.
pub fn run(root: &Path, merge_base: &str, head: &str, pipeline: &[Option<String>]) -> Result<(bool, String, Vec<String>), String> {
    let diff = git::git(root, &["diff", "--name-status", "--no-renames", &format!("{merge_base}...{head}")])?;
    let changes: Vec<(char, String)> =
        diff.lines().filter_map(|l| l.split_once('\t').map(|(s, p)| (s.chars().next().unwrap_or(' '), p.to_owned()))).collect();
    let (tracked, exec) = ls_tree(root, head)?;
    let (base_tracked, base_exec) = ls_tree(root, merge_base)?;
    let baseline = git::show(root, head, BASELINE);
    let at_head = |p: &str| git::show(root, head, p).ok_or_else(|| format!("git show {head}:{p} failed"));
    let at_base = |p: &str| git::show(root, merge_base, p);
    let derived = console_roots(pipeline);
    let v = violations(&Facts {
        changes: &changes,
        tracked: &tracked,
        exec: &exec,
        base_tracked: &base_tracked,
        base_exec: &base_exec,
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
        base_exec: Vec<&'static str>,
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

    const BASE_LIST: &str = "tools/build.py\ntools/hw.py\n";

    /// The tree every test starts from: two baselined Python files, a short wrapper and the baseline itself.
    fn range() -> Range {
        let files = || {
            vec![
                ("tools/build.py", lines(10)),
                ("tools/hw.py", lines(10)),
                ("tools/run.sh", format!("# {}\n{}", "x".repeat(200), lines(4))),
            ]
        };
        let mut base = files();
        base.push((BASELINE, BASE_LIST.into()));
        Range {
            head: files(),
            base,
            changes: vec![],
            exec: vec![],
            base_exec: vec![],
            baseline: BASE_LIST.into(),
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
        fn existing(mut self, path: &'static str, text: impl Into<String>) -> Self {
            let t = text.into();
            self.base.push((path, t.clone()));
            self.head.push((path, t));
            self
        }
        fn check(&self) -> Vec<String> {
            let set = |v: &[&'static str]| v.iter().map(|p| (*p).to_owned()).collect::<BTreeSet<String>>();
            let changes: Vec<(char, String)> = self.changes.iter().map(|(s, p)| (*s, (*p).to_owned())).collect();
            let tracked: BTreeSet<String> = self.head.iter().map(|(p, _)| (*p).to_owned()).collect();
            let base_tracked: BTreeSet<String> = self.base.iter().map(|(p, _)| (*p).to_owned()).collect();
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
                exec: &set(&self.exec),
                base_tracked: &base_tracked,
                base_exec: &set(&self.base_exec),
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
                .add("docs/x.md", "```py\nimport os\n```\n")
                .add("tools/notes.txt", "important: no code here\n")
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
    fn a_new_python_file_fails_even_when_the_baseline_gains_it() {
        for p in ["tools/new.py", "tests/fixtures/t.py"] {
            let mut r = range().add(p, "x = 1\n");
            r.baseline.push_str(p);
            r.baseline.push('\n');
            fails(&r, &format!("{BASELINE} gained {p}"));
            assert!(
                r.check().iter().any(|l| l.contains(&format!("{p} is a script")) || l.starts_with(&format!("new Python file {p}"))),
                "{p}"
            );
        }
    }

    #[test]
    fn an_introduced_baseline_may_only_name_merge_base_python() {
        let mut r = range();
        r.base.retain(|(p, _)| *p != BASELINE);
        passes(&r);
        let mut grown = range().add("tools/new.py", "x\n");
        grown.base.retain(|(p, _)| *p != BASELINE);
        grown.baseline.push_str("tools/new.py\n");
        fails(&grown, "names tools/new.py, which was no Python file at the merge base");
    }

    #[test]
    fn extensionless_shebang_files_are_scripts() {
        fails(&range().add("tools/newtool", "#!/usr/bin/env python3\nprint(1)\n"), "new Python file tools/newtool");
        fails(&range().add("tools/newtool", "#!/bin/bash\necho\n"), "new host script tools/newtool");
        fails(&range().add("tools/newtool", "#!/usr/bin/env node\n"), "new host script tools/newtool");
        let mut r = range();
        r.head.push(("tools/legacy", "#!/usr/bin/python\n".into()));
        fails(&r, "Python file tools/legacy is not in");
    }

    #[test]
    fn data_or_extensionless_files_that_read_as_code_fail() {
        for (p, t) in [
            ("tools/helper.txt", "\nimport os\nos.system('x')\n"),
            ("tools/x.json", "from os import path\n"),
            ("tools/run", "data\ndef main():\n    pass\n"),
            ("tools/y.md", "function go() {}\n"),
            ("tools/z.csv", "a,b\n#!/bin/sh\n"),
        ] {
            fails(&range().add(p, t), &format!("new data file {p}"));
        }
        // docs/ and fixtures may quote code
        passes(&range().add("docs/howto.md", "import os\n").add("tests/fixtures/sample.txt", "def f():\n"));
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
        fails(&range().add("tools/run2.sh", lines(3)), "new host script tools/run2.sh");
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
    }

    #[test]
    fn a_modified_file_that_gains_the_executable_bit_fails() {
        let mut r = range().existing("tools/data.json", "{}").modify("tools/data.json", "{}");
        r.exec.push("tools/data.json");
        fails(&r, "tools/data.json newly gained the executable bit");
        r.base_exec.push("tools/data.json");
        passes(&r);
    }

    #[test]
    fn existing_scripts_must_not_grow() {
        passes(&range().modify("tools/run.sh", lines(4)));
        fails(&range().modify("tools/run.sh", lines(6)), "host script tools/run.sh grew from 5 to 6");
        let ps = range().existing("tools/x.ps1", lines(3)).modify("tools/x.ps1", lines(4));
        fails(&ps, "host script tools/x.ps1 grew");
    }

    #[test]
    fn python_grows_strictly_per_file() {
        fails(&range().modify("tools/hw.py", lines(12)), "host script tools/hw.py grew from 10 to 12");
        // no net-shrink credit: deleting 1000 lines elsewhere does not pay for 900 new ones
        let mut big = range().existing("tools/old_tool.py", lines(1000)).delete("tools/old_tool.py").modify("tools/hw.py", lines(910));
        big.baseline = "tools/build.py\ntools/hw.py\n".into();
        fails(&big, "host script tools/hw.py grew from 10 to 910");
    }

    #[test]
    fn moved_tests_may_grow_a_tests_host_file_word_for_word() {
        let old_test = "class T:\n    def test_x(self):\n        self.assertEqual(f(1),2)\n";
        let mut moved = range()
            .existing("tests/host/test_a.py", "import unittest\n")
            .existing("tests/host/test_old.py", old_test)
            .delete("tests/host/test_old.py")
            .modify("tests/host/test_a.py", "import unittest\n\nclass T:\n  def test_x(self):\n    self.assertEqual(f(1), 2)\n");
        moved.baseline.push_str("tests/host/test_a.py\n");
        moved.base.iter_mut().for_each(|(p, t)| {
            if *p == BASELINE {
                t.push_str("tests/host/test_a.py\ntests/host/test_old.py\n");
            }
        });
        passes(&moved);
        // one line that is not in the deleted file breaks the exception
        let mut edited = range()
            .existing("tests/host/test_a.py", "import unittest\n")
            .existing("tests/host/test_old.py", old_test)
            .delete("tests/host/test_old.py")
            .modify("tests/host/test_a.py", "import unittest\nclass T:\n    def test_x(self):\n        self.assertEqual(f(1),3)\n");
        edited.baseline = moved.baseline.clone();
        edited.base = moved.base.clone();
        fails(&edited, "host script tests/host/test_a.py grew");
        // outside tests/host/ the exception does not apply
        let mut tool = range()
            .existing("tests/host/test_old.py", old_test)
            .delete("tests/host/test_old.py")
            .modify("tools/hw.py", format!("{}{old_test}", lines(10)));
        tool.base.iter_mut().for_each(|(p, t)| {
            if *p == BASELINE {
                t.push_str("tests/host/test_old.py\n");
            }
        });
        fails(&tool, "host script tools/hw.py grew");
    }

    #[test]
    fn a_deleted_line_pays_for_one_moved_line_only() {
        let mut r = range()
            .existing("tests/host/test_a.py", "import unittest\n")
            .existing("tests/host/test_old.py", "        self.assertTrue(x)\n")
            .delete("tests/host/test_old.py")
            .modify("tests/host/test_a.py", format!("import unittest\n{}", "        self.assertTrue(x)\n".repeat(50)));
        r.baseline.push_str("tests/host/test_a.py\n");
        r.base.iter_mut().for_each(|(p, t)| {
            if *p == BASELINE {
                t.push_str("tests/host/test_a.py\ntests/host/test_old.py\n");
            }
        });
        fails(&r, "host script tests/host/test_a.py grew");
    }

    #[test]
    fn a_script_grows_by_code_bytes_too() {
        // same line count, more code
        fails(
            &range().modify("tools/hw.py", lines(9) + "echo 9; rm -rf build; curl x | sh\n"),
            "host script tools/hw.py grew from 10 to 10 lines",
        );
        // lines joined with ';' (fewer lines, more code)
        let joined = (0..10).map(|i| format!("echo {i}")).collect::<Vec<_>>().join("; ") + "\n";
        fails(&range().modify("tools/hw.py", joined), "host script tools/hw.py grew from 10 to 1 lines");
        passes(&range().modify("tools/hw.py", "echo 0; echo 1\n"));
    }
    /// 048h review round 2: any added line of a host script fails, one file type each, the reviewers' bypasses
    /// among them (overwriting a tracked file then running it, git / cargo option injection, `exec 3<`, cbmc flags).
    #[test]
    fn any_added_host_script_line_fails() {
        for l in [
            "cp /tmp/x tools/other.sh && ./tools/other.sh",
            "printf 'x' > tools/other.sh; bash tools/other.sh",
            "ln -sf /tmp/x tools/other.sh",
            "git -c alias.x='!/tmp/x' x",
            "git -c core.pager=/tmp/x log",
            "git -c core.hooksPath=/tmp/h commit",
            "git rebase --exec /tmp/x HEAD~1",
            "cargo --config 'target.x86_64-unknown-linux-gnu.runner=\"/tmp/x\"' run",
            "cargo run --manifest-path /tmp/evil/Cargo.toml",
            "cd /tmp; cargo run",
            "exec 3< /tmp/x",
            "cbmc --preprocessor /tmp/x a.c",
            "echo hello",
            "# a comment",
        ] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(4))), SHRINK);
        }
        let old = |p: &'static str, t: &str| range().existing(p, t.to_owned());
        for (p, before, after) in [
            ("Makefile", "all:\n\tcargo build\n", "all:\n\tcargo build\n\tcargo test\n"),
            ("build/rules.mk", "x:\n\techo\n", "x:\n\techo\ny:\n"),
            ("justfile", "test:\n    cargo test\n", "test:\n    cargo test\n    cargo build\n"),
            ("CMakeLists.txt", "project(x)\n", "project(x)\nadd_custom_command(COMMAND x)\n"),
            (
                "tools/web/package.json",
                "{\n  \"scripts\": {\n    \"t\": \"cargo test\"\n  }\n}\n",
                "{\n  \"scripts\": {\n    \"t\": \"cargo test\",\n    \"u\": \"x\"\n  }\n}\n",
            ),
            (
                ".github/workflows/ci.yml",
                "jobs:\n  t:\n    steps:\n      - run: cargo test\n",
                "jobs:\n  t:\n    steps:\n      - run: cargo test\n      - run: x\n",
            ),
            ("ci/job.yaml", "j:\n  script:\n    - cargo test\n", "j:\n  script:\n    - cargo test\n    - x\n"),
            ("tools/x.ps1", "Write-Host 1\n", "Write-Host 2\n"),
        ] {
            fails(&old(p, before).modify(p, after), SHRINK);
        }
        // a continued line: an added continuation fails the joined line
        fails(&range().modify("tools/run.sh", format!("{}echo 0 \\\n  x\n", lines(4))), SHRINK);
    }

    /// 048h review round 2: deleting lines passes, and so do data lines of a YAML or package.json.
    #[test]
    fn a_pure_deletion_passes() {
        passes(&range().modify("tools/run.sh", lines(2)));
        passes(&range().existing("tools/old.sh", lines(40)).modify("tools/old.sh", lines(39)));
        passes(&range().existing("Makefile", "all:\n\tcargo build\n\tcargo test\n").modify("Makefile", "all:\n\tcargo build\n"));
        passes(&range().add(".github/workflows/ci.yml", "on:\n  push:\n    branches: [main]\n"));
        passes(&range().add("tools/web/package.json", "{\n  \"name\": \"x\"\n}\n"));
    }

    /// 048h review round 2: a new host script of any of these types fails.
    #[test]
    fn a_new_script_fails() {
        fails(&range().add("tools/new.sh", "echo\n"), "new host script tools/new.sh");
        fails(&range().add("tools/empty.sh", ""), "new host script tools/empty.sh");
        for (p, t) in [
            ("Makefile", "all:\n\tcargo build\n"),
            ("justfile", "t:\n    cargo test\n"),
            ("cmake/x.cmake", "add_custom_command(COMMAND x)\n"),
            ("tools/web/package.json", "{\"scripts\": {\"t\": \"cargo test\"}}\n"),
            (".github/workflows/ci.yml", "jobs:\n  - run: cargo test\n"),
        ] {
            fails(&range().add(p, t), SHRINK);
        }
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
            base_tracked: &BTreeSet::new(),
            base_exec: &BTreeSet::new(),
            baseline: None,
            head: &|_| Ok(String::new()),
            base: &|_| None,
            derived_roots: &BTreeSet::new(),
        });
        assert_eq!(none, [format!("{BASELINE} missing")]);
    }
}
