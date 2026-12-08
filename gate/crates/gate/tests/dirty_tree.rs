//! #452, on real processes: the built `gate` refuses a tracked change in the checkout (exit 2, one line per dirty path,
//! for the gate and for `gate prep`), accepts an untracked scratch dir, warns about an untracked file under src/, and
//! `--allow-dirty` prints a WARN and runs on (it then fails later, at the missing base, never with exit 2).

#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const GATE: &str = env!("CARGO_BIN_EXE_gate");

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
    let d = std::env::temp_dir().join(format!("gate-dirty-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(d.join("src")).unwrap();
    std::fs::write(d.join("src/a.c"), "int a;\n").unwrap();
    git(&d, &["init", "-q"]);
    git(&d, &["add", "-A"]);
    git(&d, &["commit", "-q", "-m", "x"]);
    d
}

/// (exit code, stdout + stderr)
fn run(d: &Path, args: &[&str]) -> (i32, String) {
    let o = Command::new(GATE).args(args).current_dir(d).stdin(Stdio::null()).output().expect("gate");
    (o.status.code().unwrap_or(-1), format!("{}{}", String::from_utf8_lossy(&o.stdout), String::from_utf8_lossy(&o.stderr)))
}

#[test]
fn tracked_change_is_refused_by_the_gate_and_by_prep() {
    let d = fixture("tracked");
    std::fs::write(d.join("src/a.c"), "int b;\n").unwrap();
    for args in [&["--base", "HEAD"][..], &["prep", "--base", "HEAD"][..]] {
        let (code, text) = run(&d, args);
        assert_eq!(code, 2, "{args:?}: {text}");
        assert!(text.contains("REFUSED") && text.contains("src/a.c"), "{args:?}: {text}");
    }
    let _ = std::fs::remove_dir_all(d);
}

#[test]
fn untracked_scratch_dir_is_not_refused_and_untracked_src_warns() {
    let d = fixture("untracked");
    std::fs::create_dir_all(d.join("scratch_466")).unwrap();
    std::fs::write(d.join("scratch_466/log.txt"), "x\n").unwrap();
    let (code, text) = run(&d, &["--base", "nonexistent-ref"]);
    assert!(code != 2 && !text.contains("REFUSED") && !text.contains("WARN"), "{code}: {text}");
    std::fs::write(d.join("src/new.c"), "int n;\n").unwrap();
    let (code, text) = run(&d, &["--base", "nonexistent-ref"]);
    assert!(code != 2 && !text.contains("REFUSED") && text.contains("WARN: untracked") && text.contains("src/new.c"), "{code}: {text}");
    let _ = std::fs::remove_dir_all(d);
}

#[test]
fn allow_dirty_warns_and_runs_on() {
    let d = fixture("allow");
    std::fs::write(d.join("src/a.c"), "int b;\n").unwrap();
    let (code, text) = run(&d, &["--allow-dirty", "--base", "nonexistent-ref"]);
    assert!(code != 2 && !text.contains("REFUSED") && text.contains("WARN: --allow-dirty") && text.contains("src/a.c"), "{code}: {text}");
    let _ = std::fs::remove_dir_all(d);
}

#[test]
fn clean_tree_runs_on() {
    let d = fixture("clean");
    let (code, text) = run(&d, &["--base", "nonexistent-ref"]);
    assert!(code != 2 && !text.contains("REFUSED") && !text.contains("WARN"), "{code}: {text}");
    let _ = std::fs::remove_dir_all(d);
}
