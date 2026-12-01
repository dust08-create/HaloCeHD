//! Integration check `emails` (#245, slice 2 of D-proc-103): every commit in `--base..HEAD` has an author and a
//! committer email on the allowlist `commit_emails.allow` (next to this file). An email outside it, a placeholder
//! (`a@b`) or a stranger's noreply address that GitHub links to an unrelated account, FAILs and names the commit.
//! Co-Authored-By trailers are not read, only the two identity fields git records. No baseline: nothing is grandfathered.

use std::collections::BTreeSet;

use sha2::{Digest, Sha256};

use super::{Ctx, Outcome};

/// The check's name (its row in the report).
pub const NAME: &str = "emails";

/// The D-proc-103 allowlist: one SHA-256 hex per line, then `# identity`; `#` lines and blank lines ignored.
const ALLOW: &str = include_str!("commit_emails.allow");

/// SHA-256 (hex) of the lower-cased email (an email's case is not an identity).
fn digest(email: &str) -> String {
    use std::fmt::Write as _;
    Sha256::digest(email.to_lowercase().as_bytes()).iter().fold(String::with_capacity(64), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// The allowed digests of `text`: the first word of each line (`<hex>  # identity`), `#` lines and blank lines ignored.
/// The file holds hashes, not addresses: the public repo must not carry the owner's personal email.
fn allowed(text: &str) -> BTreeSet<String> {
    text.lines().filter_map(|l| l.split('#').next()?.split_whitespace().next()).map(str::to_lowercase).collect()
}

/// Judges the commits of `base..HEAD` against the allowlist `text`.
fn judge(ctx: &Ctx, text: &str) -> Outcome {
    let allow = allowed(text);
    if allow.is_empty() {
        return Outcome::Fail(vec!["commit_emails.allow lists no email".into()]);
    }
    let range = format!("{}..HEAD", ctx.base);
    let out = match ctx.git(&["log", "--format=%H%x09%ae%x09%ce", &range, "--"]) {
        Ok(o) => String::from_utf8_lossy(&o).into_owned(),
        Err(e) => return Outcome::Fail(vec![e]),
    };
    let (mut n, mut fails) = (0, Vec::new());
    for line in out.lines() {
        let mut f = line.split('\t');
        let (hash, author, committer) = (f.next().unwrap_or(""), f.next().unwrap_or(""), f.next().unwrap_or(""));
        n += 1;
        for (role, email) in [("author", author), ("committer", committer)] {
            if !allow.contains(&digest(email)) {
                fails.push(format!("commit {} {role} email `{email}` is not on the D-proc-103 allowlist (gate/crates/checks/src/integ/commit_emails.allow)", &hash[..hash.len().min(12)]));
            }
        }
    }
    if fails.is_empty() { Outcome::Pass(format!("{n} commit(s) in {range}, all emails allowed")) } else { Outcome::Fail(fails) }
}

/// The check: the commits of `base..HEAD` against the repository's allowlist.
pub fn run(ctx: &Ctx) -> Outcome {
    judge(ctx, ALLOW)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;
    use std::process::{Command, Stdio};

    /// A real git commit by `author` and `committer` (no stubbed git: the check reads what git recorded).
    fn commit(t: &Tmp, msg: &str, author: &str, committer: &str) {
        let st = Command::new("git")
            .arg("-C")
            .arg(&t.0)
            .args(["-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", msg])
            .env("GIT_AUTHOR_NAME", "n")
            .env("GIT_AUTHOR_EMAIL", author)
            .env("GIT_COMMITTER_NAME", "n")
            .env("GIT_COMMITTER_EMAIL", committer)
            .stdin(Stdio::null())
            .status()
            .expect("git");
        assert!(st.success(), "git commit {msg}");
    }

    fn repo(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        let st = Command::new("git").arg("-C").arg(&t.0).args(["init", "-q"]).stdin(Stdio::null()).status().expect("git");
        assert!(st.success());
        commit(&t, "root", "root@x", "root@x");
        t
    }

    #[test]
    fn the_shipped_allowlist_has_the_five_identities() {
        let a = allowed(ALLOW);
        assert_eq!(a.len(), 5, "{a:?}");
        for e in ["agent@halo720.local", "pm@halo720.local", "noreply@anthropic.com", "noreply@github.com"] {
            assert!(a.contains(&digest(e)), "{e}");
        }
    }

    #[test]
    fn a_shared_domain_is_not_enough() {
        let t = repo("emails-domain");
        commit(&t, "stranger", "someone@halo720.local", "agent@halo720.local");
        let Outcome::Fail(f) = run(&Ctx::new(&t.0, "HEAD~1", false)) else { panic!("an address off the list must FAIL") };
        assert!(f.len() == 1 && f[0].contains("author email `someone@halo720.local`"), "{f:?}");
    }

    #[test]
    fn good_commits_pass_and_the_base_itself_is_not_judged() {
        let t = repo("emails-good");
        commit(&t, "one", "agent@halo720.local", "agent@halo720.local");
        // a GitHub merge: committer noreply@github.com
        commit(&t, "merge", "pm@halo720.local", "noreply@github.com");
        let ctx = Ctx::new(&t.0, "HEAD~2", false);
        // the root's `root@x` is outside the range, so it is not judged
        assert_eq!(run(&ctx), Outcome::Pass("2 commit(s) in HEAD~2..HEAD, all emails allowed".into()));
    }

    #[test]
    fn a_bad_author_and_a_bad_committer_are_named() {
        let t = repo("emails-bad");
        commit(&t, "good", "agent@halo720.local", "agent@halo720.local");
        commit(&t, "bad author", "noreply@users.noreply.github.com", "agent@halo720.local");
        commit(&t, "bad committer", "agent@halo720.local", "a@b");
        let head = String::from_utf8(Command::new("git").arg("-C").arg(&t.0).args(["rev-parse", "HEAD"]).output().unwrap().stdout).unwrap();
        let ctx = Ctx::new(&t.0, "HEAD~3", false);
        let Outcome::Fail(f) = run(&ctx) else { panic!("a bad email must FAIL") };
        assert_eq!(f.len(), 2, "{f:?}");
        assert!(f.iter().any(|l| l.contains("author email `noreply@users.noreply.github.com`")), "{f:?}");
        assert!(f.iter().any(|l| l.contains(&head.trim()[..12]) && l.contains("committer email `a@b`")), "{f:?}");
    }

    #[test]
    fn a_bad_base_fails_not_passes() {
        let t = repo("emails-nobase");
        assert!(matches!(judge(&Ctx::new(&t.0, "nosuchrev", false), "ab12\n"), Outcome::Fail(_)));
    }

    #[test]
    fn case_and_comments_in_the_allowlist() {
        let a = allowed("# header\n\n  AB12  # who \n");
        assert_eq!(a.into_iter().collect::<Vec<_>>(), ["ab12"]);
        assert_eq!(digest("Agent@Halo720.local"), digest("agent@halo720.local"));
    }
}
