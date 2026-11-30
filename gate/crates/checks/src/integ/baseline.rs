//! Baseline files of the integration checks (#84): `tests/integ_<check>_baseline.txt`, `#` comment lines, then one
//! line per grandfathered finding. Two forms: sets, `key<TAB>reason`, and counts, `key<TAB>N` (N > 0). The rules keep a
//! baseline shrinking only:
//!
//! - a finding with no line (a new key) FAILs; a line with no finding (a stale key) FAILs: delete it;
//! - a line (key) that the merge-base copy of the file (`git show MB:path`) does not have FAILs;
//! - a count above its baseline FAILs; a count below it FAILs too (lower the line); a baseline count above the
//!   merge-base count FAILs.
//!
//! When the file does not exist at the merge base the baseline is being created by this change: its lines are not
//! measured against a copy that is not there (every other rule still applies). `write_set` / `write_counts` produce
//! the file for `--write-baseline`: a first write, or a rewrite that only drops keys or lowers counts.

use std::collections::BTreeMap;
use std::fmt::Write as _;

/// The baseline file of a check, relative to the repository root.
#[must_use]
pub fn path(check: &str) -> String {
    format!("tests/integ_{check}_baseline.txt")
}

/// The data lines of a file with their value text: blank and `#` lines skipped, a key listed twice or a line with no
/// TAB is an error.
fn rows(text: &str) -> Result<BTreeMap<String, String>, String> {
    let mut out = BTreeMap::new();
    for (i, line) in text.lines().enumerate() {
        let line = line.trim_end();
        if line.trim().is_empty() || line.starts_with('#') {
            continue;
        }
        let Some((k, v)) = line.split_once('\t') else {
            return Err(format!("line {}: expected key<TAB>value", i + 1));
        };
        if k.is_empty() || v.trim().is_empty() {
            return Err(format!("line {}: empty key or value", i + 1));
        }
        if out.insert(k.to_owned(), v.trim().to_owned()).is_some() {
            return Err(format!("line {}: key {k} listed twice", i + 1));
        }
    }
    Ok(out)
}

/// A set baseline: key to reason.
///
/// # Errors
/// A malformed line.
pub fn parse_set(text: &str) -> Result<BTreeMap<String, String>, String> {
    rows(text)
}

/// A count baseline: key to N.
///
/// # Errors
/// A malformed line, or a count that is not a positive integer (a zero count is a stale line: delete it).
pub fn parse_counts(text: &str) -> Result<BTreeMap<String, u64>, String> {
    rows(text)?
        .into_iter()
        .map(|(k, v)| match v.parse::<u64>() {
            Ok(n) if n > 0 => Ok((k, n)),
            _ => Err(format!("{k}: count {v:?} is not a positive integer")),
        })
        .collect()
}

/// The FAIL lines of a set check: `current` is key to reason (what the check found now), `baseline` and `merge_base`
/// the texts of the file at head and at the merge base (None: no such file).
#[must_use]
pub fn check_set(file: &str, current: &BTreeMap<String, String>, baseline: Option<&str>, merge_base: Option<&str>) -> Vec<String> {
    let base = match parse_set(baseline.unwrap_or("")) {
        Ok(b) => b,
        Err(e) => return vec![format!("{file}: {e}")],
    };
    let mut fails = Vec::new();
    for (k, why) in current {
        if !base.contains_key(k) {
            fails.push(format!("{file}: new key {k} ({why}): fix it, do not baseline it"));
        }
    }
    for k in base.keys().filter(|k| !current.contains_key(*k)) {
        fails.push(format!("{file}: stale key {k}: delete the line"));
    }
    if let Some(mb) = merge_base {
        match parse_set(mb) {
            Ok(old) => {
                for k in base.keys().filter(|k| !old.contains_key(*k)) {
                    fails.push(format!("{file}: line added vs the merge base: {k} (a baseline only shrinks)"));
                }
            }
            Err(e) => fails.push(format!("{file} at the merge base: {e}")),
        }
    }
    fails
}

/// The FAIL lines of a count check: `current` is key to count (only keys with a count above zero).
#[must_use]
pub fn check_counts(file: &str, current: &BTreeMap<String, u64>, baseline: Option<&str>, merge_base: Option<&str>) -> Vec<String> {
    let base = match parse_counts(baseline.unwrap_or("")) {
        Ok(b) => b,
        Err(e) => return vec![format!("{file}: {e}")],
    };
    let mut fails = Vec::new();
    for (k, &n) in current.iter().filter(|(_, n)| **n > 0) {
        match base.get(k) {
            None => fails.push(format!("{file}: new key {k} (count {n}): fix it, do not baseline it")),
            Some(&b) if n > b => fails.push(format!("{file}: {k} grew to {n}, baseline {b}")),
            Some(&b) if n < b => fails.push(format!("{file}: {k} is down to {n}, baseline {b}: lower the line")),
            Some(_) => {}
        }
    }
    for k in base.keys().filter(|k| current.get(*k).is_none_or(|n| *n == 0)) {
        fails.push(format!("{file}: stale key {k}: delete the line"));
    }
    if let Some(mb) = merge_base {
        match parse_counts(mb) {
            Ok(old) => {
                for (k, &b) in &base {
                    let was = old.get(k).copied().unwrap_or(0);
                    if b > was {
                        fails.push(format!("{file}: baseline {k} is {b}, the merge base has {was} (a baseline only shrinks)"));
                    }
                }
            }
            Err(e) => fails.push(format!("{file} at the merge base: {e}")),
        }
    }
    fails
}

/// The number of data lines (not blank, not #) of a baseline text.
#[must_use]
pub fn data_lines(text: &str) -> usize {
    text.lines().filter(|l| !l.trim().is_empty() && !l.starts_with('#')).count()
}

/// The comment lines of an existing file, else `header` (one `#` line per line of it).
fn comments(existing: Option<&str>, header: &str) -> String {
    let (lines, prefix) = existing.map_or((header, "# "), |t| (t, ""));
    let mut out = String::new();
    for l in lines.lines().filter(|l| existing.is_none() || l.starts_with('#')) {
        let _ = writeln!(out, "{prefix}{l}");
    }
    out
}

/// The text `--write-baseline` writes for a set check. `existing` is the file now (None: none); with a file, every
/// key of `current` must already be in it (the new baseline is a subset), and kept keys keep their reason.
///
/// # Errors
/// The file does not parse, or `current` has a key the file lacks (refused: the baseline does not grow).
pub fn write_set(existing: Option<&str>, header: &str, current: &BTreeMap<String, String>) -> Result<String, String> {
    let old = existing.map(parse_set).transpose()?;
    let mut out = comments(existing, header);
    if let Some(old) = &old {
        let extra: Vec<&str> = current.keys().filter(|k| !old.contains_key(*k)).map(String::as_str).collect();
        if !extra.is_empty() {
            return Err(format!("refused: the new baseline is not a subset of the existing one, extra key(s): {}", extra.join(", ")));
        }
    }
    for (k, why) in current {
        let why = old.as_ref().and_then(|o| o.get(k)).unwrap_or(why);
        let _ = writeln!(out, "{k}\t{why}");
    }
    Ok(out)
}

/// The text `--write-baseline` writes for a count check (same rule: a first write, or keys dropped and counts lowered).
///
/// # Errors
/// The file does not parse, or `current` has a key the file lacks or a count above the file's.
pub fn write_counts(existing: Option<&str>, header: &str, current: &BTreeMap<String, u64>) -> Result<String, String> {
    let old = existing.map(parse_counts).transpose()?;
    let mut out = comments(existing, header);
    if let Some(old) = &old {
        let bad: Vec<String> = current
            .iter()
            .filter(|(k, n)| **n > old.get(*k).copied().unwrap_or(0))
            .map(|(k, n)| format!("{k} ({n} > {})", old.get(k).copied().unwrap_or(0)))
            .collect();
        if !bad.is_empty() {
            return Err(format!("refused: the new baseline is not a subset of the existing one, grown: {}", bad.join(", ")));
        }
    }
    for (k, n) in current.iter().filter(|(_, n)| **n > 0) {
        let _ = writeln!(out, "{k}\t{n}");
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn set(items: &[(&str, &str)]) -> BTreeMap<String, String> {
        items.iter().map(|(k, v)| ((*k).to_owned(), (*v).to_owned())).collect()
    }
    fn counts(items: &[(&str, u64)]) -> BTreeMap<String, u64> {
        items.iter().map(|(k, v)| ((*k).to_owned(), *v)).collect()
    }
    const F: &str = "tests/integ_x_baseline.txt";

    #[test]
    fn clean_set_passes_and_comments_are_ignored() {
        let b = "# header\n\na\told debt\nb\tother\n";
        assert_eq!(check_set(F, &set(&[("a", "x"), ("b", "y")]), Some(b), Some(b)), Vec::<String>::new());
    }

    #[test]
    fn new_key_fails() {
        let f = check_set(F, &set(&[("a", "x"), ("n", "fresh")]), Some("a\told\n"), Some("a\told\n"));
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("new key n"), "{f:?}");
        // no baseline file at all: every finding is new
        assert!(check_set(F, &set(&[("n", "fresh")]), None, None)[0].contains("new key n"));
    }

    #[test]
    fn stale_key_fails() {
        let f = check_set(F, &set(&[("a", "x")]), Some("a\told\nb\tgone\n"), Some("a\told\nb\tgone\n"));
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("stale key b") && f[0].contains("delete the line"), "{f:?}");
    }

    #[test]
    fn line_added_vs_merge_base_fails() {
        // the finding exists and is baselined, but the baseline line is not in the merge-base copy
        let f = check_set(F, &set(&[("a", "x"), ("c", "y")]), Some("a\told\nc\tnew line\n"), Some("a\told\n"));
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("line added vs the merge base: c"), "{f:?}");
        // a file new in this change has no merge-base copy: nothing to compare against
        assert_eq!(check_set(F, &set(&[("c", "y")]), Some("c\tfirst write\n"), None), Vec::<String>::new());
        // shrinking against the merge base is fine
        assert_eq!(check_set(F, &set(&[("a", "x")]), Some("a\told\n"), Some("a\told\nb\tgone\n")), Vec::<String>::new());
    }

    #[test]
    fn grown_count_fails() {
        let f = check_counts(F, &counts(&[("a", 4)]), Some("a\t3\n"), Some("a\t3\n"));
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("a grew to 4, baseline 3"), "{f:?}");
    }

    #[test]
    fn baseline_count_above_merge_base_fails() {
        let f = check_counts(F, &counts(&[("a", 5)]), Some("a\t5\n"), Some("a\t3\n"));
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("merge base has 3"), "{f:?}");
        // a key the merge base lacks counts as 0 there
        assert!(check_counts(F, &counts(&[("n", 1)]), Some("n\t1\n"), Some("a\t3\n"))[0].contains("merge base has 0"));
    }

    #[test]
    fn count_new_stale_lower_and_clean() {
        assert_eq!(check_counts(F, &counts(&[("a", 3)]), Some("a\t3\n"), Some("a\t3\n")), Vec::<String>::new());
        assert!(check_counts(F, &counts(&[("a", 3), ("n", 1)]), Some("a\t3\n"), None)[0].contains("new key n"));
        assert!(check_counts(F, &counts(&[]), Some("a\t3\n"), None)[0].contains("stale key a"));
        assert!(check_counts(F, &counts(&[("a", 2)]), Some("a\t3\n"), None)[0].contains("lower the line"));
        assert!(check_counts(F, &counts(&[]), Some("a\t0\n"), None)[0].contains("positive integer"));
    }

    #[test]
    fn malformed_files_fail_closed() {
        assert!(check_set(F, &set(&[]), Some("no tab here\n"), None)[0].contains("expected key<TAB>value"));
        assert!(check_set(F, &set(&[("a", "x")]), Some("a\tr\na\tr2\n"), None)[0].contains("listed twice"));
    }

    #[test]
    fn subset_write_allowed_and_keeps_reasons() {
        let old = "# why\na\treason a\nb\treason b\n";
        let out = write_set(Some(old), "ignored", &set(&[("a", "different")])).unwrap();
        assert_eq!(out, "# why\na\treason a\n");
        assert_eq!(write_set(Some(old), "", &set(&[])).unwrap(), "# why\n");
        let c = write_counts(Some("# c\na\t5\nb\t2\n"), "", &counts(&[("a", 4)])).unwrap();
        assert_eq!(c, "# c\na\t4\n");
    }

    #[test]
    fn superset_write_refused() {
        let e = write_set(Some("a\tr\n"), "", &set(&[("a", "x"), ("n", "y")])).unwrap_err();
        assert!(e.starts_with("refused") && e.contains('n'), "{e}");
        let e = write_counts(Some("a\t2\n"), "", &counts(&[("a", 3)])).unwrap_err();
        assert!(e.starts_with("refused") && e.contains("3 > 2"), "{e}");
        let e = write_counts(Some("a\t2\n"), "", &counts(&[("a", 2), ("n", 1)])).unwrap_err();
        assert!(e.contains("n (1 > 0)"), "{e}");
    }

    #[test]
    fn first_write_when_none_exists() {
        let out = write_set(None, "line one\nline two", &set(&[("b", "rb"), ("a", "ra")])).unwrap();
        assert_eq!(out, "# line one\n# line two\na\tra\nb\trb\n");
        assert_eq!(write_counts(None, "h", &counts(&[("a", 2)])).unwrap(), "# h\na\t2\n");
        // what was written passes its own check
        assert_eq!(check_set(F, &set(&[("b", "rb"), ("a", "ra")]), Some(&out), None), Vec::<String>::new());
    }
}
