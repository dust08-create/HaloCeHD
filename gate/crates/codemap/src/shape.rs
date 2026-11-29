//! Measured whole-tree synthesis (tools/ctx/views/shape.py): size evidence (sizes.tsv: capture, read, write, the
//! source digest), the figure / attribution / capacity gates, explicit knobs and the per-module brief the cards show.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fmt::Write as _;
use std::path::Path;

use sha2::{Digest, Sha256};

use crate::badges::{Badges, Builder};
use crate::descr::{Items, Raw, owner};
use crate::hooks;
use crate::index::{Index, re};
use crate::json::{self, Value};
use crate::model::{Records, Views};
use crate::py;

pub const CAVE: i128 = 0x3B_5000;
pub const SIZES: &str = "docs/codemap/sizes.tsv";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Span {
    pub name: String,
    pub address: i128,
    pub bytes: i128,
    pub file: Option<String>,
    pub module: String,
    pub line: usize,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Build {
    /// @used, @capacity, @asm, @offset, @c as numbers; @tag, @commit as text
    pub nums: BTreeMap<String, i128>,
    pub texts: BTreeMap<String, String>,
    pub spans: Vec<Span>,
    pub line: usize,
}

impl Build {
    #[must_use]
    pub fn num(&self, k: &str) -> i128 {
        self.nums.get(k).copied().unwrap_or(0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Measured {
    pub source_sha256: String,
    pub builds: Vec<(String, Build)>,
}

impl Measured {
    #[must_use]
    pub fn build(&self, k: &str) -> Option<&Build> {
        self.builds.iter().find(|(n, _)| n == k).map(|(_, b)| b)
    }
}

/// `source_digest(index)`: sha256 over every src/ file, path and text.
#[must_use]
pub fn source_digest(ix: &Index) -> String {
    let mut h = Sha256::new();
    for (p, f) in &ix.files {
        if p.starts_with("src/") {
            h.update(p.as_bytes());
            h.update([0]);
            h.update(f.text.as_bytes());
            h.update([0]);
        }
    }
    h.finalize().iter().fold(String::new(), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// `read_sizes(root)`.
///
/// # Errors
/// Unreadable, a wrong header, or a malformed number.
pub fn read_sizes(root: &Path) -> Result<Measured, String> {
    let text = py::read_raw(&root.join(SIZES))?;
    let (header, rows) = py::dict_rows(&text);
    if header != ["build", "symbol", "start", "bytes", "file", "module"] {
        return Err("invalid sizes.tsv header".into());
    }
    let mut m = Measured::default();
    for (i, r) in rows.into_iter().enumerate() {
        let line = i + 2;
        let f = |k: usize| r.get(k).cloned().flatten().unwrap_or_default();
        let (build, symbol, start, bytes, file, module) = (f(0), f(1), f(2), f(3), f(4), f(5));
        if build == "meta" {
            if symbol == "source_sha256" {
                m.source_sha256 = file;
            }
            continue;
        }
        if !m.builds.iter().any(|(n, _)| *n == build) {
            m.builds.push((build.clone(), Build { line, ..Build::default() }));
        }
        let b = &mut m.builds.iter_mut().find(|(n, _)| *n == build).expect("build").1;
        let int = |s: &str| s.trim().parse::<i128>().map_err(|_| format!("invalid literal for int() with base 10: {}", py::repr_str(s)));
        if let Some(key) = symbol.strip_prefix('@') {
            if bytes.is_empty() {
                b.texts.insert(key.to_owned(), file);
            } else {
                b.nums.insert(key.to_owned(), int(&bytes)?);
            }
        } else {
            let h = start.trim().strip_prefix("0x").or_else(|| start.trim().strip_prefix("0X")).unwrap_or(start.trim());
            let address =
                i128::from_str_radix(h, 16).map_err(|_| format!("invalid literal for int() with base 16: {}", py::repr_str(&start)))?;
            b.spans.push(Span { name: symbol, address, bytes: int(&bytes)?, file: (!file.is_empty()).then_some(file), module, line });
        }
    }
    Ok(m)
}

/// `write_sizes(root, measured)` text.
#[must_use]
pub fn sizes_text(m: &Measured) -> String {
    let mut out = String::new();
    py::csv_row(&mut out, &["build", "symbol", "start", "bytes", "file", "module"]);
    py::csv_row(&mut out, &["meta", "source_sha256", "", "", m.source_sha256.as_str(), ""]);
    for (name, b) in &m.builds {
        for k in ["used", "capacity", "asm", "offset", "c"] {
            py::csv_row(&mut out, &[name.as_str(), &format!("@{k}"), "", &b.num(k).to_string(), "", ""]);
        }
        for k in ["tag", "commit"] {
            py::csv_row(&mut out, &[name.as_str(), &format!("@{k}"), "", "", b.texts.get(k).map_or("", String::as_str), ""]);
        }
        let mut spans: Vec<&Span> = b.spans.iter().collect();
        spans.sort_by(|a, c| (a.address, &a.name).cmp(&(c.address, &c.name)));
        for s in spans {
            py::csv_row(
                &mut out,
                &[
                    name.as_str(),
                    &s.name,
                    &format!("0x{:08X}", s.address),
                    &s.bytes.to_string(),
                    s.file.as_deref().unwrap_or(""),
                    &s.module,
                ],
            );
        }
    }
    out
}

fn hex(s: &str) -> Option<i128> {
    i128::from_str_radix(s, 16).ok()
}

/// `capture(index, tag)`: the measured partition of BUILDS/TAG{r,p,,s,pta}.{json,map,nm} as sizes.tsv text, BUILDS
/// being the tree's builds/ unless given (a build worktree's).
///
/// # Errors
/// A build file is missing or malformed.
pub fn capture(ix: &Index, tag: &str, builds: Option<&Path>) -> Result<String, String> {
    let root = &ix.root;
    let dir = builds.map_or_else(|| root.join("builds"), Path::to_path_buf);
    let modules = crate::descr::modules(root)?;
    let mut symbols: HashMap<&str, BTreeSet<&str>> = HashMap::new();
    for s in &ix.symbols {
        symbols.entry(&s.name).or_default().insert(&s.file);
    }
    for g in &ix.globals {
        symbols.entry(&g.name).or_default().insert(&g.file);
    }
    let mut m = Measured { source_sha256: source_digest(ix), builds: vec![] };
    for suffix in ["r", "p", "", "s", "pta"] {
        let stem = format!("{tag}{suffix}");
        let manifest = json::parse(&py::read_text(&dir.join(format!("{stem}.json")))?)?;
        let mapped = py::read_text(&dir.join(format!("{stem}.map")))?;
        let off = re!(r"(?m)^([0-9A-F]+)  OCC_OFF$")
            .captures(&mapped)
            .and_then(|c| hex(&c[1]))
            .ok_or("'NoneType' object is not subscriptable")?;
        let num = |k: &str| manifest.get(k).int().ok_or_else(|| format!("'{k}'"));
        let (used, asm_used) = (num("cave_used")?, num("asm_used")?);
        let mut spans: Vec<Span> = Vec::new();
        let add = |entries: &BTreeMap<i128, Vec<(String, usize)>>, end: i128, domain: &str, spans: &mut Vec<Span>| {
            let addrs: Vec<i128> = entries.keys().copied().collect();
            for (i, &a) in addrs.iter().enumerate() {
                let stop = addrs.get(i + 1).copied().unwrap_or(end);
                if stop <= a {
                    continue;
                }
                let names = &entries[&a];
                let mut files: BTreeSet<&str> = BTreeSet::new();
                for (n, _) in names {
                    let mut base = re!(r"\.(?:constprop|isra|part|cold)\b.*").replace(n, "").into_owned();
                    if domain == "asm" {
                        base = base.split('.').next().unwrap_or("").to_owned();
                    }
                    if let Some(f) = symbols.get(base.as_str()) {
                        files.extend(f.iter().copied());
                    }
                }
                let file = (files.len() == 1).then(|| (*files.iter().next().expect("one")).to_owned());
                let module = file.as_deref().and_then(|f| owner(f, &modules)).unwrap_or("unattributed").to_owned();
                spans.push(Span {
                    name: names.iter().map(|(n, _)| n.as_str()).collect::<Vec<_>>().join(" / "),
                    address: a,
                    bytes: stop - a,
                    file,
                    module,
                    line: names[0].1,
                });
            }
        };
        let mut entries: BTreeMap<i128, Vec<(String, usize)>> = BTreeMap::new();
        for (i, t) in py::splitlines(&py::read_text(&dir.join(format!("{stem}.nm")))?).iter().enumerate() {
            if let Some(c) = re!(r"^([0-9a-fA-F]+) [TtDdBbRr] ([\w.]+)$").captures(t) {
                let a = hex(&c[1]).unwrap_or(-1);
                if CAVE + off <= a && a < CAVE + used {
                    entries.entry(a).or_default().push((c[2].to_owned(), i + 1));
                }
            }
        }
        add(&entries, CAVE + used, "C", &mut spans);
        let mut entries: BTreeMap<i128, Vec<(String, usize)>> = BTreeMap::new();
        let mut in_text = false;
        for (i, t) in py::splitlines(&mapped).iter().enumerate() {
            if t.contains("Section .text") {
                in_text = true;
            }
            if !in_text {
                continue;
            }
            if let Some(c) = re!(r"^\s*([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+([\w.]+)$").captures(t) {
                let a = hex(&c[2]).unwrap_or(-1);
                if CAVE <= a && a < CAVE + asm_used {
                    entries.entry(a).or_default().push((c[3].to_owned(), i + 1));
                }
            }
        }
        add(&entries, CAVE + asm_used, "asm", &mut spans);
        let assigned: i128 = spans.iter().map(|s| s.bytes).sum();
        spans.push(Span {
            name: "alignment / reserved gap".into(),
            address: CAVE + asm_used,
            bytes: used - assigned,
            file: None,
            module: "unattributed".into(),
            line: 1,
        });
        let mut b = Build { spans, ..Build::default() };
        for (k, src) in [("used", "cave_used"), ("capacity", "cave_size"), ("asm", "asm_used"), ("c", "occ_size")] {
            b.nums.insert(k.into(), num(src)?);
        }
        b.nums.insert("offset".into(), off);
        b.texts.insert("tag".into(), format!("{tag}{suffix}"));
        b.texts.insert("commit".into(), manifest.get("commit").str().to_owned());
        let flavour = manifest.get("flags").get("flavour").str().to_owned();
        if let Some(slot) = m.builds.iter_mut().find(|(n, _)| *n == flavour) {
            slot.1 = b;
        } else {
            m.builds.push((flavour, b));
        }
    }
    Ok(sizes_text(&m))
}

/// `sections(text)`: `## heading` -> body (stripped), lowercase headings.
#[must_use]
pub fn sections(text: &str) -> HashMap<String, String> {
    let mut starts: Vec<usize> = Vec::new();
    let mut pos = 0;
    for line in text.split_inclusive('\n') {
        if line.starts_with("## ") {
            starts.push(pos);
        }
        pos += line.len();
    }
    let mut out = HashMap::new();
    for (i, &st) in starts.iter().enumerate() {
        let end = starts.get(i + 1).copied().unwrap_or(text.len());
        let chunk = &text[st..end];
        let Some(nl) = chunk.find('\n') else { continue };
        let heading = &chunk[3..nl];
        if heading.is_empty() {
            continue;
        }
        out.insert(heading.to_lowercase(), py::strip(&chunk[nl + 1..]).to_owned());
    }
    out
}

fn lines_of(root: &Path, file: &str) -> Vec<String> {
    let p = root.join(file);
    if file.is_empty() || !p.is_file() {
        return vec![];
    }
    py::read_text(&p).map(|t| py::splitlines(&t).into_iter().map(str::to_owned).collect()).unwrap_or_default()
}

fn cited(lines: &[String], r: &Value) -> bool {
    let ln = r.get("line").int().unwrap_or(0);
    ln >= 1 && usize::try_from(ln).is_ok_and(|l| l <= lines.len() && lines[l - 1].contains(r.get("text").str()))
}

/// `validate_figures(index, figures)`.
///
/// # Errors
/// A malformed address (Python's `int(x, 16)` raises).
pub fn validate_figures(ix: &Index, figures: &[(String, Value)]) -> Result<Vec<String>, String> {
    let mut errors = Vec::new();
    for (module, spec) in figures {
        let mut extra: Vec<&Value> = spec.get("state").get("citations").arr().iter().collect();
        for cost in spec.get("costs").arr() {
            if matches!(cost, Value::Obj(_)) {
                extra.extend(cost.get("citations").arr());
            }
        }
        for r in extra {
            if !cited(&lines_of(&ix.root, r.get("file").str()), r) {
                errors.push(format!("stale shape evidence: {module} {}", r.repr()));
            }
        }
        if spec.get("skip").truthy() {
            if !spec.get("reason").truthy() {
                errors.push(format!("figure skip lacks reason: {module}"));
            }
            continue;
        }
        if !spec.get("figures").truthy() {
            errors.push(format!("missing technique figure: {module}"));
        }
        for fig in spec.get("figures").arr() {
            let ids: BTreeSet<&str> = fig.get("nodes").arr().iter().map(|n| n.get("id").str()).collect();
            if !fig.get("caption").truthy() || !fig.get("citations").truthy() {
                errors.push(format!("figure missing caption/citation: {module}"));
            }
            for node in fig.get("nodes").arr() {
                if !node.get("citations").truthy() {
                    errors.push(format!("figure stage lacks citation: {module}/{}", node.get("id").str()));
                }
            }
            for e in fig.get("edges").arr() {
                if !ids.contains(e.get("from").str()) || !ids.contains(e.get("to").str()) {
                    errors.push(format!("figure dead edge: {module}"));
                }
            }
            let mut refs: Vec<&Value> = fig.get("citations").arr().iter().collect();
            for n in fig.get("nodes").arr() {
                refs.extend(n.get("citations").arr());
            }
            for e in fig.get("edges").arr() {
                refs.extend(e.get("citations").arr());
            }
            for r in refs {
                let path = r.get("file").str();
                let lines = lines_of(&ix.root, path);
                if !cited(&lines, r) {
                    errors.push(format!("stale figure citation: {module} {}", r.repr()));
                }
                let joined = lines.join("\n");
                if let Some(sym) = r.get("symbol").as_str().filter(|s| !s.is_empty()) {
                    let defined_here = ix.by_name.get(sym).is_some_and(|v| v.iter().any(|&i| ix.symbols[i].file == path));
                    if !defined_here {
                        let n = regex::escape(sym);
                        let pat = format!(r"(?m)(?:^\s*[#%]define\s+{n}\b|^\s*{n}\s+(?:equ|=)|\b{n}\s*[:;=\[])");
                        if !regex::Regex::new(&pat).is_ok_and(|re| re.is_match(&joined)) {
                            errors.push(format!("missing figure symbol: {sym}"));
                        }
                    }
                }
                if let Some(a) = r.get("address").as_str().filter(|s| !s.is_empty()) {
                    let h = a.trim().strip_prefix("0x").or_else(|| a.trim().strip_prefix("0X")).unwrap_or(a.trim());
                    let v =
                        u128::from_str_radix(h, 16).map_err(|_| format!("invalid literal for int() with base 16: {}", py::repr_str(a)))?;
                    let pat = format!(r"(?i)0x0*{v:x}\b");
                    if !regex::Regex::new(&pat).is_ok_and(|re| re.is_match(&joined)) {
                        errors.push(format!("missing figure address: {a}"));
                    }
                }
            }
        }
    }
    Ok(errors)
}

/// `attribution_errors(measured, modules)`.
#[must_use]
pub fn attribution_errors(m: &Measured, modules: &[String]) -> Vec<String> {
    let mut errors = Vec::new();
    let Some(release) = m.build("release") else { return vec!["'release'".into()] };
    let known: i128 = release.spans.iter().filter(|s| modules.contains(&s.module)).map(|s| s.bytes).sum();
    if 100 * known < 90 * release.num("used") {
        errors.push("release attribution coverage below 90%".into());
    }
    for (name, b) in &m.builds {
        let mut spans: Vec<&Span> = b.spans.iter().filter(|s| s.bytes != 0).collect();
        spans.sort_by_key(|s| s.address);
        let mut cursor = CAVE;
        for s in spans {
            if s.address != cursor || s.bytes < 0 {
                errors.push(format!("non-partitioning measured spans: {name}"));
                break;
            }
            cursor += s.bytes;
            if !modules.contains(&s.module) && s.module != "unattributed" {
                errors.push(format!("unknown measured module: {}", s.module));
            }
        }
        if cursor != CAVE + b.num("used") {
            errors.push(format!("cave total mismatch: {name}"));
        }
    }
    errors
}

#[derive(Debug, Clone)]
pub struct Knob {
    pub name: String,
    pub value: String,
    pub file: String,
    pub line: usize,
    pub module: Option<String>,
}

const EXPLICIT: [&str; 13] = [
    "nmx_on",
    "obi_on",
    "ip_on",
    "ip_lazy_n",
    "seam_src",
    "g_occ_on",
    "g_gov_en",
    "g_hy_exp",
    "g_hy_direct",
    "seam_mbat",
    "seam_mbud",
    "seam_arkb",
    "seam_pkb",
];
const EXCLUDED: &[&str] = &[
    "lsc_cone_e",
    "g_force_plain",
    "m64_on",
    "gov_res_steps",
    "gov_res_maxH",
    "gcs_rest",
    "gcs_room",
    "g_cap_state",
    "st_sm_adv",
    "tl_rep",
    "g_pt_loading",
    "fx_ini_status",
    "set_texfilt",
    "set_fps",
    "set_vsync",
    "cv0_held",
    "gocc_cva",
    "hyb_bva",
    "occ_vcount",
    "dch_hit",
    "dch_miss",
    "se_abud",
    "se_dc1",
    "se_dc2",
    "sls_bad",
    "sls_ph",
    "sls_v",
    "sem_c",
    "gov_gpu_lim",
    "gcs_lever",
    "gov_unr_n",
    "arena_act",
    "arena_app",
    "gov_shd_lv",
    "gov_hy_us",
    "g_ini_loaded",
    "g_tl_bin",
    "g_seam_on",
    "g_seam_menu",
];

/// `controls(index, records, availability, modules)`.
#[must_use]
pub fn controls(ix: &Index, av: &Badges, modules: &[(String, Vec<String>)]) -> Vec<Knob> {
    let mut uses: HashMap<String, Vec<String>> = HashMap::new();
    let gate_re = re!(r"\b(?:if|cmp|test|ifdef|ifndef)\b");
    let word_re = re!(r"\b[A-Za-z_]\w*\b");
    for (file, f) in &ix.files {
        if !file.starts_with("src/") {
            continue;
        }
        for text in py::splitlines(&f.text) {
            if gate_re.is_match(text) {
                let names: BTreeSet<&str> = word_re.find_iter(text).map(|m| m.as_str()).collect();
                let t = py::head(py::strip(text), 180).to_owned();
                for n in names {
                    uses.entry(n.to_owned()).or_default().push(t.clone());
                }
            }
        }
    }
    let mut rows: Vec<(Knob, Vec<String>)> = Vec::new();
    let mut seen: BTreeSet<String> = BTreeSet::new();
    let explicit_re = re!(r"(?i)knob|poke|A/B|default|toggle|option|override|tuning|enabled|[01]\s*[=:]?\s*(?:off|on)|0\s*=|1\s*=");
    let suffix_re = re!(r"_(?:st|stat|bytes|count|fail|peak|cur|last|gen|cyc|sum|ptr|base|end|va|lv|us)$");
    for g in &ix.globals {
        if !g.file.starts_with("src/") || g.local || (!g.dims.is_empty() && g.scalar != Some(true)) {
            continue;
        }
        if EXCLUDED.contains(&g.name.as_str()) || seen.contains(&g.name) {
            continue;
        }
        let text = py::splitlines(&ix.files[&g.file].text).get(g.line.wrapping_sub(1)).map_or_else(String::new, |s| (*s).to_owned());
        let (note, code) = if g.file.ends_with(".asm") {
            text.find(';').map_or((String::new(), text.clone()), |p| (py::strip(&text[p + 1..]).to_owned(), text[..p].to_owned()))
        } else if let Some(c) = re!(r"/\*(.*?)\*/|/\*(.*)|//(.*)").captures(&text) {
            let m = c.get(0).expect("m");
            let n = c.get(1).or_else(|| c.get(2)).or_else(|| c.get(3)).map_or("", |x| x.as_str());
            (py::strip(n).to_owned(), text[..m.start()].to_owned())
        } else {
            (String::new(), text.clone())
        };
        let setting = g.name.starts_with("set_");
        let explicit = explicit_re.is_match(&note) || EXPLICIT.contains(&g.name.as_str());
        if !setting && !explicit {
            continue;
        }
        if suffix_re.is_match(&g.name) || py::split_ws(&g.typ).contains(&"const") {
            continue;
        }
        let pat = format!(r"\b{}\s*(?::\s*d[bwdq]\s+([^;]+)|=\s*([^;,]+))", regex::escape(&g.name));
        let value = regex::Regex::new(&pat)
            .ok()
            .and_then(|r| r.captures(&code).map(|c| c.get(1).or_else(|| c.get(2)).map_or("0", |x| x.as_str()).to_owned()))
            .unwrap_or_else(|| "0 (C zero initialization)".into());
        let gates: Vec<String> = uses
            .get(&g.name)
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .chain(uses.get(&format!("OCC_{}", g.name)).cloned().unwrap_or_default())
            .collect();
        if gates.is_empty() && !setting && !EXPLICIT.contains(&g.name.as_str()) && !re!(r"(?i)KNOB|poke|A/B|toggle").is_match(&note) {
            continue;
        }
        seen.insert(g.name.clone());
        let module = owner(&g.file, modules).map(str::to_owned);
        rows.push((
            Knob { name: g.name.clone(), value: py::strip(&value).to_owned(), file: g.file.clone(), line: g.line, module },
            av.at(&g.file, g.line),
        ));
    }
    if let Some(f) = ix.files.get("src/features/shadows.c") {
        for (i, text) in py::splitlines(&f.text).iter().enumerate() {
            if let Some(m) = re!(r"^#define (SHD_RCV_SCIS|SHD_RCV_SKIP|SHD_BLUR_MAX_PX)\s+(\w+)").captures(text) {
                let file = "src/features/shadows.c".to_owned();
                rows.push((
                    Knob { name: m[1].to_owned(), value: m[2].to_owned(), file: file.clone(), line: i + 1, module: Some("shadows".into()) },
                    av.at(&file, i + 1),
                ));
            }
        }
    }
    rows.sort_by(|(a, ab), (b, bb)| {
        let k = |k: &Knob, bs: &[String]| {
            (k.module.clone().unwrap_or_default(), !bs.iter().any(|x| x == "release"), k.file.clone(), k.line, k.name.clone())
        };
        k(a, ab).cmp(&k(b, bb))
    });
    rows.into_iter().map(|(k, _)| k).collect()
}

#[derive(Debug, Clone)]
pub struct Routine {
    pub id: String,
    pub clause: String,
}

#[derive(Debug, Clone)]
pub struct StateBuffer {
    pub name: String,
    pub bytes: i128,
    pub file: String,
    pub line: usize,
}

#[derive(Debug, Clone)]
pub struct Brief {
    pub purpose: String,
    pub state: String,
    pub verification: String,
    pub release_bytes: i128,
    pub routines: Vec<Routine>,
    pub helpers: Vec<String>,
    pub stock_paths: Vec<BTreeMap<String, String>>,
    pub buffers: Vec<String>,
    pub state_buffers: Vec<StateBuffer>,
    pub knobs: Vec<Knob>,
    pub rules: Vec<String>,
    pub flags: Vec<String>,
    pub figures: Value,
}

#[derive(Debug, Clone, Default)]
pub struct Shape {
    pub modules: Vec<(String, Brief)>,
    pub measured: Measured,
}

fn verification(doc: &str) -> &'static str {
    let mut v = "verification not recorded";
    for phrase in ["hardware-verified", "emulator only"] {
        let lower = doc.to_lowercase();
        let hit = py::find_words(&lower, phrase).into_iter().any(|p| {
            let before = &lower[..p];
            let b4: String = before.chars().rev().take(4).collect::<Vec<_>>().into_iter().rev().collect();
            b4 != "not "
        });
        if hit {
            v = phrase;
        }
    }
    v
}

/// `synthesize(index, items, records, availability, flow, views)`; the flow and size facts reach it through `views`.
///
/// # Errors
/// Any gate error (stale figures, attribution, capacity, digest, coverage), joined as Python's ValueError.
pub fn synthesize(ix: &Index, items: &Items, recs: &Records, av: &Badges, views: &Views, builder: &Builder) -> Result<Shape, String> {
    let root = &ix.root;
    let modules = crate::descr::modules(root)?;
    let names: Vec<String> = modules.iter().map(|(m, _)| m.clone()).collect();
    let measured = read_sizes(root)?;
    let mut figures: Vec<(String, Value)> = Vec::new();
    for m in &names {
        figures.push((m.clone(), json::parse(&py::read_text(&root.join(format!("docs/codemap/figures/{m}.json")))?)?));
    }
    let overview = json::parse(&py::read_text(&root.join("docs/codemap/overview.json"))?)?;
    let mut all = figures.clone();
    if let Some(slot) = all.iter_mut().find(|(k, _)| k == "overview") {
        slot.1 = overview.clone();
    } else {
        all.push(("overview".into(), overview.clone()));
    }
    let mut errors = validate_figures(ix, &all)?;
    errors.extend(attribution_errors(&measured, &names));
    for (b, data) in &measured.builds {
        let cap = builder.cave_sizes.get(b).ok_or_else(|| format!("'{b}'"))?;
        if data.num("capacity") != *cap {
            errors.push(format!("measured cave capacity disagrees with the build (gate/crates/build CAVE_SIZES): {b}"));
        }
    }
    if measured.source_sha256 != source_digest(ix) {
        errors.push(STALE_DIGEST.into());
    }
    let release = measured.build("release").ok_or("'release'")?.clone();
    let attributed: i128 = release.spans.iter().filter(|s| s.module != "unattributed").map(|s| s.bytes).sum();
    let used = release.num("used");
    #[allow(clippy::cast_precision_loss)]
    let coverage = if used == 0 { f64::INFINITY } else { 100.0 * attributed as f64 / used as f64 };
    if coverage < 90.0 {
        errors.push(format!("release attribution coverage below 90%: {}", py::f2(coverage)));
    }
    let knobs = controls(ix, av, &modules);
    let nodes = overview.get("figures").arr().first().ok_or("list index out of range")?.get("nodes");
    for n in nodes.arr() {
        for a in n.get("interventions").arr() {
            if !a.has("module") {
                return Err("'module'".into());
            }
        }
    }
    let hook_facts = hooks::read_hooks(root)?;
    let mut release_bytes: HashMap<(&str, &str), i128> = HashMap::new();
    for s in &release.spans {
        let Some(f) = s.file.as_deref() else { continue };
        let pieces: BTreeSet<&str> = re!(r" / |\.(?:constprop|isra|part)\.").split(&s.name).collect();
        for p in pieces {
            *release_bytes.entry((f, p)).or_default() += s.bytes;
        }
    }
    let mut result = Vec::new();
    for (module, fig) in &figures {
        let doc = py::read_text(&root.join(format!("docs/modules/{module}.md")))?;
        let parts = sections(&doc);
        let functions: Vec<(&str, usize)> = items
            .list
            .iter()
            .filter(|it| it.module == *module)
            .filter_map(|it| if let Raw::Func(i) = it.raw { Some((it.id.as_str(), i)) } else { None })
            .collect();
        let ids: BTreeSet<&str> = functions.iter().map(|x| x.0).collect();
        let entry: BTreeSet<&str> =
            views.edges.iter().filter(|e| e.kind == "hook" && recs.module(&e.target) == Some(module)).map(|e| e.target.as_str()).collect();
        let mut fan: HashMap<&str, i128> = HashMap::new();
        for e in &views.edges {
            if e.kind == "call" && ids.contains(e.target.as_str()) && !ids.contains(e.source.as_str()) {
                *fan.entry(e.target.as_str()).or_default() += 1;
            }
        }
        let size_of = |si: usize| {
            let s = &ix.symbols[si];
            release_bytes.get(&(s.file.as_str(), s.name.as_str())).copied().unwrap_or(0)
        };
        let mut ordered = functions.clone();
        let rel = |k: &str| recs.badges(k).iter().any(|b| b == "release");
        ordered.sort_by(|a, b| {
            let key = |x: &(&str, usize)| (!rel(x.0), !entry.contains(x.0), -fan.get(x.0).copied().unwrap_or(0), -size_of(x.1));
            key(a).cmp(&key(b)).then_with(|| a.0.cmp(b.0))
        });
        let buffers: Vec<&crate::model::MemRow> = views.memory.iter().filter(|r| r.module == *module).collect();
        let mut state_buffers = Vec::new();
        for g in &ix.globals {
            if owner(&g.file, &modules) != Some(module.as_str()) || !g.dims.is_empty() {
                continue;
            }
            let typ = g.typ.replace("static ", "").replace("const ", "");
            let typ = py::strip(&typ);
            let pat = format!(r"sizeof\(\s*(?:{}|{})\s*\)\s*==\s*(\d+)[uU]?", regex::escape(typ), regex::escape(&g.name));
            let text = &ix.files[&g.file].text;
            if let Some(c) = regex::Regex::new(&pat).ok().and_then(|r| r.captures(text)) {
                state_buffers.push(StateBuffer {
                    name: g.name.clone(),
                    bytes: c[1].parse().unwrap_or(0),
                    file: g.file.clone(),
                    line: g.line,
                });
            }
        }
        let built: BTreeSet<String> = functions.iter().flat_map(|(k, _)| recs.badges(k)).collect();
        let shared: &[&str] = match module.as_str() {
            "geaa" => &["set_msaa_sp", "set_msaa_mp", "set_msaa_menu"],
            "culler" => &["set_occ"],
            "frame" => &["set_interp"],
            _ => &[],
        };
        let own: Vec<Knob> =
            knobs.iter().filter(|k| k.module.as_deref() == Some(module) || shared.contains(&k.name.as_str())).cloned().collect();
        let evidence = fig.get("state");
        let state = if built.contains("release") {
            evidence.get("label").as_str().map_or_else(|| "default-on in release".to_owned(), str::to_owned)
        } else if built.contains("playtest") {
            "playtest-only".into()
        } else if built.iter().any(|b| b.starts_with("dev:")) {
            "dev-only".into()
        } else if module == "stock" {
            "header-only Â· inlined into release callers".into()
        } else {
            "host-only".into()
        };
        let rules: Vec<String> = parts
            .get("rules")
            .map(|r| py::splitlines(r).iter().filter(|l| l.starts_with("- ")).map(|l| l[2..].to_owned()).collect())
            .unwrap_or_default();
        let mut flags = Vec::new();
        let mut longest = functions.clone();
        longest
            .sort_by_key(|(_, si)| -(i64::try_from(ix.symbols[*si].end).unwrap_or(0) - i64::try_from(ix.symbols[*si].line).unwrap_or(0)));
        let mut branched = functions.clone();
        branched.sort_by_key(|(k, _)| std::cmp::Reverse(views.branch_count(k)));
        let mut flagged: Vec<(&str, usize)> = Vec::new();
        for x in longest.iter().take(3).chain(branched.iter().take(3)) {
            if !flagged.iter().any(|f| f.0 == x.0) {
                flagged.push(*x);
            }
        }
        for (k, si) in flagged {
            let s = &ix.symbols[si];
            let branches = views.branch_count(k);
            let lines = i64::try_from(s.end).unwrap_or(0) - i64::try_from(s.line).unwrap_or(0) + 1;
            if lines > 120 || branches > 20 {
                flags.push(format!("{}: {lines} lines, {branches} branches (threshold 120 lines / 20 branches)", s.name));
            }
        }
        let unknown = buffers.iter().filter(|r| r.bytes.is_none()).count();
        if unknown > 0 {
            flags.push(format!("{unknown} buffers with unknown size"));
        }
        let unnamed = hook_facts
            .iter()
            .filter(|h| h.get("module").map(String::as_str) == Some(module) && h.get("stock_name").map(String::as_str) == Some("unnamed"))
            .count();
        if unnamed > 0 {
            flags.push(format!("{unnamed} hooks without named containing stock functions"));
        }
        let unchecked = rules.iter().filter(|r| r.contains("[no check yet]") || !r.contains("[check:")).count();
        if unchecked > 0 {
            if !py::splitlines(&doc).contains(&"## Rules") {
                return Err("'## Rules' is not in list".into());
            }
            flags.push(format!("{unchecked} rules with no check"));
        }
        let purpose_text = parts.get("purpose").cloned().unwrap_or_default();
        let pl = py::splitlines(&purpose_text);
        let first = pl.first().ok_or("list index out of range")?;
        let rest: Vec<&str> = pl[1..].iter().filter(|l| !py::strip(l).is_empty()).map(|l| l.trim_end_matches('.')).collect();
        let purpose = format!("{}. {}.", first.trim_end_matches('.'), rest.join("; "));
        let clause = |k: &str| {
            let t = recs.get(k).map_or("", |r| r.owner_text.as_str());
            t.split(". ").next().unwrap_or("").split(';').next().unwrap_or("").trim_end_matches('.').to_owned()
        };
        result.push((
            module.clone(),
            Brief {
                purpose,
                state,
                verification: verification(&doc).into(),
                release_bytes: release.spans.iter().filter(|s| s.module == *module).map(|s| s.bytes).sum(),
                routines: ordered.iter().take(5).map(|(k, _)| Routine { id: (*k).to_owned(), clause: clause(k) }).collect(),
                helpers: ordered.iter().skip(5).map(|(k, _)| (*k).to_owned()).collect(),
                stock_paths: hook_facts.iter().filter(|h| h.get("module").map(String::as_str) == Some(module)).cloned().collect(),
                buffers: buffers.iter().map(|r| r.id.clone()).collect(),
                state_buffers,
                knobs: own,
                rules,
                flags,
                figures: fig.clone(),
            },
        ));
    }
    if !errors.is_empty() {
        return Err(errors.join("; "));
    }
    Ok(Shape { modules: result, measured })
}

pub const STALE_DIGEST: &str = "size evidence source digest changed; rebuild and capture sizes";

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sections_split_on_level_two_headings() {
        let s = sections("# T\n\n## Purpose\nA.\nB\n### sub\nC\n## Rules\n- r [check: x]\n");
        assert_eq!(s["purpose"], "A.\nB\n### sub\nC");
        assert_eq!(s["rules"], "- r [check: x]");
        assert_eq!(verification("Hardware-verified on 11-2"), "hardware-verified");
        assert_eq!(verification("not hardware-verified"), "verification not recorded");
    }
}
