//! The emulator suites in the gate (D-proc-78, #48 slice 048f). `gate/emu_suites.toml` classifies every
//! `tests/emu_*.py`: a KEEP suite guards what the console cannot recover from or report (a hang or crash before
//! telemetry is up, a boot failure, memory corruption that bricks the run) and runs here; a STRIP suite stays in the
//! weekly tier (`tests/run_all.py`). A KEEP suite runs only when the change touches one of its modules
//! (docs/modules/modules.json), its own file or a helper it loads, the build pipeline, an unowned product file or the
//! table itself, and only on the flavours it names. A run is cached by a product fingerprint (the image and symbols
//! with the build tag masked, the stock xbe, the suite and every helper file), so an unchanged product never reruns.
//! Everything fails closed: an unclassified or missing suite, an unknown module or flavour, a helper that cannot be
//! read or a dynamic load the scan cannot follow is a FAIL.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::fs;
use std::io::Write as _;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::LazyLock;
use std::time::Instant;

use regex::Regex;
use sha2::{Digest, Sha256};

use crate::builds;

/// The classification table, repository-relative.
pub const TABLE: &str = "gate/emu_suites.toml";
const MODULES: &str = "docs/modules/modules.json";
const STOCK: &str = "base/defaultHaloCE.xbe";

/// docs/modules/modules.json: module -> globs, in file order.
pub type Modules = Vec<(String, Vec<String>)>;

/// A Python file by its extension (any case, as the lang check reads extensions).
fn is_py(p: &str) -> bool {
    Path::new(p).extension().is_some_and(|e| e.eq_ignore_ascii_case("py"))
}

/// One KEEP suite.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Suite {
    pub name: String,
    pub modules: Vec<String>,
    pub flavours: Vec<String>,
    pub why: String,
    /// rough seconds of one run, for longest-first ordering
    pub est: u32,
}

impl Suite {
    #[must_use]
    pub fn file(&self) -> String {
        suite_file(&self.name)
    }
}

fn suite_file(name: &str) -> String {
    format!("tests/emu_{name}.py")
}

/// `gate/emu_suites.toml`: `[keep.NAME]` (modules, flavours, why, est) and `[strip]` NAME = reason.
#[derive(Debug, Clone, Default)]
pub struct Table {
    pub keep: Vec<Suite>,
    pub strip: BTreeMap<String, String>,
}

/// Parses the table text (no tree checks; see `validate`).
///
/// # Errors
/// Not TOML, an unknown section or key, a missing or empty field, a name in both lists.
pub fn parse(text: &str) -> Result<Table, String> {
    let doc: toml::Table = text.parse().map_err(|e| format!("{TABLE}: {e}"))?;
    if let Some(sec) = doc.keys().find(|k| *k != "keep" && *k != "strip") {
        return Err(format!("{TABLE}: unknown section [{sec}]"));
    }
    let mut table = Table::default();
    if let Some(strip) = doc.get("strip") {
        let strip = strip.as_table().ok_or_else(|| format!("{TABLE}: [strip] is not a table"))?;
        for (name, why) in strip {
            let why = why.as_str().filter(|w| !w.trim().is_empty()).ok_or_else(|| format!("{TABLE}: strip.{name} needs a reason"))?;
            table.strip.insert(name.clone(), why.to_owned());
        }
    }
    if let Some(keep) = doc.get("keep") {
        let keep = keep.as_table().ok_or_else(|| format!("{TABLE}: [keep] is not a table"))?;
        for (name, entry) in keep {
            let entry = entry.as_table().ok_or_else(|| format!("{TABLE}: keep.{name} is not a table"))?;
            if let Some(key) = entry.keys().find(|k| !["modules", "flavours", "why", "est"].contains(&k.as_str())) {
                return Err(format!("{TABLE}: keep.{name}: unknown key {key}"));
            }
            let list = |key: &str| -> Result<Vec<String>, String> {
                let arr =
                    entry.get(key).and_then(toml::Value::as_array).ok_or_else(|| format!("{TABLE}: keep.{name} needs {key} = [...]"))?;
                let items: Vec<String> = arr.iter().filter_map(|x| x.as_str().map(str::to_owned)).collect();
                if items.is_empty() || items.len() != arr.len() {
                    return Err(format!("{TABLE}: keep.{name}.{key} must be a non-empty list of strings"));
                }
                Ok(items)
            };
            let why = entry.get("why").and_then(toml::Value::as_str).filter(|w| !w.trim().is_empty());
            let est = entry.get("est").map_or(Some(10), |x| x.as_integer().and_then(|i| u32::try_from(i).ok()));
            let suite = Suite {
                name: name.clone(),
                modules: list("modules")?,
                flavours: list("flavours")?,
                why: why.ok_or_else(|| format!("{TABLE}: keep.{name} needs why = \"...\" (what the console cannot report)"))?.to_owned(),
                est: est.ok_or_else(|| format!("{TABLE}: keep.{name}.est must be a whole number of seconds"))?,
            };
            if table.strip.contains_key(name) {
                return Err(format!("{TABLE}: {name} is both KEEP and STRIP"));
            }
            table.keep.push(suite);
        }
    }
    Ok(table)
}

/// The tree checks of a parsed table: every tests/emu_*.py is classified exactly once, every name is a suite on
/// disk, every module is in modules.json and every flavour is one the gate builds. Returns the problems.
#[must_use]
pub fn validate(t: &Table, on_disk: &BTreeSet<String>, modules: &[(String, Vec<String>)]) -> Vec<String> {
    let mut bad = Vec::new();
    for s in on_disk {
        if !t.strip.contains_key(s) && !t.keep.iter().any(|k| &k.name == s) {
            bad.push(format!("{} is not classified in {TABLE} (add it under [keep.{s}] or [strip])", suite_file(s)));
        }
    }
    for name in t.keep.iter().map(|k| &k.name).chain(t.strip.keys()) {
        if !on_disk.contains(name) {
            bad.push(format!("{TABLE} names {name}, but {} does not exist", suite_file(name)));
        }
    }
    for k in &t.keep {
        for m in &k.modules {
            if !modules.iter().any(|(n, _)| n == m) {
                bad.push(format!("keep.{}: module {m} is not in {MODULES}", k.name));
            }
        }
        let mut seen = BTreeSet::new();
        for f in &k.flavours {
            if builds::tag(f).is_none() {
                let known: Vec<&str> = builds::FLAVOURS.iter().map(|(f, ..)| *f).collect();
                bad.push(format!("keep.{}: flavour {f} is not one the gate builds ({})", k.name, known.join(", ")));
            }
            if !seen.insert(f) {
                bad.push(format!("keep.{}: flavour {f} listed twice", k.name));
            }
        }
    }
    bad
}

/// The suite names on disk: tests/emu_<name>.py.
fn on_disk(tree: &Path) -> Result<BTreeSet<String>, String> {
    let rd = fs::read_dir(tree.join("tests")).map_err(|e| format!("tests/: {e}"))?;
    Ok(rd
        .flatten()
        .filter_map(|e| {
            let n = e.file_name().to_string_lossy().into_owned();
            n.strip_prefix("emu_").and_then(|r| r.strip_suffix(".py")).map(str::to_owned)
        })
        .collect())
}

/// The table and modules.json of a tree, validated.
///
/// # Errors
/// Either file is missing or malformed, or `validate` finds a problem (all of them, one per line).
pub fn load(tree: &Path) -> Result<(Table, Modules), String> {
    let text = fs::read_to_string(tree.join(TABLE)).map_err(|e| format!("{TABLE}: {e}"))?;
    let t = parse(&text)?;
    let modules = codemap::descr::modules(tree).map_err(|e| format!("{MODULES}: {e}"))?;
    let bad = validate(&t, &on_disk(tree)?, &modules);
    if bad.is_empty() { Ok((t, modules)) } else { Err(bad.join("; ")) }
}

static IMPORT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?m)(?:^|;)[ \t]*import[ \t]+([\w.]+(?:[ \t]+as[ \t]+\w+)?(?:[ \t]*,[ \t]*[\w.]+(?:[ \t]+as[ \t]+\w+)?)*)")
        .expect("import")
});
static FROM: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?m)(?:^|;)[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+\(?([\w \t,]*)").expect("from"));
static JOIN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"os\.path\.join\(").expect("join"));
static SLASH: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"[\w)\]]\s*((?:/\s*['"][\w.-]+['"]\s*)+)"#).expect("slash"));
static PIECE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"^\s*['"]([\w./-]+)['"]\s*$"#).expect("piece"));
static COMPILE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?:^|[^\w.])(?:exec|compile)\(").expect("compile"));
/// Loaders the scan cannot follow: any use fails closed.
const OPAQUE: [&str; 5] = ["__import__(", "runpy", "spec_from_file_location", "SourceFileLoader", "load_source"];

/// The text inside the parentheses that open at `open` (the byte after `(`), balanced; None when unbalanced.
fn call_args(text: &str, open: usize) -> Option<&str> {
    let mut depth = 1usize;
    for (i, ch) in text[open..].char_indices() {
        match ch {
            '(' | '[' => depth += 1,
            ')' | ']' => {
                depth -= 1;
                if depth == 0 {
                    return Some(&text[open..open + i]);
                }
            }
            _ => {}
        }
    }
    None
}

/// The literal path pieces of each `os.path.join(...)` and `Path(...) / 'a' / 'b'` in `text`, joined: only the
/// literal arguments, in order (the base expression, `__file__` or a root variable, is not literal). A join with a
/// computed last argument is not listed.
fn literal_joins(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for m in JOIN.find_iter(text) {
        let Some(args) = call_args(text, m.end()) else { continue };
        let mut pieces = Vec::new();
        let mut depth = 0i32;
        let mut cur = String::new();
        for ch in args.chars().chain(std::iter::once(',')) {
            match ch {
                '(' | '[' => depth += 1,
                ')' | ']' => depth -= 1,
                ',' if depth == 0 => {
                    pieces.push(std::mem::take(&mut cur));
                    continue;
                }
                _ => {}
            }
            cur.push(ch);
        }
        let lits: Vec<Option<String>> = pieces.iter().map(|p| PIECE.captures(p).map(|c| c[1].to_owned())).collect();
        if lits.last().is_some_and(Option::is_some) {
            out.push(lits.into_iter().flatten().collect::<Vec<_>>().join("/"));
        }
    }
    for c in SLASH.captures_iter(text) {
        let pieces: Vec<&str> = STR_LIT.captures_iter(&c[1]).filter_map(|x| x.get(1)).map(|g| g.as_str()).collect();
        out.push(pieces.join("/"));
    }
    out
}
static IMPORT_MODULE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"import_module\(").expect("import_module"));
static IMPORT_MODULE_LIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"import_module\(\s*['"]([\w.]+)['"]\s*\)"#).expect("lit"));
static FILE_LIT: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"['"]((?:[\w.-]+/)*[\w.-]+\.(?:py|json|tsv|txt|csv|c|h|inc|asm|bin|ini))['"]"#).expect("file"));
static PATH_INSERT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"sys\.path\.insert\([^\n;]*").expect("path"));
static STR_LIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"['"]([\w./-]+)['"]"#).expect("str"));

/// `a/b/../c` -> `a/c`; None when it climbs above the root.
fn normal(p: &Path) -> Option<String> {
    let mut out: Vec<String> = Vec::new();
    for c in p.components() {
        match c {
            Component::Normal(s) => out.push(s.to_string_lossy().into_owned()),
            Component::ParentDir => {
                out.pop()?;
            }
            Component::CurDir => {}
            _ => return None,
        }
    }
    Some(out.join("/"))
}

/// The repository files a suite loads, itself included: Python modules it imports that exist in the tree (searched
/// in the importing file's directory, tests/, tools/, the root and the directories its `sys.path.insert` lines name;
/// `from P import x` also tries the module P.x, relative imports search the package), every quoted path literal and
/// every `os.path.join(...)` / `Path / 'a' / 'b'` with literal pieces that names an existing file (the
/// `exec(open(os.path.join(..., 'emu_res.py')))` harness, fixtures), and so on transitively through each Python file
/// found. Third-party and standard modules are not in the tree and are not followed.
///
/// # Errors
/// A file of the closure cannot be read, a `.py` literal or literal join names no file, or a file loads code in a way
/// the scan cannot follow: `__import__`, `runpy`, `spec_from_file_location`, `SourceFileLoader`, `load_source`,
/// `import_module` of a computed name, `exec(` / `compile(` in a file that names no `.py` file of the tree.
pub fn closure(tree: &Path, suite: &str) -> Result<BTreeSet<String>, String> {
    let mut done = BTreeSet::new();
    let mut todo = vec![suite.to_owned()];
    while let Some(f) = todo.pop() {
        if !done.insert(f.clone()) {
            continue;
        }
        if !is_py(&f) {
            if !tree.join(&f).is_file() {
                return Err(format!("{suite}: {f} is missing"));
            }
            continue;
        }
        let text = fs::read_to_string(tree.join(&f)).map_err(|e| format!("{suite}: {f}: {e}"))?;
        let dir = Path::new(&f).parent().unwrap_or_else(|| Path::new("")).to_path_buf();
        // the root too, so `from tools import x` resolves whether or not the suite puts the root on sys.path
        let mut dirs = vec![dir.clone(), PathBuf::from("tests"), PathBuf::from("tools"), PathBuf::new()];
        for m in PATH_INSERT.find_iter(&text) {
            let parts: Vec<&str> = STR_LIT.captures_iter(m.as_str()).filter_map(|c| c.get(1)).map(|g| g.as_str()).collect();
            let rel: PathBuf = parts.iter().collect();
            for base in [dir.clone(), PathBuf::new()] {
                if let Some(d) = normal(&base.join(&rel)).filter(|d| tree.join(d).is_dir()) {
                    dirs.push(PathBuf::from(d));
                }
            }
        }
        // (module path, search dirs): absolute imports search `dirs`, relative ones (`from . import x`) the package
        let mut mods: Vec<(String, Vec<PathBuf>)> = Vec::new();
        for c in IMPORT.captures_iter(&text) {
            mods.extend(c[1].split(',').filter_map(|p| p.split_whitespace().next()).map(|m| (m.to_owned(), dirs.clone())));
        }
        for c in FROM.captures_iter(&text) {
            let (pkg, names) = (&c[1], &c[2]);
            let dots = pkg.len() - pkg.trim_start_matches('.').len();
            let search = if dots == 0 {
                dirs.clone()
            } else {
                let mut d = dir.clone();
                for _ in 1..dots {
                    d.push("..");
                }
                vec![d]
            };
            let pkg = pkg.trim_start_matches('.');
            if !pkg.is_empty() {
                mods.push((pkg.to_owned(), search.clone()));
            }
            // `from tools import x`: x may be a module of the package
            for n in names.split(',').filter_map(|p| p.split_whitespace().next()).filter(|n| *n != "*") {
                mods.push((if pkg.is_empty() { n.to_owned() } else { format!("{pkg}.{n}") }, search.clone()));
            }
        }
        mods.extend(IMPORT_MODULE_LIT.captures_iter(&text).map(|c| (c[1].to_owned(), dirs.clone())));
        for (m, search) in &mods {
            let rel: PathBuf = m.split('.').collect();
            let hit = search.iter().find_map(|d| {
                [d.join(&rel).with_extension("py"), d.join(&rel).join("__init__.py")]
                    .into_iter()
                    .filter_map(|p| normal(&p))
                    .find(|p| tree.join(p).is_file())
            });
            if let Some(p) = hit {
                todo.push(p);
            }
        }
        let mut py_lits = 0;
        // joins first: the last piece of a join that resolves is not also a bare literal to resolve
        let lits: Vec<String> = literal_joins(&text).into_iter().chain(FILE_LIT.captures_iter(&text).map(|c| c[1].to_owned())).collect();
        let mut joined_last: BTreeSet<String> = BTreeSet::new();
        for lit in &lits {
            if joined_last.contains(lit) {
                continue;
            }
            let mut cands: Vec<PathBuf> = vec![dir.join(lit), PathBuf::from(lit)];
            if !lit.contains('/') {
                cands.extend(dirs.iter().map(|d| d.join(lit)));
            }
            match cands.iter().filter_map(|p| normal(p)).find(|p| tree.join(p).is_file()) {
                Some(p) => {
                    py_lits += usize::from(is_py(lit));
                    if let Some((_, last)) = lit.rsplit_once('/') {
                        joined_last.insert(last.to_owned());
                    }
                    todo.push(p);
                }
                None if is_py(lit) => return Err(format!("{suite}: {f} names {lit}, which is not a file of the tree")),
                None => {} // a directory, an output name or a path on the console
            }
        }
        if let Some(t) = OPAQUE.iter().find(|t| text.contains(*t)) {
            return Err(format!("{suite}: {f} loads code through {t}, which the helper scan cannot follow"));
        }
        if IMPORT_MODULE.find_iter(&text).count() != IMPORT_MODULE_LIT.find_iter(&text).count() {
            return Err(format!("{suite}: {f} calls import_module with a computed name, which the helper scan cannot follow"));
        }
        if COMPILE.is_match(&text) && py_lits == 0 {
            return Err(format!(
                "{suite}: {f} calls exec( / compile( without naming a .py file of the tree, which the helper scan cannot follow"
            ));
        }
    }
    Ok(done)
}

/// Which KEEP suites a change runs, and why: per suite (table order) the first changed file that selects it, or None.
/// A file selects every suite when it is the table, modules.json, a build pipeline file (`pipeline`) or a product
/// file (`product`) no module owns (fail closed); a product file selects the suites of the modules that own it; any
/// file selects the suites whose closure holds it. Docs, other tests and other tools select nothing.
#[must_use]
pub fn select(
    t: &Table,
    modules: &[(String, Vec<String>)],
    closures: &[BTreeSet<String>],
    changed: &[String],
    product: &dyn Fn(&str) -> bool,
    pipeline: &dyn Fn(&str) -> bool,
) -> Vec<Option<String>> {
    let mut out: Vec<Option<String>> = vec![None; t.keep.len()];
    for f in changed {
        let all = if f == TABLE || f == MODULES {
            Some(format!("{f} changed"))
        } else if pipeline(f) {
            Some(format!("{f} (build pipeline)"))
        } else {
            None
        };
        let owners: Vec<&str> = if product(f) {
            modules.iter().filter(|(_, g)| g.iter().any(|p| codemap::index::fnmatch(f, p))).map(|(m, _)| m.as_str()).collect()
        } else {
            vec![]
        };
        let all = all.or_else(|| (product(f) && owners.is_empty()).then(|| format!("{f} (product, no module owns it)")));
        for (i, s) in t.keep.iter().enumerate() {
            if out[i].is_some() {
                continue;
            }
            out[i] = if let Some(why) = &all {
                Some(why.clone())
            } else if let Some(m) = owners.iter().find(|m| s.modules.iter().any(|x| x == *m)) {
                Some(format!("{f} (module {m})"))
            } else if closures.get(i).is_some_and(|c| c.contains(f)) {
                Some(format!("{f} (helper)"))
            } else {
                None
            };
        }
    }
    out
}

/// What one suite run reads besides its own files: the build (image, symbols, map), the stock xbe and the host
/// toolchain line (`toolchain()`).
#[derive(Debug, Clone, Copy)]
pub struct Inputs<'a> {
    pub xbe: &'a [u8],
    pub syms: &'a [u8],
    pub map: &'a [u8],
    pub stock: &'a [u8],
    pub toolchain: &'a str,
}

/// The map without its NASM header lines `Source file:` / `Output file:`, which name the build's random temporary
/// directory; every other line (labels, `_SLOT0` equates the suites load as symbols) stays.
#[must_use]
pub fn map_body(map: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(map.len());
    for line in map.split_inclusive(|b| *b == b'\n') {
        if !(line.starts_with(b"Source file:") || line.starts_with(b"Output file:")) {
            out.extend_from_slice(line);
        }
    }
    out
}

/// The product fingerprint of one suite run: sha256 over the suite and flavour, the image, its symbols and its map
/// with every occurrence of the build tag masked (`builds::mask`, as the byte comparison does; the map without its
/// temporary-path header, `map_body`), the stock xbe, the toolchain line and each closure file (path and bytes).
#[must_use]
pub fn fingerprint(suite: &str, flavour: &str, tag: &str, inp: &Inputs, files: &[(String, Vec<u8>)]) -> String {
    let mut h = Sha256::new();
    let mut part = |b: &[u8]| {
        h.update((b.len() as u64).to_le_bytes());
        h.update(b);
    };
    part(b"gate-emu-v2");
    part(suite.as_bytes());
    part(flavour.as_bytes());
    part(&builds::mask(inp.xbe, &[tag.as_bytes()]));
    part(&builds::mask(inp.syms, &[tag.as_bytes()]));
    part(&builds::mask(&map_body(inp.map), &[tag.as_bytes()]));
    part(inp.stock);
    part(inp.toolchain.as_bytes());
    for (p, b) in files {
        part(p.as_bytes());
        part(b);
    }
    h.finalize().iter().take(16).fold(String::new(), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// The result cache: one `<key>.pass` file per passed run (failures always rerun).
#[derive(Debug, Clone)]
pub struct Cache {
    pub dir: PathBuf,
}

impl Cache {
    fn entry(&self, key: &str) -> PathBuf {
        self.dir.join(format!("{key}.pass"))
    }
    /// The stored note of a passed run with this fingerprint.
    #[must_use]
    pub fn hit(&self, key: &str) -> Option<String> {
        fs::read_to_string(self.entry(key)).ok()
    }
    /// Records a passed run (written aside, then renamed, so a killed run leaves no entry).
    ///
    /// # Errors
    /// The cache directory cannot be written.
    pub fn store(&self, key: &str, note: &str) -> Result<(), String> {
        fs::create_dir_all(&self.dir).map_err(|e| format!("{}: {e}", self.dir.display()))?;
        let tmp = self.dir.join(format!("{key}.{}.part", std::process::id()));
        fs::write(&tmp, note).and_then(|()| fs::rename(&tmp, self.entry(key))).map_err(|e| format!("{}: {e}", self.dir.display()))
    }
}

static VERDICT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^(ALL OK|FAILED\b.*|FAILURES|SOME CHECKS FAILED)\s*$").expect("verdict"));
static CHECK_FAIL: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\s+\S.*\s(FAIL)(\s.*)?$").expect("check"));

/// The `allok` verdict of `tests/run_all.py`: exit 0, no check line printing FAIL, at least one verdict line and every one
/// `ALL OK`. Ok(()) or the reason it failed.
///
/// # Errors
/// The reason the output is not a pass.
pub fn judge(code: Option<i32>, out: &str) -> Result<(), String> {
    match code {
        Some(0) => {}
        Some(c) => return Err(format!("exit {c}")),
        None => return Err("killed by a signal".into()),
    }
    if let Some(l) = out.lines().find(|l| CHECK_FAIL.is_match(l)) {
        return Err(format!("check FAIL: {}", l.trim().chars().take(60).collect::<String>()));
    }
    let v: Vec<&str> = out.lines().map(str::trim).filter(|l| VERDICT.is_match(l)).collect();
    if v.is_empty() {
        return Err("no ALL OK line".into());
    }
    if let Some(x) = v.iter().find(|x| **x != "ALL OK") {
        return Err((*x).to_owned());
    }
    Ok(())
}

/// `gate emu-list [--root DIR]`: the table as the gate reads it, each KEEP suite with the helper files it derives.
pub fn list_cmd(root: &Path) -> ExitCode {
    let (t, _) = match load(root) {
        Ok(x) => x,
        Err(e) => {
            eprintln!("gate emu-list: {e}");
            return ExitCode::FAILURE;
        }
    };
    let mut ok = true;
    for s in &t.keep {
        println!("KEEP {} on {} (modules {}): {}", s.name, s.flavours.join(", "), s.modules.join(", "), s.why);
        match closure(root, &s.file()) {
            Ok(c) => c.iter().for_each(|f| println!("  {f}")),
            Err(e) => {
                ok = false;
                println!("  FAIL {e}");
            }
        }
    }
    for (n, why) in &t.strip {
        println!("STRIP {n}: {why}");
    }
    if ok { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}

/// The arguments of `gate emu-run`.
#[derive(Debug, Default)]
struct RunArgs {
    tree: PathBuf,
    suite: String,
    flavour: String,
    xbe: PathBuf,
    map: PathBuf,
    cache: PathBuf,
    out: PathBuf,
}

fn run_args(args: &[String]) -> Result<RunArgs, String> {
    let mut r = RunArgs::default();
    let mut it = args.iter();
    while let Some(a) = it.next() {
        let v = it.next().ok_or_else(|| format!("{a} needs a value"))?;
        match a.as_str() {
            "--tree" => r.tree = v.into(),
            "--suite" => r.suite.clone_from(v),
            "--flavour" => r.flavour.clone_from(v),
            "--xbe" => r.xbe = v.into(),
            "--map" => r.map = v.into(),
            "--cache" => r.cache = v.into(),
            "--out" => r.out = v.into(),
            _ => return Err(format!("unknown argument {a}")),
        }
    }
    if r.suite.is_empty() || r.flavour.is_empty() || [&r.tree, &r.xbe, &r.map, &r.cache, &r.out].iter().any(|p| p.as_os_str().is_empty()) {
        return Err("needs --tree --suite --flavour --xbe --map --cache --out".into());
    }
    Ok(r)
}

fn read(p: &Path) -> Result<Vec<u8>, String> {
    fs::read(p).map_err(|e| format!("{}: {e}", p.display()))
}

/// stdout of a command, or `none` when it cannot run.
fn probe(dir: &Path, argv: &[&str]) -> String {
    Command::new(argv[0])
        .args(&argv[1..])
        .current_dir(dir)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map_or_else(|| "none".to_owned(), |o| String::from_utf8_lossy(&o.stdout).trim().to_owned())
}

/// The host side a suite result depends on: the Python version, the unicorn and capstone packages (name, version,
/// location from `pip show`), the C compiler `uc_native` picks (`$CC`, cc, gcc: its first `--version` line) and the
/// `EMU_NATIVE` / `CC` settings. One line per item.
fn toolchain(tree: &Path) -> String {
    let py = probe(tree, &["python3", "--version"]);
    let pkgs: Vec<String> = probe(tree, &["python3", "-m", "pip", "show", "unicorn", "capstone"])
        .lines()
        .filter(|l| l.starts_with("Name:") || l.starts_with("Version:") || l.starts_with("Location:"))
        .map(str::to_owned)
        .collect();
    let cc_env = std::env::var("CC").unwrap_or_default();
    let cc = [cc_env.as_str(), "cc", "gcc"]
        .iter()
        .filter(|c| !c.is_empty())
        .map(|c| probe(tree, &[c, "--version"]))
        .find(|v| v != "none")
        .map_or_else(|| "none".to_owned(), |v| v.lines().next().unwrap_or("").to_owned());
    let native = std::env::var("EMU_NATIVE").unwrap_or_else(|_| "1".into());
    format!("{py}\n{}\ncc {cc}\nCC={cc_env}\nEMU_NATIVE={native}\n", pkgs.join("\n"))
}

/// The fingerprint of a run: reads the image, its symbols and map, the stock xbe, the toolchain and the closure.
fn run_key(r: &RunArgs, tag: &str) -> Result<String, String> {
    let file = suite_file(&r.suite);
    let files: Vec<(String, Vec<u8>)> =
        closure(&r.tree, &file)?.into_iter().map(|p| read(&r.tree.join(&p)).map(|b| (p, b))).collect::<Result<_, _>>()?;
    let (xbe, syms, map, stock) = (read(&r.xbe)?, read(&r.map.with_extension("syms"))?, read(&r.map)?, read(&r.tree.join(STOCK))?);
    let tc = toolchain(&r.tree);
    Ok(fingerprint(&r.suite, &r.flavour, tag, &Inputs { xbe: &xbe, syms: &syms, map: &map, stock: &stock, toolchain: &tc }, &files))
}

/// `gate emu-run`: one KEEP suite on one build, through the cache. Prints the suite's output and, last, the verdict.
pub fn run_cmd(args: &[String]) -> ExitCode {
    let fail = |e: &str| {
        println!("emu-run: FAIL {e}");
        ExitCode::FAILURE
    };
    let r = match run_args(args) {
        Ok(r) => r,
        Err(e) => return fail(&e),
    };
    let Some(tag) = builds::tag(&r.flavour) else { return fail(&format!("flavour {} is not one the gate builds", r.flavour)) };
    let key = match run_key(&r, tag) {
        Ok(k) => k,
        Err(e) => return fail(&e),
    };
    let cache = Cache { dir: r.cache.clone() };
    if let Some(note) = cache.hit(&key) {
        println!("cached PASS, fingerprint {key} ({})", note.trim());
        return ExitCode::SUCCESS;
    }
    let _ = fs::create_dir_all(&r.out);
    let t0 = Instant::now();
    let file = suite_file(&r.suite);
    println!("$ python3 {file} {} {}   (fingerprint {key})", r.xbe.display(), r.map.display());
    let out = Command::new("python3")
        .arg(&file)
        .arg(&r.xbe)
        .arg(&r.map)
        .current_dir(&r.tree)
        .env("EMU_OUT", &r.out)
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stderr(Stdio::inherit())
        .output();
    let out = match out {
        Ok(o) => o,
        Err(e) => return fail(&format!("cannot start python3: {e}")),
    };
    let text = String::from_utf8_lossy(&out.stdout);
    let _ = std::io::stdout().write_all(text.as_bytes());
    match judge(out.status.code(), &text) {
        Ok(()) => {
            let note = format!("{} {} passed in {:.1} s", r.suite, r.flavour, t0.elapsed().as_secs_f64());
            if let Err(e) = cache.store(&key, &note) {
                println!("note: result not cached: {e}");
            }
            println!("PASS, fingerprint {key} (not cached before)");
            ExitCode::SUCCESS
        }
        Err(why) => fail(&why),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const T: &str = r#"
[keep.hang]
modules = ["crash", "build"]
flavours = ["telem", "ptagent"]
why = "boot loop"
est = 15

[keep.pbc]
modules = ["gpu"]
flavours = ["release"]
why = "GPU hang"

[strip]
gpu = "visual"
"#;

    fn modules() -> Vec<(String, Vec<String>)> {
        vec![
            ("crash".into(), vec!["src/dev/hang.c".into()]),
            ("gpu".into(), vec!["src/gpu_*.c".into(), "src/occ_pbj.c".into()]),
            ("build".into(), vec!["src/halo720.asm".into()]),
            ("tooling".into(), vec!["tools/*".into()]),
        ]
    }

    fn names(v: &[&str]) -> BTreeSet<String> {
        v.iter().map(|s| (*s).to_owned()).collect()
    }

    fn sel(changed: &[&str], closures: &[BTreeSet<String>]) -> Vec<Option<String>> {
        let t = parse(T).unwrap();
        let changed: Vec<String> = changed.iter().map(|s| (*s).to_owned()).collect();
        let product = |f: &str| (f.starts_with("src/") && f != "src/README.md") || f == "tools/build.py";
        let pipeline = |f: &str| f == "tools/build.py";
        select(&t, &modules(), closures, &changed, &product, &pipeline)
    }

    #[test]
    fn parse_and_validate() {
        let t = parse(T).unwrap();
        assert_eq!(t.keep.len(), 2);
        assert_eq!((t.keep[0].name.as_str(), t.keep[0].est, t.keep[1].est), ("hang", 15, 10));
        assert_eq!(validate(&t, &names(&["hang", "pbc", "gpu"]), &modules()), Vec::<String>::new());
        // an unclassified suite, a stale name, an unknown module and flavour all fail
        let bad = validate(&t, &names(&["hang", "pbc", "gpu", "new"]), &modules());
        assert!(bad.iter().any(|b| b.contains("emu_new.py is not classified")), "{bad:?}");
        let bad = validate(&t, &names(&["hang", "gpu"]), &modules());
        assert!(bad.iter().any(|b| b.contains("emu_pbc.py does not exist")), "{bad:?}");
        let t2 = parse(&T.replace("\"gpu\"]", "\"nosuch\"]").replace("[\"release\"]", "[\"study\"]")).unwrap();
        let bad = validate(&t2, &names(&["hang", "pbc", "gpu"]), &modules());
        assert!(bad.iter().any(|b| b.contains("module nosuch")) && bad.iter().any(|b| b.contains("flavour study")), "{bad:?}");
        // malformed tables
        assert!(parse("[keep.x]\nmodules = []\nflavours = [\"telem\"]\nwhy = \"w\"\n").is_err());
        assert!(parse("[keep.x]\nmodules = [\"gpu\"]\nflavours = [\"telem\"]\n").unwrap_err().contains("needs why"));
        assert!(parse("[keep.x]\nmodules = [\"gpu\"]\nflavours = [\"telem\"]\nwhy = \"w\"\nbogus = 1\n").is_err());
        assert!(parse("[strip]\nx = \"\"\n").is_err());
        assert!(
            parse("[keep.x]\nmodules = [\"gpu\"]\nflavours = [\"telem\"]\nwhy = \"w\"\n[strip]\nx = \"r\"\n").unwrap_err().contains("both")
        );
        assert!(parse("[other]\n").is_err());
    }

    #[test]
    fn a_module_change_runs_exactly_its_suites() {
        let none = [BTreeSet::new(), BTreeSet::new()];
        let s = sel(&["src/dev/hang.c"], &none);
        assert!(s[0].as_deref().is_some_and(|w| w.contains("module crash")) && s[1].is_none(), "{s:?}");
        let s = sel(&["src/gpu_rs.c"], &none);
        assert!(s[0].is_none() && s[1].as_deref().is_some_and(|w| w.contains("module gpu")), "{s:?}");
        let s = sel(&["src/halo720.asm", "docs/x.md"], &none);
        assert!(s[0].is_some() && s[1].is_none(), "{s:?}");
    }

    #[test]
    fn docs_tests_and_tools_run_none() {
        let none = [BTreeSet::new(), BTreeSet::new()];
        assert_eq!(sel(&["docs/PROCESS.md", "README.md", "tests/emu_gpu.py", "tools/hw.py", "src/README.md"], &none), [None, None]);
        assert_eq!(sel(&[], &none), [None, None]);
    }

    #[test]
    fn helpers_the_table_the_pipeline_and_unowned_product_run_suites() {
        let c = [names(&["tests/emu_hang.py", "tests/emu_res.py", "tools/crashlog.py"]), names(&["tests/emu_pbc.py"])];
        let s = sel(&["tools/crashlog.py"], &c);
        assert!(s[0].as_deref().is_some_and(|w| w.contains("helper")) && s[1].is_none(), "{s:?}");
        let s = sel(&["tests/emu_pbc.py"], &c);
        assert!(s[0].is_none() && s[1].is_some(), "{s:?}");
        for f in [TABLE, MODULES, "tools/build.py", "src/new_file.c"] {
            let s = sel(&[f], &c);
            assert!(s.iter().all(Option::is_some), "{f}: {s:?}");
        }
    }

    #[test]
    fn fingerprint_hits_on_equal_product_and_misses_on_change() {
        let map: &[u8] =
            b"\n- NASM Map file -\nSource file:  /tmp/h720-aa/wrap.asm\nOutput file:  /tmp/h720-aa/cave.bin\n3CC8C0 3CC8C0 hg_tick\n";
        let files = vec![("tests/emu_hang.py".to_owned(), b"print('ALL OK')".to_vec())];
        let inp = Inputs { xbe: b"AAAAgate-telBB", syms: b"s", map, stock: b"stock", toolchain: "Python 3.12.3\nunicorn 2.1.4" };
        let k = |i: &Inputs, files: &[(String, Vec<u8>)]| fingerprint("hang", "telem", "gate-tel", i, files);
        let base = k(&inp, &files);
        assert_eq!(base.len(), 32);
        assert_eq!(base, k(&inp, &files));
        assert_ne!(base, k(&Inputs { xbe: b"AAAAgate-telBC", ..inp }, &files));
        assert_ne!(base, k(&Inputs { syms: b"t", ..inp }, &files));
        assert_ne!(base, k(&Inputs { stock: b"stock2", ..inp }, &files));
        assert_ne!(base, k(&Inputs { toolchain: "Python 3.12.3\nunicorn 2.1.5", ..inp }, &files), "a unicorn upgrade is a miss");
        assert_ne!(base, k(&inp, &[("tests/emu_hang.py".to_owned(), b"print('x')".to_vec())]));
        assert_ne!(base, fingerprint("hang", "ptagent", "gate-tel", &inp, &files));
        // the map: a moved label or a new _SLOT0 equate is a miss; only the temporary-path header is not product
        let moved =
            b"\n- NASM Map file -\nSource file:  /tmp/h720-aa/wrap.asm\nOutput file:  /tmp/h720-aa/cave.bin\n3CC8C4 3CC8C4 hg_tick\n";
        assert_ne!(base, k(&Inputs { map: moved, ..inp }, &files), "a map-only change is a miss");
        let slot = b"\n- NASM Map file -\nSource file:  /tmp/h720-aa/wrap.asm\nOutput file:  /tmp/h720-aa/cave.bin\n3CC8C0 3CC8C0 hg_tick\n732 T0D_SLOT0\n";
        assert_ne!(base, k(&Inputs { map: slot, ..inp }, &files));
        let other_tmp =
            b"\n- NASM Map file -\nSource file:  /tmp/h720-zz/wrap.asm\nOutput file:  /tmp/h720-zz/cave.bin\n3CC8C0 3CC8C0 hg_tick\n";
        assert_eq!(base, k(&Inputs { map: other_tmp, ..inp }, &files), "a header-path-only change is a hit");
        // the tag bytes are masked: an image that differs only where the tag sits is the same product
        assert_eq!(base, k(&Inputs { xbe: b"AAAA\0\0\0\0\0\0\0\0BB", ..inp }, &files));

        let dir = std::env::temp_dir().join(format!("gate-emu-cache-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let cache = Cache { dir: dir.clone() };
        assert_eq!(cache.hit(&base), None);
        cache.store(&base, "hang telem passed").unwrap();
        assert_eq!(cache.hit(&base).as_deref(), Some("hang telem passed"));
        assert_eq!(cache.hit(&k(&Inputs { map: moved, ..inp }, &files)), None);
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn verdicts() {
        assert_eq!(judge(Some(0), "  a   ok\nALL OK\n"), Ok(()));
        assert!(judge(Some(1), "ALL OK\n").unwrap_err().contains("exit 1"));
        assert!(judge(None, "ALL OK\n").is_err());
        assert!(judge(Some(0), "  a check   FAIL 3 != 4\nALL OK\n").unwrap_err().contains("check FAIL"));
        assert!(judge(Some(0), "nothing\n").unwrap_err().contains("no ALL OK"));
        assert_eq!(judge(Some(0), "ALL OK\nFAILED 2 checks\n"), Err("FAILED 2 checks".into()));
    }

    struct Tree(PathBuf);
    impl Tree {
        fn new(tag: &str) -> Self {
            let d = std::env::temp_dir().join(format!("gate-emu-{tag}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&d);
            fs::create_dir_all(&d).unwrap();
            Tree(d)
        }
        fn write(&self, p: &str, s: &str) {
            let f = self.0.join(p);
            fs::create_dir_all(f.parent().unwrap()).unwrap();
            fs::write(f, s).unwrap();
        }
    }
    impl Drop for Tree {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn closure_follows_the_harness_and_fails_closed() {
        let t = Tree::new("closure");
        t.write("tests/emu_a.py", "import sys, os\nsrc = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read()\nexec(src)\nfrom fatx_sim import Fatx\nimport numpy\n");
        t.write("tests/emu_res.py", "import uc_native\nfrom xbe_info import parse\nimport json\nopen('tests/fixtures/f.json')\n");
        t.write("tests/uc_native.py", "import ctypes\n");
        t.write("tests/fatx_sim.py", "import struct\n");
        t.write("tests/fixtures/f.json", "{}");
        t.write("tools/xbe_info.py", "import struct\n");
        t.write("tools/measure/m.py", "x = 1\n");
        let got = closure(&t.0, "tests/emu_a.py").unwrap();
        let want = names(&[
            "tests/emu_a.py",
            "tests/emu_res.py",
            "tests/uc_native.py",
            "tests/fatx_sim.py",
            "tests/fixtures/f.json",
            "tools/xbe_info.py",
        ]);
        assert_eq!(got, want);
        // a directory named by sys.path.insert is searched
        t.write("tests/emu_b.py", "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools', 'measure')); import m\n");
        assert!(closure(&t.0, "tests/emu_b.py").unwrap().contains("tools/measure/m.py"));
        // fail closed: a missing suite or helper, a .py literal that names nothing, dynamic loads
        assert!(closure(&t.0, "tests/emu_missing.py").is_err());
        t.write("tests/emu_c.py", "exec(open('emu_gone.py').read())\n");
        assert!(closure(&t.0, "tests/emu_c.py").unwrap_err().contains("emu_gone.py"));
        t.write("tests/emu_d.py", "exec(compile(src, 'x', 'exec'))\n");
        assert!(closure(&t.0, "tests/emu_d.py").unwrap_err().contains("exec("));
        t.write("tests/emu_e.py", "import importlib\nm = importlib.import_module(name)\n");
        assert!(closure(&t.0, "tests/emu_e.py").unwrap_err().contains("computed name"));
        t.write("tests/emu_f.py", "m = __import__('x')\n");
        assert!(closure(&t.0, "tests/emu_f.py").is_err());
        t.write("tests/emu_g.py", "import importlib\nhw = importlib.import_module('fatx_sim')\n");
        assert!(closure(&t.0, "tests/emu_g.py").unwrap().contains("tests/fatx_sim.py"));
    }

    #[test]
    fn closure_resolves_joins_and_packages_and_refuses_opaque_loaders() {
        let t = Tree::new("closure2");
        t.write("tests/fatx_sim.py", "import struct\n");
        t.write("tools/hw.py", "x = 1\n");
        t.write("tools/measure/t0d_read.py", "x = 1\n");
        t.write("tools/re/names.tsv", "a\tb\n");
        t.write("tools/pkg/__init__.py", "");
        t.write("tools/pkg/sub.py", "x = 1\n");
        t.write("tests/sibling.py", "x = 1\n");
        let ok = |name: &str, body: &str| {
            t.write(&format!("tests/{name}.py"), body);
            closure(&t.0, &format!("tests/{name}.py"))
        };
        // os.path.join with literal pieces, relative to the file and to the root; Path / 'a' / 'b'
        let c = ok("emu_j1", "src = open(os.path.join(os.path.dirname(__file__), '..', 'tools', 'hw.py')).read()\nexec(src)\n").unwrap();
        assert!(c.contains("tools/hw.py"), "{c:?}");
        let c = ok("emu_j2", "exec(compile(open(os.path.join(ROOT, 'tools', 'measure', 't0d_read.py')).read(), 'x', 'exec'))\n").unwrap();
        assert!(c.contains("tools/measure/t0d_read.py"), "{c:?}");
        let c = ok("emu_j3", "p = Path(__file__).resolve().parents[1] / 'tools' / 're' / 'names.tsv'\n").unwrap();
        assert!(c.contains("tools/re/names.tsv"), "{c:?}");
        // a joined .py that names no file, and exec / compile of something the scan cannot name, fail
        assert!(ok("emu_j4", "exec(open(os.path.join(HERE, 'tools', 'gone.py')).read())\n").unwrap_err().contains("tools/gone.py"));
        assert!(ok("emu_j5", "exec(open(os.path.join(HERE, name)).read())\n").unwrap_err().contains("exec("));
        assert!(ok("emu_j6", "code = compile(text, fn, 'exec')\n").unwrap_err().contains("compile("));
        // re.compile is not code loading
        assert!(ok("emu_j7", "import re\nR = re.compile(r'x')\n").is_ok());
        // package imports: from tools import x, from pkg import sub, relative imports
        let c = ok("emu_p1", "sys.path.insert(0, ROOT)\nfrom tools import hw\nfrom pkg import sub\nfrom . import sibling\n").unwrap();
        for f in ["tools/hw.py", "tools/pkg/__init__.py", "tools/pkg/sub.py", "tests/sibling.py"] {
            assert!(c.contains(f), "{f}: {c:?}");
        }
        let c = ok("emu_p2", "from tools import (hw,\n    xbe_gone)\n").unwrap();
        assert!(c.contains("tools/hw.py"), "{c:?}");
        // loaders the scan cannot follow fail closed, whatever their argument
        for body in [
            "import importlib.util\ns = importlib.util.spec_from_file_location('m', 'tests/fatx_sim.py')\n",
            "from importlib.machinery import SourceFileLoader\nm = SourceFileLoader('m', p).load_module()\n",
            "import imp\nm = imp.load_source('m', 'tests/fatx_sim.py')\n",
            "m = importlib.import_module('x' + n)\n",
            "m = __import__(name)\n",
            "import runpy\nrunpy.run_path(p)\n",
        ] {
            assert!(ok("emu_o", body).is_err(), "{body}");
        }
    }

    #[test]
    fn emu_run_caches_a_pass_and_reruns_a_changed_product() {
        let t = Tree::new("run");
        let counter = t.0.join("runs");
        t.write(
            "tests/emu_ok.py",
            &format!("import sys\nopen({:?}, 'a').write('x')\nprint('  check   ok')\nprint('ALL OK')\n", counter.display().to_string()),
        );
        t.write("base/defaultHaloCE.xbe", "stock");
        t.write("b/telem.xbe", "image gate-tel 1");
        t.write("b/telem.syms", "SYM equ 1\n");
        t.write("b/telem.map", "- NASM Map file -\nSource file:  /tmp/h720-a/wrap.asm\n3CC8C0 3CC8C0 hg_tick\n");
        let cache = t.0.join("cache").display().to_string();
        let args = |xbe: &str| -> Vec<String> {
            [
                "--tree",
                &t.0.display().to_string(),
                "--suite",
                "ok",
                "--flavour",
                "telem",
                "--xbe",
                &t.0.join(xbe).display().to_string(),
                "--map",
                &t.0.join("b/telem.map").display().to_string(),
                "--cache",
                &cache,
                "--out",
                &t.0.join("out").display().to_string(),
            ]
            .iter()
            .map(|s| (*s).to_owned())
            .collect()
        };
        let runs = || fs::read_to_string(&counter).map_or(0, |s| s.len());
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::SUCCESS);
        assert_eq!(runs(), 1);
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::SUCCESS);
        assert_eq!(runs(), 1, "an equal fingerprint is a cache hit");
        t.write("b/telem.map", "- NASM Map file -\nSource file:  /tmp/h720-b/wrap.asm\n3CC8C0 3CC8C0 hg_tick\n");
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::SUCCESS);
        assert_eq!(runs(), 1, "the map header (a temporary path) is not product");
        t.write("b/telem.map", "- NASM Map file -\nSource file:  /tmp/h720-b/wrap.asm\n3CC8C4 3CC8C4 hg_tick\n");
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::SUCCESS);
        assert_eq!(runs(), 2, "a map-only change (a moved label) is a miss");
        t.write("b/telem.xbe", "image gate-tel 2");
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::SUCCESS);
        assert_eq!(runs(), 3, "a changed image is a miss");
        // fail closed: no symbols beside the map, a missing image, an unknown flavour, a failing suite is never cached
        fs::remove_file(t.0.join("b/telem.syms")).unwrap();
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::FAILURE);
        t.write("b/telem.syms", "SYM equ 1\n");
        assert_eq!(run_cmd(&args("b/none.xbe")), ExitCode::FAILURE);
        let mut a = args("b/telem.xbe");
        a[5] = "study".into();
        assert_eq!(run_cmd(&a), ExitCode::FAILURE);
        t.write("tests/emu_ok.py", &format!("open({:?}, 'a').write('x')\nprint('FAILED 1')\n", counter.display().to_string()));
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::FAILURE);
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::FAILURE);
        assert_eq!(runs(), 5, "a failure reruns");
    }
}
