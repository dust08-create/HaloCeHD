//! #452: `h720-build` refuses a tracked change under src/ (listing the path), accepts an untracked scratch dir, and
//! `--dirty` warns and gets past the refusal. The checkout has no toolchain or stock xbe, so a run that is not refused
//! fails later, with a different message.
#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

fn git(d: &Path, args: &[&str]) {
    let st = Command::new("git")
        .arg("-C")
        .arg(d)
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
        .args(args)
        .stdin(Stdio::null())
        .status()
        .expect("git");
    assert!(st.success(), "git {args:?}");
}

fn fixture(tag: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!("build-dirty-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(d.join("src")).unwrap();
    std::fs::write(d.join("src/halo720.asm"), "; x\n").unwrap();
    git(&d, &["init", "-q"]);
    git(&d, &["add", "-A"]);
    git(&d, &["commit", "-q", "-m", "x"]);
    d
}

fn run(d: &Path, args: &[&str]) -> String {
    let o = Command::new(env!("CARGO_BIN_EXE_h720-build"))
        .args(["--root", d.to_str().unwrap()])
        .args(args)
        .current_dir(d)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    format!("{}{}", String::from_utf8_lossy(&o.stdout), String::from_utf8_lossy(&o.stderr))
}

#[test]
fn tracked_change_refused_untracked_scratch_accepted_dirty_warns() {
    let d = fixture("t");
    std::fs::create_dir_all(d.join("scratch_466")).unwrap();
    std::fs::write(d.join("scratch_466/log.txt"), "x\n").unwrap();
    let text = run(&d, &["t1"]);
    assert!(!text.contains("refusing to build: working tree is dirty"), "untracked scratch must not refuse: {text}");
    std::fs::write(d.join("src/halo720.asm"), "; changed\n").unwrap();
    let text = run(&d, &["t2"]);
    assert!(text.contains("refusing to build: working tree is dirty") && text.contains("src/halo720.asm"), "{text}");
    let text = run(&d, &["t3", "--dirty"]);
    assert!(text.contains("WARN: --dirty") && !text.contains("refusing to build: working tree"), "{text}");
    let _ = std::fs::remove_dir_all(d);
}
