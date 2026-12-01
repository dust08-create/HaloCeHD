//! The map's page data (tools/ctx/codemap_html.py `page_data`) and its views (tools/ctx/views/model.py and
//! memory_facts.py): records, call / stock / hook edges, branch evidence, memory rows, operations and charts.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use crate::badges::{ALL, Badges, ordered_names};
use crate::descr::{Desc, Items, Raw};
use crate::index::{Index, Kind, Sym, call_re, close_at, is_kw, re, resolve_sym};
use crate::json::Value;
use crate::py;
use crate::sizes::Sizes;

#[derive(Debug, Clone, Default)]
pub struct Rec {
    pub id: String,
    pub kind: String,
    pub module: Option<String>,
    pub title: String,
    pub owner_text: String,
    pub agent_text: String,
    pub children: Vec<String>,
    pub callers: Vec<String>,
    pub callees: Vec<String>,
    pub parent: Option<String>,
    pub file: Option<String>,
    pub line: usize,
    pub end: usize,
    pub badges: Option<Vec<String>>,
    pub guard: String,
}

#[derive(Debug, Clone, Default)]
pub struct Records {
    pub list: Vec<Rec>,
    pub at: HashMap<String, usize>,
}

impl Records {
    #[must_use]
    pub fn get(&self, k: &str) -> Option<&Rec> {
        self.at.get(k).map(|&i| &self.list[i])
    }
    pub fn get_mut(&mut self, k: &str) -> Option<&mut Rec> {
        self.at.get(k).map(|&i| &mut self.list[i])
    }
    #[must_use]
    pub fn contains(&self, k: &str) -> bool {
        self.at.contains_key(k)
    }
    pub fn insert(&mut self, r: Rec) {
        if let Some(&i) = self.at.get(&r.id) {
            self.list[i] = r;
        } else {
            self.at.insert(r.id.clone(), self.list.len());
            self.list.push(r);
        }
    }
    #[must_use]
    pub fn module(&self, k: &str) -> Option<&str> {
        self.get(k).and_then(|r| r.module.as_deref())
    }
    #[must_use]
    pub fn badges(&self, k: &str) -> Vec<String> {
        self.get(k).and_then(|r| r.badges.clone()).unwrap_or_default()
    }
}

#[derive(Debug, Clone)]
pub struct Edge {
    pub source: String,
    pub target: String,
    pub kind: &'static str,
    pub badges: Vec<String>,
    pub file: Option<String>,
    pub line: Option<usize>,
    pub site: Option<String>,
}

impl Edge {
    /// The edge as the page data holds it: a call has no place, a stock call no site.
    #[must_use]
    pub fn json(&self) -> Value {
        let mut o = vec![
            ("source".to_owned(), Value::from(&self.source)),
            ("target".to_owned(), Value::from(&self.target)),
            ("kind".to_owned(), Value::from(self.kind)),
        ];
        if let Some(s) = &self.site {
            o.push(("site".into(), s.into()));
        }
        if let Some(f) = &self.file {
            o.push(("file".into(), f.into()));
        }
        if let Some(l) = self.line {
            o.push(("line".into(), l.into()));
        }
        o.push(("badges".into(), crate::json::strs(&self.badges)));
        Value::Obj(o)
    }
}

#[derive(Debug, Clone)]
pub struct Branch {
    pub symbol: String,
    pub file: String,
    pub line: usize,
    pub condition: String,
    pub derived: bool,
    pub kind: &'static str,
    pub taken: Vec<String>,
    pub otherwise: Vec<String>,
    /// `sorted(availability.get((file, line)))`
    pub badges: Vec<String>,
}

/// One unresolved call of a routine (`unknown` rows): import pointers, register calls, callbacks, macros.
#[derive(Debug, Clone)]
pub struct Unknown {
    pub symbol: String,
    pub file: String,
    pub line: usize,
    pub text: String,
    pub badges: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct MemSite {
    pub symbol: String,
    pub file: String,
    pub line: usize,
    pub badges: Vec<String>,
}

#[derive(Debug, Clone, Default)]
pub struct MemRow {
    pub id: String,
    pub name: String,
    pub module: String,
    pub file: String,
    pub line: usize,
    pub size: String,
    pub bytes: Option<i128>,
    pub lifetime: String,
    pub lifetime_evidence: String,
    pub allocated: Vec<MemSite>,
    pub freed: Vec<MemSite>,
    pub readers: usize,
    pub writers: usize,
    pub badges: Vec<String>,
    pub accounting: String,
    pub excluded: bool,
    pub optional: bool,
    pub condition: Option<String>,
    /// memory_facts `lifetime_source`: (file, line, text)
    pub lifetime_source: Option<(String, usize, String)>,
}

#[derive(Debug, Clone)]
pub struct Op {
    pub symbol: String,
    pub target: String,
    pub file: String,
    pub line: usize,
    pub action: String,
    pub buffers: Vec<String>,
    pub badges: Vec<String>,
    pub evidence: &'static str,
}

#[derive(Debug, Clone, Default)]
pub struct Views {
    pub modules: Vec<String>,
    pub edges: Vec<Edge>,
    pub unknown: Vec<Unknown>,
    /// insertion order of the Python dict (the symbols' order)
    pub branches: Vec<(String, Vec<Branch>)>,
    pub branch_at: HashMap<String, usize>,
    pub memory: Vec<MemRow>,
    pub operations: Vec<Op>,
    /// chart -> lanes -> entry ids
    pub charts: Vec<(String, Vec<Vec<String>>)>,
}

impl Views {
    #[must_use]
    pub fn branch_count(&self, k: &str) -> usize {
        self.branch_at.get(k).map_or(0, |&i| self.branches[i].1.len())
    }
}

/// One call site: (name, line, offset in the body).
type CallSite = (String, usize, usize);

/// `call_sites(symbol)`.
#[must_use]
pub fn call_sites(s: &Sym) -> Vec<CallSite> {
    let body = &s.body;
    let base = s.body_line();
    let ln = |p: usize| base + body[..p].matches('\n').count();
    let mut out = Vec::new();
    match s.kind {
        Kind::Label => {
            for c in re!(r"(?m)^\s*(?:call|j[a-z]{1,4})\s+(?:dword\s+|near\s+)?([^;\n]+)").captures_iter(body) {
                let g = c.get(1).expect("g");
                out.push((py::strip(g.as_str()).to_owned(), ln(g.start()), g.start()));
            }
            for c in re!(r"GM_THUNK\s+\w+,\s*\w+,\s*(\w+)|push\s+dword\s+(0x[0-9a-fA-F]+)\s*\n\s*push\s+dword\s+GM_\w+").captures_iter(body)
            {
                let m = c.get(0).expect("m");
                let name = c.get(1).or_else(|| c.get(2)).map_or("", |g| g.as_str());
                out.push((name.to_owned(), ln(m.start()), m.start()));
            }
            for c in re!(r"FR_KCALL\s+\w+,\s*(\w+),\s*(\w+)").captures_iter(body) {
                let m = c.get(0).expect("m");
                out.push((c[2].to_owned(), ln(m.start()), m.start()));
            }
        }
        Kind::Func => {
            for c in call_re().captures_iter(body) {
                let m = c.get(0).expect("m");
                if !is_kw(&c[1]) {
                    out.push((c[1].to_owned(), ln(m.start()), m.start()));
                }
            }
            for c in re!(r"\(\s*\*\s*(\w+)\s*\)\s*\(").captures_iter(body) {
                let m = c.get(0).expect("m");
                out.push((format!("*{}", &c[1]), ln(m.start()), m.start()));
            }
            for c in re!(r"\b(0x[0-9a-fA-F]+)[uUlL]*\s*\)\s*\(").captures_iter(body) {
                let m = c.get(0).expect("m");
                out.push((c[1].to_owned(), ln(m.start()), m.start()));
            }
        }
        Kind::Py => {}
    }
    out
}

/// A resolved site of a routine: (line, target, offset); the offset is None for line-only test sites.
pub type Site = (usize, String, Option<usize>);

/// `decisions(symbol, sites, availability)`.
#[must_use]
pub fn decisions(s: &Sym, view_id: &str, sites: &[Site], av: &Badges) -> Vec<Branch> {
    let original = &s.body;
    let body: String = if s.kind == Kind::Func {
        py::splitlines_keep(original, true)
            .iter()
            .map(|l| {
                if re!(r"^\s*#").is_match(l) {
                    l.chars().map(|c| if c == '\n' { "\n".to_owned() } else { " ".repeat(c.len_utf8()) }).collect()
                } else {
                    (*l).to_owned()
                }
            })
            .collect()
    } else {
        original.clone()
    };
    let base = s.body_line();
    let mut rows: Vec<Branch> = Vec::new();
    let add = |rows: &mut Vec<Branch>, line: usize, cond: String, yes: Vec<String>, no: Vec<String>, derived: bool, kind: &'static str| {
        let y: BTreeSet<String> = yes.into_iter().collect();
        let n: BTreeSet<String> = no.into_iter().collect();
        rows.push(Branch {
            symbol: view_id.to_owned(),
            file: s.file.clone(),
            badges: av.at(&s.file, line),
            line,
            condition: cond,
            derived,
            kind,
            taken: y.into_iter().collect(),
            otherwise: n.into_iter().collect(),
        });
    };
    let nl = |p: usize| body[..p.min(body.len())].matches('\n').count();
    if s.kind == Kind::Func {
        let statement_end = |start: usize| -> Option<usize> {
            let mut st = start;
            while let Some(c) = body.get(st..).and_then(|r| r.chars().next()) {
                if !py::space(c) {
                    break;
                }
                st += c.len_utf8();
            }
            if body.as_bytes().get(st) == Some(&b'{') {
                return Some(crate::index::after_char(&body, close_at(&body, st, b'{', b'}')));
            }
            if re!(r"^(?:if|for|while)\b").is_match(body.get(st..).unwrap_or("")) {
                return None;
            }
            body.get(st..).and_then(|r| r.find(';')).map(|e| st + e + 1)
        };
        let targets = |start: usize, end: usize| -> Vec<String> {
            let (lo, hi) = (base + nl(start), base + nl(end));
            sites
                .iter()
                .filter(|(line, _, off)| off.map_or(lo <= *line && *line <= hi, |o| start <= o && o < end))
                .map(|(_, t, _)| t.clone())
                .collect()
        };
        for c in re!(r"\b(if|switch|while)\s*\(").captures_iter(&body) {
            let m = c.get(0).expect("m");
            let Some(opening) = body[m.start()..].find('(').map(|p| p + m.start()) else { continue };
            let close = close_at(&body, opening, b'(', b')');
            let condition = py::squash(body.get(opening + 1..close).unwrap_or(""));
            let after = crate::index::after_char(&body, close);
            let end = statement_end(after);
            let line = base + nl(m.start());
            let Some(end) = end.filter(|_| &c[1] != "switch") else {
                add(&mut rows, line, format!("{condition} · branch condition not derived (arm mapping)"), vec![], vec![], false, "runtime");
                continue;
            };
            let yes = targets(after, end);
            let mut no = Vec::new();
            if let Some(t) = re!(r"^\s*else\b").find(&body[end..]) {
                let start_else = end + t.end();
                if let Some(end_else) = statement_end(start_else) {
                    no = targets(start_else, end_else);
                }
            } else if !crate::py::find_words(body.get(after..end).unwrap_or(""), "return").is_empty() {
                let pre = &body[..m.start()];
                let depth = i64::try_from(pre.matches('{').count()).unwrap_or(0) - i64::try_from(pre.matches('}').count()).unwrap_or(0);
                let (mut stop, mut current) = (body.len(), depth);
                for (p, ch) in body.bytes().enumerate().skip(end) {
                    current += i64::from(ch == b'{') - i64::from(ch == b'}');
                    if current < depth {
                        stop = p;
                        break;
                    }
                }
                no = targets(end, stop);
            }
            add(&mut rows, line, condition, yes, no, true, "runtime");
        }
        for (p, _) in body.match_indices('?') {
            add(&mut rows, base + nl(p), "branch condition not derived (ternary)".into(), vec![], vec![], false, "runtime");
        }
    } else if s.kind == Kind::Label {
        let lines = py::splitlines(&body);
        let mut labels: HashMap<&str, usize> = HashMap::new();
        for (i, t) in lines.iter().enumerate() {
            if let Some(m) = re!(r"^\s*([.\w]+):").captures(t) {
                labels.insert(m.get(1).expect("g").as_str(), i);
            }
        }
        let mut by_line: HashMap<i64, Vec<String>> = HashMap::new();
        for (line, t, _) in sites {
            let k = i64::try_from(*line).unwrap_or(0) - i64::try_from(base).unwrap_or(0);
            by_line.entry(k).or_default().push(t.clone());
        }
        let at = |i: usize| by_line.get(&i64::try_from(i).unwrap_or(-1)).cloned().unwrap_or_default();
        let reachable = |start: usize| -> Vec<String> {
            let mut seen = BTreeSet::new();
            let mut todo = vec![start];
            let mut found: BTreeSet<String> = BTreeSet::new();
            while let Some(i) = todo.pop() {
                if i >= lines.len() || !seen.insert(i) {
                    continue;
                }
                found.extend(at(i));
                let code = py::strip(lines[i]);
                if let Some(b) = re!(r"^(j\w+|loop\w*)\s+([.\w]+)").captures(code) {
                    if let Some(&t) = labels.get(&b[2]) {
                        todo.push(t);
                    }
                    if &b[1] != "jmp" {
                        todo.push(i + 1);
                    }
                } else if !re!(r"^(?:ret\w*|iretd|ud2)\b").is_match(code) {
                    todo.push(i + 1);
                }
            }
            found.into_iter().collect()
        };
        for (i, text) in lines.iter().enumerate() {
            let Some(m) = re!(r"^\s*(j\w+|loop\w*)\s+(\S+)").captures(text) else { continue };
            let (op, target) = (&m[1], &m[2]);
            if op == "jmp" {
                continue;
            }
            let mut compare: Option<(String, String)> = None;
            for previous in lines[i.saturating_sub(5)..i].iter().rev() {
                let code = re!(r"^\s*[.\w]+:").replace(previous, "");
                let code = py::strip(&code);
                if code.is_empty() {
                    continue;
                }
                if code.starts_with('%') {
                    break;
                }
                if let Some(t) = re!(r"^(cmp|test)\s+(.+)").captures(code) {
                    compare = Some((t[1].to_owned(), py::strip(&t[2]).to_owned()));
                    break;
                }
                if !re!(r"^(?:mov\w*|lea|push\w*|pop\w*)\b").is_match(code) {
                    break;
                }
            }
            let cond = compare
                .as_ref()
                .map_or_else(|| format!("branch condition not derived · {op} {target}"), |(a, b)| format!("{a} {b} → {op} {target}"));
            let yes = labels.get(target).map_or_else(|| at(i), |&t| reachable(t));
            add(&mut rows, base + i, cond, yes, reachable(i + 1), compare.is_some(), "runtime");
        }
    }
    if s.flavour != "all" {
        add(&mut rows, s.line, format!("build: {}", s.flavour), sites.iter().map(|x| x.1.clone()).collect(), vec![], true, "build");
    }
    let lines = py::splitlines(original);
    let dre = re!(r"^\s*[#%](if\w*|elif\w*|else|endif)\b");
    for (i, text) in lines.iter().enumerate() {
        let Some(m) = re!(r"^\s*[#%](if\w*|elif\w*)\b\s*(.*)").captures(text) else { continue };
        let (mut depth, mut arm_end, mut end) = (0usize, lines.len(), lines.len());
        for (j, l) in lines.iter().enumerate().skip(i + 1) {
            let Some(d) = dre.captures(l) else { continue };
            let op = &d[1];
            if op.starts_with("if") {
                depth += 1;
            } else if op == "endif" {
                if depth == 0 {
                    end = j;
                    break;
                }
                depth -= 1;
            } else if depth == 0 && arm_end == lines.len() {
                arm_end = j;
            }
        }
        arm_end = arm_end.min(end);
        let (bi, ba, be) = (base + i, base + arm_end, base + end);
        add(
            &mut rows,
            bi,
            format!("build: {} {}", &m[1], &m[2]),
            sites.iter().filter(|x| bi < x.0 && x.0 < ba).map(|x| x.1.clone()).collect(),
            sites.iter().filter(|x| ba < x.0 && x.0 < be).map(|x| x.1.clone()).collect(),
            true,
            "build",
        );
    }
    rows
}

/// The page records before the views (`page_data` up to `build_views`), and the links list.
///
/// # Errors
/// A missing description row, or a record parent that does not exist.
pub(crate) fn records(
    ix: &Index,
    items: &Items,
    descs: &[Desc],
    desc_at: &HashMap<String, usize>,
    av: &Badges,
    flow: &Value,
) -> Result<(Records, Vec<(String, String)>), String> {
    let mut recs = Records::default();
    let mut links: Vec<(String, String)> = Vec::new();
    for it in &items.list {
        let d = desc_at.get(&it.id).map(|&i| &descs[i]).ok_or_else(|| format!("'{}'", it.id))?;
        let mut r = Rec {
            id: it.id.clone(),
            kind: it.kind.into(),
            module: Some(it.module.clone()),
            title: it.name.clone(),
            owner_text: d.owner().to_owned(),
            agent_text: d.agent().to_owned(),
            ..Rec::default()
        };
        if it.kind != "module" {
            let (path, line, end, guard) = match it.raw {
                Raw::File => (it.name.clone(), 1, ix.files[&it.name].lines, "all".to_owned()),
                Raw::Func(i) => (ix.symbols[i].file.clone(), ix.symbols[i].line, ix.symbols[i].end, ix.symbols[i].flavour.clone()),
                Raw::Buf(i) => (ix.resources[i].file.clone(), ix.resources[i].line, ix.resources[i].line, ix.resources[i].flavour.clone()),
                Raw::Module => unreachable!("module items are handled above"),
            };
            r.guard = guard;
            let mut parent = if it.kind == "file" { format!("module:{}", it.module) } else { format!("file:{path}") };
            if !items.contains(&parent) {
                parent = "module:memory".into();
            }
            r.parent = Some(parent);
            r.line = line;
            r.end = end;
            r.badges = Some(if path.starts_with("src/") {
                ordered_names(if it.kind == "file" { av.file(&path) } else { av.line(&path, line) })
            } else {
                vec!["host".into()]
            });
            r.file = Some(path);
        }
        recs.insert(r);
    }
    let children: Vec<(String, String)> = recs.list.iter().filter_map(|r| r.parent.clone().map(|p| (p, r.id.clone()))).collect();
    for (p, k) in children {
        recs.get_mut(&p).ok_or_else(|| format!("'{p}'"))?.children.push(k);
    }
    let mut by_symbol: HashMap<String, String> = HashMap::new();
    for it in &items.list {
        if let Raw::Func(i) = it.raw {
            by_symbol.insert(ix.symbols[i].key(), it.id.clone());
        }
    }
    for (a, b) in &ix.calls {
        let (Some(a), Some(b)) = (by_symbol.get(a), by_symbol.get(b)) else { return Err(format!("'{a}'")) };
        recs.get_mut(a).expect("record").callees.push(b.clone());
        recs.get_mut(b).expect("record").callers.push(a.clone());
    }
    for phase in flow.get("phases").arr() {
        let key = format!("phase:{}", phase.get("id").str());
        let entries: Vec<String> = phase.get("entries").arr().iter().map(|e| e.get("id").str().to_owned()).collect();
        links.push(("overview".into(), key.clone()));
        links.extend(entries.iter().map(|e| (key.clone(), e.clone())));
        links.extend(phase.get("entries").arr().iter().map(|e| (key.clone(), format!("module:{}", e.get("module").str()))));
        recs.insert(Rec {
            id: key,
            kind: "phase".into(),
            title: phase.get("title").str().into(),
            owner_text: phase.get("owner_text").str().into(),
            agent_text: phase.get("agent_text").str().into(),
            children: entries,
            ..Rec::default()
        });
    }
    for e in flow.get("edges").arr() {
        links.push((format!("phase:{}", e.get("from").str()), format!("phase:{}", e.get("to").str())));
    }
    let mods: Vec<String> = recs.list.iter().filter(|r| r.kind == "module").map(|r| r.id.clone()).collect();
    links.extend(mods.into_iter().map(|k| ("overview".into(), k)));
    recs.insert(Rec {
        id: "stock-game".into(),
        kind: "stock".into(),
        module: Some("stock game".into()),
        title: "stock game".into(),
        owner_text: "Retail binary: patch hooks enter the mod; named retail calls leave it.".into(),
        agent_text: "Incoming hooks and outgoing stock calls have distinct edge styles. Only statically observed interactions appear."
            .into(),
        ..Rec::default()
    });
    Ok((recs, links))
}

/// One ledger row: its address and its named columns.
pub type LedgerRow = (i128, BTreeMap<String, String>);

/// re/names.tsv rows: address -> (name, comment, signature, trust), file order.
///
/// # Errors
/// Unreadable, or an address that is not hex.
pub fn ledger(root: &std::path::Path) -> Result<Vec<LedgerRow>, String> {
    let text = py::read_text(&root.join("re/names.tsv"))?;
    let (header, rows) = py::dict_rows(&text);
    let mut out = Vec::new();
    for r in rows {
        let m: BTreeMap<String, String> = header.iter().cloned().zip(r.into_iter().map(Option::unwrap_or_default)).collect();
        let a = m.get("addr").cloned().unwrap_or_default();
        let h = a.trim().strip_prefix("0x").or_else(|| a.trim().strip_prefix("0X")).unwrap_or(a.trim());
        let v = i128::from_str_radix(&h.replace('_', ""), 16)
            .map_err(|_| format!("invalid literal for int() with base 16: {}", py::repr_str(&a)))?;
        out.push((v, m));
    }
    Ok(out)
}

/// `build_views(index, items, records, availability, flow)`.
///
/// # Errors
/// A flow without the setup / diagnostics phases, or source evidence a refinement expects that is gone.
pub fn build_views(ix: &Index, items: &Items, recs: &mut Records, av: &Badges, flow: &Value, sizes: &Sizes) -> Result<Views, String> {
    let ids: HashMap<String, String> = items
        .list
        .iter()
        .filter_map(|it| if let Raw::Func(i) = it.raw { Some((ix.symbols[i].key(), it.id.clone())) } else { None })
        .collect();
    let ledger = ledger(&ix.root)?;
    let stock: HashMap<i128, BTreeMap<String, String>> = ledger.into_iter().collect();
    let mut aliases: HashMap<String, BTreeSet<i128>> = HashMap::new();
    let def_re = re!(r"^\s*(?:[#%]define\s+(\w+)|([A-Za-z_]\w*)\s+equ)\s+(.+)");
    for (file, f) in &ix.files {
        for text in py::splitlines(&f.text) {
            let Some(m) = def_re.captures(text) else { continue };
            let name = m.get(1).or_else(|| m.get(2)).map_or("", |g| g.as_str());
            let value = m[3].split(';').next().unwrap_or("");
            let mut n = sizes.value(value, file);
            if n.is_none() && (value.contains('*') || value.contains("GC_STD")) {
                let lits: Vec<&str> = re!(r"0x[\da-fA-F]+").find_iter(value).map(|x| x.as_str()).collect();
                if lits.len() == 1 {
                    n = i128::from_str_radix(&lits[0][2..], 16).ok();
                }
            }
            if let Some(n) = n.filter(|n| stock.contains_key(n)) {
                aliases.entry(name.to_owned()).or_default().insert(n);
            }
        }
    }
    let mut edges: Vec<Edge> = Vec::new();
    let mut unknown: Vec<Unknown> = Vec::new();
    let mut branches: Vec<(String, Vec<Branch>)> = Vec::new();
    let mut sites_by_id: Vec<(String, Vec<Site>)> = Vec::new();
    let mut site_at: HashMap<String, usize> = HashMap::new();
    let all_badges = ordered_names(ALL);
    for (a, b) in &ix.calls {
        edges.push(Edge {
            source: ids[a].clone(),
            target: ids[b].clone(),
            kind: "call",
            badges: vec![],
            file: None,
            line: None,
            site: None,
        });
    }
    let internal: HashMap<(String, String), usize> =
        edges.iter().enumerate().map(|(i, e)| ((e.source.clone(), e.target.clone()), i)).collect();
    for s in &ix.symbols {
        let source = ids[&s.key()].clone();
        let si = *site_at.entry(source.clone()).or_insert_with(|| {
            sites_by_id.push((source.clone(), vec![]));
            sites_by_id.len() - 1
        });
        for (name, line, offset) in call_sites(s) {
            let clean = name.trim_matches(['[', ']', ' ']);
            let mut targets = resolve_sym(ix, clean, &s.file);
            if targets.is_empty() && clean.contains('.') && !clean.starts_with('.') {
                targets = resolve_sym(ix, clean.split('.').next().unwrap_or(""), &s.file);
            }
            let resolved: Vec<String> = targets
                .iter()
                .filter_map(|&t| ids.get(&ix.symbols[t].key()).cloned())
                .filter(|t| internal.contains_key(&(source.clone(), t.clone())))
                .collect();
            if !resolved.is_empty() {
                for t in resolved {
                    let e = &mut edges[internal[&(source.clone(), t.clone())]];
                    let set: BTreeSet<String> = e.badges.drain(..).chain(av.at(&s.file, line)).collect();
                    e.badges = set.into_iter().collect();
                    sites_by_id[si].1.push((line, t, Some(offset)));
                }
                continue;
            }
            let mut values: BTreeSet<i128> = aliases.get(clean).cloned().unwrap_or_default();
            if let Some(l) = sizes.value(clean, &s.file).filter(|l| *l >= 0x10000) {
                values = [l].into();
            }
            if values.len() == 1 {
                let addr = *values.iter().next().expect("one");
                let target = format!("stock:{addr:08x}");
                if !recs.contains(&target) {
                    let entry = stock.get(&addr);
                    let get = |k: &str| entry.and_then(|e| e.get(k)).cloned();
                    let title =
                        get("name").unwrap_or_else(|| if clean.is_empty() { "unnamed stock address".into() } else { clean.to_owned() });
                    recs.insert(Rec {
                        id: target.clone(),
                        kind: "stock".into(),
                        module: Some("stock game".into()),
                        title: format!("{title} · 0x{addr:08X}"),
                        owner_text: get("comment").unwrap_or_else(|| "No ledger description; direct address in source.".into()),
                        agent_text: get("signature")
                            .filter(|x| !x.is_empty())
                            .unwrap_or_else(|| "Stock ABI not established by this view.".into()),
                        badges: Some(all_badges.clone()),
                        ..Rec::default()
                    });
                }
                edges.push(Edge {
                    source: source.clone(),
                    target: target.clone(),
                    kind: "stock-out",
                    badges: av.at(&s.file, line),
                    file: Some(s.file.clone()),
                    line: Some(line),
                    site: None,
                });
                sites_by_id[si].1.push((line, target.clone(), Some(offset)));
                recs.get_mut(&target).expect("stock").callers.push(source.clone());
                let src = recs.get_mut(&source).ok_or_else(|| format!("'{source}'"))?;
                if !src.callees.contains(&target) {
                    src.callees.push(target);
                }
            } else if !clean.starts_with('.') && !is_kw(clean) {
                unknown.push(Unknown {
                    symbol: source.clone(),
                    file: s.file.clone(),
                    line,
                    text: format!("indirect / unknown: {name}"),
                    badges: av.at(&s.file, line),
                });
            }
        }
        if s.kind == Kind::Func {
            for m in re!(r"(?:->|\.)\w+\s*\(|\)\s*\(").find_iter(&s.body) {
                let line = s.body_line() + s.body[..m.start()].matches('\n').count();
                unknown.push(Unknown {
                    symbol: source.clone(),
                    file: s.file.clone(),
                    line,
                    text: "indirect / unknown: callback or cast expression".into(),
                    badges: av.at(&s.file, line),
                });
            }
        }
        branches.push((source.clone(), decisions(s, &source, &sites_by_id[si].1, av)));
    }
    for e in &mut edges {
        if e.kind == "call" && e.badges.is_empty() {
            let a: BTreeSet<String> = recs.badges(&e.source).into_iter().collect();
            let b: BTreeSet<String> = recs.badges(&e.target).into_iter().collect();
            e.badges = a.intersection(&b).cloned().collect();
        }
    }
    let mut hooks: Vec<(String, String, usize, String)> =
        ix.hooks.iter().map(|h| (h.site.clone(), h.file.clone(), h.line, h.target.clone())).collect();
    if let Some(k) = ix.symbols.iter().find(|s| s.name == "kernel_init") {
        hooks.push(("0x15CB1".into(), k.file.clone(), k.line, k.key()));
    }
    for (site, file, line, target) in hooks {
        let t = ids.get(&target).cloned().ok_or_else(|| format!("'{target}'"))?;
        edges.push(Edge {
            source: "stock-game".into(),
            target: t,
            kind: "hook",
            badges: av.at(&file, line),
            file: Some(file),
            line: Some(line),
            site: Some(site),
        });
    }
    let mut merged: BTreeMap<(String, String, &'static str, String), Edge> = BTreeMap::new();
    for e in edges {
        let key = (e.source.clone(), e.target.clone(), e.kind, e.site.clone().unwrap_or_default());
        if let Some(m) = merged.get_mut(&key) {
            let set: BTreeSet<String> = m.badges.drain(..).chain(e.badges).collect();
            m.badges = set.into_iter().collect();
        } else {
            merged.insert(key, e);
        }
    }
    let edges: Vec<Edge> = merged.into_values().collect();
    let memory = memory_rows(ix, items, recs, sizes, av)?;
    let mut buffer_names: HashMap<String, BTreeSet<String>> = HashMap::new();
    for row in &memory {
        if let Some(m) = re!(r"^\w+").find(&row.name) {
            buffer_names.entry(m.as_str().strip_prefix("OCC_").unwrap_or(m.as_str()).to_owned()).or_default().insert(row.id.clone());
        }
    }
    let op_re = re!(
        r"(?i)alloc|CreateTexture|Create.*Surface|CreateRenderTarget|SetRenderTarget|setrt|Clear|clrfix|CopyRects|copyrect|free|release|gsurf_bind|rt_bind|rt_set|SetTexture|memset"
    );
    let mut operations: Vec<Op> = Vec::new();
    for (source, sites) in &sites_by_id {
        let Some(it) = items.get(source) else { continue };
        let Raw::Func(si) = it.raw else { continue };
        let raw = &ix.symbols[si];
        let mut cands: Vec<(usize, String, String)> =
            sites.iter().map(|(l, t, _)| (*l, t.clone(), recs.get(t).map(|r| r.title.clone()).unwrap_or_default())).collect();
        let offs: BTreeSet<usize> = sites.iter().filter_map(|x| x.2).collect();
        cands.extend(
            call_sites(raw)
                .into_iter()
                .filter(|(_, _, o)| !offs.contains(o))
                .map(|(n, l, _)| (l, source.clone(), format!("{n} (unresolved call target)"))),
        );
        let text = py::splitlines(&ix.files[&raw.file].text);
        for (line, target, name) in cands {
            if !op_re.is_match(&name) {
                continue;
            }
            let lo = raw.line.saturating_sub(1).max(line.saturating_sub(7)).min(text.len());
            let hi = raw.end.min(line + 3).min(text.len()).max(lo);
            let nearby = text[lo..hi].join("\n");
            let mut bufs: BTreeSet<String> = BTreeSet::new();
            for tok in re!(r"\b\w+\b").find_iter(&nearby) {
                let t = tok.as_str().strip_prefix("OCC_").unwrap_or(tok.as_str());
                if let Some(ks) = buffer_names.get(t) {
                    for k in ks {
                        if recs.get(k).and_then(|r| r.file.as_deref()) == Some(raw.file.as_str()) || ks.len() == 1 {
                            bufs.insert(k.clone());
                        }
                    }
                }
            }
            operations.push(Op {
                symbol: source.clone(),
                target,
                file: raw.file.clone(),
                line,
                action: name,
                buffers: bufs.into_iter().collect(),
                badges: av.at(&raw.file, line),
                evidence: "call name + nearby buffer identifiers (candidates)",
            });
        }
    }
    for row in &memory {
        for site in &row.allocated {
            operations.push(Op {
                symbol: site.symbol.clone(),
                target: site.symbol.clone(),
                file: site.file.clone(),
                line: site.line,
                action: format!("allocate {}", row.name),
                buffers: vec![row.id.clone()],
                badges: site.badges.clone(),
                evidence: "indexed allocation site",
            });
        }
    }
    let mut modules: Vec<String> = recs.list.iter().filter(|r| r.kind == "module").map(|r| r.id.clone()).collect();
    modules.sort();
    let phases = flow.get("phases").arr();
    let phase = |id: &str| phases.iter().find(|p| p.get("id").str() == id).ok_or_else(|| format!("'{id}'"));
    let ids_of = |v: &[Value], f: &dyn Fn(&Value) -> bool| -> Vec<String> {
        v.iter().filter(|e| f(e)).map(|e| e.get("id").str().to_owned()).collect()
    };
    let setup = phase("setup")?.get("entries").arr();
    let diag = phase("diagnostics")?.get("entries").arr();
    let frame: Vec<Vec<String>> = phases
        .iter()
        .filter(|p| !["setup", "diagnostics"].contains(&p.get("id").str()))
        .map(|p| ids_of(p.get("entries").arr(), &|_| true))
        .collect();
    // the lanes are data (docs/codemap/lanes.tsv, #193), so a rename edits one row instead of this file
    let crash_names = crate::lanes::symbols(&ix.root, "crash")?;
    let mode_names = crate::lanes::symbols(&ix.root, "mode")?;
    let crash_ids: Vec<String> = items
        .list
        .iter()
        .filter(|it| it.kind == "function" && crash_names.contains(&it.name))
        .map(|it| it.id.clone())
        .collect();
    let charts = vec![
        ("frame".to_owned(), frame),
        ("boot".to_owned(), vec![ids_of(setup, &|e| !mode_names.iter().any(|m| m == e.get("symbol").str()))]),
        ("mode".to_owned(), vec![ids_of(setup, &|e| mode_names.iter().any(|m| m == e.get("symbol").str()))]),
        ("crash".to_owned(), vec![crash_ids]),
        ("dev".to_owned(), vec![ids_of(diag, &|e| e.get("module").str() != "crash")]),
    ];
    let branch_at = branches.iter().enumerate().map(|(i, (k, _))| (k.clone(), i)).collect();
    Ok(Views { modules, edges, unknown, branches, branch_at, memory, operations, charts })
}

fn evidence_line(ix: &Index, file: &str, needle: &str) -> Result<usize, String> {
    let text = match ix.files.get(file) {
        Some(f) => f.text.clone(),
        None => py::read_text(&ix.root.join(file))?,
    };
    py::splitlines(&text).iter().position(|l| l.contains(needle)).map(|i| i + 1).ok_or_else(|| format!("StopIteration: {file}: {needle}"))
}

fn memory_rows(ix: &Index, items: &Items, recs: &mut Records, sizes: &Sizes, av: &Badges) -> Result<Vec<MemRow>, String> {
    let mut rows: Vec<MemRow> = Vec::new();
    let mut named: HashMap<String, Vec<usize>> = HashMap::new();
    let functions: Vec<(&str, usize)> =
        items.list.iter().filter_map(|it| if let Raw::Func(i) = it.raw { Some((it.id.as_str(), i)) } else { None }).collect();
    let root_names: [(&str, &[&str]); 4] = [
        ("allocated at boot", &["kernel_init", "fb_pool_init", "mod_menu_boot_init", "createdevice_hook"]),
        ("per mode change", &["res_switch"]),
        ("per map", &["seam_bsp_stub", "occ_level"]),
        ("per frame", &["present_hook", "gm_wb", "gm_sky", "occ_frame", "seam_post", "shot_gpu_copy"]),
    ];
    let mut roots: Vec<(String, &str)> = Vec::new();
    let mut root_at: HashMap<String, &str> = HashMap::new();
    for &(_, si) in &functions {
        let s = &ix.symbols[si];
        for (life, names) in root_names {
            if names.contains(&s.name.as_str()) {
                let k = s.key();
                if !root_at.contains_key(&k) {
                    roots.push((k.clone(), life));
                }
                root_at.insert(k, life);
            }
        }
    }
    let mut adjacent: HashMap<&str, Vec<&str>> = HashMap::new();
    for (a, b) in &ix.calls {
        adjacent.entry(a.as_str()).or_default().push(b.as_str());
    }
    let mut contexts: HashMap<String, BTreeSet<&str>> = HashMap::new();
    for (root, _) in &roots {
        let life = root_at[root];
        let mut seen: BTreeSet<&str> = BTreeSet::new();
        let mut todo: Vec<&str> = vec![root.as_str()];
        while let Some(k) = todo.pop() {
            if seen.contains(k) || root_at.get(k).is_some_and(|l| *l != life) {
                continue;
            }
            seen.insert(k);
            contexts.entry(k.to_owned()).or_default().insert(life);
            if let Some(n) = adjacent.get(k) {
                todo.extend(n.iter().filter(|x| !seen.contains(**x)));
            }
        }
    }
    for it in &items.list {
        let Raw::Buf(ri) = it.raw else { continue };
        let raw = &ix.resources[ri];
        let mut row = MemRow {
            id: it.id.clone(),
            name: raw.name.clone(),
            module: it.module.clone(),
            file: raw.file.clone(),
            line: raw.line,
            size: if raw.size.is_empty() { "unknown".into() } else { raw.size.clone() },
            lifetime: "unknown".into(),
            readers: raw.readers.len(),
            writers: raw.writers.len(),
            badges: recs.badges(&it.id),
            accounting: "storage".into(),
            ..MemRow::default()
        };
        if raw.kind.starts_with("documented") {
            row.accounting = "documented alias (excluded from totals)".into();
            row.badges = ordered_names(ALL);
        } else if !raw.kind.starts_with("allocation") {
            row.bytes = sizes.resource(raw);
            row.lifetime = "static in the cave".into();
            row.lifetime_evidence = "indexed static storage declaration".into();
        }
        named.entry(raw.name.strip_prefix("OCC_").unwrap_or(&raw.name).to_owned()).or_default().push(rows.len());
        rows.push(row);
    }
    for (i, site) in ix.sites.iter().enumerate() {
        let Some(&(source, si)) = functions.iter().find(|(_, si)| {
            let s = &ix.symbols[*si];
            s.file == site.file && s.line <= site.line && site.line <= s.end
        }) else {
            continue;
        };
        let raw = &ix.symbols[si];
        let cands: Vec<usize> = named.get(site.name.strip_prefix("OCC_").unwrap_or(&site.name)).cloned().unwrap_or_default();
        let key = format!("allocation:{}:{}:{i}", site.file, site.line);
        let linked = cands.iter().copied().find(|&r| rows[r].file == site.file && rows[r].accounting == "storage");
        let size = if site.size.is_empty() { "unknown".to_owned() } else { site.size.clone() };
        let linked_alloc = linked.filter(|&r| {
            items.get(&rows[r].id).is_some_and(|it| matches!(it.raw, Raw::Buf(b) if ix.resources[b].kind.starts_with("allocation")))
        });
        let ri = if let Some(r) = linked_alloc {
            rows[r].size = size;
            rows[r].accounting = "allocation site (may alias/reallocate)".into();
            r
        } else {
            let module = recs.module(source).unwrap_or("").to_owned();
            rows.push(MemRow {
                id: key.clone(),
                name: site.name.clone(),
                module: module.clone(),
                file: site.file.clone(),
                line: site.line,
                size: size.clone(),
                lifetime: "unknown".into(),
                readers: cands.iter().map(|&c| rows[c].readers).sum(),
                writers: cands.iter().map(|&c| rows[c].writers).sum(),
                accounting: "allocation site (may alias/reallocate)".into(),
                ..MemRow::default()
            });
            recs.insert(Rec {
                id: key.clone(),
                kind: "allocation".into(),
                title: site.name.clone(),
                module: Some(module),
                parent: Some(source.to_owned()),
                file: Some(site.file.clone()),
                line: site.line,
                end: site.line,
                owner_text: format!("Allocation call: {}. Size: {size}", site.kind.strip_prefix("allocation via ").unwrap_or(&site.kind)),
                agent_text: "Call-site storage identity may alias another row. Inspect the allocating routine for ownership.".into(),
                badges: Some(vec![]),
                ..Rec::default()
            });
            rows.len() - 1
        };
        let row = &mut rows[ri];
        row.bytes = if site.size.starts_with("dimensions/") { None } else { sizes.resource(site) };
        let set: BTreeSet<String> = row.badges.drain(..).chain(av.at(&site.file, site.line)).collect();
        row.badges = set.into_iter().collect();
        let context = raw.name.to_lowercase();
        let reach: Vec<&str> = contexts.get(&raw.key()).map(|s| s.iter().copied().collect()).unwrap_or_default();
        let life = if reach.len() == 1 && !reach.contains(&"per frame") {
            reach[0].to_owned()
        } else if re!(r"mode|res_switch|hybrid_alloc|resolve_alloc").is_match(&context) {
            "per mode change".into()
        } else if re!(r"bsp|map_|level_").is_match(&context) {
            "per map".into()
        } else if re!(r"boot|init|install").is_match(&context) {
            "allocated at boot".into()
        } else {
            "unknown".into()
        };
        let ev = if reach.len() == 1 && life != "unknown" {
            format!("call reachability: {}", reach.join(", "))
        } else {
            format!("allocator routine name: {}", raw.name)
        };
        row.lifetime = life;
        row.lifetime_evidence = format!("{ev} (cadence hint; not a proven free window)");
        row.allocated.push(MemSite { symbol: source.to_owned(), file: site.file.clone(), line: site.line, badges: row.badges.clone() });
        let (id, badges) = (row.id.clone(), row.badges.clone());
        if let Some(r) = recs.get_mut(&id) {
            r.badges = Some(badges);
        }
    }
    let mut name_files: HashMap<String, BTreeSet<String>> = HashMap::new();
    for r in &rows {
        name_files.entry(r.name.strip_prefix("OCC_").unwrap_or(&r.name).to_owned()).or_default().insert(r.file.clone());
    }
    let free_re = re!(r"(?i)free|release");
    for &(key, si) in &functions {
        let raw = &ix.symbols[si];
        if raw.kind == Kind::Py {
            continue;
        }
        for (name, line, offset) in call_sites(raw) {
            if !free_re.is_match(&name) {
                continue;
            }
            let evidence = if raw.kind == Kind::Func {
                let opening = raw.body[offset..].find('(').map(|p| p + offset);
                let end = opening.map_or(offset, |o| close_at(&raw.body, o, b'(', b')'));
                raw.body.get(opening.map_or(0, |o| o + 1)..end).unwrap_or("").to_owned()
            } else {
                let text = py::splitlines(&ix.files[&raw.file].text);
                let lo = raw.line.saturating_sub(1).max(line.saturating_sub(5)).min(text.len());
                let ev = text[lo..line.min(text.len()).max(lo)].join("\n");
                let lines = py::splitlines(&ev);
                let setup = &lines[..lines.len().saturating_sub(1)];
                let start = (0..setup.len()).rev().find(|&i| re!(r"\b(?:call|j\w+|ret)\b").is_match(setup[i])).map_or(0, |i| i + 1);
                setup[start..].join("\n")
            };
            for r in &mut rows {
                let base = r.name.strip_prefix("OCC_").unwrap_or(&r.name).to_owned();
                if r.file != raw.file && name_files.get(&base).map_or(0, BTreeSet::len) != 1 {
                    continue;
                }
                let hit = if base.is_empty() {
                    evidence.chars().any(py::word)
                } else {
                    !py::find_words(&evidence, &base).is_empty() || !py::find_words(&evidence, &format!("OCC_{base}")).is_empty()
                };
                if hit {
                    r.freed.push(MemSite { symbol: key.to_owned(), file: raw.file.clone(), line, badges: av.at(&raw.file, line) });
                }
            }
        }
    }
    for r in &mut rows {
        if r.lifetime != "unknown" {
            continue;
        }
        let hit = r.allocated.iter().any(|a| {
            r.freed.iter().any(|f| {
                a.symbol == f.symbol
                    && a.line < f.line
                    && items.get(&a.symbol).is_some_and(
                        |it| matches!(it.raw, Raw::Func(i) if contexts.get(&ix.symbols[i].key()).is_some_and(|c| c.contains("per frame"))),
                    )
            })
        });
        if hit {
            r.lifetime = "per frame".into();
            r.lifetime_evidence = "same-routine allocate/free in frame-reachable code (hint; conditional paths may retain it)".into();
        }
    }
    refine(ix, &mut rows, recs)?;
    rows.sort_by(|a, b| (&a.module, &a.name, &a.id).cmp(&(&b.module, &b.name, &b.id)));
    Ok(rows)
}

/// tools/ctx/views/memory_facts.py `refine`: source-proven lifetime refinements.
fn refine(ix: &Index, rows: &mut Vec<MemRow>, recs: &mut Records) -> Result<(), String> {
    for row in rows.iter_mut() {
        if row.allocated.is_empty() {
            continue;
        }
        let source = recs.get(&row.allocated[0].symbol).map(|r| r.title.clone()).unwrap_or_default();
        let (name, file) = (row.name.clone(), row.file.clone());
        let src = source.as_str();
        let apply = |row: &mut MemRow, life: &str, note: &str, f: &str, needle: &str| -> Result<(), String> {
            let line = evidence_line(ix, f, needle)?;
            row.lifetime = life.into();
            row.lifetime_evidence = note.into();
            row.lifetime_source = Some((f.to_owned(), line, needle.to_owned()));
            Ok(())
        };
        if file == "src/asm/51_fb_pool.asm" && src == "fb_pool_init" {
            row.excluded = true;
            row.accounting = "same reservation as framebuffer pool backing (excluded from totals)".into();
        }
        if re!(r"\b(?:dch_alloc|tkd_alloc|sem_aalloc) result in ").is_match(&name) {
            row.accounting = "helper result (excluded from totals)".into();
            row.excluded = true;
        }
        if file == "src/seam.c" {
            let line = py::splitlines(&ix.files[&file].text).get(row.line.wrapping_sub(1)).map(|s| (*s).to_owned()).unwrap_or_default();
            if line.contains("se_palloc(") && src != "se_palloc" {
                row.accounting = "pool suballocation (excluded from totals)".into();
                row.excluded = true;
                let life = if src == "se_bedge" || (src == "se_bulk" && line.contains("se_sp")) { "per operation" } else { "per map" };
                apply(
                    row,
                    life,
                    "se_pool suballocation; se_bdone frees builder scratch; se_free retires resident sets",
                    &file,
                    "SE_NI void se_bdone",
                )?;
            } else if ["se_create", "se_mkvb", "se_cload"].contains(&src) {
                apply(
                    row,
                    "per map",
                    "current set retained until key changes and retirement fence permits se_free",
                    &file,
                    "SE_NI void se_free",
                )?;
            } else if ["se_cring", "se_lutok"].contains(&src) {
                let needle = if src == "se_cring" { "SE_NI void se_cring" } else { "SE_NI u32 se_lutok" };
                apply(row, "persistent (lazy)", "guarded first-use allocation retained across frames", &file, needle)?;
            }
        }
        if file == "src/asm/45_occ_glue.asm" && src == "occ_collect" && row.line < 185 {
            apply(
                row,
                "persistent (lazy)",
                "null-guarded window-first-use pool; no normal free in this source",
                &file,
                "cmp     dword [OCC_occ_zb], 0",
            )?;
            if row.line == 161 {
                row.name = "occ_pcache (part bounds cache)".into();
            }
            if name.contains("occ_rec") {
                row.condition = Some("set_pstats != 0 (optional recorder)".into());
                row.optional = true;
            }
        }
        if file == "src/occ_scenery.c" && ["dch_alloc", "dch_slot"].contains(&src) {
            apply(row, "persistent (lazy)", "dch_t null guard; shared decal cache retained", &file, "if (dch_t) return 1")?;
        }
        if (file == "src/tick.c" && ["tkd_alloc", "nmx_pre", "tkd_pre", "tkd_vclass"].contains(&src))
            || (file == "src/interp.c" && name == "ip_seen")
        {
            let needle = if src == "nmx_pre" {
                "if (!nmx_t)"
            } else if file.ends_with("tick.c") {
                "if (tkd_st) return 1"
            } else {
                "if (ip_seen_on && !ip_seen)"
            };
            apply(row, "persistent (lazy)", "null-guarded object cache retained across ticks", &file, needle)?;
        }
        if file == "src/asm/31_present_pacing.asm" && src == "ip_render_wrap" {
            apply(row, "persistent (lazy)", "interpolation pools allocated once behind ip_prev null guard", &file, "OCC_ip_prev")?;
        }
        if file == "src/shotfs.c" && src == "ss_pool_get" {
            apply(row, "persistent (lazy)", "ss_pool null guard; filename bitmaps survive reports", &file, "if (ss_pool) return")?;
        }
        if file == "src/seam_model_cache.c" && name == "sem_abuf" {
            apply(
                row,
                "per map",
                "asynchronous cache staging retained until reads finish; sem_reset frees it",
                "src/seam_model.c",
                "if (sem_abuf && !sem_abusy())",
            )?;
        }
        if file == "src/seam_model.c" && name == "sem_heads" {
            apply(row, "per map", "model record-pool slice freed by sem_reset", &file, "se_pfree(&sem_dpool); sem_heads = 0")?;
            row.excluded = true;
            row.accounting = "record-pool suballocation (excluded from totals)".into();
        }
        if file == "src/seam_ctr.c" && (name == "sc_cb" || name == "sc_hva") {
            apply(
                row,
                "persistent (lazy)",
                "null-guarded contrast/readback backing retained",
                &file,
                if name == "sc_cb" { "if (!sc_cb)" } else { "if (!sc_hva)" },
            )?;
        }
        if file == "src/seam_ctr.c" && name == "sc_va" {
            apply(
                row,
                "per mode change",
                "contrast target replaced when sc_m differs; old backing freed",
                &file,
                "if (sc_va && sc_m == m)",
            )?;
        }
        if file == "src/gpu_arena.c" && (src == "ar_switch" || src == "ar_give") {
            apply(
                row,
                "per mode change",
                "arena replacement at GPU-idle mode boundary; ar_give restores retail resources",
                &file,
                "u8 arena_on",
            )?;
            row.condition = Some("arena_on != 0 for arena backing; ar_give restores stock when leaving arena".into());
        }
        if file == "src/asm/51_fb_pool.asm" && src == "fb_pool_alloc" {
            apply(
                row,
                "per mode change",
                "kernel fallback only when boot pool absent/exhausted; otherwise suballocate reserved pool",
                &file,
                "fb_pool_alloc:",
            )?;
            row.condition = Some("fallback; ordinary calls alias boot framebuffer pool".into());
        }
        if file == "src/asm/60_debug_tools.asm" && name == "g_shot_buf" {
            apply(row, "persistent (lazy)", "capture staging buffer allocated behind g_shot_buf null guard", &file, "[g_shot_buf], 0")?;
        }
    }
    let file = "src/asm/51_fb_pool.asm";
    if !ix.files.contains_key(file) || ix.by_name.get("fb_pool_init").is_none_or(Vec::is_empty) {
        return Ok(());
    }
    let line = evidence_line(ix, file, "push    esi")?;
    let source_line = evidence_line(ix, file, "%define FB_POOL_HUGE")?;
    let key = "allocation:fb-pool-reservation";
    let badges = ordered_names(ALL);
    let symbol = format!("function:{file}:fb_pool_init");
    let name = "framebuffer pool reservation (colour / depth / resolve)";
    rows.push(MemRow {
        id: key.into(),
        name: name.into(),
        module: "memory".into(),
        file: file.into(),
        line,
        size: "FB_POOL_HUGE = 0x2A80000 (release; mem64 may override in dev)".into(),
        bytes: Some(0x2A8_0000),
        lifetime: "allocated at boot".into(),
        lifetime_evidence: "fb_pool_init reserves once before game/D3D init".into(),
        allocated: vec![MemSite { symbol: symbol.clone(), file: file.into(), line, badges: badges.clone() }],
        badges: badges.clone(),
        accounting: "pool backing; child framebuffer allocations alias it".into(),
        condition: Some("reservation succeeds; otherwise kernel per-mode fallback".into()),
        lifetime_source: Some((file.into(), source_line, "%define FB_POOL_HUGE".into())),
        ..MemRow::default()
    });
    recs.insert(Rec {
        id: key.into(),
        kind: "allocation".into(),
        title: name.into(),
        module: Some("memory".into()),
        parent: Some(symbol),
        file: Some(file.into()),
        line,
        end: line,
        badges: Some(badges),
        owner_text: "Boot reservation backing all framebuffer, depth and resolve suballocations.".into(),
        agent_text: "FB_POOL_HUGE; kernel fallback on allocation failure; FLIGHTREC mem64 may reduce the reservation.".into(),
        ..Rec::default()
    });
    Ok(())
}

/// `memory_totals(rows)` (for the tests): lifetime -> (bytes, unknown, rows).
#[must_use]
pub fn lifetime_totals(rows: &[MemRow]) -> BTreeMap<String, (i128, usize, usize)> {
    let mut t: BTreeMap<String, (i128, usize, usize)> = BTreeMap::new();
    for r in rows {
        if !r.badges.iter().any(|b| b == "release") || r.excluded || r.accounting.starts_with("documented") {
            continue;
        }
        let v = t.entry(r.lifetime.clone()).or_default();
        v.2 += 1;
        match r.bytes {
            None => v.1 += 1,
            Some(b) => v.0 += b,
        }
    }
    t
}

/// `view_references(views)`.
#[must_use]
pub fn view_references(v: &Views) -> Vec<String> {
    let mut refs: Vec<String> = v.modules.clone();
    for (_, lanes) in &v.charts {
        for l in lanes {
            refs.extend(l.iter().cloned());
        }
    }
    for e in &v.edges {
        refs.push(e.source.clone());
        refs.push(e.target.clone());
    }
    refs.extend(v.unknown.iter().map(|u| u.symbol.clone()));
    for (src, rows) in &v.branches {
        refs.push(src.clone());
        for r in rows {
            refs.push(r.symbol.clone());
            refs.extend(r.taken.iter().cloned());
            refs.extend(r.otherwise.iter().cloned());
        }
    }
    for o in &v.operations {
        refs.push(o.symbol.clone());
        refs.push(o.target.clone());
        refs.extend(o.buffers.iter().cloned());
    }
    for r in &v.memory {
        refs.push(r.id.clone());
        refs.extend(r.allocated.iter().chain(&r.freed).map(|s| s.symbol.clone()));
    }
    refs
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sym(body: &str, kind: Kind) -> Sym {
        Sym {
            name: "routine".into(),
            kind,
            file: "fixture".into(),
            line: 10,
            end: 10,
            signature: String::new(),
            body: body.into(),
            raw_body: None,
            body_line: Some(10),
            flavour: "all".into(),
            exported: true,
            summary: String::new(),
            calls: vec![],
            reads: vec![],
            writes: vec![],
            addresses: vec![],
            phases: vec![],
            regions: vec![],
            visible: 0,
            maps: vec![],
        }
    }

    /// test_codemap_views.py `test_same_named_private_storage_does_not_borrow_another_files_free`: a `free(buf)` in
    /// a.c frees a.c's private `buf`, never b.c's same-named one.
    #[test]
    fn same_named_private_storage_does_not_borrow_another_files_free() {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
        let sources: BTreeMap<String, String> =
            [("src/a.c", "static u8 buf[8];\nvoid drop(void) { free(buf); }"), ("src/b.c", "static u8 buf[32];")]
                .iter()
                .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
                .collect();
        let ix = crate::index::build(&root, Some(&sources)).expect("fixture index");
        let mut items = Items::default();
        let mut recs = Records::default();
        let mut add = |id: String, kind: &'static str, raw: Raw| {
            items.at.insert(id.clone(), items.list.len());
            items.list.push(crate::descr::Item { id: id.clone(), kind, name: String::new(), raw, module: "gpu".into() });
            recs.insert(Rec { id, kind: kind.into(), badges: Some(vec!["release".into()]), ..Rec::default() });
        };
        for (i, s) in ix.symbols.iter().enumerate() {
            add(format!("function:{}:{}", s.file, s.name), "function", Raw::Func(i));
        }
        for (i, r) in ix.resources.iter().enumerate() {
            add(format!("buffer:{}:{}", r.file, r.name), "buffer", Raw::Buf(i));
        }
        let sizes = Sizes::new(&ix);
        let rows = memory_rows(&ix, &items, &mut recs, &sizes, &Badges::default()).expect("memory rows");
        let row = |f: &str| rows.iter().find(|r| r.file == f).unwrap_or_else(|| panic!("no row for {f}"));
        assert_eq!(row("src/a.c").freed.len(), 1);
        assert!(row("src/b.c").freed.is_empty());
    }

    fn branch(body: &str, kind: Kind, sites: &[Site]) -> Vec<Branch> {
        decisions(&sym(body, kind), "routine", sites, &Badges::default())
    }

    fn s2(v: &[(usize, &str)]) -> Vec<Site> {
        v.iter().map(|(l, n)| (*l, (*n).to_owned(), None)).collect()
    }

    #[test]
    fn asm_flag_clobber_is_unknown_and_paths_follow_jump() {
        let body = "entry:\n cmp dword [g_mode], 0\n je .off\n call work\n jmp .done\n.off:\n call skip\n.done:\n ret";
        let b = &branch(body, Kind::Label, &s2(&[(13, "work"), (16, "skip")]))[0];
        assert!(b.derived);
        assert_eq!(b.taken, ["skip"]);
        assert_eq!(b.otherwise, ["work"]);
        assert!(b.condition.contains("g_mode"));
        let clobbered = body.replace(" je .off", " add eax, 1\n je .off");
        assert!(!branch(&clobbered, Kind::Label, &[])[0].derived);
    }

    #[test]
    fn only_thunk_protocol_pushes_are_stock_callees() {
        let mut s = sym("push dword 0x404\ncall alloc\npush dword 0x0800E0\npush dword GM_WB\njmp gm_common", Kind::Label);
        s.body_line = None;
        s.line = 1;
        let names: Vec<String> = call_sites(&s).into_iter().map(|x| x.0).collect();
        assert!(!names.contains(&"0x404".to_owned()));
        assert!(names.contains(&"0x0800E0".to_owned()));
        s.body = "push dword 0x80000000\ncall alloc".into();
        assert!(!call_sites(&s).iter().any(|x| x.0 == "0x80000000"));
    }

    #[test]
    fn conditional_tail_transfer_keeps_its_taken_routine() {
        let body = "entry:\n cmp byte [g_cpu], 0\n jne cpu_path\n call gpu_path\n ret";
        let s = sym(body, Kind::Label);
        let sites: Vec<Site> = call_sites(&s).into_iter().map(|(n, l, o)| (l, n, Some(o))).collect();
        let r = &branch(body, Kind::Label, &sites)[0];
        assert_eq!(r.taken, ["cpu_path"]);
        assert_eq!(r.otherwise, ["gpu_path"]);
    }

    #[test]
    fn c_nested_arm_and_ternary_are_explicit_unknowns() {
        let rows = branch("{ if (g_on) if (mode) work(); return paused ? a : b; }", Kind::Func, &[]);
        assert!(!rows[0].derived);
        assert!(rows[0].condition.contains("g_on"));
        assert!(rows.last().expect("row").condition.contains("ternary"));
    }

    #[test]
    fn c_early_return_has_continuation() {
        let rows = branch("{\n if (!OCC_on) return;\n work();\n}", Kind::Func, &s2(&[(12, "work")]));
        assert!(rows[0].derived);
        assert_eq!(rows[0].taken, [] as [std::string::String; 0]);
        assert_eq!(rows[0].otherwise, ["work"]);
    }

    #[test]
    fn same_line_calls_are_assigned_by_offset() {
        let body = "{ if (g_mode) yes(); else no(); after(); }";
        let sites: Vec<Site> = ["yes", "no", "after"].iter().map(|n| (10, (*n).to_owned(), body.find(&format!("{n}(")))).collect();
        let r = &branch(body, Kind::Func, &sites)[0];
        assert_eq!(r.taken, ["yes"]);
        assert_eq!(r.otherwise, ["no"]);
    }

    #[test]
    fn preprocessor_if_is_only_a_build_branch() {
        let rows = branch("{\n#if (FEATURE)\n yes();\n#else\n no();\n#endif\n}", Kind::Func, &s2(&[(12, "yes"), (14, "no")]));
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].kind, "build");
        assert_eq!(rows[0].taken, ["yes"]);
        assert_eq!(rows[0].otherwise, ["no"]);
    }

    #[test]
    fn totals_do_not_silently_count_unknown_or_documented_alias() {
        let row = MemRow {
            module: "gpu".into(),
            lifetime: "per frame".into(),
            badges: vec!["release".into()],
            accounting: "storage".into(),
            bytes: Some(64),
            ..MemRow::default()
        };
        let unknown = MemRow { bytes: None, ..row.clone() };
        let alias = MemRow { bytes: Some(999), accounting: "documented alias".into(), ..row.clone() };
        assert_eq!(lifetime_totals(&[row, unknown, alias])["per frame"], (64, 1, 2));
    }
}
