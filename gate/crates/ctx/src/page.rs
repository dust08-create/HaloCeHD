//! The offline map bundle (was tools/ctx/codemap_html.py): map.html with its two data siblings, map-data.js (the
//! page data of `page_data`: records, links, flow, views, shape, digests, counts) and source-data.js (the source text
//! it shows), and their check (`verify_html`). Same inputs, same bytes: the data is serialized as Python's
//! `json.dumps(sort_keys=True, ensure_ascii=False, separators=(',', ':'))`.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::fmt::Write as _;
use std::path::Path;

use codemap::check::{self, Data};
use codemap::descr::Raw;
use codemap::index::Index;
use codemap::json::{self, Dumps, Value, obj, strs};
use codemap::model::{Branch, MemRow, MemSite};
use codemap::py;
use sha2::{Digest, Sha256};

use crate::template::PAGE;

const COMPACT: Dumps = Dumps { sort_keys: true, ensure_ascii: false, compact: true, indent: None };

fn hex_re() -> &'static regex::Regex {
    static R: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| regex::Regex::new(r"0x[0-9A-Fa-f]+").expect("valid regex"));
    &R
}

pub(crate) fn sha256(s: &str) -> String {
    Sha256::digest(s.as_bytes()).iter().fold(String::new(), |mut o, b| {
        let _ = write!(o, "{b:02x}");
        o
    })
}

/// `Path.glob(pattern)` for one `dir/*suffix` or literal pattern: files, relative, sorted.
fn glob_files(root: &Path, pattern: &str) -> Vec<String> {
    match pattern.rsplit_once("/*") {
        Some((dir, suffix)) => codemap::index::list_dir(root, dir, suffix),
        None if root.join(pattern).is_file() => vec![pattern.to_owned()],
        None => vec![],
    }
}

/// `source_script(index)`: every indexed file's text plus the module docs and the map's own inputs.
///
/// # Errors
/// A document that cannot be read as UTF-8.
pub fn source_script(ix: &Index) -> Result<String, String> {
    let mut all: BTreeMap<String, String> = ix.files.iter().map(|(p, f)| (p.clone(), f.text.clone())).collect();
    for pattern in [
        "docs/modules/*.md",
        "docs/codemap/sizes.tsv",
        "docs/codemap/hooks.tsv",
        "docs/codemap/figures/*.json",
        "docs/codemap/flow.json",
        "docs/codemap/overview.json",
        "re/names.tsv",
    ] {
        for p in glob_files(&ix.root, pattern) {
            let text = py::read_text(&ix.root.join(&p))?;
            all.insert(p, text);
        }
    }
    let v = Value::Obj(all.into_iter().map(|(k, t)| (k, Value::Str(t))).collect());
    Ok(format!("window.CODEMAP_SOURCES={};\n", json::dumps(&v, COMPACT).replace('<', "\\u003c")))
}

/// `data_script(data)`.
#[must_use]
pub fn data_script(data: &Value) -> String {
    format!("window.CODEMAP_DATA={};\n", json::dumps(data, COMPACT).replace('<', "\\u003c"))
}

fn site_json(s: &MemSite) -> Value {
    obj(vec![("symbol", (&s.symbol).into()), ("file", (&s.file).into()), ("line", s.line.into()), ("badges", strs(&s.badges))])
}

fn memory_json(r: &MemRow) -> Value {
    let mut o = vec![
        ("id", (&r.id).into()),
        ("name", (&r.name).into()),
        ("module", (&r.module).into()),
        ("file", (&r.file).into()),
        ("line", r.line.into()),
        ("size", (&r.size).into()),
        ("bytes", r.bytes.into()),
        ("lifetime", (&r.lifetime).into()),
        ("lifetime_evidence", (&r.lifetime_evidence).into()),
        ("allocated", Value::Arr(r.allocated.iter().map(site_json).collect())),
        ("freed", Value::Arr(r.freed.iter().map(site_json).collect())),
        ("readers", r.readers.into()),
        ("writers", r.writers.into()),
        ("badges", strs(&r.badges)),
        ("accounting", (&r.accounting).into()),
    ];
    if r.excluded {
        o.push(("excluded", true.into()));
    }
    if r.optional {
        o.push(("optional", true.into()));
    }
    if let Some(c) = &r.condition {
        o.push(("condition", c.into()));
    }
    if let Some((f, l, t)) = &r.lifetime_source {
        o.push(("lifetime_source", obj(vec![("file", f.into()), ("line", (*l).into()), ("text", t.into())])));
    }
    obj(o)
}

fn branch_json(b: &Branch) -> Value {
    obj(vec![
        ("symbol", (&b.symbol).into()),
        ("file", (&b.file).into()),
        ("line", b.line.into()),
        ("condition", (&b.condition).into()),
        ("derived", b.derived.into()),
        ("kind", b.kind.into()),
        ("taken", strs(&b.taken)),
        ("otherwise", strs(&b.otherwise)),
        ("badges", strs(&b.badges)),
    ])
}

/// The record of each registry entry, with the fields `page_data`, `build_views` and `refine` give it.
fn records_json(d: &Data) -> Result<Value, String> {
    let mut out = Vec::new();
    for r in &d.recs.list {
        let mut o: Vec<(&str, Value)> = vec![
            ("id", (&r.id).into()),
            ("kind", (&r.kind).into()),
            ("title", (&r.title).into()),
            ("owner_text", (&r.owner_text).into()),
            ("agent_text", (&r.agent_text).into()),
            ("children", strs(&r.children)),
            ("callers", strs(&r.callers)),
            ("callees", strs(&r.callees)),
        ];
        if r.kind != "phase" {
            o.push(("module", r.module.clone().into()));
        }
        let item = d.items.get(&r.id);
        if let Some(it) = item.filter(|it| it.kind != "module") {
            o.push(("parent", r.parent.clone().into()));
            o.push(("file", r.file.clone().into()));
            o.push(("line", r.line.into()));
            o.push(("end", r.end.into()));
            o.push(("badges", r.badges.clone().unwrap_or_default().into()));
            o.push(("guard", (&r.guard).into()));
            match it.raw {
                Raw::Func(i) => {
                    let s = &d.ix.symbols[i];
                    let key = s.key();
                    let addresses: BTreeSet<&str> = hex_re().find_iter(&s.body).map(|m| m.as_str()).collect();
                    o.push(("addresses", strs(&addresses.into_iter().collect::<Vec<_>>())));
                    let hooks =
                        d.ix.hooks
                            .iter()
                            .filter(|h| h.target == key)
                            .map(|h| obj(vec![("site", (&h.site).into()), ("file", (&h.file).into()), ("line", h.line.into())]))
                            .collect();
                    o.push(("hooks", Value::Arr(hooks)));
                    o.push((
                        "facts",
                        obj(vec![
                            ("signature", (&s.signature).into()),
                            ("phases", strs(&s.phases)),
                            ("regions", strs(&s.regions)),
                            ("reads", strs(&s.reads)),
                            ("writes", strs(&s.writes)),
                            ("addresses", strs(&s.addresses)),
                        ]),
                    ));
                }
                Raw::Buf(i) => {
                    let b = &d.ix.resources[i];
                    o.push((
                        "facts",
                        obj(vec![
                            ("size", (&b.size).into()),
                            ("lifetime", (&b.lifetime).into()),
                            ("flavour", (&b.flavour).into()),
                            ("readers", strs(&b.readers)),
                            ("writers", strs(&b.writers)),
                            ("owner", (&b.owner).into()),
                        ]),
                    ));
                }
                Raw::File | Raw::Module => {}
            }
        } else if r.kind == "phase" {
            let pid = r.id.strip_prefix("phase:").unwrap_or(&r.id);
            let phase = d.flow.get("phases").arr().iter().rev().find(|p| p.get("id").str() == pid).ok_or_else(|| format!("'{pid}'"))?;
            o.push(("entries", phase.get("entries").clone()));
        } else if r.kind == "allocation" {
            o.push(("parent", r.parent.clone().into()));
            o.push(("file", r.file.clone().into()));
            o.push(("line", r.line.into()));
            o.push(("end", r.end.into()));
            o.push(("badges", r.badges.clone().unwrap_or_default().into()));
        } else if let Some(b) = &r.badges {
            o.push(("badges", strs(b)));
        }
        out.push((r.id.clone(), obj(o)));
    }
    Ok(Value::Obj(out))
}

/// The chart lanes, branch scopes and totals of `build_views`.
fn views_json(d: &Data) -> Result<Value, String> {
    let v = &d.views;
    let phases = d.flow.get("phases").arr();
    let phase = |id: &str| phases.iter().rev().find(|p| p.get("id").str() == id).ok_or_else(|| format!("'{id}'"));
    let setup = phase("setup")?.get("entries").arr();
    let diag = phase("diagnostics")?.get("entries").arr();
    let lane = |id: &str, title: &str, entries: Vec<Value>| {
        Value::Arr(vec![obj(vec![("id", id.into()), ("title", title.into()), ("entries", Value::Arr(entries))])])
    };
    // the lanes are data (docs/codemap/lanes.tsv, #193): the same rows `build_views` reads
    let crash_names = codemap::lanes::symbols(&d.ix.root, "crash")?;
    let mode_names = codemap::lanes::symbols(&d.ix.root, "mode")?;
    let crash: Vec<Value> = d
        .items
        .list
        .iter()
        .filter(|it| it.kind == "function" && crash_names.contains(&it.name))
        .map(|it| obj(vec![("id", (&it.id).into()), ("module", d.recs.module(&it.id).map(str::to_owned).into())]))
        .collect();
    let charts: Vec<(String, Value)> = vec![
        ("frame".into(), Value::Arr(phases.iter().filter(|p| !["setup", "diagnostics"].contains(&p.get("id").str())).cloned().collect())),
        (
            "boot".into(),
            lane("boot", "Boot / install hooks", setup.iter().filter(|e| !mode_names.iter().any(|m| m == e.get("symbol").str())).cloned().collect()),
        ),
        (
            "mode".into(),
            lane("mode", "Mode change · after Present", setup.iter().filter(|e| mode_names.iter().any(|m| m == e.get("symbol").str())).cloned().collect()),
        ),
        ("crash".into(), lane("crash", "Crash / hang callbacks · asynchronous", crash)),
        (
            "dev".into(),
            lane("dev", "Dev / playtest service callbacks", diag.iter().filter(|e| e.get("module").str() != "crash").cloned().collect()),
        ),
    ];
    let branches_of = |k: &str| v.branch_at.get(k).map_or(&[][..], |&i| v.branches[i].1.as_slice());
    let mut scopes = Vec::new();
    for (chart, lanes) in &charts {
        let roots: BTreeSet<&str> = lanes.arr().iter().flat_map(|p| p.get("entries").arr().iter().map(|e| e.get("id").str())).collect();
        let mut scope: BTreeSet<&str> = roots.clone();
        scope.extend(v.edges.iter().filter(|e| e.kind == "call" && roots.contains(e.source.as_str())).map(|e| e.target.as_str()));
        let values: Vec<&Branch> = scope.iter().flat_map(|k| branches_of(k)).collect();
        let derived = values.iter().filter(|b| b.derived).count();
        scopes.push((
            chart.clone(),
            obj(vec![("derived", derived.into()), ("not_derived", (values.len() - derived).into()), ("routines", scope.len().into())]),
        ));
    }
    let derived = v.branches.iter().flat_map(|(_, rows)| rows).filter(|b| b.derived).count();
    let total: usize = v.branches.iter().map(|(_, rows)| rows.len()).sum();
    let mut by_module: Vec<(String, [i128; 3])> = Vec::new();
    let mut by_life: Vec<(String, [i128; 3])> =
        ["static in the cave", "allocated at boot", "per mode change", "per map", "per frame", "unknown"]
            .iter()
            .map(|k| ((*k).to_owned(), [0; 3]))
            .collect();
    for r in &v.memory {
        if !r.badges.iter().any(|b| b == "release") || r.excluded || r.accounting.starts_with("documented") {
            continue;
        }
        for (group, key) in [(&mut by_module, &r.module), (&mut by_life, &r.lifetime)] {
            let at = if let Some(i) = group.iter().position(|(k, _)| k == key) {
                i
            } else {
                group.push((key.clone(), [0; 3]));
                group.len() - 1
            };
            let t = &mut group[at].1;
            t[2] += 1;
            match r.bytes {
                None => t[1] += 1,
                Some(b) => t[0] += b,
            }
        }
    }
    let totals = |g: Vec<(String, [i128; 3])>| {
        Value::Obj(
            g.into_iter().map(|(k, t)| (k, obj(vec![("bytes", t[0].into()), ("unknown", t[1].into()), ("rows", t[2].into())]))).collect(),
        )
    };
    Ok(obj(vec![
        ("modules", strs(&v.modules)),
        ("edges", Value::Arr(v.edges.iter().map(codemap::model::Edge::json).collect())),
        (
            "unknown",
            Value::Arr(
                v.unknown
                    .iter()
                    .map(|u| {
                        obj(vec![
                            ("symbol", (&u.symbol).into()),
                            ("file", (&u.file).into()),
                            ("line", u.line.into()),
                            ("text", (&u.text).into()),
                            ("badges", strs(&u.badges)),
                        ])
                    })
                    .collect(),
            ),
        ),
        (
            "branches",
            Value::Obj(v.branches.iter().map(|(k, rows)| (k.clone(), Value::Arr(rows.iter().map(branch_json).collect()))).collect()),
        ),
        ("memory", Value::Arr(v.memory.iter().map(memory_json).collect())),
        (
            "operations",
            Value::Arr(
                v.operations
                    .iter()
                    .map(|o| {
                        obj(vec![
                            ("symbol", (&o.symbol).into()),
                            ("target", (&o.target).into()),
                            ("file", (&o.file).into()),
                            ("line", o.line.into()),
                            ("action", (&o.action).into()),
                            ("buffers", strs(&o.buffers)),
                            ("badges", strs(&o.badges)),
                            ("evidence", o.evidence.into()),
                        ])
                    })
                    .collect(),
            ),
        ),
        ("charts", Value::Obj(charts)),
        ("branch_scopes", Value::Obj(scopes)),
        ("branch_counts", obj(vec![("derived", derived.into()), ("not_derived", (total - derived).into())])),
        ("totals", obj(vec![("module", totals(by_module)), ("lifetime", totals(by_life))])),
    ]))
}

/// `page_data(index, items, descriptions, flow)` as the data file holds it.
///
/// # Errors
/// A source document that cannot be read, or a flow without the phases the views name.
pub fn page_data(d: &Data, source_js: &str) -> Result<Value, String> {
    let unclear = d.descs.iter().filter(|x| [x.owner(), x.agent()].iter().any(|t| t.to_lowercase().starts_with("unclear:"))).count();
    let n = |k: codemap::index::Kind| d.ix.symbols.iter().filter(|s| s.kind == k).count();
    Ok(obj(vec![
        ("records", records_json(d)?),
        ("links", Value::Arr(d.links.iter().map(|(a, b)| strs(&[a, b])).collect())),
        ("flow", d.flow.clone()),
        ("views", views_json(d)?),
        ("shape", d.shape.json.clone()),
        ("source_sha256", sha256(source_js).into()),
        (
            "stats",
            obj(vec![
                ("unclear", unclear.into()),
                ("files", d.ix.files.len().into()),
                ("functions", n(codemap::index::Kind::Func).into()),
                ("labels", n(codemap::index::Kind::Label).into()),
                ("resources", d.ix.resources.len().into()),
            ]),
        ),
    ]))
}

/// The three generated files.
pub struct Bundle {
    pub page: String,
    pub page_js: String,
    pub source_js: String,
}

/// `render(index)` with its data siblings: the page, map-data.js and source-data.js of the tree at `root`.
///
/// # Errors
/// A flow that does not validate (the errors joined, as Python's ValueError), or what loading the map raises.
pub fn bundle(root: &Path) -> Result<(Bundle, Data), String> {
    let d = check::load(root)?;
    let errors = check::validate_flow(&d.ix, &d.items, &d.flow)?;
    if !errors.is_empty() {
        return Err(errors.join("; "));
    }
    let source_js = source_script(&d.ix)?;
    let data = page_data(&d, &source_js)?;
    let page_js = data_script(&data);
    let phases = d.flow.get("phases").arr();
    let title = |id: &str| phases.iter().find(|p| p.get("id").str() == id).map(|p| p.get("title").str().to_owned()).ok_or("StopIteration");
    let mut diagram = String::new();
    for p in phases {
        let id = p.get("id").str();
        let _ = write!(
            diagram,
            "<a class=\"box\" href=\"#phase:{id}\"><strong>{}</strong><span class=\"description\" data-description=\"phase:{id}\">{}</span></a>",
            py::html_escape(p.get("title").str()),
            py::html_escape(p.get("owner_text").str())
        );
    }
    diagram.push_str("<div class=\"arrows\" aria-label=\"Connections\">");
    for e in d.flow.get("edges").arr() {
        let (from, to) = (e.get("from").str(), e.get("to").str());
        let _ = write!(
            diagram,
            "<p><a href=\"#phase:{from}\">{}</a> {} <a href=\"#phase:{to}\">{}</a><span class=\"description\" data-owner=\"{}\" data-agent=\"{}\"> · {}</span></p>",
            py::html_escape(&title(from)?),
            if e.get("conditional").truthy() { "⇢ conditional" } else { "→" },
            py::html_escape(&title(to)?),
            py::html_escape(e.get("owner_text").str()),
            py::html_escape(e.get("agent_text").str()),
            py::html_escape(e.get("owner_text").str())
        );
    }
    diagram.push_str("</div>");
    let modules = codemap::descr::modules(root)?;
    let nav = modules.iter().fold(String::new(), |mut s, (m, _)| {
        let _ = write!(s, "<a href=\"#module:{m}\">{}</a>", py::html_escape(m));
        s
    });
    let blob = format!("{{\"external\": \"map-data.js\", \"sha256\": \"{}\"}}", sha256(&page_js));
    let view = |f: &str| py::read_text(&root.join("tools/ctx/views").join(f));
    let js = format!("{}\n{}\n{}", view("ui.js")?, view("shape.js")?, view("architecture.js")?);
    let page = PAGE
        .replace("/*SHAPE_CSS*/", &view("shape.css")?)
        .replace("<!--DIAGRAM-->", &diagram)
        .replace("<!--NAV-->", &nav)
        .replace("/*DATA*/", &blob)
        .replace("/*VIEWS_JS*/", &js);
    Ok((Bundle { page, page_js, source_js }, d))
}

/// What `MapParser` reads from the page: element ids, local links, the data element's text.
#[derive(Debug, Default)]
pub struct Parsed {
    pub ids: BTreeSet<String>,
    pub hrefs: Vec<String>,
    pub blob: String,
}

/// `html.unescape` for the entities `html.escape` writes, plus numeric references.
pub(crate) fn unescape(s: &str) -> String {
    if !s.contains('&') {
        return s.to_owned();
    }
    let mut out = String::new();
    let mut rest = s;
    while let Some(p) = rest.find('&') {
        out.push_str(&rest[..p]);
        rest = &rest[p..];
        let end = rest.find(';').filter(|&e| e <= 12);
        let ent = end.map(|e| &rest[1..e]);
        let ch = match ent {
            Some("amp") => Some('&'),
            Some("lt") => Some('<'),
            Some("gt") => Some('>'),
            Some("quot") => Some('"'),
            Some("apos") => Some('\''),
            Some(e) if e.starts_with("#x") || e.starts_with("#X") => u32::from_str_radix(&e[2..], 16).ok().and_then(char::from_u32),
            Some(e) if e.starts_with('#') => e[1..].parse().ok().and_then(char::from_u32),
            _ => None,
        };
        if let (Some(c), Some(e)) = (ch, end) {
            out.push(c);
            rest = &rest[e + 1..];
        } else {
            out.push('&');
            rest = &rest[1..];
        }
    }
    out.push_str(rest);
    out
}

/// Parses one start tag body (`a href="#x" id=y`): the lowercased tag name and its attributes, last value winning.
fn tag_attrs(body: &str) -> (String, BTreeMap<String, String>) {
    let c: Vec<char> = body.chars().collect();
    let mut i = 0;
    while i < c.len() && !c[i].is_whitespace() && c[i] != '/' {
        i += 1;
    }
    let name: String = c[..i].iter().collect::<String>().to_lowercase();
    let mut attrs = BTreeMap::new();
    loop {
        while i < c.len() && (c[i].is_whitespace() || c[i] == '/') {
            i += 1;
        }
        if i >= c.len() {
            break;
        }
        let st = i;
        while i < c.len() && !c[i].is_whitespace() && c[i] != '=' && c[i] != '/' {
            i += 1;
        }
        let key: String = c[st..i].iter().collect::<String>().to_lowercase();
        while i < c.len() && c[i].is_whitespace() {
            i += 1;
        }
        let mut value = String::new();
        if i < c.len() && c[i] == '=' {
            i += 1;
            while i < c.len() && c[i].is_whitespace() {
                i += 1;
            }
            if i < c.len() && (c[i] == '"' || c[i] == '\'') {
                let q = c[i];
                i += 1;
                let vs = i;
                while i < c.len() && c[i] != q {
                    i += 1;
                }
                value = c[vs..i].iter().collect();
                i += 1;
            } else {
                let vs = i;
                while i < c.len() && !c[i].is_whitespace() {
                    i += 1;
                }
                value = c[vs..i].iter().collect();
            }
        }
        if !key.is_empty() {
            attrs.insert(key, unescape(&value));
        }
    }
    (name, attrs)
}

/// `MapParser().feed(page)`: ids (unique), `<a>` links (local hash links only), the `map-data` script text, and no
/// external dependency except the two data siblings.
///
/// # Errors
/// Python's ValueError messages.
pub fn parse_page(page: &str) -> Result<Parsed, String> {
    let mut p = Parsed::default();
    let mut rest = page;
    while let Some(lt) = rest.find('<') {
        rest = &rest[lt..];
        if let Some(r) = rest.strip_prefix("<!--") {
            rest = r.find("-->").map_or("", |e| &r[e + 3..]);
            continue;
        }
        if rest.starts_with("<!") || rest.starts_with("</") || rest.starts_with("<?") {
            rest = rest.find('>').map_or("", |e| &rest[e + 1..]);
            continue;
        }
        if !rest[1..].starts_with(|c: char| c.is_ascii_alphabetic()) {
            rest = &rest[1..];
            continue;
        }
        let Some(gt) = rest.find('>') else { break };
        let (tag, attrs) = tag_attrs(&rest[1..gt]);
        rest = &rest[gt + 1..];
        if let Some(id) = attrs.get("id").filter(|x| !x.is_empty() && !p.ids.insert((*x).clone())) {
            return Err(format!("duplicate HTML id: {id}"));
        }
        if tag == "a" {
            let href = attrs.get("href").map_or("", String::as_str);
            let Some(h) = href.strip_prefix('#') else { return Err("map links must be local hash links".into()) };
            p.hrefs.push(h.to_owned());
        }
        let src = attrs.get("src").filter(|x| !x.is_empty());
        let href = attrs.get("href").filter(|x| !x.is_empty());
        if ["script", "link", "img", "iframe"].contains(&tag.as_str())
            && (src.is_some() || href.is_some())
            && (tag != "script" || !src.is_some_and(|s| s == "source-data.js" || s == "map-data.js"))
        {
            return Err("external dependency in offline map".into());
        }
        if tag == "script" || tag == "style" {
            let close = format!("</{tag}");
            let end = rest.to_lowercase().find(&close).unwrap_or(rest.len());
            if tag == "script" && attrs.get("id").is_some_and(|x| x == "map-data") {
                p.blob.push_str(&rest[..end]);
            }
            rest = &rest[end..];
        }
    }
    Ok(p)
}

/// `verify_html(page, source_js, page_js)`: the page's own links and ids, both digests, then the data checks of
/// `codemap --check` with the page's links. Returns the number of links checked.
///
/// # Errors
/// The first failure, with Python's message.
pub fn verify_html(b: &Bundle, d: &Data) -> Result<usize, String> {
    let parsed = parse_page(&b.page)?;
    let blob = json::parse(&parsed.blob)?;
    if blob.has("external") {
        if !b.page_js.starts_with("window.CODEMAP_DATA=") || !b.page_js.ends_with(";\n") {
            return Err("invalid map-data.js wrapper".into());
        }
        if sha256(&b.page_js) != blob.get("sha256").str() {
            return Err("stale map-data.js digest".into());
        }
    }
    if !b.source_js.starts_with("window.CODEMAP_SOURCES=") || !b.source_js.ends_with(";\n") {
        return Err("invalid source-data.js wrapper".into());
    }
    let ids: HashSet<String> = parsed.ids.into_iter().collect();
    check::verify_links(d, &parsed.hrefs, &ids)
}

/// `codemap_html.py [--capture-sizes TAG]`: refreshes the derived map files (and first the size evidence), writes
/// the bundle into docs/codemap and prints its sizes and the link count.
///
/// # Errors
/// What the generators or the check raise, or a file that cannot be written.
pub fn write(root: &Path, capture: Option<&str>) -> Result<(), String> {
    let mut wrote = Vec::new();
    if let Some(tag) = capture {
        wrote.extend(check::write_sizes(root, tag, None)?);
    }
    wrote.extend(check::write_all(root)?);
    for w in &wrote {
        println!("wrote {w}");
    }
    println!("codemap: {} file(s) changed", wrote.len());
    let (b, d) = bundle(root)?;
    let links = verify_html(&b, &d)?;
    let dir = root.join("docs/codemap");
    for (name, text) in [("map-data.js", &b.page_js), ("source-data.js", &b.source_js), ("map.html", &b.page)] {
        std::fs::write(dir.join(name), text).map_err(|e| py::io_msg(&e, &dir.join(name)))?;
    }
    for name in ["map.html", "map-data.js", "source-data.js"] {
        let size = std::fs::metadata(dir.join(name)).map_err(|e| py::io_msg(&e, &dir.join(name)))?.len();
        println!("{name}: {}", codemap::units::human(i128::from(size)));
    }
    println!("{links} internal links checked; offline relative source data");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parser_reads_ids_links_and_data() {
        let p = parse_page("<!doctype html><a href=\"#x\" id=\"a\">t</a><script type=\"application/json\" id=\"map-data\">{\"k\": 1}</script><script src=\"map-data.js\"></script><script>if(a<b){'<a href=\"x\">'}</script>").unwrap();
        assert_eq!(p.hrefs, ["x"]);
        assert_eq!(p.blob, "{\"k\": 1}");
        assert!(p.ids.contains("map-data"));
        assert_eq!(parse_page("<a href=\"http://x\">").unwrap_err(), "map links must be local hash links");
        assert_eq!(parse_page("<img src=\"x.png\">").unwrap_err(), "external dependency in offline map");
        assert_eq!(parse_page("<p id=a></p><p id=a>").unwrap_err(), "duplicate HTML id: a");
        assert_eq!(unescape("a &amp; b &#x27;c&#39; &lt;"), "a & b 'c' <");
    }
}
