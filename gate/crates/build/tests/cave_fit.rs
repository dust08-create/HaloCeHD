//! `h720-build --cave-fit` (#372) with the real gcc, ld and nasm: the figure it prints for a flavour is the one the image
//! build prints for the same tree (both run `image::assemble_cave`), and a cave smaller than the asm part fails with a
//! negative free count. Nothing is stubbed.
#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::{Command, Output};

fn put(root: &Path, rel: &str, text: &str) {
    let p = root.join(rel);
    std::fs::create_dir_all(p.parent().unwrap()).unwrap();
    std::fs::write(p, text).unwrap();
}

fn run(args: &[&str]) -> (Output, String) {
    let out = Command::new(env!("CARGO_BIN_EXE_h720-build")).args(args).output().unwrap();
    let text = format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
    (out, text)
}

/// The `used 0x../size 0x..` of a fit line `cave release: size 0x6f000, used 0x6d200, free 7680 B`.
fn fit_figures(text: &str) -> Option<(String, String)> {
    let l = text.lines().find(|l| l.starts_with("cave release: size "))?;
    let w: Vec<&str> = l.split([' ', ',']).collect();
    let after = |k: &str| w.iter().position(|x| *x == k).and_then(|i| w.get(i + 1)).map(|s| (*s).to_owned());
    Some((after("size")?, after("used")?))
}

/// The static figure of the release flavour equals the full build's `cave 0xUSED/0xSIZE bytes used` for the same tree.
#[test]
fn the_static_figure_equals_the_full_builds() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    if !root.join("base/defaultHaloCE.xbe").is_file() || !root.join("src/halo720.asm").is_file() {
        eprintln!("skipped: no base xbe or product source in this tree");
        return;
    }
    let root_s = root.to_str().unwrap();
    let out = std::env::temp_dir().join(format!("cave-fit-real-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&out);
    std::fs::create_dir_all(&out).unwrap();
    let xbe = out.join("gate-rel.xbe");
    let (fit, fit_text) = run(&["--root", root_s, "--cave-fit", "gate-rel"]);
    assert!(fit.status.success(), "{fit_text}");
    let (size, used) = fit_figures(&fit_text).unwrap_or_else(|| panic!("no fit line: {fit_text}"));
    let (full, full_text) = run(&["--root", root_s, "gate-rel", "--out", xbe.to_str().unwrap(), "--dirty", "--force"]);
    assert!(full.status.success(), "{full_text}");
    let want = format!("cave {used}/{size} bytes used");
    assert!(full_text.contains(&want), "the build did not print `{want}`:\n{full_text}");
    let _ = std::fs::remove_dir_all(&out);
}

/// A cave smaller than the asm part: exit 1, the line with negative free bytes and the D-arch-13 fix.
#[test]
fn a_negative_free_fails() {
    let root: PathBuf = std::env::temp_dir().join(format!("cave-fit-neg-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    put(&root, "src/occ.c", "int g_buf[1024] = {1};\nint reached(int x) { return g_buf[x & 1023] + 1; }\n");
    put(&root, "src/features/shadows.c", "int shadow_fn(void) { return 1; }\n");
    for f in ["rt", "scis", "proj", "proj_tri"] {
        put(&root, &format!("src/hal/{f}.c"), &format!("int hal_{f}(void) {{ return 4; }}\n"));
    }
    put(&root, "src/halo720.asm", "%include \"gen/occ_syms.inc\"\ncall OCC_reached\ntimes 0x20000 db 0\n");
    let (fit, text) = run(&["--root", root.to_str().unwrap(), "--cave-fit", "t", "--cave-size", "0x18000"]);
    assert_eq!(fit.status.code(), Some(1), "{text}");
    assert!(text.contains("cave release: size 0x18000, used 0x20003, free -"), "{text}");
    assert!(text.contains("grow the cave in flavour.rs"), "{text}");
    let (ok, text) = run(&["--root", root.to_str().unwrap(), "--cave-fit", "t", "--cave-size", "0x30000"]);
    assert!(ok.status.success(), "{text}");
    assert!(text.contains("cave release: size 0x30000, used 0x20003, free 65533 B"), "{text}");
    let _ = std::fs::remove_dir_all(&root);
}
