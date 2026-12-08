//! Integration checks (#84, slice S0 of #56): `gate check integ --base MB`. One job builds the codemap index once
//! (lazily: a run whose checks are all SKIP never reads the tree) and runs every registered check on it; each check is
//! one file under integ/ (asm, own, dup, dead, lever, reuse, reuse_asm), SKIP stubs until its slice lands (asm #109, own #113, dup #115, dead #120, lever #133 are built; dead SKIPs while the analysis lists are absent). A check judges its
//! findings against its baseline with [`Ctx::judge_set`] or [`Ctx::judge_counts`] (rules in [`baseline`]); with
//! `--write-baseline` the same call writes the baseline instead (a first write, or a shrink: never a growth).

pub mod asm;
pub mod baseline;
pub mod commit_emails;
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
    /// #202: `--no-analysis`, the checks that read the analysis link lists (dead, dupbin) are not judged
    no_analysis: bool,
}

impl Ctx {
    /// `base` is the merge base (any revision `git show` takes); `write` is `--write-baseline`.
    #[must_use]
    pub fn new(root: &Path, base: &str, write: bool) -> Self {
        Ctx { root: root.to_path_buf(), base: base.to_owned(), write, index: OnceLock::new(), no_analysis: false }
    }

    /// With `no_analysis`, the checks that read `builds/analysis` lists (dead, dupbin) are not judged (#202).
    #[must_use]
    pub fn no_analysis(mut self, no_analysis: bool) -> Self {
        self.no_analysis = no_analysis;
        self
    }

    /// Whether the analysis lists are off limits (`--no-analysis`).
    #[must_use]
    pub fn analysis_off(&self) -> bool {
        self.no_analysis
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

    /// The baseline text of `check` at head: None when the file does not exist, an error for anything else (a file
    /// that cannot be read must not look absent: `--write-baseline` would overwrite it).
    fn head_text(&self, check: &str) -> Result<Option<String>, String> {
        let file = baseline::path(check);
        match std::fs::read_to_string(self.root.join(&file)) {
            Ok(t) => Ok(Some(t)),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(format!("{file}: {e}")),
        }
    }

    /// `git args` in the tree: stdout, or the error text.
    fn git(&self, args: &[&str]) -> Result<Vec<u8>, String> {
        let o = Command::new("git").arg("-C").arg(&self.root).args(args).stdin(Stdio::null()).output().map_err(|e| format!("git: {e}"))?;
        if o.status.success() {
            Ok(o.stdout)
        } else {
            Err(format!("git {}: {}", args.join(" "), String::from_utf8_lossy(&o.stderr).trim()))
        }
    }

    /// The baseline text of `check` at the merge base: None when the file is not in that commit (`git ls-tree`), an
    /// error when git fails (a failure must not turn the merge-base rules off).
    fn base_text(&self, check: &str) -> Result<Option<String>, String> {
        let file = baseline::path(check);
        if self.git(&["ls-tree", "--name-only", &self.base, "--", &file])?.is_empty() {
            return Ok(None);
        }
        let out = self.git(&["show", &format!("{}:{file}", self.base)])?;
        Ok(Some(String::from_utf8_lossy(&out).into_owned()))
    }

    /// Head and merge-base texts of the baseline.
    fn texts(&self, check: &str) -> Result<(Option<String>, Option<String>), String> {
        Ok((self.head_text(check)?, self.base_text(check)?))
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
        if self.write {
            return match self.head_text(check) {
                Ok(head) => self.write_file(check, baseline::write_set(head.as_deref(), header, current), head.as_deref()),
                Err(e) => Outcome::Fail(vec![e]),
            };
        }
        match self.texts(check) {
            Ok((head, mb)) => {
                let fails = baseline::check_set(&baseline::path(check), current, head.as_deref(), mb.as_deref());
                verdict(fails, format!("{} finding(s), all baselined", current.len()), head.as_deref(), mb.as_deref())
            }
            Err(e) => Outcome::Fail(vec![e]),
        }
    }

    /// Judges a count check: `current` is key to count. In write mode it writes the baseline instead.
    #[must_use]
    pub fn judge_counts(&self, check: &str, header: &str, current: &BTreeMap<String, u64>) -> Outcome {
        if self.write {
            return match self.head_text(check) {
                Ok(head) => self.write_file(check, baseline::write_counts(head.as_deref(), header, current), head.as_deref()),
                Err(e) => Outcome::Fail(vec![e]),
            };
        }
        match self.texts(check) {
            Ok((head, mb)) => {
                let fails = baseline::check_counts(&baseline::path(check), current, head.as_deref(), mb.as_deref());
                verdict(fails, format!("{} key(s) within baseline", current.len()), head.as_deref(), mb.as_deref())
            }
            Err(e) => Outcome::Fail(vec![e]),
        }
    }
}

/// PASS or FAIL; a baseline file with no merge-base copy says so in its PASS note (a slice that grandfathers findings
/// shows up in the gate summary).
fn verdict(fails: Vec<String>, pass: String, head: Option<&str>, mb: Option<&str>) -> Outcome {
    if !fails.is_empty() {
        return Outcome::Fail(fails);
    }
    match (head, mb) {
        (Some(h), None) => Outcome::Pass(format!("new baseline, {} line(s), no merge-base copy; {pass}", baseline::data_lines(h))),
        _ => Outcome::Pass(pass),
    }
}

type Run = fn(&Ctx) -> Outcome;

/// The registered checks, in report order.
pub const CHECKS: [(&str, Run); 8] = [
    (commit_emails::NAME, commit_emails::run),
    (asm::NAME, asm::run),
    (own::NAME, own::run),
    (dup::NAME, dup::run),
    (dead::NAME, dead::run),
    (lever::NAME, lever::run),
    (reuse::NAME, reuse::run),
    (reuse::NAME_ASM, reuse::run_asm),
];

/// Runs every check: (true when none FAILed, the report lines: `PASS|FAIL|SKIP name: ...` and a last totals line).
#[must_use]
pub fn run(root: &Path, base: &str, write: bool) -> (bool, Vec<String>) {
    run_with(root, base, write, false)
}

/// [`run`], with `no_analysis` (`gate check integ --no-analysis`, only `gate --static` passes it): dead and dupbin are
/// not judged, whatever lists lie in `builds/analysis`.
#[must_use]
pub fn run_with(root: &Path, base: &str, write: bool, no_analysis: bool) -> (bool, Vec<String>) {
    let ctx = Ctx::new(root, base, write).no_analysis(no_analysis);
    if let Err(e) = ctx.git(&["rev-parse", "--verify", "--quiet", "--end-of-options", &format!("{base}^{{commit}}")]) {
        return (false, vec![format!("FAIL integ: base {base} is not a commit ({e})")]);
    }
    let mut lines = Vec::new();
    let (mut np, mut nf, mut ns) = (0, 0, 0);
    for (name, f) in CHECKS {
        let t0 = std::time::Instant::now();
        let outcome = f(&ctx);
        let ms = t0.elapsed().as_millis();
        match outcome {
            Outcome::Pass(note) => {
                np += 1;
                lines.push(format!("PASS {name}: {note} ({ms} ms)"));
            }
            Outcome::Skip(why) => {
                ns += 1;
                lines.push(format!("SKIP {name}: {why}"));
            }
            Outcome::Fail(fails) => {
                nf += 1;
                lines.push(format!("FAIL {name}: {} finding(s) ({ms} ms)", fails.len()));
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
        t.put("docs/modules/modules.json", "{}");
        t.put("docs/modules/entries.toml", "");
        let (ok, lines) = run(&t.0, "HEAD", false);
        assert!(ok, "{lines:?}");
        assert_eq!(lines.iter().filter(|l| l.starts_with("SKIP ")).count(), 3, "{lines:?}");
        assert_eq!(lines.last().unwrap(), "integ: 5 PASS, 0 FAIL, 3 SKIP (base HEAD)");
        // asm (#109), own (#113), dup (#115) and lever (#133) are built: nothing under src/ here, so they pass; dead (#120) skips with no analysis lists; every other stub still skips
        assert!(
            CHECKS
                .iter()
                .filter(|(n, _)| *n != asm::NAME && *n != own::NAME && *n != dup::NAME && *n != lever::NAME && *n != commit_emails::NAME)
                .all(|(n, _)| lines.iter().any(|l| l.starts_with(&format!("SKIP {n}: "))))
        );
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
    fn bad_base_fails_the_job_and_the_check() {
        let t = repo("integ-badbase", "a\told\n");
        let (ok, lines) = run(&t.0, "nosuchrev", false);
        assert!(!ok, "{lines:?}");
        assert!(lines[0].starts_with("FAIL integ: base nosuchrev is not a commit"), "{lines:?}");
        // the judge itself fails (no silent "absent at the merge base")
        let ctx = Ctx::new(&t.0, "nosuchrev", false);
        assert!(matches!(ctx.judge_set("x", "h", &set(&[("a", "x")])), Outcome::Fail(_)));
    }

    #[test]
    fn absent_at_merge_base_is_a_first_write_with_a_note() {
        let t = repo("integ-absent", "");
        t.put("tests/integ_new_baseline.txt", "k\tgrandfathered\n");
        let ctx = Ctx::new(&t.0, "HEAD", false);
        assert_eq!(
            ctx.judge_set("new", "h", &set(&[("k", "x")])),
            Outcome::Pass("new baseline, 1 line(s), no merge-base copy; 1 finding(s), all baselined".into())
        );
        // no file anywhere, nothing found: plain pass
        assert!(matches!(ctx.judge_set("none", "h", &set(&[])), Outcome::Pass(n) if !n.contains("new baseline")));
    }

    #[test]
    fn count_shrink_goes_through_git() {
        let t = repo("integ-shrink", "a\t5\nb\t2\n");
        t.put("tests/integ_x_baseline.txt", "a\t4\n");
        let ctx = Ctx::new(&t.0, "HEAD", false);
        let cur: BTreeMap<String, u64> = [("a".to_owned(), 4)].into();
        assert!(matches!(ctx.judge_counts("x", "h", &cur), Outcome::Pass(_)), "dropping b and lowering a is a shrink");
    }

    #[test]
    fn unreadable_head_baseline_is_not_absent() {
        let t = repo("integ-unread", "a\told\n");
        std::fs::write(t.0.join("tests/integ_x_baseline.txt"), [0xff, 0xfe, 0x00]).unwrap();
        let ctx = Ctx::new(&t.0, "HEAD", true);
        assert!(matches!(ctx.judge_set("x", "h", &set(&[])), Outcome::Fail(_)), "write must not overwrite a file it cannot read");
        assert_eq!(std::fs::read(t.0.join("tests/integ_x_baseline.txt")).unwrap(), [0xff, 0xfe, 0x00]);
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
