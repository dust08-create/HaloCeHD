//! The seven generated reports (tools/ctx/codemap.py `write_reports`): SYMBOLS.tsv, CALLS.tsv, FILES.md, MODULES.md,
//! RESOURCES.md, HELPERS.md and PIPELINE.md.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fmt::Write as _;

use sha2::{Digest, Sha256};

use crate::index::{Index, Kind, Res, Sym, re};
use crate::py;
use crate::units;

/// `md(value)`.
#[must_use]
pub fn md(v: &str) -> String {
    v.replace('`', "").replace('|', "\\|").replace('\n', " ")
}

/// `listing(values, limit)`.
#[must_use]
pub fn listing<S: AsRef<str>>(values: &[S], limit: usize) -> String {
    let set: BTreeSet<&str> = values.iter().map(AsRef::as_ref).collect();
    let v: Vec<&str> = set.into_iter().collect();
    let mut s = v.iter().take(limit).map(|x| format!("`{}`", md(x))).collect::<Vec<_>>().join(", ");
    if v.len() > limit {
        let _ = write!(s, " (+{}; see source)", v.len() - limit);
    }
    if s.is_empty() { "none observed".into() } else { s }
}

fn hex12(s: &str) -> String {
    let d = Sha256::digest(s.as_bytes());
    d.iter().take(6).fold(String::new(), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// `stem(name)`.
#[must_use]
pub fn stem(name: &str) -> String {
    let split = re!(r"([a-z])([A-Z])").replace_all(name, "${1}_${2}").to_lowercase();
    let mut parts: Vec<&str> = split.split('_').collect();
    if parts.len() > 1 {
        parts.remove(0);
    }
    let value = parts.join("_");
    re!(r"(?:_?(?:impl|wrap|hook|v?\d+))+$").replace(&value, "").into_owned()
}

/// `normalized_body(s)`.
#[must_use]
pub fn normalized_body(s: &Sym) -> String {
    let raw = s.raw_body.as_deref().unwrap_or(&s.body);
    let r = re!(r#"(?s)"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|/\*.*?\*/|//[^\n]*|\w+|[^\s]"#);
    r.find_iter(raw).map(|m| m.as_str()).filter(|t| !t.starts_with("/*") && !t.starts_with("//")).collect::<Vec<_>>().join(" ")
}

/// `category(s)`.
#[must_use]
pub fn category(s: &Sym) -> &'static str {
    let name = s.name.to_lowercase();
    let text = format!("{name} {}", s.summary.to_lowercase());
    let groups: [(&str, &regex::Regex); 8] = [
        ("packing", re!(r"pack|unpack|encod|decod|crc|hash|_bpp|_fmt")),
        ("GPU push / surfaces / state", re!(r"^push_|^gpu_|^gown_|^gsurf_|^gquad_|^tf_stage")),
        ("file IO", re!(r"file|^fx_|^fz_|_open|_read|_write|_flush|_save|_load")),
        ("timing", re!(r"timer|rdtsc|_tsc|_us$|_ns|^gspan_|^gov_phase")),
        ("string", re!(r"str|_ieq|_name|_sfx")),
        ("pokes / telemetry", re!(r"poke|peek|^telem_|^fr_|^t0d_")),
        ("math", re!(r"sqrt|rsq|floor|ceil|lerp|blend|proj|matrix|_m2q|_q2m|_dot|_cross|clamp|raster|span|normal")),
        ("allocation / pools", re!(r"alloc|_free|pool|arena")),
    ];
    groups.iter().find(|(_, r)| r.is_match(&text)).map_or("subsystem helpers", |(g, _)| g)
}

/// `module_entry(index, rel)`.
#[must_use]
pub fn module_entry(ix: &Index, rel: &str) -> String {
    let funcs: Vec<&Sym> = ix.symbols.iter().filter(|s| s.file == rel).collect();
    let (mut outgoing, mut incoming) = (BTreeSet::new(), BTreeSet::new());
    for (a, b) in &ix.calls {
        let src = &ix.symbols[ix.by_key[a]].file;
        let dst = &ix.symbols[ix.by_key[b]].file;
        if src == rel && dst != rel {
            outgoing.insert(dst.clone());
        }
        if dst == rel && src != rel {
            incoming.insert(src.clone());
        }
    }
    let mut phases: Vec<&str> =
        funcs.iter().flat_map(|s| s.phases.iter().map(String::as_str)).collect::<BTreeSet<_>>().into_iter().collect();
    phases.sort_by_key(|p| ix.phase(p).map_or(0, |x| x.number));
    let regions: BTreeSet<&str> = funcs.iter().flat_map(|s| s.regions.iter().map(String::as_str)).collect();
    let exports: Vec<&str> = funcs.iter().filter(|s| s.exported).map(|s| s.name.as_str()).collect();
    let data: Vec<&str> = ix.globals.iter().filter(|g| g.file == rel && !g.is_static && !g.local).map(|g| g.name.as_str()).collect();
    let reads: Vec<&str> = funcs.iter().flat_map(|s| s.reads.iter().map(String::as_str)).collect();
    let writes: Vec<&str> = funcs.iter().flat_map(|s| s.writes.iter().map(String::as_str)).collect();
    let addrs: Vec<&str> = funcs.iter().flat_map(|s| s.addresses.iter().map(String::as_str)).collect();
    let region_rows: Vec<String> = regions
        .iter()
        .map(|r| ix.regions.get(*r).map_or_else(|| (*r).to_owned(), |p| format!("{r}={} at {}:{}", p.number, p.file, p.line)))
        .collect();
    let accessed: BTreeSet<&str> = reads.iter().chain(&writes).copied().collect();
    let evidence: Vec<&str> = ix
        .globals
        .iter()
        .filter(|g| g.file == rel || accessed.contains(g.name.as_str()))
        .flat_map(|g| g.maps.iter())
        .chain(funcs.iter().flat_map(|s| s.maps.iter()))
        .map(String::as_str)
        .collect();
    let out: Vec<&String> = outgoing.iter().collect();
    let inc: Vec<&String> = incoming.iter().collect();
    let mut lines = vec![
        format!("## {rel}"),
        ix.files[rel].purpose.clone(),
        String::new(),
        format!("- Exports / asm entry labels (source candidates): {}", listing(&exports, 50)),
        format!("- Exported data (source candidates): {}", listing(&data, 50)),
        format!("- Calls modules: {}", listing(&out, 30)),
        format!("- Called by modules: {}", listing(&inc, 30)),
        format!("- Reads (candidate): {}", listing(&reads, 60)),
        format!("- Writes (candidate, includes pointer arguments): {}", listing(&writes, 60)),
        format!("- Address references (indirect access unknown): {}", listing(&addrs, 30)),
        format!(
            "- Frame phases (call reachability, conditional): {}",
            if phases.is_empty() { "unknown / outside indexed frame paths".to_owned() } else { listing(&phases, 30) }
        ),
        format!("- Ownership regions (ids do not imply order): {}", listing(&region_rows, 30)),
        format!("- Map evidence: {}", listing(&evidence, 5)),
    ];
    for p in &phases {
        if let Some(pl) = ix.phase(p) {
            lines.push(format!("  - `{p}` marker: {}:{}", pl.file, pl.line));
        }
    }
    let neighbours: Vec<&String> = outgoing.union(&incoming).collect();
    if !neighbours.is_empty() {
        lines.extend([String::new(), "```mermaid".into(), "flowchart LR".into(), format!("  n0[\"{rel}\"]")]);
        for (i, other) in neighbours.iter().take(24).enumerate() {
            let i = i + 1;
            lines.push(format!("  n{i}[\"{other}\"]"));
            if outgoing.contains(*other) {
                lines.push(format!("  n0 --> n{i}"));
            }
            if incoming.contains(*other) {
                lines.push(format!("  n{i} --> n0"));
            }
        }
        lines.push("```".into());
        if neighbours.len() > 24 {
            lines.push("Diagram shows 24 neighbours; lists above include more.".into());
        }
    }
    lines.join("\n")
}

/// `resource_entry(r)`.
#[must_use]
pub fn resource_entry(r: &Res) -> String {
    let size = if r.size.is_empty() {
        format!("sizeof({})", r.typ.as_deref().unwrap_or("unknown").replace("static ", ""))
    } else {
        r.size.clone()
    };
    format!(
        "- **{}** — {}; {}\n  - Allocation / declaration / doc: `{}`; owner: `{}`; size/formula: `{}`\n  - Flavour: {}; lifetime: {}\n  - Readers (candidate): {}\n  - Writers (candidate): {}",
        md(&r.name),
        r.kind,
        r.summary.as_deref().unwrap_or(""),
        r.loc(),
        r.owner,
        md(&size),
        md(&r.flavour),
        md(&r.lifetime),
        listing(&r.readers, 18),
        listing(&r.writers, 18)
    )
}

fn duplicates(ix: &Index) -> Vec<(String, Vec<&Sym>)> {
    let mut stems: BTreeMap<String, Vec<&Sym>> = BTreeMap::new();
    let mut bodies: BTreeMap<String, Vec<&Sym>> = BTreeMap::new();
    for s in ix.symbols.iter().filter(|s| s.kind == Kind::Func) {
        stems.entry(stem(&s.name)).or_default().push(s);
        let body = normalized_body(s);
        let n = py::len(&body);
        if (8..=600).contains(&n) {
            bodies.entry(hex12(&body)).or_default().push(s);
        }
    }
    let mut out = Vec::new();
    for (reason, groups) in [("identical small body hash", bodies), ("normalized name stem", stems)] {
        for (key, group) in groups {
            let names: BTreeSet<&str> = group.iter().map(|s| s.name.as_str()).collect();
            if group.len() > 1 && names.len() > 1 {
                out.push((format!("{reason} {key}"), group));
            }
        }
    }
    out
}

fn pipeline(ix: &Index) -> String {
    let mut lines: Vec<String> = [
        "# Frame pipeline",
        "",
        "Generated from the hook table, GM markers, gown regions and docs/modules/memory.md.",
        "Arrows follow numeric frame markers. Entries sharing a marker are unordered unless the source/doc states order.",
        "Conditional / mirror windows may repeat or skip stages. GOR ids identify ownership, never time.",
        "",
    ]
    .map(String::from)
    .to_vec();
    let mut phases: Vec<&str> = ix.phases.iter().map(|(k, _)| k.as_str()).collect();
    phases.sort_by_key(|p| ix.phase(p).map_or(0, |x| x.number));
    let hook_names: BTreeSet<&str> = ix.hooks.iter().map(|h| h.name.as_str()).collect();
    let hooked: BTreeSet<&str> = ix.hooks.iter().map(|h| h.target.as_str()).collect();
    let documented: Vec<&str> = ix.docs.iter().filter(|d| d.file.ends_with("/docs/modules/memory.md")).map(|d| d.text.as_str()).collect();
    let documented = documented.join("\n");
    let groups: [(&str, &regex::Regex); 5] = [
        ("render", re!(r"(?s).*")),
        ("SEAM/GEAA", re!(r"^(?:seam_|se_|sem_|sc_|seh_|sep_|sems_)")),
        ("culler", re!(r"^(?:occ_|gocc_|cull_|box_|tri_)")),
        ("telemetry", re!(r"^(?:telem_|t0d_|burst_|fr_|gspan_)")),
        ("governor", re!(r"^gov|^gr_|^gu_|^gl_|^gb_|^gcs_")),
    ];
    for (title, pattern) in groups {
        lines.extend([format!("## {title}"), String::new(), "```mermaid".into(), "flowchart LR".into()]);
        let matched: Vec<&Sym> = ix.symbols.iter().filter(|s| pattern.is_match(&s.name) && s.kind != Kind::Py).collect();
        let active: BTreeSet<&str> = matched.iter().flat_map(|s| s.phases.iter().map(String::as_str)).collect();
        let visible: Vec<&str> = if title == "render" {
            phases.clone()
        } else {
            phases.iter().copied().filter(|p| active.contains(p) || *p == "GM_WB" || *p == "GM_PRESENT").collect()
        };
        let width = if visible.len() > 20 { 2 } else { 1 };
        let mut buckets: Vec<Vec<&str>> = visible.chunks(width).map(<[&str]>::to_vec).collect();
        let detail_post = title == "render" && documented.contains("sun glow 0x606B0") && ix.by_name.contains_key("seam_post");
        if detail_post {
            buckets.retain(|b| !b.iter().any(|p| ["GM_POST", "GM_SCOPEA", "GM_SCOPEB", "GM_PRESENT"].contains(p)));
        }
        let mut nodes: Vec<String> = Vec::new();
        for bucket in &buckets {
            let mut entries: Vec<&Sym> =
                matched.iter().copied().filter(|s| s.phases.iter().any(|p| bucket.contains(&p.as_str()))).collect();
            entries.sort_by(|a, b| {
                let k = |s: &Sym| (!hook_names.contains(s.name.as_str()), s.regions.is_empty(), !s.exported);
                k(a).cmp(&k(b)).then_with(|| a.name.cmp(&b.name))
            });
            let mut names: Vec<&str> = Vec::new();
            for s in &entries {
                if !names.contains(&s.name.as_str()) {
                    names.push(&s.name);
                }
            }
            let mut label = bucket.iter().map(|p| p.replace("GM_", "")).collect::<Vec<_>>().join(" / ");
            if names.is_empty() {
                label += ": no static entry found";
            } else {
                let _ = write!(label, ": {}", names.iter().take(4).copied().collect::<Vec<_>>().join(", "));
            }
            nodes.push(label);
        }
        if detail_post {
            nodes.extend(
                [
                    "POST 22: gm_post; gocc_post / gpass_run if telem",
                    "22: stock sun glow 0x606B0",
                    "22: seam_post / sc_post (GEAA + contrast)",
                    "22: burst_post if telem (last)",
                    "SCOPEA 23: screen effects; RT7 aliases depth",
                    "SCOPEB 24: HUD / hy_upscale",
                    "PRESENT 25: present_hook / aa1x / Present",
                ]
                .map(String::from),
            );
        }
        for (i, label) in nodes.iter().enumerate() {
            lines.push(format!("  p{i}[\"{label}\"]"));
            if i > 0 {
                lines.push(format!("  p{} --> p{i}", i - 1));
            }
        }
        lines.extend(["```".into(), String::new()]);
        let mut relevant: Vec<&Sym> = ix
            .symbols
            .iter()
            .filter(|s| pattern.is_match(&s.name) && (!s.regions.is_empty() || hooked.contains(s.key().as_str())))
            .collect();
        relevant.sort_by_key(|a| (a.phases.is_empty(), a.loc()));
        for s in relevant.iter().take(20) {
            lines.push(format!("- `{}` — `{}`; phases: {}; regions: {}", s.name, s.loc(), listing(&s.phases, 30), listing(&s.regions, 30)));
        }
        if relevant.len() > 20 {
            lines.push("- Additional entry points: see MODULES.md.".into());
        }
    }
    lines.extend([String::new(), "## Ordering evidence".into(), String::new()]);
    for h in &ix.hooks {
        let t = h.target.rsplit_once(':').map_or(h.target.as_str(), |(a, _)| a);
        lines.push(format!("- `{}` @ `{}` → `{t}` ({}:{})", h.name, h.site, h.file, h.line));
    }
    for d in &ix.docs {
        if d.file.ends_with("/docs/modules/memory.md") && d.name.starts_with("1.") {
            lines.extend([
                String::new(),
                "### Stock / mod order and reuse constraints".into(),
                format!("{}:{}\n\n{}", d.file, d.line, d.text),
            ]);
        }
    }
    lines.join("\n") + "\n"
}

/// `write_utf8` text: every line right-stripped.
#[must_use]
pub fn utf8(text: &str) -> String {
    text.split('\n').map(py::rstrip).collect::<Vec<_>>().join("\n")
}

/// The generated reports, name -> exact file content.
///
/// # Errors
/// A prose quantity Python's `float()` rejects.
pub fn reports(ix: &Index, generator: &str) -> Result<BTreeMap<String, String>, String> {
    let mut out = BTreeMap::new();
    let syms = &ix.symbols;
    let mut t = String::new();
    py::csv_row(&mut t, &["name", "kind", "file", "line", "summary"]);
    for s in syms {
        let line = s.line.to_string();
        let summary = if s.summary.is_empty() { "-" } else { &s.summary };
        py::csv_row(&mut t, &[s.name.as_str(), s.kind.as_str(), &s.file, &line, summary]);
    }
    out.insert("SYMBOLS.tsv".into(), t);
    let pairs: BTreeSet<(&str, &str)> =
        ix.calls.iter().map(|(a, b)| (syms[ix.by_key[a]].name.as_str(), syms[ix.by_key[b]].name.as_str())).collect();
    let mut t = String::new();
    py::csv_row(&mut t, &["caller", "callee"]);
    for (a, b) in pairs {
        py::csv_row(&mut t, &[a, b]);
    }
    out.insert("CALLS.tsv".into(), t);
    let mut by_file: HashMap<&str, Vec<&str>> = HashMap::new();
    for s in syms {
        by_file.entry(&s.file).or_default().push(&s.name);
    }
    let mut files = vec![format!("# Code map (generated by {generator}; do not edit)"), String::new()];
    for (rel, f) in &ix.files {
        let names = by_file.get(rel.as_str()).map_or(&[][..], Vec::as_slice);
        let shown = names.iter().take(40).copied().collect::<Vec<_>>().join(", ");
        let more = if names.len() > 40 { " ..." } else { "" };
        files.push(format!("- `{rel}` ({} lines): {}\n  {shown}{more}", f.lines, f.purpose));
    }
    let mut md_files: Vec<(&str, String)> = vec![("FILES.md", files.join("\n") + "\n")];
    let mut modules: Vec<String> = [
        "# Modules (generated; source candidates, not a compiler proof)",
        "",
        "Reads/writes are lexical candidates; pointer arguments conservatively count as writes. Indirect calls, macros,",
        "local shadowing and aliases can hide accesses.",
        "Machine-local linker maps intentionally excluded for reproducibility.",
        "",
    ]
    .map(String::from)
    .to_vec();
    for rel in ix.files.keys() {
        if rel.ends_with(".c") || rel.ends_with(".asm") {
            modules.push(module_entry(ix, rel));
        }
    }
    md_files.push(("MODULES.md", modules.join("\n\n") + "\n"));
    let mut res: Vec<String> = [
        "# Resource registry (generated; reuse before adding)",
        "",
        "Source candidates include arrays, surface headers, pools and allocation calls. Documented targets retain H/M/G",
        "confidence labels. Entries may alias or describe the same allocation; do not sum their sizes. Unknown != unused.",
        "Lifetimes marked hint need free/reset-path review; static storage persists from boot. Pointer access is conservative.",
        "",
    ]
    .map(String::from)
    .to_vec();
    let owners: BTreeSet<&str> = ix.resources.iter().map(|r| r.owner.as_str()).collect();
    for owner in owners {
        res.extend([format!("## {owner}"), String::new()]);
        res.extend(ix.resources.iter().filter(|r| r.owner == owner).map(resource_entry));
        res.push(String::new());
    }
    res.extend(["## No observed readers (review candidates, not proof of unused memory)".into(), String::new()]);
    for r in &ix.resources {
        if r.readers.is_empty() && (r.kind == "array" || r.kind == "asm data") {
            res.push(format!("- `{}` at `{}` ({})", r.name, r.loc(), r.size));
        }
    }
    md_files.push(("RESOURCES.md", res.join("\n") + "\n"));
    let mut helpers: Vec<String> = [
        "# Helpers (generated)",
        "",
        "All C functions are included, including static helpers; purpose groups are name/comment heuristics.",
        "",
    ]
    .map(String::from)
    .to_vec();
    let groups: BTreeSet<&str> = syms.iter().filter(|s| s.kind == Kind::Func).map(category).collect();
    for g in groups {
        helpers.extend([format!("## {g}"), String::new()]);
        for s in syms.iter().filter(|s| s.kind == Kind::Func && category(s) == g) {
            helpers.push(format!("- `{}` — `{}`; {}; flavour: {}", s.signature, s.loc(), s.summary, s.flavour));
        }
    }
    helpers.extend(
        [
            "",
            "## Likely duplicates",
            "",
            "Candidates only: same stems / small-body hashes do not imply equivalent contracts or safe merging.",
            "",
        ]
        .map(String::from),
    );
    for (reason, group) in duplicates(ix) {
        let list: Vec<String> = group.iter().map(|s| format!("`{}` ({})", s.name, s.loc())).collect();
        helpers.push(format!("- {reason}: {}", list.join(", ")));
    }
    md_files.push(("HELPERS.md", helpers.join("\n") + "\n"));
    md_files.push(("PIPELINE.md", pipeline(ix)));
    for (name, text) in md_files {
        let first = utf8(&text);
        let sized = units::markdown_sizes(&py::newlines(&first))?;
        out.insert(name.into(), utf8(&sized));
    }
    Ok(out)
}
