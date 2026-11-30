//! Integration checks (#84, slice S0 of #56): `gate check integ --base MB`. One job builds the codemap index once
//! (lazily: a run whose checks are all SKIP never reads the tree) and runs every registered check on it; each check is
//! one file under integ/ (asm, own, dup, dead, lever, reuse), SKIP stubs until its slice lands. A check judges its
//! findings against its baseline with [`Ctx::judge_set`] or [`Ctx::judge_counts`] (rules in [`baseline`]); with
//! `--write-baseline` the same call writes the baseline instead (a first write, or a shrink: never a growth).

pub mod asm;
pub mod baseline;
pub mod dead;
pub mod dup;
pub mod lever;
pub mod own;
pub mod reuse;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::OnceLock;

use codemap::index::Index;

/// What one check says.
#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    /// One line of what was checked.
    Pass(String),
    /// The failing lines.
    Fail(Vec<String>),
    /// Not run, and why (one line).
    Skip(&'static str),
}

/// What a check reads: the tree, the merge base to measure baselines against, the code map index.
pub struct Ctx {
    root: PathBuf,
    base: String,
    write: bool,
    index: OnceLock<Result<Index, String>>,
}

impl Ctx {
    /// `base` is the merge base (any revision `git show` takes); `write` is `--write-baseline`.
    #[must_use]
    pub fn new(root: &Path, base: &str, write: bool) -> Self {
        Ctx { root: root.to_path_buf(), base: base.to_owned(), write, index: OnceLock::new() }
    }

    #[must_use]
    pub fn root(&self) -> &Path {
        &self.root
    }

    /// The code map index of the tree, built on the first call and shared by every check after it.
    ///
    /// # Errors
    /// The index does not build.
    pub fn index(&self) -> Result<&Index, &str> {
        self.index.get_or_init(|| codemap::index::build(&self.root, None)).as_ref().map_err(String::as_str)
    }

    /// The baseline text of `check` at head (None: no file).
    fn head_text(&self, check: &str) -> Option<String> {
        std::fs::read_to_string(self.root.join(baseline::path(check))).ok()
    }

    /// The baseline text of `check` at the merge base (None: no file there).
    fn base_text(&self, check: &str) -> Option<String> {
        let spec = format!("{}:{}", self.base, baseline::path(check));
        let out = Command::new("git").arg("-C").arg(&self.root).args(["show", &spec]).stdin(Stdio::null()).output().ok()?;
        out.status.success().then(|| String::from_utf8_lossy(&out.stdout).into_owned())
    }

    fn write_file(&self, check: &str, text: Result<String, String>, was: Option<&str>) -> Outcome {
        let file = baseline::path(check);
        match text {
            Err(e) => Outcome::Fail(vec![format!("{file}: {e}")]),
            Ok(t) if was == Some(t.as_str()) => Outcome::Pass(format!("{file} unchanged")),
            Ok(t) => match std::fs::write(self.root.join(&file), &t) {
                Ok(()) => Outcome::Pass(format!("wrote {file}")),
                Err(e) => Outcome::Fail(vec![format!("{file}: {e}")]),
            },
        }
    }

    /// Judges a set check: `current` is key to reason. In write mode it writes the baseline instead.
    #[must_use]
    pub fn judge_set(&self, check: &str, header: &str, current: &BTreeMap<String, String>) -> Outcome {
        let head = self.head_text(check);
        if self.write {
            return self.write_file(check, baseline::write_set(head.as_deref(), header, current), head.as_deref());
        }
        let fails = baseline::check_set(&baseline::path(check), current, head.as_deref(), self.base_text(check).as_deref());
        verdict(fails, format!("{} finding(s), all baselined", current.len()))
    }

    /// Judges a count check: `current` is key to count. In write mode it writes the baseline instead.
    #[must_use]
    pub fn judge_counts(&self, check: &str, header: &str, current: &BTreeMap<String, u64>) -> Outcome {
        let head = self.head_text(check);
        if self.write {
            return self.write_file(check, baseline::write_counts(head.as_deref(), header, current), head.as_deref());
        }
        let fails = baseline::check_counts(&baseline::path(check), current, head.as_deref(), self.base_text(check).as_deref());
        verdict(fails, format!("{} key(s) within baseline", current.len()))
    }
}

fn verdict(fails: Vec<String>, pass: String) -> Outcome {
    if fails.is_empty() { Outcome::Pass(pass) } else { Outcome::Fail(fails) }
}

type Run = fn(&Ctx) -> Outcome;

/// The registered checks, in report order.
pub const CHECKS: [(&str, Run); 6] = [
    (asm::NAME, asm::run),
    (own::NAME, own::run),
    (dup::NAME, dup::run),
    (dead::NAME, dead::run),
    (lever::NAME, lever::run),
    (reuse::NAME, reuse::run),
];

/// Runs every check: (true when none FAILed, the report lines: `PASS|FAIL|SKIP name: ...` and a last totals line).
#[must_use]
pub fn run(root: &Path, base: &str, write: bool) -> (bool, Vec<String>) {
    let ctx = Ctx::new(root, base, write);
    let mut lines = Vec::new();
    let (mut np, mut nf, mut ns) = (0, 0, 0);
    for (name, f) in CHECKS {
        match f(&ctx) {
            Outcome::Pass(note) => {
                np += 1;
                lines.push(format!("PASS {name}: {note}"));
            }
            Outcome::Skip(why) => {
                ns += 1;
                lines.push(format!("SKIP {name}: {why}"));
            }
            Outcome::Fail(fails) => {
                nf += 1;
                lines.push(format!("FAIL {name}: {} finding(s)", fails.len()));
                lines.extend(fails.into_iter().map(|l| format!("  {l}")));
            }
        }
    }
    lines.push(format!("integ: {np} PASS, {nf} FAIL, {ns} SKIP (base {base})"));
    (nf == 0, lines)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;

    fn git(t: &Tmp, args: &[&str]) {
        let st = Command::new("git")
            .arg("-C")
            .arg(&t.0)
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
            .args(args)
            .stdin(Stdio::null())
            .status()
            .expect("git");
        assert!(st.success(), "git {args:?}");
    }

    fn set(items: &[(&str, &str)]) -> BTreeMap<String, String> {
        items.iter().map(|(k, v)| ((*k).to_owned(), (*v).to_owned())).collect()
    }

    /// A repository whose first commit holds the baseline of check `x`.
    fn repo(tag: &str, base_text: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put("tests/integ_x_baseline.txt", base_text);
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        t
    }

    #[test]
    fn stubs_skip_and_the_job_passes() {
        let t = repo("integ-stubs", "");
        let (ok, lines) = run(&t.0, "HEAD", false);
        assert!(ok, "{lines:?}");
        assert_eq!(lines.iter().filter(|l| l.starts_with("SKIP ")).count(), 6, "{lines:?}");
        assert_eq!(lines.last().unwrap(), "integ: 0 PASS, 0 FAIL, 6 SKIP (base HEAD)");
        assert!(CHECKS.iter().all(|(n, _)| lines.iter().any(|l| l.starts_with(&format!("SKIP {n}: ")))));
    }

    #[test]
    fn merge_base_copy_is_read_with_git_show() {
        let t = repo("integ-mb", "a\told\n");
        let cur = set(&[("a", "x"), ("c", "y")]);
        t.put("tests/integ_x_baseline.txt", "a\told\nc\tadded in this change\n");
        let ctx = Ctx::new(&t.0, "HEAD", false);
        let Outcome::Fail(f) = ctx.judge_set("x", "h", &cur) else { panic!("a line added vs merge base must FAIL") };
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("line added vs the merge base: c"), "{f:?}");
        // the unchanged file passes
        t.put("tests/integ_x_baseline.txt", "a\told\n");
        assert!(matches!(ctx.judge_set("x", "h", &set(&[("a", "x")])), Outcome::Pass(_)));
        // a new key and a stale key FAIL through the same path
        assert!(matches!(ctx.judge_set("x", "h", &set(&[("a", "x"), ("n", "z")])), Outcome::Fail(_)));
        assert!(matches!(ctx.judge_set("x", "h", &set(&[])), Outcome::Fail(_)));
    }

    #[test]
    fn counts_through_the_merge_base() {
        let t = repo("integ-counts", "a\t3\n");
        let ctx = Ctx::new(&t.0, "HEAD", false);
        let cur: BTreeMap<String, u64> = [("a".to_owned(), 4)].into();
        assert!(matches!(ctx.judge_counts("x", "h", &cur), Outcome::Fail(_)), "grown count");
        t.put("tests/integ_x_baseline.txt", "a\t4\n");
        let Outcome::Fail(f) = ctx.judge_counts("x", "h", &cur) else { panic!("baseline above merge base must FAIL") };
        assert!(f[0].contains("merge base has 3"), "{f:?}");
    }

    #[test]
    fn write_baseline_subset_ok_superset_refused() {
        let t = repo("integ-write", "a\tra\nb\trb\n");
        let ctx = Ctx::new(&t.0, "HEAD", true);
        let file = t.0.join("tests/integ_x_baseline.txt");
        let Outcome::Fail(f) = ctx.judge_set("x", "h", &set(&[("a", "z"), ("n", "z")])) else { panic!("superset must be refused") };
        assert!(f[0].contains("refused"), "{f:?}");
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "a\tra\nb\trb\n", "a refused write leaves the file alone");
        assert!(matches!(ctx.judge_set("x", "h", &set(&[("a", "z")])), Outcome::Pass(_)));
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "a\tra\n");
        // none exists: first write
        let o = ctx.judge_set("y", "first", &set(&[("k", "why")]));
        assert_eq!(o, Outcome::Pass("wrote tests/integ_y_baseline.txt".into()));
        assert_eq!(std::fs::read_to_string(t.0.join("tests/integ_y_baseline.txt")).unwrap(), "# first\nk\twhy\n");
    }

    #[test]
    fn index_is_built_once() {
        let t = repo("integ-index", "");
        t.put("src/a.c", "int f(void) { return 1; }\n");
        let ctx = Ctx::new(&t.0, "HEAD", false);
        let a = ctx.index().map(std::ptr::from_ref).ok();
        let b = ctx.index().map(std::ptr::from_ref).ok();
        assert!(a.is_some() && a == b, "one shared index");
    }
}