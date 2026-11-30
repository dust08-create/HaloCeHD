//! The analysis link (#116, #56 S4) on a temp tree with the real gcc and ld: a function nothing references is listed
//! in the discarded symbols, a function the assembly reaches only through an `OCC_` symbol (a global, a local, a data
//! object, and a bare name passed to a macro that builds `OCC_%2`) and what that function calls are not, and a HAL function nothing calls is listed (the archive is
//! linked whole). Nothing is stubbed: the tree is compiled and linked by `h720-build --gc-analysis`.
#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::Command;

fn put(root: &Path, rel: &str, text: &str) {
    let p = root.join(rel);
    std::fs::create_dir_all(p.parent().unwrap()).unwrap();
    std::fs::write(p, text).unwrap();
}

fn tree(tag: &str) -> PathBuf {
    let root = std::env::temp_dir().join(format!("gc-analysis-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    put(
        &root,
        "src/occ.c",
        "int g_used_by_asm = 3;\nint g_dead = 5;\n\
         static int called_by_c(void) { return 1; }\n\
         __attribute__((used)) static int local_for_asm(void) { return 7; }\n\
         int reached_by_asm(void) { return called_by_c(); }\n\
         int unreferenced_fn(void) { return 2; }\n\
         int bare_macro_only(void) { return 3; }\n\
         int inl_callee(int x) { return x * 3 + 1; }\n\
         int inl_caller(int x) { return inl_callee(x) + inl_callee(x + 1); }\n\
         #ifdef TELEM\nint telem_only_dead(void) { return 9; }\n#endif\n",
    );
    put(&root, "src/features/shadows.c", "int shadow_dead(void) { return 1; }\n");
    put(&root, "src/hal/rt.c", "int hal_rt_dead(void) { return 4; }\n");
    put(&root, "src/hal/scis.c", "int hal_scis_dead(void) { return 5; }\n");
    put(&root, "src/hal/proj.c", "int hal_proj_dead(void) { return 6; }\n");
    put(&root, "src/hal/proj_tri.c", "int hal_proj_tri_dead(void) { return 8; }\n");
    put(
        &root,
        "src/halo720.asm",
        "%macro KCALL 2\ncall OCC_%2\n%endmacro\ncall OCC_reached_by_asm\ncall OCC_inl_caller\nmov eax, [OCC_g_used_by_asm]\ncall OCC_local_for_asm\nKCALL call, bare_macro_only\n; OCC_unreferenced_fn only in a comment\nOCC_OFF\n",
    );
    root
}

fn analysis(root: &Path, flags: &[&str]) -> Vec<String> {
    let out = root.join("gc.txt");
    let run = Command::new(env!("CARGO_BIN_EXE_h720-build"))
        .args(["--root", root.to_str().unwrap(), "--gc-analysis", out.to_str().unwrap()])
        .args(flags)
        .output()
        .unwrap();
    let text = format!("{}{}", String::from_utf8_lossy(&run.stdout), String::from_utf8_lossy(&run.stderr));
    assert!(run.status.success(), "{text}");
    let list: Vec<String> = std::fs::read_to_string(&out).unwrap().lines().map(str::to_owned).collect();
    let _ = std::fs::remove_dir_all(root);
    list
}

#[test]
fn unreferenced_is_listed_and_asm_reached_is_not() {
    let list = analysis(&tree("rel"), &[]);
    for dead in ["unreferenced_fn", "g_dead", "shadow_dead", "hal_rt_dead", "hal_scis_dead", "hal_proj_dead", "hal_proj_tri_dead"] {
        assert!(list.iter().any(|s| s == dead), "{dead} missing from {list:?}");
    }
    // #120: a function the compiler inlined into its live caller is reached, not dead (the analysis objects are built
    // with inlining and cloning off), and the defs list names what the flavour compiles
    for live in ["inl_caller", "inl_callee", "reached_by_asm", "called_by_c", "g_used_by_asm", "local_for_asm", "bare_macro_only"] {
        assert!(!list.iter().any(|s| s == live), "{live} is reached from the assembly but listed: {list:?}");
    }
    assert!(!list.iter().any(|s| s == "telem_only_dead"), "{list:?}");
    let mut sorted = list.clone();
    sorted.sort();
    sorted.dedup();
    assert_eq!(list, sorted, "sorted, one per line, no duplicates");
}

#[test]
fn the_flavour_selects_the_code() {
    let list = analysis(&tree("telem"), &["--telem"]);
    assert!(list.iter().any(|s| s == "telem_only_dead"), "{list:?}");
    assert!(list.iter().any(|s| s == "unreferenced_fn"), "{list:?}");
}

/// #121: the analysis row also writes `x.fnhash.txt`, the byte hash of every function; two functions of the same code
/// that call other targets share a hash, a function of other code does not.
#[test]
fn function_byte_hashes_are_written() {
    let root = tree("fnhash");
    let occ = root.join("src/occ.c");
    let mut src = std::fs::read_to_string(&occ).unwrap();
    src.push_str(
        "extern int ext_one(int); extern int ext_two(int);\n\
         int twin_a(int x) { int y = ext_one(x + 1); return y * 3 + x + 11; }\n\
         int twin_b(int x) { int y = ext_two(x + 1); return y * 3 + x + 11; }\n\
         int other_c(int x) { int y = ext_one(x + 1); return y * 7 + x + 11; }\n",
    );
    std::fs::write(&occ, src).unwrap();
    let out = root.join("x.gc.txt");
    let run = Command::new(env!("CARGO_BIN_EXE_h720-build"))
        .args(["--root", root.to_str().unwrap(), "--gc-analysis", out.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(run.status.success(), "{}", String::from_utf8_lossy(&run.stderr));
    let text = std::fs::read_to_string(root.join("x.fnhash.txt")).unwrap();
    let _ = std::fs::remove_dir_all(&root);
    let hash = |n: &str| {
        let l = text.lines().find(|l| l.split_whitespace().nth(2) == Some(n)).unwrap_or_else(|| panic!("{n} missing:\n{text}"));
        l.split_whitespace().next().unwrap().to_owned()
    };
    assert_eq!(hash("twin_a"), hash("twin_b"));
    assert_ne!(hash("twin_a"), hash("other_c"));
    assert!(text.lines().any(|l| l.ends_with(" reached_by_asm")), "{text}");
}
