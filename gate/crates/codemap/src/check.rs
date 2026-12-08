//! `--check` (tools/ctx/codemap.py `check_map`, with tools/ctx/codemap_html.py `validate_flow` and the data half of
//! `verify_html`), and the writers: reports, hooks.tsv, cards and sizes.tsv.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::Path;

use crate::badges::{self, Badges, Builder};
use crate::descr::{self, Desc, Items, Raw};
use crate::index::{self, Index, Kind};
use crate::json::{self, Value};
use crate::model::{self, Records, Views};
use crate::shape::{self, STALE_DIGEST, Shape};
use crate::sizes::Sizes;
use crate::{cards, cites, hooks, py, reports};

/// The generator named in FILES.md.
pub const GENERATOR: &str = "gate/crates/codemap";
/// What to run to regenerate everything derivable from the tree.
pub const FIX_WRITE: &str = "cd gate && cargo run --release -p gate -- codemap --write";
/// What to run first after any src edit (renumbers cited lines, regenerates derived files; no commit needed).
pub const FIX_DRIFT: &str = "cd gate && cargo run --release -p gate -- codemap --fix-drift";
/// What to run when the size evidence is stale (builds the five flavours, captures, regenerates).
pub const FIX_SIZES: &str = "cd gate && cargo run --release -p gate -- --fix-codemap --base origin/main";

#[derive(Debug, Clone)]
pub struct Data {
    pub ix: Index,
    pub items: Items,
    pub descs: Vec<Desc>,
    pub desc_at: HashMap<String, usize>,
    pub flow: Value,
    pub builder: Builder,
    pub badges: Badges,
    pub recs: Records,
    pub links: Vec<(String, String)>,
    pub views: Views,
    pub shape: Shape,
}

/// `page_data(index, items, descriptions, flow)` on a built index.
///
/// # Errors
/// What `page_data` raises in Python (a guard it cannot evaluate, a shape gate, a missing file).
fn page_data(ix: Index, items: Items, descs: Vec<Desc>, desc_at: HashMap<String, usize>, flow: Value) -> Result<Data, String> {
    let builder = badges::builder(&ix.root)?;
    let av = badges::build(&ix, &builder)?;
    let (mut recs, mut links) = model::records(&ix, &items, &descs, &desc_at, &av, &flow)?;
    let sizes = Sizes::new(&ix);
    let views = model::build_views(&ix, &items, &mut recs, &av, &flow, &sizes)?;
    for r in &recs.list {
        if r.kind == "stock" || r.kind == "allocation" {
            links.push(("overview".into(), r.id.clone()));
        }
    }
    let shape = shape::synthesize(&ix, &items, &recs, &av, &flow, &views, &builder, &sizes)?;
    Ok(Data { ix, items, descs, desc_at, flow, builder, badges: av, recs, links, views, shape })
}

/// Index, inventory, descriptions and flow, then the page data.
///
/// # Errors
/// As `page_data`, plus an unreadable inventory, description table or flow.
pub fn load(root: &Path) -> Result<Data, String> {
    let ix = index::build(root, None)?;
    let items = descr::inventory(&ix)?;
    let (descs, at) = descr::read(root)?;
    // every missing description at once (page_data stops at the first), as `--check` lists them
    let missing: Vec<String> =
        items.list.iter().filter(|i| !at.contains_key(&i.id)).map(|i| format!("missing description: {}", i.id)).collect();
    if !missing.is_empty() {
        let rows = missing_rows(&ix, &items, &at);
        return Err(format!(
            "{} description(s) missing from docs/codemap/descriptions.tsv:\n  {}\n{}",
            missing.len(),
            missing.join("\n  "),
            rows.join("\n")
        ));
    }
    let flow = json::parse(&py::read_text(&root.join("docs/codemap/flow.json"))?)?;
    page_data(ix, items, descs, at, flow)
}

/// The exact rows to append to docs/codemap/descriptions.tsv for the items that have none (tab separated:
/// id, kind, owner_text, agent_text; the owner text is at most 320 characters, the agent text must not repeat it).
fn missing_rows(ix: &Index, items: &Items, at: &HashMap<String, usize>) -> Vec<String> {
    // #458: the owner text is the placeholder the check rejects, so a row pasted unchanged fails (never a stub that passes).
    // #498: the agent text starts from the routine's leading comment (marked DRAFT) when it has one, so the two texts differ.
    let mut rows = vec![
        concat!(
            "add these rows to docs/codemap/descriptions.tsv at their sorted place by id (tab separated; `codemap --fix-drift` sorts the file), then replace both texts (as printed they fail as placeholders): ",
            "write the OWNER text yourself (plain words, what it does for the player or the build, at most 320 characters) and rewrite the AGENT text ",
            "(it may start from the DRAFT: the leading comment; it must not repeat the owner text):"
        )
            .to_owned(),
    ];
    // in id order, the order of the file (#552): paste them anywhere, `codemap --fix-drift` moves each to its sorted place
    let mut missing: Vec<&descr::Item> = items.list.iter().filter(|i| !at.contains_key(&i.id)).collect();
    missing.sort_by(|a, b| a.id.cmp(&b.id));
    rows.extend(missing.into_iter().map(|i| {
        let text = if i.kind == "function" { descr::PLACEHOLDERS[0] } else { descr::PLACEHOLDERS[1] };
        let draft = match i.raw {
            Raw::Func(n) => ix.symbols.get(n).map(|s| s.summary.as_str()),
            Raw::Buf(n) => ix.resources.get(n).and_then(|r| r.summary.as_deref()),
            _ => None,
        }
        .map(|d| d.replace(char::is_control, " "))
        .filter(|d| !d.trim().is_empty());
        match draft {
            Some(d) => format!("  {}	{}	{text}	DRAFT, rewrite: {}", i.id, i.kind, d.trim()),
            None => format!("  {}	{}	{text}	{text}", i.id, i.kind),
        }
    }));
    rows
}

fn key_of(ix: &Index, items: &Items, k: &str) -> Result<String, String> {
    match items.get(k).map(|i| i.raw) {
        Some(Raw::Func(i)) => Ok(ix.symbols[i].key()),
        Some(Raw::Buf(i)) => Ok(format!("{}:{}:{}", ix.resources[i].file, ix.resources[i].line, ix.resources[i].name)),
        _ => Err("'line'".into()),
    }
}

/// `validate_flow(index, items, flow)`.
///
/// # Errors
/// What Python raises on a malformed flow (a missing key, an unreadable evidence file).
pub fn validate_flow(ix: &Index, items: &Items, flow: &Value) -> Result<Vec<String>, String> {
    let mut errors = Vec::new();
    let phases = flow.get("phases").arr();
    let need = |v: &Value, k: &str| if v.has(k) { Ok(()) } else { Err(format!("'{k}'")) };
    for p in phases {
        need(p, "id")?;
    }
    let ids: Vec<&str> = phases.iter().map(|p| p.get("id").str()).collect();
    if phases.is_empty() || ids.iter().collect::<BTreeSet<_>>().len() != ids.len() {
        errors.push("flow phases empty or duplicate".into());
    }
    let calls: HashSet<(&str, &str)> = ix.calls.iter().map(|(a, b)| (a.as_str(), b.as_str())).collect();
    for p in phases {
        let pid = p.get("id").str();
        if py::len(p.get("owner_text").str()) > 320 {
            errors.push(format!("flow owner_text exceeds 320 characters: {pid}"));
        }
        if !p.get("owner_text").truthy() || !p.get("agent_text").truthy() || !p.get("entries").truthy() {
            errors.push(format!("flow phase lacks text/entries: {pid}"));
        }
        for e in p.get("entries").arr() {
            need(e, "id")?;
            let key = e.get("id").str();
            if !e.get("conditional").is_bool() || !e.get("gate").truthy() {
                errors.push(format!("flow entry lacks gate: {key}"));
            }
            let Some(it) = items.get(key).filter(|i| i.kind == "function") else {
                errors.push(format!("flow missing symbol: {key}"));
                continue;
            };
            need(e, "symbol")?;
            need(e, "module")?;
            if e.get("symbol").str() != it.name || e.get("module").str() != it.module {
                errors.push(format!("flow symbol/module mismatch: {key}"));
            }
            if !e.get("evidence").truthy() {
                errors.push(format!("flow missing evidence: {key}"));
            }
            for ev in e.get("evidence").arr() {
                need(ev, "file")?;
                need(ev, "line")?;
                let path = ev.get("file").str();
                let line = ev.get("line").int().ok_or("'<' not supported")?;
                let text = py::read_text(&ix.root.join(path))?;
                let lines = py::splitlines(&text);
                let ok = line >= 1 && usize::try_from(line).is_ok_and(|l| l <= lines.len() && lines[l - 1].contains(ev.get("text").str()));
                if !ok {
                    errors.push(format!("stale flow evidence: {path}:{line}"));
                }
            }
            let cp = e.get("call_path").arr();
            for w in cp.windows(2) {
                let (a, b) = (w[0].str(), w[1].str());
                let edge = if items.contains(a) && items.contains(b) {
                    let (ka, kb) = (key_of(ix, items, a)?, key_of(ix, items, b)?);
                    calls.contains(&(ka.as_str(), kb.as_str()))
                } else {
                    false
                };
                if !edge {
                    errors.push(format!("missing flow call edge: {a} -> {b}"));
                }
            }
        }
    }
    for e in flow.get("edges").arr() {
        need(e, "from")?;
        need(e, "to")?;
        let bad = !ids.contains(&e.get("from").str())
            || !ids.contains(&e.get("to").str())
            || !e.get("conditional").is_bool()
            || !e.get("owner_text").truthy()
            || !e.get("agent_text").truthy();
        if bad {
            errors.push(format!("invalid flow edge: {}", e.repr()));
        }
    }
    Ok(errors)
}

/// `urllib.parse.unquote`.
fn unquote(s: &str) -> String {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%'
            && i + 3 <= b.len()
            && let Some(v) = s.get(i + 1..i + 3).and_then(|h| u8::from_str_radix(h, 16).ok())
        {
            out.push(v);
            i += 3;
            continue;
        }
        out.push(b[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// `parse_qs(target)` (non-blank values only).
fn parse_qs(s: &str) -> Vec<(String, String)> {
    s.split('&')
        .filter_map(|kv| kv.split_once('='))
        .map(|(k, v)| (unquote(&k.replace('+', " ")), unquote(&v.replace('+', " "))))
        .filter(|(_, v)| !v.is_empty())
        .collect()
}

/// The page's own anchors and ids (the template, diagram and nav of codemap_html.py `render`).
fn page_links(flow: &Value, modules: &[(String, Vec<String>)]) -> (Vec<String>, BTreeSet<String>) {
    let mut hrefs: Vec<String> = ["view=shape", "view=calls", "view=flow", "view=memory", "overview"].map(String::from).to_vec();
    hrefs.extend(modules.iter().map(|(m, _)| format!("module:{m}")));
    hrefs.extend(flow.get("phases").arr().iter().map(|p| format!("phase:{}", p.get("id").str())));
    for e in flow.get("edges").arr() {
        hrefs.push(format!("phase:{}", e.get("from").str()));
        hrefs.push(format!("phase:{}", e.get("to").str()));
    }
    (hrefs, ["q", "main", "overview", "map-data"].map(String::from).into_iter().collect())
}

/// The data half of `verify_html`: shape data, control definitions, attribution, every link of every view, embedded
/// source ranges, and reachability from the overview. Returns the number of links checked.
///
/// # Errors
/// The first failure, with Python's message.
pub fn verify(d: &Data) -> Result<usize, String> {
    let modules = descr::modules(&d.ix.root)?;
    let (hrefs, ids) = page_links(&d.flow, &modules);
    verify_links(d, &hrefs, &ids.into_iter().collect::<HashSet<_>>())
}

/// [`verify`] with the page's own links and element ids (the map page's `verify_html`, gate/crates/ctx page.rs).
///
/// # Errors
/// The first failure, with Python's message.
pub fn verify_links<S: std::hash::BuildHasher>(d: &Data, hrefs: &[String], ids: &HashSet<String, S>) -> Result<usize, String> {
    let modules = descr::modules(&d.ix.root)?;
    let sources = |f: &str| d.ix.files.get(f).map(|x| x.text.as_str());
    let expected: BTreeSet<&str> = d.recs.list.iter().filter(|r| r.kind == "module").filter_map(|r| r.module.as_deref()).collect();
    let shaped: BTreeSet<&str> = d.shape.modules.iter().map(|(m, _)| m.as_str()).collect();
    if expected != shaped {
        return Err("module has no shape data".into());
    }
    for (m, b) in &d.shape.modules {
        if b.purpose.is_empty() || !b.figures.truthy() {
            return Err(format!("missing shape data: {m}"));
        }
        for r in &b.routines {
            if !d.recs.contains(&r.id) {
                return Err(format!("dead shape routine: {}", r.id));
            }
        }
        for k in &b.knobs {
            let ok = sources(&k.file).is_some_and(|t| py::splitlines(t).get(k.line.wrapping_sub(1)).is_some_and(|l| l.contains(&k.name)));
            if !ok {
                return Err(format!("stale control definition: {}", k.name));
            }
        }
    }
    let names: Vec<String> = modules.iter().map(|(m, _)| m.clone()).collect();
    let errors = shape::attribution_errors(&d.shape.measured, &names);
    if !errors.is_empty() {
        return Err(errors.join("; "));
    }
    let mut targets: HashSet<&str> = ids.iter().map(String::as_str).collect();
    targets.extend(d.recs.list.iter().map(|r| r.id.as_str()));
    targets.insert("overview");
    let mut links: Vec<String> = hrefs.to_vec();
    for (a, b) in &d.links {
        links.push(a.clone());
        links.push(b.clone());
    }
    for e in d.flow.get("edges").arr() {
        links.push(format!("phase:{}", e.get("from").str()));
        links.push(format!("phase:{}", e.get("to").str()));
    }
    links.extend(model::view_references(&d.views));
    let mut line_counts: HashMap<&str, usize> = HashMap::new();
    for r in &d.recs.list {
        links.extend(r.children.iter().chain(&r.callers).chain(&r.callees).cloned());
        if let Some(p) = &r.parent {
            links.push(p.clone());
        }
        if r.kind == "function"
            && let Some(f) = &r.file
        {
            let n = sources(f).map(|t| *line_counts.entry(f.as_str()).or_insert_with(|| py::splitlines(t).len()));
            if !n.is_some_and(|n| 1 <= r.line && r.line <= r.end && r.end <= n) {
                return Err(format!("missing/truncated source: {}", r.id));
            }
        }
    }
    let views = ["shape", "brief", "source", "controls", "attribution", "calls", "flow", "memory", "record", "search", "overview"];
    let mut resolved: BTreeSet<String> = BTreeSet::new();
    for t in &links {
        let v = unquote(t);
        if !targets.contains(v.as_str()) && t.contains('=') {
            let qs = parse_qs(t);
            let view = qs.iter().find(|(k, _)| k == "view").map_or("", |(_, v)| v.as_str());
            if !views.contains(&view) {
                resolved.insert(format!("invalid view: {view}"));
            }
            resolved.extend(qs.iter().filter(|(k, _)| k == "id" || k == "focus").map(|(_, v)| v.clone()));
        } else {
            resolved.insert(v);
        }
    }
    let missing: Vec<&String> = resolved.iter().filter(|x| !targets.contains(x.as_str())).collect();
    if !missing.is_empty() {
        return Err(format!("dead map links: {}", missing.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(", ")));
    }
    let mut adjacent: HashMap<&str, BTreeSet<&str>> = HashMap::new();
    for (a, b) in &d.links {
        adjacent.entry(a).or_default().insert(b);
    }
    for r in &d.recs.list {
        let e = adjacent.entry(&r.id).or_default();
        e.extend(r.children.iter().chain(&r.callers).chain(&r.callees).map(String::as_str));
        if let Some(p) = &r.parent {
            e.insert(p);
        }
    }
    let mut reached: HashSet<&str> = HashSet::new();
    let mut todo = vec!["overview"];
    while let Some(k) = todo.pop() {
        if reached.insert(k)
            && let Some(n) = adjacent.get(k)
        {
            todo.extend(n.iter().filter(|x| !reached.contains(**x)));
        }
    }
    if d.recs.list.iter().any(|r| !reached.contains(r.id.as_str())) {
        return Err("unreachable map records".into());
    }
    Ok(links.len())
}

/// A card must stay below this many characters (the agent reads it whole).
pub const CARD_LIMIT: usize = 6000;

/// Every card, module -> text.
///
/// # Errors
/// A card that cannot be rendered.
pub fn all_cards(d: &Data) -> Result<Vec<(String, String)>, String> {
    d.shape.modules.iter().map(|(m, _)| cards::card(&d.recs, &d.views, &d.shape, m, None).map(|t| (m.clone(), t))).collect()
}

/// One module card, with an optional routine contract (`--card MODULE [--routine NAME]`).
///
/// # Errors
/// An unknown module or routine.
pub fn card(d: &Data, module: &str, routine: Option<&str>) -> Result<String, String> {
    cards::card(&d.recs, &d.views, &d.shape, module, routine)
}

/// hooks.tsv derived from the tree (offline: stock containment and paths kept from the committed table).
///
/// # Errors
/// As `hooks::derive`.
pub fn hooks_text(d: &Data, use_export: bool) -> Result<(String, Vec<hooks::Row>), String> {
    let sizes = Sizes::new(&d.ix);
    let rows = hooks::derive(&d.ix, &d.items, &d.recs, &d.views, &d.flow, &sizes, use_export)?;
    Ok((hooks::table(&rows), rows))
}

/// The result of `--check`: the lines it prints, the verdict, and whether the size evidence is what is stale.
#[derive(Debug, Default)]
#[allow(clippy::struct_excessive_bools)] // independent findings of one check, read by name
pub struct Outcome {
    pub lines: Vec<String>,
    pub ok: bool,
    pub stale_sizes: bool,
    /// sizes.tsv fails its own round trip (a union merge or hand edit, #491, #505): regenerating it is the cure
    pub sizes_round_trip: bool,
    /// the only errors are derived files (hooks.tsv, cards, reports) out of date with the tree, as line numbers move:
    /// `codemap --write` fixes them (a description, flow, figure or size-evidence error is never drift)
    pub drift_only: bool,
    /// files [`fix_drift`] rewrote
    pub regenerated: usize,
    /// some code map item has no row in descriptions.tsv (the rows to add are in `lines`)
    pub missing_descriptions: bool,
    /// the tree has no sizes.tsv (#553): the size checks were skipped and the cards read n/a
    pub no_size_evidence: bool,
}

/// `--check`, and when the only errors are derived files out of date ([`Outcome::drift_only`]) regenerate them
/// (`--write`) and check again, so the author does not need a second round for drift alone. The files stay uncommitted.
#[must_use]
pub fn fix_drift(root: &Path) -> Outcome {
    // cited lines of flow.json and the figures first: they feed the derived files and fail --check on their own
    let (moved, ambiguous, moved_err) = match cites::reanchor(root) {
        Ok(r) => (r.moved, r.ambiguous, None),
        Err(e) => (Vec::new(), Vec::new(), Some(e)),
    };
    // descriptions.tsv in id order first (#552): a row pasted anywhere lands at its sorted place
    let (sorted, sort_err) = match descr::sort_file(root) {
        Ok((s, d)) => ((s, d), None),
        Err(e) => ((false, 0), Some(e)),
    };
    let (sorted, dropped) = sorted;
    let first = check(root);
    let mut o = if first.ok || !first.drift_only {
        first
    } else {
        match write_all(root) {
            Ok(wrote) => {
                let mut o = check(root);
                let mut lines = vec![format!(
                    "codemap: derived files were out of date (line numbers moved); regenerated {} file(s), commit them:",
                    wrote.len()
                )];
                lines.extend(wrote.iter().map(|w| format!("  wrote {w}")));
                lines.append(&mut o.lines);
                o.lines = lines;
                o.regenerated = wrote.len();
                o
            }
            Err(e) => {
                let mut o = first;
                o.lines.push(format!("codemap: regenerating failed: {e}"));
                o
            }
        }
    };
    if !moved.is_empty() {
        let mut lines = vec!["codemap: cited lines moved; re-anchored by their text, commit them:".to_owned()];
        lines.extend(moved.iter().map(|m| format!("  {m}")));
        lines.append(&mut o.lines);
        o.lines = lines;
        o.regenerated += moved.len();
    }
    if !ambiguous.is_empty() {
        o.ok = false;
        o.lines.push("codemap: citations not moved (the text is on several lines; set the line by hand):".to_owned());
        o.lines.extend(ambiguous.iter().map(|a| format!("  {a}")));
    }
    if sorted {
        let drop = if dropped > 0 { format!(", dropped {dropped} exact duplicate row(s)") } else { String::new() };
        o.lines.insert(0, format!("codemap: docs/codemap/descriptions.tsv was not clean; sorted it by id{drop}, commit it"));
        o.regenerated += 1;
    }
    if let Some(e) = sort_err {
        o.lines.push(format!("codemap: sorting descriptions.tsv failed: {e}"));
    }
    if let Some(e) = moved_err {
        o.lines.push(format!("codemap: re-anchoring citations failed: {e}"));
    }
    let rows = o.missing_descriptions;
    if !o.ok && (rows || o.stale_sizes) {
        o.lines.push(format!(
            "next (in this order): {}{}`git add -A src && git commit` (size evidence binds to HEAD), then `gate --fix-codemap`, then commit docs/codemap",
            if rows { "1. add the descriptions.tsv rows printed above (any place: `codemap --fix-drift` sorts them by id) and replace their two texts; 2. " } else { "" },
            if rows { "" } else { "1. " },
        ));
    }
    o
}

fn stale_report_files(ix: &Index, root: &Path, generator: &str) -> Result<Vec<String>, String> {
    let mut out = Vec::new();
    for (name, text) in reports::reports(ix, generator)? {
        let cur = std::fs::read(root.join("docs/codemap").join(&name)).ok();
        if cur.as_deref() != Some(text.as_bytes()) {
            out.push(name);
        }
    }
    Ok(out)
}

/// sizes.tsv must be exactly what `write_sizes` would serialise from what `read_sizes` reads: a union merge that
/// leaves two `@tag`/`@commit` rows for one build, a row from each side, or a hand edit reorders or reformats rows
/// and fails here (#491). It does not prove the sizes are current for src/ (the source_sha256 digest does).
#[must_use]
pub fn sizes_round_trip_error(root: &Path) -> Option<String> {
    let path = root.join(shape::SIZES);
    if !path.exists() {
        return None;
    }
    let raw = std::fs::read_to_string(&path).ok()?;
    let fix = format!("run: {FIX_SIZES}");
    match shape::read_sizes(root) {
        Ok(m) if shape::sizes_text(&m) == py::newlines(&raw) => None,
        Ok(_) => Some(format!("stale {} (rows differ from their own round trip; {fix})", shape::SIZES)),
        Err(e) => Some(format!("{}: {e} ({fix})", shape::SIZES)),
    }
}

/// `codemap --check`.
#[must_use]
pub fn check(root: &Path) -> Outcome {
    check_as(root, GENERATOR)
}

/// `--check` with the FILES.md generator name (the parity proof runs it as tools/ctx/codemap.py).
#[must_use]
pub fn check_as(root: &Path, generator: &str) -> Outcome {
    let mut errors: Vec<String> = Vec::new();
    let mut lines = Vec::new();
    let mut stale_sizes = false;
    let mut hints: Vec<String> = Vec::new();
    let run = |errors: &mut Vec<String>, lines: &mut Vec<String>, stale_sizes: &mut bool, hints: &mut Vec<String>| -> Result<(), String> {
        let ix = index::build(root, None)?;
        errors.extend(sizes_round_trip_error(root));
        let items = descr::inventory(&ix)?;
        let (descs, desc_at) = descr::read(root)?;
        if items.list.iter().any(|i| !desc_at.contains_key(&i.id)) {
            *hints = missing_rows(&ix, &items, &desc_at);
        }
        errors.extend(descr::errors(&descs));
        errors.extend(descr::unsorted_error(&descs, FIX_DRIFT));
        let have: BTreeSet<&str> = descs.iter().map(|d| d.id.as_str()).collect();
        let want: BTreeSet<&str> = items.list.iter().map(|i| i.id.as_str()).collect();
        errors.extend(want.difference(&have).map(|k| format!("missing description: {k}")));
        errors.extend(have.difference(&want).map(|k| format!("obsolete description: {k}")));
        for it in &items.list {
            if let Some(&i) = desc_at.get(&it.id) {
                let d = &descs[i];
                if d.kind.as_deref() != Some(it.kind) || py::strip(d.owner()).is_empty() || py::strip(d.agent()).is_empty() {
                    errors.push(format!("invalid/empty description: {}", it.id));
                }
            }
        }
        let flow = json::parse(&py::read_text(&root.join("docs/codemap/flow.json"))?)?;
        errors.extend(validate_flow(&ix, &items, &flow)?);
        errors.extend(crate::lanes::errors(root, &items, &ix));
        let mut links = 0;
        let counts = |ix: &Index, items: &Items, descs: &[Desc]| {
            let n = |k: &str| items.list.iter().filter(|i| i.kind == k).count();
            let labels = ix.symbols.iter().filter(|s| s.kind == Kind::Label).count();
            let unclear = descs.iter().filter(|d| [d.owner(), d.agent()].iter().any(|t| t.to_lowercase().starts_with("unclear:"))).count();
            format!(
                "module={}, file={}, function={}, buffer={}, src_files={}, labels={labels}, unclear={unclear}",
                n("module"),
                n("file"),
                n("function") - labels,
                n("buffer"),
                ix.files.keys().filter(|p| p.starts_with("src/")).count()
            )
        };
        let summary;
        if errors.is_empty() {
            let data = page_data(ix, items, descs, desc_at, flow).inspect_err(|e| {
                if e.contains(STALE_DIGEST) {
                    *stale_sizes = true;
                }
            })?;
            let (hooks, _) = hooks_text(&data, false)?;
            let cur = std::fs::read_to_string(root.join("docs/codemap/hooks.tsv")).ok().map(|t| py::newlines(&t));
            if cur.as_deref() != Some(hooks.as_str()) {
                errors.push(format!("stale hooks.tsv (run: {FIX_WRITE})"));
            }
            for (m, text) in all_cards(&data)? {
                let cur = std::fs::read_to_string(root.join(format!("docs/codemap/cards/{m}.md"))).ok().map(|t| py::newlines(&t));
                if cur.as_deref() != Some(text.as_str()) {
                    errors.push(format!("stale card: {m} (run: {FIX_WRITE})"));
                }
                if py::len(&text) >= CARD_LIMIT {
                    errors.push(format!(
                        "card too long: {m} is {} characters, limit {CARD_LIMIT} (fix: shorten docs/modules/{m}.md rule lines or the hook descriptions, then run: {FIX_WRITE})",
                        py::len(&text)
                    ));
                }
            }
            links = verify(&data)?;
            summary = counts(&data.ix, &data.items, &data.descs);
            for name in stale_report_files(&data.ix, root, generator)? {
                errors.push(format!("stale {name} (run: {FIX_WRITE})"));
            }
        } else {
            for name in stale_report_files(&ix, root, generator)? {
                errors.push(format!("stale {name} (run: {FIX_WRITE})"));
            }
            summary = counts(&ix, &items, &descs);
        }
        let verdict = if errors.is_empty() { "OK" } else { "FAIL" };
        lines.push(format!("codemap {verdict}: {summary}; links={links}; errors={}", errors.len()));
        if !root.join(shape::SIZES).exists() {
            lines.push(format!(
                "codemap note: no size evidence ({} absent): bytes read n/a; the digest, coverage, partition and capacity checks are skipped",
                shape::SIZES
            ));
        }
        Ok(())
    };
    if let Err(e) = run(&mut errors, &mut lines, &mut stale_sizes, &mut hints) {
        lines.push(format!("codemap FAIL: {e}"));
        errors.push(e);
    }
    for e in errors.iter().take(30) {
        lines.push(format!("  {e}"));
    }
    if errors.len() > 30 {
        lines.push(format!("  ... {} more errors", errors.len() - 30));
    }
    lines.extend(hints);
    lines.extend(crate::rename::hints(&errors));
    if errors
        .iter()
        .any(|e| e.starts_with("stale figure citation") || e.starts_with("stale shape evidence") || e.starts_with("stale flow evidence"))
    {
        lines.push(format!(
            "fix: cited lines moved; run: {FIX_DRIFT} (re-anchors figure and flow citations by their text; works on an uncommitted tree)"
        ));
    }
    if errors.iter().any(|e| e.contains("rows differ from their own round trip")) {
        lines.push(format!("fix: sizes.tsv has duplicate, reordered or reformatted rows (a merge or hand edit); regenerate it: {FIX_SIZES}"));
    }
    if stale_sizes {
        lines.push(format!(
            "fix: the size evidence predates this src/ tree (sizes.tsv source_sha256); commit src/ first (the evidence binds to HEAD), then run: {FIX_SIZES}"
        ));
    } else if !errors.is_empty() && errors.iter().any(|e| e.contains(FIX_WRITE)) {
        lines.push(format!("fix: regenerate the derived docs/codemap files; run: {FIX_WRITE}"));
    }
    let drift_only = !errors.is_empty() && !stale_sizes && errors.iter().all(|e| e.contains(FIX_WRITE));
    let missing_descriptions = lines.iter().any(|l| l.contains("add these rows to docs/codemap/descriptions.tsv"));
    let sizes_round_trip = errors.iter().any(|e| e.strip_prefix(shape::SIZES).is_some() || e.strip_prefix("stale ").is_some_and(|r| r.starts_with(shape::SIZES)));
    Outcome { ok: errors.is_empty(), lines, stale_sizes, sizes_round_trip, drift_only, regenerated: 0, missing_descriptions, no_size_evidence: !root.join(shape::SIZES).exists() }
}

pub(crate) fn write_if(path: &Path, text: &str, wrote: &mut Vec<String>) -> Result<(), String> {
    if std::fs::read(path).ok().as_deref() == Some(text.as_bytes()) {
        return Ok(());
    }
    if let Some(p) = path.parent() {
        std::fs::create_dir_all(p).map_err(|e| py::io_msg(&e, p))?;
    }
    // atomic (write beside, rename over): an interrupted run never leaves a truncated derived file (#74)
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(".gate-tmp");
    let tmp = std::path::PathBuf::from(tmp);
    std::fs::write(&tmp, text).map_err(|e| py::io_msg(&e, &tmp))?;
    std::fs::rename(&tmp, path).map_err(|e| py::io_msg(&e, path))?;
    wrote.push(path.display().to_string());
    Ok(())
}

/// `--hooks`: hooks.tsv refreshed with the local re/export call edges when present (stock containment and paths;
/// without an export the committed ones are kept), then everything that reads it. Prints the hook summary.
///
/// # Errors
/// What the generators raise.
pub fn write_hooks(root: &Path) -> Result<Vec<String>, String> {
    let d = load(root)?;
    let (text, rows) = hooks_text(&d, true)?;
    println!("{}", hooks::summary(&rows));
    let mut wrote = Vec::new();
    write_if(&root.join("docs/codemap/hooks.tsv"), &text, &mut wrote)?;
    wrote.extend(write_all(root)?);
    Ok(wrote)
}

/// Regenerates everything derivable from the tree: hooks.tsv (offline), the cards and the seven reports. Returns the
/// files that changed.
///
/// # Errors
/// What the generators raise.
pub fn write_all(root: &Path) -> Result<Vec<String>, String> {
    let mut wrote = Vec::new();
    let mut d = load(root)?;
    let (hooks, _) = hooks_text(&d, false)?;
    let hp = root.join("docs/codemap/hooks.tsv");
    let before = wrote.len();
    write_if(&hp, &hooks, &mut wrote)?;
    if wrote.len() != before {
        // the cards read the committed hook table
        d = load(root)?;
    }
    for (m, text) in all_cards(&d)? {
        write_if(&root.join(format!("docs/codemap/cards/{m}.md")), &text, &mut wrote)?;
    }
    for (name, text) in reports::reports(&d.ix, GENERATOR)? {
        write_if(&root.join("docs/codemap").join(name), &text, &mut wrote)?;
    }
    Ok(wrote)
}

/// `--sizes TAG`: sizes.tsv from builds/TAG{r,p,,s,pta}.
///
/// # Errors
/// A missing or malformed build file.
pub fn write_sizes(root: &Path, tag: &str, builds: Option<&Path>) -> Result<Vec<String>, String> {
    let ix = index::build(root, None)?;
    let text = shape::capture(&ix, tag, builds)?;
    let mut wrote = Vec::new();
    write_if(&root.join(shape::SIZES), &text, &mut wrote)?;
    Ok(wrote)
}
/// The counts `codemap.py` prints after writing the reports.
#[must_use]
pub fn report_summary(ix: &Index, out: &Path) -> String {
    let m: BTreeMap<&str, String> = [
        ("calls", ix.calls.len().to_string()),
        ("files", ix.files.len().to_string()),
        ("maps", "0".into()),
        ("out", format!("\"{}\"", out.display())),
        ("resources", ix.resources.len().to_string()),
        ("symbols", ix.symbols.len().to_string()),
    ]
    .into();
    format!("{{{}}}", m.iter().map(|(k, v)| format!("\"{k}\": {v}")).collect::<Vec<_>>().join(", "))
}
