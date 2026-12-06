//! refcheck (was `tools/ctx/refcheck.py`): authored repository file references must resolve.
//!
//! Scans src, tools, tests, docs and the root Markdown (the generated `docs/codemap/` and `src/gen/` are not
//! authored). A reference is a rooted repository path (`a/b.md`), a Markdown link target, a quoted `#include`, or a
//! bare `x.md` / `` `x.c` `` file name (in Python only inside strings and comments). It resolves against the
//! referring file's directory, the root, then any file of the tree whose path ends with it. URLs, absolute machine
//! paths, globs, placeholders, build outputs and fixture files a Python test writes itself are not claims. Each
//! dangling reference prints as `file:line: target`, then `N dangling references`; any is a failure.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use archcheck::pyexpr::{self, Arg, Expr};
use archcheck::pylex::{self, StrKind, Tk};
use codemap::index::normpath;
use codemap::py;
use regex::Regex;

use crate::util::re;

const EXT: &str = "md|c|h|asm|py|pyw|json|tsv|txt|sh|java|html|css|js|inc";
const AUTHORED: [&str; 12] = [".md", ".c", ".h", ".asm", ".py", ".pyw", ".json", ".tsv", ".txt", ".sh", ".java", ".html"];
/// Generated includes are supplied by the compiler / host-harness setup, not tracked source.
const GENERATED_INCLUDES: [&str; 2] = ["fr_imports.h", "fut.inc"];
const GENERATED_OUTPUTS: [&str; 3] = ["docs/codemap/map.html", "docs/codemap/map-data.js", "docs/codemap/source-data.js"];
const OUTPUT_ROOTS: [&str; 12] = [
    "builds/",
    "telemetry/",
    "screenshots/",
    "captures/",
    "src/gen/",
    "re/export/",
    "re/maps/",
    "base/",
    "../agent/",
    "agent/",
    "gen/",
    "hw_lease.d/",
];

/// Regex `\w` of Python `str` patterns.
fn word(c: char) -> bool {
    py::word(c)
}

/// The char before byte offset `p`.
fn prev(s: &str, p: usize) -> Option<char> {
    s[..p].chars().next_back()
}

/// `pathlib` `Path.suffix`.
fn suffix(name: &str) -> &str {
    match name.rfind('.') {
        Some(i) if i > 0 && i + 1 < name.len() => &name[i..],
        _ => "",
    }
}

/// `PurePosixPath(p).name`.
fn path_name(p: &str) -> &str {
    p.split('/').rfind(|c| !c.is_empty() && *c != ".").unwrap_or("")
}

/// `urllib.parse.unquote`: %XX decoded as UTF-8, invalid sequences replaced.
fn unquote(s: &str) -> String {
    if !s.contains('%') {
        return s.to_owned();
    }
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%'
            && i + 2 < b.len()
            && b[i + 1].is_ascii_hexdigit()
            && b[i + 2].is_ascii_hexdigit()
            && let Some(v) = std::str::from_utf8(&b[i + 1..i + 3]).ok().and_then(|h| u8::from_str_radix(h, 16).ok())
        {
            out.push(v);
            i += 3;
        } else {
            out.push(b[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// One alternative of a pattern: the anchored regex (`^...`, a trailing lookahead `(?![\w/])` spelt `(?:[^\w/]|$)`),
/// whether a match took no lookahead char, and its lookbehind on the char before the start.
type Alt<'a> = (&'a Regex, &'a dyn Fn(&str) -> bool, &'a dyn Fn(Option<char>) -> bool);

/// Python's `finditer` of a pattern with lookbehinds and lookaheads: at each start (left to right, no overlap) the
/// first alternative whose lookbehind holds and that matches there. Yields (start, matched text, alternative index).
fn finditer(line: &str, alts: &[Alt]) -> Vec<(usize, String, usize)> {
    let mut out = Vec::new();
    let mut p = 0;
    'outer: while p < line.len() {
        let c = line[p..].chars().next().unwrap_or(' ');
        let before = prev(line, p);
        {
            for (k, (r, ends, behind)) in alts.iter().enumerate() {
                if !behind(before) {
                    continue;
                }
                if let Some(m) = r.find(&line[p..]) {
                    let s = m.as_str();
                    // drop the char the lookahead consumed (none when the match ends the line)
                    let end = if ends(s) { p + m.end() } else { p + m.end() - s.chars().next_back().map_or(0, char::len_utf8) };
                    if end > p {
                        out.push((p, line[p..end].to_owned(), k));
                        p = end;
                        continue 'outer;
                    }
                }
            }
        }
        p += c.len_utf8();
    }
    out
}

/// `URL.sub(spaces, line)`: `(?<![\w./])(?:https?://|[A-Za-z]:[\\/]|/[\w.-]+/)[^\s`'"<>]*` blanked, one space per byte.
fn mask_urls(line: &str) -> String {
    let r = re!(r#"^(?:https?://|[A-Za-z]:[\\/]|/[\w.-]+/)[^\s`'"<>]*"#);
    let mut out = String::with_capacity(line.len());
    let mut last = 0;
    let all = |_: &str| true;
    let behind = |p: Option<char>| !p.is_some_and(|x| word(x) || x == '.' || x == '/');
    for (a, s, _) in finditer(line, &[(r, &all, &behind)]) {
        out.push_str(&line[last..a]);
        out.extend(std::iter::repeat_n(' ', s.len()));
        last = a + s.len();
    }
    out.push_str(&line[last..]);
    out
}

/// TOKEN: `(?<![\w./\\:-])(?:\.\.?/)?(?:[\w.-]+/)+[\w.-]+\.EXT(?![\w/])`, case-insensitive.
fn tokens(masked: &str) -> Vec<(usize, String)> {
    static R: std::sync::LazyLock<Regex> =
        std::sync::LazyLock::new(|| Regex::new(&format!(r"(?i)^(?:\.\.?/)?(?:[\w.-]+/)+[\w.-]+\.(?:{EXT})(?:[^\w/]|$)")).expect("token"));
    static END: std::sync::LazyLock<Regex> = std::sync::LazyLock::new(|| Regex::new(&format!(r"(?i)\.(?:{EXT})$")).expect("ext"));
    let ends = |s: &str| END.is_match(s);
    let behind = |p: Option<char>| !p.is_some_and(|x| word(x) || matches!(x, '.' | '/' | '\\' | ':' | '-'));
    finditer(masked, &[(&R, &ends, &behind)]).into_iter().map(|(p, s, _)| (p, s)).collect()
}

/// BARE: `(?<![\w./-])(?:[\w-]+\.md)(?![\w/])|`([\w-]+\.(?:c|h|asm|py|sh|json|tsv|txt))`` (case-sensitive): the
/// match start and the name.
fn bare(prose: &str) -> Vec<(usize, String)> {
    let md = re!(r"^[\w-]+\.md(?:[^\w/]|$)");
    let tick = re!(r"^`[\w-]+\.(?:c|h|asm|py|sh|json|tsv|txt)`");
    let md_end = |s: &str| s.ends_with(".md");
    let all = |_: &str| true;
    let behind = |p: Option<char>| !p.is_some_and(|x| word(x) || matches!(x, '.' | '/' | '-'));
    let any = |_: Option<char>| true;
    finditer(prose, &[(md, &md_end, &behind), (tick, &all, &any)])
        .into_iter()
        .map(|(p, s, k)| (p, if k == 0 { s } else { s.trim_matches('`').to_owned() }))
        .collect()
}

/// The Python 3.12 tokenizer's COMMENT and STRING tokens of a file (f-string literal parts are not STRING tokens;
/// strings inside their replacement fields are): which chars to keep. A tokenizer error keeps what came before it.
struct Prose<'a> {
    c: &'a [char],
    keep: Vec<bool>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Stop {
    End,
    Brace,
    Colon,
    Bang,
}

const PREFIXES: [&str; 8] = ["r", "u", "b", "br", "rb", "f", "fr", "rf"];

impl Prose<'_> {
    fn at(&self, i: usize) -> Option<char> {
        self.c.get(i).copied()
    }
    fn mark(&mut self, a: usize, b: usize) {
        for k in &mut self.keep[a..b] {
            *k = true;
        }
    }
    /// Code from `i`; in a replacement field it stops at a depth-0 `}`, `:` or `!` (not `!=`).
    fn code(&mut self, mut i: usize, field: bool) -> Result<(usize, Stop), ()> {
        let n = self.c.len();
        let mut depth = 0i64;
        while i < n {
            let ch = self.c[i];
            match ch {
                '#' => {
                    let mut j = i;
                    while j < n && self.c[j] != '\n' {
                        j += 1;
                    }
                    self.mark(i, j);
                    i = j;
                    continue;
                }
                '\\' if self.at(i + 1) == Some('\n') => {
                    i += 2;
                    continue;
                }
                '\'' | '"' => {
                    i = self.string(i, i, "")?;
                    continue;
                }
                c if c == '_' || c.is_alphabetic() => {
                    let mut k = i;
                    while k < n && (self.c[k] == '_' || self.c[k].is_alphanumeric()) {
                        k += 1;
                    }
                    let w: String = self.c[i..k].iter().collect::<String>().to_ascii_lowercase();
                    if matches!(self.at(k), Some('\'' | '"')) && PREFIXES.contains(&w.as_str()) {
                        i = self.string(i, k, &w)?;
                    } else {
                        i = k;
                    }
                    continue;
                }
                c if c.is_ascii_digit() => {
                    let mut k = i;
                    while k < n && (self.c[k] == '_' || self.c[k] == '.' || self.c[k].is_alphanumeric()) {
                        k += 1;
                    }
                    i = k;
                    continue;
                }
                '(' | '[' | '{' => depth += 1,
                '}' if field && depth == 0 => return Ok((i, Stop::Brace)),
                ')' | ']' | '}' => depth -= 1,
                ':' if field && depth == 0 => return Ok((i, Stop::Colon)),
                '!' if field && depth == 0 && self.at(i + 1) != Some('=') => return Ok((i, Stop::Bang)),
                _ => {}
            }
            i += 1;
        }
        if field { Err(()) } else { Ok((n, Stop::End)) }
    }
    fn closes(&self, j: usize, quote: char, triple: bool) -> Option<usize> {
        if self.c[j] != quote {
            return None;
        }
        if !triple {
            return Some(j + 1);
        }
        (self.at(j + 1) == Some(quote) && self.at(j + 2) == Some(quote)).then_some(j + 3)
    }
    /// A string literal (prefix at `start`, quote at `q`): its end.
    fn string(&mut self, start: usize, q: usize, prefix: &str) -> Result<usize, ()> {
        let quote = self.c[q];
        let triple = self.at(q + 1) == Some(quote) && self.at(q + 2) == Some(quote);
        let raw = prefix.contains('r');
        let fmt = prefix.contains('f');
        let mut j = q + if triple { 3 } else { 1 };
        let n = self.c.len();
        loop {
            if j >= n {
                return Err(());
            }
            let ch = self.c[j];
            if ch == '\\' {
                if fmt && !raw && self.at(j + 1) == Some('N') && self.at(j + 2) == Some('{') {
                    let close = self.c[j..].iter().position(|&x| x == '}').ok_or(())?;
                    j += close + 1;
                } else {
                    j += 2;
                }
                continue;
            }
            if ch == '\n' && !triple {
                return Err(());
            }
            if let Some(e) = self.closes(j, quote, triple) {
                if !fmt {
                    self.mark(start, e);
                }
                return Ok(e);
            }
            if fmt && ch == '{' {
                if self.at(j + 1) == Some('{') {
                    j += 2;
                } else {
                    j = self.field(j + 1, quote, triple)?;
                }
                continue;
            }
            j += 1;
        }
    }
    /// A replacement field from just after its `{`: the index after its `}`.
    fn field(&mut self, i: usize, quote: char, triple: bool) -> Result<usize, ()> {
        let (k, stop) = self.code(i, true)?;
        match stop {
            Stop::Brace => Ok(k + 1),
            Stop::Colon => self.spec(k + 1, quote, triple),
            Stop::Bang => match self.at(k + 2) {
                Some(':') => self.spec(k + 3, quote, triple),
                Some('}') => Ok(k + 3),
                _ => Err(()),
            },
            Stop::End => Err(()),
        }
    }
    fn spec(&mut self, mut j: usize, quote: char, triple: bool) -> Result<usize, ()> {
        let n = self.c.len();
        while j < n {
            let ch = self.c[j];
            match ch {
                '{' => {
                    j = self.field(j + 1, quote, triple)?;
                    continue;
                }
                '}' => return Ok(j + 1),
                '\\' => {
                    j += 2;
                    continue;
                }
                '\n' if !triple => return Err(()),
                _ if self.closes(j, quote, triple).is_some() => return Err(()),
                _ => {}
            }
            j += 1;
        }
        Err(())
    }
}

/// `prose_text(text, '.py')`: only comments and strings, everything else blanked (one space per byte, newlines kept).
fn prose_text(text: &str) -> String {
    let c: Vec<char> = text.chars().collect();
    let mut p = Prose { c: &c, keep: vec![false; c.len()] };
    let _ = p.code(0, false);
    let mut out = String::with_capacity(text.len());
    for (ch, k) in c.iter().zip(&p.keep) {
        if *k || *ch == '\n' {
            out.push(*ch);
        } else {
            out.extend(std::iter::repeat_n(' ', ch.len_utf8()));
        }
    }
    out
}

/// The str constants of a token range: adjacent plain string tokens are one constant.
fn str_constants(toks: &[pylex::Token]) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur: Option<(String, bool)> = None;
    for t in toks {
        if let Tk::Str { value, kind, .. } = &t.tk {
            let c = cur.get_or_insert_with(|| (String::new(), true));
            c.0.push_str(value);
            c.1 &= *kind == StrKind::Plain;
        } else if let Some((v, plain)) = cur.take()
            && plain
        {
            out.push(v);
        }
    }
    if let Some((v, true)) = cur {
        out.push(v);
    }
    out
}

/// Whether token `k` ends an atom a call / subscript trailer can follow.
fn atom_end(t: &Tk) -> bool {
    match t {
        Tk::Name(n) => !pyexpr::is_keyword(n) || matches!(n.as_str(), "None" | "True" | "False"),
        Tk::Str { .. } | Tk::Num { .. } => true,
        Tk::Op(o) => matches!(*o, ")" | "]" | "}"),
        Tk::Newline => false,
    }
}

/// The first token of the primary expression that ends at token `end` (attribute chains, calls, subscripts).
fn primary_start(toks: &[pylex::Token], partner: &[usize], end: usize) -> Option<usize> {
    let mut i = end;
    loop {
        let i0 = match &toks[i].tk {
            Tk::Op(")" | "]" | "}") => {
                let p = partner[i];
                if p == usize::MAX {
                    return None;
                }
                p
            }
            Tk::Str { .. } => {
                let mut k = i;
                while k > 0 && matches!(toks[k - 1].tk, Tk::Str { .. }) {
                    k -= 1;
                }
                k
            }
            Tk::Name(_) | Tk::Num { .. } => i,
            _ => return None,
        };
        if i0 == 0 {
            return Some(0);
        }
        let before = &toks[i0 - 1].tk;
        if matches!(toks[i0].tk, Tk::Op("(" | "[")) && atom_end(before) {
            i = i0 - 1;
            continue;
        }
        if matches!(before, Tk::Op(".")) && i0 >= 2 && matches!(toks[i0].tk, Tk::Name(_)) {
            i = i0 - 2;
            continue;
        }
        return Some(i0);
    }
}

/// `fixture_paths(text, '.py')`: the literal destinations of fixture-writing calls (`x.put('a')`, `x.write('a')`,
/// `(root / 'a').write_text(...)` / `write_bytes` / `mkdir`, `x.task('a')`) and `REFCHECK_FIXTURES = {...}`.
fn fixture_paths(text: &str) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    let Ok(lx) = pylex::lex(text) else { return out };
    let (t, partner) = (&lx.toks, &lx.partner);
    for k in 2..t.len() {
        let (Tk::Op("("), Tk::Name(attr), Tk::Op(".")) = (&t[k].tk, &t[k - 1].tk, &t[k - 2].tk) else { continue };
        let close = partner[k];
        if close == usize::MAX {
            continue;
        }
        // ast.Call.args: the positional arguments (a call without one is skipped whatever its name)
        let args = pyexpr::call_args(t, partner, k, close);
        let Some(first) = args.iter().find(|a| matches!(a, Arg::Pos(_) | Arg::Star(_))) else { continue };
        match attr.as_str() {
            "put" | "write" | "task" => {
                if let Arg::Pos(Expr::Str(v)) = first
                    && (attr == "task" || !v.contains('\n'))
                {
                    out.insert(v.clone());
                }
            }
            "write_text" | "write_bytes" | "mkdir" => {
                if k >= 3
                    && let Some(s) = primary_start(t, partner, k - 3)
                {
                    out.extend(str_constants(&t[s..k - 2]));
                }
            }
            _ => {}
        }
    }
    // REFCHECK_FIXTURES = {'a', 'b'}: ast.literal_eval of a display of plain strings
    for k in 0..t.len().saturating_sub(2) {
        let (Tk::Name(n), Tk::Op("=")) = (&t[k].tk, &t[k + 1].tk) else { continue };
        if n != "REFCHECK_FIXTURES" {
            continue;
        }
        let open = k + 2;
        if !matches!(t[open].tk, Tk::Op("{" | "[" | "(")) || partner[open] == usize::MAX {
            continue;
        }
        let inner = &t[open + 1..partner[open]];
        let mut vals = Vec::new();
        let mut ok = true;
        for seg in inner.split(|x| x.tk == Tk::Op(",")) {
            if seg.is_empty() {
                continue;
            }
            if seg.iter().all(|x| matches!(x.tk, Tk::Str { kind: StrKind::Plain, .. })) {
                vals.extend(str_constants(seg));
            } else {
                ok = false;
            }
        }
        if ok {
            out.extend(vals);
        }
    }
    out
}

/// `references(text, suffix)`: (line, target) of every reference claim, in position order, once per line.
fn references(text: &str, suffix: &str) -> Vec<(usize, String)> {
    let prose_owned = (suffix == ".py").then(|| prose_text(text));
    let prose: Vec<&str> = py::splitlines(prose_owned.as_deref().unwrap_or(text));
    let include = re!(r#"^\s*[#%]include\s+"([^"]+)""#);
    let link = re!(r"\]\(([^)]+)\)");
    let line_no = re!(r":\d+(?::\d+)?$");
    let mut out = Vec::new();
    for (i, line) in py::splitlines(text).into_iter().enumerate() {
        let masked = mask_urls(line);
        let mut found: Vec<(usize, String)> = tokens(&masked);
        if let Some(c) = include.captures(&masked) {
            let g = c.get(1).expect("group");
            found.push((g.start(), g.as_str().to_owned()));
        }
        if let Some(pl) = prose.get(i) {
            found.extend(bare(&mask_urls(pl)));
        }
        if suffix == ".md" {
            for c in link.captures_iter(&masked) {
                let g = c.get(1).expect("group");
                let target = g.as_str().split(' ').next().unwrap_or("");
                let target = target.trim_matches(|c| c == '<' || c == '>');
                if !target.is_empty() && !target.starts_with('#') {
                    found.push((g.start(), target.to_owned()));
                }
            }
        }
        found.sort();
        let mut seen = BTreeSet::new();
        for (pos, target) in found {
            let target = unquote(target.split('#').next().unwrap_or(""));
            let target = line_no.replace(&target, "").into_owned();
            let before = prev(&masked, pos.min(masked.len()));
            if target.chars().any(|c| "*?{}<>$".contains(c)) || before.is_some_and(|c| "*<{$".contains(c)) {
                continue;
            }
            if seen.insert(target.clone()) {
                out.push((i + 1, target));
            }
        }
    }
    out
}

fn skip_dir(rel: &str) -> bool {
    rel.split('/').any(|c| matches!(c, ".git" | "_inputs" | "__pycache__")) || OUTPUT_ROOTS.iter().any(|r| format!("{rel}/").starts_with(r))
}

/// Every file under `dir` (pathlib `rglob('*')`: symlinked files count, symlinked directories are not entered).
fn walk(root: &Path, rel: &str, prune: &dyn Fn(&str) -> bool, out: &mut Vec<(String, PathBuf)>) {
    let dir = if rel.is_empty() { root.to_path_buf() } else { root.join(rel) };
    let Ok(rd) = std::fs::read_dir(&dir) else { return };
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        let r = if rel.is_empty() { name.clone() } else { format!("{rel}/{name}") };
        let Ok(ft) = e.file_type() else { continue };
        let path = e.path();
        if ft.is_dir() {
            if !prune(&r) {
                walk(root, &r, prune, out);
            }
        } else if path.is_file() {
            out.push((r, path));
        }
    }
}

/// The authored files: root `*.md` and every file of src, tools, tests, docs with an authored suffix, outside
/// `docs/codemap/` and `src/gen/`.
fn authored(root: &Path) -> Vec<(String, PathBuf)> {
    let mut all = Vec::new();
    if let Ok(rd) = std::fs::read_dir(root) {
        for e in rd.flatten() {
            let name = e.file_name().to_string_lossy().into_owned();
            let p = e.path();
            // Path.glob('*.md'): a name matching *.md, case-sensitive
            if name.ends_with(".md") && p.is_file() {
                all.push((name, p));
            }
        }
    }
    for d in ["src", "tools", "tests", "docs"] {
        walk(root, d, &|_| false, &mut all);
    }
    let mut out: BTreeMap<String, PathBuf> = BTreeMap::new();
    for (rel, p) in all {
        let suf = suffix(rel.rsplit('/').next().unwrap_or(&rel)).to_ascii_lowercase();
        if AUTHORED.contains(&suf.as_str())
            && !rel.starts_with("docs/codemap/")
            && !rel.starts_with("src/gen/")
            && !rel.split('/').any(|c| c == "__pycache__")
        {
            out.insert(rel, p);
        }
    }
    out.into_iter().collect()
}

/// `check(root)`: the sorted (file, line, target) of every dangling reference.
///
/// # Errors
/// The root cannot be resolved.
pub fn check(root: &Path) -> Result<Vec<(String, usize, String)>, String> {
    let root = root.canonicalize().map_err(|e| format!("{}: {e}", root.display()))?;
    let mut everything = Vec::new();
    walk(&root, "", &skip_dir, &mut everything);
    let mut basenames: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for (rel, p) in &everything {
        if OUTPUT_ROOTS.iter().any(|r| rel.starts_with(r)) {
            continue;
        }
        let name = rel.rsplit('/').next().unwrap_or(rel).to_owned();
        basenames.entry(name).or_default().push(p.to_string_lossy().replace('\\', "/"));
    }
    let mut findings = BTreeSet::new();
    for (rel, path) in authored(&root) {
        let Ok(text) = py::read_lossy(&path) else { continue };
        let suf = suffix(rel.rsplit('/').next().unwrap_or(&rel));
        let fixtures = if suf == ".py" { fixture_paths(&text) } else { BTreeSet::new() };
        let parent = rel.rfind('/').map_or("", |i| &rel[..i]);
        let src_dir = path.parent().unwrap_or(&root).to_path_buf();
        for (line, target) in references(&text, suf) {
            let slash_t = format!("/{target}");
            if fixtures.contains(&target)
                || fixtures.iter().any(|f| f.ends_with(&slash_t))
                || OUTPUT_ROOTS.iter().any(|r| target.starts_with(r))
            {
                continue;
            }
            let joined = if target.starts_with('/') || parent.is_empty() { target.clone() } else { format!("{parent}/{target}") };
            if GENERATED_OUTPUTS.contains(&normpath(&target).as_str()) || GENERATED_OUTPUTS.contains(&normpath(&joined).as_str()) {
                continue;
            }
            if GENERATED_INCLUDES.contains(&target.as_str()) {
                continue;
            }
            if let Some((head, _)) = target.split_once('/')
                && re!(r"^[A-Z][A-Z_]*$").is_match(head)
            {
                continue;
            }
            if src_dir.join(&target).exists() || root.join(&target).exists() {
                continue;
            }
            if basenames.get(path_name(&target)).is_some_and(|ps| ps.iter().any(|p| p.ends_with(&slash_t))) {
                continue;
            }
            findings.insert((rel.clone(), line, target));
        }
    }
    Ok(findings.into_iter().collect())
}

/// `gate check refs`: (ok, the report lines).
#[must_use]
pub fn report(root: &Path) -> (bool, Vec<String>) {
    match check(root) {
        Err(e) => (false, vec![format!("refcheck: {e}")]),
        Ok(f) => {
            let mut lines: Vec<String> = f.iter().map(|(s, l, t)| format!("{s}:{l}: {t}")).collect();
            lines.push(format!("{} dangling references", f.len()));
            (f.is_empty(), lines)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;

    fn f(s: &str, l: usize, t: &str) -> (String, usize, String) {
        (s.to_owned(), l, t.to_owned())
    }

    /// `urllib.parse.unquote`: only two hex digits decode; `%+1`, `%-1`, `% 1` stay literal (048g review).
    #[test]
    fn unquote_decodes_only_two_hex_digits() {
        assert_eq!(unquote("ga%74e.md"), "gate.md");
        assert_eq!(unquote("a%2Fb"), "a/b");
        for s in ["%+1x", "%-1x", "% 1x", "%g1", "%1", "%"] {
            assert_eq!(unquote(s), s);
        }
        assert_eq!(unquote("%e2%82%acx"), "\u{20ac}x");
        assert_eq!(unquote("%ffx"), "\u{fffd}x");
    }

    #[test]
    fn resolution_and_missing_locations() {
        let t = Tmp::new("ref-res");
        t.put("src/ok.c", "#include \"parts/ok.h\"\n");
        t.put("src/parts/ok.h", "/* interface */\n");
        t.put("docs/guide.md", "# Guide\n");
        t.put("docs/sub/note.md", "[Guide](../guide.md#section) and `src/ok.c:1`.\n");
        t.put("README.md", "`docs/guide.md`\n`docs/missing.md` and src/missing.c:7\n");
        assert_eq!(check(&t.0).unwrap(), vec![f("README.md", 2, "docs/missing.md"), f("README.md", 2, "src/missing.c")]);
        t.put("docs/missing.md", "# Found\n");
        t.put("src/missing.c", "/* found */\n");
        assert_eq!(check(&t.0).unwrap(), vec![]);
    }

    #[test]
    fn unfamiliar_nested_path_and_bare_document() {
        let t = Tmp::new("ref-bare");
        t.put("README.md", "odd/nested/missing.md and missing.md\n");
        assert_eq!(check(&t.0).unwrap(), vec![f("README.md", 1, "missing.md"), f("README.md", 1, "odd/nested/missing.md")]);
    }

    #[test]
    fn explicit_non_repository_references() {
        let t = Tmp::new("ref-ext");
        t.put(
            "README.md",
            "https://example.invalid/docs/missing.md\n/opt/local/docs/missing.md\nC:\\local\\missing.md\n\
             `builds/output.json`, `telemetry/output.json`, `docs/modules/*.md`\n[section](#section)",
        );
        t.put("docs/codemap/snapshot.md", "`src/absent.c`\n");
        assert_eq!(check(&t.0).unwrap(), vec![]);
    }

    #[test]
    fn fixtures_do_not_hide_unrelated_missing_references() {
        let t = Tmp::new("ref-fix");
        t.put(
            "tools/sample.py",
            "self.put('fixtures/made.md', '# Fixture\\n')\nreference = 'fixtures/made.md'\nreference = 'docs/not-a-fixture.md'\n\
             (root / 'README.md').write_text('src/absent.c')\nREFCHECK_FIXTURES = {'x/listed.md'}\nreference = 'x/listed.md'\n",
        );
        assert_eq!(check(&t.0).unwrap(), vec![f("tools/sample.py", 3, "docs/not-a-fixture.md"), f("tools/sample.py", 4, "src/absent.c")]);
    }

    #[test]
    fn python_attributes_are_not_filenames_and_the_report() {
        let t = Tmp::new("ref-attr");
        t.put("tools/sample.py", "decoder.md = None\nx = f'{y}/a.md' # see `gone.py`\n");
        let (ok, lines) = report(&t.0);
        assert!(!ok);
        assert_eq!(lines, vec!["tools/sample.py:2: gone.py", "1 dangling references"]);
        t.put("tools/sample.py", "decoder.md = None\n");
        assert_eq!(report(&t.0), (true, vec!["0 dangling references".to_owned()]));
        t.put("README.md", "[missing](docs/missing.md)\n");
        assert_eq!(report(&t.0), (false, vec!["README.md:1: docs/missing.md".to_owned(), "1 dangling references".to_owned()]));
    }

    #[test]
    fn only_the_known_generated_bundle_is_allowed() {
        let t = Tmp::new("ref-gen");
        t.put("docs/guide.md", "[map](codemap/map.html)\n[typo](codemap/map-typo.html)\n");
        assert_eq!(check(&t.0).unwrap(), vec![f("docs/guide.md", 2, "codemap/map-typo.html")]);
    }

    #[test]
    fn suffix_match_anywhere_in_the_tree_and_placeholders() {
        let t = Tmp::new("ref-suffix");
        t.put("gate/deep/b/c.json", "{}\n");
        t.put("docs/a.md", "see b/c.json, FOO/bar.md, `x/*.md`, *docs/gone.md and docs/gone.md:3:4\n");
        assert_eq!(check(&t.0).unwrap(), vec![f("docs/a.md", 1, "docs/gone.md")]);
    }

    #[test]
    fn prose_keeps_comments_and_strings_only() {
        let p = prose_text("a = 'x.md' # c.md\nb = f'{q[\"k.md\"]}z.md' + \"\"\"\nm.md\"\"\"\n");
        assert_eq!(p, "    'x.md' # c.md\n         \"k.md\"          \"\"\"\nm.md\"\"\"\n");
    }
}
