//! Cited-line anchors of docs/codemap/overview.json, flow.json and docs/codemap/figures/*.json (#155, #211). Each
//! citation is `file`, `line`, an optional `symbol`, `text`: the text is the anchor and the line is derived. After any src edit the lines go stale;
//! `gate codemap --fix-drift` moves each line to the nearest line of the file that holds the text. Works on an
//! uncommitted tree (it reads the working files); a citation whose text no longer exists is left for the author.

use std::path::Path;

use regex::{Captures, Regex};

use crate::{json, py};

fn citation_re() -> Regex {
    Regex::new(r#"("file"\s*:\s*"([^"]+)"\s*,\s*"line"\s*:\s*)(\d+)(\s*,\s*(?:"symbol"\s*:\s*"(?:[^"\\]|\\.)*"\s*,\s*)?"text"\s*:\s*)("(?:[^"\\]|\\.)*")"#).expect("static regex")
}

/// Where a citation of `text` at line `at` points after an edit.
enum Moved {
    /// still on a line holding the text, or the text is gone (a real error, left for the author)
    Keep,
    To(usize),
    /// the line no longer holds the text and several other lines do: which one is meant is not decidable
    Ambiguous(Vec<usize>),
}

fn locate(lines: &[&str], at: usize, text: &str) -> Moved {
    if at >= 1 && lines.get(at - 1).is_some_and(|l| l.contains(text)) {
        return Moved::Keep;
    }
    let found: Vec<usize> = lines.iter().enumerate().filter(|(_, l)| l.contains(text)).map(|(i, _)| i + 1).collect();
    match found.as_slice() {
        [] => Moved::Keep,
        [n] => Moved::To(*n),
        _ => {
            // a forward declaration shares its leading text with the definition: the citation means the definition
            let defs: Vec<usize> = found.iter().copied().filter(|&n| !is_prototype(lines[n - 1])).collect();
            match defs.as_slice() {
                [n] => Moved::To(*n),
                _ => Moved::Ambiguous(found),
            }
        }
    }
}

/// An unindented declaration ending in `;` that has a parameter list: `void f(int a);`. Indented lines (calls,
/// statements) are never prototypes.
fn is_prototype(line: &str) -> bool {
    let l = line.trim_end();
    l.ends_with(';') && l.contains('(') && !l.starts_with([' ', '\t'])
}

/// Renumbers the citations of one JSON text; returns the new text, how many lines moved and the ambiguous ones.
fn renumber(root: &Path, text: &str) -> (String, usize, Vec<String>) {
    let re = citation_re();
    let mut moved = 0;
    let mut ambiguous = Vec::new();
    let out = re.replace_all(text, |c: &Captures| {
        let keep = c[0].to_owned();
        let Ok(at) = c[3].parse::<usize>() else { return keep };
        let Ok(anchor) = json::parse(&c[5]) else { return keep };
        let Ok(src) = py::read_text(&root.join(&c[2])) else { return keep };
        match locate(&py::splitlines(&src), at, anchor.str()) {
            Moved::To(n) => {
                moved += 1;
                format!("{}{n}{}{}", &c[1], &c[4], &c[5])
            }
            Moved::Ambiguous(v) => {
                let at_lines: Vec<String> = v.iter().map(ToString::to_string).collect();
                ambiguous.push(format!("{}:{at} {}: ambiguous: {} candidates at lines {}", &c[2], &c[5], v.len(), at_lines.join(", ")));
                keep
            }
            Moved::Keep => keep,
        }
    });
    (out.into_owned(), moved, ambiguous)
}

/// What [`reanchor`] did: one line per file rewritten, and the citations it refused to move.
#[derive(Debug, Default)]
pub struct Reanchored {
    pub moved: Vec<String>,
    pub ambiguous: Vec<String>,
}

/// Re-anchors every citation of overview.json, flow.json and the figures whose cited line lost its text and whose text is on exactly
/// one other line, or on one definition and any number of prototypes (the definition wins). A citation whose text is
/// on several definitions is not moved: the author picks the line.
///
/// # Errors
/// A figures directory or file that cannot be read or written.
pub fn reanchor(root: &Path) -> Result<Reanchored, String> {
    let dir = root.join("docs/codemap");
    let mut files = vec![dir.join("overview.json"), dir.join("flow.json")];
    if let Ok(rd) = std::fs::read_dir(dir.join("figures")) {
        let mut figs: Vec<_> = rd.flatten().map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "json")).collect();
        figs.sort();
        files.extend(figs);
    }
    let mut out = Reanchored::default();
    for f in files.into_iter().filter(|f| f.is_file()) {
        let text = py::read_text(&f)?;
        let (new, moved, ambiguous) = renumber(root, &text);
        let rel = f.strip_prefix(root).unwrap_or(&f).display().to_string().replace('\\', "/");
        out.ambiguous.extend(ambiguous.into_iter().map(|a| format!("{rel}: {a}")));
        if moved > 0 {
            let mut wrote = Vec::new();
            crate::check::write_if(&f, &new, &mut wrote)?;
            out.moved.push(format!("{rel}: {moved} citation line(s) renumbered"));
        }
    }
    Ok(out)
}
