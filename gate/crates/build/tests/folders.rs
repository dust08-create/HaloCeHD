//! Release builds with the dev and playtest source folders absent (was `tests/host/test_build_folders.py`): a copy of
//! src/ without any `dev`, `playtest` or `gen` entry, the stock xbe linked in, built with `--dirty` (not a git tree).
#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::Command;

fn copy_tree(from: &Path, to: &Path, skip: &[&str]) {
    std::fs::create_dir_all(to).unwrap();
    for e in std::fs::read_dir(from).unwrap().flatten() {
        let name = e.file_name();
        if skip.iter().any(|s| name == *s) {
            continue;
        }
        let (src, dst) = (e.path(), to.join(&name));
        if e.file_type().unwrap().is_dir() {
            copy_tree(&src, &dst, skip);
        } else {
            std::fs::copy(&src, &dst).unwrap();
        }
    }
}

#[test]
fn release_without_optional_folders() {
    let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
    if !repo.join("base/defaultHaloCE.xbe").is_file() {
        eprintln!("skipped: base/defaultHaloCE.xbe is not in this checkout (gitignored; the PC mirror and the gate worktree have it)");
        return;
    }
    let root = std::env::temp_dir().join(format!("release-folders-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    copy_tree(&repo.join("src"), &root.join("src"), &["dev", "playtest", "gen"]);
    std::fs::create_dir_all(root.join("base")).unwrap();
    let (src_xbe, dst_xbe) = (repo.join("base/defaultHaloCE.xbe"), root.join("base/defaultHaloCE.xbe"));
    #[cfg(unix)]
    std::os::unix::fs::symlink(&src_xbe, &dst_xbe).unwrap();
    #[cfg(not(unix))]
    std::fs::hard_link(&src_xbe, &dst_xbe).or_else(|_| std::fs::copy(&src_xbe, &dst_xbe).map(|_| ())).unwrap();
    assert!(!root.join("src/dev").exists());
    assert!(!root.join("src/playtest").exists());
    let out = Command::new(env!("CARGO_BIN_EXE_h720-build"))
        .args(["--root", root.to_str().unwrap(), "foldersr", "--dirty"])
        .current_dir(&root)
        .output()
        .unwrap();
    let text = format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
    let built = root.join("builds/foldersr.xbe").is_file();
    let _ = std::fs::remove_dir_all(&root);
    assert!(out.status.success(), "{text}");
    assert!(built, "{text}");
}
