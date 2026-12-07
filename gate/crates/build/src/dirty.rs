//! The one dirty-tree rule (#452) shared by the gate, `gate prep` and `h720-build`, so they agree.
//!
//! TRACKED changes under `src/`, `gate/`, `tools/`, `tests/` or `docs/` make the tree dirty (refuse, one line per path).
//! UNTRACKED files never make it dirty (agent scratch dirs cost 10-15 min twice on 12-07), except that an untracked file
//! under `src/` is reported as a warning: a new source file nobody added is invisible to the gate's diff.

use std::path::Path;
use std::process::Command;

/// The directories whose tracked changes make the tree dirty.
pub const TRACKED_DIRS: [&str; 5] = ["src", "gate", "tools", "tests", "docs"];

/// What `git status` found under [`TRACKED_DIRS`].
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Report {
    /// Porcelain lines of tracked changes (modified, added, deleted, renamed, conflicted).
    pub tracked: Vec<String>,
    /// Untracked paths under `src/` (a warning, never a refusal).
    pub untracked_src: Vec<String>,
}

impl Report {
    /// Sorts porcelain lines into the two lists; untracked outside `src/` is dropped.
    #[must_use]
    pub fn from_porcelain(text: &str) -> Report {
        let mut r = Report::default();
        for line in text.lines().filter(|l| l.len() > 3) {
            if let Some(p) = line.strip_prefix("?? ") {
                if p.trim_matches('"').starts_with("src/") {
                    r.untracked_src.push(p.to_owned());
                }
            } else if !line.starts_with("!! ") {
                r.tracked.push(line.to_owned());
            }
        }
        r
    }

    /// The refusal text (one line per dirty path), or `None` when clean.
    #[must_use]
    pub fn refusal(&self, root: &Path) -> Option<String> {
        if self.tracked.is_empty() {
            return None;
        }
        Some(format!(
            "{} tracked file(s) changed and uncommitted under {} in {}: the builds and the gate judge HEAD, so this is not what is checked. \
             Fix: `git add -A && git commit`, then re-run (untracked scratch files are fine).\n{}",
            self.tracked.len(),
            TRACKED_DIRS.join("/, ") + "/",
            root.display(),
            self.tracked.join("\n")
        ))
    }

    /// The warning text for untracked files under `src/`, or `None`.
    #[must_use]
    pub fn warning(&self) -> Option<String> {
        if self.untracked_src.is_empty() {
            return None;
        }
        Some(format!(
            "WARN: untracked file(s) under src/ (invisible to the gate's diff until `git add`):\n{}",
            self.untracked_src.join("\n")
        ))
    }
}

/// Runs `git status --porcelain` limited to [`TRACKED_DIRS`] in `root`.
///
/// # Errors
/// git cannot run, or fails (not a repo).
pub fn scan(root: &Path) -> Result<Report, String> {
    let mut c = Command::new("git");
    c.arg("-C").arg(root).args(["status", "--porcelain", "--"]).args(TRACKED_DIRS);
    let o = c.output().map_err(|e| format!("git: {e}"))?;
    if !o.status.success() {
        return Err(format!("git status failed in {}: {}", root.display(), String::from_utf8_lossy(&o.stderr).trim()));
    }
    Ok(Report::from_porcelain(&String::from_utf8_lossy(&o.stdout)))
}

/// The rule as the three tools apply it: `Err` is the refusal (unless `allow`), warnings are printed, `allow` turns the
/// refusal into a `WARN` line and runs on.
///
/// # Errors
/// git fails, or tracked changes exist and `allow` is false.
pub fn enforce(root: &Path, allow: bool) -> Result<(), String> {
    let r = scan(root)?;
    if let Some(w) = r.warning() {
        println!("{w}");
    }
    match r.refusal(root) {
        Some(e) if allow => println!("WARN: --allow-dirty: running on a dirty tree (local experiment, never merge or deploy it): {e}"),
        Some(e) => return Err(e),
        None => {}
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn repo(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("dirty-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("src")).unwrap();
        std::fs::write(d.join("src/a.c"), "a\n").unwrap();
        git(&d, &["init", "-q"]);
        git(&d, &["add", "-A"]);
        git(&d, &["commit", "-q", "-m", "x"]);
        d
    }

    fn git(d: &Path, args: &[&str]) {
        let o = Command::new("git")
            .arg("-C")
            .arg(d)
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
            .args(args)
            .output()
            .unwrap();
        assert!(o.status.success(), "{args:?}");
    }

    /// #488: the porcelain lines git really prints (renames, deletions, quoted paths) sort as the rule says.
    #[test]
    fn from_porcelain_over_literal_lines() {
        let text = "R  src/a -> src/b
 D src/x
?? \"src/a b.c\"
?? notes.txt
!! gate/target/
UU tools/m.py
";
        let r = Report::from_porcelain(text);
        assert_eq!(r.tracked, ["R  src/a -> src/b", " D src/x", "UU tools/m.py"]);
        assert_eq!(r.untracked_src, ["\"src/a b.c\""]);
        assert!(r.refusal(Path::new("/r")).unwrap().contains("3 tracked"));
        assert_eq!(Report::from_porcelain("?? scratch/x
"), Report::default());
    }

    #[test]
    fn clean_tree_runs() {
        let d = repo("clean");
        assert_eq!(scan(&d).unwrap(), Report::default());
        assert!(enforce(&d, false).is_ok());
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn tracked_change_is_refused_with_its_path_and_allow_dirty_runs() {
        let d = repo("tracked");
        std::fs::write(d.join("src/a.c"), "changed\n").unwrap();
        let e = enforce(&d, false).unwrap_err();
        assert!(e.contains("src/a.c") && e.contains("1 tracked"), "{e}");
        assert!(enforce(&d, true).is_ok());
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn untracked_scratch_dir_is_accepted() {
        let d = repo("scratch");
        std::fs::create_dir_all(d.join("scratch_466")).unwrap();
        std::fs::write(d.join("scratch_466/log.txt"), "x\n").unwrap();
        std::fs::write(d.join("notes.txt"), "x\n").unwrap();
        let r = scan(&d).unwrap();
        assert_eq!(r, Report::default());
        assert!(enforce(&d, false).is_ok());
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn untracked_file_under_src_warns_but_runs() {
        let d = repo("newsrc");
        std::fs::write(d.join("src/new.c"), "n\n").unwrap();
        let r = scan(&d).unwrap();
        assert!(r.tracked.is_empty() && r.untracked_src == ["src/new.c"], "{r:?}");
        assert!(r.warning().unwrap().contains("src/new.c"));
        assert!(enforce(&d, false).is_ok());
        let _ = std::fs::remove_dir_all(d);
    }
}
