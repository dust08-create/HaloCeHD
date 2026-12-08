//! Retail boundary facts (tools/ctx/views/hooks.py): docs/codemap/hooks.tsv, one row per patch-table hook with its
//! containing stock function, path, phases, saved registers and callbacks. The tree facts are re-derived; the stock
//! containment and paths come from the committed table unless the local Ghidra export is asked for (`--hooks`).

use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::path::Path;

use crate::descr::{Items, Raw, owner};
use crate::index::{Index, re};
use crate::json::Value;
use crate::model::{Records, Views, ledger};
use crate::py;
use crate::sizes::Sizes;

pub const FIELDS: [&str; 13] = [
    "hook_address",
    "patch_kind",
    "stock_function",
    "stock_name",
    "description",
    "stock_path",
    "phase",
    "entry",
    "preserves",
    "callbacks",
    "trust",
    "module",
    "source",
];

pub type Row = BTreeMap<String, String>;

/// `read_hooks(root)`: the committed rows ([] when the file is absent).
///
/// # Errors
/// Unreadable, or a wrong header.
pub fn read_hooks(root: &Path) -> Result<Vec<Row>, String> {
    let p = root.join("docs/codemap/hooks.tsv");
    if !p.exists() {
        return Ok(vec![]);
    }
    let (header, rows) = py::dict_rows(&py::read_raw(&p)?);
    if header != FIELDS {
        return Err("invalid hooks.tsv header".into());
    }
    Ok(rows
        .into_iter()
        .map(|r| FIELDS.iter().map(|f| (*f).to_owned()).zip(r.into_iter().map(Option::unwrap_or_default)).collect())
        .collect())
}

/// `table(rows)`.
#[must_use]
pub fn table(rows: &[Row]) -> String {
    let mut s = String::new();
    py::csv_row(&mut s, &FIELDS);
    for r in rows {
        let v: Vec<&str> = FIELDS.iter().map(|f| r.get(*f).map_or("", String::as_str)).collect();
        py::csv_row(&mut s, &v);
    }
    s
}

fn clause(text: &str) -> String {
    let first = re!(r"\\n|[;\n]|\. ").split(text).next().unwrap_or("");
    let s = py::strip(first);
    if s.is_empty() { "description not established".into() } else { s.to_owned() }
}

/// `ast.literal_eval` of a double-quoted literal's body (the escapes Python decodes).
fn py_unescape(s: &str) -> String {
    let c: Vec<char> = s.chars().collect();
    let mut o = String::new();
    let mut i = 0;
    while i < c.len() {
        if c[i] != '\\' || i + 1 >= c.len() {
            o.push(c[i]);
            i += 1;
            continue;
        }
        let e = c[i + 1];
        i += 2;
        match e {
            '\n' => {}
            '\\' => o.push('\\'),
            '\'' => o.push('\''),
            '"' => o.push('"'),
            'a' => o.push('\u{7}'),
            'b' => o.push('\u{8}'),
            'f' => o.push('\u{c}'),
            'n' => o.push('\n'),
            'r' => o.push('\r'),
            't' => o.push('\t'),
            'v' => o.push('\u{b}'),
            '0'..='7' => {
                let mut v = e.to_digit(8).unwrap_or(0);
                for _ in 0..2 {
                    if let Some(d) = c.get(i).and_then(|x| x.to_digit(8)) {
                        v = v * 8 + d;
                        i += 1;
                    }
                }
                o.push(char::from_u32(v).unwrap_or('\u{fffd}'));
            }
            'x' => {
                let h: String = c.get(i..i + 2).map(|x| x.iter().collect()).unwrap_or_default();
                if let Ok(v) = u32::from_str_radix(&h, 16) {
                    o.push(char::from_u32(v).unwrap_or('\u{fffd}'));
                    i += 2;
                }
            }
            _ => {
                o.push('\\');
                o.push(e);
            }
        }
    }
    o
}

/// `derive(index, data, use_export)`.
///
/// # Errors
/// An unresolved hook address, an unreadable ledger / export, or no patch table.
pub fn derive(
    ix: &Index,
    items: &Items,
    recs: &Records,
    views: &Views,
    flow: &Value,
    sizes: &Sizes,
    use_export: bool,
) -> Result<Vec<Row>, String> {
    let root = &ix.root;
    let old: HashMap<(String, String), Row> =
        read_hooks(root)?.into_iter().map(|r| ((r["hook_address"].clone(), r["entry"].clone()), r)).collect();
    let ledger: HashMap<i128, BTreeMap<String, String>> = ledger(root)?.into_iter().collect();
    let label = |a: i128| format!("0x{a:08X} {}", ledger.get(&a).and_then(|r| r.get("name")).map_or("unnamed", String::as_str));
    let mut functions: Vec<(i128, i128)> = Vec::new();
    let mut callers: HashMap<i128, BTreeSet<i128>> = HashMap::new();
    let export = root.join("re/export");
    if use_export && export.join("functions.tsv").is_file() {
        let (h, rows) = py::dict_rows(&py::read_text(&export.join("functions.tsv"))?);
        let col = |n: &str| h.iter().position(|x| x == n).ok_or_else(|| format!("'{n}'"));
        let (ce, cs) = (col("entry")?, col("size")?);
        for r in rows {
            let e = r[ce].clone().unwrap_or_default();
            let s = r[cs].clone().unwrap_or_default();
            let e = i128::from_str_radix(e.trim_start_matches("0x"), 16).map_err(|_| format!("bad entry {e}"))?;
            let s = if let Some(x) = s.strip_prefix("0x") { i128::from_str_radix(x, 16) } else { s.parse() }
                .map_err(|_| format!("bad size {s}"))?;
            functions.push((e, s));
        }
        functions.sort_unstable();
        let (h, rows) = py::dict_rows(&py::read_text(&export.join("xrefs.tsv"))?);
        let col = |n: &str| h.iter().position(|x| x == n).ok_or_else(|| format!("'{n}'"));
        let (ct, cf, cto) = (col("type")?, col("from_func")?, col("to_func")?);
        let hexv = |s: &str| re!(r"^0x[0-9a-fA-F]+$").is_match(s).then(|| i128::from_str_radix(&s[2..], 16).ok()).flatten();
        for r in rows {
            let g = |i: usize| r[i].clone().unwrap_or_default();
            if g(ct) == "call"
                && let (Some(f), Some(t)) = (hexv(&g(cf)), hexv(&g(cto)))
            {
                callers.entry(t).or_default().insert(f);
            }
        }
    }
    let addresses: Vec<i128> = functions.iter().map(|x| x.0).collect();
    let root_names =
        ["q_main_loop", "render_frame_windows", "q_render_frame_windows", "q_render_frame_nogame", "render_player_window", "render_window"];
    let roots: BTreeSet<i128> =
        ledger.iter().filter(|(_, r)| r.get("name").is_some_and(|n| root_names.contains(&n.as_str()))).map(|(a, _)| *a).collect();
    let path_to = |target: i128| -> String {
        let mut q: VecDeque<Vec<i128>> = VecDeque::from([vec![target]]);
        let mut seen: BTreeSet<i128> = [target].into();
        while let Some(path) = q.pop_front() {
            let last = *path.last().expect("path");
            if roots.contains(&last) {
                return path.iter().rev().map(|a| label(*a)).collect::<Vec<_>>().join(" -> ");
            }
            if path.len() >= 4 {
                continue;
            }
            for &p in callers.get(&last).into_iter().flatten() {
                if seen.insert(p) {
                    let mut np = path.clone();
                    np.push(p);
                    q.push_back(np);
                }
            }
        }
        String::new()
    };
    let mut adjacency: HashMap<&str, BTreeSet<&str>> = HashMap::new();
    let mut callbacks: HashMap<&str, BTreeSet<&str>> = HashMap::new();
    for e in &views.edges {
        if e.kind == "call" {
            adjacency.entry(&e.source).or_default().insert(&e.target);
        } else if e.kind == "stock-out" {
            callbacks.entry(&e.source).or_default().insert(&e.target);
        }
    }
    let reachable = |start: &str| -> BTreeSet<String> {
        let mut found: BTreeSet<String> = BTreeSet::new();
        let mut todo = vec![start.to_owned()];
        while let Some(k) = todo.pop() {
            if !found.insert(k.clone()) {
                continue;
            }
            if let Some(n) = adjacency.get(k.as_str()) {
                todo.extend(n.iter().filter(|x| !found.contains(**x)).map(|x| (*x).to_owned()));
            }
        }
        found
    };
    let mut phase_reach: Vec<(String, BTreeSet<String>)> = Vec::new();
    for p in flow.get("phases").arr() {
        let mut set = BTreeSet::new();
        for e in p.get("entries").arr() {
            set.extend(reachable(e.get("id").str()));
        }
        let id = p.get("id").str().to_owned();
        if let Some(slot) = phase_reach.iter_mut().find(|(k, _)| *k == id) {
            slot.1 = set;
        } else {
            phase_reach.push((id, set));
        }
    }
    let modules = crate::descr::modules(root)?;
    let mut by_name: HashMap<&str, Vec<&str>> = HashMap::new();
    for it in &items.list {
        if it.kind == "function" {
            by_name.entry(it.name.as_str()).or_default().push(it.id.as_str());
        }
    }
    let mut macros: HashMap<String, String> = HashMap::new();
    for f in ix.files.values() {
        for m in re!(r"(?ms)^%macro\s+(\w+)\s+\d+[^\n]*\n(.*?)^%endmacro").captures_iter(&f.text) {
            macros.insert(m[1].to_owned(), m[2].to_owned());
        }
    }
    let file = "src/asm/11_patch_table.asm";
    let text = &ix.files.get(file).ok_or_else(|| format!("'{file}'"))?.text;
    let tl = py::splitlines(text);
    let mut rows: Vec<Row> = Vec::new();
    let body_of = |k: &str| items.get(k).and_then(|it| if let Raw::Func(i) = it.raw { Some(ix.symbols[i].body.as_str()) } else { None });
    for (li, raw) in tl.iter().enumerate() {
        let line = li + 1;
        let code = py::strip(raw.split(';').next().unwrap_or(""));
        let Some(m) = re!(r"^PATCH_D32\s+(.+?),\s*(.+?),\s*(\w+)\s*(.*)$").captures(code) else { continue };
        let (site, entry, tail) = (m[1].to_owned(), m[3].to_owned(), m[4].to_owned());
        if !re!(r"^[A-Za-z_]\w*$").is_match(&entry) {
            continue;
        }
        let address = sizes.value(&site, file).ok_or_else(|| format!("unresolved hook address: {site}"))?;
        let relative = re!(r"-\s*\((.+?)\s*\+\s*5\)").captures(&tail);
        let instruction = match &relative {
            Some(r) => sizes.value(&r[1], file),
            None => Some(address),
        }
        .ok_or("unsupported format string passed to NoneType.__format__")?;
        let mut kind = if relative.is_some() { "call" } else { "data" };
        for prior in &tl[line.saturating_sub(4)..li] {
            if let Some(op) = re!(r"(?i)^\s*PATCH\s+([^,]+),\s*\{[^}]+\},\s*\{0x(E8|E9)\}").captures(prior)
                && sizes.value(&op[1], file) == Some(instruction)
            {
                kind = if op[2].eq_ignore_ascii_case("E9") { "jmp" } else { "call" };
            }
        }
        let source = format!("{file}:{line}");
        let empty = Row::new();
        let previous = old.get(&(format!("0x{instruction:08X}"), entry.clone())).unwrap_or(&empty);
        let mut containing = previous.get("stock_function").cloned().unwrap_or_default();
        let mut path = previous.get("stock_path").cloned().unwrap_or_default();
        if !functions.is_empty() {
            let pos = addresses.partition_point(|&a| a <= instruction);
            containing = String::new();
            if pos > 0 && instruction < functions[pos - 1].0 + functions[pos - 1].1 {
                containing = format!("0x{:08X}", functions[pos - 1].0);
            }
            path = if !containing.is_empty() && kind != "data" {
                path_to(i128::from_str_radix(&containing[2..], 16).unwrap_or(0))
            } else {
                String::new()
            };
        }
        let info = if containing.is_empty() {
            None
        } else {
            let h = containing.trim().strip_prefix("0x").or_else(|| containing.trim().strip_prefix("0X")).unwrap_or(containing.trim());
            ledger.get(
                &i128::from_str_radix(h, 16)
                    .map_err(|_| format!("invalid literal for int() with base 16: {}", py::repr_str(&containing)))?,
            )
        };
        let info_get = |k: &str, d: &str| info.and_then(|i| i.get(k)).cloned().unwrap_or_else(|| d.to_owned());
        let stripped = entry.strip_prefix("OCC_").unwrap_or(&entry).to_owned();
        let keys: Vec<&str> = {
            let a = by_name.get(entry.as_str()).cloned().unwrap_or_default();
            if a.is_empty() { by_name.get(stripped.as_str()).cloned().unwrap_or_default() } else { a }
        };
        let mut definition_files: Vec<&str> = Vec::new();
        if keys.is_empty() {
            let (e, s) = (regex::escape(&entry), regex::escape(&stripped));
            let pat = format!(r"(?m)^\s*(?:{e}\s*[:;]|[A-Z][A-Z_0-9]*\s+{e}\s*,|[A-Z][A-Z_0-9]*\(\s*{s}\s*,)");
            let r = regex::Regex::new(&pat).map_err(|e| e.to_string())?;
            definition_files = ix
                .files
                .iter()
                // every alternative of the pattern spells the entry or the stripped name, so a file without either is skipped unscanned
                .filter(|(f, v)| f.starts_with("src/") && *f != file && (v.text.contains(&entry) || v.text.contains(&stripped)) && r.is_match(&v.text))
                .map(|(f, _)| f.as_str())
                .collect();
        }
        let module = if let Some(k) = keys.first() {
            recs.module(k).unwrap_or("").to_owned()
        } else {
            definition_files
                .iter()
                .find_map(|f| owner(f, &modules))
                .map(str::to_owned)
                .or_else(|| views.memory.iter().find(|r| r.name == entry).map(|r| r.module.clone()))
                .unwrap_or_else(|| "build".into())
        };
        let phases: Vec<&str> = {
            let mut v: Vec<&str> =
                phase_reach.iter().filter(|(_, reach)| keys.iter().any(|k| reach.contains(*k))).map(|(p, _)| p.as_str()).collect();
            v.sort_unstable();
            v
        };
        let mut saved: BTreeSet<String> = BTreeSet::new();
        let mut stack: Vec<String> = Vec::new();
        let mut outgoing: BTreeSet<&str> = BTreeSet::new();
        let mut extra_bodies: Vec<String> = Vec::new();
        let mut extra_callbacks: BTreeSet<i128> = BTreeSet::new();
        if keys.is_empty() {
            let pat = format!(r"(?m)^\s*(\w+)\s+({}\s*,[^;\n]+)", regex::escape(&entry));
            let r = regex::Regex::new(&pat).map_err(|e| e.to_string())?;
            for (f, v) in &ix.files {
                if !f.starts_with("src/") || f == file || !v.text.contains(&entry) {
                    continue;
                }
                for call in r.captures_iter(&v.text) {
                    let Some(mac) = macros.get(&call[1]) else { continue };
                    let args: Vec<String> = call[2].split(',').map(|a| py::strip(a).to_owned()).collect();
                    let expanded = re!(r"%(\d+)").replace_all(mac, |c: &regex::Captures| {
                        let n: usize = c[1].parse().unwrap_or(usize::MAX);
                        if n >= 1 && n <= args.len() { args[n - 1].clone() } else { c[0].to_owned() }
                    });
                    for t in re!(r"\bcall\s+(0x[0-9a-fA-F]+)").captures_iter(&expanded) {
                        if let Ok(v) = i128::from_str_radix(&t[1][2..], 16) {
                            extra_callbacks.insert(v);
                        }
                    }
                    extra_bodies.push(expanded.into_owned());
                }
            }
            let fa = format!(r"FA_SITE\(\s*{}\s*,[^,]+,\s*(0x[0-9a-fA-F]+)\s*\)", regex::escape(&stripped));
            let fa = regex::Regex::new(&fa).map_err(|e| e.to_string())?;
            for f in &definition_files {
                let text = &ix.files[*f].text;
                let sites: Vec<i128> = fa.captures_iter(text).filter_map(|c| i128::from_str_radix(&c[1][2..], 16).ok()).collect();
                if sites.is_empty() {
                    continue;
                }
                extra_callbacks.extend(sites);
                let asm: String =
                    re!(r#""(?:\\.|[^"\\])*""#).find_iter(text).map(|m| py_unescape(&m.as_str()[1..m.as_str().len() - 1])).collect();
                if asm.contains("pushfl") && asm.contains("popfl") {
                    saved.insert("EFLAGS (inline thunk)".into());
                }
                for c in re!(r"\bmovl\s+%(e[abcd]x|e[sd]i|ebp),\s*(\w+(?:\+\d+)?)").captures_iter(&asm) {
                    let back = format!(r"\bmovl\s+{},\s*%{}\b", regex::escape(&c[2]), &c[1]);
                    if regex::Regex::new(&back).is_ok_and(|r| r.is_match(&asm)) {
                        saved.insert(format!("{} (inline thunk spill)", c[1].to_uppercase()));
                    }
                }
            }
        }
        for body in &extra_bodies {
            if body.contains("pushad") && body.contains("popad") {
                saved.insert("integer registers (pushad/popad)".into());
            }
            if body.contains("pushfd") && body.contains("popfd") {
                saved.insert("EFLAGS".into());
            }
            for c in re!(r"\bmov\s+\[[^\]]+\],\s*(e[abcd]x|e[sd]i|ebp)\b").captures_iter(body) {
                let back = format!(r"\bmov\s+{},\s*\[", &c[1]);
                if regex::Regex::new(&back).is_ok_and(|r| r.is_match(body)) {
                    saved.insert(format!("{} (macro spill)", c[1].to_uppercase()));
                }
            }
            if body.contains("pop     dword") {
                stack.push("return address parked by macro".into());
            }
        }
        for key in &keys {
            let body = body_of(key).unwrap_or("");
            let scope = reachable(key);
            let kfile = recs.get(key).and_then(|r| r.file.clone());
            let helpers: Vec<&str> = scope
                .iter()
                .filter(|k| items.contains(k) && recs.get(k).and_then(|r| r.file.clone()) == kfile)
                .filter_map(|k| body_of(k))
                .collect();
            let save_body = helpers.join("\n");
            let w = |b: &str, n: &str| !py::find_words(b, n).is_empty();
            if w(body, "pushad") && w(body, "popad") {
                saved.insert("integer registers (pushad/popad)".into());
            }
            if w(body, "pushfd") && w(body, "popfd") {
                saved.insert("EFLAGS".into());
            }
            for c in re!(r"(?m)^\s*push\s+(e[abcd]x|e[sd]i|ebp)\b").captures_iter(body) {
                let back = format!(r"\bpop\s+{}\b", &c[1]);
                if regex::Regex::new(&back).is_ok_and(|r| r.is_match(body)) {
                    saved.insert(c[1].to_uppercase());
                }
            }
            let xmm: BTreeSet<String> =
                re!(r"\b(?:movups|movaps|movdqu)\s+\[esp[^\]]*\],\s*(xmm\d)").captures_iter(&save_body).map(|c| c[1].to_owned()).collect();
            for r in xmm {
                saved.insert(format!("{} (save helper)", r.to_uppercase()));
            }
            if w(body, "fxsave") || w(body, "fnsave") {
                saved.insert("FP/SSE state".into());
            }
            let cleanup: BTreeSet<String> = re!(r"\bret\s+(\d+)\b").captures_iter(body).map(|c| c[1].to_owned()).collect();
            if !cleanup.is_empty() {
                stack.push(format!("return discards {} B", cleanup.into_iter().collect::<Vec<_>>().join(",")));
            }
            for k in &scope {
                if let Some(cb) = callbacks.get(k.as_str()) {
                    outgoing.extend(cb.iter().copied());
                }
            }
        }
        let mut cbs: BTreeSet<i128> =
            outgoing.iter().filter_map(|k| k.split(':').nth(1).and_then(|h| i128::from_str_radix(h, 16).ok())).collect();
        cbs.extend(extra_callbacks);
        let callback_text = cbs.iter().map(|a| label(*a)).collect::<Vec<_>>().join("; ");
        let mut preserves: Vec<String> = saved.into_iter().collect();
        preserves.extend(stack);
        let preserves = if preserves.is_empty() {
            if kind == "data" { "data pointer".to_owned() } else { "no explicit saves found; inspect entry".to_owned() }
        } else {
            preserves.join("; ")
        };
        let vals = [
            format!("0x{instruction:08X}"),
            kind.to_owned(),
            containing,
            info_get("name", "unnamed"),
            clause(&info_get("comment", "")),
            path,
            if phases.is_empty() { "not established".to_owned() } else { phases.join(", ") },
            entry,
            preserves,
            callback_text,
            info_get("trust", "unknown"),
            module,
            source,
        ];
        rows.push(FIELDS.iter().map(|f| (*f).to_owned()).zip(vals).collect());
    }
    rows.sort_by(|a, b| {
        let k = |r: &Row| (i128::from_str_radix(&r["hook_address"][2..], 16).unwrap_or(0), r["entry"].clone(), r["source"].clone());
        k(a).cmp(&k(b))
    });
    Ok(rows)
}

/// `summary(rows)`.
#[must_use]
pub fn summary(rows: &[Row]) -> String {
    let named = rows.iter().filter(|r| r["stock_name"] != "unnamed").count();
    let paths = rows.iter().filter(|r| !r["stock_path"].is_empty()).count();
    let mut todo: BTreeMap<String, usize> = BTreeMap::new();
    for r in rows.iter().filter(|r| r["stock_name"] == "unnamed") {
        let k = if r["stock_function"].is_empty() { "containment unknown".to_owned() } else { r["stock_function"].clone() };
        *todo.entry(k).or_default() += 1;
    }
    let mut t: Vec<(String, usize)> = todo.into_iter().collect();
    t.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    let n = rows.len();
    let mut lines = vec![
        format!("Hooks: {n}; containing function named {named} / unnamed {}; path found {paths} / not found {}.", n - named, n - paths),
        "Unnamed containing functions (hooks descending):".to_owned(),
    ];
    lines.extend(t.into_iter().map(|(a, c)| format!("- {a}: {c}")));
    lines.join("\n")
}
