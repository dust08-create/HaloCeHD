//! Cited-line anchors of docs/codemap/flow.json and docs/codemap/figures/*.json (#155). Each citation is
//! `file`, `line`, `text`: the text is the anchor and the line is derived. After any src edit the lines go stale;
//! `gate codemap --fix-drift` moves each line to the nearest line of the file that holds the text. Works on an
//! uncommitted tree (it reads the working files); a citation whose text no longer exists is left for the author.

use std::path::Path;

use regex::{Captures, Regex};

use crate::{json, py};

fn citation_re() -> Regex {
    Regex::new(r#"("file"\s*:\s*"([^"]+)"\s*,\s*"line"\s*:\s*)(\d+)(\s*,\s*"text"\s*:\s*)("(?:[^"\\]|\\.)*")"#).expect("static regex")
}

/// The line of `lines` (1-based) nearest to `at` that contains `text`; `at` itself when it still does.
fn nearest(lines: &[&str], at: usize, text: &str) -> Option<usize> {
    if at >= 1 && lines.get(at - 1).is_some_and(|l| l.contains(text)) {
        return Some(at);
    }
    lines.iter().enumerate().filter(|(_, l)| l.contains(text)).map(|(i, _)| i + 1).min_by_key(|&n| (n.abs_diff(at), n))
}

/// Renumbers the citations of one JSON text; returns the new text and how many lines moved.
fn renumber(root: &Path, text: &str) -> (String, usize) {
    let re = citation_re();
    let mut moved = 0;
    let out = re.replace_all(text, |c: &Captures| {
        let keep = c[0].to_owned();
        let Ok(at) = c[3].parse::<usize>() else { return keep };
        let Ok(anchor) = json::parse(&c[5]) else { return keep };
        let Ok(src) = py::read_text(&root.join(&c[2])) else { return keep };
        let lines = py::splitlines(&src);
        match nearest(&lines, at, anchor.str()) {
            Some(n) if n != at => {
                moved += 1;
                format!("{}{n}{}{}", &c[1], &c[4], &c[5])
            }
            _ => keep,
        }
    });
    (out.into_owned(), moved)
}

/// Re-anchors every citation of flow.json and the figures. Returns one line per file rewritten.
///
/// # Errors
/// A figures directory or file that cannot be read or written.
pub fn reanchor(root: &Path) -> Result<Vec<String>, String> {
    let dir = root.join("docs/codemap");
    let mut files = vec![dir.join("flow.json")];
    if let Ok(rd) = std::fs::read_dir(dir.join("figures")) {
        let mut figs: Vec<_> = rd.flatten().map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "json")).collect();
        figs.sort();
        files.extend(figs);
    }
    let mut report = Vec::new();
    for f in files.into_iter().filter(|f| f.is_file()) {
        let text = py::read_text(&f)?;
        let (new, moved) = renumber(root, &text);
        if moved > 0 {
            let mut wrote = Vec::new();
            crate::check::write_if(&f, &new, &mut wrote)?;
            let rel = f.strip_prefix(root).unwrap_or(&f).display().to_string().replace('\\', "/");
            report.push(format!("{rel}: {moved} citation line(s) renumbered"));
        }
    }
    Ok(report)
}
