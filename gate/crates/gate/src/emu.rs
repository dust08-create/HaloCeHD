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

/// A Python file by its extension (any case).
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

/// One STRIP suite: the modules whose change it is run for (`tests/run_all.py --touched`, D-proc-112) and why the
/// gate does not run it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Strip {
    pub modules: Vec<String>,
    pub why: String,
}

/// `gate/emu_suites.toml`: `[keep.NAME]` (modules, flavours, why, est) and `[strip.NAME]` (modules, why).
#[derive(Debug, Clone, Default)]
pub struct Table {
    pub keep: Vec<Suite>,
    pub strip: BTreeMap<String, Strip>,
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
    let str_list = |name: &str, entry: &toml::Table, key: &str| -> Result<Vec<String>, String> {
        let arr = entry.get(key).and_then(toml::Value::as_array).ok_or_else(|| format!("{TABLE}: {name} needs {key} = [...]"))?;
        let items: Vec<String> = arr.iter().filter_map(|x| x.as_str().map(str::to_owned)).collect();
        if items.is_empty() || items.len() != arr.len() {
            return Err(format!("{TABLE}: {name}.{key} must be a non-empty list of strings"));
        }
        Ok(items)
    };
    if let Some(strip) = doc.get("strip") {
        let strip = strip.as_table().ok_or_else(|| format!("{TABLE}: [strip] is not a table"))?;
        for (name, entry) in strip {
            let entry = entry
                .as_table()
                .ok_or_else(|| format!("{TABLE}: strip.{name} is not a table (write [strip.{name}] with modules = [...] and why = \"...\")"))?;
            if let Some(key) = entry.keys().find(|k| !["modules", "why"].contains(&k.as_str())) {
                return Err(format!("{TABLE}: strip.{name}: unknown key {key}"));
            }
            let why = entry.get("why").and_then(toml::Value::as_str).filter(|w| !w.trim().is_empty());
            let why = why.ok_or_else(|| format!("{TABLE}: strip.{name} needs a reason (why = \"...\")"))?;
            let modules = str_list(&format!("strip.{name}"), entry, "modules")?;
            table.strip.insert(name.clone(), Strip { modules, why: why.to_owned() });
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
            bad.push(format!("{} is not classified in {TABLE} (add it under [keep.{s}] or [strip.{s}])", suite_file(s)));
        }
    }
    for name in t.keep.iter().map(|k| &k.name).chain(t.strip.keys()) {
        if !on_disk.contains(name) {
            bad.push(format!("{TABLE} names {name}, but {} does not exist", suite_file(name)));
        }
    }
    for (name, st) in &t.strip {
        for m in &st.modules {
            if !modules.iter().any(|(n, _)| n == m) {
                bad.push(format!("strip.{name}: module {m} is not in {MODULES}"));
            }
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
                let known: Vec<&str> = builds::BUILT.iter().map(|(f, ..)| *f).collect();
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
    let mut bad = validate(&t, &on_disk(tree)?, &modules);
    bad.extend(loads_stale(tree, LOAD_SITES));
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
/// Every exec / compile / eval word, quoted, an attribute or a name.
static EXEC_WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b(?:exec|compile|eval)\b").expect("exec word"));
/// Loaders the scan cannot follow: any mention fails closed (`__import__` spelled any way, `getattr(builtins,
/// '__import__')` included).
const OPAQUE: [&str; 11] = [
    "__import__",
    "runpy",
    "spec_from_file_location",
    "SourceFileLoader",
    "load_source",
    "module_from_spec",
    "exec_module",
    "load_module",
    "InteractiveInterpreter",
    "InteractiveConsole",
    "pythonapi",
];

/// The text inside the parentheses that open at `open` (the byte after `(`), balanced, brackets inside quoted
/// strings not counted; None when unbalanced.
fn call_args(text: &str, open: usize) -> Option<&str> {
    let mut depth = 1usize;
    let mut quote: Option<char> = None;
    let mut esc = false;
    for (i, ch) in text[open..].char_indices() {
        if let Some(q) = quote {
            match ch {
                _ if esc => esc = false,
                '\\' => esc = true,
                '\n' => return None,
                _ if ch == q => quote = None,
                _ => {}
            }
            continue;
        }
        match ch {
            '\'' | '"' => quote = Some(ch),
            '(' | '[' | '{' => depth += 1,
            ')' | ']' | '}' => {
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

/// The top-level comma-separated arguments of a call's argument text (commas inside brackets or strings kept).
fn split_args(args: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let (mut depth, mut start) = (0i32, 0usize);
    let mut quote: Option<char> = None;
    let mut esc = false;
    for (i, ch) in args.char_indices() {
        if let Some(q) = quote {
            match ch {
                _ if esc => esc = false,
                '\\' => esc = true,
                _ if ch == q => quote = None,
                _ => {}
            }
            continue;
        }
        match ch {
            '\'' | '"' => quote = Some(ch),
            '(' | '[' | '{' => depth += 1,
            ')' | ']' | '}' => depth -= 1,
            ',' if depth == 0 => {
                out.push(&args[start..i]);
                start = i + 1;
            }
            _ => {}
        }
    }
    out.push(&args[start..]);
    out
}

static IDENT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[A-Za-z_]\w*$").expect("ident"));

/// The right-hand sides of the plain assignments `NAME = ...` in `text` (one line each), the ones that derive the
/// name from itself (`src = src.replace(...)`) left out; None when the name is never assigned from anything else.
fn assignments<'a>(text: &'a str, name: &str) -> Option<Vec<&'a str>> {
    let lhs = Regex::new(&format!(r"(?m)(?:^|;)[ \t]*{name}[ \t]*=([^=\n][^\n]*)")).ok()?;
    let own = Regex::new(&format!(r"\b{name}\b")).ok()?;
    let rhs: Vec<&str> = lhs.captures_iter(text).filter_map(|c| c.get(1)).map(|g| g.as_str().trim()).filter(|r| !own.is_match(r)).collect();
    (!rhs.is_empty()).then_some(rhs)
}

/// The one literal `.py` path an expression names: a name resolved through its assignments, a literal join or a
/// quoted literal (`with_name('x.py')` included). None when it names none, several, or a computed one.
fn py_path(text: &str, e: &str, depth: u8) -> Option<String> {
    let e = e.trim();
    if depth > 4 {
        return None;
    }
    if IDENT.is_match(e) {
        let found: BTreeSet<Option<String>> = assignments(text, e)?.into_iter().map(|r| py_path(text, r, depth + 1)).collect();
        return if found.len() == 1 { found.into_iter().next().flatten() } else { None };
    }
    let joins: Vec<String> = literal_joins(e).into_iter().filter(|l| is_py(l)).collect();
    let lits: BTreeSet<String> = if joins.is_empty() {
        FILE_LIT.captures_iter(e).map(|c| c[1].to_owned()).filter(|l| is_py(l)).collect()
    } else {
        joins.into_iter().collect()
    };
    if lits.len() == 1 { lits.into_iter().next() } else { None }
}

/// The literal `.py` file whose source an `exec(` / `compile(` first argument is: `open(P).read()...`,
/// `Path(...).with_name('x.py').read_text()...`, `compile(<one of these>, ...)`, or a name assigned one of these
/// (and otherwise only derived from itself). None for anything else.
fn exec_source(text: &str, e: &str, depth: u8) -> Option<String> {
    let e = e.trim();
    if depth > 4 {
        return None;
    }
    if let Some(rest) = e.strip_prefix("compile(") {
        return exec_source(text, split_args(call_args(rest, 0)?)[0], depth + 1);
    }
    if IDENT.is_match(e) {
        let found: BTreeSet<Option<String>> = assignments(text, e)?.into_iter().map(|r| exec_source(text, r, depth + 1)).collect();
        return if found.len() == 1 { found.into_iter().next().flatten() } else { None };
    }
    if let Some(rest) = e.strip_prefix("open(") {
        return py_path(text, split_args(call_args(rest, 0)?)[0], depth + 1);
    }
    if e.starts_with("Path(") {
        return py_path(text, &e[..e.find(".read_text(")?], depth + 1);
    }
    None
}

/// The data paths `X + '/a/b.json'` built with `+` and literal pieces (a computed tail is not listed), each with
/// whether it is the path of an `open(..., 'w')` the file writes.
fn plus_paths(text: &str) -> Vec<(String, bool)> {
    let mut out = Vec::new();
    for c in PLUS.captures_iter(text) {
        let whole = c.get(1).expect("group");
        let after = &text[whole.end()..];
        if after.trim_start().starts_with('+') {
            continue;
        }
        let joined: String = STR_LIT.captures_iter(whole.as_str()).filter_map(|x| x.get(1)).map(|g| g.as_str()).collect();
        if !joined.contains('/') || !DATA_PATH.is_match(joined.trim_start_matches('/')) {
            continue;
        }
        out.push((joined.trim_start_matches('/').to_owned(), WRITE_MODE.is_match(after)));
    }
    out
}
static PLUS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"[\w)\]]\s*((?:\+\s*['"][\w./-]+['"]\s*)+)"#).expect("plus"));
static DATA_PATH: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:[\w.-]+/)*[\w.-]+\.(?:py|json|tsv|txt|csv|c|h|inc|asm|bin|ini)$").expect("data"));
static WRITE_MODE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"^\s*,\s*['"][wax]"#).expect("mode"));

/// The literal path pieces of each `os.path.join(...)` and `Path(...) / 'a' / 'b'` in `text`, joined: only the
/// literal arguments, in order (the base expression, `__file__` or a root variable, is not literal). A join with a
/// computed last argument is not listed.
fn literal_joins(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for m in JOIN.find_iter(text) {
        let Some(args) = call_args(text, m.end()) else { continue };
        let pieces = split_args(args);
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
static IMPORT_MODULE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\bimport_module\b").expect("import_module"));
static IMPORT_MODULE_LIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"\bimport_module\(\s*['"]([\w.]+)['"]\s*\)"#).expect("lit"));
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

/// Fails (with the rest of a `{file}...` message) when `text` loads code the scan cannot follow: an opaque loader,
/// `import_module` other than a call with a literal name, `exec` / `compile` named but not called (`f = exec`), or an
/// `exec(` / `compile(` whose code is not a literal `.py` file `resolve` finds in the tree.
fn followable(
    text: &str,
    resolve: &dyn Fn(&str) -> Option<String>,
    module: &dyn Fn(&str) -> bool,
    path: &str,
    sites: &[Site],
) -> Result<(), String> {
    let line = |at: usize| text[..at].matches('\n').count() + 1;
    if let Some(t) = OPAQUE.iter().find(|t| text.contains(*t)) {
        return Err(format!(" loads code through {t}, which the helper scan cannot follow"));
    }
    if IMPORT_MODULE.find_iter(text).count() != IMPORT_MODULE_LIT.find_iter(text).count() {
        return Err(" uses import_module other than as a call with a literal name, which the helper scan cannot follow".into());
    }
    let refuse = |at: usize, w: &str| {
        Err(format!(":{} uses {w} other than as a call on a literal .py file of the tree, which the helper scan cannot follow", line(at)))
    };
    if let Some((at, _, why)) = dynamic_loads(text, module).into_iter().find(|&(at, kind, _)| !pinned(sites, path, kind, line_at(text, at)))
    {
        return Err(format!(":{} {why}, which the helper scan cannot follow (or a reviewed site in emu.rs LOAD_SITES)", line(at)));
    }
    // calls first: the only quoted use allowed is a validated compile( call's third argument, exactly 'exec',
    // 'eval' or 'single' (its byte span, quotes included)
    let mut modes: Vec<(usize, usize)> = Vec::new();
    let mut quoted = Vec::new();
    for m in EXEC_WORD.find_iter(text) {
        let before = text[..m.start()].chars().next_back();
        let after = text[m.end()..].chars().next();
        if matches!(before, Some('\'' | '"')) && before == after {
            quoted.push(m);
            continue;
        }
        if before == Some('.') {
            // re.compile is a regex, not code; any other attribute (builtins.exec, x.eval) fails closed
            let recv = text[..m.start() - 1].rsplit(|c: char| !(c.is_alphanumeric() || c == '_')).next().unwrap_or("");
            if m.as_str() == "compile" && recv == "re" {
                continue;
            }
            return refuse(m.start(), m.as_str());
        }
        let rest = &text[m.end()..];
        let gap = rest.len() - rest.trim_start_matches([' ', '\t']).len();
        if !rest[gap..].starts_with('(') {
            return refuse(m.start(), m.as_str());
        }
        let open = m.end() + gap + 1;
        let Some(args) = call_args(text, open) else { return refuse(m.start(), m.as_str()) };
        match exec_source(text, split_args(args)[0], 0) {
            Some(lit) if resolve(&lit).is_some() => {}
            Some(lit) => return Err(format!(" names {lit}, which is not a file of the tree")),
            None => return refuse(m.start(), m.as_str()),
        }
        if m.as_str() == "compile"
            && let Some(mode) = split_args(args).get(2)
        {
            let lead = mode.len() - mode.trim_start().len();
            let t = mode.trim();
            if matches!(t, "'exec'" | "\"exec\"" | "'eval'" | "\"eval\"" | "'single'" | "\"single\"") {
                // the argument's offset in text: split_args returns sub-slices of args, a sub-slice of text
                let start = open + (mode.as_ptr() as usize - args.as_ptr() as usize) + lead;
                modes.push((start, start + t.len()));
            }
        }
    }
    for m in quoted {
        if !modes.iter().any(|&(a, b)| a + 1 == m.start() && m.end() + 1 == b) {
            return refuse(m.start(), m.as_str());
        }
    }
    Ok(())
}

/// Ways to reach a loader the word scan cannot see, each failing closed, every site reported (kind, then what):
/// - `mention`: `builtins` / `__builtins__`, `zipimport`, `pickle` / `marshal` / `dill` loads, `Unpickler`; and
///   (048h) the words `ctypes`, `pty`, `multiprocessing` and `os.fork*` (native code, a terminal or a new process
///   the scan cannot follow);
/// - `getattr`: a `getattr(` whose name is not one plain string literal, or a literal naming a loader (`'system'`);
/// - `case`: a loader name built with `.lower()` / `.upper()`;
/// - `spawn`: a process function (`subprocess.*`, `os.system` / `popen` / `exec*` / `spawn*`) named without a call,
///   or called with any argument that is not literal (a string, or a list / tuple of strings), with `sys.executable`,
///   with a program (argv\[0\], or a shell string's first word) not on [`SPAWN_ALLOW`], a shell string holding a shell
///   operator, or with a keyword outside [`SPAWN_KW`];
/// - `module`: a loader module ([`LOADER_MOD`]) imported under another name, a loader name or `*` imported from one
///   (`from os import system`, `from pickle import loads`), one of its dunder attributes, or the module used bare
///   (`m = subprocess`, `sys.modules['os']`);
/// - `import` (048h review, an allowlist): a module imported (`import`, `from ... import`, a literal `import_module`)
///   that is neither on [`IMPORT_ALLOW`] (stdlib modules the suites use, unicorn, capstone) nor a module of the tree
///   (`module`); relative imports are the tree's;
/// - `env` (048h review round 2): `os.environ` used other than as `os.environ.get(`, `putenv`, `unsetenv`;
/// - `spawn` also refuses an argv word [`argv_word`] refuses (a path outside the tree, a code-loading flag).
///
/// Returns (byte offset, kind, what).
fn dynamic_loads(text: &str, module: &dyn Fn(&str) -> bool) -> Vec<(usize, &'static str, String)> {
    let mut out = Vec::new();
    for word in ["builtins", "zipimport", "pickle.load", "marshal.load", "cPickle", "dill.load", "Unpickler", "ProcessPoolExecutor"] {
        out.extend(text.match_indices(word).map(|(at, _)| (at, "mention", format!("mentions {word}"))));
    }
    out.extend(PROCESS_MENTION.find_iter(text).map(|m| {
        let what = m.as_str().split_whitespace().last().unwrap_or("").trim_end_matches(',');
        (m.start(), "mention", format!("mentions {what}"))
    }));
    for m in GETATTR.find_iter(text) {
        let name = call_args(text, m.end()).map(split_args).and_then(|a| a.get(1).map(|s| s.trim().to_owned()));
        match name {
            Some(n) if PLAIN_STR.is_match(&n) => {
                if LOADER_NAME.is_match(&n[1..n.len() - 1]) {
                    out.push((m.start(), "getattr", format!("calls getattr( with the loader name {n}")));
                }
            }
            _ => out.push((m.start(), "getattr", "calls getattr( with a computed name".into())),
        }
    }
    let mut at = 0;
    for l in text.split_inclusive('\n') {
        if (l.contains(".lower()") || l.contains(".upper()")) && CASE_LOADER.is_match(l) {
            out.push((at, "case", "builds a loader name with .lower() / .upper()".into()));
        }
        at += l.len();
    }
    for m in SPAWN.find_iter(text) {
        let rest = &text[m.end()..];
        let gap = rest.len() - rest.trim_start_matches([' ', '\t']).len();
        let shell = SHELL_FN.is_match(m.as_str());
        let why = if rest[gap..].starts_with('(') {
            call_args(text, m.end() + gap + 1).map_or(Some("an unbalanced call".to_owned()), |a| spawn_args(a, shell))
        } else {
            Some("no call (the function is passed around or replaced)".to_owned())
        };
        if let Some(why) = why {
            out.push((m.start(), "spawn", format!("starts a process ({}) with {why}", m.as_str())));
        }
    }
    // the environment: only read through `os.environ.get(`; a write (or any other use: an alias, `update`, `[k] =`,
    // `putenv`) can change what a process loads (`LD_PRELOAD`) or which compiler `CC` names
    for m in ENVIRON.find_iter(text) {
        let read = m.as_str() == "environ" && text[..m.start()].ends_with("os.") && text[m.end()..].starts_with(".get(");
        if !read {
            out.push((m.start(), "env", format!("uses {} other than as os.environ.get( (it can change what a process loads)", m.as_str())));
        }
    }
    out.extend(module_uses(text));
    out.extend(import_uses(text, module));
    out
}

/// The environment's names a closure may only read (`os.environ.get(`).
static ENVIRON: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b(?:environ|environb|putenv|unsetenv)\b").expect("environ"));

/// The `import` hits of [`dynamic_loads`]: every imported module must be on [`IMPORT_ALLOW`] or a module of the tree.
fn import_uses(text: &str, module: &dyn Fn(&str) -> bool) -> Vec<(usize, &'static str, String)> {
    let mut mods: Vec<(usize, String)> = Vec::new();
    for c in IMPORT.captures_iter(text) {
        let g = c.get(1).expect("group");
        mods.extend(g.as_str().split(',').filter_map(|p| p.split_whitespace().next()).map(|m| (g.start(), m.to_owned())));
    }
    for c in FROM.captures_iter(text) {
        let g = c.get(1).expect("group");
        if !g.as_str().starts_with('.') {
            mods.push((g.start(), g.as_str().to_owned()));
        }
    }
    mods.extend(IMPORT_MODULE_LIT.captures_iter(text).map(|c| {
        let g = c.get(1).expect("group");
        (g.start(), g.as_str().to_owned())
    }));
    mods.into_iter()
        .filter(|(_, m)| !IMPORT_ALLOW.contains(&m.split('.').next().unwrap_or("")) && !module(m))
        .map(|(at, m)| {
            (at, "import", format!("imports {m}, which is neither on the import allowlist (emu.rs IMPORT_ALLOW) nor a module of the tree"))
        })
        .collect()
}

/// Why a process call's arguments are not plainly literal, or None: every positional argument is a string literal or a
/// list / tuple of them, no `sys.executable`, the program (the first argument's first item, or a string's first word)
/// is on [`SPAWN_ALLOW`], a string run by a shell (`shell`: `os.system` / `popen`, `getoutput`) holds no shell
/// operator, and keywords only from [`SPAWN_KW`] (so no `shell=`).
fn spawn_args(args: &str, shell: bool) -> Option<String> {
    if PY_WORD.is_match(args) {
        return Some("sys.executable or a literal naming a Python interpreter".into());
    }
    let mut first = true;
    for a in split_args(args).into_iter().map(str::trim).filter(|a| !a.is_empty()) {
        if let Some(c) = KEYWORD.captures(a) {
            if !SPAWN_KW.contains(&&c[1]) {
                return Some("a keyword argument outside the plain ones (executable=, shell=, env= ...)".into());
            }
            continue;
        }
        let items: Vec<&str> = match (a.as_bytes()[0], a.as_bytes()[a.len() - 1]) {
            (b'[', b']') | (b'(', b')') if a.len() >= 2 => {
                split_args(&a[1..a.len() - 1]).into_iter().map(str::trim).filter(|s| !s.is_empty()).collect()
            }
            _ => vec![a],
        };
        if !items.iter().all(|s| PLAIN_STR.is_match(s)) {
            return Some("an argument that is not literal".into());
        }
        if first {
            // the program: an allowlist, by its last path part (a path to an untracked file is no program here either)
            let program = items.first().map_or("", |s| s[1..s.len() - 1].split_whitespace().next().unwrap_or(""));
            if !SPAWN_ALLOW.contains(&program) {
                return Some(format!("the program {program:?}, which is not on the spawn allowlist (emu.rs SPAWN_ALLOW)"));
            }
            if shell && items.iter().any(|s| s.contains(['&', '|', ';', '<', '>', '$', '`', '\n', '(', ')'])) {
                return Some("a shell string holding a shell operator or expansion".into());
            }
            first = false;
        }
        for word in items.iter().flat_map(|s| s[1..s.len() - 1].split_whitespace()) {
            if let Some(why) = argv_word(word) {
                return Some(why);
            }
        }
    }
    None
}

/// Flags of the allowed programs that load or run other code (048h review round 2): gcc's `-wrapper`, `-B`,
/// `-fplugin`, `-specs`, `-iplugindir`, ld's `-plugin`, nasm's `-p` / `-P` pre-include (a prefix match catches
/// `-B/x` and `--plugin=x` too).
const ARGV_FLAGS: [&str; 10] = ["-wrapper", "-B", "-fplugin", "-specs", "--specs", "-iplugindir", "-plugin", "--plugin", "-p", "-P"];

/// Why one argv word of a spawn is refused, or None: a response file (`@file`), a flag on [`ARGV_FLAGS`], or a path
/// (a word with a `/`: the part after an option's `=` / `,`, else after its two-letter prefix, `-Isrc/x`) that is
/// absolute, starts at `~` or climbs out of the tree with `..`. Only tree-relative paths pass; a suite's own temporary
/// files have computed names, which the literal rule refuses unless the site is reviewed ([`LOAD_SITES`]).
fn argv_word(word: &str) -> Option<String> {
    if word.starts_with('@') {
        return Some(format!("the argument {word:?}, a response file of further arguments"));
    }
    if let Some(f) = ARGV_FLAGS.iter().find(|f| word == **f || (f.len() > 2 && word.starts_with(**f))) {
        return Some(format!("the flag {f} ({word:?}), which loads or runs other code"));
    }
    if ["-B", "-p", "-P"].iter().any(|f| word.starts_with(f) && word.len() > 2 && word.contains('/')) {
        return Some(format!("the flag {} ({word:?}), which loads or runs other code", &word[..2]));
    }
    if !word.contains('/') {
        return None;
    }
    let path =
        if word.starts_with('-') { word.rsplit_once(['=', ',']).map_or_else(|| word.get(2..).unwrap_or(""), |(_, p)| p) } else { word };
    let climbs = normal(Path::new(path)).is_none();
    (path.starts_with(['/', '~']) || climbs).then(|| format!("the path {word:?}, which is not tree-relative"))
}

/// The `module` hits of [`dynamic_loads`]: each use of a [`LOADER_MOD`] name must be an attribute (`os.path`, not a
/// dunder) or a plain `import m` / `from m import name` statement; an alias, a loader name or `*` from it, a bare use
/// fails.
fn module_uses(text: &str) -> Vec<(usize, &'static str, String)> {
    let mut out = Vec::new();
    for m in LOADER_MOD.find_iter(text) {
        let (s, e, name) = (m.start(), m.end(), m.as_str());
        if text[..s].ends_with('.') {
            continue; // an attribute of something else (`x.os`)
        }
        if let Some(attr) = text[e..].strip_prefix('.') {
            if attr.starts_with("__") {
                out.push((s, "module", format!("reaches a dunder attribute of {name}")));
            }
            continue;
        }
        let ls = text[..s].rfind(['\n', ';']).map_or(0, |i| i + 1);
        let le = text[e..].find(['\n', ';']).map_or(text.len(), |i| e + i);
        let stmt = text[ls..le].trim();
        let why = if let Some(items) = stmt.strip_prefix("import ") {
            items
                .split(',')
                .map(str::split_whitespace)
                .any(|mut w| w.next() == Some(name) && w.next().is_some())
                .then(|| format!("imports {name} under another name"))
        } else if let Some((from, names)) = stmt.strip_prefix("from ").and_then(|r| r.split_once(" import ")) {
            let from = from.trim();
            if from != name && !from.starts_with(&format!("{name}.")) {
                Some(format!("imports a name {name} from {from}"))
            } else {
                let bad = names
                    .split(',')
                    .filter_map(|n| n.trim_matches(|c: char| c == '(' || c == ')' || c.is_whitespace()).split_whitespace().next())
                    .find(|n| *n == "*" || LOADER_NAME.is_match(n) || (name != "os" && name != "importlib" && !SAFE_FROM.contains(n)));
                bad.map(|n| format!("imports the loader name {n} from {from}"))
            }
        } else {
            Some(format!("uses the module {name} bare (an alias, an argument, a string)"))
        };
        if let Some(why) = why {
            out.push((s, "module", why));
        }
    }
    out
}

/// A dynamic-load site the scan allows after review: (path, kind, the hit's line trimmed, why). Any hit not pinned
/// here fails; an entry that matches no hit fails the emu table (stale). Being Rust, a new entry is reviewed code.
pub type Site = (&'static str, &'static str, &'static str, &'static str);

/// The reviewed sites (048g).
pub const LOAD_SITES: &[Site] = &[
    (
        "tests/emu_d3d_rt.py",
        "getattr",
        "lhfp = [UC_X86_REG_FPCW, UC_X86_REG_FPSW, UC_X86_REG_FPTAG] + [getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_FP%d' % j) for j in range(8)]",
        "unicorn register constants by name; loads no code",
    ),
    (
        "tests/uc_native.py",
        "spawn",
        "try: p = subprocess.run([cc, '-O2', '-shared', '-fPIC', '-o', tmp, src], capture_output=True, text=True)",
        "builds the native helper with the C compiler; runs no Python",
    ),
    (
        "tests/uc_native.py",
        "mention",
        "import ctypes, hashlib, os, shutil, stat, subprocess, sys, tempfile",
        "loads that native helper (built from this file's own C source) and unicorn's C hook API with ctypes; loads no Python (048h)",
    ),
    (
        "tests/uc_native.py",
        "import",
        "import ctypes, hashlib, os, shutil, stat, subprocess, sys, tempfile",
        "the same ctypes import, judged by the import allowlist (ctypes is not on it): the native helper only (048h review)",
    ),
    (
        "tests/uc_wcread.py",
        "mention",
        "import atexit, bisect, ctypes, os, sys",
        "ctypes struct layouts and casts for the C read hook that uc_native builds and loads (reviewed above); loads no Python (#324: emu_ptcrash reaches it through emu_shots)",
    ),
    (
        "tests/uc_wcread.py",
        "import",
        "import atexit, bisect, ctypes, os, sys",
        "the same ctypes import, judged by the import allowlist: struct types and pointer casts only, no library of its own (#324)",
    ),
];

/// The trimmed line of `text` holding byte `at`.
fn line_at(text: &str, at: usize) -> &str {
    let s = text[..at].rfind('\n').map_or(0, |i| i + 1);
    let e = text[at..].find('\n').map_or(text.len(), |i| at + i);
    text[s..e].trim()
}

/// Whether a hit of `kind` on `line` of `path` is a pinned site.
fn pinned(sites: &[Site], path: &str, kind: &str, line: &str) -> bool {
    sites.iter().any(|s| s.0 == path && s.1 == kind && s.2 == line)
}

/// Every site still matches a hit (the list cannot keep a stale allowance).
fn loads_stale(tree: &Path, sites: &[Site]) -> Vec<String> {
    sites
        .iter()
        .filter(|s| {
            !fs::read_to_string(tree.join(s.0)).is_ok_and(|t| {
                let dir = Path::new(s.0).parent().unwrap_or_else(|| Path::new("")).to_path_buf();
                let dirs = [dir, PathBuf::from("tests"), PathBuf::from("tools"), PathBuf::new()];
                let module = |m: &str| tree_module(tree, &dirs, m);
                dynamic_loads(&t, &module).iter().any(|&(at, kind, _)| kind == s.1 && line_at(&t, at) == s.2)
            })
        })
        .map(|s| format!("emu.rs LOAD_SITES: {} {} matches no hit: drop the entry", s.0, s.1))
        .collect()
}
static GETATTR: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\bgetattr\s*\(").expect("getattr"));
static PLAIN_STR: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"^(?:'[^'\\]*'|"[^"\\]*")$"#).expect("plain str"));
static CASE_LOADER: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\b(?:getattr|import|__import__|exec|eval|compile|import_module|loader|globals|locals|vars)\b").expect("case")
});
static SPAWN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"\b(?:subprocess\.(?:run|call|check_call|check_output|Popen|getoutput|getstatusoutput)|os\.(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*|startfile))\b",
    )
    .expect("spawn")
});
/// Names that load code or start a process, as a `getattr` literal or a from-import name.
static LOADER_NAME: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"^(?:exec\w*|eval|compile|__import__|import_module|reload|system|popen|spawn\w*|posix_spawn\w*|startfile|run|call|check_call|check_output|Popen|getoutput|getstatusoutput|load|loads|Unpickler|run_path|run_module|load_module|module_from_spec|spec_from_file_location)$",
    )
    .expect("loader name")
});
/// Modules whose uses [`module_uses`] checks.
static LOADER_MOD: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\b(?:subprocess|os|pickle|cPickle|marshal|dill|shelve|importlib|runpy|zipimport|builtins|__builtin__)\b")
        .expect("loader mod")
});
/// What a non-`os`, non-`importlib` loader module may give by a from-import: subprocess's constants and exceptions.
const SAFE_FROM: [&str; 7] = ["PIPE", "DEVNULL", "STDOUT", "CalledProcessError", "TimeoutExpired", "CompletedProcess", "SubprocessError"];
/// Process-call keywords that cannot change what runs.
const SPAWN_KW: [&str; 14] = [
    "check",
    "cwd",
    "capture_output",
    "text",
    "stdout",
    "stderr",
    "stdin",
    "timeout",
    "input",
    "encoding",
    "errors",
    "universal_newlines",
    "close_fds",
    "bufsize",
];
static KEYWORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^([A-Za-z_]\w*)\s*=[^=]").expect("keyword"));
static PY_WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)python|pypy|jython|sys\.executable").expect("py word"));
/// The programs a suite closure may start (048h review: an allowlist, from the tree: the suites build native helpers
/// with the C compiler; `uc_native`'s `[cc, ...]` is a reviewed site because `cc` is a variable). Matched exactly: a
/// path, an interpreter, a shell, any other command fails. `gate` and `h720-build` are not on it: no suite closure runs
/// them today (048h review round 2), so no subcommand or flag of theirs is allowed.
const SPAWN_ALLOW: [&str; 8] = ["cc", "gcc", "clang", "nasm", "ld", "objcopy", "objdump", "nm"];
/// The modules a suite closure may import besides its own tree's (048h review: an allowlist, from the closures:
/// the standard modules they use plus plain computation ones, unicorn and capstone; `importlib` for a literal
/// `import_module`, whose name is judged by this list too). `ctypes` is not on it (`uc_native`'s import is a
/// reviewed site); `multiprocessing`, `pty`, `concurrent` and the like are not either.
const IMPORT_ALLOW: [&str; 37] = [
    "sys",
    "os",
    "re",
    "struct",
    "random",
    "zlib",
    "json",
    "time",
    "tempfile",
    "math",
    "datetime",
    "hashlib",
    "shutil",
    "stat",
    "subprocess",
    "importlib",
    "collections",
    "itertools",
    "functools",
    "pathlib",
    "io",
    "binascii",
    "array",
    "bisect",
    "heapq",
    "copy",
    "contextlib",
    "dataclasses",
    "enum",
    "typing",
    "textwrap",
    "string",
    "operator",
    "base64",
    "errno",
    "unicorn",
    "capstone",
];
/// The process functions that run their string through a shell.
static SHELL_FN: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:os\.(?:system|popen)|subprocess\.(?:getoutput|getstatusoutput))$").expect("shell fn"));
/// Modules and calls that run native code, a terminal or a new process the scan cannot follow (048h): an import of
/// `ctypes` / `_ctypes`, `pty` or `multiprocessing` (`import a, ctypes`, `from pty import spawn`), any `os.fork*`.
static PROCESS_MENTION: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\bimport[ \t]+[^\n#;]*\b(?:_?ctypes|pty|multiprocessing)\b|\bfrom[ \t]+(?:_?ctypes|pty|multiprocessing)\b|\bos\.fork\w*")
        .expect("process mention")
});

/// The repository files a suite loads, itself included: Python modules it imports that exist in the tree (searched
/// in the importing file's directory, tests/, tools/, the root and the directories its `sys.path.insert` lines name;
/// `from P import x` also tries the module P.x, relative imports search the package), every quoted path literal and
/// every `os.path.join(...)` / `Path / 'a' / 'b'` with literal pieces that names an existing file (the
/// `exec(open(os.path.join(..., 'emu_res.py')))` harness, fixtures), and so on transitively through each Python file
/// found, and every `X + '/a/b.json'` data path. Third-party and standard modules are not in the tree and are not
/// followed.
///
/// # Errors
/// The modules a file imports, as (module path, search dirs): absolute imports search `dirs`, relative ones
/// (`from . import x`) the package.
fn module_refs(text: &str, dir: &Path, dirs: &[PathBuf]) -> Vec<(String, Vec<PathBuf>)> {
    let mut mods: Vec<(String, Vec<PathBuf>)> = Vec::new();
    for c in IMPORT.captures_iter(text) {
        mods.extend(c[1].split(',').filter_map(|p| p.split_whitespace().next()).map(|m| (m.to_owned(), dirs.to_vec())));
    }
    for c in FROM.captures_iter(text) {
        let (pkg, names) = (&c[1], &c[2]);
        let dots = pkg.len() - pkg.trim_start_matches('.').len();
        let search = if dots == 0 {
            dirs.to_vec()
        } else {
            let mut d = dir.to_path_buf();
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
    mods.extend(IMPORT_MODULE_LIT.captures_iter(text).map(|c| (c[1].to_owned(), dirs.to_vec())));
    mods
}

/// A file of the closure cannot be read, a `.py` literal or literal join names no file, a `+` data path is neither a
/// file of the tree nor one the file writes (`open(..., 'w')`), or a file loads code in a way the scan cannot follow:
/// `__import__`, `runpy`, `spec_from_file_location`, `SourceFileLoader`, `load_source`, any `import_module` that is
/// not a call with a literal name, an `exec(` / `compile(` whose code is not a literal `.py` file of the tree.
pub fn closure(tree: &Path, suite: &str) -> Result<BTreeSet<String>, String> {
    closure_with(tree, suite, LOAD_SITES)
}

/// Whether module `m` (dotted) is the tree's: a `.py` file, a package `__init__.py` or a (namespace) package
/// directory under one of `dirs`.
fn tree_module(tree: &Path, dirs: &[PathBuf], m: &str) -> bool {
    let rel: PathBuf = m.split('.').collect();
    dirs.iter().any(|d| {
        [d.join(&rel).with_extension("py"), d.join(&rel).join("__init__.py"), d.join(&rel)]
            .iter()
            .filter_map(|p| normal(p))
            .any(|p| !p.is_empty() && (tree.join(&p).is_file() || tree.join(&p).is_dir()))
    })
}

/// [`closure`] with the given reviewed dynamic-load sites.
fn closure_with(tree: &Path, suite: &str, sites: &[Site]) -> Result<BTreeSet<String>, String> {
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
        for (m, search) in &module_refs(&text, &dir, &dirs) {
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
        let resolve = |lit: &str| {
            let mut cands: Vec<PathBuf> = vec![dir.join(lit), PathBuf::from(lit)];
            if !lit.contains('/') {
                cands.extend(dirs.iter().map(|d| d.join(lit)));
            }
            cands.iter().filter_map(|p| normal(p)).find(|p| tree.join(p).is_file())
        };
        // joins first: the last piece of a join that resolves is not also a bare literal to resolve
        let lits: Vec<String> = literal_joins(&text).into_iter().chain(FILE_LIT.captures_iter(&text).map(|c| c[1].to_owned())).collect();
        let mut joined_last: BTreeSet<String> = BTreeSet::new();
        for lit in &lits {
            if joined_last.contains(lit) {
                continue;
            }
            match resolve(lit) {
                Some(p) => {
                    if let Some((_, last)) = lit.rsplit_once('/') {
                        joined_last.insert(last.to_owned());
                    }
                    todo.push(p);
                }
                None if is_py(lit) => return Err(format!("{suite}: {f} names {lit}, which is not a file of the tree")),
                None => {} // a directory, an output name or a path on the console
            }
        }
        // `X + '/a/b.json'`: resolved, or a file this one writes; anything else fails closed
        let plus = plus_paths(&text);
        let written: BTreeSet<&str> = plus.iter().filter(|(_, w)| *w).map(|(p, _)| p.as_str()).collect();
        for (p, _) in &plus {
            match resolve(p) {
                Some(hit) => todo.push(hit),
                None if written.contains(p.as_str()) => {}
                None => {
                    return Err(format!("{suite}: {f} builds the path {p} with +, which is not a file of the tree nor a file it writes"));
                }
            }
        }
        let module = |m: &str| tree_module(tree, &dirs, m);
        followable(&text, &resolve, &module, &f, sites).map_err(|e| format!("{suite}: {f}{e}"))?;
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

/// The suites of both lists a change touches, for `tests/run_all.py --touched` (D-proc-112): each with the file that selected
/// it (`select`'s reason). A STRIP suite is selected by the same rules as a KEEP one (its own file, a helper it loads, a
/// product file of one of its modules, the build pipeline, an unowned product file) except that editing the table or
/// modules.json selects only KEEP suites: the gate's table check judges those files, and a reworded reason must not
/// cost a full weekly run. A KEEP suite whose helpers cannot be derived is selected whenever anything changed (fail
/// closed, as the gate does); a STRIP suite's helpers then come from `by_name`.
///
/// # Errors
/// The table does not load.
pub fn touched(
    tree: &Path,
    changed: &[String],
    product: &dyn Fn(&str) -> bool,
    pipeline: &dyn Fn(&str) -> bool,
) -> Result<Vec<(String, String)>, String> {
    let (t, modules) = load(tree)?;
    let lenient = by_name(tree);
    Ok(touched_with(&t, &modules, &|s: &Suite| closure(tree, &s.file()), &|s: &Suite| lenient(&s.file()), changed, product, pipeline))
}

/// The `.py` files under tools/ and tests/ (not tests/host), by file stem.
fn py_by_stem(tree: &Path) -> BTreeMap<String, Vec<String>> {
    fn walk(dir: &Path, rel: &str, depth: u8, out: &mut BTreeMap<String, Vec<String>>) {
        let Ok(rd) = fs::read_dir(dir) else { return };
        for e in rd.flatten() {
            let name = e.file_name().to_string_lossy().into_owned();
            let rel = format!("{rel}/{name}");
            if e.path().is_dir() {
                if depth < 3 && !rel.starts_with("tests/host") && name != "target" && name != "fixtures" {
                    walk(&e.path(), &rel, depth + 1, out);
                }
            } else if is_py(&name) {
                out.entry(name.trim_end_matches(".py").trim_end_matches(".PY").to_owned()).or_default().push(rel);
            }
        }
    }
    let mut out = BTreeMap::new();
    for d in ["tools", "tests"] {
        walk(&tree.join(d), d, 0, &mut out);
    }
    out
}

/// A suite's helpers by name, for a STRIP suite whose helpers `closure` cannot follow (a computed `getattr`, a
/// subprocess with a built argument ...): the suite file plus every `.py` of tools/ and tests/ whose file stem occurs as
/// a word in a file already in the set, to a fixpoint. It can miss a file loaded under a computed name, which is why only
/// `touched` (an author's selection aid; the gate does not run STRIP suites) uses it, never a KEEP suite.
fn by_name(tree: &Path) -> impl Fn(&str) -> BTreeSet<String> {
    let stems = py_by_stem(tree);
    let tree = tree.to_path_buf();
    move |suite: &str| {
        let mut seen: BTreeSet<String> = BTreeSet::from([suite.to_owned()]);
        let mut todo = vec![suite.to_owned()];
        while let Some(f) = todo.pop() {
            let text = fs::read_to_string(tree.join(&f)).unwrap_or_default();
            let words: BTreeSet<&str> = text.split(|c: char| !(c.is_alphanumeric() || c == '_')).filter(|w| !w.is_empty()).collect();
            for (stem, paths) in &stems {
                // run_all is the runner, not a helper: its name is in docstrings and is a function of emu_gpu
                if stem != "run_all" && words.contains(stem.as_str()) {
                    for p in paths {
                        if seen.insert(p.clone()) {
                            todo.push(p.clone());
                        }
                    }
                }
            }
        }
        seen
    }
}

/// `touched` over a loaded table, with the closure of a suite given by `closure_of` (the tests give a fixed one).
#[must_use]
pub fn touched_with(
    t: &Table,
    modules: &[(String, Vec<String>)],
    closure_of: &dyn Fn(&Suite) -> Result<BTreeSet<String>, String>,
    lenient_of: &dyn Fn(&Suite) -> BTreeSet<String>,
    changed: &[String],
    product: &dyn Fn(&str) -> bool,
    pipeline: &dyn Fn(&str) -> bool,
) -> Vec<(String, String)> {
    let strip: Vec<Suite> = t
        .strip
        .iter()
        .map(|(n, s)| Suite { name: n.clone(), modules: s.modules.clone(), flavours: Vec::new(), why: s.why.clone(), est: 0 })
        .collect();
    let mut out = Vec::new();
    for (is_keep, list, files) in [(true, t.keep.clone(), changed.to_vec()), (false, strip, changed.iter().filter(|f| *f != TABLE && *f != MODULES).cloned().collect())] {
        let mut closures = Vec::new();
        let mut broken: Vec<Option<String>> = Vec::new();
        for s in &list {
            match closure_of(s) {
                Ok(c) => {
                    closures.push(c);
                    broken.push(None);
                }
                Err(e) if is_keep => {
                    closures.push(BTreeSet::new());
                    broken.push(Some(e));
                }
                Err(_) => {
                    closures.push(lenient_of(s));
                    broken.push(None);
                }
            }
        }
        let table = Table { keep: list, strip: BTreeMap::new() };
        for ((s, why), bad) in table.keep.iter().zip(select(&table, modules, &closures, &files, product, pipeline)).zip(broken) {
            match (why, bad) {
                (Some(w), _) => out.push((s.name.clone(), w)),
                (None, Some(e)) if !files.is_empty() => out.push((s.name.clone(), format!("helpers not derivable ({e}): selected, fails closed"))),
                _ => {}
            }
        }
    }
    out.sort();
    out
}

/// What one suite run reads besides its own files: the build (image, symbols, map), the stock xbe and the host
/// toolchain line (`toolchain()`).
#[derive(Debug, Clone, Copy)]
pub struct Inputs<'a> {
    pub xbe: &'a [u8],
    pub syms: &'a [u8],
    pub nm: &'a [u8],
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
    part(&builds::mask(inp.nm, &[tag.as_bytes()]));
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
    for (n, st) in &t.strip {
        println!("STRIP {n} (modules {}): {}", st.modules.join(", "), st.why);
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

/// What the interpreter the suites run under imports: each package's version and file, one line each.
const PKGS: &str = "import sys, unicorn, capstone; print(sys.version.split()[0]); \
    print('unicorn', unicorn.__version__, unicorn.__file__); print('capstone', capstone.__version__, capstone.__file__)";

/// The unicorn and capstone the suites import, read from the interpreter itself (`python3 -c "import unicorn,
/// capstone"`); an error when it cannot say, so a run is never keyed on an unknown emulator.
fn packages(tree: &Path, python: &str) -> Result<String, String> {
    let out = probe(tree, &[python, "-c", PKGS]);
    let ok = out.lines().count() == 3 && out.lines().skip(1).all(|l| l.split(' ').count() >= 3);
    if ok { Ok(out) } else { Err(format!("cannot read the unicorn and capstone versions through {python} (got {out:?})")) }
}

/// The host side a suite result depends on: the Python version, the unicorn and capstone versions and files the
/// interpreter imports, the C compiler `uc_native` picks (`$CC`, cc, gcc: its first `--version` line) and the
/// `EMU_NATIVE` / `CC` settings. One line per item.
///
/// # Errors
/// The interpreter cannot import unicorn and capstone, or does not report their versions.
fn toolchain(tree: &Path, python: &str) -> Result<String, String> {
    let py = probe(tree, &[python, "--version"]);
    let pkgs = packages(tree, python)?;
    let cc_env = std::env::var("CC").unwrap_or_default();
    let cc = [cc_env.as_str(), "cc", "gcc"]
        .iter()
        .filter(|c| !c.is_empty())
        .map(|c| probe(tree, &[c, "--version"]))
        .find(|v| v != "none")
        .map_or_else(|| "none".to_owned(), |v| v.lines().next().unwrap_or("").to_owned());
    let native = std::env::var("EMU_NATIVE").unwrap_or_else(|_| "1".into());
    Ok(format!("{py}\n{pkgs}\ncc {cc}\nCC={cc_env}\nEMU_NATIVE={native}\n"))
}

/// The build tool of a tree, path (marked `build-tool:`) and bytes: the build pipeline (tools/build.py and the Rust
/// build crate's manifest and sources, 048h), so a run is keyed on the tool that made its image as well as on the image.
///
/// # Errors
/// A pipeline file cannot be read.
pub fn build_tool(tree: &Path) -> Result<Vec<(String, Vec<u8>)>, String> {
    let p = archcheck::pipeline::files(&|f: &str| fs::read_to_string(tree.join(f)).ok());
    p.files.into_iter().map(|f| read(&tree.join(&f)).map(|b| (format!("build-tool:{f}"), b))).collect()
}

/// The fingerprint of a run: reads the image, its symbols and map, the stock xbe, the toolchain, the closure and the
/// build tool.
fn run_key(r: &RunArgs, tag: &str) -> Result<String, String> {
    let file = suite_file(&r.suite);
    let mut files: Vec<(String, Vec<u8>)> =
        closure(&r.tree, &file)?.into_iter().map(|p| read(&r.tree.join(&p)).map(|b| (p, b))).collect::<Result<_, _>>()?;
    files.extend(build_tool(&r.tree)?);
    let (xbe, syms, map, stock) = (read(&r.xbe)?, read(&r.map.with_extension("syms"))?, read(&r.map)?, read(&r.tree.join(STOCK))?);
    let nm = read(&r.map.with_extension("nm"))?;
    let tc = toolchain(&r.tree, "python3")?;
    Ok(fingerprint(&r.suite, &r.flavour, tag, &Inputs { xbe: &xbe, syms: &syms, nm: &nm, map: &map, stock: &stock, toolchain: &tc }, &files))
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
        .env("H720_GATE", "1") // #324: a suite that skips on a missing symbol (emu_ptcrash) fails instead when the gate runs it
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

[strip.gpu]
modules = ["gpu"]
why = "visual"

[strip.trap]
modules = ["crash"]
why = "console reports it"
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
        assert_eq!(t.strip["gpu"], Strip { modules: vec!["gpu".into()], why: "visual".into() });
        assert_eq!(validate(&t, &names(&["hang", "pbc", "gpu", "trap"]), &modules()), Vec::<String>::new());
        // an unclassified suite, a stale name, an unknown module and flavour all fail
        let bad = validate(&t, &names(&["hang", "pbc", "gpu", "trap", "new"]), &modules());
        assert!(bad.iter().any(|b| b.contains("emu_new.py is not classified")), "{bad:?}");
        let bad = validate(&t, &names(&["hang", "gpu", "trap"]), &modules());
        assert!(bad.iter().any(|b| b.contains("emu_pbc.py does not exist")), "{bad:?}");
        let t2 = parse(&T.replace("\"gpu\"]", "\"nosuch\"]").replace("[\"release\"]", "[\"study\"]")).unwrap();
        let bad = validate(&t2, &names(&["hang", "pbc", "gpu", "trap"]), &modules());
        assert!(bad.iter().any(|b| b.contains("keep.pbc: module nosuch")) && bad.iter().any(|b| b.contains("flavour study")), "{bad:?}");
        assert!(bad.iter().any(|b| b.contains("strip.gpu: module nosuch")), "a STRIP row's module is checked too: {bad:?}");
        // malformed tables
        assert!(parse("[keep.x]\nmodules = []\nflavours = [\"telem\"]\nwhy = \"w\"\n").is_err());
        assert!(parse("[keep.x]\nmodules = [\"gpu\"]\nflavours = [\"telem\"]\n").unwrap_err().contains("needs why"));
        assert!(parse("[keep.x]\nmodules = [\"gpu\"]\nflavours = [\"telem\"]\nwhy = \"w\"\nbogus = 1\n").is_err());
        assert!(parse("[strip.x]\nmodules = [\"gpu\"]\nwhy = \"\"\n").is_err());
        // D-proc-112: a STRIP row without modules (the old `x = "reason"` form too) fails the table check
        assert!(parse("[strip.x]\nwhy = \"r\"\n").unwrap_err().contains("needs modules"));
        assert!(parse("[strip.x]\nmodules = []\nwhy = \"r\"\n").is_err());
        assert!(parse("[strip]\nx = \"r\"\n").unwrap_err().contains("not a table"));
        assert!(parse("[strip.x]\nmodules = [\"gpu\"]\nwhy = \"r\"\nest = 1\n").is_err());
        assert!(
            parse("[keep.x]\nmodules = [\"gpu\"]\nflavours = [\"telem\"]\nwhy = \"w\"\n[strip.x]\nmodules = [\"gpu\"]\nwhy = \"r\"\n")
                .unwrap_err()
                .contains("both")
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

    fn touched_of(changed: &[&str], closure_of: &dyn Fn(&Suite) -> Result<BTreeSet<String>, String>) -> Vec<(String, String)> {
        let t = parse(T).unwrap();
        let changed: Vec<String> = changed.iter().map(|s| (*s).to_owned()).collect();
        let product = |f: &str| (f.starts_with("src/") && f != "src/README.md") || f == "tools/build.py";
        let pipeline = |f: &str| f == "tools/build.py";
        touched_with(&t, &modules(), closure_of, &|s: &Suite| names(&[s.file().as_str(), "tools/by_name.py"]), &changed, &product, &pipeline)
    }

    fn names_of(v: &[(String, String)]) -> Vec<&str> {
        v.iter().map(|(n, _)| n.as_str()).collect()
    }

    #[test]
    fn touched_selects_strip_suites_by_module_file_and_helper() {
        let own = |s: &Suite| -> Result<BTreeSet<String>, String> { Ok(names(&[s.file().as_str(), "tools/shared.py"])) };
        // a module file: the KEEP suite of the module and the STRIP suite of the module, nothing else
        assert_eq!(names_of(&touched_of(&["src/gpu_rs.c"], &own)), ["gpu", "pbc"]);
        assert_eq!(names_of(&touched_of(&["src/dev/hang.c"], &own)), ["hang", "trap"]);
        // the suite's own file and a helper it loads
        assert_eq!(names_of(&touched_of(&["tests/emu_trap.py"], &own)), ["trap"]);
        assert_eq!(names_of(&touched_of(&["tools/shared.py"], &own)), ["gpu", "hang", "pbc", "trap"]);
        // docs and an unrelated test select nothing
        assert_eq!(names_of(&touched_of(&["docs/PROCESS.md", "tests/emu_other.py"], &own)), Vec::<&str>::new());
        // the table (or modules.json) selects the KEEP suites only: rewording a STRIP reason is not a weekly run
        assert_eq!(names_of(&touched_of(&[TABLE], &own)), ["hang", "pbc"]);
        assert_eq!(names_of(&touched_of(&[MODULES], &own)), ["hang", "pbc"]);
        // the build pipeline and an unowned product file select every suite
        assert_eq!(touched_of(&["tools/build.py"], &own).len(), 4);
        assert_eq!(touched_of(&["src/new_file.c"], &own).len(), 4);
        // a KEEP suite whose helpers cannot be derived is selected by any change (fail closed), none for an empty diff
        let bad = |s: &Suite| -> Result<BTreeSet<String>, String> {
            if s.name == "hang" { Err("dynamic load".to_owned()) } else { Ok(names(&[s.file().as_str()])) }
        };
        let got = touched_of(&["docs/PROCESS.md"], &bad);
        assert_eq!(names_of(&got), ["hang"]);
        assert!(got[0].1.contains("fails closed"), "{got:?}");
        assert_eq!(names_of(&touched_of(&[], &bad)), Vec::<&str>::new());
        // a STRIP suite in that state falls back to the helpers found by name: selected by one of them, not by an unrelated file
        let bad = |s: &Suite| -> Result<BTreeSet<String>, String> {
            if s.name == "trap" { Err("dynamic load".to_owned()) } else { Ok(names(&[s.file().as_str()])) }
        };
        assert_eq!(names_of(&touched_of(&["docs/PROCESS.md", "tools/other.py"], &bad)), Vec::<&str>::new());
        assert_eq!(names_of(&touched_of(&["tools/by_name.py"], &bad)), ["trap"]);
    }

    #[test]
    fn fingerprint_hits_on_equal_product_and_misses_on_change() {
        let map: &[u8] =
            b"\n- NASM Map file -\nSource file:  /tmp/h720-aa/wrap.asm\nOutput file:  /tmp/h720-aa/cave.bin\n3CC8C0 3CC8C0 hg_tick\n";
        let files = vec![("tests/emu_hang.py".to_owned(), b"print('ALL OK')".to_vec())];
        let inp = Inputs { xbe: b"AAAAgate-telBB", syms: b"s", nm: b"n", map, stock: b"stock", toolchain: "Python 3.12.3\nunicorn 2.1.4" };
        let k = |i: &Inputs, files: &[(String, Vec<u8>)]| fingerprint("hang", "telem", "gate-tel", i, files);
        let base = k(&inp, &files);
        assert_eq!(base.len(), 32);
        assert_eq!(base, k(&inp, &files));
        assert_ne!(base, k(&Inputs { xbe: b"AAAAgate-telBC", ..inp }, &files));
        assert_ne!(base, k(&Inputs { syms: b"t", ..inp }, &files));
        assert_ne!(base, k(&Inputs { nm: b"m", ..inp }, &files), "a .nm-only change (a static function moved) is a miss");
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
        t.write("tests/emu_a.py", "import sys, os\nsrc = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read()\nexec(src)\nfrom fatx_sim import Fatx\nimport unicorn\n");
        t.write("tests/emu_res.py", "import uc_native\nfrom xbe_info import parse\nimport json\nopen('tests/fixtures/f.json')\n");
        t.write("tests/uc_native.py", "import ctypes, hashlib, os, shutil, stat, subprocess, sys, tempfile\n");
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
        assert!(closure(&t.0, "tests/emu_d.py").unwrap_err().contains("uses exec"));
        t.write("tests/emu_e.py", "import importlib\nm = importlib.import_module(name)\n");
        assert!(closure(&t.0, "tests/emu_e.py").unwrap_err().contains("literal name"));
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
        assert!(ok("emu_j5", "exec(open(os.path.join(HERE, name)).read())\n").unwrap_err().contains("uses exec"));
        assert!(ok("emu_j6", "code = compile(text, fn, 'exec')\n").unwrap_err().contains("uses compile"));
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
    fn import_module_only_as_a_literal_call() {
        let t = Tree::new("impmod");
        t.write("tests/fatx_sim.py", "import struct\n");
        let ok = |name: &str, body: &str| {
            t.write(&format!("tests/{name}.py"), body);
            closure(&t.0, &format!("tests/{name}.py"))
        };
        assert!(ok("emu_i1", "import importlib\nm = importlib.import_module('fatx_sim')\n").unwrap().contains("tests/fatx_sim.py"));
        // the token anywhere else (imported by name, aliased, passed around) fails closed
        for body in [
            "from importlib import import_module\nm = import_module('fatx_sim')\n",
            "import importlib\nim = importlib.import_module\nm = im('fatx_sim')\n",
            "import importlib\nm = getattr(importlib, 'import_module')('fatx_sim')\n",
            "import importlib\nm = list(map(importlib.import_module, ['fatx_sim']))\n",
            "import importlib\nm = importlib.import_module ('fatx_sim')\n",
            "import importlib\nm = getattr(importlib, \"import_module\")('fatx_sim')\n",
            "import importlib\nm = importlib.import_module(name)\n",
        ] {
            assert!(ok("emu_i2", body).unwrap_err().contains("import_module other than"), "{body}");
        }
    }

    /// review round 3 item 4: a real suite's dynamic load passes only as a site pinned in Rust by path, kind and exact
    /// line; a new hit in the same file and kind fails, and an entry with no hit is stale.
    #[test]
    fn load_sites_are_pinned_per_line_and_fail_stale() {
        let t = Tree::new("loads");
        let sites: &[Site] = &[("tests/emu_l.py", "spawn", "subprocess.run([cc, 'x'])", "the C compiler")];
        t.write("tests/emu_l.py", "import subprocess\nsubprocess.run([cc, 'x'])\n");
        assert!(closure(&t.0, "tests/emu_l.py").unwrap_err().contains("starts a process"));
        assert!(closure_with(&t.0, "tests/emu_l.py", sites).is_ok());
        assert_eq!(loads_stale(&t.0, sites), Vec::<String>::new());
        // the same file and kind, another line: fails
        for extra in ["subprocess.run([sys.executable, '-c', code])\n", "subprocess.run([cc, 'y'])\n"] {
            t.write("tests/emu_l.py", &format!("import subprocess\nsubprocess.run([cc, 'x'])\n{extra}"));
            assert!(closure_with(&t.0, "tests/emu_l.py", sites).unwrap_err().contains(":3 "), "{extra}");
        }
        t.write("tests/emu_g.py", "getattr(importlib, 'import_'+'module')('evil')\n");
        let g: &[Site] = &[("tests/emu_g.py", "getattr", "v = getattr(sys.modules['m'], 'R%d' % j)", "")];
        assert!(closure_with(&t.0, "tests/emu_g.py", g).is_err());
        // stale: the pinned line is gone, or the kind differs
        t.write("tests/emu_l.py", "import subprocess\nsubprocess.run([cc, 'z'])\n");
        assert_eq!(loads_stale(&t.0, sites).len(), 1, "an entry with no hit is stale");
        let other: &[Site] = &[("tests/emu_l.py", "getattr", "subprocess.run([cc, 'z'])", "")];
        assert_eq!(loads_stale(&t.0, other).len(), 1);
        // the real list holds only live sites (checked against this repository by the emu table, not here)
        assert!(LOAD_SITES.iter().all(|s| !s.2.is_empty() && !s.3.is_empty()));
    }

    /// review round 3 item 5: every argv element is checked, and from-imports / aliases of loader names fail.
    #[test]
    fn spawn_argv_and_loader_imports_fail_closed() {
        let t = Tree::new("argv");
        let ok = |name: &str, body: &str| {
            t.write(&format!("tests/{name}.py"), body);
            closure(&t.0, &format!("tests/{name}.py"))
        };
        for body in [
            "import os\nos.execvp('python3', ['python3', '-c', code])\n",
            "import os\nos.execvp('nasm', ['nasm', code])\n",
            "import subprocess\nsubprocess.run(['python3', '-c', 'print(1)'])\n",
            "import subprocess\nsubprocess.run(['sh', '-c', 'x'])\n",
            "import subprocess\nsubprocess.run('node -e 1', shell=True)\n",
            "import subprocess\nsubprocess.run(['ls'], executable=p)\n",
            "import subprocess\nsubprocess.run(['nasm'], env=e)\n",
            "import subprocess\nreal = subprocess.run\n",
            "import os\nf = os.system\n",
            "from subprocess import run\nrun(['python3', '-c', c])\n",
            "from os import system\nsystem(c)\n",
            "from os import execv, path\n",
            "from os import *\n",
            "from pickle import loads\n",
            "from marshal import loads\n",
            "from importlib import import_module\n",
            "from importlib import reload\n",
            "from builtins import exec as e\n",
            "import subprocess as sp\nsp.run(c)\n",
            "import json, os as o\no.system(c)\n",
            "import subprocess\nsp = subprocess\nsp.run(c)\n",
            "import sys\nm = sys.modules['os']\n",
            "import os\nd = os.__dict__\n",
            "x = getattr(mod, 'system')\n",
            "from importlib import util\nm = util.module_from_spec(s)\n",
        ] {
            assert!(ok("emu_y1", body).is_err(), "{body}");
        }
        for body in [
            "import os, sys\nfrom os import path\nfrom os.path import join\np = os.path.join('a', 'b')\n",
            "import subprocess\nfrom subprocess import PIPE, CalledProcessError\nsubprocess.run(['nasm', '-v'], check=True, capture_output=True)\n",
            "import os\nos.execvp('nasm', ['nasm', '-v'])\n",
        ] {
            assert!(ok("emu_y2", body).is_ok(), "{body}: {:?}", ok("emu_y2", body));
        }
    }

    /// 048g review follow-up (b), an allowlist since the 048h review: a program not on [`SPAWN_ALLOW`], a module not
    /// on [`IMPORT_ALLOW`] nor the tree's, and process modules the scan cannot follow fail.
    #[test]
    fn command_runners_and_process_modules_fail_closed() {
        let t = Tree::new("runners");
        t.write("tests/fatx_sim.py", "import struct\n");
        let ok = |body: &str| {
            t.write("tests/emu_y3.py", body);
            closure(&t.0, "tests/emu_y3.py")
        };
        for tool in [
            "awk",
            "gawk",
            "mawk",
            "make",
            "git",
            "ssh",
            "busybox",
            "perl",
            "ruby",
            "node",
            "lua",
            "/usr/bin/gawk",
            "sed",
            "tar",
            "gdb",
            "ld.so",
            "/lib64/ld-linux-x86-64.so.2",
            "/tmp/x",
            "./out/x",
            "/usr/bin/gcc",
            "find",
            "env",
            "sh",
        ] {
            let body = format!("import subprocess\nsubprocess.run(['{tool}', 'x'])\n");
            let e = ok(&body).unwrap_err();
            assert!(e.contains("not on the spawn allowlist"), "{tool}: {e}");
        }
        for body in [
            "import subprocess\nsubprocess.run(['find', '.', '-name', 'x', '-exec', 'rm', '{}', ';'])\n",
            "import subprocess\nsubprocess.check_call('find . -ok x ;')\n",
            "import subprocess\nsubprocess.run(['find', '.', '-name', 'x'])\n",
            "import os\nos.system('sed -n 1p f')\n",
        ] {
            assert!(ok(body).unwrap_err().contains("not on the spawn allowlist"), "{body}");
        }
        for body in
            ["import os\nos.system('nasm -v; /tmp/x')\n", "import os\nos.popen('nasm -v | sh')\n", "import os\nos.system('nasm $X')\n"]
        {
            assert!(ok(body).unwrap_err().contains("shell operator"), "{body}");
        }
        for body in [
            "import numpy\n",
            "import importlib\nm = importlib.import_module('ctypes')\n",
            "import importlib\nm = importlib.import_module('multiprocessing')\n",
            "from concurrent.futures import ThreadPoolExecutor\n",
            "import sys, signal\n",
            "from xmlrpc import client\n",
        ] {
            assert!(ok(body).unwrap_err().contains("import allowlist"), "{body}");
        }
        assert!(ok("from concurrent.futures import ProcessPoolExecutor\n").unwrap_err().contains("ProcessPoolExecutor"));
        for body in [
            "import ctypes\nlib = ctypes.CDLL(p)\n",
            "from ctypes import CDLL\n",
            "import pty\npty.spawn(['x'])\n",
            "import multiprocessing\n",
            "from multiprocessing import Process\n",
            "import os\npid = os.fork()\n",
            "import os\npid, fd = os.forkpty()\n",
        ] {
            assert!(ok(body).unwrap_err().contains("mentions"), "{body}");
        }
        // words that only contain them pass, and so do the allowlisted programs and modules and the tree's modules
        for body in [
            "x = 'empty'\n# no ptys, no ctypes_x; a helper loaded with ctypes (prose)\n",
            "make_db = 1\ngitlab = 2\n",
            "import subprocess\nsubprocess.run(['nasm', '-f', 'bin', '-o', 'o.bin', 'x.asm'], check=True)\n",
            "import os\nos.system('nasm -v')\n",
            "import os, sys, struct, zlib\nfrom unicorn.x86_const import UC_X86_REG_EAX\nfrom capstone import Cs\nimport fatx_sim\n",
            "import importlib\nm = importlib.import_module('fatx_sim')\n",
        ] {
            assert!(ok(body).is_ok(), "{body}: {:?}", ok(body));
        }
    }

    /// 048h review round 2: an allowed program's argv may name only tree-relative paths and no code-loading flag, `gate`
    /// and `h720-build` are not allowed, and the environment is read-only (`os.environ.get(`).
    #[test]
    fn spawn_paths_flags_and_environment_writes_fail() {
        let t = Tree::new("argv2");
        let ok = |body: &str| {
            t.write("tests/emu_y4.py", body);
            closure(&t.0, "tests/emu_y4.py")
        };
        for (argv, why) in [
            ("['gcc', '-wrapper', 'gdb,--args', 'x.c']", "the flag -wrapper"),
            ("['gcc', '-B/tmp', 'x.c']", "the flag -B"),
            ("['gcc', '-B', 'tmp', 'x.c']", "the flag -B"),
            ("['gcc', '-fplugin=x.so', 'x.c']", "the flag -fplugin"),
            ("['gcc', '-specs=x', 'x.c']", "the flag -specs"),
            ("['ld', '--plugin', 'p.so']", "the flag --plugin"),
            ("['ld', '-plugin=p.so']", "the flag -plugin"),
            ("['nasm', '-p', 'x.inc', 'x.asm']", "the flag -p"),
            ("['gcc', '@args', 'x.c']", "a response file"),
            ("['gcc', '-o', '/tmp/x', 'a.c']", "not tree-relative"),
            ("['nasm', '-I../../etc/', 'x.asm']", "not tree-relative"),
            ("['gcc', '-Wl,--dynamic-linker=/tmp/ld', 'a.c']", "not tree-relative"),
            ("['nm', '~/x']", "not tree-relative"),
            ("['gate', 'run', '/tmp/x']", "not on the spawn allowlist"),
            ("['h720-build', '--root', '/tmp/evil']", "not on the spawn allowlist"),
        ] {
            let e = ok(&format!("import subprocess\nsubprocess.run({argv})\n")).unwrap_err();
            assert!(e.contains(why), "{argv}: {e}");
        }
        for body in [
            "import os\nos.environ['LD_PRELOAD'] = '/tmp/x.so'\n",
            "import os\nos.environ.update(LD_PRELOAD='x')\n",
            "import os\nos.environ.setdefault('CC', '/tmp/x')\n",
            "import os\nos.putenv('LD_PRELOAD', 'x')\n",
            "import os\nos.unsetenv('X')\n",
            "from os import environ\n",
            "import os\ne = os.environ\n",
            "import os\ndel os.environ['CC']\n",
        ] {
            assert!(ok(body).unwrap_err().contains("other than as os.environ.get("), "{body}");
        }
        for body in [
            "import subprocess\nsubprocess.run(['nasm', '-f', 'bin', '-I', 'src/asm/', '-o', 'o.bin', 'src/halo720.asm'], check=True)\n",
            "import os\ncc = os.environ.get('CC')\n",
        ] {
            assert!(ok(body).is_ok(), "{body}: {:?}", ok(body));
        }
    }

    /// The build tool is in a run's key: a changed build crate source is a miss even for the same image (048h).
    #[test]
    fn the_build_tool_is_in_the_key() {
        let t = Tree::new("tool");
        t.write("tools/build.py", "import os\n");
        t.write("gate/crates/build/Cargo.toml", "[package]\n");
        t.write("gate/crates/build/src/lib.rs", "pub mod image;\n");
        t.write("gate/crates/build/src/main.rs", "fn main() {}\n");
        t.write("gate/crates/build/src/image.rs", "pub fn build() {}\n");
        let tool = build_tool(&t.0).unwrap();
        let names: Vec<&str> = tool.iter().map(|(p, _)| p.as_str()).collect();
        assert_eq!(
            names,
            [
                "build-tool:gate/crates/build/Cargo.toml",
                "build-tool:gate/crates/build/src/image.rs",
                "build-tool:gate/crates/build/src/lib.rs",
                "build-tool:gate/crates/build/src/main.rs",
                "build-tool:tools/build.py"
            ]
        );
        let inp = Inputs { xbe: b"x", syms: b"s", nm: b"n", map: b"m", stock: b"stock", toolchain: "Python 3.12.3" };
        let before = fingerprint("hang", "telem", "gate-tel", &inp, &tool);
        t.write("gate/crates/build/src/image.rs", "pub fn build() { /* changed */ }\n");
        assert_ne!(before, fingerprint("hang", "telem", "gate-tel", &inp, &build_tool(&t.0).unwrap()));
    }

    #[test]
    fn exec_loads_only_a_literal_py_file() {
        let t = Tree::new("exec");
        t.write("tests/emu_res.py", "x = 1\n");
        t.write("tests/emu_gpu.py", "x = 1\n");
        t.write("tests/data.txt", "x = 1\n");
        let ok = |name: &str, body: &str| {
            t.write(&format!("tests/{name}.py"), body);
            closure(&t.0, &format!("tests/{name}.py"))
        };
        // the harness forms of the tree: directly, through a name (derived only from itself), with_name, compile
        for body in [
            "exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split(\"E = Emu(sys.argv[1]\")[0])\n",
            "src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0]\nexec(src)\n",
            "_src = open(os.path.join(HERE, 'emu_res.py')).read()\n_src = _src[:_src.index('x')]\nif 1:\n    exec(_src)\n",
            "exec(Path(__file__).with_name('emu_res.py').read_text().split('E = Emu(sys.argv[1]')[0])\n",
            "G = os.path.join(HERE, 'emu_gpu.py')\nsrc = open(G).read()\nsrc = src.replace('a', 'b')\nexec(compile(src, G, 'exec'), ns)\n",
            "exec(compile(open(os.path.join(T, 'emu_gpu.py')).read().split('\\ndef run_all(')[0], os.path.join(T, 'emu_gpu.py'), 'exec'))\n",
        ] {
            assert!(ok("emu_x1", body).is_ok(), "{body}");
        }
        // anything else fails: a string, a name with no file behind it, a computed path, a non-.py file, two files
        for body in [
            "exec('x = 1')\n",
            "src = 'x = 1'\nexec(src)\n",
            "exec(open(os.path.join(HERE, name)).read())\n",
            "exec(open('data.txt').read())\n",
            "src = open('emu_res.py').read()\nsrc = open('emu_gpu.py').read()\nexec(src)\n",
            "exec(open(p).read())\n",
            "f = exec\nexec(sys.stdin.read())\n",
            "c = compile(tree, '<x>', 'eval')\n",
            // review 048g round 1: spacing, attribute and getattr spellings of exec / compile / eval fail closed
            "exec (open(p).read())\n",
            "exec\t(src)\n",
            "import builtins\nbuiltins.exec(src)\n",
            "getattr(builtins, 'exec')(src)\n",
            "getattr(builtins, \"exec\")(src)\n",
            "builtins.compile(src, 'x', 'exec')\n",
            "getattr(builtins, 'compile')(src, 'x', 'exec')\n",
            "eval(src)\n",
            "eval (src)\n",
            "x = builtins.eval(src)\n",
            "getattr(builtins, 'eval')(src)\n",
            "e = eval\ne(src)\n",
            "exec(open(os.path.join(HERE, 'emu_res.py')).read(), {'how': 'exec'})\n",
        ] {
            let e = ok("emu_x2", body).unwrap_err();
            assert!(e.contains("literal .py file") || e.contains("mentions builtins"), "{body}: {e}");
        }
        // with the literal file behind them, the spaced and eval forms are followed
        for body in [
            "exec (open(os.path.join(HERE, 'emu_res.py')).read())\n",
            "eval(open(os.path.join(HERE, 'emu_res.py')).read())\n",
            "import re\nR = re.compile(r'x+')\n",
        ] {
            assert!(ok("emu_x4", body).unwrap().contains("tests/emu_res.py") || body.contains("re.compile"), "{body}");
        }
        // review round 2: the quoted exemption is only a validated compile( call's third argument, exactly the mode
        for body in [
            "import re\nR = re.compile(r'exec')\n",
            "import re\nR = re.compile(getattr(builtins, 'exec')(src) or 'x')\n",
            "import re\nR = re.compile(f('exec') or 'x')\n",
            "c = compile(open(os.path.join(HERE, 'emu_res.py')).read(), f('exec') or 'x', 'exec')\n",
            "c = compile(open(os.path.join(HERE, 'emu_res.py')).read(), 'x', 'exec' if 1 else 'eval')\n",
        ] {
            assert!(ok("emu_x6", body).is_err(), "{body}");
        }
        for body in [
            "c = compile(open(os.path.join(HERE, 'emu_res.py')).read(), 'x', 'exec')\n",
            "c = compile(open(os.path.join(HERE, 'emu_res.py')).read(), 'x', \"single\")\n",
        ] {
            assert!(ok("emu_x7", body).is_ok(), "{body}");
        }
        // review round 2: the other ways to a loader fail closed
        for (body, why) in [
            ("import builtins\n", "builtins"),
            ("f = __builtins__['ev' + 'al']\n", "builtins"),
            ("f = getattr(mod, 'ex' + 'ec')\n", "getattr"),
            ("f = getattr(mod, name)\n", "getattr"),
            ("f = getattr(mod, 'EXEC'.lower())\n", "getattr"),
            ("n = 'EXEC'.lower(); f = vars(mod)[n]\n", ".lower()"),
            ("import zipimport\n", "zipimport"),
            ("import pickle\nx = pickle.loads(b)\n", "pickle.load"),
            ("import marshal\nc = marshal.load(f)\n", "marshal.load"),
            ("import subprocess, sys\nsubprocess.run([sys.executable, 'emu_res.py'])\n", "sys.executable"),
            ("import subprocess\nsubprocess.run(cmd)\n", "not literal"),
            ("import subprocess\nsubprocess.check_call(['python3', p])\n", "starts a process"),
            ("import os\nos.system('python3 ' + p)\n", "starts a process"),
            ("import os\nos.system('nasm ' + p)\n", "not literal"),
            ("import os, sys\nos.execv(sys.executable, [sys.executable, 'x'])\n", "starts a process"),
        ] {
            let e = ok("emu_x8", body).unwrap_err();
            assert!(e.contains(why), "{body}: {e}");
        }
        assert!(ok("emu_x9", "import subprocess\nsubprocess.run(['nasm', '-v'])\nv = getattr(mod, 'x', None)\n").is_ok());
        // __import__ in any spelling is opaque
        for body in ["m = __import__ ('x')\n", "m = getattr(builtins, '__import__')('x')\n", "m = builtins.__import__('x')\n"] {
            assert!(ok("emu_x5", body).unwrap_err().contains("__import__"), "{body}");
        }
        // a literal .py that is not in the tree names the file
        assert!(ok("emu_x3", "src = open(os.path.join(HERE, 'emu_nope.py')).read()\nexec(src)\n").unwrap_err().contains("emu_nope.py"));
    }

    #[test]
    fn plus_built_data_paths_resolve_or_fail() {
        let t = Tree::new("plus");
        t.write("tools/re/names.tsv", "a\tb\n");
        let ok = |name: &str, body: &str| {
            t.write(&format!("tests/{name}.py"), body);
            closure(&t.0, &format!("tests/{name}.py"))
        };
        let c = ok("emu_s1", "rows = open(ROOT + '/tools/re/names.tsv').read()\n").unwrap();
        assert!(c.contains("tools/re/names.tsv"), "{c:?}");
        let c = ok("emu_s2", "rows = open(ROOT + '/tools' + '/re/names.tsv').read()\n").unwrap();
        assert!(c.contains("tools/re/names.tsv"), "{c:?}");
        // a file the suite writes, then reads back, is an output
        assert!(ok("emu_s3", "open(_OUT + '/occ.bin', 'wb').write(b)\nrun([tool, _OUT + '/occ.bin'])\n").is_ok());
        // an extension suffix, a bare directory and a computed tail are not paths
        assert!(ok("emu_s4", "p = name + '.json'\nq = d + '/'\nr = d + '/' + leaf\n").is_ok());
        // a data path that is not in the tree and not written fails closed
        let e = ok("emu_s5", "rows = open(ROOT + '/tests/data/gone.json').read()\n").unwrap_err();
        assert!(e.contains("tests/data/gone.json") && e.contains("with +"), "{e}");
    }

    #[cfg(unix)]
    #[test]
    fn the_fingerprint_reads_the_imported_packages_and_fails_closed() {
        use std::os::unix::fs::PermissionsExt;
        let t = Tree::new("pkgs");
        let fake = |name: &str, body: &str| {
            t.write(name, &format!("#!/bin/sh\n{body}\n"));
            fs::set_permissions(t.0.join(name), fs::Permissions::from_mode(0o755)).unwrap();
            t.0.join(name).display().to_string()
        };
        let good = fake(
            "py_ok",
            "[ \"$1\" = --version ] && { echo 'Python 3.12.3'; exit 0; }\ncase \"$2\" in *'import sys, unicorn, capstone'*) ;; *) exit 9;; esac\n\
             echo 3.12.3; echo 'unicorn 2.1.4 /u/__init__.py'; echo 'capstone 5.0.6 /c/__init__.py'",
        );
        let tc = toolchain(&t.0, &good).unwrap();
        assert!(tc.starts_with("Python 3.12.3\n3.12.3\nunicorn 2.1.4 /u/__init__.py\ncapstone 5.0.6 /c/__init__.py\ncc "), "{tc}");
        // no unicorn (the import fails), a missing interpreter, or output that is not three version lines: no key
        let no_uc = fake("py_nouc", "[ \"$1\" = --version ] && { echo 'Python 3.12.3'; exit 0; }\necho 'ModuleNotFoundError' >&2; exit 1");
        assert!(toolchain(&t.0, &no_uc).unwrap_err().contains("unicorn and capstone"));
        assert!(toolchain(&t.0, &t.0.join("nosuch").display().to_string()).is_err());
        let short = fake("py_short", "echo 3.12.3; echo 'unicorn 2.1.4'");
        assert!(toolchain(&t.0, &short).is_err());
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
        t.write("b/telem.nm", "003cc8c0 t hg_tick\n");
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
        fs::remove_file(t.0.join("b/telem.nm")).unwrap();
        assert_eq!(run_cmd(&args("b/telem.xbe")), ExitCode::FAILURE, "no .nm beside the map (#250) fails closed");
        t.write("b/telem.nm", "003cc8c0 t hg_tick\n");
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

#[cfg(test)]
mod by_name_tests {
    use super::*;

    #[test]
    fn helpers_by_name_follow_words_to_a_fixpoint() {
        let dir = std::env::temp_dir().join(format!("gate-emu-byname-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("tools/sub")).unwrap();
        fs::create_dir_all(dir.join("tests/host")).unwrap();
        fs::write(dir.join("tests/emu_x.py"), "import helper_a\nx = getattr(m, name)\ndef run_all(): pass\n").unwrap();
        fs::write(dir.join("tools/helper_a.py"), "from deep_b import f\n").unwrap();
        fs::write(dir.join("tools/sub/deep_b.py"), "pass\n").unwrap();
        fs::write(dir.join("tools/unrelated.py"), "pass\n").unwrap();
        fs::write(dir.join("tests/run_all.py"), "pass\n").unwrap();
        fs::write(dir.join("tests/host/helper_a.py"), "pass\n").unwrap();
        let got = by_name(&dir)("tests/emu_x.py");
        let _ = fs::remove_dir_all(&dir);
        let want: BTreeSet<String> = ["tests/emu_x.py", "tools/helper_a.py", "tools/sub/deep_b.py"].iter().map(|s| (*s).to_owned()).collect();
        assert_eq!(got, want);
    }
}
