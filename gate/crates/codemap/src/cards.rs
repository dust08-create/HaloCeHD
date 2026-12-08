//! Module cards (tools/ctx/views/cards.py): docs/codemap/cards/<module>.md, the small Markdown rendering of the
//! same facts as the map, under 6000 characters, with an optional routine contract.

use std::collections::BTreeMap;

use crate::index::re;
use crate::model::{Rec, Records, Views};
use crate::py;
use crate::shape::{Brief, Shape};
use crate::units::{prose, size};

fn compact(t: &str) -> String {
    py::strip(&re!(r"\s+").replace_all(t, " ")).replace('|', "/")
}

fn loc(file: Option<&str>, line: usize) -> String {
    format!("{}:{line}", file.unwrap_or("None"))
}

fn rloc(r: &Rec) -> String {
    loc(r.file.as_deref(), r.line)
}

fn p(t: &str) -> Result<String, String> {
    prose(t, true)
}

/// `markdown_card(data, module, routine)`.
///
/// # Errors
/// An unknown module or routine, or a missing record.
pub fn card(recs: &Records, views: &Views, shape: &Shape, module: &str, routine: Option<&str>) -> Result<String, String> {
    card_budget(recs, views, shape, module, routine, 2200, 1300)
}

fn get<'a>(recs: &'a Records, k: &str) -> Result<&'a Rec, String> {
    recs.get(k).ok_or_else(|| format!("'{k}'"))
}

fn card_budget(recs: &Records, views: &Views, shape: &Shape, module: &str, routine: Option<&str>, budget: usize, hook_budget: usize) -> Result<String, String> {
    let m: &Brief = &shape.modules.iter().find(|(k, _)| k == module).ok_or_else(|| format!("'{module}'"))?.1;
    let base = "../../..";
    let refl = |path: &str, label: &str| format!("[{label}]({base}/{path})");
    let mut lines: Vec<String> = vec![
        format!("# {module}"),
        String::new(),
        p(&m.purpose)?,
        String::new(),
        format!("State: {}. {}.", p(&m.state)?, m.verification),
        format!("Release cave: {} (includes alignment).", m.release_bytes.map_or_else(|| "n/a".to_owned(), size)),
        String::new(),
        "## Routines".into(),
        String::new(),
    ];
    let mut used = 0usize;
    for r in &m.routines {
        let rec = get(recs, &r.id)?;
        let t = format!("- `{}` — {} ({})", rec.title, p(&r.clause)?, rloc(rec));
        used += py::len(&t);
        lines.push(t);
    }
    let mut remaining = 0usize;
    for k in &m.helpers {
        let r = get(recs, k)?;
        let c = r.owner_text.split(". ").next().unwrap_or("").split(';').next().unwrap_or("").trim_end_matches('.');
        let t = format!("- `{}` — {} ({})", r.title, p(c)?, rloc(r));
        if used + py::len(&t) > budget {
            remaining += 1;
            continue;
        }
        used += py::len(&t);
        lines.push(t);
    }
    if remaining > 0 {
        lines.push(format!("- {remaining} more supporting routines; request `--card {module} --routine NAME` for a contract."));
    }
    lines.extend(
        ["", "## Hooks", "", "| Stock site / function | Our entry | Stock work at this boundary |", "|---|---|---|"].map(String::from),
    );
    let mut hooks = Vec::new();
    for h in &m.stock_paths {
        let g = |k: &str| h.get(k).map_or("", String::as_str);
        let sf = if g("stock_function").is_empty() { "?" } else { g("stock_function") };
        hooks.push(format!("| {} / {sf} {} | `{}` | {} |", g("hook_address"), g("stock_name"), g("entry"), p(&compact(g("description")))?));
    }
    if hooks.is_empty() {
        hooks.push("| none in patch table | — | — |".into());
    }
    let mut sections: Vec<(Vec<String>, usize, String)> =
        vec![(hooks, hook_budget, refl("docs/codemap/hooks.tsv", "All hook facts, saves, paths and callbacks"))];
    let mut calls = Vec::new();
    for (label, outward) in [("Calls", true), ("Called by", false)] {
        let mut counts: BTreeMap<String, usize> = BTreeMap::new();
        for e in views.edges.iter().filter(|e| e.kind == "call") {
            let (mine, other) = if outward { (&e.source, &e.target) } else { (&e.target, &e.source) };
            if recs.module(mine) == Some(module) && recs.module(other) != Some(module) {
                *counts.entry(recs.module(other).map_or_else(|| "None".to_owned(), str::to_owned)).or_default() += 1;
            }
        }
        let list = counts.iter().map(|(k, n)| format!("{k} ({n})")).collect::<Vec<_>>().join(", ");
        calls.push(format!("{label}: {}.", if list.is_empty() { "no observed cross-module calls".to_owned() } else { list }));
    }
    sections.push(([vec![String::new(), "## Neighbours".into(), String::new()], calls].concat(), 600, String::new()));
    let mut buffers: Vec<&crate::model::MemRow> = views.memory.iter().filter(|r| m.buffers.contains(&r.id)).collect();
    let mut rows: Vec<String> =
        m.state_buffers.iter().map(|r| format!("- `{}`: {}; static in the cave ({}:{})", r.name, size(r.bytes), r.file, r.line)).collect();
    buffers.sort_by(|a, b| (a.bytes.is_none(), -a.bytes.unwrap_or(0), &a.name).cmp(&(b.bytes.is_none(), -b.bytes.unwrap_or(0), &b.name)));
    for r in buffers {
        let sz = r.bytes.map_or_else(|| "size unknown".to_owned(), size);
        rows.push(format!("- `{}`: {sz}; {}{}", r.name, r.lifetime, if r.excluded { "; excluded from totals" } else { "" }));
    }
    if rows.is_empty() {
        rows.push("No indexed buffers.".into());
    }
    sections.push((
        [vec![String::new(), "## Buffers and lifetime".into(), String::new()], rows].concat(),
        950,
        refl("docs/codemap/RESOURCES.md", "Full resource inventory"),
    ));
    let mut knobs: Vec<String> = m.knobs.iter().map(|k| format!("- `{}={}` ({}:{})", k.name, compact(&k.value), k.file, k.line)).collect();
    if knobs.is_empty() {
        knobs.push("No explicit knobs derived.".into());
    }
    let doc = format!("docs/modules/{module}.md");
    sections.push((
        [vec![String::new(), "## Knobs (source defaults)".into(), String::new()], knobs].concat(),
        650,
        refl(&doc, "Module controls and context"),
    ));
    let mut rules = vec![String::new(), "## Rules and check status".into(), String::new()];
    for r in &m.rules {
        rules.push(format!("- {}", p(&compact(r))?));
    }
    sections.push((rules, 850, refl(&doc, "All module rules")));
    let mut flags = vec![String::new(), "## Mechanical flags".into(), String::new()];
    for f in &m.flags {
        flags.push(format!("- {}", p(f)?));
    }
    if m.flags.is_empty() {
        flags.push("None at the recorded thresholds.".into());
    }
    sections.push((flags, 450, String::new()));
    let mut pipeline = Vec::new();
    for fig in m.figures.get("figures").arr() {
        if fig.get("kind").str() != "pipeline" {
            continue;
        }
        pipeline.extend(fig.get("nodes").arr().iter().map(|n| format!("  {}", compact(n.get("label").str()))));
    }
    if pipeline.is_empty() {
        pipeline.push("  Shared helpers; no independent pipeline.".into());
    }
    let tech = [vec![String::new(), "## Technique".into(), String::new(), "```text".into()], pipeline, vec!["```".into()]].concat();
    sections.push((tech, 850, refl(&format!("docs/codemap/figures/{module}.json"), "Full technique figure")));
    for (rows, budget, overflow) in sections {
        let mut selected: Vec<String> = Vec::new();
        let mut used = 0usize;
        for line in rows {
            if used + py::len(&line) + 1 > budget && !overflow.is_empty() {
                selected.push(format!("More: {overflow}."));
                break;
            }
            used += py::len(&line) + 1;
            selected.push(line);
        }
        if selected.iter().any(|l| l == "```text") && selected.last().is_some_and(|l| l != "```") {
            let at = selected.len() - 1;
            selected.insert(at, "```".into());
        }
        lines.extend(selected);
    }
    lines.extend([String::new(), "Facts are conservative static candidates; unknown means unresolved.".into()]);
    if let Some(name) = routine {
        let matches: Vec<&Rec> =
            recs.list.iter().filter(|r| r.kind == "function" && r.module.as_deref() == Some(module) && r.title == name).collect();
        if matches.is_empty() {
            return Err(format!("routine not found in {module}: {name}"));
        }
        for r in matches {
            let callers: Vec<String> =
                r.callers.iter().map(|k| get(recs, k).map(|c| format!("{} ({})", c.title, rloc(c)))).collect::<Result<_, _>>()?;
            let callees: Vec<String> = r
                .callees
                .iter()
                .map(|k| get(recs, k).map(|c| format!("{} ({})", c.title, if c.file.is_some() { rloc(c) } else { "stock ledger".into() })))
                .collect::<Result<_, _>>()?;
            let none = |v: Vec<String>| if v.is_empty() { "none observed".to_owned() } else { v.join(", ") };
            lines.extend([
                String::new(),
                format!("## Contract: {name} ({})", rloc(r)),
                String::new(),
                p(&r.agent_text)?,
                format!("- Guard: `{}`", r.guard),
                format!("- Callers: {}", none(callers)),
                format!("- Callees: {}", none(callees)),
            ]);
        }
    }
    let result = lines.join("\n") + "\n";
    let n = py::len(&result);
    if routine.is_none() && n >= 6000 {
        // trim the helper list first, then the hook table (its overflow points at hooks.tsv); a card still over is reported by --check
        if budget > 0 {
            return card_budget(recs, views, shape, module, None, budget.saturating_sub(n - 5900), hook_budget);
        }
        if hook_budget > 0 {
            return card_budget(recs, views, shape, module, None, 0, hook_budget.saturating_sub(n - 5900));
        }
    }
    Ok(result)
}
