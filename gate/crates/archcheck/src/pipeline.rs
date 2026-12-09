//! pipeline - the build pipeline under tools/: tools/build.py and every tools module it imports, transitively. These
//! files set the release bytes and the C flags, so the gate treats a change to any of them as product code.
//!
//! Imports are read with `pylex` (`import a, b.c as d`, `from a.b import c`, at any nesting: build.py imports
//! build_c inside main()). build.py puts tools/ first on sys.path, so a dotted module resolves against tools/ and
//! against the repository root (`from tools import x`): every prefix `a`, `a.b` gives `a.py` and `a/__init__.py`,
//! and `from a import x` also tries the submodule `a.x`. Only files under tools/ that exist are pipeline files;
//! anything else (the standard library) is not.
//!
//! Fail closed: imports the tokens cannot follow make the whole of tools/ product. A pipeline file that names
//! `importlib`, `__import__` or `runpy`, calls `exec(`, passes a `.py` path literal inside a `subprocess.<f>(...)`
//! call, or holds a `tools/....py` path literal widens the product set to all of tools/, with the reasons printed;
//! so does a pipeline file the tokenizer rejects. Every `.py` path literal (a string with no whitespace ending in
//! `.py`) also makes any changed file ending in that path product.
//!
//! Since 048h the build itself is Rust (`tools/build.py` and `tools/build_c.py` are shims): the crate
//! [`RUST_CRATE`] is pipeline too, every file under it product ([`Pipeline::covers`]), and its pipeline files (the
//! cache key of a build) are its manifest and each source its `mod` declarations reach from src/lib.rs and
//! src/main.rs. A crate file that uses `#[path`, `include!`, `include_str!` or `include_bytes!` fails closed like a
//! dynamic Python import; a `.py` string literal in it (the build reads tests/emu_res.py) makes that file product.

use std::collections::BTreeSet;

use crate::pylex::{Lexed, Tk, lex};

pub const ENTRY: &str = "tools/build.py";
/// The Rust build (048h).
pub const RUST_CRATE: &str = "gate/crates/build";

/// What one file contributes: the dotted modules it imports, the dynamic-import triggers (`line: what`), and the
/// `.py` path string literals.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Scan {
    pub imports: Vec<String>,
    pub triggers: Vec<String>,
    pub py_literals: Vec<String>,
}

/// The pipeline of a tree.
#[derive(Debug, Default)]
pub struct Pipeline {
    /// pipeline files, repository-relative
    pub files: BTreeSet<String>,
    /// why all of tools/ counts as product (empty: only `files`)
    pub wide: Vec<String>,
    /// `.py` path literals in pipeline files: a changed file ending in one of them is product
    pub py_literals: BTreeSet<String>,
}

impl Pipeline {
    /// Whether a changed tools/ (or other non-product) path is product because of the pipeline.
    #[must_use]
    pub fn covers(&self, path: &str) -> bool {
        self.files.contains(path)
            || path.strip_prefix(RUST_CRATE).is_some_and(|r| r.starts_with('/'))
            || (!self.wide.is_empty() && path.starts_with("tools/"))
            || self.py_literals.iter().any(|l| path == l || path.ends_with(&format!("/{l}")))
    }
}

/// A string value that is a whole `.py` path: no whitespace, ends in `.py`.
fn is_py_path(s: &str) -> bool {
    s.len() > 3 && std::path::Path::new(s).extension().is_some_and(|e| e.eq_ignore_ascii_case("py")) && !s.chars().any(char::is_whitespace)
}

/// The imports, dynamic-import triggers and `.py` literals of one Python source.
#[must_use]
pub fn scan(src: &str) -> Scan {
    let l = match lex(src) {
        Ok(l) => l,
        Err(e) => return Scan { triggers: vec![format!("{}: not tokenizable ({})", e.line, e.msg)], ..Scan::default() },
    };
    let t = &l.toks;
    let name = |k: usize| match t.get(k).map(|x| &x.tk) {
        Some(Tk::Name(n)) => Some(n.as_str()),
        _ => None,
    };
    let op = |k: usize| match t.get(k).map(|x| &x.tk) {
        Some(Tk::Op(o)) => Some(*o),
        _ => None,
    };
    let end = |k: usize| k >= t.len() || t[k].tk == Tk::Newline || op(k) == Some(";");
    // a dotted name starting at k: (name, index after it)
    let dotted = |mut k: usize| {
        let mut s = name(k)?.to_owned();
        k += 1;
        while op(k) == Some(".")
            && let Some(n) = name(k + 1)
        {
            s.push('.');
            s.push_str(n);
            k += 2;
        }
        Some((s, k))
    };
    let mut out = Scan::default();
    triggers(&l, &mut out);
    let mut k = 0;
    while k < t.len() {
        match name(k) {
            Some("from") => {
                // relative imports (from . import x) are not tools-level modules
                let module = if op(k + 1) == Some(".") || op(k + 1) == Some("...") { None } else { dotted(k + 1) };
                while !end(k) && name(k) != Some("import") {
                    k += 1;
                }
                if let Some((m, _)) = module {
                    out.imports.push(m.clone());
                    // `from a import x`: x may be the submodule a.x
                    let mut expect = true;
                    k += 1;
                    while !end(k) {
                        match (name(k), op(k)) {
                            (Some(n), _) if expect => {
                                out.imports.push(format!("{m}.{n}"));
                                expect = false;
                            }
                            (_, Some(",")) => expect = true,
                            _ => {}
                        }
                        k += 1;
                    }
                }
                while !end(k) {
                    k += 1;
                }
            }
            Some("import") => {
                k += 1;
                let mut expect = true;
                while !end(k) {
                    if expect && let Some((m, next)) = dotted(k) {
                        out.imports.push(m);
                        expect = false;
                        k = next;
                        continue;
                    }
                    if op(k) == Some(",") {
                        expect = true;
                    }
                    k += 1;
                }
            }
            _ => k += 1,
        }
    }
    out
}

/// The fail-closed triggers and the `.py` path literals of a token stream.
fn triggers(l: &Lexed, out: &mut Scan) {
    const DYNAMIC: [&str; 3] = ["importlib", "__import__", "runpy"];
    let t = &l.toks;
    let name = |k: usize| match t.get(k).map(|x| &x.tk) {
        Some(Tk::Name(n)) => Some(n.as_str()),
        _ => None,
    };
    let op = |k: usize| match t.get(k).map(|x| &x.tk) {
        Some(Tk::Op(o)) => Some(*o),
        _ => None,
    };
    // tokens inside the argument list of a `subprocess.<f>(...)` call
    let mut in_subprocess = vec![false; t.len()];
    for k in 0..t.len() {
        if name(k) == Some("subprocess") && op(k + 1) == Some(".") && name(k + 2).is_some() && op(k + 3) == Some("(") {
            let close = l.partner.get(k + 3).copied().filter(|&c| c != usize::MAX && c < t.len()).unwrap_or(t.len() - 1);
            in_subprocess[k + 3..=close].iter_mut().for_each(|b| *b = true);
        }
    }
    for (k, tok) in t.iter().enumerate() {
        match &tok.tk {
            Tk::Name(n) if DYNAMIC.contains(&n.as_str()) => out.triggers.push(format!("{}: {n}", tok.line)),
            Tk::Name(n) if n == "exec" && op(k + 1) == Some("(") => out.triggers.push(format!("{}: exec(", tok.line)),
            Tk::Str { value, .. } if DYNAMIC.contains(&value.as_str()) => out.triggers.push(format!("{}: '{value}'", tok.line)),
            Tk::Str { value, .. } if is_py_path(value) => {
                if in_subprocess[k] {
                    out.triggers.push(format!("{}: subprocess runs '{value}'", tok.line));
                } else if value.starts_with("tools/") || value.contains("/tools/") {
                    out.triggers.push(format!("{}: tools path literal '{value}'", tok.line));
                }
                out.py_literals.push(value.trim_start_matches("./").to_owned());
            }
            _ => {}
        }
    }
}

/// The files a dotted module can be, under tools/ (resolved against tools/ and against the repository root).
fn candidates(module: &str) -> Vec<String> {
    let segs: Vec<&str> = module.split('.').collect();
    let mut out = Vec::new();
    for base in ["tools/", ""] {
        for n in 1..=segs.len() {
            let p = format!("{base}{}", segs[..n].join("/"));
            for c in [format!("{p}.py"), format!("{p}/__init__.py")] {
                if c.starts_with("tools/") && !out.contains(&c) {
                    out.push(c);
                }
            }
        }
    }
    out
}

/// The `mod name;` declarations of a Rust source (`pub`, `pub(crate)` allowed; inline `mod x { }` blocks are not
/// files), and the fail-closed triggers (`#[path`, `include!` and friends) as `line: what`.
fn rust_scan(src: &str) -> (Vec<String>, Vec<String>, Vec<String>) {
    let (mut mods, mut triggers, mut lits) = (Vec::new(), Vec::new(), Vec::new());
    for (i, line) in src.lines().enumerate() {
        let code = line.split("//").next().unwrap_or("");
        for t in ["#[path", "include!", "include_str!", "include_bytes!"] {
            if code.contains(t) {
                triggers.push(format!("{}: {t}", i + 1));
            }
        }
        let mut rest = code.trim_start();
        if let Some(r) = rest.strip_prefix("pub") {
            rest = r.trim_start();
            if rest.starts_with('(') {
                rest = rest.find(')').map_or("", |e| rest[e + 1..].trim_start());
            }
        }
        if let Some(name) = rest.strip_prefix("mod ").and_then(|r| r.trim().strip_suffix(';')) {
            let name = name.trim();
            if !name.is_empty() && name.chars().all(|c| c == '_' || c.is_ascii_alphanumeric()) {
                mods.push(name.to_owned());
            }
        }
        // `.py` string literals: "tests/emu_res.py"
        for piece in code.split('"').skip(1).step_by(2) {
            if is_py_path(piece) && !piece.contains('\\') {
                lits.push(piece.trim_start_matches("./").to_owned());
            }
        }
    }
    (mods, triggers, lits)
}

/// The Rust build crate's pipeline files: its manifest, src/lib.rs, src/main.rs and the sources their `mod`
/// declarations reach (`a.rs` declares `b` in `a/b.rs` or `a/b/mod.rs`).
fn rust_files(read: &dyn Fn(&str) -> Option<String>, p: &mut Pipeline) {
    let manifest = format!("{RUST_CRATE}/Cargo.toml");
    if read(&manifest).is_none() {
        return;
    }
    p.files.insert(manifest);
    let mut todo = vec![format!("{RUST_CRATE}/src/lib.rs"), format!("{RUST_CRATE}/src/main.rs")];
    while let Some(f) = todo.pop() {
        let Some(src) = read(&f) else { continue };
        if !p.files.insert(f.clone()) {
            continue;
        }
        let (mods, triggers, lits) = rust_scan(&src);
        p.wide.extend(triggers.iter().map(|w| format!("{f}:{w}")));
        p.py_literals.extend(lits);
        let (dir, stem) = f.rsplit_once('/').map_or(("", f.as_str()), |(d, s)| (d, s.trim_end_matches(".rs")));
        let base = if matches!(stem, "lib" | "main" | "mod") { dir.to_owned() } else { format!("{dir}/{stem}") };
        for m in mods {
            let cands = [format!("{base}/{m}.rs"), format!("{base}/{m}/mod.rs")];
            match cands.iter().find(|c| read(c).is_some()) {
                Some(c) => todo.push(c.clone()),
                None => p.wide.push(format!("{f}: mod {m} has no file")),
            }
        }
    }
}

/// The pipeline (repository-relative files), read through `read(path) -> contents` so it works on a checkout or on
/// a commit (`git show`).
pub fn files(read: &dyn Fn(&str) -> Option<String>) -> Pipeline {
    let mut p = Pipeline::default();
    rust_files(read, &mut p);
    let mut todo = vec![ENTRY.to_owned()];
    while let Some(f) = todo.pop() {
        let Some(src) = read(&f) else { continue };
        if !p.files.insert(f.clone()) {
            continue;
        }
        let s = scan(&src);
        p.wide.extend(s.triggers.iter().map(|w| format!("{f}:{w}")));
        p.py_literals.extend(s.py_literals);
        for m in s.imports {
            for cand in candidates(&m) {
                if !p.files.contains(&cand) && read(&cand).is_some() {
                    todo.push(cand);
                }
            }
        }
    }
    p
}

/// The pinned pipeline files of the tree: the shim, the build crate's manifest and each of its sources by name.
const PINNED_MODULES: [&str; 13] =
    ["cli", "cmod", "dirty", "elfhash", "flavour", "fr", "image", "json", "lib", "main", "proc", "toolpath", "xbe"];

/// `Ok` when the derived pipeline of the tree (read through `read`) is exactly the pinned one (#488: `gate prep` runs
/// this, so a new build module fails there instead of only in the full gate's `real_pipeline_is_pinned`). A new module
/// of the build crate must be added to [`PINNED_MODULES`] on purpose, so a change to what counts as product shows in review.
///
/// # Errors
/// The pipeline differs from the pin (lists the unpinned and the missing files), or the `.py` literals or wide
/// triggers changed.
pub fn check_pinned(read: &dyn Fn(&str) -> Option<String>) -> Result<(), String> {
    let got = files(read);
    let mut want: BTreeSet<String> = [ENTRY.to_owned(), format!("{RUST_CRATE}/Cargo.toml")].into();
    want.extend(PINNED_MODULES.iter().map(|m| format!("{RUST_CRATE}/src/{m}.rs")));
    let mut msg = Vec::new();
    for f in got.files.difference(&want) {
        msg.push(format!("unpinned pipeline file {f}"));
    }
    for f in want.difference(&got.files) {
        msg.push(format!("pinned file {f} is not in the pipeline"));
    }
    if got.py_literals != BTreeSet::from(["tests/emu_res.py".to_owned()]) {
        msg.push(format!("the .py literals changed: {:?}", got.py_literals));
    }
    if !got.wide.is_empty() {
        msg.push(format!("dynamic-import triggers: {:?}", got.wide));
    }
    if msg.is_empty() {
        return Ok(());
    }
    Err(format!(
        "{}
Fix: add the module to PINNED_MODULES in gate/crates/archcheck/src/pipeline.rs (and the build.md doc), commit, re-run",
        msg.join("
")
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::testutil::repo_root;
    use std::collections::BTreeMap;

    fn pipe(tree: &[(&str, &str)]) -> Pipeline {
        let tree: BTreeMap<&str, &str> = tree.iter().copied().collect();
        files(&|p: &str| tree.get(p).map(|s| (*s).to_owned()))
    }

    #[test]
    fn import_forms() {
        let src = "import os, build_c as B, a.b\nfrom xbe_add_section import add_section, x\nif t:\n    from fr_imports import IMPORTS\nfrom . import rel\nimport re; import json\n";
        assert_eq!(
            scan(src).imports,
            [
                "os",
                "build_c",
                "a.b",
                "xbe_add_section",
                "xbe_add_section.add_section",
                "xbe_add_section.x",
                "fr_imports",
                "fr_imports.IMPORTS",
                "re",
                "json"
            ]
        );
    }

    #[test]
    fn transitive_and_stdlib_excluded() {
        let got = pipe(&[
            ("tools/build.py", "import os, re\nimport build_c\n"),
            ("tools/build_c.py", "from helper import f\n"),
            ("tools/helper.py", "import build_c\n"),
            ("tools/unrelated.py", ""),
        ]);
        assert_eq!(got.files.into_iter().collect::<Vec<_>>(), ["tools/build.py", "tools/build_c.py", "tools/helper.py"]);
        assert_eq!(got.wide, Vec::<String>::new());
    }

    // the reviewer's seven cases (048d re-review, #48)

    fn wide_because(src: &str, why: &str) {
        let p = pipe(&[("tools/build.py", src), ("tools/x.py", "")]);
        assert!(p.wide.iter().any(|w| w.contains(why)), "{why} not in {:?}", p.wide);
        assert!(p.covers("tools/x.py") && p.covers("tools/anything.py"));
    }

    #[test]
    fn case_importlib_widens() {
        wide_because("import importlib\nm = importlib.import_module('x')\n", "importlib");
    }

    #[test]
    fn case_dunder_import_widens() {
        wide_because("m = __import__('x')\n", "__import__");
    }

    #[test]
    fn case_exec_open_widens() {
        wide_because("exec(open(os.path.join(HERE, 'x.py')).read())\n", "exec(");
    }

    #[test]
    fn case_subprocess_script_widens() {
        wide_because("import subprocess\nsubprocess.check_call([sys.executable, os.path.join(HERE, 'x.py')])\n", "subprocess runs 'x.py'");
    }

    #[test]
    fn case_tools_path_literal_widens() {
        wide_because("SCRIPT = 'tools/x.py'\n", "tools path literal 'tools/x.py'");
    }

    #[test]
    fn case_from_tools_import_resolves() {
        let p = pipe(&[("tools/build.py", "from tools import x\n"), ("tools/x.py", ""), ("tools/y.py", "")]);
        assert!(p.wide.is_empty(), "{:?}", p.wide);
        assert!(p.covers("tools/x.py"));
        assert!(!p.covers("tools/y.py"));
    }

    #[test]
    fn case_dotted_package_resolves() {
        let p = pipe(&[
            ("tools/build.py", "import pkg.sub\n"),
            ("tools/pkg/__init__.py", ""),
            ("tools/pkg/sub.py", "from pkg import leaf\n"),
            ("tools/pkg/leaf.py", ""),
            ("tools/pkg/other.py", ""),
        ]);
        let got: Vec<&str> = p.files.iter().map(String::as_str).collect();
        assert_eq!(got, ["tools/build.py", "tools/pkg/__init__.py", "tools/pkg/leaf.py", "tools/pkg/sub.py"]);
        assert!(!p.covers("tools/pkg/other.py"));
    }

    #[test]
    fn case_static_stays_narrow() {
        // docstrings and messages that mention paths or the trigger words are not triggers
        let p = pipe(&[
            (
                "tools/build.py",
                "\"\"\"usage: python3 tools/build.py; see importlib docs\"\"\"\nimport subprocess\nimport x\nsubprocess.run(['nasm', '-f', 'bin'])\n",
            ),
            ("tools/x.py", ""),
            ("tools/helper.py", ""),
        ]);
        assert!(p.wide.is_empty(), "{:?}", p.wide);
        assert!(p.covers("tools/x.py"));
        assert!(!p.covers("tools/helper.py"));
    }

    #[test]
    fn py_literal_covers_the_file_it_names() {
        let p = pipe(&[("tools/build.py", "open(os.path.join(ROOT, 'tests', 'emu_res.py'))\n"), ("tools/x.py", "")]);
        assert!(p.wide.is_empty(), "{:?}", p.wide);
        assert!(!p.covers("tools/x.py"));
        assert!(p.covers("tests/emu_res.py"));
        assert!(!p.covers("tests/emu_other.py"));
    }

    #[test]
    fn rust_crate_follows_mod_declarations() {
        let c = |f: &str| format!("{RUST_CRATE}/{f}");
        let tree: Vec<(String, &str)> = vec![
            (c("Cargo.toml"), "[package]\n"),
            (c("src/lib.rs"), "pub mod a;\npub(crate) mod b;\n#[cfg(test)]\nmod tests {\n}\n// mod commented;\n"),
            (c("src/main.rs"), "fn main() {}\n"),
            (c("src/a.rs"), "mod inner;\nconst P: &str = \"tests/emu_res.py\";\n"),
            (c("src/a/inner.rs"), ""),
            (c("src/b/mod.rs"), ""),
            (c("src/unused.rs"), ""),
            ("tools/build.py".into(), "import os\n"),
        ];
        let map: BTreeMap<String, &str> = tree.into_iter().collect();
        let p = files(&|f: &str| map.get(f).map(|s| (*s).to_owned()));
        let got: Vec<&str> = p.files.iter().map(String::as_str).collect();
        assert_eq!(
            got,
            [
                c("Cargo.toml"),
                c("src/a.rs"),
                c("src/a/inner.rs"),
                c("src/b/mod.rs"),
                c("src/lib.rs"),
                c("src/main.rs"),
                "tools/build.py".into()
            ]
        );
        assert!(p.wide.is_empty(), "{:?}", p.wide);
        assert!(p.covers("tests/emu_res.py"));
        // every file of the crate is product, reached or not (its tests, a new file)
        assert!(p.covers(&c("src/unused.rs")) && p.covers(&c("tests/folders.rs")));
        assert!(!p.covers("gate/crates/buildx/src/lib.rs") && !p.covers("gate/crates/gate/src/main.rs"));
        let m2: BTreeMap<String, &str> =
            [(c("Cargo.toml"), ""), (c("src/lib.rs"), "mod gone;\nconst T: &str = include_str!(\"../../x.txt\");\n")].into_iter().collect();
        let p = files(&|f: &str| m2.get(f).map(|s| (*s).to_owned()));
        assert!(
            p.wide.iter().any(|w| w.contains("include_str!")) && p.wide.iter().any(|w| w.contains("mod gone has no file")),
            "{:?}",
            p.wide
        );
    }

    #[test]
    fn real_pipeline_holds_the_known_modules() {
        let root = repo_root();
        check_pinned(&|p: &str| std::fs::read_to_string(root.join(p)).ok()).unwrap();
    }

    /// #488: a new module of the build crate that nobody pinned fails the check (what `gate prep` runs).
    #[test]
    fn an_unpinned_build_module_fails_the_pin() {
        let root = repo_root();
        let disk = |p: &str| std::fs::read_to_string(root.join(p)).ok();
        let lib = disk("gate/crates/build/src/lib.rs").unwrap() + "
pub mod brand_new;
";
        let read = |p: &str| match p {
            "gate/crates/build/src/lib.rs" => Some(lib.clone()),
            "gate/crates/build/src/brand_new.rs" => Some(String::new()),
            _ => disk(p),
        };
        let e = check_pinned(&read).unwrap_err();
        assert!(e.contains("unpinned pipeline file gate/crates/build/src/brand_new.rs") && e.contains("PINNED_MODULES"), "{e}");
    }
}
