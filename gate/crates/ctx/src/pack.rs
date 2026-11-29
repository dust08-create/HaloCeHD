//! Cited context packs (was tools/ctx/pack.py): a fresh, deterministic pack of the source, helpers, modules,
//! resources and design sections relevant to a task, bounded to `4 * max_tokens` characters, every excerpt under its
//! `file:line` header. Character counts and slices are Python's (code points), as are its regex lookarounds
//! (hand-expanded) and its sort orders.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::{Path, PathBuf};

use codemap::index::{self, Index, Kind, Sym};
use codemap::py;
use codemap::reports::{category, module_entry, resource_entry};
use regex::Regex;

use crate::text::{chars, docstring, head, rsplit_first, write_utf8};

macro_rules! re {
    ($p:expr) => {{
        static R: std::sync::LazyLock<Regex> = std::sync::LazyLock::new(|| Regex::new($p).expect("valid regex"));
        &*R
    }};
}

const STOP: &str = "a an and are as at be by can do for from has have how i in is it its me of on or our that the their then these this to use we what when where which with would you your need task add existing new code function functions relevant please";
const ALIASES: [(&str, &str); 8] = [
    ("geaa", "seam"),
    ("culler", "occ cull gocc"),
    ("buffer", "surface pool ring target"),
    ("allocation", "alloc memory pool"),
    ("packing", "pack encode format"),
    ("timing", "timer tsc us"),
    ("poke", "peek telemetry"),
    ("reuse", "alias memory buffer surface pool"),
];
const ARCHIVE: &str = "docs/design/archive/";

/// `terms(text)`: lowercase identifiers and their `_` parts longer than two, less the stop words.
#[must_use]
pub fn terms(text: &str) -> BTreeSet<String> {
    let lower = text.to_lowercase();
    let mut words: BTreeSet<String> = re!(r"[A-Za-z_][A-Za-z_0-9]*").find_iter(&lower).map(|m| m.as_str().to_owned()).collect();
    let parts: Vec<String> = words.iter().flat_map(|w| w.split('_').filter(|p| p.len() > 2).map(str::to_owned)).collect();
    words.extend(parts);
    let stop: HashSet<&str> = STOP.split(' ').collect();
    words.retain(|w| !stop.contains(w.as_str()));
    words
}

/// `query_terms(text)`: the terms plus their purpose aliases.
#[must_use]
pub fn query_terms(text: &str) -> BTreeSet<String> {
    let mut found = terms(text);
    let copy: Vec<String> = found.iter().cloned().collect();
    for w in copy {
        if let Some((_, a)) = ALIASES.iter().find(|(k, _)| *k == w) {
            found.extend(a.split_whitespace().map(str::to_owned));
        }
    }
    found
}

fn is_word(c: char) -> bool {
    py::word(c)
}

/// `MENTION.findall(task)`: `(?<![\w./-])((?:[\w.-]+/)*[\w-]+\.(?:c|h|asm|py|md|json|tsv|map|sh|txt|ini))(?![\w/])`,
/// with Python's backtracking order (most directory segments first, extensions in their listed order).
#[must_use]
pub fn mentions(task: &str) -> Vec<String> {
    const EXTS: [&str; 11] = ["c", "h", "asm", "py", "md", "json", "tsv", "map", "sh", "txt", "ini"];
    let c: Vec<char> = task.chars().collect();
    let seg = |ch: char| is_word(ch) || ch == '.' || ch == '-';
    let stem = |ch: char| is_word(ch) || ch == '-';
    // the end of `[\w-]+\.EXT(?![\w/])` at `i`, the stem run taken greedily (a shorter one cannot precede the dot)
    let tail = |i: usize| -> Option<usize> {
        let mut j = i;
        while j < c.len() && stem(c[j]) {
            j += 1;
        }
        if j == i || c.get(j) != Some(&'.') {
            return None;
        }
        for e in EXTS {
            let ec: Vec<char> = e.chars().collect();
            let end = j + 1 + ec.len();
            if c.get(j + 1..end) == Some(&ec[..]) && !c.get(end).is_some_and(|&n| is_word(n) || n == '/') {
                return Some(end);
            }
        }
        None
    };
    let mut out = Vec::new();
    let mut i = 0;
    while i < c.len() {
        if i > 0 && (seg(c[i - 1]) || c[i - 1] == '/') {
            i += 1;
            continue;
        }
        // the segment starts: each `[\w.-]+/` must end at the slash after its whole run
        let mut starts = vec![i];
        let mut p = i;
        loop {
            let mut j = p;
            while j < c.len() && seg(c[j]) {
                j += 1;
            }
            if j > p && c.get(j) == Some(&'/') {
                p = j + 1;
                starts.push(p);
            } else {
                break;
            }
        }
        match starts.iter().rev().find_map(|&s| tail(s)) {
            Some(end) => {
                out.push(c[i..end].iter().collect());
                i = end;
            }
            None => i += 1,
        }
    }
    out
}

/// A regex alternative with its own lookbehind test (text, match start).
type Alternative<'a> = (&'a Regex, &'a dyn Fn(&str, usize) -> bool);

/// Non-overlapping matches of alternatives, leftmost first, an alternative's own lookbehind checked by `ok`.
fn count_alternatives(text: &str, alts: &[Alternative]) -> usize {
    let mut n = 0;
    let mut pos = 0;
    while pos <= text.len() {
        let mut best: Option<(usize, usize)> = None;
        for (r, ok) in alts {
            let mut from = pos;
            while let Some(m) = r.find_at(text, from) {
                if ok(text, m.start()) {
                    if best.is_none_or(|(s, _)| m.start() < s) {
                        best = Some((m.start(), m.end()));
                    }
                    break;
                }
                from = m.start() + text[m.start()..].chars().next().map_or(1, char::len_utf8);
                if from > text.len() {
                    break;
                }
            }
        }
        let Some((_, end)) = best else { break };
        n += 1;
        pos = if end > pos { end } else { pos + 1 };
    }
    n
}

/// Whether the task is a tooling task: tool signals outnumber product-code signals.
fn tooling(task: &str) -> bool {
    let no_before =
        |extra: &'static str| move |t: &str, i: usize| !t[..i].chars().next_back().is_some_and(|c| is_word(c) || extra.contains(c));
    let tools_ok = no_before(".");
    let any = |_: &str, _: usize| true;
    let tool = count_alternatives(
        task,
        &[(re!(r"(?i)(?:tools|tests)/"), &tools_ok), (re!(r"(?i)\bhw\.py\b"), &any), (re!(r"(?i)\b(?:job|jobs|console|measure)\b"), &any)],
    );
    let src_ok = no_before(".");
    let product = count_alternatives(task, &[(re!(r"src/"), &src_ok), (re!(r"\.(?:c|h|asm)\b"), &any)]);
    tool > product
}

fn numbered(ix: &Index, s: &Sym, limit: usize) -> String {
    let lines = py::splitlines(&ix.files[&s.file].text);
    let end = s.end.min(s.line + limit - 1);
    let mut text: Vec<String> = Vec::new();
    for i in s.line.saturating_sub(1)..end {
        text.push(format!("{}: {}", i + 1, lines.get(i).copied().unwrap_or("")));
    }
    let mut text = text.join("\n");
    if end < s.end {
        text.push_str("\n[excerpt ends; function continues]");
    }
    text
}

fn leading(text: &str, mark: &str) -> String {
    let mut out: Vec<&str> = Vec::new();
    for line in py::splitlines(text).into_iter().take(40) {
        let s = py::strip(line);
        if s.is_empty() {
            if !out.is_empty() {
                break;
            }
            continue;
        }
        let Some(rest) = s.strip_prefix(mark) else { break };
        out.push(py::strip(rest));
    }
    out.join(" ")
}

/// `file_header(rel, text)`: the module docstring (Python) or leading comment block (C / asm), flattened, bounded.
#[must_use]
pub fn file_header(rel: &str, text: &str, limit: usize) -> String {
    let doc = if rel.ends_with(".py") {
        docstring(text).unwrap_or_default()
    } else if rel.ends_with(".c") || rel.ends_with(".h") {
        match re!(r"^(?s)\s*/\*(.*?)\*/").captures(text) {
            Some(c) => c[1].to_owned(),
            None => leading(text, "//"),
        }
    } else if rel.ends_with(".asm") {
        leading(text, ";")
    } else {
        String::new()
    };
    head(&py::squash(&doc), limit).to_owned()
}

type Def = (usize, String);

fn py_defs(text: &str) -> Vec<Def> {
    py::splitlines(text)
        .iter()
        .enumerate()
        .filter(|(_, l)| re!(r"^(?:def|class)\s+\w").is_match(l))
        .map(|(i, l)| (i + 1, head(py::strip(l).trim_end_matches(':'), 120).to_owned()))
        .collect()
}

fn c_defs(ix: &Index, rel: &str) -> Vec<Def> {
    ix.symbols
        .iter()
        .filter(|s| s.file == rel && matches!(s.kind, Kind::Func | Kind::Label))
        .map(|s| (s.line, head(&format!("{} {}", s.name, s.signature), 120).to_owned()))
        .collect()
}

fn md_defs(text: &str) -> Vec<Def> {
    py::splitlines(text)
        .iter()
        .enumerate()
        .filter_map(|(i, l)| re!(r"^#{1,3} (.+)").captures(l).map(|m| (i + 1, head(py::strip(&m[1]), 120).to_owned())))
        .collect()
}

/// Task-term relevance of a text: the summed weights of its terms the query holds.
struct Scorer {
    query: BTreeSet<String>,
    weights: HashMap<String, f64>,
}

impl Scorer {
    fn score(&self, text: &str) -> f64 {
        terms(text).iter().filter(|t| self.query.contains(*t)).map(|t| self.weights[t]).sum()
    }
}

fn file_brief(defs: &[Def], doc: &str, sc: &Scorer, limit: usize) -> String {
    let mut ranked: Vec<(f64, &Def)> = defs.iter().map(|d| (sc.score(&d.1), d)).collect();
    ranked.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.0.cmp(&b.1.0)));
    let mut rows: Vec<&Def> = ranked.iter().filter(|(s, _)| *s > 0.0).map(|(_, d)| *d).take(limit).collect();
    let mut note = "";
    if rows.is_empty() {
        let mut all: Vec<&Def> = defs.iter().collect();
        all.sort();
        rows = all.into_iter().take(4).collect();
        note = " (no task term matched; first definitions)";
    }
    let mut lines: Vec<String> = if doc.is_empty() { vec![] } else { vec![doc.to_owned()] };
    if !rows.is_empty() {
        lines.push(format!("definitions{note}:"));
        lines.extend(rows.iter().map(|(l, s)| format!("  {l}: {s}")));
    }
    lines.join("\n")
}

fn brief_for(rel: &str, ix: &Index, text: &str, sc: &Scorer) -> String {
    if rel.ends_with(".md") {
        let first = if text.starts_with('#') { head(py::splitlines(text).first().copied().unwrap_or(""), 120) } else { "" };
        return file_brief(&md_defs(text), first, sc, 8);
    }
    if rel.ends_with(".py") {
        return file_brief(&py_defs(text), &file_header(rel, text, 420), sc, 8);
    }
    file_brief(&c_defs(ix, rel), &file_header(rel, text, 420), sc, 8)
}

fn resolve(word: &str, files: &[String]) -> Vec<String> {
    let mut hits: Vec<String> = if word.contains('/') {
        let suffix = format!("/{word}");
        let mut h: Vec<String> = files.iter().filter(|f| *f == word || f.ends_with(&suffix)).cloned().collect();
        h.sort_by(|a, b| (a.as_str() != word, a.as_str()).cmp(&(b.as_str() != word, b.as_str())));
        h
    } else {
        files.iter().filter(|f| f.rsplit('/').next() == Some(word)).cloned().collect()
    };
    hits.truncate(2);
    hits
}

/// Every file under `dir` (recursively, hidden entries included, as pathlib's `**`) ending in `suffix`.
fn walk(root: &Path, dir: &str, suffix: &str, out: &mut Vec<String>) {
    let Ok(rd) = std::fs::read_dir(root.join(dir)) else { return };
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        let rel = format!("{dir}/{name}");
        let p = root.join(&rel);
        if p.is_dir() {
            // pathlib's `**` (3.12) does not descend into a symlinked directory
            if !e.file_type().is_ok_and(|t| t.is_symlink()) {
                walk(root, &rel, suffix, out);
            }
        } else if p.is_file() && name.ends_with(suffix) {
            out.push(rel);
        }
    }
}

/// `repo_files(root, index)`: indexed files plus tools / tests Python and docs Markdown, never the archive.
#[must_use]
pub fn repo_files(root: &Path, ix: &Index) -> Vec<String> {
    let mut files: BTreeSet<String> = ix.files.keys().cloned().collect();
    for (dir, suffix) in [("tools", ".py"), ("tests", ".py"), ("docs", ".md")] {
        let mut v = Vec::new();
        walk(root, dir, suffix, &mut v);
        files.extend(v);
    }
    files.into_iter().filter(|f| !f.starts_with(ARCHIVE)).collect()
}

fn read_text(root: &Path, ix: &Index, rel: &str) -> String {
    ix.files.get(rel).map_or_else(|| py::read_lossy(&root.join(rel)).unwrap_or_default(), |f| f.text.clone())
}

fn ops_sections(root: &Path) -> Vec<(usize, String, String)> {
    let path = root.join("docs/ARCHITECTURE.md");
    if !path.is_file() {
        return vec![];
    }
    let text = py::read_lossy(&path).unwrap_or_default();
    let lines = py::splitlines(&text);
    let starts: Vec<usize> = lines.iter().enumerate().filter(|(_, l)| re!(r"^#{2,3} ").is_match(l)).map(|(i, _)| i).collect();
    let mut out = Vec::new();
    for (k, &start) in starts.iter().enumerate() {
        let end = starts.get(k + 1).copied().unwrap_or(lines.len());
        let block = &lines[start..end];
        let heading = py::strip(block[0].trim_start_matches(['#', ' '])).to_owned();
        out.push((start + 1, heading, block.join("\n")));
    }
    out
}

struct Cand {
    kind: &'static str,
    score: f64,
    loc: String,
    text: String,
    key: String,
}

/// `build_pack(task, root, max_tokens, index, module_names)`.
///
/// # Errors
/// Python's ValueError messages (a non-positive budget, unknown modules, cards over budget), or a file that cannot be
/// read.
pub fn build_pack(task: &str, root: &Path, max_tokens: i64, ix: Option<&Index>, modules: &[String]) -> Result<String, String> {
    if max_tokens < 1 {
        return Err("max_tokens must be positive".into());
    }
    let cap = usize::try_from(max_tokens.saturating_mul(4)).unwrap_or(usize::MAX);
    if !modules.is_empty() {
        let root = root.canonicalize().unwrap_or_else(|_| root.to_path_buf());
        let known: Vec<String> = codemap::descr::modules(&root)?.into_iter().map(|(m, _)| m).collect();
        let mut selected: Vec<&String> = Vec::new();
        for m in modules {
            if !selected.contains(&m) {
                selected.push(m);
            }
        }
        let unknown: BTreeSet<&str> = selected.iter().filter(|m| !known.contains(m)).map(|m| m.as_str()).collect();
        if !unknown.is_empty() {
            return Err(format!("unknown modules: {}", unknown.into_iter().collect::<Vec<_>>().join(", ")));
        }
        let mut result = format!("# Context pack\nTask:\n{}\n\n", py::strip(task));
        result.push_str(&py::read_text(&root.join("docs/INVARIANTS.md"))?);
        result.push('\n');
        for m in selected {
            result.push('\n');
            result.push_str(&py::read_text(&root.join(format!("docs/codemap/cards/{m}.md")))?);
        }
        if chars(&result) > cap {
            return Err("module cards and invariants exceed budget; increase --max-tokens".into());
        }
        return Ok(result);
    }
    let owned;
    let ix = if let Some(i) = ix {
        i
    } else {
        let root = root.canonicalize().unwrap_or_else(|_| std::path::absolute(root).unwrap_or_else(|_| root.to_path_buf()));
        owned = index::build_with(&root, None, true)?;
        &owned
    };
    let query = query_terms(task);
    let exact = terms(task);
    let funcs: Vec<&Sym> = ix.symbols.iter().filter(|s| matches!(s.kind, Kind::Func | Kind::Label)).collect();
    let text_terms: Vec<BTreeSet<String>> = funcs.iter().map(|s| terms(&format!("{} {} {}", s.name, s.signature, s.summary))).collect();
    #[allow(clippy::cast_precision_loss)]
    let weights: HashMap<String, f64> = query
        .iter()
        .map(|t| {
            let count = text_terms.iter().filter(|v| v.contains(t)).count();
            (t.clone(), 1.0 + ((text_terms.len() + 1) as f64 / (1 + count) as f64).ln())
        })
        .collect();
    let sc = Scorer { query, weights };
    let mut ranked: Vec<(f64, &Sym)> = Vec::new();
    for s in &funcs {
        let mut value = sc.score(&format!("{} {} {} {} {}", s.name, s.signature, s.summary, category(s), s.file));
        if exact.contains(&s.name.to_lowercase()) {
            value += 100.0;
        }
        if value != 0.0 {
            ranked.push((value, s));
        }
    }
    ranked.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.loc().cmp(&b.1.loc())));
    let mut selected: Vec<(String, (f64, &Sym, &str))> = Vec::new();
    for (v, s) in ranked.iter().take(8) {
        // a dict: a repeated key keeps its first place and takes the last value
        let k = s.key();
        if let Some(slot) = selected.iter_mut().find(|(x, _)| *x == k) {
            slot.1 = (*v, *s, "task match");
        } else {
            selected.push((k, (*v, *s, "task match")));
        }
    }
    let by_loc: HashMap<String, &Sym> = funcs.iter().map(|s| (s.key(), *s)).collect();
    let seeds: HashMap<String, f64> = selected.iter().map(|(k, (v, _, _))| (k.clone(), *v)).collect();
    for (a, b) in &ix.calls {
        if !seeds.contains_key(a) && !seeds.contains_key(b) {
            continue;
        }
        let nb = if seeds.contains_key(a) { b } else { a };
        if selected.iter().any(|(k, _)| k == nb) || !by_loc.contains_key(nb) {
            continue;
        }
        let best = [a, b].iter().filter_map(|x| seeds.get(*x)).copied().fold(f64::NEG_INFINITY, f64::max);
        selected.push((nb.clone(), (best * 0.45, by_loc[nb], "one-level caller/callee")));
    }
    let mut chosen: Vec<(f64, &Sym, &str)> = selected.into_iter().map(|(_, v)| v).collect();
    chosen.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.loc().cmp(&b.1.loc())));
    chosen.truncate(24);
    let module_files: BTreeSet<&str> = chosen.iter().map(|(_, s, _)| s.file.as_str()).collect();
    let mut cands: Vec<Cand> = Vec::new();
    let mut add = |kind: &'static str, score: f64, loc: String, text: String, key: String| {
        if score > 0.0 {
            cands.push(Cand { kind, score, loc, text, key });
        }
    };
    let root_dir: PathBuf = ix.root.clone();
    let files = repo_files(&root_dir, ix);
    let mut mentioned: Vec<String> = Vec::new();
    let mut words: Vec<String> = Vec::new();
    for w in mentions(task) {
        if !words.contains(&w) {
            words.push(w);
        }
    }
    words.truncate(6);
    for w in &words {
        let hits = resolve(w, &files);
        if hits.is_empty() {
            add(
                "mention",
                1000.0,
                w.clone(),
                format!("MENTION (named in task)\nNot in repo: {w}. Missing evidence means not found."),
                format!("missing:{w}"),
            );
        }
        for rel in hits {
            if !mentioned.contains(&rel) {
                mentioned.push(rel);
            }
        }
    }
    for rel in &mentioned {
        let text = read_text(&root_dir, ix, rel);
        add("mention", 1000.0, format!("{rel}:1"), format!("MENTION (named in task)\n{}", brief_for(rel, ix, &text, &sc)), rel.clone());
    }
    let tool_task = tooling(task);
    if tool_task {
        let mut rels: BTreeSet<String> = BTreeSet::new();
        rels.extend(index::list_dir(&root_dir, "tools", ".py"));
        rels.extend(index::list_dir(&root_dir, "tools/measure", ".py"));
        let mut tools: Vec<(f64, String, String)> = Vec::new();
        for rel in rels {
            if mentioned.contains(&rel) {
                continue;
            }
            let name = rel.rsplit('/').next().unwrap_or(&rel);
            let stem = &name[..name.len() - 3];
            let text = read_text(&root_dir, ix, &rel);
            let doc = file_header(&rel, &text, 420);
            let sigs: Vec<String> = py_defs(&text).into_iter().map(|(_, s)| s).collect();
            let mut value = sc.score(&format!("{stem} {doc} {}", sigs.join(" ")));
            if exact.contains(stem) {
                value += 100.0;
            }
            if value > 0.0 {
                tools.push((value, rel.clone(), text));
            }
        }
        tools.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
        for (value, rel, text) in tools.into_iter().take(8) {
            add(
                "tooling",
                value,
                format!("{rel}:1"),
                format!("TOOLING (ranked by task-term overlap)\n{}", brief_for(&rel, ix, &text, &sc)),
                rel,
            );
        }
        for (line, heading, block) in ops_sections(&root_dir) {
            let value = sc.score(&heading) * 3.0 + sc.score(&block);
            add("ops", value, format!("docs/ARCHITECTURE.md:{line}"), block, line.to_string());
        }
    }
    for (value, s, why) in &chosen {
        let loc = s.loc();
        add("code", *value, loc.clone(), format!("{}; {why}\n{}", s.signature, numbered(ix, s, 80)), loc.clone());
        add("helpers", *value, loc.clone(), format!("HELPERS / {}\n{}\n{}", category(s), s.signature, s.summary), loc);
    }
    for rel in &module_files {
        let value = chosen.iter().filter(|(_, s, _)| s.file == *rel).map(|(v, _, _)| *v).fold(f64::NEG_INFINITY, f64::max);
        let entry = module_entry(ix, rel);
        let entry = entry.split("```mermaid").next().unwrap_or("");
        add("modules", value, format!("{rel}:1"), format!("MODULES\n{entry}"), (*rel).to_owned());
    }
    for (i, r) in ix.resources.iter().enumerate() {
        let accesses: Vec<&str> = r.readers.iter().chain(&r.writers).map(String::as_str).collect();
        let mut value =
            sc.score(&format!("{} {} {} {} {}", r.name, r.size, r.summary.as_deref().unwrap_or(""), r.owner, accesses.join(" ")));
        if exact.contains(&r.name.to_lowercase()) {
            value += 100.0;
        }
        if value != 0.0 {
            add("resources", value, r.loc(), format!("RESOURCES\n{}", resource_entry(r)), i.to_string());
        }
    }
    for (i, d) in ix.docs.iter().enumerate() {
        let value = sc.score(&d.name) * 3.0 + sc.score(&d.text);
        if value != 0.0 {
            add("design", value, format!("{}:{}", d.file, d.line), d.text.clone(), i.to_string());
        }
    }
    let mut header = format!(
        "# Context pack\nReuse existing helpers, buffers and passes before adding. Static candidates need source review.\nCite SYMBOL at file:line. Missing evidence means not found.\n\nTask:\n{}\n",
        py::strip(task)
    );
    let lim = (cap / 3).min(2400);
    if chars(&header) > lim {
        header = format!("{}\n[task text truncated]\n", head(&header, lim));
    }
    if chars(&header) > cap {
        return Ok(head(&header, cap).to_owned());
    }
    let fractions: &[(&str, f64)] = if tool_task {
        &[
            ("mention", 0.14),
            ("tooling", 0.20),
            ("ops", 0.14),
            ("helpers", 0.08),
            ("resources", 0.12),
            ("modules", 0.08),
            ("design", 0.10),
            ("code", 0.14),
        ]
    } else if !mentioned.is_empty() || words.len() > mentioned.len() {
        &[("mention", 0.10), ("helpers", 0.10), ("resources", 0.20), ("modules", 0.15), ("design", 0.23), ("code", 0.22)]
    } else {
        &[("helpers", 0.10), ("resources", 0.20), ("modules", 0.15), ("design", 0.23), ("code", 0.32)]
    };
    let mut out = Out { text: header.clone(), len: chars(&header), cap, used: HashSet::new() };
    let remaining = cap - out.len;
    let order = |a: &&Cand, b: &&Cand| b.score.total_cmp(&a.score).then_with(|| a.loc.cmp(&b.loc)).then_with(|| a.key.cmp(&b.key));
    for (kind, fraction) in fractions {
        #[allow(clippy::cast_precision_loss, clippy::cast_possible_truncation, clippy::cast_sign_loss)]
        let allowance = (remaining as f64 * fraction) as usize;
        let start = out.len;
        let mut of: Vec<&Cand> = cands.iter().filter(|c| c.kind == *kind).collect();
        of.sort_by(order);
        for c in of {
            let room = allowance.saturating_sub(out.len - start);
            if allowance < out.len - start || room < 180 {
                break;
            }
            out.emit(c, room.min(if *kind == "code" { 3200 } else { 1800 }));
        }
    }
    let mut all: Vec<&Cand> = cands.iter().collect();
    all.sort_by(|a, b| {
        b.score.total_cmp(&a.score).then_with(|| a.kind.cmp(b.kind)).then_with(|| a.loc.cmp(&b.loc)).then_with(|| a.key.cmp(&b.key))
    });
    for c in all {
        if !out.used.contains(&(c.kind, c.key.clone())) {
            let avail = (out.cap - out.len).min(3200);
            out.emit(c, avail);
        }
    }
    if cands.is_empty() {
        let note = "\nNot found: no indexed evidence matches this task.\n";
        out.text.push_str(head(note, out.cap - out.len));
    }
    Ok(out.text)
}

struct Out {
    text: String,
    len: usize,
    cap: usize,
    used: HashSet<(&'static str, String)>,
}

impl Out {
    fn emit(&mut self, c: &Cand, available: usize) -> bool {
        let heading = format!("\n## {} — {}\n", c.kind, c.loc);
        let hl = chars(&heading);
        let available = available.min(self.cap - self.len);
        if available < hl + 100 {
            return false;
        }
        let room = available - hl;
        let mut body = c.text.clone();
        if chars(&body) > room {
            let marker = "\n[excerpt trimmed to budget]\n";
            body = format!("{}{marker}", rsplit_first(head(&body, room.saturating_sub(chars(marker))), '\n'));
        }
        self.text.push_str(&heading);
        self.text.push_str(&body);
        self.text.push('\n');
        self.len = chars(&self.text);
        if self.len > self.cap {
            self.text = head(&self.text, self.cap).to_owned();
            self.len = self.cap;
        }
        self.used.insert((c.kind, c.key.clone()));
        true
    }
}

const USAGE: &str = "usage: gate pack [-h] [--max-tokens MAX_TOKENS] [--repo REPO] [-o OUTPUT] [--module M [M ...]] task";

/// `pack.py ISSUE [--max-tokens N] [--repo PATH] [-o FILE] [--module M ...]`.
#[must_use]
pub fn main(args: &[String]) -> i32 {
    let prog = "gate pack";
    let (mut task, mut max_tokens, mut repo, mut output, mut modules) = (None, 6000i64, crate::root(), None, Vec::new());
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        let val = |i: usize| args.get(i + 1).filter(|v| crate::is_value(v)).cloned();
        match a.as_str() {
            "-h" | "--help" => {
                println!("{USAGE}\n\nBuild a fresh, deterministic, cited context pack: pack.py ISSUE [-o FILE].");
                return 0;
            }
            "--max-tokens" => {
                let Some(v) = val(i) else { return crate::usage_error(USAGE, prog, "argument --max-tokens: expected one argument") };
                let Ok(n) = v.trim().parse() else {
                    return crate::usage_error(USAGE, prog, &format!("argument --max-tokens: invalid int value: '{v}'"));
                };
                max_tokens = n;
                i += 1;
            }
            "--repo" | "-o" | "--output" => {
                let Some(v) = val(i) else { return crate::usage_error(USAGE, prog, &format!("argument {a}: expected one argument")) };
                if a == "--repo" {
                    repo = PathBuf::from(v);
                } else {
                    output = Some(PathBuf::from(v));
                }
                i += 1;
            }
            "--module" => {
                let mut group = Vec::new();
                while let Some(v) = args.get(i + 1).filter(|v| !v.starts_with('-')) {
                    group.push(v.clone());
                    i += 1;
                }
                if group.is_empty() {
                    return crate::usage_error(USAGE, prog, "argument --module: expected at least one argument");
                }
                modules.extend(group);
            }
            _ if a.starts_with('-') && a.len() > 1 => return crate::usage_error(USAGE, prog, &format!("unrecognized arguments: {a}")),
            _ if task.is_none() => task = Some(PathBuf::from(a)),
            _ => return crate::usage_error(USAGE, prog, &format!("unrecognized arguments: {a}")),
        }
        i += 1;
    }
    let Some(task) = task else { return crate::usage_error(USAGE, prog, "the following arguments are required: task") };
    if max_tokens < 1 {
        return crate::usage_error(USAGE, prog, "--max-tokens must be positive");
    }
    let text = match crate::text::read_text(&task) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("{e}");
            return 1;
        }
    };
    match build_pack(&text, &repo, max_tokens, None, &modules) {
        Ok(result) => {
            if let Some(o) = output {
                if let Err(e) = write_utf8(&o, &result) {
                    eprintln!("{e}");
                    return 1;
                }
            } else {
                print!("{result}");
            }
            0
        }
        Err(e) => {
            eprintln!("ValueError: {e}");
            1
        }
    }
}

/// Exposed for the tests: the scoring of a task over an index (the seeds and their one-hop neighbours).
#[must_use]
pub fn mention_words(task: &str) -> Vec<String> {
    let mut words: Vec<String> = Vec::new();
    for w in mentions(task) {
        if !words.contains(&w) {
            words.push(w);
        }
    }
    words
}

/// Exposed for the tests: whether a task counts as a tooling task.
#[must_use]
pub fn is_tooling(task: &str) -> bool {
    tooling(task)
}

/// Exposed for the tests.
#[must_use]
pub fn defs_of(rel: &str, text: &str) -> BTreeMap<usize, String> {
    if rel.ends_with(".md") { md_defs(text).into_iter().collect() } else { py_defs(text).into_iter().collect() }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mentions_follow_python_backtracking() {
        assert_eq!(
            mentions("Extend tools/measure/edgeaa_job.py and docs/ARCHITECTURE.md; the console job uses hw.py."),
            ["tools/measure/edgeaa_job.py", "docs/ARCHITECTURE.md", "hw.py"]
        );
        assert_eq!(mentions("x.cpp a.c-b src/x.h/ y.json."), ["a.c", "y.json"]);
        assert_eq!(mentions("see tools/nope/gone.py"), ["tools/nope/gone.py"]);
        assert_eq!(mentions("a/b.c ./b.c x/.c"), ["a/b.c", "./b.c"]);
    }

    #[test]
    fn tooling_counts_signals() {
        assert!(tooling("Inspect tools/ctx/pack.py and docs/ARCHITECTURE.md for console job context."));
        assert!(!tooling("Explain sem_psched grouping of disjoint screen boxes in src/seam_model.c."));
        assert!(!tooling("x.tools/a"));
    }

    #[test]
    fn terms_and_aliases() {
        let t = query_terms("Reuse the GEAA buffer");
        for w in ["reuse", "geaa", "buffer", "seam", "alias", "surface", "ring"] {
            assert!(t.contains(w), "{w}");
        }
        assert!(!t.contains("the"));
        assert!(terms("se_kalloc_pool").contains("kalloc"));
    }
}
