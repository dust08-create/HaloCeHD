//! `re lint` (was `tools/re/re.py lint` over `tools/re/knowledge.py lint_names`): the git-authored RE ledger
//! `re/names.tsv` is valid (8-hex-digit addresses, trust and evidence on every row, a kind, no duplicate address or
//! name, q_ names provisional) and names every absolute stock symbol of `src/stock/stock.h`. No export needed.

use std::collections::{BTreeSet, HashMap};
use std::path::Path;

use crate::util::re;

pub const NAMES: &str = "re/names.tsv";
pub const STOCK: &str = "src/stock/stock.h";
const TRUST: [&str; 3] = ["hw-verified", "reviewed", "provisional"];
const KINDS: [&str; 4] = ["func", "data", "label", "unknown"];
const LEGACY: [&str; 4] = ["addr", "name", "signature", "comment"];

/// `unescape`: `\\`, `\t`, `\n`, `\r`.
#[must_use]
pub fn unescape(v: &str) -> String {
    let mut out = String::new();
    let mut it = v.chars().peekable();
    while let Some(c) = it.next() {
        if c == '\\'
            && let Some(&n) = it.peek()
            && matches!(n, '\\' | 't' | 'n' | 'r')
        {
            it.next();
            out.push(match n {
                't' => '\t',
                'n' => '\n',
                'r' => '\r',
                _ => '\\',
            });
        } else {
            out.push(c);
        }
    }
    out
}

/// `escape` (the message text `compact` of re.py).
#[must_use]
pub fn escape(v: &str) -> String {
    v.replace('\\', "\\\\").replace('\t', "\\t").replace('\r', "\\r").replace('\n', "\\n")
}

type Row = HashMap<String, String>;

/// `read_tsv(path, legacy_header)`: backslash-escaped TSV with a `#addr ...` or plain header line (or the legacy one).
fn read_tsv(path: &Path, text: &str) -> Result<Vec<Row>, String> {
    let mut header: Option<Vec<String>> = None;
    let mut rows = Vec::new();
    let p = path.display();
    for (i, line) in codemap::py::splitlines(text).into_iter().enumerate() {
        let number = i + 1;
        if codemap::py::strip(line).is_empty() {
            continue;
        }
        if let Some(rest) = line.strip_prefix('#') {
            let cells: Vec<&str> = codemap::py::strip(rest).split('\t').collect();
            if cells[0] == "addr" && cells.len() > 1 {
                header = Some(
                    cells
                        .iter()
                        .map(|v| {
                            if v.starts_with("kind(") {
                                "kind".to_owned()
                            } else if v.starts_with("confidence(") {
                                "confidence".to_owned()
                            } else if *v == "note/evidence" {
                                "note".to_owned()
                            } else {
                                (*v).to_owned()
                            }
                        })
                        .collect(),
                );
            }
            continue;
        }
        let cells: Vec<String> = line.split('\t').map(unescape).collect();
        if header.is_none() && ["addr", "index", "entry", "from_func"].contains(&cells[0].as_str()) {
            header = Some(cells);
            continue;
        }
        let h = header.get_or_insert_with(|| LEGACY.iter().map(|s| (*s).to_owned()).collect());
        if cells.len() > h.len() {
            return Err(format!("{p}:{number}: too many fields"));
        }
        if h.iter().any(|x| x == "trust") && cells.len() != h.len() {
            return Err(format!("{p}:{number}: missing provenance fields"));
        }
        rows.push(h.iter().cloned().zip(cells).collect());
    }
    Ok(rows)
}

fn hex(s: &str) -> Result<u64, String> {
    let t = codemap::py::strip(s).replace('_', "");
    let t = t.strip_prefix("0x").or_else(|| t.strip_prefix("0X")).unwrap_or(&t);
    u64::from_str_radix(t, 16).map_err(|_| format!("invalid literal for int() with base 16: '{s}'"))
}

/// `provenance(row, fallback)`: the trust and evidence a row resolves to.
fn provenance(row: &Row, fallback: &str) -> Result<(String, String), String> {
    let q = row.get("name").is_some_and(|n| n.starts_with("q_"));
    let trust = row.get("trust").cloned().unwrap_or_else(|| if q { "provisional" } else { "reviewed" }.to_owned());
    let evidence =
        row.get("evidence").cloned().unwrap_or_else(|| if q { "librarian q_: legacy suggestion".to_owned() } else { fallback.to_owned() });
    if !TRUST.contains(&trust.as_str()) || codemap::py::strip(&evidence).is_empty() {
        return Err("invalid trust or empty evidence".into());
    }
    if q && trust != "provisional" {
        return Err("q_ names must remain provisional (rename after review)".into());
    }
    Ok((trust, evidence))
}

/// (address, name, line, evidence) of every absolute stock VA `#define STK_x 0x...` in [0x10000, 0x3b5000).
fn stock_symbols(text: &str) -> Vec<(u64, String, usize)> {
    let r = re!(r"^\s*#define\s+(STK_\w+)\s+(0x[0-9a-fA-F]+)[uUlL]*\b");
    let mut out = Vec::new();
    for (i, line) in codemap::py::splitlines(text).into_iter().enumerate() {
        if let Some(c) = r.captures(line)
            && let Ok(a) = hex(&c[2])
            && (0x10000..0x003b_5000).contains(&a)
        {
            out.push((a, c[1].to_owned(), i + 1));
        }
    }
    out
}

/// `lint_names(names, stock_header)`: (row count, stock symbol count), or the first problem.
///
/// # Errors
/// The first invalid row or a stock symbol missing from the ledger, in `knowledge.py`'s words.
pub fn lint(names: &Path, stock: &Path) -> Result<(usize, usize), String> {
    let read = |p: &Path| codemap::py::read_text(p);
    let text = read(names)?;
    let rows = read_tsv(names, &text)?;
    let addr8 = re!(r"^(?:0x)?[0-9a-fA-F]{8}$");
    let get = |r: &Row, k: &str| r.get(k).cloned().unwrap_or_default();
    for row in &rows {
        let a = get(row, "addr");
        if !addr8.is_match(&a) {
            return Err(format!("address must have 8 hex digits: {a}"));
        }
        if !row.get("trust").is_some_and(|t| TRUST.contains(&t.as_str())) || codemap::py::strip(&get(row, "evidence")).is_empty() {
            return Err("invalid trust or empty evidence".into());
        }
        if !row.get("kind").is_some_and(|k| KINDS.contains(&k.as_str())) {
            return Err(format!("invalid or missing kind: {}", get(row, "kind")));
        }
    }
    // read_names
    let mut seen = BTreeSet::new();
    let mut by_name: HashMap<String, u64> = HashMap::new();
    let fname = names.file_name().map_or_else(String::new, |n| n.to_string_lossy().into_owned());
    let mut addresses = BTreeSet::new();
    for row in &rows {
        let a = hex(&get(row, "addr"))?;
        if seen.contains(&a) || codemap::py::strip(&get(row, "name")).is_empty() {
            return Err(format!("duplicate address or empty name: {}", get(row, "addr")));
        }
        seen.insert(a);
        let name = get(row, "name");
        if let Some(&other) = by_name.get(&name).filter(|&&o| o != a) {
            return Err(format!("name {name} used at two addresses: {other:08x}, {a:08x}"));
        }
        by_name.insert(name, a);
        provenance(row, &format!("{fname}: legacy row"))?;
        let kind = row.get("kind").cloned().unwrap_or_else(|| if get(row, "signature").is_empty() { "unknown" } else { "func" }.to_owned());
        if !KINDS.contains(&kind.as_str()) {
            return Err(format!("invalid kind: {kind}"));
        }
        addresses.insert(a);
    }
    let symbols = stock_symbols(&read(stock)?);
    let missing: Vec<String> =
        symbols.iter().filter(|s| !addresses.contains(&s.0)).map(|(a, n, l)| format!("{n}=0x{a:08x} (line {l})")).collect();
    if !missing.is_empty() {
        return Err(format!("stock symbols missing from ledger: {}", missing.join(", ")));
    }
    Ok((rows.len(), symbols.len()))
}

/// `gate check relint`: (ok, the stdout line or the `re: ...` error line).
#[must_use]
pub fn check(root: &Path) -> (bool, String) {
    match lint(&root.join(NAMES), &root.join(STOCK)) {
        Ok((n, s)) => (true, format!("RE names OK: {n} rows; {s} named stock symbols covered")),
        Err(e) => (false, format!("re: {}", escape(&e))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HEADER: &str = "addr\tname\tsignature\tcomment\ttrust\tevidence\tkind\n";
    const ROW: [&str; 7] =
        ["0x00185100", "canonical_draw", "", "alias: old_draw\\nkeep this fact", "reviewed", "synthetic header fixture", "func"];

    struct Tmp(std::path::PathBuf);
    impl Drop for Tmp {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    fn lint_rows(tag: &str, rows: &[Vec<&str>]) -> Result<(usize, usize), String> {
        let d = Tmp(std::env::temp_dir().join(format!("gate-relint-{tag}-{}", std::process::id())));
        std::fs::create_dir_all(&d.0).unwrap();
        let text: String = HEADER.to_owned() + &rows.iter().map(|r| r.join("\t") + "\n").collect::<String>();
        std::fs::write(d.0.join("names.tsv"), text).unwrap();
        std::fs::write(
            d.0.join("stock.h"),
            "#define STK_DRAW 0x185100u /* named function */\n#define STK_OFFSET 0x040Cu /* member offset */\n",
        )
        .unwrap();
        lint(&d.0.join("names.tsv"), &d.0.join("stock.h"))
    }

    fn with(k: usize, v: &'static str) -> Vec<&'static str> {
        let mut r = ROW.to_vec();
        r[k] = v;
        r
    }

    #[test]
    fn a_valid_escaped_row_covers_the_stock_symbol_without_an_export() {
        assert_eq!(lint_rows("ok", &[ROW.to_vec()]), Ok((1, 1)));
        assert_eq!(unescape(ROW[3]), "alias: old_draw\nkeep this fact");
    }

    #[test]
    fn each_invalid_inventory_is_rejected() {
        let cases: Vec<(Vec<Vec<&str>>, &str)> = vec![
            (vec![ROW.to_vec(), with(1, "different_name")], "duplicate address"),
            (vec![ROW.to_vec(), with(0, "0x00185200")], "used at two addresses"),
            (vec![with(4, "trusted")], "invalid trust"),
            (vec![with(5, "   ")], "empty evidence"),
            (vec![with(0, "0x185100")], "8 hex digits"),
            (vec![with(0, "0x000185100")], "8 hex digits"),
            (vec![with(0, "0x0018510g")], "8 hex digits"),
            (vec![with(0, "185100")], "8 hex digits"),
            (vec![with(6, "code")], "kind"),
            (vec![with(6, "")], "kind"),
            (vec![with(1, "q_guess")], "q_ names must remain provisional"),
            (vec![ROW[..6].to_vec()], "missing provenance fields"),
            (vec![], "STK_DRAW=0x00185100"),
        ];
        for (i, (rows, want)) in cases.iter().enumerate() {
            let e = lint_rows(&format!("bad{i}"), rows).unwrap_err();
            assert!(e.contains(want), "case {i}: {e}");
        }
    }

    #[test]
    fn the_checked_in_ledger_covers_every_stock_symbol() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
        let (ok, line) = check(&root);
        assert!(ok, "{line}");
        assert!(line.ends_with("28 named stock symbols covered"), "{line}");
    }
}
