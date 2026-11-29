//! fragcheck (was `tools/ctx/fragcheck.py`): the read-only fragmentation gate between two committed trees. On the
//! code map index (`codemap::index`) of each side it reports a new function whose normalized body equals another's
//! (FAIL `exact_duplicate`), a new helper whose name stem or purpose group matches an existing one (WARN
//! `helper_reimplementation`), a new or grown static buffer / allocation / render target (WARN `new_resource`; FAIL
//! above 64 KB unless newly added docs text names it), a GPU push or report outside a `gown_begin/end` region of
//! src/gpu_own.c or a raw report (FAIL `gpu_own`), and a module whose files changed while its living doc did not
//! (WARN `living_doc_stale`). Exit 0 OK, 1 WARN, 2 FAIL; nothing is written.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fmt::Write as _;
use std::io::{Read as _, Write as _};
use std::path::Path;
use std::process::{Command, Stdio};

use codemap::index::{self, Index, Kind, Res, Sym};
use codemap::py;
use codemap::reports::{category, normalized_body, stem};
use codemap::sizes::Sizes;
use sha2::{Digest, Sha256};

use crate::difflib::{Matcher, str_ratio};
use crate::util::re;

const LIMIT: i128 = 64 * 1024;
const LIVE: &str = "docs/modules/";

fn git(root: &Path, args: &[&str]) -> Result<Vec<u8>, String> {
    let o = Command::new("git").arg("-C").arg(root).args(args).stdin(Stdio::null()).output().map_err(|e| format!("git: {e}"))?;
    if o.status.success() { Ok(o.stdout) } else { Err(String::from_utf8_lossy(&o.stderr).trim().to_owned()) }
}

fn suffix(name: &str) -> &str {
    match name.rfind('.') {
        Some(i) if i > 0 && i + 1 < name.len() => &name[i..],
        _ => "",
    }
}

/// Whether `rel` is a fragcheck source: src C / asm (not under a `gen` directory), Python directly in tools/,
/// tools/ctx/ or tests/, builds/*.map, docs Markdown, any RESOURCES.md.
fn wanted(rel: &str) -> bool {
    let (parent, name) = rel.rsplit_once('/').unwrap_or(("", rel));
    let suf = suffix(name);
    (rel.starts_with("src/") && matches!(suf, ".c" | ".h" | ".asm") && !rel.split('/').any(|c| c == "gen"))
        || (matches!(parent, "tools" | "tools/ctx" | "tests") && suf == ".py")
        || (parent == "builds" && suf == ".map")
        || (rel.starts_with("docs/") && suf == ".md")
        || name == "RESOURCES.md"
}

/// `tree(root, ref)`: the commit id and its fragcheck sources (UTF-8, invalid bytes replaced, newlines as stored).
///
/// # Errors
/// The ref names no commit, or git fails.
pub fn tree(root: &Path, rev: &str) -> Result<(String, BTreeMap<String, String>), String> {
    let oid = String::from_utf8_lossy(&git(root, &["rev-parse", "--verify", "--end-of-options", &format!("{rev}^{{commit}}")])?)
        .trim()
        .to_owned();
    let listing = git(root, &["ls-tree", "-rz", "--name-only", &oid])?;
    let paths: Vec<String> = listing
        .split(|b| *b == 0)
        .filter(|p| !p.is_empty())
        .map(|p| String::from_utf8_lossy(p).into_owned())
        .filter(|p| wanted(p))
        .collect();
    let mut child = Command::new("git")
        .arg("-C")
        .arg(root)
        .args(["cat-file", "--batch"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("git cat-file: {e}"))?;
    let mut stdin = child.stdin.take().ok_or("git cat-file: no stdin")?;
    let mut req = String::new();
    for p in &paths {
        let _ = writeln!(req, "{oid}:{p}");
    }
    let writer = std::thread::spawn(move || {
        let _ = stdin.write_all(req.as_bytes());
    });
    let mut out = Vec::new();
    child.stdout.take().ok_or("git cat-file: no stdout")?.read_to_end(&mut out).map_err(|e| format!("git cat-file: {e}"))?;
    let _ = writer.join();
    let _ = child.wait();
    let mut sources = BTreeMap::new();
    let mut at = 0usize;
    for p in &paths {
        let nl = out[at..].iter().position(|b| *b == b'\n').ok_or("git cat-file: short output")? + at;
        let head = String::from_utf8_lossy(&out[at..nl]).into_owned();
        let size: usize = head.rsplit(' ').next().and_then(|s| s.parse().ok()).ok_or_else(|| format!("git cat-file: {head}"))?;
        let body = &out[nl + 1..nl + 1 + size];
        sources.insert(p.clone(), String::from_utf8_lossy(body).into_owned());
        at = nl + 1 + size + 1;
    }
    Ok((oid, sources))
}

/// `added_notes(base, head)`: (file, line, text) of each docs / RESOURCES.md line the head adds or replaces.
fn added_notes(base: &BTreeMap<String, String>, head: &BTreeMap<String, String>) -> Vec<(String, usize, String)> {
    let mut out = Vec::new();
    for (rel, text) in head {
        let name = rel.rsplit('/').next().unwrap_or(rel);
        if !(rel.starts_with("docs/") || name == "RESOURCES.md") {
            continue;
        }
        let before: Vec<&str> = base.get(rel).map_or_else(Vec::new, |t| py::splitlines(t));
        let after: Vec<&str> = py::splitlines(text);
        for (op, _, _, start, end) in Matcher::new(&before, &after, false).opcodes() {
            if op == "insert" || op == "replace" {
                out.extend((start..end).map(|i| (rel.clone(), i + 1, after[i].to_owned())));
            }
        }
    }
    out
}

/// One finding.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Finding {
    pub level: &'static str,
    pub rule: &'static str,
    pub file: String,
    pub line: usize,
    pub name: String,
    pub message: String,
    /// (file, line, name) of the existing peer
    pub existing: Option<(String, usize, String)>,
    pub size_bytes: Option<i128>,
}

/// `living_doc_findings`: WARN when a module's files changed and its living doc (present at head) did not.
/// No modules.json at head: no findings. A modules.json that is not a JSON object of glob lists fails closed (Python
/// returned no findings for bad JSON and crashed on a list); a glob given as one string is matched character by
/// character, as Python's `for g in globs` did (so it warns).
fn living_doc(root: &Path, base: &str, head: &str, head_sources: &BTreeMap<String, String>) -> Result<Vec<Finding>, String> {
    let Ok(text) = git(root, &["show", &format!("{head}:{LIVE}modules.json")]) else { return Ok(vec![]) };
    let modules = match serde_json::from_slice::<serde_json::Value>(&text) {
        Ok(serde_json::Value::Object(m)) => m,
        Ok(_) => return Err(format!("{LIVE}modules.json is not an object of module -> glob list")),
        Err(e) => return Err(format!("{LIVE}modules.json: {e}")),
    };
    let mut globs_of: BTreeMap<&String, Vec<String>> = BTreeMap::new();
    for (module, v) in &modules {
        let globs = match v {
            serde_json::Value::String(s) => s.chars().map(String::from).collect(),
            serde_json::Value::Array(a) => a
                .iter()
                .map(|g| {
                    g.as_str().map(str::to_owned).ok_or_else(|| format!("{LIVE}modules.json: module {module}: a glob that is not a string"))
                })
                .collect::<Result<_, _>>()?,
            _ => return Err(format!("{LIVE}modules.json: module {module}: globs are not a list")),
        };
        globs_of.insert(module, globs);
    }
    let changed: Vec<String> = git(root, &["diff", "--name-only", "--no-renames", "-z", base, head])
        .map(|o| o.split(|b| *b == 0).filter(|p| !p.is_empty()).map(|p| String::from_utf8_lossy(p).into_owned()).collect())
        .unwrap_or_default();
    let mut out = Vec::new();
    for (module, globs) in globs_of {
        let doc = format!("{LIVE}{module}.md");
        if !head_sources.contains_key(&doc) || changed.contains(&doc) {
            continue;
        }
        let hits: Vec<&String> = changed.iter().filter(|c| globs.iter().any(|g| index::fnmatch(c, g))).collect();
        if let Some(first) = hits.first() {
            out.push(Finding {
                level: "WARN",
                rule: "living_doc_stale",
                file: (*first).clone(),
                line: 1,
                name: module.clone(),
                message: format!(
                    "{} changed file(s) match module {module} but {doc} is not updated (e.g. {})",
                    hits.len(),
                    hits.iter().take(3).map(|s| s.as_str()).collect::<Vec<_>>().join(", ")
                ),
                existing: None,
                size_bytes: None,
            });
        }
    }
    Ok(out)
}

fn body_hash(s: &Sym) -> String {
    Sha256::digest(normalized_body(s).as_bytes()).iter().fold(String::new(), |mut o, b| {
        let _ = write!(o, "{b:02x}");
        o
    })
}

/// `param_types(s)`: 'u32 a, u32 b' -> 'u32,u32'; None when the signature has no parentheses.
fn param_types(s: &Sym) -> Option<String> {
    let sig = &s.signature;
    let (open, close) = (sig.find('(')?, sig.rfind(')')?);
    if close < open + 1 {
        // Python slices an empty / reversed range to ''
        return Some(String::new());
    }
    let inner = &sig[open + 1..close];
    if py::strip(inner).is_empty() {
        return Some(String::new());
    }
    let tail = re!(r"\s*\b\w+\s*$");
    Some(
        inner
            .split(',')
            .map(|p| {
                let p = py::strip(p);
                let t = tail.replace(p, "").replace(' ', "");
                if t.is_empty() { p.to_owned() } else { t }
            })
            .collect::<Vec<_>>()
            .join(","),
    )
}

fn same_params(a: &Sym, b: &Sym) -> bool {
    match (param_types(a), param_types(b)) {
        (Some(x), Some(y)) => x == y,
        _ => true,
    }
}

/// `new_items(base, head, key)`: the head items a multiset subtraction of the base leaves, in head order.
fn new_items<'h, T, K: Ord>(base: &[T], head: &'h [T], key: impl Fn(&T) -> K) -> Vec<&'h T> {
    let mut remaining: BTreeMap<K, usize> = BTreeMap::new();
    for b in base {
        *remaining.entry(key(b)).or_default() += 1;
    }
    head.iter()
        .filter(|h| {
            if let Some(n) = remaining.get_mut(&key(h)).filter(|n| **n > 0) {
                *n -= 1;
                false
            } else {
                true
            }
        })
        .collect()
}

type ResKey = (String, String, String, String, String, String);

fn resource_key(r: &Res, ix: &Index) -> ResKey {
    let enclosing =
        ix.symbols.iter().find(|s| s.file == r.file && s.line <= r.line && r.line <= s.end).map_or_else(String::new, |s| s.name.clone());
    (r.file.clone(), enclosing, r.name.clone(), r.kind.clone(), r.flavour.clone(), r.size.split_whitespace().collect())
}

/// `gate_resources(index)`: named storage plus every allocation call site.
fn gate_resources(ix: &Index) -> Vec<&Res> {
    ix.resources.iter().filter(|r| !r.kind.starts_with("allocation")).chain(ix.sites.iter()).collect()
}

fn resource_kind(r: &Res) -> &'static str {
    if re!(r"(?i)Create(?:Tex|RenderTarget|DepthStencilSurface|ImageSurface)").is_match(&r.kind) {
        return "render target";
    }
    if r.kind.starts_with("allocation") {
        return "allocation";
    }
    if r.kind.contains("target") || re!(r"(?i)gsurf|surface|target").is_match(r.typ.as_deref().unwrap_or("")) {
        return "render target";
    }
    "static buffer"
}

/// One GPU push / report site.
#[derive(Debug, Clone)]
struct Site {
    file: String,
    line: usize,
    name: String,
    function: String,
    flavour: String,
    expression: String,
    owned: bool,
    raw: bool,
}

/// The sort key of the nearest existing resource: (|size difference|, -name ratio, file, line).
type NearKey = (Option<i128>, f64, String, usize);

/// Python's `close_at(text, start)` with `start` possibly -1 (`str.find` failed): Python then reads `text[-1]` first.
fn close_from(text: &str, start: Option<usize>) -> Option<usize> {
    if let Some(s) = start {
        return Some(index::close_at(text, s, b'(', b')'));
    }
    // range(-1, len): the last char, then the text from 0
    let b = text.as_bytes();
    let mut depth = 0i64;
    let order = b.len().checked_sub(1).into_iter().chain(0..b.len());
    for i in order {
        if b[i] == b'(' {
            depth += 1;
        } else if b[i] == b')' {
            depth -= 1;
            if depth == 0 {
                return Some(i);
            }
        }
    }
    b.len().checked_sub(1)
}

/// The `n` chars before byte offset `p`.
fn chars_before(s: &str, p: usize, n: usize) -> &str {
    let start = s[..p].char_indices().rev().nth(n.saturating_sub(1)).map_or(0, |(i, _)| i);
    if n == 0 { &s[p..p] } else { &s[start..p] }
}

/// `gpu_sites(index)`: every push / report call with whether a matching local gown_begin/end span owns it.
fn gpu_sites(ix: &Index) -> Vec<Site> {
    let regions: BTreeSet<&str> = ix.regions.iter().filter(|(_, p)| p.file == "src/gpu_own.c").map(|(n, _)| n.as_str()).collect();
    let mut raw_aliases: BTreeSet<String> =
        ["GO_VISENT", "GS_VIS_ENTRY", "D3D_GETREPORT", "GET_REPORT"].iter().map(|s| (*s).to_owned()).collect();
    for f in ix.files.values() {
        for c in re!(r"(?mi)^\s*#define\s+(\w+)[^\n]*0x181080[uUlL]*\b").captures_iter(&f.text) {
            raw_aliases.insert(c[1].to_owned());
        }
    }
    let mut syms: Vec<Sym> = ix.symbols.clone();
    for (rel, f) in &ix.files {
        if !(rel.ends_with(".c") || rel.ends_with(".h")) {
            continue;
        }
        let clean = index::masked(&f.text);
        for c in re!(r"(?m)^\s*#define[ \t]+(\w+)(?:\([^\n]*?\))?[ \t]+((?:[^\n]*\\\n)*[^\n]*)").captures_iter(&clean) {
            let g2 = c.get(2).expect("group");
            let line = clean[..g2.start()].matches('\n').count() + 1;
            if ix.symbols.iter().any(|s| &s.file == rel && s.line <= line && line <= s.end) {
                continue;
            }
            syms.push(Sym {
                name: c[1].to_owned(),
                kind: Kind::Func,
                file: rel.clone(),
                line,
                end: line,
                signature: String::new(),
                body: g2.as_str().to_owned(),
                raw_body: None,
                body_line: Some(line),
                flavour: f.conditions.get(line - 1).cloned().unwrap_or_default(),
                exported: false,
                summary: String::new(),
                calls: vec![],
                reads: vec![],
                writes: vec![],
                addresses: vec![],
                phases: vec![],
                regions: vec![],
                visible: 0,
                maps: vec![],
            });
        }
    }
    let push = re!(r"^(?:push_(?:begin|emit|hdr|end|packet|data|kick)|PUSH_(?:EMIT|HDR|HDR_NI|MAKESPACE|PUT)|gown_report)$");
    let mut out = Vec::new();
    for s in &syms {
        if !matches!(s.kind, Kind::Func | Kind::Label) || s.file == "src/gpu_own.c" {
            continue;
        }
        let asm = s.kind == Kind::Label;
        let body = &s.body;
        let mut calls: Vec<(String, usize, usize)> = if asm {
            index::asm_calls(body)
        } else {
            index::call_re()
                .captures_iter(body)
                .map(|c| (c[1].to_owned(), c.get(0).expect("m").start(), c.get(0).expect("m").end()))
                .collect()
        };
        if !asm {
            calls.extend(re!(r"(?i)\b0x181080[uUlL]*\s*\)+\s*\(").find_iter(body).map(|m| ("0x181080".to_owned(), m.start(), m.end())));
            calls.extend(
                re!(r"\bPUSH_PUT\s*=")
                    .find_iter(body)
                    .filter(|m| !body[m.end()..].starts_with('='))
                    .map(|m| ("PUSH_PUT".to_owned(), m.start(), m.end())),
            );
            calls.sort_by_key(|c| c.1);
        }
        let mut spans: Vec<(usize, usize)> = Vec::new();
        let mut opened: Option<(usize, Option<String>)> = None;
        for (name, begin, end) in &calls {
            let name = name.strip_prefix("OCC_").unwrap_or(name);
            if name != "gown_begin" && name != "gown_end" {
                continue;
            }
            let args = if asm {
                chars_before(body, *begin, 120)
            } else {
                let close = index::close_at(body, end - 1, b'(', b')');
                if close >= *end { &body[*end..close] } else { "" }
            };
            let region = re!(r"\bGOR_\w+").find_iter(args).last().map(|m| m.as_str().to_owned());
            if name == "gown_begin" {
                opened = Some((*begin, region));
            } else if let Some((b, r)) = opened.take()
                && region == r
                && region.as_deref().is_some_and(|x| regions.contains(x))
            {
                spans.push((b, *end));
            }
        }
        for (name, begin, _) in &calls {
            let callee = name.strip_prefix("OCC_").unwrap_or(name);
            let raw = raw_aliases.contains(callee) || matches!(callee.to_lowercase().as_str(), "0x181080" | "181080h");
            if !(raw || push.is_match(callee)) {
                continue;
            }
            let owned = spans.iter().any(|(a, b)| a < begin && begin < b);
            let expression = if asm {
                let stop = body[*begin..].find('\n').map_or(body.len(), |i| begin + i);
                &body[*begin..stop]
            } else {
                let opening = body[*begin..].find('(').map(|i| begin + i);
                match close_from(body, opening) {
                    Some(c) if c + 1 > *begin => &body[*begin..(c + 1).min(body.len())],
                    _ => "",
                }
            };
            out.push(Site {
                file: s.file.clone(),
                line: s.body_line.unwrap_or(s.line) + body[..*begin].matches('\n').count(),
                name: callee.to_owned(),
                function: s.name.clone(),
                flavour: s.flavour.clone(),
                expression: expression.split_whitespace().collect(),
                owned,
                raw,
            });
        }
    }
    out
}

/// `compare(base, head, notes, extra)`: every finding, sorted FAIL first, then by file, line, rule and name.
#[must_use]
#[allow(clippy::too_many_lines)]
pub fn compare(base: &Index, head: &Index, notes: &[(String, usize, String)], extra: Vec<Finding>) -> Vec<Finding> {
    let mut findings = extra;
    let peer_of = |p: &Sym| Some((p.file.clone(), p.line, p.name.clone()));
    let old: Vec<&Sym> = base.symbols.iter().filter(|s| s.kind == Kind::Func).collect();
    let funcs: Vec<&Sym> = head.symbols.iter().filter(|s| s.kind == Kind::Func).collect();
    let fh: Vec<String> = funcs.iter().map(|s| body_hash(s)).collect();
    let oh: Vec<String> = old.iter().map(|s| body_hash(s)).collect();
    let mut hashes: HashMap<&str, Vec<usize>> = HashMap::new();
    for (i, h) in fh.iter().enumerate() {
        hashes.entry(h.as_str()).or_default().push(i);
    }
    // new_items over head indices (head order, object identity kept)
    let new_by = |key: &dyn Fn(&Sym, &str) -> String| -> Vec<usize> {
        let mut remaining: HashMap<String, usize> = HashMap::new();
        for (i, o) in old.iter().enumerate() {
            *remaining.entry(key(o, &oh[i])).or_default() += 1;
        }
        let mut out = Vec::new();
        for (i, s) in funcs.iter().enumerate() {
            match remaining.get_mut(&key(s, &fh[i])).filter(|n| **n > 0) {
                Some(n) => *n -= 1,
                None => out.push(i),
            }
        }
        out
    };
    let id_key = |s: &Sym| format!("{}\u{0}{}\u{0}{}", s.file, s.name, s.flavour);
    for i in new_by(&|s, h| format!("{}\u{0}{h}", id_key(s))) {
        let s = funcs[i];
        let peer = hashes[fh[i].as_str()].iter().map(|&j| funcs[j]).find(|p| {
            !std::ptr::eq(*p, s) && (p.file.as_str(), p.name.as_str()) != (s.file.as_str(), s.name.as_str()) && same_params(p, s)
        });
        if let Some(p) = peer {
            findings.push(Finding {
                level: "FAIL",
                rule: "exact_duplicate",
                file: s.file.clone(),
                line: s.line,
                name: s.name.clone(),
                message: "same normalized body hash".into(),
                existing: peer_of(p),
                size_bytes: None,
            });
        }
    }
    let old_ids: BTreeSet<String> = old.iter().map(|o| id_key(o)).collect();
    let existing: Vec<&Sym> = funcs.iter().filter(|s| old_ids.contains(&id_key(s))).copied().collect();
    let ex_stem: Vec<String> = existing.iter().map(|p| stem(&p.name)).collect();
    let ex_cat: Vec<&str> = existing.iter().map(|p| category(p)).collect();
    for i in new_by(&|s, _| id_key(s)) {
        let s = funcs[i];
        let sid = id_key(s);
        let st = stem(&s.name);
        let group = category(s);
        let peers: Vec<usize> = (0..existing.len()).filter(|&k| id_key(existing[k]) != sid).collect();
        let stems: Vec<usize> = peers.iter().copied().filter(|&k| ex_stem[k] == st).collect();
        let purposes: Vec<usize> = peers.iter().copied().filter(|&k| group != "subsystem helpers" && ex_cat[k] == group).collect();
        if stems.is_empty() && purposes.is_empty() {
            continue;
        }
        let pool = if stems.is_empty() { &purposes } else { &stems };
        // max(): the first of the best ratios
        let mut best: Option<(usize, f64)> = None;
        for &k in pool {
            let r = str_ratio(&s.name, &existing[k].name);
            if best.is_none_or(|(_, b)| r > b) {
                best = Some((k, r));
            }
        }
        let p = existing[best.expect("a peer").0];
        findings.push(Finding {
            level: "WARN",
            rule: "helper_reimplementation",
            file: s.file.clone(),
            line: s.line,
            name: s.name.clone(),
            message: if stems.is_empty() { format!("purpose group {group}") } else { format!("name stem {st}") },
            existing: peer_of(p),
            size_bytes: None,
        });
    }
    let (sizes, base_sizes) = (Sizes::new(head), Sizes::new(base));
    let old_res = gate_resources(base);
    let old_keys: Vec<ResKey> = old_res.iter().map(|r| resource_key(r, base)).collect();
    let old_sizes: Vec<Option<i128>> = old_res.iter().map(|r| base_sizes.resource(r)).collect();
    let mut remaining: HashMap<(ResKey, Option<i128>), i64> = HashMap::new();
    for (k, s) in old_keys.iter().zip(&old_sizes) {
        *remaining.entry((k.clone(), *s)).or_default() += 1;
    }
    let mut additions: Vec<(&Res, ResKey, Option<i128>)> = Vec::new();
    for r in gate_resources(head) {
        let key = (resource_key(r, head), sizes.resource(r));
        match remaining.get_mut(&key).filter(|n| **n > 0) {
            Some(n) => *n -= 1,
            None => additions.push((r, key.0, key.1)),
        }
    }
    let trunc = |k: &ResKey| (k.0.clone(), k.1.clone(), k.2.clone(), k.3.clone(), k.4.clone());
    for (r, rkey, size) in additions {
        let kind = resource_kind(r);
        let prior = (0..old_res.len())
            .find(|&i| remaining.get(&(old_keys[i].clone(), old_sizes[i])).is_some_and(|n| *n > 0) && trunc(&old_keys[i]) == trunc(&rkey));
        if let Some(i) = prior {
            let old_size = old_sizes[i];
            *remaining.entry((old_keys[i].clone(), old_size)).or_default() -= 1;
            if let (Some(s), Some(o)) = (size, old_size)
                && s <= o
            {
                continue;
            }
        }
        // nearest: min over (|size difference| or inf, -name ratio, file, line), the first of the least
        let mut nearest: Option<(usize, NearKey)> = None;
        for (i, p) in old_res.iter().enumerate() {
            if resource_kind(p) != kind {
                continue;
            }
            let d = match (old_sizes[i], size) {
                (Some(n), Some(s)) => Some((n - s).abs()),
                _ => None,
            };
            let key = (d, -str_ratio(&r.name, &p.name), p.file.clone(), p.line);
            let less = |a: &NearKey, b: &NearKey| {
                // an unknown difference is Python's float('inf'): after every known one
                let first = match (a.0, b.0) {
                    (Some(x), Some(y)) => x.cmp(&y),
                    (Some(_), None) => std::cmp::Ordering::Less,
                    (None, Some(_)) => std::cmp::Ordering::Greater,
                    (None, None) => std::cmp::Ordering::Equal,
                };
                first.then(a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal)).then(a.2.cmp(&b.2)).then(a.3.cmp(&b.3))
                    == std::cmp::Ordering::Less
            };
            if nearest.as_ref().is_none_or(|(_, b)| less(&key, b)) {
                nearest = Some((i, key));
            }
        }
        let name = r.name.rsplit(" result in ").next().unwrap_or(&r.name);
        let note = notes.iter().find(|(_, _, text)| word_in(text, name)).map(|(f, l, _)| format!("{f}:{l}"));
        let level = if size.is_some_and(|s| s > LIMIT) && note.is_none() { "FAIL" } else { "WARN" };
        let lower_bound = r.size.starts_with("dimensions/") && size.is_some();
        let mut message = format!(
            "{}{kind}; size={}",
            if prior.is_some() { "grown " } else { "new " },
            size.map_or_else(|| "unknown".to_owned(), |s| format!("{}{s} B", if lower_bound { ">=" } else { "" }))
        );
        let formula = if r.size.is_empty() { format!("sizeof({})", r.typ.as_deref().unwrap_or("unknown")) } else { r.size.clone() };
        let _ = write!(message, " ({formula})");
        if level == "FAIL" {
            message.push_str("; >64 KB without added resource notes");
        }
        if let Some(n) = &note {
            let _ = write!(message, "; noted {n}");
        }
        findings.push(Finding {
            level,
            rule: "new_resource",
            file: r.file.clone(),
            line: r.line,
            name: r.name.clone(),
            message,
            existing: nearest.map(|(i, _)| (old_res[i].file.clone(), old_res[i].line, old_res[i].name.clone())),
            size_bytes: size,
        });
    }
    let site_key = |s: &Site| (s.file.clone(), s.function.clone(), s.flavour.clone(), s.expression.clone(), s.owned, s.raw);
    let (bs, hs) = (gpu_sites(base), gpu_sites(head));
    for s in new_items(&bs, &hs, site_key) {
        if s.raw || !s.owned {
            findings.push(Finding {
                level: "FAIL",
                rule: "gpu_own",
                file: s.file.clone(),
                line: s.line,
                name: s.name.clone(),
                message: if s.raw { "raw report must use gown_report" } else { "GPU push/report outside a known gown_begin/end region" }
                    .into(),
                existing: None,
                size_bytes: None,
            });
        }
    }
    findings
        .sort_by(|a, b| (a.level != "FAIL", &a.file, a.line, a.rule, &a.name).cmp(&(b.level != "FAIL", &b.file, b.line, b.rule, &b.name)));
    findings
}

/// `re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text)`.
fn word_in(text: &str, name: &str) -> bool {
    let mut from = 0;
    while from <= text.len() {
        let Some(i) = text[from..].find(name).map(|i| from + i) else { return false };
        let before = text[..i].chars().next_back();
        let after = text[i + name.len()..].chars().next();
        if !before.is_some_and(py::word) && !after.is_some_and(py::word) {
            return true;
        }
        from = i + text[i..].chars().next().map_or(1, char::len_utf8);
    }
    false
}

/// The result of one comparison.
pub struct Outcome {
    pub base: String,
    pub head: String,
    pub findings: Vec<Finding>,
}

impl Outcome {
    #[must_use]
    pub fn code(&self) -> u8 {
        self.findings.iter().map(|f| if f.level == "FAIL" { 2 } else { 1 }).max().unwrap_or(0)
    }
    #[must_use]
    pub fn status(&self) -> &'static str {
        ["OK", "WARN", "FAIL"][usize::from(self.code())]
    }
    /// `report(result)`: the header line and at most 38 findings.
    #[must_use]
    pub fn report(&self) -> String {
        let count = |l: &str| self.findings.iter().filter(|f| f.level == l).count();
        let mut lines = vec![format!(
            "fragcheck {}: {}..{}; {} fail, {} warn",
            self.status(),
            py::head(&self.base, 12),
            py::head(&self.head, 12),
            count("FAIL"),
            count("WARN")
        )];
        for f in self.findings.iter().take(38) {
            let message = if py::len(&f.message) <= 240 { f.message.clone() } else { format!("{}...", py::head(&f.message, 237)) };
            let mut line = format!("{} {} {}:{} {}: {message}", f.level, f.rule, f.file, f.line, f.name);
            if let Some((file, l, name)) = &f.existing {
                let _ = write!(line, "; existing {name} at {file}:{l}");
            } else if f.rule == "new_resource" {
                line.push_str("; existing same kind: none");
            }
            lines.push(py::squash(&line));
        }
        if self.findings.len() > 38 {
            lines.push(format!("... {} more findings; use --json for the complete report", self.findings.len() - 38));
        }
        lines.join("\n")
    }
}

/// `fragcheck BASE HEAD` in the repository at `root`.
///
/// # Errors
/// A ref names no commit, git fails, or an index does not build (the Python `fragcheck FAIL:` cases).
pub fn run(root: &Path, base: &str, head: &str) -> Result<Outcome, String> {
    let (bo, bsrc) = tree(root, base)?;
    let (ho, hsrc) = tree(root, head)?;
    let bix = index::build(root, Some(&bsrc))?;
    let hix = index::build(root, Some(&hsrc))?;
    let extra = living_doc(root, &bo, &ho, &hsrc)?;
    let findings = compare(&bix, &hix, &added_notes(&bsrc, &hsrc), extra);
    Ok(Outcome { base: bo, head: ho, findings })
}

/// The error line of a failed run.
#[must_use]
pub fn fail_line(e: &str) -> String {
    format!("fragcheck FAIL: {}", py::squash(e))
}

/// The cases of tests/host/test_fragcheck.py (retired in 048g), on synthetic repositories.
#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;

    const SOURCE: &str = "static unsigned char spare[2048], small[128];\n\
        static int old_clamp(int x) { return x < 0 ? 0 : x; }\n\
        static int old_plus(int x) { return x + 1; }\n";

    struct Repo {
        t: Tmp,
        base: String,
        source: String,
    }

    impl Repo {
        fn new(tag: &str) -> Self {
            let t = Tmp::new(&format!("frag-{tag}"));
            let mut r = Repo { t, base: String::new(), source: SOURCE.to_owned() };
            r.git(&["init", "-q"]);
            r.git(&["config", "user.email", "test@example.invalid"]);
            r.git(&["config", "user.name", "Synthetic test"]);
            r.git(&["config", "commit.gpgsign", "false"]);
            r.put("src/core.c", SOURCE);
            r.put("src/gpu_own.c", "#define GOR_TEST 1u\n");
            r.put("docs/RESOURCES.md", "# Resource notes\nFuture cache is reserved.\n");
            r.base = r.commit();
            r
        }
        fn git(&self, args: &[&str]) -> String {
            let o = Command::new("git").arg("-C").arg(&self.t.0).args(args).output().expect("git");
            assert!(o.status.success(), "git {args:?}: {}", String::from_utf8_lossy(&o.stderr));
            String::from_utf8_lossy(&o.stdout).trim().to_owned()
        }
        fn put(&self, rel: &str, text: &str) {
            self.t.put(rel, text);
        }
        fn commit(&self) -> String {
            self.git(&["add", "."]);
            self.git(&["commit", "-qm", "Synthetic fixture", "--allow-empty"]);
            self.git(&["rev-parse", "HEAD"])
        }
        fn rebase(&mut self, source: String) {
            self.put("src/core.c", &source);
            self.source = source;
            self.base = self.commit();
        }
        fn change(&self, code: &str) -> String {
            self.put("src/core.c", &format!("{}{code}", self.source));
            self.commit()
        }
        fn run(&self) -> Outcome {
            run(&self.t.0, &self.base, "HEAD").expect("fragcheck runs")
        }
    }

    const NONE: Vec<&Finding> = Vec::new();

    fn rule<'a>(o: &'a Outcome, rule: &str) -> Vec<&'a Finding> {
        o.findings.iter().filter(|f| f.rule == rule).collect()
    }

    #[test]
    fn unchanged_and_dirty_worktree_are_ignored_and_no_files_written() {
        let r = Repo::new("dirty");
        r.put("src/core.c", &format!("{SOURCE}static char huge[999999];\n"));
        let list = || {
            let mut v: Vec<String> = r.git(&["status", "--porcelain", "--ignored", "-uall"]).lines().map(str::to_owned).collect();
            v.sort();
            v
        };
        let before = list();
        assert_eq!(r.run().status(), "OK");
        assert_eq!(before, list());
    }

    #[test]
    fn duplicates_fail_across_comments_spacing_and_long_bodies() {
        let mut r = Repo::new("dup");
        let long: Vec<String> = (0..150).map(|i| format!("x += {i};")).collect();
        let long = long.join(" ");
        r.rebase(format!("{SOURCE}int old_long(int x) {{ {long} return x; }}\n"));
        r.change(&format!("int new_plus(int x) {{ /* copy */ return x+1; }}\nint new_long(int x) {{ {long} return x; }}\n"));
        let o = r.run();
        assert_eq!(o.code(), 2);
        let names: BTreeSet<&str> = rule(&o, "exact_duplicate").iter().map(|f| f.name.as_str()).collect();
        assert_eq!(names, BTreeSet::from(["new_plus", "new_long"]));
        // a changed existing function can introduce a duplicate
        let r = Repo::new("dup2");
        r.put("src/core.c", &SOURCE.replace("x < 0 ? 0 : x", "x + 1"));
        r.commit();
        assert_ne!(rule(&r.run(), "exact_duplicate"), NONE);
    }

    #[test]
    fn literals_stay_distinct_and_old_duplicates_are_not_repeated() {
        let mut r = Repo::new("lit");
        r.change("int first(void) { return consume(\"hello world\"); }\nint second(void) { return consume(\"helloworld\"); }\n");
        assert_eq!(r.run().status(), "OK");
        r.change("int first(void) { return consume(\"hello world\"); }\nint second(void) { return consume(\"hello world\"); }\n");
        assert_eq!(r.run().code(), 2);
        r.rebase(format!("{SOURCE}int copied(int x) {{ return x + 1; }}\n"));
        r.put("src/core.c", &format!("\n\n/* Shift only. */\n{}", r.source));
        r.commit();
        assert_eq!(r.run().status(), "OK");
    }

    #[test]
    fn name_stems_suggest_existing_helpers() {
        let r = Repo::new("stem");
        r.change("int new_clamp(int x) { return x < 5 ? 5 : x; }\nfloat new_sqrt(float x) { return x * x; }\n");
        let o = r.run();
        assert_eq!(o.status(), "WARN");
        let f = rule(&o, "helper_reimplementation");
        assert_eq!(f.len(), 2);
        assert!(f.iter().all(|x| x.existing.as_ref().is_some_and(|e| e.2 == "old_clamp")), "{f:?}");
    }

    #[test]
    fn resources_sizes_boundaries_and_notes() {
        let r = Repo::new("res");
        r.change("static char scratch[1800], boundary[65536];\n");
        let o = r.run();
        assert_eq!(o.code(), 1);
        let by: BTreeMap<&str, &Finding> = rule(&o, "new_resource").into_iter().map(|f| (f.name.as_str(), f)).collect();
        assert_eq!(by["scratch"].size_bytes, Some(1800));
        assert_eq!(by["scratch"].existing.as_ref().map(|e| e.2.as_str()), Some("spare"));
        assert_eq!(by["boundary"].level, "WARN");

        let r = Repo::new("res2");
        r.change("#define BIG (17u * 4096u)\nvoid fresh(void) { static char local_cache[BIG]; void *p = malloc(BIG); }\n");
        let o = r.run();
        let f = rule(&o, "new_resource");
        assert_eq!(f.len(), 2);
        assert!(f.iter().all(|f| f.level == "FAIL" && f.size_bytes == Some(69632)), "{f:?}");
        r.put("docs/RESOURCES.md", "# Resource notes\nlocal_cache and p: 68 KiB each; spare cannot be reused.\n");
        r.commit();
        let o = r.run();
        assert!(rule(&o, "new_resource").iter().all(|f| f.level == "WARN" && f.message.contains("noted docs/RESOURCES.md")));

        // existing or unrelated notes do not excuse a large resource
        let r = Repo::new("res3");
        r.change("static char cache[70000];\n");
        r.put("docs/RESOURCES.md", "# Resource notes\nFuture cache is reserved.\nUnrelated scratch notes.\n");
        r.commit();
        assert_eq!(r.run().code(), 2);
    }

    #[test]
    fn allocations_counted_as_a_multiset() {
        let mut r = Repo::new("alloc");
        r.rebase(format!("{SOURCE}void boot(void) {{ malloc(4096); }}\n"));
        r.put("src/core.c", &r.source.replace("malloc(4096);", "malloc(4096); malloc(4096);"));
        r.commit();
        let o = r.run();
        let f = rule(&o, "new_resource");
        assert_eq!((f.len(), f[0].size_bytes), (1, Some(4096)));
        r.put("src/core.c", &r.source.replace("malloc(4096);", "malloc(4096); malloc(1024);"));
        r.commit();
        let o = r.run();
        let f = rule(&o, "new_resource");
        assert_eq!((f.len(), f[0].size_bytes), (1, Some(1024)), "a smaller fresh allocation is still an addition");
    }

    #[test]
    fn unknown_sizes_warn_and_pool_arguments_are_sized() {
        let r = Repo::new("unk");
        r.change("static struct mystery unknown[123456];\nvoid boot(void) { malloc(runtime_bytes()); }\n");
        let o = r.run();
        let f = rule(&o, "new_resource");
        assert_eq!(f.len(), 2);
        assert!(f.iter().all(|f| f.size_bytes.is_none() && f.level == "WARN"), "{f:?}");
        let r = Repo::new("pool");
        r.change("void boot(void) { calloc(1024, 128); ExAllocatePool(0, 70000); realloc(0, 80000); }\n");
        let o = r.run();
        let f = rule(&o, "new_resource");
        let sizes: BTreeSet<Option<i128>> = f.iter().map(|f| f.size_bytes).collect();
        assert_eq!(sizes, BTreeSet::from([Some(131_072), Some(70000), Some(80000)]));
        assert!(f.iter().all(|f| f.level == "FAIL"));
    }

    #[test]
    fn macro_growth_is_checked_and_reductions_ignored() {
        let mut r = Repo::new("macro");
        r.rebase(format!("{SOURCE}#define COUNT 100000\nstatic char cache[COUNT];\n"));
        r.put("src/core.c", &r.source.replace("100000", "200000"));
        r.commit();
        assert_eq!(rule(&r.run(), "new_resource")[0].size_bytes, Some(200_000));
        r.put("src/core.c", &r.source.replace("100000", "50000"));
        r.commit();
        assert_eq!(r.run().status(), "OK");
    }

    #[test]
    fn asm_buffers_strings_and_allocations() {
        let r = Repo::new("asm");
        r.put("src/asm/new.asm", "cache: times 70000 db 0\nboot:\n push dword 8192\n call MmAllocateContiguousMemory\n ret\n");
        r.commit();
        let o = r.run();
        let sizes: BTreeSet<Option<i128>> = rule(&o, "new_resource").iter().map(|f| f.size_bytes).collect();
        assert_eq!(sizes, BTreeSet::from([Some(70000), Some(8192)]));
        assert_eq!(o.code(), 2);

        let r = Repo::new("str");
        r.change(&format!("static char cache[] = \"{}\";\n", "x".repeat(70000)));
        r.put("src/asm/strings.asm", "message: db 'status(0=opened)', 0\n");
        r.commit();
        let o = r.run();
        let by: BTreeMap<&str, &Finding> = rule(&o, "new_resource").into_iter().map(|f| (f.name.as_str(), f)).collect();
        assert_eq!((by["cache"].size_bytes, by["cache"].level), (Some(70001), "FAIL"));
        assert_eq!(by["message"].size_bytes, Some(17));
    }

    #[test]
    fn surfaces_and_documented_targets() {
        let r = Repo::new("surf");
        r.change("void target(void) { CreateRenderTarget(256, 256, D3DFMT_A8R8G8B8, 0); }\n");
        r.put(
            "docs/modules/memory.md",
            "# Targets\n| id / case | globals | size | memory | written | read | valid | active |\n\
             | quarter | q | 256x256 | 256 KB | post | post | frame | all |\n",
        );
        r.commit();
        let o = r.run();
        let f = rule(&o, "new_resource");
        assert_eq!(f.len(), 2, "{f:?}");
        assert_eq!(f.iter().find(|f| f.name != "quarter").and_then(|f| f.size_bytes), Some(262_144));
        assert!(f.iter().all(|f| f.message.contains("render target")), "{f:?}");
    }

    #[test]
    fn gpu_sites_need_a_known_region() {
        let r = Repo::new("gpu");
        r.change("void draw(void) { push_begin(2); PUSH_HDR(0x123, 1); PUSH_EMIT(0); push_end(); }\n");
        assert_eq!(rule(&r.run(), "gpu_own").len(), 4);
        r.change("void draw(void) { gown_begin(GOR_TEST); push_begin(2); PUSH_HDR(0x123, 1); PUSH_EMIT(0); push_end(); gown_end(GOR_TEST, GO_PB); }\n");
        assert_eq!(rule(&r.run(), "gpu_own"), NONE);
        // a mention, an unmatched begin or an unknown region does not authorize a push
        for body in [
            "use(GOR_TEST); push_begin(2);",
            "gown_begin(GOR_TEST); push_begin(2);",
            "gown_begin(GOR_FAKE); push_begin(2); gown_end(GOR_FAKE, 0);",
        ] {
            r.change(&format!("void draw(void) {{ {body} }}\n"));
            assert_eq!(rule(&r.run(), "gpu_own").len(), 1, "{body}");
        }
        // gown_report still needs a region
        r.change("void mark(void) { gown_report(0); }\n");
        assert_eq!(r.run().code(), 2);
        r.change("void mark(void) { gown_begin(GOR_TEST); gown_report(0); gown_end(GOR_TEST, 0); }\n");
        assert_eq!(rule(&r.run(), "gpu_own"), NONE);
    }

    #[test]
    fn raw_reports_and_macro_bodies() {
        let r = Repo::new("raw");
        r.change(
            "#define RAW_ENTRY ((unsigned (*)(unsigned))0x181080u)\nvoid draw(void) { gown_begin(GOR_TEST); RAW_ENTRY(0); gown_end(GOR_TEST, 0); }\n",
        );
        let o = r.run();
        assert_eq!(o.code(), 2);
        assert!(rule(&o, "gpu_own")[0].message.contains("raw report"));
        r.change("#define EMIT_COMMAND(v) PUSH_EMIT(v)\nvoid report(void) { ((unsigned (*)(unsigned))0x181080u)(0); }\n");
        let o = r.run();
        let names: BTreeSet<&str> = rule(&o, "gpu_own").iter().map(|f| f.name.as_str()).collect();
        assert_eq!(names, BTreeSet::from(["PUSH_EMIT", "0x181080"]));
    }

    #[test]
    fn asm_regions_the_ownership_file_and_old_violations() {
        let r = Repo::new("asmgpu");
        r.put(
            "src/asm/draw.asm",
            "draw:\n push GOR_TEST\n call OCC_gown_begin\n push 2\n call OCC_push_begin\n push 0\n push GOR_TEST\n call OCC_gown_end\n ret\n",
        );
        r.put("src/gpu_own.c", "#define GOR_TEST 1u\nvoid own(void) { push_begin(1); }\n");
        r.commit();
        assert_eq!(rule(&r.run(), "gpu_own"), NONE);

        let mut r = Repo::new("oldgpu");
        r.rebase(format!(
            "{SOURCE}void draw(void) {{ gown_begin(GOR_TEST); push_begin(2); gown_end(GOR_TEST, 0); }}\nvoid bad(void) {{ push_end(); }}\n"
        ));
        r.put("src/core.c", &format!("\n{}", r.source));
        r.commit();
        assert_eq!(r.run().status(), "OK");
        r.put("src/core.c", &r.source.replace("gown_begin(GOR_TEST);", ""));
        r.commit();
        assert_eq!(rule(&r.run(), "gpu_own").len(), 1);
    }

    #[test]
    fn capped_report_explicit_refs_and_invalid_ref() {
        let r = Repo::new("cap");
        let mut many = String::new();
        for i in 0..50 {
            let _ = writeln!(many, "static char buf_{i}[1];");
        }
        let head = r.change(&many);
        let o = r.run();
        assert_eq!((o.code(), o.findings.len()), (1, 50));
        let text = o.report();
        assert!(text.lines().count() <= 40 && text.contains("more findings"), "{text}");
        assert!(run(&r.t.0, "does-not-exist", "HEAD").is_err());
        assert_eq!(run(&r.t.0, &r.base, &r.base).unwrap().status(), "OK");
        // a linked worktree sees the same repository
        let linked = r.t.0.with_extension("linked");
        let _ = std::fs::remove_dir_all(&linked);
        r.git(&["worktree", "add", "-q", "--detach", &linked.display().to_string(), &head]);
        assert_eq!(run(&linked, &r.base, "HEAD").unwrap().status(), "WARN");
        let _ = std::fs::remove_dir_all(&linked);
    }

    /// 048g review: a malformed modules.json fails closed; a glob given as one string warns, as Python did.
    #[test]
    fn malformed_modules_json_fails_closed() {
        let r = Repo::new("mods");
        r.put("docs/modules/geaa.md", "# GEAA\n");
        r.put("src/seam_x.c", "int seam_x(void) { return 1; }\n");
        let base = r.commit();
        r.put("src/seam_x.c", "int seam_x(void) { return 2; }\n");
        for (json, err) in [
            ("[\"src/seam*.c\"]\n", "not an object"),
            ("{\"geaa\": 3}\n", "not a list"),
            ("{\"geaa\": [\"src/*\", 4]}\n", "not a string"),
            ("{\"geaa\": [\n", "modules.json"),
        ] {
            r.put("docs/modules/modules.json", json);
            let head = r.commit();
            let e = run(&r.t.0, &base, &head).err().unwrap_or_default();
            assert!(e.contains(err), "{json}: {e}");
        }
        r.put("docs/modules/modules.json", "{\"geaa\": \"src/seam*.c\"}\n");
        let head = r.commit();
        let o = run(&r.t.0, &base, &head).unwrap();
        assert_eq!(rule(&o, "living_doc_stale").len(), 1, "a string glob matches character by character ('*')");
    }

    #[test]
    fn living_doc_stale_only_for_modules_with_an_unchanged_doc() {
        let r = Repo::new("live");
        r.put("docs/modules/modules.json", "{\"geaa\": [\"src/seam*.c\"], \"culler\": [\"src/occ*.c\"]}\n");
        r.put("docs/modules/geaa.md", "# GEAA: current design\n");
        r.put("src/seam_x.c", "int seam_x(void) { return 1; }\n");
        r.put("src/occ_a.c", "int occ_a(int x) { return x * 7; }\n");
        let base = r.commit();
        r.put("src/seam_x.c", "int seam_x(void) { return 2; }\n");
        r.put("src/occ_a.c", "int occ_a(int x) { return x * 9; }\n");
        let head = r.commit();
        let o = run(&r.t.0, &base, &head).unwrap();
        let stale: Vec<(&str, &str, &str)> =
            rule(&o, "living_doc_stale").iter().map(|f| (f.name.as_str(), f.level, f.file.as_str())).collect();
        // culler has no doc yet, so only geaa warns
        assert_eq!(stale, [("geaa", "WARN", "src/seam_x.c")]);
        assert_eq!((o.status(), o.code()), ("WARN", 1));
        assert!(o.report().contains("WARN living_doc_stale src/seam_x.c:1 geaa:"));
        r.put("src/seam_x.c", "int seam_x(void) { return 3; }\n");
        r.put("docs/modules/geaa.md", "# GEAA: current design, updated\n");
        let head2 = r.commit();
        assert_eq!(rule(&run(&r.t.0, &base, &head2).unwrap(), "living_doc_stale"), NONE);
    }
}
