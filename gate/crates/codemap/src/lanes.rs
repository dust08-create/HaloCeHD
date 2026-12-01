//! Name lists of the map as data (#193, #205): which functions sit in a named lane of the chart view
//! (docs/codemap/lanes.tsv: `crash`, the exception, boot-guard, watchdog and GPU-fault callbacks; `mode`, the setup entry
//! that runs on a resolution change), which functions root a memory lifetime (docs/codemap/lifetimes.tsv: allocated at
//! boot, per mode change, per map, per frame) and which names anchor a hook phase through memory.md
//! (docs/codemap/phase_anchors.tsv). They used to be name lists inside the generator; as data they are renamed by
//! `gate codemap --rename` like every other mention of a symbol, and `--check` rejects a name that no longer exists
//! (a silent drop before) and a missing file (empty lanes, an empty crash chart and a mode folded into boot before).
//!
//! Format: a header `<key><TAB>symbol`, then one row per member.

use std::path::Path;

use crate::descr::Items;
use crate::index::Index;
use crate::py;

pub const FILE: &str = "docs/codemap/lanes.tsv";
pub const LIFETIMES: &str = "docs/codemap/lifetimes.tsv";
pub const ANCHORS: &str = "docs/codemap/phase_anchors.tsv";

/// Every `(key, symbol)` row of `file`, in file order; `key` is the header's first column. A missing file reads as
/// empty (the generators stay usable on a fixture tree); `--check` reports it.
///
/// # Errors
/// An unreadable file, a wrong header or a row that is not two fields.
fn read_file(root: &Path, file: &str, key: &str) -> Result<Vec<(String, String)>, String> {
    let p = root.join(file);
    if !p.is_file() {
        return Ok(Vec::new());
    }
    let text = py::read_text(&p)?;
    let mut lines = text.lines();
    if lines.next().map(str::trim_end) != Some(&format!("{key}\tsymbol")) {
        return Err(format!("{file} header must be {key}<TAB>symbol"));
    }
    let mut rows = Vec::new();
    for (i, l) in lines.enumerate() {
        if l.trim().is_empty() {
            continue;
        }
        match l.split('\t').collect::<Vec<_>>().as_slice() {
            [k, symbol] if !k.is_empty() && !symbol.is_empty() => rows.push(((*k).to_owned(), (*symbol).to_owned())),
            _ => return Err(format!("{file}:{}: expected {key}<TAB>symbol", i + 2)),
        }
    }
    Ok(rows)
}

/// Every `(lane, symbol)` row, in file order.
///
/// # Errors
/// As [`read_file`].
pub fn read(root: &Path) -> Result<Vec<(String, String)>, String> {
    read_file(root, FILE, "lane")
}

/// The symbols of one lane.
///
/// # Errors
/// As [`read`].
pub fn symbols(root: &Path, lane: &str) -> Result<Vec<String>, String> {
    Ok(read(root)?.into_iter().filter(|(l, _)| l == lane).map(|(_, s)| s).collect())
}

/// Every `(lifetime, function)` row of lifetimes.tsv: the functions whose callees' allocations get that lifetime.
///
/// # Errors
/// As [`read_file`].
pub fn lifetimes(root: &Path) -> Result<Vec<(String, String)>, String> {
    read_file(root, LIFETIMES, "lifetime")
}

/// Every `(phase, symbol)` row of phase_anchors.tsv: a symbol that runs in `phase` when memory.md names it.
///
/// # Errors
/// As [`read_file`].
pub fn anchors(root: &Path) -> Result<Vec<(String, String)>, String> {
    read_file(root, ANCHORS, "phase")
}

/// `--check` findings: a missing file, a lane or lifetime symbol that is not a function of the tree, an anchor that
/// names no symbol (renamed or removed without `--rename`).
#[must_use]
pub fn errors(root: &Path, items: &Items, ix: &Index) -> Vec<String> {
    let mut out = Vec::new();
    for (file, what) in [(FILE, "the crash chart would be empty and the mode lane folded into boot"), (LIFETIMES, "no allocation would get a lifetime"), (ANCHORS, "no hook phase would be anchored through memory.md")] {
        if !root.join(file).is_file() {
            out.push(format!("{file} is missing: {what}"));
        }
    }
    let is_fn = |s: &str| items.list.iter().any(|i| i.kind == "function" && i.name == s);
    for (file, rows, strict) in [(FILE, read(root), true), (LIFETIMES, lifetimes(root), true), (ANCHORS, anchors(root), false)] {
        match rows {
            Err(e) => out.push(e),
            Ok(rows) => out.extend(
                rows.into_iter()
                    .filter(|(_, s)| if strict { !is_fn(s) } else { !ix.by_name.contains_key(s.as_str()) })
                    .map(|(l, s)| format!("{file}: '{l}' names '{s}', which is not a {} of the tree (renamed? run: gate codemap --rename {s}=NEW)", if strict { "function" } else { "symbol" })),
            ),
        }
    }
    out
}
