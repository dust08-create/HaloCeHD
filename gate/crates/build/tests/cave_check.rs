//! `h720-build --cave-check` (#159) on a temp tree with the real gcc and ld: a cave with room passes and reports the
//! free bytes; the same C module in a cave too small for it fails with the overflow in bytes and the D-arch-13 fix
//! text. Nothing is stubbed: the size comes from the compiled and linked C module, the same `cmod::build` the image
//! build runs (where `occ.bin too big` fires).
#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

fn put(root: &Path, rel: &str, text: &str) {
    let p = root.join(rel);
    std::fs::create_dir_all(p.parent().unwrap()).unwrap();
    std::fs::write(p, text).unwrap();
}

fn tree(tag: &str) -> PathBuf {
    let root = std::env::temp_dir().join(format!("cave-check-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    put(&root, "src/occ.c", "int g_buf[1024] = {1};\nint reached(int x) { return g_buf[x & 1023] + 1; }\n");
    put(&root, "src/features/shadows.c", "int shadow_fn(void) { return 1; }\n");
    for f in ["rt", "scis", "proj", "proj_tri"] {
        put(&root, &format!("src/hal/{f}.c"), &format!("int hal_{f}(void) {{ return 4; }}\n"));
    }
    put(&root, "src/halo720.asm", "call OCC_reached\n");
    root
}

fn check(root: &Path, flags: &[&str]) -> (Output, String) {
    let run = Command::new(env!("CARGO_BIN_EXE_h720-build"))
        .args(["--root", root.to_str().unwrap(), "--cave-check"])
        .args(flags)
        .output()
        .unwrap();
    let text = format!("{}{}", String::from_utf8_lossy(&run.stdout), String::from_utf8_lossy(&run.stderr));
    (run, text)
}

/// A 2 MB cave has room for any test module.
#[test]
fn a_cave_with_room_passes_and_reports_free_bytes() {
    let root = tree("ok");
    let (run, text) = check(&root, &["--cave-size", "0x200000"]);
    let _ = std::fs::remove_dir_all(&root);
    assert!(run.status.success(), "{text}");
    assert!(text.contains("cave ok (release") && text.contains("free"), "{text}");
}

#[test]
fn an_overflow_fails_with_the_bytes_and_the_fix() {
    let root = tree("over");
    // dev: the C offset is 0x14E80; a cave of C offset + 16 bytes cannot hold a 4 KB table
    let (run, text) = check(&root, &["--dev", "--cave-size", "0x14E90"]);
    let _ = std::fs::remove_dir_all(&root);
    assert!(!run.status.success(), "{text}");
    assert_eq!(run.status.code(), Some(1), "{text}");
    assert!(text.contains("cave overflow (dev"), "{text}");
    assert!(text.contains("room 0x10 "), "{text}");
    assert!(text.contains("over by "), "{text}");
    assert!(text.contains("grow the cave in flavour.rs"), "{text}");
    assert!(text.contains("D-arch-13"), "{text}");
}

/// D-arch-238: telem, study, agent and guard are no flavours any more: the check and the image build both refuse the old flags (no alias).
#[test]
fn removed_flavour_flags_are_refused_with_exit_2() {
    let root = tree("removed");
    for flag in ["--telem", "--study", "--agent", "--guard"] {
        let (run, text) = check(&root, &[flag]);
        assert_eq!(run.status.code(), Some(2), "{flag}: {text}");
        assert!(text.contains(flag), "{flag}: {text}");
        let build = Command::new(env!("CARGO_BIN_EXE_h720-build")).args(["--root", root.to_str().unwrap(), "t1", flag]).output().unwrap();
        let text = String::from_utf8_lossy(&build.stderr);
        assert_eq!(build.status.code(), Some(2), "{flag}: {text}");
        assert!(text.contains(&format!("unrecognized arguments: {flag}")), "{flag}: {text}");
    }
    let _ = std::fs::remove_dir_all(&root);
}
