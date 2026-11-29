//! git helpers: revisions, the changed files of a range, worktrees.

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

/// `git diff --name-only base...head`: the files the head side changed since the merge base.
///
/// # Errors
/// git fails.
pub fn changed(dir: &Path, base: &str, head: &str) -> Result<Vec<String>, String> {
    let out = git(dir, &["diff", "--name-only", &format!("{base}...{head}")])?;
    Ok(out.lines().filter(|l| !l.is_empty()).map(str::to_owned).collect())
}

/// Product code: anything outside tools/, tests/, docs/, gate/ that is not Markdown.
#[must_use]
pub fn is_product(path: &str) -> bool {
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
        assert!(is_product("src/occ.c"));
        assert!(is_product("re/ledger.tsv"));
        assert!(is_product(".gitignore"));
        assert!(!is_product("tools/build.py"));
        assert!(!is_product("tests/host/test_x.py"));
        assert!(!is_product("docs/PROCESS.md"));
        assert!(!is_product("gate/Cargo.toml"));
        assert!(!is_product("src/README.md"));
    }
}
