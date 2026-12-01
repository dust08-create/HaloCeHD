//! `gate codemap --rename OLD=NEW` (#193): a symbol renamed in src/ costs one command, not hand edits in the
//! description table, the flow, every figure and the lane list.
//!
//! The author renames the symbol in src/ first (the compiler and the source diff are the proof it is a rename), then
//! runs this. It rewrites the word OLD to NEW in the hand-written code map files (descriptions.tsv ids and texts,
//! flow.json, figures/*.json, lanes.tsv, docs/modules/entries.toml), regenerates every derived file, and, when src/
//! differs from the measured tree by that rename alone, carries the size evidence across (sizes.tsv names and digest).
//! Prose outside the code map (docs/modules/*.md, comments) is not rewritten: it may say "renamed X to Y" on purpose;
//! the remaining mentions are listed instead.
//!
//! Detection stays explicit on purpose: one symbol vanishing and one appearing in a file can be a delete plus an add,
//! and a guessed rename would hand the old description to an unrelated function. `--check` names the likely pair.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use crate::check::write_if;
use crate::index::{self, Index};
use crate::shape::{self, STALE_DIGEST};
use crate::{check, py};

/// What a rename did.
#[derive(Debug, Default)]
pub struct Report {
    /// files written (the hand-written ones and the regenerated derived ones)
    pub wrote: Vec<String>,
    /// what was done or must still be done, one line each
    pub notes: Vec<String>,
}

/// `OLD=NEW` as given on the command line.
///
/// # Errors
/// Not two different identifiers.
pub fn parse_pair(arg: &str) -> Result<(String, String), String> {
    let ident = |s: &str| s.chars().next().is_some_and(|c| c.is_ascii_alphabetic() || c == '_') && s.chars().all(is_word);
    match arg.split_once('=') {
        Some((o, n)) if ident(o) && ident(n) && o != n => Ok((o.to_owned(), n.to_owned())),
        _ => Err(format!("--rename wants OLD=NEW, two different identifiers; got '{arg}'")),
    }
}

fn is_word(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

/// `text` with every whole-word `old` replaced by `new`, and how many. A word inside a longer identifier is left
/// alone, and so is one that names a path (`src/old.c`, `old.c`).
#[must_use]
pub fn replace_word(text: &str, old: &str, new: &str) -> (String, usize) {
    let mut out = String::with_capacity(text.len());
    let (mut last, mut n) = (0, 0);
    for (i, _) in text.match_indices(old) {
        let j = i + old.len();
        let before = text[..i].chars().next_back();
        let mut after = text[j..].chars();
        let (a0, a1) = (after.next(), after.next());
        // `hg_sec.c` and `src/hg_sec/x` name files; `fr_frame/hg_sec` is a list of two symbols
        let in_path = (a0 == Some('.') && a1.is_some_and(|c| c.is_ascii_alphabetic())) || (before == Some('/') && a0 == Some('/'));
        if i < last || before.is_some_and(is_word) || a0.is_some_and(is_word) || in_path {
            continue;
        }
        out.push_str(&text[last..i]);
        out.push_str(new);
        last = j;
        n += 1;
    }
    out.push_str(&text[last..]);
    (out, n)
}

fn replace_all(text: &str, pairs: &[(String, String)]) -> (String, usize) {
    let mut cur = text.to_owned();
    let mut total = 0;
    for (o, n) in pairs {
        let (t, k) = replace_word(&cur, o, n);
        cur = t;
        total += k;
    }
    (cur, total)
}

fn src_mentions(ix: &Index, word: &str) -> bool {
    ix.files.iter().any(|(p, f)| p.starts_with("src/") && replace_word(&f.text, word, "").1 > 0)
}

/// The hand-written code map files a symbol name appears in.
fn targets(root: &Path) -> Vec<PathBuf> {
    let dir = root.join("docs/codemap");
    let mut v = vec![dir.join("descriptions.tsv"), dir.join("flow.json"), dir.join("lanes.tsv"), root.join("docs/modules/entries.toml")];
    if let Ok(rd) = std::fs::read_dir(dir.join("figures")) {
        let mut figs: Vec<PathBuf> = rd.flatten().map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "json")).collect();
        figs.sort();
        v.extend(figs);
    }
    v.into_iter().filter(|p| p.is_file()).collect()
}

/// sizes.tsv when src/ is the measured tree plus this rename and nothing else: the names move and the digest follows,
/// because a rename does not change the bytes that were measured. The proof is exact: undoing the rename in the
/// current src/ must give back the recorded digest. Otherwise the evidence stays stale for `gate --fix-codemap`.
fn carry_sizes(root: &Path, ix: &Index, pairs: &[(String, String)], rep: &mut Report) -> Result<(), String> {
    let Ok(raw) = py::read_raw(&root.join(shape::SIZES)) else { return Ok(()) };
    let Ok(mut m) = shape::read_sizes(root) else { return Ok(()) };
    let back: Vec<(String, String)> = pairs.iter().map(|(o, n)| (n.clone(), o.clone())).collect();
    let undone: Vec<(&str, String)> =
        ix.files.iter().filter(|(p, _)| p.starts_with("src/")).map(|(p, f)| (p.as_str(), replace_all(&f.text, &back).0)).collect();
    if shape::digest_of(undone.iter().map(|(p, t)| (*p, t.as_str()))) != m.source_sha256 || shape::sizes_text(&m) != raw {
        rep.notes.push(
            "size evidence is stale (src/ changed by more than the rename, or sizes.tsv is not in canonical form): commit src/, then run `gate --fix-codemap`"
                .to_owned(),
        );
        return Ok(());
    }
    for (_, b) in &mut m.builds {
        for s in &mut b.spans {
            if let Some((_, n)) = pairs.iter().find(|(o, _)| *o == s.name) {
                s.name.clone_from(n);
            }
        }
    }
    m.source_sha256 = shape::source_digest(ix);
    write_if(&root.join(shape::SIZES), &shape::sizes_text(&m), &mut rep.wrote)?;
    rep.notes.push("size evidence carried over: undoing the rename in src/ reproduces the measured digest".to_owned());
    Ok(())
}

fn walk(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(rd) = std::fs::read_dir(dir) else { return };
    for e in rd.flatten() {
        let p = e.path();
        let name = e.file_name().to_string_lossy().into_owned();
        if p.is_dir() {
            if !matches!(name.as_str(), "target" | ".git" | "builds") {
                walk(&p, out);
            }
        } else if p.extension().and_then(|x| x.to_str()).is_some_and(|x| {
            matches!(x, "c" | "h" | "asm" | "inc" | "rs" | "md" | "py" | "toml" | "tsv" | "json" | "sh" | "txt" | "s")
        }) {
            out.push(p);
        }
    }
}

/// Where the old name still appears outside the code map (prose, comments, tooling lists): for the author to judge.
fn leftovers(root: &Path, old: &str) -> Vec<String> {
    let mut files = Vec::new();
    for d in ["src", "docs", "gate", "tools", "tests"] {
        walk(&root.join(d), &mut files);
    }
    let mut hits = Vec::new();
    for f in files {
        let rel = f.strip_prefix(root).unwrap_or(&f).display().to_string().replace('\\', "/");
        if rel.starts_with("docs/codemap/") {
            continue;
        }
        let Ok(text) = py::read_text(&f) else { continue };
        for (i, l) in text.lines().enumerate() {
            if replace_word(l, old, "").1 > 0 {
                hits.push(format!("{rel}:{}", i + 1));
            }
        }
    }
    hits
}

/// Renames `pairs` (OLD, NEW) in the code map of `root`, whose src/ already uses NEW.
///
/// # Errors
/// An old name still in src/, a new name not in src/, or what regenerating the derived files raises.
pub fn rename(root: &Path, pairs: &[(String, String)]) -> Result<Report, String> {
    if pairs.is_empty() {
        return Err("--rename wants OLD=NEW".into());
    }
    for (o, n) in pairs {
        if pairs.iter().any(|(o2, n2)| (o2 == n || n2 == o) && (o2, n2) != (o, n)) {
            return Err(format!("{o}={n}: a name cannot be both an old and a new name in one run"));
        }
    }
    let ix = index::build(root, None)?;
    for (o, n) in pairs {
        if src_mentions(&ix, o) {
            return Err(format!("{o} is still in src/: rename it there first (this command only moves the code map), then run it"));
        }
        if !src_mentions(&ix, n) {
            return Err(format!("{n} is not in src/: rename {o} to {n} there first, then run this command"));
        }
    }
    let mut rep = Report::default();
    for f in targets(root) {
        let text = py::read_raw(&f)?;
        let (new, k) = replace_all(&text, pairs);
        if k > 0 {
            write_if(&f, &new, &mut rep.wrote)?;
            let rel = f.strip_prefix(root).unwrap_or(&f).display().to_string().replace('\\', "/");
            rep.notes.push(format!("{rel}: {k} mention(s) renamed"));
        }
    }
    carry_sizes(root, &ix, pairs, &mut rep)?;
    match check::write_all(root) {
        Ok(w) => rep.wrote.extend(w),
        Err(e) if e.contains(STALE_DIGEST) => {
            rep.notes.push("derived files not regenerated yet: the size evidence is stale; after `gate --fix-codemap` run `gate codemap --write`".to_owned());
        }
        Err(e) => return Err(format!("renamed the hand-written files; regenerating the derived ones failed: {e}")),
    }
    for (o, _) in pairs {
        let hits = leftovers(root, o);
        if !hits.is_empty() {
            let shown: Vec<&str> = hits.iter().take(20).map(String::as_str).collect();
            let more = if hits.len() > 20 { format!(" (+{} more)", hits.len() - 20) } else { String::new() };
            rep.notes.push(format!("{o} still appears outside the code map, edit by hand if it should change: {}{more}", shown.join(", ")));
        }
    }
    Ok(rep)
}

/// `--check` hint: in a file where exactly one function (or buffer) lost its description row and exactly one has none,
/// say it may be a rename.
#[must_use]
pub fn hints(errors: &[String]) -> Vec<String> {
    // id = kind:file:name[:...] -> (kind, file) -> names
    let mut gone: BTreeMap<(String, String), Vec<String>> = BTreeMap::new();
    let mut new: BTreeMap<(String, String), Vec<String>> = BTreeMap::new();
    for e in errors {
        let (map, id) = if let Some(id) = e.strip_prefix("obsolete description: ") {
            (&mut gone, id)
        } else if let Some(id) = e.strip_prefix("missing description: ") {
            (&mut new, id)
        } else {
            continue;
        };
        let mut p = id.splitn(3, ':');
        if let (Some(kind @ ("function" | "buffer")), Some(file), Some(rest)) = (p.next(), p.next(), p.next()) {
            map.entry((kind.to_owned(), file.to_owned())).or_default().push(rest.split(':').next().unwrap_or(rest).to_owned());
        }
    }
    gone.iter()
        .filter_map(|(k, o)| match (o.as_slice(), new.get(k).map(Vec::as_slice)) {
            ([o], Some([n])) if o != n => Some(format!(
                "fix: {} {o} left {} and {n} appeared there; if that is a rename (not a delete and an add), run: cd gate && cargo run --release -p gate -- codemap --rename {o}={n} (moves descriptions, flow, figures, lanes, entries and the derived files)",
                k.0, k.1
            )),
            _ => None,
        })
        .collect()
}
