//! git helpers: revisions, the changed files of a range, worktrees.

use std::collections::BTreeSet;
use std::path::Path;
use std::process::Command;

/// `git -C dir args...` stdout (trimmed), or the error text.
///
/// # Errors
/// git fails or exits non-zero.
pub fn git(dir: &Path, args: &[&str]) -> Result<String, String> {
    let out = Command::new("git").arg("-C").arg(dir).args(args).output().map_err(|e| format!("git: {e}"))?;
    if !out.status.success() {
        return Err(format!("git {}: {}", args.join(" "), String::from_utf8_lossy(&out.stderr).trim()));
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim_end().to_owned())
}

/// The commit sha of a revision.
///
/// # Errors
/// The revision does not name a commit.
pub fn commit(dir: &Path, rev: &str) -> Result<String, String> {
    git(dir, &["rev-parse", "--verify", "--quiet", &format!("{rev}^{{commit}}")]).map_err(|_| format!("{rev}: not a commit"))
}

/// `git diff --name-only --no-renames base...head`: the files the head side changed since the merge base. Without
/// rename detection a move lists both its old and its new path, so moving a product file out of the product tree
/// still counts as a product change.
///
/// # Errors
/// git fails.
pub fn changed(dir: &Path, base: &str, head: &str) -> Result<Vec<String>, String> {
    let out = git(dir, &["diff", "--name-only", "--no-renames", &format!("{base}...{head}")])?;
    Ok(out.lines().filter(|l| !l.is_empty()).map(str::to_owned).collect())
}

/// A file at `rev` (`git show rev:path`), or None.
#[must_use]
pub fn show(dir: &Path, rev: &str, path: &str) -> Option<String> {
    let out = Command::new("git").arg("-C").arg(dir).args(["show", &format!("{rev}:{path}")]).output().ok()?;
    out.status.success().then(|| String::from_utf8_lossy(&out.stdout).into_owned())
}

/// Product code: anything outside tools/, tests/, docs/, gate/ that is not Markdown, plus the build pipeline under
/// tools/ and the Rust build crate (`pipeline`: tools/build.py, the tools modules it imports, gate/crates/build). Dotfiles at the root (.gitignore ...) are not
/// product (owner-PM decision, #48).
#[must_use]
pub fn is_product(path: &str, pipeline: &BTreeSet<String>) -> bool {
    if pipeline.contains(path) {
        return true;
    }
    if !path.contains('/') && path.starts_with('.') {
        return false;
    }
    let tooling = ["tools/", "tests/", "docs/", "gate/"].iter().any(|p| path.starts_with(p));
    !tooling && Path::new(path).extension().is_none_or(|e| e != "md")
}

/// Adds a detached worktree of `sha` at `at`.
///
/// # Errors
/// git fails.
pub fn worktree_add(repo: &Path, at: &Path, sha: &str) -> Result<(), String> {
    let at_s = at.to_string_lossy();
    git(repo, &["worktree", "add", "--detach", "--force", &at_s, sha]).map(|_| ())
}

/// Removes a worktree made by `worktree_add` (best effort).
pub fn worktree_remove(repo: &Path, at: &Path) {
    let at_s = at.to_string_lossy();
    let _ = git(repo, &["worktree", "remove", "--force", &at_s]);
    let _ = std::fs::remove_dir_all(at);
    let _ = git(repo, &["worktree", "prune"]);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn product_paths() {
        let pipe = BTreeSet::from(["tools/build.py".to_string(), "tools/build_c.py".to_string()]);
        let p = |f: &str| is_product(f, &pipe);
        assert!(p("src/occ.c"));
        assert!(p("re/ledger.tsv"));
        assert!(p("tools/build.py"));
        assert!(p("tools/build_c.py"));
        assert!(!p(".gitignore"));
        assert!(!p(".gitattributes"));
        assert!(p("src/.keep"));
        assert!(!p("tools/helper.py"));
        assert!(!p("tests/host/test_x.py"));
        assert!(!p("docs/PROCESS.md"));
        assert!(!p("gate/Cargo.toml"));
        assert!(!p("src/README.md"));
    }

    fn sh(dir: &Path, args: &[&str]) {
        let st = Command::new("git")
            .arg("-C")
            .arg(dir)
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
            .args(args)
            .output()
            .unwrap();
        assert!(st.status.success(), "git {args:?}: {}", String::from_utf8_lossy(&st.stderr));
    }

    #[test]
    fn a_move_out_of_src_lists_both_paths() {
        let d = std::env::temp_dir().join(format!("gate-git-mv-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("src")).unwrap();
        std::fs::create_dir_all(d.join("tools")).unwrap();
        std::fs::write(d.join("src/x.c"), "int x;\n/* a body long enough for rename detection */\n").unwrap();
        sh(&d, &["init", "-q"]);
        sh(&d, &["add", "-A"]);
        sh(&d, &["commit", "-q", "-m", "base"]);
        sh(&d, &["mv", "src/x.c", "tools/x.c"]);
        sh(&d, &["commit", "-q", "-m", "move"]);
        let got = changed(&d, "HEAD~1", "HEAD").unwrap();
        assert_eq!(got, ["src/x.c", "tools/x.c"]);
        assert!(got.iter().any(|f| is_product(f, &BTreeSet::new())));
        let _ = std::fs::remove_dir_all(&d);
    }
}
