//! `gate --static` (#202), on real processes: the built `gate` binary runs the static rule checks of a small fixture
//! repository and must report an asm growth and an undeclared cross-module call within 15 s, both in one pass, with
//! the checks that need a build named as skipped. (The other static jobs may FAIL on the fixture, which has no tools/;
//! these tests read only the integ report and the skip list.)

#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::time::{Duration, Instant};

const GATE: &str = env!("CARGO_BIN_EXE_gate");
const ASM: &str = "; comment\n\nfoo:\n    mov eax, 1\n    ret\n";
const A: &str = "void b_entry(void);\nvoid a_fn(void) { b_entry(); }\n";
const B: &str = "void b_entry(void) { }\n";

fn put(d: &Path, rel: &str, text: &str) {
    let p = d.join(rel);
    std::fs::create_dir_all(p.parent().unwrap()).unwrap();
    std::fs::write(p, text).unwrap();
}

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

/// A committed repository with asm, two modules (a calls b), and the integ baselines the gate itself wrote.
fn fixture(tag: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!("gate-static-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();
    git(&d, &["init", "-q"]);
    put(&d, "src/asm/10_a.asm", ASM);
    put(&d, "src/a.c", A);
    put(&d, "src/b.c", B);
    put(&d, "docs/modules/modules.json", r#"{"a": ["src/a.c"], "b": ["src/b.c"], "asm": ["src/asm/*"]}"#);
    put(&d, "docs/modules/entries.toml", "a = []\nb = []\nasm = []\n");
    put(&d, "tests/.keep", "");
    git(&d, &["add", "-A"]);
    git(&d, &["commit", "-q", "-m", "base"]);
    let w = Command::new(GATE).args(["check", "integ", "--base", "HEAD", "--write-baseline", "--root"]).arg(&d).output().expect("gate");
    assert!(w.status.success(), "{}", String::from_utf8_lossy(&w.stdout));
    git(&d, &["add", "-A"]);
    git(&d, &["commit", "-q", "-m", "baselines"]);
    d
}

/// `gate --static --base HEAD` in `d`, and its wall time.
fn run_static(d: &Path) -> (Output, Duration) {
    let t = Instant::now();
    let o = Command::new(GATE)
        .args(["--static", "--base", "HEAD"])
        .current_dir(d)
        .env_remove("GATE_LOCK_HELD")
        .stdin(Stdio::null())
        .output()
        .expect("gate --static");
    (o, t.elapsed())
}

/// "Fails fast": the bound on a --static run (Windows starts every child process slower: git, python, cargo).
const FAST: Duration = Duration::from_secs(if cfg!(windows) { 60 } else { 15 });

fn text(o: &Output) -> String {
    String::from_utf8_lossy(&o.stdout).into_owned()
}

fn names_the_skips(out: &str) {
    for n in ["builds", "emu suites", "host tests", "gate tests", "integ dead", "integ dupbin"] {
        assert!(out.contains(&format!("{n} ")) && out.contains("skipped (need a build or run only in the full gate)"), "{n}: {out}");
    }
    assert!(!out.contains("PASS builds") && !out.contains("FAIL builds"), "{out}");
}

#[test]
fn asm_growth_fails_fast() {
    let d = fixture("asm");
    put(&d, "src/asm/10_a.asm", &format!("{ASM}    nop\n"));
    let (o, t) = run_static(&d);
    let out = text(&o);
    assert!(!o.status.success(), "{out}");
    assert!(t < FAST, "{t:?}: {out}");
    assert!(out.contains("FAIL integ") && out.contains("lines src/asm/10_a.asm grew to 4, baseline 3"), "{out}");
    names_the_skips(&out);
    let _ = std::fs::remove_dir_all(d);
}

#[test]
fn undeclared_cross_module_entry_fails_fast() {
    let d = fixture("own");
    put(&d, "src/a.c", &format!("{A}void b2(void);\nvoid a_two(void) {{ b2(); }}\n"));
    put(&d, "src/b.c", &format!("{B}void b2(void) {{ }}\n"));
    let (o, t) = run_static(&d);
    let out = text(&o);
    assert!(!o.status.success(), "{out}");
    assert!(t < FAST, "{t:?}: {out}");
    assert!(out.contains("FAIL integ") && out.contains("new key call a->b:b2"), "{out}");
    names_the_skips(&out);
    let _ = std::fs::remove_dir_all(d);
}

#[test]
fn every_finding_in_one_pass() {
    let d = fixture("both");
    // lists of an earlier full run (a partial set): static must not judge them
    put(&d, "builds/analysis/release.fnhash.txt", "0123456789abcdef 20 f\n");
    put(&d, "builds/analysis/release.gc.txt", "x\n");
    put(&d, "src/asm/10_a.asm", &format!("{ASM}    nop\n"));
    put(&d, "src/a.c", &format!("{A}void b2(void);\nvoid a_two(void) {{ b2(); }}\n"));
    put(&d, "src/b.c", &format!("{B}void b2(void) {{ }}\n"));
    let (o, t) = run_static(&d);
    let out = text(&o);
    assert!(t < FAST, "{t:?}: {out}");
    // both findings come from the one integ job's report: neither hides the other
    assert!(out.contains("FAIL asm: 1 finding(s)") && out.contains("FAIL own: 1 finding(s)"), "{out}");
    // no build ran: no build jobs, no lock taken, no build output
    assert!(!out.contains("waiting for the gate lock") && !out.contains("no fnhash list") && !out.contains("no list for"), "{out}");
    assert!(out.contains("SKIP dead: --no-analysis") && out.contains("dupbin not judged: --no-analysis"), "{out}");
    let _ = std::fs::remove_dir_all(d);
}
