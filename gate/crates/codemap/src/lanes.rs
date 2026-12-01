//! docs/codemap/lanes.tsv (#193): which functions sit in a named lane of the map's chart view (`crash`: the
//! exception, boot-guard, watchdog and GPU-fault callbacks; `mode`: the setup entry that runs on a resolution change).
//! The lanes used to be name lists inside the generator; as data they are renamed by `gate codemap --rename` like
//! every other mention of a symbol, and `--check` rejects a lane symbol that no longer exists (a silent drop before).
//!
//! Format: a header `lane<TAB>symbol`, then one row per member. A tree without the file has empty lanes.

use std::path::Path;

use crate::descr::Items;
use crate::py;

pub const FILE: &str = "docs/codemap/lanes.tsv";

/// Every `(lane, symbol)` row, in file order.
///
/// # Errors
/// An unreadable file, a wrong header or a row that is not two fields.
pub fn read(root: &Path) -> Result<Vec<(String, String)>, String> {
    let p = root.join(FILE);
    if !p.is_file() {
        return Ok(Vec::new());
    }
    let text = py::read_text(&p)?;
    let mut lines = text.lines();
    if lines.next().map(str::trim_end) != Some("lane\tsymbol") {
        return Err(format!("{FILE} header must be lane<TAB>symbol"));
    }
    let mut rows = Vec::new();
    for (i, l) in lines.enumerate() {
        if l.trim().is_empty() {
            continue;
        }
        match l.split('\t').collect::<Vec<_>>().as_slice() {
            [lane, symbol] if !lane.is_empty() && !symbol.is_empty() => rows.push(((*lane).to_owned(), (*symbol).to_owned())),
            _ => return Err(format!("{FILE}:{}: expected lane<TAB>symbol", i + 2)),
        }
    }
    Ok(rows)
}

/// The symbols of one lane.
///
/// # Errors
/// As [`read`].
pub fn symbols(root: &Path, lane: &str) -> Result<Vec<String>, String> {
    Ok(read(root)?.into_iter().filter(|(l, _)| l == lane).map(|(_, s)| s).collect())
}

/// `--check` findings: a lane symbol that is not a function of the tree (renamed or removed without `--rename`).
#[must_use]
pub fn errors(root: &Path, items: &Items) -> Vec<String> {
    match read(root) {
        Err(e) => vec![e],
        Ok(rows) => rows
            .into_iter()
            .filter(|(_, s)| !items.list.iter().any(|i| i.kind == "function" && i.name == *s))
            .map(|(l, s)| format!("{FILE}: lane '{l}' names '{s}', which is not a function of the tree (renamed? run: gate codemap --rename {s}=NEW)"))
            .collect(),
    }
}
