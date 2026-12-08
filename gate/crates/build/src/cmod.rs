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

use std::collections::BTreeSet;
use std::fmt::Write as _;
use std::path::Path;

use crate::fr;
use crate::proc::{Fail, Res, check_call, check_output, hx, with_tool};

pub const ORG: i64 = 0x3B_5000;
/// Release C offset: 64-byte aligned, after the asm part (O2); S5b (#350) took 0x100 back when the stats asm shrank (release, playtest, telem, ptagent: asm -304 B; study keeps 0x1C800: the `cave_check` test pins it); #397 (the fb pool, resolution state and loading override moved to C) lowered every offset by the asm shrink rounded down to 64 B (release / playtest / ptagent 0x1C0, telem 0x240, study 0x240; each keeps 0x2CC to 0x818 B of asm free), and the `cave_check` pin followed to 0x1C5C0; #403 (the resolve surface, per-frame resolve, 1x composite and tiling patch moved to C: asm -2160 B release / playtest / ptagent, -2208 B telem) lowered them again by 0x840 (telem 0x880; study follows the playtest ones), the pin to 0x1BD80; #404 (flare visibility moved to C: asm -948 B release, -984 B playtest / ptagent, -1020 B telem) lowered release by 0x380 and the others by 0x3C0, the pin to 0x1B9C0; #411 (the ui registry and settings moved to `src/ui_opts.c`: asm about -13 KB) lowered every offset by 0x3300, the pin to 0x186C0; #412 (the menu injection moved to `src/ui_inject.c`: asm -3712 B release / telem / study / ptagent, -3728 B playtest) lowered every offset by 0xE80, the pin to 0x17840; #408 (the hybrid UI state moved to `src/gpu_hybrid.c`: asm -864 B release, -880 B telem) lowered every offset by 0x340, the pin to 0x17500. #413 (the menu events and the AA skip moved to `src/ui_menu.c`: asm -848 B release / telem / ptagent, -832 B playtest, -864 B study) lowered the merged offsets again (release / playtest 0x400, telem / study / ptagent 0x440: the merged asm shrank by 1024 B release / playtest, 1104 to 1116 B the others, each keeps its asm-free margin), the pin to 0x170C0. #409 (the hybrid temp, render-to-temp and upscale moved to `src/gpu_hybrid.c`, `hy_direct` and the swizzled temp deleted: asm -3024 B release / playtest, -3008 B telem / study / ptagent) lowered every offset by 0xBC0, the pin to 0x16510. Re-derived after the merge of main b5e7edef (#503, #512, #488) from the merged asm sizes (release 0xFF04, playtest 0x11A5C, telem 0x1482C, study 0x15F3C, ptagent 0x145D0; main's #512 / #503 changes moved them by 0 to 0x14 B, under one 64 B step): each offset is main's minus 0xBC0, 64-byte aligned, the asm free 0x364 to 0x8B0 (release 0x3FC, playtest 0x364, telem 0x594, study 0x5C4, ptagent 0x8B0). #606 (the culler's window / frame glue moved to `src/occ_cull.c`, the gocc study deleted: asm -824 B release, -832 B playtest, -1440 B telem, -1376 B ptagent) lowered release by 0x300, playtest by 0x340, telem (FLIGHTREC) by 0x580 and the TELEM offset by 0x540; study is not rebuilt in the gate and keeps 0x16500 (the `cave_check` pin).
pub const OCC_OFF: i64 = 0x1_0000;
/// TELEM (ptagent included) C offset.
pub const OCC_OFF_DEBUG: i64 = 0x1_4940;
/// FLIGHTREC (telem) C offset.
pub const OCC_OFF_FR: i64 = 0x1_4840;
/// Playtest C offset; ptagent uses the TELEM offset.
pub const OCC_OFF_PT: i64 = 0x1_1A80;
/// Study C offset; keeps 64-byte alignment.
pub const OCC_OFF_STUDY: i64 = 0x1_6500;
/// The cave offsets this binary was compiled with, by constant name.
pub const COMPILED_OFFSETS: [(&str, i64); 5] =
    [("OCC_OFF", OCC_OFF), ("OCC_OFF_DEBUG", OCC_OFF_DEBUG), ("OCC_OFF_FR", OCC_OFF_FR), ("OCC_OFF_PT", OCC_OFF_PT), ("OCC_OFF_STUDY", OCC_OFF_STUDY)];

/// `Ok` when every `pub const OCC_OFF*: i64 = 0x...;` line of `src` (a `cmod.rs` text) equals what this binary was
/// compiled with; `Err` is the one-line refusal (#488). Cargo's mtime check missed a merged `cmod.rs` on `OneDrive` and
/// the stale binary built main's offset; this compares content at run time, so it cannot go stale itself.
///
/// # Errors
/// A constant differs, or is missing from `src`.
pub fn check_offsets(src: &str) -> Result<(), String> {
    let found = |name: &str| -> Option<i64> {
        let pre = format!("pub const {name}: i64 = ");
        let v = src.lines().find_map(|l| l.strip_prefix(pre.as_str()))?.trim_end_matches(';').replace('_', "");
        i64::from_str_radix(v.strip_prefix("0x")?, 16).ok()
    };
    for (name, built) in COMPILED_OFFSETS {
        match found(name) {
            Some(s) if s == built => {}
            Some(s) => {
                return Err(format!(
                    "h720-build is STALE: it was compiled with {name} = 0x{built:X} but gate/crates/build/src/cmod.rs now says 0x{s:X} \
                    (cargo missed the change). Fix: `touch gate/crates/build/src/cmod.rs` and re-run."
                ));
            }
            None => return Err(format!("h720-build: cannot read {name} from gate/crates/build/src/cmod.rs; rebuild h720-build")),
        }
    }
    Ok(())
}

/// [`check_offsets`] on the `cmod.rs` of the tree `root`; a root without that file (a stripped tree) is not checked.
///
/// # Errors
/// See [`check_offsets`].
pub fn check_fresh(root: &str) -> Result<(), String> {
    match std::fs::read_to_string(Path::new(root).join("gate/crates/build/src/cmod.rs")) {
        Ok(src) => check_offsets(&src),
        Err(_) => Ok(()),
    }
}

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
        Toolchain { cc: crate::proc::tool("cc"), copt: var("H720_COPT", "-O2"), cextra: words("H720_CEXTRA"), ldextra: words("H720_LDEXTRA") }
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
    let mut ar = with_tool("ar", &["rcs", &lib]);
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
    for l in nm.lines() {
        // (`lines` also drops the `\r` of Windows tools; `split('\n')` left it on every name)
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
    let mut link = with_tool("ld", &["-m", "elf_i386"]);
    link.extend(tc.ldextra.iter().cloned());
    link.extend(["-T".to_owned(), ld, "-o".to_owned(), elf.clone(), o]);
    link.extend(lay);
    check_call(&link, None)?;
    check_call(&with_tool("objcopy", &["-O", "binary", "--set-section-flags", ".all=alloc,load,contents", &elf, &binf]), None)?;
    let blob = std::fs::metadata(&binf).map_err(|e| Fail::os(&e, &binf))?.len();
    let blob = i64::try_from(blob).unwrap_or(i64::MAX);
    if blob > max_size {
        return Err(Fail::exit(format!("occ.bin too big: 0x{} > 0x{} (grow --cave-size)", hx(blob), hx(max_size))));
    }
    let nm = check_output(&with_tool("nm", &[&elf]))?;
    write(&join(gdir, "occ_syms.inc"), &syms_inc(off, va, blob, &nm))?;
    Ok((binf, blob))
}

/// Every identifier the assembly under `<root>/src` mentions (`*.asm`, `*.inc`; comments cut at `;`; `src/gen`
/// skipped), plus `x` for each `OCC_x`: the roots of [`analysis`]. A bare name counts because a macro argument reaches
/// the symbol through `OCC_%N` (`FR_KCALL call, KIMP_X, fr_pool_free`). Names that are no C symbol are dropped there.
/// An over-approximation by design: it can miss dead code, never name code the assembly reaches.
///
/// # Errors
/// A directory or file cannot be read.
pub fn asm_refs(root: &str) -> Res<BTreeSet<String>> {
    fn walk(dir: &Path, out: &mut BTreeSet<String>) -> Res<()> {
        let rd = std::fs::read_dir(dir).map_err(|e| Fail::os(&e, &dir.to_string_lossy()))?;
        let mut ents: Vec<_> = rd.flatten().collect();
        ents.sort_by_key(std::fs::DirEntry::file_name);
        for e in ents {
            let p = e.path();
            if p.is_dir() {
                if e.file_name() != "gen" {
                    walk(&p, out)?;
                }
            } else if matches!(p.extension().and_then(|x| x.to_str()), Some("asm" | "inc")) {
                let text = std::fs::read_to_string(&p).map_err(|e| Fail::os(&e, &p.to_string_lossy()))?;
                for line in text.lines() {
                    let code = line.split(';').next().unwrap_or("");
                    for w in code.split(|c: char| !(c.is_ascii_alphanumeric() || c == '_')).filter(|w| !w.is_empty()) {
                        out.insert(w.to_owned());
                        if let Some(x) = w.strip_prefix("OCC_").filter(|x| !x.is_empty()) {
                            out.insert(x.to_owned());
                        }
                    }
                }
            }
        }
        Ok(())
    }
    let mut out = BTreeSet::new();
    walk(&Path::new(root).join("src"), &mut out)?;
    Ok(out)
}
/// One defined symbol of an object: (name, global, input section).
type Def = (String, bool, String);

/// The defined symbols of `nm -f sysv` text (`name |value|class|type|size|line|section`): functions, objects and
/// untyped labels, not section or file symbols.
#[must_use]
pub fn defined_symbols(nm: &str) -> Vec<Def> {
    let mut out = Vec::new();
    for l in nm.lines() {
        let f: Vec<&str> = l.split('|').map(str::trim).collect();
        let [name, _, class, kind, _, _, section] = f[..] else { continue };
        if name.is_empty() || name.starts_with('.') || matches!(kind, "SECTION" | "FILE") || section.is_empty() || section.starts_with('*')
        {
            continue;
        }
        let c = class.chars().next().unwrap_or('?');
        if "TDBRWVtdbrwv".contains(c) {
            out.push((name.to_owned(), c.is_ascii_uppercase(), section.to_owned()));
        }
    }
    out
}

/// The symbol a discarded input section `.text.foo` / `.data.rel.local.foo` / `.bss.foo.0` held (`foo`), None for
/// a section that names no symbol (`.text`, `.rodata.str1.1`, `.rodata.cst16`).
#[must_use]
pub fn section_symbol(section: &str) -> Option<String> {
    let s = section.strip_prefix('.')?;
    let kinds = [
        "text.unlikely.",
        "text.startup.",
        "text.hot.",
        "text.exit.",
        "text.",
        "rodata.",
        "data.rel.ro.local.",
        "data.rel.ro.",
        "data.rel.local.",
        "data.rel.",
        "data.",
        "bss.",
    ];
    let rest = kinds.iter().find_map(|p| s.strip_prefix(p))?;
    let pool = |x: &str| {
        ["str", "cst"].iter().any(|p| {
            x.strip_prefix(p).is_some_and(|d| {
                let mut it = d.split('.');
                it.next().is_some_and(|a| !a.is_empty() && a.bytes().all(|c| c.is_ascii_digit()))
                    && it.all(|a| a.bytes().all(|c| c.is_ascii_digit()))
            })
        })
    };
    (!rest.is_empty() && !pool(rest)).then(|| rest.to_owned())
}

/// The symbols behind each `removing unused section '<name>' in file '<file>'` line of `ld --print-gc-sections`.
#[must_use]
pub fn gc_symbols(ld_text: &str) -> BTreeSet<String> {
    ld_text
        .lines()
        .filter_map(|l| {
            let r = l.split_once("removing unused section '")?.1;
            section_symbol(r.split_once('\'')?.0)
        })
        .collect()
}

/// The compile flags of the analysis objects that keep every function whole (see [`analysis`]); `-fno-ipa-icf` because
/// identical-code folding would merge two functions into one symbol. With inlining off the compiler can see that a
/// small callee writes nothing and drop the code after the call (a shadow batch path was cut after `shb_x_walk`), so the
/// interprocedural reference, purity and mod/ref analyses are off too: the objects hold every call the source has.
const NO_FOLD: [&str; 11] = [
    "-fno-ipa-reference",
    "-fno-ipa-pure-const",
    "-fno-ipa-modref",
    "-fno-inline",
    "-fno-inline-functions",
    "-fno-inline-small-functions",
    "-fno-inline-functions-called-once",
    "-fno-partial-inlining",
    "-fno-ipa-sra",
    "-fno-ipa-cp",
    "-fno-ipa-icf",
];

/// The analysis link (#116, #56 S4), never shipped: the code of one flavour linked as [`build`] links it, but compiled
/// with `-ffunction-sections -fdata-sections` and linked with `--gc-sections --print-gc-sections`, to list what no
/// root reaches. Roots are every C symbol whose name the assembly mentions, bare or as `OCC_<x>` ([`asm_refs`]; the
/// equates are invisible to ld): a global is a `-u x`, a local is a `KEEP` of its section in the script. The HAL archive is linked whole, so a function of
/// a HAL object nothing calls is listed too. The assembly is read for every flavour, so a symbol that only another
/// flavour's `%if` branch uses stays a root: the list can only miss dead code, never name live code. No entry
/// symbol: the real link has none either.
///
/// Returns the sorted symbols whose sections were discarded, and the sorted symbols the flavour compiles at all (every
/// defined symbol, by name and by section name: #120, the `dead` check tells "reached here" from "not compiled here").
///
/// # Errors
/// A tool fails or the assembly cannot be read.
pub fn analysis(tc: &Toolchain, root: &str, gdir: &str, defines: &[String], opt: Option<&str>) -> Res<(Vec<String>, Vec<String>)> {
    std::fs::create_dir_all(gdir).map_err(|e| Fail::os(&e, gdir))?;
    if defines.iter().any(|d| d == "FLIGHTREC") {
        write(&join(gdir, "fr_imports.h"), &fr::imports_header())?;
    }
    let mut tc = tc.clone();
    tc.cextra.extend(["-ffunction-sections".to_owned(), "-fdata-sections".to_owned()]);
    // #120: no inlining and no IPA cloning, so a function the compiler folded into its caller (or cloned as `.part.N`) keeps
    // its own section and a call edge, and is not listed as dead; analysis objects only, the shipped link is unchanged
    tc.cextra.extend(NO_FOLD.iter().map(|f| (*f).to_owned()));
    let (o, elf) = (join(gdir, "occ.o"), join(gdir, "occ.elf"));
    let mut cc = vec![tc.cc.clone()];
    cc.extend(tc.cflags(opt));
    cc.extend(defines.iter().map(|d| format!("-D{d}")));
    cc.extend(["-I".to_owned(), gdir.to_owned(), "-c".to_owned(), join(root, OCC_SRC), "-o".to_owned(), o.clone()]);
    check_call(&cc, None)?;
    let mut lay = layer_objects(&tc, root, gdir, defines, opt)?;
    let lib = lay.pop().unwrap_or_default();
    let mut nm = with_tool("nm", &["-f", "sysv", "--defined-only", &o, &lib]);
    nm.extend(lay.iter().cloned());
    let defs = defined_symbols(&check_output(&nm)?);
    let refs = asm_refs(root)?;
    let (mut globals, mut keep) = (BTreeSet::new(), BTreeSet::new());
    for (name, global, section) in &defs {
        if refs.contains(name) {
            if *global {
                globals.insert(name.clone());
            } else {
                keep.insert(section.clone());
            }
        }
    }
    let ld = join(gdir, "occ.ld");
    let kept = keep.iter().fold(String::new(), |mut k, s| {
        let _ = write!(k, "KEEP(*({s})) ");
        k
    });
    let va = ORG + occ_off(defines);
    write(
        &ld,
        &format!(
            "SECTIONS {{ . = 0x{}; .all : {{ {kept}*(.text*) *(.rodata*) *(.data*) *(.bss*) *(COMMON) }} /DISCARD/ : {{ *(.comment) *(.note*) *(.eh_frame*) }} }}\n",
            hx(va)
        ),
    )?;
    let mut link = with_tool("ld", &["-m", "elf_i386", "--gc-sections", "--print-gc-sections"]);
    link.extend(tc.ldextra.iter().cloned());
    for g in &globals {
        link.extend(["-u".to_owned(), g.clone()]);
    }
    link.extend(["-T".to_owned(), ld, "-o".to_owned(), elf, o]);
    link.extend(lay);
    link.extend(["--whole-archive".to_owned(), lib, "--no-whole-archive".to_owned()]);
    let out = std::process::Command::new(&link[0])
        .args(&link[1..])
        .stdin(std::process::Stdio::null())
        .output()
        .map_err(|e| Fail::os(&e, &link[0]))?;
    let text = format!("{}\n{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
    if !out.status.success() {
        return Err(Fail::exit(format!("analysis link failed ({}): {}", out.status, text.trim())));
    }
    let compiled: BTreeSet<String> =
        defs.iter().flat_map(|(name, _, section)| [Some(name.clone()), section_symbol(section)]).flatten().collect();
    // a name several objects define (a `static inline` helper of a header, compiled into each user with inlining off) is
    // dead only when every copy was discarded: one live copy keeps the name out of the list
    let mut copies: std::collections::BTreeMap<String, usize> = std::collections::BTreeMap::new();
    for (_, _, section) in &defs {
        if let Some(s) = section_symbol(section) {
            *copies.entry(s).or_default() += 1;
        }
    }
    let gc: BTreeSet<String> =
        gc_counts(&text).into_iter().filter(|(s, n)| *n >= copies.get(s).copied().unwrap_or(0)).map(|(s, _)| s).collect();
    let gc = gc.iter().filter(|x| !clone_kept(x, &compiled, &gc)).cloned().collect();
    Ok((gc, compiled.into_iter().collect()))
}

/// How many discarded sections name each symbol (`ld --print-gc-sections` text).
fn gc_counts(ld_text: &str) -> std::collections::BTreeMap<String, usize> {
    let mut out = std::collections::BTreeMap::new();
    for l in ld_text.lines() {
        if let Some(s) =
            l.split_once("removing unused section '").and_then(|(_, r)| r.split_once('\'')).and_then(|(s, _)| section_symbol(s))
        {
            *out.entry(s).or_default() += 1;
        }
    }
    out
}

/// Whether a compiler clone of `x` (`x.part.N`, `x.isra.N`, `x.constprop.N`, `x.cold`) is linked: the wrapper `x` was
/// discarded but the code is reached through its clone, so `x` is not dead (#120 safety net; the analysis objects are
/// built with cloning off, so this should not fire).
fn clone_kept(x: &str, compiled: &BTreeSet<String>, gc: &BTreeSet<String>) -> bool {
    let p = format!("{x}.");
    compiled.range(p.clone()..).take_while(|c| c.starts_with(&p)).any(|c| {
        let r = &c[p.len()..];
        ["part.", "isra.", "constprop."].iter().any(|k| r.starts_with(k)) || r == "cold"
    } && !gc.contains(c.as_str()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::proc::argv;

    #[test]
    fn gc_section_names() {
        assert_eq!(section_symbol(".text.foo").as_deref(), Some("foo"));
        assert_eq!(section_symbol(".text.unlikely.foo.cold").as_deref(), Some("foo.cold"));
        assert_eq!(section_symbol(".data.rel.local.tab").as_deref(), Some("tab"));
        assert_eq!(section_symbol(".bss.g_x.0").as_deref(), Some("g_x.0"));
        for none in [".text", ".rodata", ".rodata.str1.1", ".rodata.cst16", ".rodata.cst4", ".comment", "text.x"] {
            assert_eq!(section_symbol(none), None, "{none}");
        }
        assert_eq!(section_symbol(".rodata.str1x").as_deref(), Some("str1x"));
        let ld = "ld: removing unused section '.text.dead_fn' in file 'occ.o'\nld: removing unused section '.rodata.str1.1' in file 'occ.o'\nld: removing unused section '.data.old' in file 'libhal.a(rt.o)'\nld: warning: cannot find entry symbol _start\n";
        assert_eq!(gc_symbols(ld).into_iter().collect::<Vec<_>>(), ["dead_fn", "old"]);
    }

    #[test]
    fn a_kept_clone_means_the_wrapper_is_reached() {
        let set = |v: &[&str]| v.iter().map(|s| (*s).to_owned()).collect::<BTreeSet<_>>();
        let compiled = set(&["f", "f.part.0", "g", "g.cold", "h", "h.part.1", "fx", "fx.part.2"]);
        let gc = set(&["f", "g", "h", "h.part.1", "k"]);
        assert!(clone_kept("f", &compiled, &gc), "f.part.0 is linked");
        assert!(clone_kept("g", &compiled, &gc), "g.cold is linked");
        assert!(!clone_kept("h", &compiled, &gc), "h.part.1 was discarded too");
        assert!(!clone_kept("k", &compiled, &gc), "no clone at all");
        assert!(!clone_kept("fx.", &compiled, &gc) && !clone_kept("f.part", &compiled, &gc), "whole names only");
    }

    #[test]
    fn nm_defs_and_asm_refs() {
        let nm = "Symbols from occ.o:\nName                  Value   Class        Type         Size     Line  Section\n\nfoo                 |00000000|   T  |            FUNC|00000010|     |.text.foo\nloc                 |00000000|   t  |            FUNC|00000004|     |.text.loc\ng_x                 |00000000|   B  |          OBJECT|00000004|     |.bss.g_x\n.text               |00000000|   t  |         SECTION|        |     |.text\next                 |        |   U  |            NOTYPE|        |     |*UND*\n";
        assert_eq!(
            defined_symbols(nm),
            [("foo".into(), true, ".text.foo".into()), ("loc".into(), false, ".text.loc".into()), ("g_x".into(), true, ".bss.g_x".into())]
        );
        let t = std::env::temp_dir().join(format!("asm-refs-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&t);
        std::fs::create_dir_all(t.join("src/asm")).unwrap();
        std::fs::create_dir_all(t.join("src/gen")).unwrap();
        std::fs::write(
            t.join("src/asm/a.asm"),
            "call OCC_alpha\nmov eax, [OCC_beta + 4] ; OCC_in_comment\nFR_KCALL call, KIMP_X, gamma ; in_comment\n",
        )
        .unwrap();
        std::fs::write(t.join("src/gen/occ_syms.inc"), "OCC_generated equ 1\n").unwrap();
        let refs = asm_refs(&t.to_string_lossy()).unwrap();
        let _ = std::fs::remove_dir_all(&t);
        for yes in ["alpha", "beta", "OCC_alpha", "gamma"] {
            assert!(refs.contains(yes), "{yes}");
        }
        for no in ["in_comment", "OCC_in_comment", "generated", "nope"] {
            assert!(!refs.contains(no), "{no}");
        }
    }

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
        let own = std::fs::read_to_string(concat!(env!("CARGO_MANIFEST_DIR"), "/src/cmod.rs")).unwrap();
        // #488: a binary compiled with other offsets than the source's refuses; the source's own text passes
        assert!(check_offsets(&own).is_ok());
        let line = own.lines().find(|l| l.starts_with("pub const OCC_OFF: i64 = ")).unwrap();
        let stale = own.replace(line, &format!("pub const OCC_OFF: i64 = 0x{:X};", OCC_OFF + 0x40));
        let e = check_offsets(&stale).unwrap_err();
        assert!(
            e.contains("STALE") && e.contains(&format!("0x{OCC_OFF:X}")) && e.contains(&format!("0x{:X}", OCC_OFF + 0x40)) && e.contains("touch"),
            "{e}"
        );
        assert!(check_offsets("nothing").unwrap_err().contains("cannot read"));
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
