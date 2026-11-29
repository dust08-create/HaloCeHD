//! The C module (was `tools/build_c.py`): compile src/occ.c (Pentium III: MMX + SSE1) and the strict layer objects
//! and link them flat at `OCC_VA` inside the cave -> `<gen>/occ.bin` + `<gen>/occ_syms.inc` (nasm equates
//! `OCC_<name>`). occ.c selects dev/ and playtest/ through build guards; release opens neither folder.
//! src/halo720.asm pads to `OCC_OFF` and incbins the blob. The gen dir is per run (`<t>/gen`; nasm runs in `<t>`
//! with `-I <t>/` first, so `gen/...` resolves there, never to src/gen).
//!
//! Layer contract: stock/ L0, hal/ L1 and features/ L3 use the strict flags; L0 is header-only. occ.c is one
//! translation unit with `CFLAGS`. Integer-only layers reject float / SIMD with `-mgeneral-regs-only`. Features
//! always link (the asm uses `OCC_` equates invisible to ld); the HAL objects form an archive, costing bytes only when
//! called.

use std::fmt::Write as _;
use std::path::Path;

use crate::fr;
use crate::proc::{Fail, Res, argv, check_call, check_output, hx};

pub const ORG: i64 = 0x3B_5000;
/// Release C offset: the smallest 64-byte-aligned gap after the asm part (O2).
pub const OCC_OFF: i64 = 0x1_78C0;
/// TELEM (ptagent included) C offset.
pub const OCC_OFF_DEBUG: i64 = 0x1_D000;
/// FLIGHTREC (telem) C offset.
pub const OCC_OFF_FR: i64 = 0x1_D000;
/// Playtest C offset; ptagent uses the TELEM offset.
pub const OCC_OFF_PT: i64 = 0x1_A000;
/// Study C offset; keeps 64-byte alignment.
pub const OCC_OFF_STUDY: i64 = 0x1_EB00;
/// The standalone builder's default room; the build passes the flavour's.
pub const OCC_MAX: i64 = 0x2_4000;

/// The C module's offset in the cave for a -D set (PTAGENT implies TELEM: `OCC_OFF_DEBUG`).
#[must_use]
pub fn occ_off<S: AsRef<str>>(defines: &[S]) -> i64 {
    let has = |d: &str| defines.iter().any(|x| x.as_ref() == d);
    if has("TICKSTUDY") {
        OCC_OFF_STUDY
    } else if has("FLIGHTREC") {
        OCC_OFF_FR
    } else if has("TELEM") {
        OCC_OFF_DEBUG
    } else if has("PLAYTEST") {
        OCC_OFF_PT
    } else {
        OCC_OFF
    }
}

/// The C flags of occ.c; `-Werror=frame-larger-than=4096` errors above 4 KB of stack frame in every flavour.
pub const CFLAGS: [&str; 20] = [
    "-m32",
    "-march=pentium3",
    "-mtune=pentium3",
    "-msse",
    "-mno-sse2",
    "-mfpmath=sse",
    "-O2",
    "-ffreestanding",
    "-fno-builtin",
    "-fno-pic",
    "-fno-pie",
    "-fno-stack-protector",
    "-fno-asynchronous-unwind-tables",
    "-fno-unwind-tables",
    "-fsingle-precision-constant",
    "-mstackrealign",
    "-fno-tree-loop-distribute-patterns",
    "-Wall",
    "-Wno-unused-variable",
    "-Werror=frame-larger-than=4096",
];
/// Flags clang does not take.
pub const GCC_ONLY: [&str; 2] = ["-fsingle-precision-constant", "-fno-tree-loop-distribute-patterns"];
/// The strict flags of the layer objects.
pub const STRICT: [&str; 8] =
    ["-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-Wswitch-enum", "-Wshadow", "-Wstrict-prototypes"];
pub const FEATURE_SRC: [&str; 1] = ["src/features/shadows.c"];
pub const HAL_SRC: [&str; 4] = ["src/hal/rt.c", "src/hal/scis.c", "src/hal/proj.c", "src/hal/proj_tri.c"];
/// Integer-only layer sources (`-mgeneral-regs-only`).
pub const INT_ONLY: [&str; 2] = ["src/hal/rt.c", "src/hal/scis.c"];
/// The occ.c translation unit.
pub const OCC_SRC: &str = "src/occ.c";

/// `LAYER_SRC = FEATURE_SRC + HAL_SRC`.
#[must_use]
pub fn layer_src() -> Vec<&'static str> {
    FEATURE_SRC.iter().chain(&HAL_SRC).copied().collect()
}

/// The compiler and the legacy compiler-matrix environment: `H720_CC` (gcc, default, or clang), `H720_COPT`
/// (default -O2), `H720_CEXTRA` / `H720_LDEXTRA` (extra flags, e.g. -ffunction-sections / --gc-sections).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Toolchain {
    pub cc: String,
    pub copt: String,
    pub cextra: Vec<String>,
    pub ldextra: Vec<String>,
}

impl Toolchain {
    /// From the environment, as `tools/build_c.py` read it at import.
    #[must_use]
    pub fn from_env() -> Self {
        let var = |k: &str, d: &str| std::env::var(k).unwrap_or_else(|_| d.to_owned());
        let words = |k: &str| var(k, "").split_whitespace().map(str::to_owned).collect();
        Toolchain { cc: var("H720_CC", "gcc"), copt: var("H720_COPT", "-O2"), cextra: words("H720_CEXTRA"), ldextra: words("H720_LDEXTRA") }
    }

    /// `cflags(opt)`: an explicit level replaces -O2 and also wins over an optimization in the extra flags; clang
    /// drops [`GCC_ONLY`] and targets i386 ELF.
    #[must_use]
    pub fn cflags(&self, opt: Option<&str>) -> Vec<String> {
        let opt = opt.filter(|o| !o.is_empty());
        let mut f: Vec<String> = CFLAGS
            .iter()
            .map(|x| if *x == "-O2" { opt.map_or_else(|| self.copt.clone(), |o| format!("-{o}")) } else { (*x).to_owned() })
            .collect();
        if self.cc.starts_with("clang") {
            f.retain(|x| !GCC_ONLY.contains(&x.as_str()));
            f.extend(["--target=i386-unknown-none-elf".to_owned(), "-Wno-unknown-pragmas".to_owned()]);
        }
        f.extend(self.cextra.iter().filter(|x| opt.is_none() || !x.starts_with("-O")).cloned());
        f
    }

    /// `layer_flags(rel, defines, opt)`: the compiler argv of one layer source up to (without) `-c`.
    #[must_use]
    pub fn layer_flags<S: AsRef<str>>(&self, root: &str, rel: &str, defines: &[S], opt: Option<&str>) -> Vec<String> {
        let mut f = vec![self.cc.clone()];
        f.extend(self.cflags(opt).into_iter().filter(|x| x != "-Wall" && x != "-Wno-unused-variable"));
        f.extend(STRICT.iter().map(|s| (*s).to_owned()));
        if INT_ONLY.contains(&rel) {
            f.push("-mgeneral-regs-only".into());
        }
        f.extend(defines.iter().map(|d| format!("-D{}", d.as_ref())));
        f.extend(["-I".to_owned(), join(root, "src")]);
        f
    }
}

/// `os.path.join(a, b)` for a relative `b`.
#[must_use]
pub fn join(a: &str, b: &str) -> String {
    if a.is_empty() || a.ends_with('/') { format!("{a}{b}") } else { format!("{a}/{b}") }
}

fn write(path: &str, text: &str) -> Res<()> {
    std::fs::write(path, text).map_err(|e| Fail::os(&e, path))
}

/// The feature objects and the HAL archive: the ld inputs after occ.o.
fn layer_objects(tc: &Toolchain, root: &str, gdir: &str, defines: &[String], opt: Option<&str>) -> Res<Vec<String>> {
    let (mut objs, mut hal) = (Vec::new(), Vec::new());
    for rel in layer_src() {
        let stem = rel.replace('/', "_");
        let o = join(gdir, &format!("{}.o", &stem[..stem.len() - 2]));
        let mut cmd = tc.layer_flags(root, rel, defines, opt);
        cmd.extend(["-c".to_owned(), join(root, rel), "-o".to_owned(), o.clone()]);
        check_call(&cmd, None)?;
        if HAL_SRC.contains(&rel) { hal.push(o) } else { objs.push(o) }
    }
    let lib = join(gdir, "libhal.a");
    if Path::new(&lib).exists() {
        std::fs::remove_file(&lib).map_err(|e| Fail::os(&e, &lib))?;
    }
    let mut ar = argv(&["ar", "rcs", &lib]);
    ar.extend(hal);
    check_call(&ar, None)?;
    objs.push(lib);
    Ok(objs)
}

/// The `occ_syms.inc` equates from `nm` output (the first line names the old builder: the `.syms` file the build
/// installs is this text, kept byte for byte).
#[must_use]
pub fn syms_inc(off: i64, va: i64, size: i64, nm: &str) -> String {
    let mut s =
        format!("; generated by tools/build_c.py\nOCC_OFF equ 0x{}\nOCC_VA equ 0x{}\nOCC_SIZE equ 0x{}\n", hx(off), hx(va), hx(size));
    for l in nm.split('\n') {
        let b = l.as_bytes();
        let addr_ok =
            b.len() > 11 && b[..8].iter().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(c)) && b[8] == b' ' && b[10] == b' ';
        if !addr_ok || !b"TtDdBbRr".contains(&b[9]) {
            continue;
        }
        let name = &l[11..];
        if !name.is_empty() && name.chars().all(|c| c.is_alphanumeric() || c == '_') && !name.starts_with('.') {
            let _ = writeln!(s, "OCC_{name} equ 0x{}", &l[..8]);
        }
    }
    s
}

/// `build(gen, src, defines, max_size, opt)`: occ.bin and its size.
///
/// # Errors
/// A tool fails, the GUARD object has no data sections, or the blob is larger than `max_size` (`occ.bin too big`).
pub fn build(tc: &Toolchain, root: &str, gdir: &str, defines: &[String], max_size: i64, opt: Option<&str>) -> Res<(String, i64)> {
    let off = occ_off(defines);
    let va = ORG + off;
    std::fs::create_dir_all(gdir).map_err(|e| Fail::os(&e, gdir))?;
    let has = |d: &str| defines.iter().any(|x| x == d);
    if has("FLIGHTREC") {
        write(&join(gdir, "fr_imports.h"), &fr::imports_header())?;
    }
    let (o, elf, binf, ld) = (join(gdir, "occ.o"), join(gdir, "occ.elf"), join(gdir, "occ.bin"), join(gdir, "occ.ld"));
    write(
        &ld,
        &format!(
            "SECTIONS {{ . = 0x{}; .all : {{ *(.text*) *(.rodata*) *(.data*) *(.bss*) *(COMMON) }} /DISCARD/ : {{ *(.comment) *(.note*) *(.eh_frame*) }} }}\n",
            hx(va)
        ),
    )?;
    let mut cc = vec![tc.cc.clone()];
    cc.extend(tc.cflags(opt));
    if has("GUARD") {
        cc.push("-fdata-sections".into());
    }
    cc.extend(defines.iter().map(|d| format!("-D{d}")));
    cc.extend(["-I".to_owned(), gdir.to_owned(), "-c".to_owned(), join(root, OCC_SRC), "-o".to_owned(), o.clone()]);
    check_call(&cc, None)?;
    if has("GUARD") {
        write(&ld, &fr::linker(va, &o)?)?;
    }
    let lay = layer_objects(tc, root, gdir, defines, opt)?;
    let mut link = argv(&["ld", "-m", "elf_i386"]);
    link.extend(tc.ldextra.iter().cloned());
    link.extend(["-T".to_owned(), ld, "-o".to_owned(), elf.clone(), o]);
    link.extend(lay);
    check_call(&link, None)?;
    check_call(&argv(&["objcopy", "-O", "binary", "--set-section-flags", ".all=alloc,load,contents", &elf, &binf]), None)?;
    let blob = std::fs::metadata(&binf).map_err(|e| Fail::os(&e, &binf))?.len();
    let blob = i64::try_from(blob).unwrap_or(i64::MAX);
    if blob > max_size {
        return Err(Fail::exit(format!("occ.bin too big: 0x{} > 0x{} (grow --cave-size)", hx(blob), hx(max_size))));
    }
    let nm = check_output(&argv(&["nm", &elf]))?;
    write(&join(gdir, "occ_syms.inc"), &syms_inc(off, va, blob, &nm))?;
    Ok((binf, blob))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tc(copt: &str, cextra: &[&str]) -> Toolchain {
        Toolchain { cc: "gcc".into(), copt: copt.into(), cextra: argv(cextra), ldextra: vec![] }
    }

    /// `tests/test_build.py` `test_default_compiler_flags_unchanged` (the flags half).
    #[test]
    fn default_compiler_flags_unchanged() {
        assert_eq!(tc("-O2", &[]).cflags(None), argv(&CFLAGS));
    }

    /// `tests/test_build.py` `test_explicit_level_wins_and_keeps_p3_flags` (the flags half).
    #[test]
    fn explicit_level_wins_and_keeps_p3_flags() {
        let t = tc("-Os", &["-O1", "-g"]);
        for opt in crate::flavour::OPT_LEVELS {
            let flags = t.cflags(Some(opt));
            assert_eq!(flags.iter().filter(|f| f.starts_with("-O")).cloned().collect::<Vec<_>>(), [format!("-{opt}")]);
            for flag in ["-march=pentium3", "-mtune=pentium3", "-msse", "-mno-sse2", "-g"] {
                assert!(flags.iter().any(|f| f == flag), "{flag}");
            }
        }
        // no explicit level: the environment's level and its extra -O both stay (the legacy matrix)
        assert_eq!(t.cflags(None).iter().filter(|f| f.starts_with("-O")).count(), 2);
    }

    #[test]
    fn clang_and_layer_flags() {
        let c = Toolchain { cc: "clang".into(), ..tc("-O2", &[]) };
        let f = c.cflags(None);
        assert!(!f.iter().any(|x| GCC_ONLY.contains(&x.as_str())));
        assert!(f.ends_with(&argv(&["--target=i386-unknown-none-elf", "-Wno-unknown-pragmas"])));
        let l = tc("-O2", &[]).layer_flags("/r", "src/hal/rt.c", &["TELEM"], Some("O3"));
        assert_eq!(l[0], "gcc");
        assert_eq!(l.iter().filter(|x| *x == "-Wall").count(), 1, "only STRICT's -Wall");
        assert!(!l.iter().any(|x| x == "-Wno-unused-variable"));
        assert!(l.ends_with(&argv(&["-mgeneral-regs-only", "-DTELEM", "-I", "/r/src"])));
        assert!(l.iter().any(|x| x == "-O3"));
        assert_eq!(layer_src(), ["src/features/shadows.c", "src/hal/rt.c", "src/hal/scis.c", "src/hal/proj.c", "src/hal/proj_tri.c"]);
    }

    #[test]
    fn offsets_and_symbols() {
        assert_eq!(occ_off::<&str>(&[]), OCC_OFF);
        assert_eq!(occ_off(&["TELEM", "PLAYTEST", "PTAGENT"]), OCC_OFF_DEBUG);
        assert_eq!(occ_off(&["TELEM", "FLIGHTREC", "TICKSTUDY"]), OCC_OFF_STUDY);
        assert_eq!(occ_off(&["PLAYTEST"]), OCC_OFF_PT);
        let s = syms_inc(
            0x178c0,
            0x3c_c8c0,
            0x100,
            "003cc8c0 T occ_init\n003cc900 t .Lx\n003cc904 b g_buf\n003cc908 U ext\n0003cc90 T short\n",
        );
        assert_eq!(
            s,
            "; generated by tools/build_c.py\nOCC_OFF equ 0x178c0\nOCC_VA equ 0x3cc8c0\nOCC_SIZE equ 0x100\nOCC_occ_init equ 0x003cc8c0\nOCC_g_buf equ 0x003cc904\nOCC_short equ 0x0003cc90\n"
        );
    }
}
