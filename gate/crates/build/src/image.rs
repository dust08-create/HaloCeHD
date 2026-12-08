//! The build itself (was `tools/build.py` `main` after argument parsing): refuses a dirty git tree or a `--src` that is
//! not a tracked file of the repo (`--dirty` overrides) and existing outputs (`--force` overrides). Outputs are made
//! in a temp dir and renamed into place at the end, the xbe last. The C module is built in a per-run temp dir
//! (`<t>/gen`), never in src/gen: nasm runs with cwd `<t>` and `-I <t>/` ahead of `-I src/` (nasm searches the cwd,
//! then the `-I` dirs in order).

use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use sha2::{Digest, Sha256};

use crate::cmod::{self, ORG, Toolchain, join};
use crate::flavour::{Flags, HOOK_ORIG, HOOK_VA, STOCK_SHA, cave_size};
use crate::fr::IMPORTS;
use crate::json::Value;
use crate::proc::{Fail, Res, argv, check_call, hx, run_quiet, with_tool};
use crate::xbe::{ImageSize, add_section};

/// The parsed build arguments (`tools/build.py`'s argparse namespace, after the optimization and tag rules).
#[derive(Debug, Clone)]
pub struct Args {
    pub tag: String,
    pub opt: String,
    pub cave_size: Option<i64>,
    pub image_size: ImageSize,
    pub src: Option<String>,
    pub out: Option<String>,
    pub flags: Flags,
    pub dirty: bool,
    pub force: bool,
}

/// `os.path.normpath` (POSIX).
#[must_use]
pub fn normpath(p: &str) -> String {
    if p.is_empty() {
        return ".".into();
    }
    let lead = if p.starts_with("//") && !p.starts_with("///") {
        "//"
    } else if p.starts_with('/') {
        "/"
    } else {
        ""
    };
    let mut parts: Vec<&str> = Vec::new();
    for c in p.split('/') {
        match c {
            "" | "." => {}
            ".." if parts.last().is_some_and(|l| *l != "..") => {
                parts.pop();
            }
            ".." if !lead.is_empty() => {}
            c => parts.push(c),
        }
    }
    let s = format!("{lead}{}", parts.join("/"));
    if s.is_empty() { ".".into() } else { s }
}

/// `os.path.abspath`.
#[must_use]
pub fn abspath(p: &str) -> String {
    // Windows (#393): backslashes are separators, and `C:/...` is absolute
    let p = if cfg!(windows) { p.replace('\\', "/") } else { p.to_owned() };
    if p.starts_with('/') || (cfg!(windows) && p.as_bytes().get(1) == Some(&b':')) {
        return normpath(&p);
    }
    let cwd = std::env::current_dir().map(|d| d.to_string_lossy().into_owned()).unwrap_or_default();
    let cwd = if cfg!(windows) { cwd.replace('\\', "/") } else { cwd };
    normpath(&join(&cwd, &p))
}

/// `os.path.splitext(p)[0]`.
fn stem(p: &str) -> &str {
    let name_at = p.rfind('/').map_or(0, |i| i + 1);
    let name = &p[name_at..];
    let lead = name.len() - name.trim_start_matches('.').len();
    match name[lead..].rfind('.') {
        Some(i) => &p[..name_at + lead + i],
        None => p,
    }
}

/// `git -C root args...` stdout right-stripped, or None.
fn git(root: &str, args: &[&str]) -> Option<String> {
    let mut a = argv(&["git", "-C", root]);
    a.extend(argv(args));
    match run_quiet(&a, None) {
        Ok((Some(0), out)) => Some(out.trim_end().to_owned()),
        _ => None,
    }
}

fn first_line(kind: &str, args: &[&str]) -> Res<String> {
    Ok(run_quiet(&with_tool(kind, args), None)?.1.split('\n').next().unwrap_or("").trim().to_owned())
}

/// (lo, hi) of the emulator's kernel-stub / return-sentinel area: `EMU_STUB` in the shared test harness
/// (`tests/emu_res.py`, the only place it is defined); None if the harness is missing.
#[must_use]
pub fn emu_stub_area(root: &str) -> Option<(i64, i64)> {
    let text = std::fs::read_to_string(join(root, "tests/emu_res.py")).ok()?;
    let v = text.lines().find_map(|l| {
        let h = l.strip_prefix("EMU_STUB = 0x")?;
        let digits: String = h.chars().take_while(char::is_ascii_hexdigit).collect();
        i64::from_str_radix(&digits, 16).ok()
    })?;
    Some((v, v + 0x1_0000))
}

/// A per-run temp dir `h720-XXXXXXXX` (tempfile's shape), removed when dropped.
pub(crate) struct TempDir(PathBuf);

impl TempDir {
    pub(crate) fn new(prefix: &str) -> Res<Self> {
        const CHARS: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
        let base = std::env::temp_dir();
        let mut seed = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_nanos()) ^ u128::from(std::process::id()) << 64;
        for _ in 0..100 {
            let mut name = prefix.to_owned();
            for _ in 0..8 {
                seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                name.push(char::from(CHARS[usize::try_from((seed >> 64) % 37).unwrap_or(0)]));
            }
            let p = base.join(name);
            if std::fs::create_dir(&p).is_ok() {
                return Ok(TempDir(p));
            }
        }
        Err(Fail::raised("FileExistsError", "No usable temporary directory name found"))
    }
    pub(crate) fn path(&self) -> String {
        self.0.to_string_lossy().into_owned()
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// `datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')`.
fn utc_now() -> String {
    let secs = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
    let (days, rem) = (i64::try_from(secs / 86_400).unwrap_or(0), secs % 86_400);
    // days since 1970-01-01 -> civil date (Howard Hinnant's algorithm)
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z", rem / 3600, rem % 3600 / 60, rem % 60)
}

fn read(path: &str) -> Res<Vec<u8>> {
    std::fs::read(path).map_err(|e| Fail::os(&e, path))
}

fn write(path: &str, data: &[u8]) -> Res<()> {
    std::fs::write(path, data).map_err(|e| Fail::os(&e, path))
}

fn sha256(d: &[u8]) -> String {
    use std::fmt::Write as _;
    Sha256::digest(d).iter().fold(String::with_capacity(64), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// The end of the asm part: the first map line `<hex> <hex> asm_end`.
fn asm_end(map: &str) -> Option<i64> {
    map.lines().find_map(|l| {
        let w: Vec<&str> = l.split_whitespace().collect();
        let hex = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_hexdigit());
        (w.len() == 3 && w[2] == "asm_end" && hex(w[0]) && hex(w[1])).then(|| i64::from_str_radix(w[0], 16).ok()).flatten()
    })
}

/// The cave bytes of one flavour, the single copy of the layout (#372): the C module in `<tp>/gen` (room `cave -
/// OCC_OFF`), then nasm over the wrapper; the map lands in `<tp>/out.map`, the C outputs in `<tp>/gen`. Both [`build`]
/// and [`cave_fit`] run exactly this, so their sizes cannot differ.
///
/// # Errors
/// The C module's or nasm's failure (`occ.bin too big` included).
#[allow(clippy::too_many_arguments)]
fn assemble_cave(tc: &Toolchain, root: &str, tp: &str, flags: Flags, tag: &str, src: &str, cave: i64, opt: &str) -> Res<Vec<u8>> {
    let gdir = join(tp, "gen"); // src/occ.c -> <t>/gen (per run)
    let cdef = flags.defines();
    cmod::build(tc, root, &gdir, &cdef, cave - cmod::occ_off(&cdef), Some(opt))?;
    let w = join(tp, "wrap.asm");
    let b = join(tp, "cave.bin");
    let wrap = format!(
        "%define BUILD_TAG '{}'\n%define CAVE_SIZE 0x{}\n%define CAVE_SIZE_REL 0x{}\n{}[map symbols {}]\n%include \"{}\"\n",
        tag,
        hx(cave),
        hx(cave_size("release", opt).unwrap_or(0)),
        flags.asm_defines(),
        join(tp, "out.map").replace('\\', "/"),
        src.replace('\\', "/")
    );
    write(&w, wrap.as_bytes())?;
    let src_dir = Path::new(src).parent().map_or_else(String::new, |p| p.to_string_lossy().into_owned());
    check_call(&with_tool("nasm", &["-f", "bin", "-I", &format!("{tp}/"), "-I", &format!("{src_dir}/"), "-o", &b, &w]), Some(Path::new(tp)))?;
    read(&b)
}

/// The one overflow rule of the cave (#372): the bytes `used` is over the section size `rs` (the `.cave` raw size, which is the
/// cave size), or `None` when it fits. `build` and `--cave-fit` both decide with this, so they cannot disagree at the edge.
#[must_use]
pub fn cave_over(rs: i64, used: i64) -> Option<i64> {
    (used > rs).then_some(used - rs)
}

/// `--cave-fit` (#372): the cave of one flavour as `build` would lay it out, without the image: its size (the default of
/// [`cave_size`] or `cave`), the bytes used (C module + asm, from [`assemble_cave`]) and the free bytes (negative when
/// the cave overflows). `tag` must be the tag length of the real build (it is a string in the cave).
///
/// # Errors
/// The C module's or nasm's failure; an overflow of the C module alone fails inside the link, as in a build.
pub fn cave_fit(root: &str, flags: &Flags, opt: &str, tag: &str, cave: Option<i64>) -> Res<(i64, i64)> {
    let tc = Toolchain::from_env();
    let cave = cave.unwrap_or_else(|| cave_size(flags.flavour(), opt).unwrap_or(0));
    let src = abspath(&join(root, "src/halo720.asm"));
    let t = TempDir::new("h720-fit-")?;
    let used = assemble_cave(&tc, root, &t.path(), *flags, tag, &src, cave, opt)?;
    Ok((cave, i64::try_from(used.len()).unwrap_or(i64::MAX)))
}

/// The asm entry of a build (#545): `--src` made absolute (a relative path is the caller's cwd); a directory (`--src .` from the
/// worktree root, `--src src`) names its `halo720.asm`, found in it or in its `src/`. Default `<root>/src/halo720.asm`.
fn src_path(root: &str, arg: Option<&str>) -> String {
    let Some(arg) = arg else { return abspath(&join(root, "src/halo720.asm")) };
    let p = abspath(arg);
    if !Path::new(&p).is_dir() {
        return p;
    }
    [join(&p, "halo720.asm"), join(&p, "src/halo720.asm")].into_iter().find(|c| Path::new(c).is_file()).unwrap_or(p)
}

/// The build: writes the outputs and prints what `tools/build.py` printed, as it goes.
///
/// # Errors
/// A refusal (dirty tree, existing outputs, cave overflow ...) or a failing step, as `tools/build.py` reported it.
#[allow(clippy::too_many_lines, clippy::many_single_char_names)]
pub fn build(root: &str, a: &Args) -> Res<()> {
    let tc = Toolchain::from_env();
    let opt = a.opt.as_str();
    let src = src_path(root, a.src.as_deref());
    // the git snapshot, taken once
    let commit = git(root, &["rev-parse", "HEAD"]);
    let status = crate::dirty::scan(Path::new(root)); // #452: the one dirty-tree rule
    let describe = git(root, &["describe", "--always", "--dirty"]);
    let why = if commit.is_none() {
        Some("not a git repo".to_owned())
    } else if let Err(e) = &status {
        Some(e.clone())
    } else if let Some(d) = status.as_ref().ok().and_then(|r| r.refusal(Path::new(root))) {
        Some(format!("working tree is dirty: {d}"))
    } else if git(root, &["ls-files", "--error-unmatch", "--", &src]).is_none() {
        Some(format!("--src {src} is not a tracked file of this repo"))
    } else {
        None
    };
    let dirty = why.is_some();
    if let Some(w) = status.as_ref().ok().and_then(crate::dirty::Report::warning) {
        println!("{w}");
    }
    if dirty && a.dirty {
        println!("WARN: --dirty: building from a dirty tree or outside git (local experiment, never deploy it)");
    }
    if let Some(why) = why.filter(|_| !a.dirty) {
        return Err(Fail::exit(format!(
            "refusing to build: {why}\ncommit first, or pass --dirty for a local experiment (never deploy it)"
        )));
    }
    let bdir = join(root, "builds");
    std::fs::create_dir_all(&bdir).map_err(|e| Fail::os(&e, &bdir))?;
    let out = abspath(a.out.as_deref().unwrap_or(&join(&bdir, &format!("{}.xbe", a.tag))));
    let st = stem(&out).to_owned();
    // install order: the xbe last
    let exts = ["map", "syms", "nm", "json", "xbe"];
    let finals: Vec<String> = exts.iter().map(|e| if *e == "xbe" { out.clone() } else { format!("{st}.{e}") }).collect();
    let hit: Vec<&str> = finals.iter().filter(|f| Path::new(f).exists()).map(String::as_str).collect();
    if !hit.is_empty() && !a.force {
        return Err(Fail::exit(format!("refusing to overwrite {}: tags are never reused (--force to overwrite)", hit.join(", "))));
    }
    let flavour = a.flags.flavour();
    let cave = a.cave_size.unwrap_or_else(|| cave_size(flavour, opt).unwrap_or(0));
    let stock = read(&join(root, "base/defaultHaloCE.xbe"))?;
    let base_sha = sha256(&stock);
    if base_sha != STOCK_SHA {
        return Err(Fail::raised("AssertionError", "base xbe is not stock NTSC 1.0"));
    }
    let (mut x, info) = add_section(&stock, ".cave", cave, 7, a.image_size)?;
    let image_end = info.va + info.vs; // includes XBE page rounding for --cave-size
    println!("optimization -{opt}; image end 0x{}", hx(image_end));
    if info.va != ORG {
        return Err(Fail::raised("AssertionError", &format!("cave VA 0x{} != ORG 0x{ORG:x}", hx(info.va))));
    }
    x[0x124] &= !0x4; // InitFlags 0x05 -> 0x01
    let hook = usize::try_from(0x1000 + HOOK_VA - 0x1_1000).unwrap_or(0); // .text: va 0x11000 raw 0x1000
    if x.get(hook..hook + 5) != Some(&HOOK_ORIG[..]) {
        return Err(Fail::raised("AssertionError", ""));
    }
    let rel = i32::try_from(ORG - (HOOK_VA + 5)).unwrap_or(0);
    x[hook + 1..hook + 5].copy_from_slice(&rel.to_le_bytes());
    let t = TempDir::new("h720-")?;
    let tp = t.path();
    let gdir = join(&tp, "gen"); // src/occ.c -> <t>/gen (per run)
    let cdef = a.flags.defines();
    let occ_off = cmod::occ_off(&cdef);
    let tmp: Vec<String> = exts.iter().map(|e| join(&tp, &format!("out.{e}"))).collect();
    let (tmp_map, tmp_syms, tmp_nm, tmp_json, tmp_xbe) = (&tmp[0], &tmp[1], &tmp[2], &tmp[3], &tmp[4]);
    let cave_bin = assemble_cave(&tc, root, &tp, a.flags, &a.tag, &src, cave, opt)?;
    let map_text = String::from_utf8_lossy(&read(tmp_map)?).into_owned();
    let asm_used = asm_end(&map_text).map_or(0, |e| e - ORG); // the end of the asm part
    let used = i64::try_from(cave_bin.len()).unwrap_or(i64::MAX);
    if cave_over(info.rs, used).is_some() {
        return Err(Fail::exit(format!("cave overflow: 0x{} > 0x{}", hx(used), hx(info.rs))));
    }
    let raw = usize::try_from(info.raw).unwrap_or(0);
    x[raw..raw + cave_bin.len()].copy_from_slice(&cave_bin);
    write(tmp_xbe, &x)?;
    let syms_src = join(&gdir, "occ_syms.inc");
    std::fs::copy(&syms_src, tmp_syms).map_err(|e| Fail::os(&e, &syms_src))?; // the C symbols of THIS build (tests)
    // all C symbols, statics included (profiler attribution)
    if let Ok((Some(0), nm)) = run_quiet(&with_tool("nm", &["-n", &join(&gdir, "occ.elf")]), None) {
        let _ = std::fs::write(tmp_nm, nm);
    }
    let occ_bin = join(&gdir, "occ.bin");
    let occ_size = std::fs::metadata(&occ_bin).map_err(|e| Fail::os(&e, &occ_bin))?.len();
    let occ_size = i64::try_from(occ_size).unwrap_or(i64::MAX);
    let out_sha = sha256(&x);
    let s = |v: &str| Value::Str(v.to_owned());
    let opt_s = |v: &Option<String>| v.as_ref().map_or(Value::Null, |c| s(c));
    let f = a.flags;
    let mut man = vec![
        ("tag".to_owned(), s(&a.tag)),
        ("commit".into(), opt_s(&commit)),
        ("describe".into(), opt_s(&describe)),
        ("dirty".into(), Value::Bool(dirty)),
        (
            "flags".into(),
            Value::Obj(vec![
                ("telem".into(), Value::Bool(f.telem)),
                ("guard".into(), Value::Bool(f.guard)),
                ("study".into(), Value::Bool(f.study)),
                ("playtest".into(), Value::Bool(f.playtest)),
                ("agent".into(), Value::Bool(f.agent)),
                ("owner_test".into(), Value::Bool(f.owner_test)),
                ("dbg_stats".into(), Value::Bool(f.dbg_stats)),
                ("flavour".into(), s(flavour)),
                ("cave_size".into(), s(&format!("0x{}", hx(cave)))),
                ("image_size".into(), s(a.image_size.name())),
                ("opt".into(), s(opt)),
                ("src".into(), s(&src.replace('\\', "/"))),
                ("out".into(), s(&out.replace('\\', "/"))),
                ("force".into(), Value::Bool(a.force)),
                ("allow_dirty".into(), Value::Bool(a.dirty)),
            ]),
        ),
        (
            "toolchain".into(),
            Value::Obj(vec![
                ("nasm".into(), s(&first_line("nasm", &["-v"])?)),
                ("gcc".into(), s(&first_line("cc", &["--version"])?)),
                ("ld".into(), s(&first_line("ld", &["--version"])?)),
            ]),
        ),
        ("base_sha256".into(), s(&base_sha)),
        ("xbe_sha256".into(), s(&out_sha)),
        ("cave_used".into(), Value::Int(used)),
        ("asm_used".into(), Value::Int(asm_used)),
        ("cave_size".into(), Value::Int(info.rs)),
        ("occ_size".into(), Value::Int(occ_size)),
        ("image_end".into(), Value::Int(image_end)),
        ("built_utc".into(), s(&utc_now())),
    ];
    if f.telem {
        man.push((
            "flight_recorder_imports".into(),
            Value::Obj(IMPORTS.iter().map(|(n, o)| ((*n).to_owned(), Value::Int(i64::from(*o)))).collect()),
        ));
    }
    write(tmp_json, (Value::Obj(man).dumps(Some(2)) + "\n").as_bytes())?;
    install(&tmp, &finals)?;
    drop(t);
    println!("commit {}{}", commit.as_deref().unwrap_or("None"), if dirty { " (DIRTY)" } else { "" });
    println!("{out}  sha256 {out_sha}");
    // the emulator loads the whole cave: none of it may reach the stubs
    if let Some((lo, hi)) = emu_stub_area(root)
        && ORG + info.rs > lo
    {
        println!(
            "WARNING: cave ends at 0x{:x} (C module 0x{:x}-0x{:x}): the emulator tests put kernel stubs at 0x{lo:x}-0x{:x} (EMU_STUB, tests/emu_res.py); move them",
            ORG + info.rs,
            ORG + occ_off,
            ORG + occ_off + occ_size,
            hi - 1
        );
    }
    #[allow(clippy::cast_precision_loss)]
    let pct = 100.0 * used as f64 / info.rs as f64;
    println!("cave 0x{}/0x{} bytes used ({pct:.1}%), VA 0x{:x} file 0x{:x}", hx(used), hx(info.rs), info.va, info.raw);
    println!(
        "asm part 0x{} of OCC_OFF 0x{} (0x{} free); C module 0x{} (0x{} free to the cave end)",
        hx(asm_used),
        hx(occ_off),
        hx(occ_off - asm_used),
        hx(occ_size),
        hx(info.rs - occ_off - occ_size)
    );
    Ok(())
}

/// Copies each made output next to its target, then renames them into place in order (the xbe last); a stale
/// companion of an older build (`--force`) is removed; leftover parts are removed in any case.
fn install(tmp: &[String], finals: &[String]) -> Res<()> {
    let pid = std::process::id();
    let parts: Vec<String> = finals.iter().map(|f| format!("{f}.{pid}.part")).collect();
    let r = (|| {
        for (t, p) in tmp.iter().zip(&parts) {
            if Path::new(t).exists() {
                std::fs::copy(t, p).map_err(|e| Fail::os(&e, t))?;
            }
        }
        for (p, f) in parts.iter().zip(finals) {
            if Path::new(p).exists() {
                std::fs::rename(p, f).map_err(|e| Fail::os(&e, p))?;
            } else if Path::new(f).exists() {
                std::fs::remove_file(f).map_err(|e| Fail::os(&e, f))?;
            }
        }
        Ok(())
    })();
    for p in &parts {
        let _ = std::fs::remove_file(p);
    }
    r
}

#[cfg(test)]
mod tests {
    use super::*;

    /// #545: a relative `--src` (file or directory) becomes the absolute asm file; the default is under the root.
    #[test]
    fn src_path_is_absolute() {
        let d = std::env::temp_dir().join(format!("h720-src-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("src")).unwrap();
        std::fs::write(d.join("src/halo720.asm"), "").unwrap();
        let root = d.to_string_lossy().replace('\\', "/");
        let want = abspath(&join(&root, "src/halo720.asm"));
        assert_eq!(src_path(&root, None), want);
        assert_eq!(src_path(&root, Some(&root)), want, "a directory names its src/halo720.asm");
        assert_eq!(src_path(&root, Some(&join(&root, "src"))), want);
        assert_eq!(src_path(&root, Some(&want)), want);
        let rel = src_path(&root, Some("no/such.asm"));
        assert!(Path::new(&rel).is_absolute() || rel.as_bytes().get(1) == Some(&b':'), "{rel}");
        let _ = std::fs::remove_dir_all(&d);
    }

    /// #372: the edge: exactly full fits, one byte more is over by one.
    #[test]
    fn cave_over_is_strict() {
        assert_eq!(cave_over(0x1000, 0x1000), None);
        assert_eq!(cave_over(0x1000, 0x1001), Some(1));
        assert_eq!(cave_over(0x1000, 0xfff), None);
    }

    #[test]
    fn paths_like_os_path() {
        assert_eq!(normpath("/a/./b//c/../d"), "/a/b/d");
        assert_eq!(normpath("/../a"), "/a");
        assert_eq!(normpath("a/../../b"), "../b");
        assert_eq!(stem("/x/builds/t1.xbe"), "/x/builds/t1");
        assert_eq!(stem("/x/b.d/t1"), "/x/b.d/t1");
        assert_eq!(stem("/x/.hidden"), "/x/.hidden");
        assert_eq!(stem("/x/a.b.c"), "/x/a.b");
        assert!(abspath("rel/x").ends_with("/rel/x"));
    }

    #[test]
    fn map_and_clock() {
        assert_eq!(asm_end("Source file: x\n  3CC8C0  3CC8C0  asm_end\n"), Some(0x3C_C8C0));
        assert_eq!(asm_end("3CC8C0 asm_end\n"), None);
        let t = utc_now();
        assert_eq!((t.len(), &t[4..5], &t[10..11], &t[19..]), (20, "-", "T", "Z"));
    }
}
