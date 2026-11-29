//! Builds of base and head (release, telem, playtest+agent) through tools/build.py, each in its own worktree, cached
//! by commit; and the byte delta between them.

use std::fs;
use std::path::{Path, PathBuf};

use crate::git::{worktree_add, worktree_remove};
use crate::runner::{Job, Row, Verdict};

/// (flavour, tag, build.py flags). The same tag on both sides, so the tag bytes never differ; they are masked anyway.
pub const FLAVOURS: [(&str, &str, &[&str]); 3] =
    [("release", "gate-rel", &[]), ("telem", "gate-tel", &["--telem"]), ("ptagent", "gate-pta", &["--playtest", "--agent"])];

const STOCK: &str = "base/defaultHaloCE.xbe";

/// One side (base or head) of the comparison.
#[derive(Debug)]
pub struct Side {
    pub label: &'static str,
    pub sha: String,
    /// cache/<sha>: <flavour>.xbe
    pub out: PathBuf,
    /// the worktree the builds run in; None when every flavour is cached
    pub wt: Option<PathBuf>,
    /// whether `wt` was made here (and is removed afterwards)
    pub owned: bool,
}

fn xbe(out: &Path, flavour: &str) -> PathBuf {
    out.join(format!("{flavour}.xbe"))
}

/// Prepares one side: nothing when cached, else a worktree with the stock base file (or `reuse`, a worktree of the
/// same commit made by the caller).
///
/// # Errors
/// The worktree cannot be made or the stock base file is missing.
pub fn prepare(repo: &Path, cache: &Path, label: &'static str, sha: &str, reuse: Option<&Path>) -> Result<Side, String> {
    let out = cache.join(sha);
    if FLAVOURS.iter().all(|(f, ..)| xbe(&out, f).is_file()) {
        return Ok(Side { label, sha: sha.to_owned(), out, wt: None, owned: false });
    }
    if !repo.join(STOCK).is_file() {
        return Err(format!("{} missing (the stock xbe every build patches)", repo.join(STOCK).display()));
    }
    let (wt, owned) = if let Some(r) = reuse {
        (r.to_path_buf(), false)
    } else {
        let wt = cache.join("wt").join(format!("{}-{}", &sha[..12.min(sha.len())], std::process::id()));
        fs::create_dir_all(cache.join("wt")).map_err(|e| e.to_string())?;
        worktree_add(repo, &wt, sha)?;
        (wt, true)
    };
    copy_stock(repo, &wt)?;
    Ok(Side { label, sha: sha.to_owned(), out, wt: Some(wt), owned })
}

/// Copies the git-ignored stock base/defaultHaloCE.xbe of `repo` into the worktree `wt` (builds and host tests need
/// it; a copy, never a link: build.py refuses a dirty tree).
///
/// # Errors
/// The stock file is missing or cannot be copied.
pub fn copy_stock(repo: &Path, wt: &Path) -> Result<(), String> {
    let stock = repo.join(STOCK);
    if wt.join(STOCK).is_file() {
        return Ok(());
    }
    if !stock.is_file() {
        return Err(format!("{} missing", stock.display()));
    }
    fs::create_dir_all(wt.join("base")).map_err(|e| e.to_string())?;
    fs::copy(&stock, wt.join(STOCK)).map(|_| ()).map_err(|e| format!("copy {STOCK}: {e}"))
}

/// The build jobs of one side (none when cached).
#[must_use]
pub fn jobs(side: &Side) -> Vec<Job> {
    let Some(wt) = &side.wt else { return vec![] };
    FLAVOURS
        .iter()
        .map(|(f, tag, flags)| {
            let mut argv = vec!["python3", "tools/build.py", tag];
            argv.extend_from_slice(flags);
            argv.push("--force");
            Job::new(format!("build {} {f}", side.label), &argv, wt, 20)
        })
        .collect()
}

/// After the jobs: copies each passed build into the cache, removes an owned worktree; one row per cached side.
pub fn collect(repo: &Path, side: &Side, rows: &[Row]) -> Option<Row> {
    let Some(wt) = &side.wt else {
        return Some(Row::new(format!("build {}", side.label), Verdict::Skip, format!("cached ({})", &side.sha[..12])));
    };
    let _ = fs::create_dir_all(&side.out);
    for (f, tag, _) in FLAVOURS {
        let passed = rows.iter().any(|r| r.name == format!("build {} {f}", side.label) && r.verdict == Verdict::Pass);
        let built = wt.join("builds").join(format!("{tag}.xbe"));
        if passed && built.is_file() {
            let tmp = side.out.join(format!("{f}.xbe.{}.part", std::process::id()));
            if fs::copy(&built, &tmp).is_ok() {
                let _ = fs::rename(&tmp, xbe(&side.out, f));
            }
        }
    }
    if side.owned {
        worktree_remove(repo, wt);
    }
    None
}

/// Bytes that differ between two images: positions past the shorter one count, and every occurrence of `tag` is
/// masked in both images (a difference confined to the build tag is no change).
#[must_use]
pub fn differing(old: &[u8], new: &[u8], tags: &[&[u8]]) -> usize {
    let mask = |img: &[u8]| {
        let mut v = img.to_vec();
        for tag in tags.iter().filter(|t| !t.is_empty()) {
            let mut i = 0;
            while i + tag.len() <= v.len() {
                if &v[i..i + tag.len()] == *tag {
                    v[i..i + tag.len()].fill(0);
                    i += tag.len();
                } else {
                    i += 1;
                }
            }
        }
        v
    };
    let (old, new) = (mask(old), mask(new));
    let common = old.iter().zip(&new).filter(|(x, y)| x != y).count();
    common + old.len().abs_diff(new.len())
}

/// One row per flavour: sizes, delta and differing bytes.
#[must_use]
pub fn compare(base: &Side, head: &Side) -> Vec<Row> {
    FLAVOURS
        .iter()
        .map(|(f, tag, _)| {
            let name = format!("bytes {f}");
            match (fs::read(xbe(&base.out, f)), fs::read(xbe(&head.out, f))) {
                (Ok(a), Ok(b)) => {
                    let d = differing(&a, &b, &[tag.as_bytes()]);
                    let delta = i128::try_from(b.len()).unwrap_or(0) - i128::try_from(a.len()).unwrap_or(0);
                    let note = format!(
                        "base {} B, head {} B ({delta:+} B), {d} byte(s) differ{}",
                        a.len(),
                        b.len(),
                        if d == 0 { " (no change)" } else { "" }
                    );
                    Row::new(name, Verdict::Pass, note)
                }
                (a, _) => {
                    let which = if a.is_err() { base.label } else { head.label };
                    Row::new(name, Verdict::Fail, format!("no {which} build to compare"))
                }
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tag_only_difference_is_no_change() {
        let base = b"head\0gate-rel\0tail".to_vec();
        assert_eq!(differing(&base, &base.clone(), &[b"gate-rel"]), 0);
        let changed = b"head\0gate-rel\0taiL".to_vec();
        assert_eq!(differing(&base, &changed, &[b"gate-rel"]), 1);
        assert_eq!(differing(&base, &changed[..changed.len() - 2], &[b"gate-rel"]), 2);
        let old = b"AAAAgate-relBB".to_vec();
        let new = b"AAAAgate-xyzBB".to_vec();
        assert_eq!(differing(&old, &new, &[b"gate-rel", b"gate-xyz"]), 0); // both tags masked
        assert_eq!(differing(&old, &new, &[b"gate-rel"]), 8);
    }
}
