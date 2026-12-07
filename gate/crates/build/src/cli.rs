//! `h720-build [--root DIR] ...`: the command line.
//!
//! - `<tag> [flags]`: the build, with `tools/build.py`'s argv, parsed the way its argparse parser did (unique
//!   long-option prefixes, `--opt=O3`, `int(x, 0)` sizes, choices), with the same usage text, messages and exit codes
//!   (2 for a usage error, 1 for a refusal or a failed step, 0 for a build).
//! - `--info [flavour flags] [--opt L] [--cave-size N] [--defines A,B] [--cc CC] [--copt -OX] [--tag T]`: one JSON
//!   line with what the Python callers read from `build.py` and `build_c.py` (level, tag, flavour, -D list, the nasm
//!   `%define` lines `asm_defines` (#355: `check_isa` uses the build's own),
//!   `OCC_OFF`, cave sizes, the C flags, `STRICT`, `LAYER_SRC`, `INT_ONLY`, each layer's flags); a refused level or
//!   tag is `{"error": ...}`.
//! - `--c-module GEN [--defines A,B] [--max-size N] [--opt L] [--cc CC] [--copt -OX]`: the C module alone
//!   (`build_c.build`) into GEN; `{"bin": ..., "size": ...}`.
//! - `--gc-analysis OUT [flavour flags] [--opt L]`: the analysis link of one flavour (#116): the symbols `ld --gc-sections`
//!   discards, sorted, one per line, into OUT. Never shipped.
//! - `--cave-check [flavour flags] [--opt L] [--cave-size N]`: the C module of one flavour against its cave room (#159),
//!   without the asm or the image; fails with the overflow in bytes and the D-arch-13 fix.
//! - `--isa-flags MANIFEST_JSON`: `build.py`'s `isa_flags`; `{"flags": [...]}` or `{"error": ...}`.
//! - `--add-section IN OUT [...]`: `tools/xbe_add_section.py`'s command line.
//!
//! The root is `--root DIR` (`tools/build.py` passes its own) or the current directory.

use crate::cmod::{self, ORG, Toolchain};
use crate::flavour::{self, CAVE_SIZES, Flags, OPT_LEVELS};
use crate::image::{self, Args};
use crate::json::{self, Value};
use crate::xbe::{self, ImageSize};

/// argparse's usage line of `tools/build.py` (wrapped for an 80-column terminal, as when stdout is not a terminal).
pub const USAGE: &str = "usage: build.py [-h] [--opt {O2,Os,O3}] [--cave-size CAVE_SIZE]
                [--image-size {exact,xploder}] [--src SRC] [--out OUT]
                [--telem] [--guard] [--study] [--playtest] [--agent]
                [--owner-test] [--dbg-stats] [--dirty] [--force]
                tag
";

/// argparse's `--help` of `tools/build.py`.
pub const HELP: &str = "

positional arguments:
  tag

options:
  -h, --help            show this help message and exit
  --opt {O2,Os,O3}      C optimization (default O2, or legacy H720_COPT);
                        appends level to tag
  --cave-size CAVE_SIZE
                        default: per-flavour / optimization cave table
  --image-size {exact,xploder}
  --src SRC
  --out OUT
  --telem               debug build: telemetry streamer + CPU slow-down
                        (TELEM)
  --guard               with --telem: canaries, poison on free and nesting
                        assertions
  --study               with --telem: the gov10f tick-study RDTSC thunks
                        (63_tick_study.asm; they break the profiler's stack
                        walk)
  --playtest            playtest build: release + bug snapshots / crash
                        capture (PLAYTEST, design PT1)
  --agent               with --playtest: AGENT-ONLY test build = playtest +
                        the full telem set (network agent for tools/hw.py).
                        NEVER give to testers; the tag must contain \"pta\"
  --owner-test          with --playtest / --telem: OWNER A/B build (OWNERTEST:
                        the owner pad switches); tag ends in \"o\" before the
                        flavour suffix
  --dbg-stats           any flavour: the debug detail lines of the stats page
                        (PFDBG, off by default); tag ends in \"d\" before the
                        flavour suffix (t381d, t381dr, t381dp)
  --dirty               allow building from a dirty tree / outside git (local
                        experiments only)
  --force               overwrite an existing output xbe (+ .map .syms .nm
                        .json)
";

/// The long options in the parser's order (`--help` first), and whether each takes a value.
const LONG: [(&str, bool); 15] = [
    ("--help", false),
    ("--opt", true),
    ("--cave-size", true),
    ("--image-size", true),
    ("--src", true),
    ("--out", true),
    ("--telem", false),
    ("--guard", false),
    ("--study", false),
    ("--playtest", false),
    ("--agent", false),
    ("--owner-test", false),
    ("--dbg-stats", false),
    ("--dirty", false),
    ("--force", false),
];

/// Python's `int(s, 0)`.
#[must_use]
pub fn py_int0(s: &str) -> Option<i64> {
    let s = s.trim();
    let (neg, body) = match s.as_bytes().first() {
        Some(b'-') => (true, &s[1..]),
        Some(b'+') => (false, &s[1..]),
        _ => (false, s),
    };
    let lower = body.to_ascii_lowercase();
    let (digits, radix) = if let Some(d) = lower.strip_prefix("0x") {
        (d.strip_prefix('_').unwrap_or(d), 16)
    } else if let Some(d) = lower.strip_prefix("0o") {
        (d.strip_prefix('_').unwrap_or(d), 8)
    } else if let Some(d) = lower.strip_prefix("0b") {
        (d.strip_prefix('_').unwrap_or(d), 2)
    } else {
        (lower.as_str(), 10)
    };
    if digits.is_empty() || digits.starts_with('_') || digits.ends_with('_') || digits.contains("__") {
        return None;
    }
    let clean: String = digits.chars().filter(|&c| c != '_').collect();
    if !clean.chars().all(|c| c.is_digit(radix))
        || (radix == 10 && clean.len() > 1 && clean.starts_with('0') && clean.chars().any(|c| c != '0'))
    {
        return None;
    }
    let v = i64::from_str_radix(&clean, radix).ok()?;
    Some(if neg { -v } else { v })
}

/// The argparse namespace of `tools/build.py`.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
#[allow(clippy::struct_excessive_bools)]
pub struct Namespace {
    pub tag: String,
    pub opt: Option<String>,
    pub cave_size: Option<i64>,
    pub image_size: Option<String>,
    pub src: Option<String>,
    pub out: Option<String>,
    pub flags: Flags,
    pub dirty: bool,
    pub force: bool,
}

/// How parsing ended without a namespace.
#[derive(Debug, PartialEq, Eq)]
pub enum Stop {
    Help,
    Usage(String),
}

fn negative_number(s: &str) -> bool {
    let b = s.strip_prefix('-').unwrap_or("");
    let int = !b.is_empty() && b.bytes().all(|c| c.is_ascii_digit());
    let dec = b
        .split_once('.')
        .is_some_and(|(i, f)| i.bytes().all(|c| c.is_ascii_digit()) && !f.is_empty() && f.bytes().all(|c| c.is_ascii_digit()));
    int || dec
}

/// An option-like argument: (canonical option, explicit `=value`), `Ok(None)` for an unknown option (an extra),
/// `Err` for an ambiguous prefix.
fn option(arg: &str) -> Result<Option<(&'static str, Option<String>)>, String> {
    if arg == "-h" {
        return Ok(Some(("--help", None)));
    }
    if let Some((o, _)) = LONG.iter().find(|(o, _)| *o == arg) {
        return Ok(Some((o, None)));
    }
    let (name, explicit) = match arg.split_once('=') {
        Some((n, v)) => (n, Some(v.to_owned())),
        None => (arg, None),
    };
    if let Some((o, _)) = LONG.iter().find(|(o, _)| *o == name) {
        return Ok(Some((o, explicit)));
    }
    if arg.starts_with("--") {
        let m: Vec<&str> = LONG.iter().map(|(o, _)| *o).filter(|o| o.starts_with(name)).collect();
        match m.as_slice() {
            [one] => return Ok(Some((one, explicit))),
            [] => {}
            _ => return Err(format!("ambiguous option: {name} could match {}", m.join(", "))),
        }
    } else if let Some(rest) = arg.strip_prefix("-h") {
        return Ok(Some(("--help", Some(rest.to_owned()))));
    }
    Ok(None)
}

fn is_option(arg: &str) -> bool {
    arg.len() > 1 && arg.starts_with('-') && !negative_number(arg) && (!arg.contains(' ') || option(arg).is_ok_and(|o| o.is_some()))
}

fn choice(name: &str, v: &str, choices: &[&str]) -> Result<String, Stop> {
    if choices.contains(&v) {
        Ok(v.to_owned())
    } else {
        let list: Vec<String> = choices.iter().map(|c| format!("'{c}'")).collect();
        Err(Stop::Usage(format!("argument {name}: invalid choice: {} (choose from {})", crate::proc::repr(v), list.join(", "))))
    }
}

/// `tools/build.py`'s `ap.parse_args(args)`.
///
/// # Errors
/// `--help`, or the usage error argparse reports (the first one, left to right; a missing tag before extras).
pub fn parse(args: &[String]) -> Result<Namespace, Stop> {
    let mut ns = Namespace::default();
    let (mut tag, mut extras) = (None::<String>, Vec::new());
    let mut i = 0;
    let mut only_positional = false;
    while i < args.len() {
        let arg = &args[i];
        i += 1;
        if !only_positional && arg == "--" {
            only_positional = true;
            continue;
        }
        if only_positional || !is_option(arg) {
            if tag.is_none() {
                tag = Some(arg.clone());
            } else {
                extras.push(arg.clone());
            }
            continue;
        }
        let Some((name, explicit)) = option(arg).map_err(Stop::Usage)? else {
            extras.push(arg.clone());
            continue;
        };
        let takes = LONG.iter().any(|(o, v)| *o == name && *v);
        let shown = if name == "--help" { "-h/--help" } else { name };
        let value = if takes {
            match explicit {
                Some(v) => v,
                None if i < args.len() && !is_option(&args[i]) && args[i] != "--" => {
                    i += 1;
                    args[i - 1].clone()
                }
                None => return Err(Stop::Usage(format!("argument {shown}: expected one argument"))),
            }
        } else {
            if let Some(v) = explicit {
                return Err(Stop::Usage(format!("argument {shown}: ignored explicit argument {}", crate::proc::repr(&v))));
            }
            String::new()
        };
        match name {
            "--help" => return Err(Stop::Help),
            "--opt" => ns.opt = Some(choice(name, &value, &OPT_LEVELS)?),
            "--cave-size" => {
                ns.cave_size =
                    Some(py_int0(&value).ok_or_else(|| {
                        Stop::Usage(format!("argument --cave-size: invalid <lambda> value: {}", crate::proc::repr(&value)))
                    })?);
            }
            "--image-size" => ns.image_size = Some(choice(name, &value, &["exact", "xploder"])?),
            "--src" => ns.src = Some(value),
            "--out" => ns.out = Some(value),
            "--telem" => ns.flags.telem = true,
            "--guard" => ns.flags.guard = true,
            "--study" => ns.flags.study = true,
            "--playtest" => ns.flags.playtest = true,
            "--agent" => ns.flags.agent = true,
            "--owner-test" => ns.flags.owner_test = true,
            "--dbg-stats" => ns.flags.dbg_stats = true,
            "--dirty" => ns.dirty = true,
            _ => ns.force = true,
        }
    }
    let Some(tag) = tag else { return Err(Stop::Usage("the following arguments are required: tag".into())) };
    if !extras.is_empty() {
        return Err(Stop::Usage(format!("unrecognized arguments: {}", extras.join(" "))));
    }
    ns.tag = tag;
    Ok(ns)
}

/// After parsing: the level, the tag rule and the flavour rules of `tools/build.py`.
///
/// # Errors
/// The usage error message.
pub fn resolve(ns: Namespace, copt: &str) -> Result<Args, String> {
    let opt = flavour::optimization(ns.opt.as_deref(), copt)?;
    let tagged = (ns.opt.is_some() || opt != "O2").then_some(opt.as_str());
    let tag = flavour::opt_tag(&ns.tag, tagged)?;
    let f = ns.flags;
    let rules = [
        (f.playtest && (f.telem || f.study), "--playtest is a release-based flavour: not with --telem / --study"),
        (tag.contains("pta") && !f.agent, "the tag contains \"pta\", reserved for --playtest --agent builds (agent-only, never shipped)"),
        (f.agent && !f.playtest, "--agent is a modifier of --playtest (the agent-only playtest build)"),
        (f.agent && !tag.contains("pta"), "--playtest --agent builds are agent-only: the tag must contain \"pta\" (e.g. v2.15-pta1)"),
        (f.guard && !f.telem, "--guard requires --telem"),
        (f.study && !f.telem, "--study needs --telem"),
        (f.owner_test && !(f.playtest || f.telem), "--owner-test is a dev-flavour option (--playtest or --telem): never release"),
        (
            f.owner_test && !flavour::owner_tag(&tag),
            "--owner-test builds need a tag ending in \"o\" before the flavour suffix (e.g. t215co, t215cop)",
        ),
        (f.dbg_stats && f.agent, "--dbg-stats is not supported on ptagent (it has no room in its cave for the debug lines)"),
        (
            f.dbg_stats && !flavour::dbg_tag(&tag),
            "--dbg-stats builds need a tag ending in \"d\" before the flavour suffix (e.g. t381d, t381dr, t381dp)",
        ),
    ];
    if let Some((_, msg)) = rules.iter().find(|(bad, _)| *bad) {
        return Err((*msg).to_owned());
    }
    let image_size = ImageSize::parse(ns.image_size.as_deref().unwrap_or("exact")).unwrap_or(ImageSize::Exact);
    Ok(Args { tag, opt, cave_size: ns.cave_size, image_size, src: ns.src, out: ns.out, flags: f, dirty: ns.dirty, force: ns.force })
}

fn build_cmd(root: &str, args: &[String]) -> i32 {
    let usage = |msg: &str| {
        eprintln!("{USAGE}build.py: error: {msg}");
        2
    };
    let ns = match parse(args) {
        Ok(ns) => ns,
        Err(Stop::Help) => {
            print!("{}{HELP}", USAGE.trim_end());
            return 0;
        }
        Err(Stop::Usage(m)) => return usage(&m),
    };
    let a = match resolve(ns, &Toolchain::from_env().copt) {
        Ok(a) => a,
        Err(m) => return usage(&m),
    };
    match image::build(root, &a) {
        Ok(()) => 0,
        Err(f) => {
            if !f.msg.is_empty() {
                eprintln!("{}", f.msg);
            }
            f.code
        }
    }
}

/// The `--name value` pairs (a switch with an empty value) and the positionals of a helper mode.
type Split<'a> = (Vec<(&'a str, &'a str)>, Vec<&'a str>);

/// Splits `--name value` pairs and bare switches of the helper modes.
fn pairs<'a>(args: &'a [String], switches: &[&str]) -> Result<Split<'a>, String> {
    let (mut kv, mut pos) = (Vec::new(), Vec::new());
    let mut it = args.iter();
    while let Some(a) = it.next() {
        if switches.contains(&a.as_str()) {
            kv.push((a.as_str(), ""));
        } else if a.starts_with("--") {
            let v = it.next().ok_or_else(|| format!("{a} needs a value"))?;
            kv.push((a.as_str(), v.as_str()));
        } else {
            pos.push(a.as_str());
        }
    }
    Ok((kv, pos))
}

fn split_defines(v: &str) -> Vec<String> {
    v.split(',').filter(|d| !d.is_empty()).map(str::to_owned).collect()
}

fn toolchain(kv: &[(&str, &str)]) -> Toolchain {
    let mut tc = Toolchain::from_env();
    for (k, v) in kv {
        match *k {
            "--cc" => (*v).clone_into(&mut tc.cc),
            "--copt" => (*v).clone_into(&mut tc.copt),
            _ => {}
        }
    }
    tc
}

const FLAVOUR_SWITCHES: [&str; 7] = ["--telem", "--study", "--playtest", "--agent", "--guard", "--owner-test", "--dbg-stats"];

fn err(msg: &str) -> String {
    Value::Obj(vec![("error".into(), Value::Str(msg.to_owned()))]).dumps(None) + "\n"
}

/// `--info`.
fn info(root: &str, args: &[String]) -> Result<String, String> {
    let (kv, pos) = pairs(args, &FLAVOUR_SWITCHES)?;
    if let Some(p) = pos.first() {
        return Err(format!("--info: unexpected {p}"));
    }
    let mut f = Flags::default();
    let (mut opt_arg, mut cave, mut defines, mut tag) = (None, None, None, None);
    for (k, v) in &kv {
        match *k {
            "--telem" => f.telem = true,
            "--study" => f.study = true,
            "--playtest" => f.playtest = true,
            "--agent" => f.agent = true,
            "--guard" => f.guard = true,
            "--owner-test" => f.owner_test = true,
            "--dbg-stats" => f.dbg_stats = true,
            "--opt" => opt_arg = Some(*v),
            "--cave-size" => cave = Some(py_int0(v).ok_or_else(|| format!("--cave-size: invalid {v}"))?),
            "--defines" => defines = Some(split_defines(v)),
            "--tag" => tag = Some(*v),
            "--cc" | "--copt" => {}
            _ => return Err(format!("--info: unknown {k}")),
        }
    }
    let tc = toolchain(&kv);
    let opt = match flavour::optimization(opt_arg, &tc.copt) {
        Ok(o) => o,
        Err(e) => return Ok(err(&e)),
    };
    let mut out = vec![("opt".to_owned(), Value::Str(opt.clone()))];
    if let Some(t) = tag {
        let tagged = (opt_arg.is_some() || opt != "O2").then_some(opt.as_str());
        match flavour::opt_tag(t, tagged) {
            Ok(t) => out.push(("tag".into(), Value::Str(t))),
            Err(e) => return Ok(err(&e)),
        }
    }
    let defines = defines.unwrap_or_else(|| f.defines());
    let name = f.flavour();
    let int = Value::Int;
    let layer: Vec<(String, Value)> =
        cmod::layer_src().iter().map(|r| ((*r).to_owned(), Value::strs(&tc.layer_flags(root, r, &defines, opt_arg)))).collect();
    out.extend([
        ("flavour".into(), Value::Str(name.into())),
        ("c_defines".into(), Value::strs(&defines)),
        ("asm_defines".into(), Value::Str(f.asm_defines())),
        ("occ_off".into(), int(cmod::occ_off(&defines))),
        ("cave_size".into(), int(cave.unwrap_or_else(|| flavour::cave_size(name, &opt).unwrap_or(0)))),
        ("cave_sizes".into(), Value::Obj(CAVE_SIZES.iter().map(|(n, s)| ((*n).to_owned(), int(*s))).collect())),
        ("org".into(), int(ORG)),
        ("opt_levels".into(), Value::strs(&OPT_LEVELS)),
        ("cc".into(), Value::Str(tc.cc.clone())),
        ("copt".into(), Value::Str(tc.copt.clone())),
        ("cflags".into(), Value::strs(&tc.cflags(opt_arg))),
        ("strict".into(), Value::strs(&cmod::STRICT)),
        ("layer_src".into(), Value::strs(&cmod::layer_src())),
        ("int_only".into(), Value::strs(&cmod::INT_ONLY)),
        ("layer_flags".into(), Value::Obj(layer)),
    ]);
    Ok(Value::Obj(out).dumps(None) + "\n")
}

/// `--c-module GEN ...`.
fn c_module(root: &str, args: &[String]) -> Result<String, crate::proc::Fail> {
    let bad = |m: String| crate::proc::Fail { code: 2, msg: m };
    let (kv, pos) = pairs(args, &[]).map_err(bad)?;
    let [gdir] = pos.as_slice() else {
        return Err(bad("usage: h720-build --c-module GEN [--defines A,B] [--max-size N] [--opt L] [--cc CC] [--copt -OX]".into()));
    };
    let (mut defines, mut max, mut opt) = (Vec::new(), cmod::OCC_MAX, None);
    for (k, v) in &kv {
        match *k {
            "--defines" => defines = split_defines(v),
            "--max-size" => max = py_int0(v).ok_or_else(|| bad(format!("--max-size: invalid {v}")))?,
            "--opt" => opt = Some(*v),
            "--cc" | "--copt" => {}
            _ => return Err(bad(format!("--c-module: unknown {k}"))),
        }
    }
    let (bin, size) = cmod::build(&toolchain(&kv), root, gdir, &defines, max, opt)?;
    Ok(Value::Obj(vec![("bin".into(), Value::Str(bin)), ("size".into(), Value::Int(size))]).dumps(None) + "\n")
}

/// `--cave-check [flavour flags] [--opt L] [--cave-size N] [--cc CC] [--copt -OX]` (#159): does the C module of one flavour
/// fit its cave? Compiles and links the C module alone (the step where `occ.bin too big` fires; no asm, no image) and
/// compares it with `cave - OCC_OFF`. Fails with the overflow in bytes and the D-arch-13 fix.
fn cave_check(root: &str, args: &[String]) -> Result<String, crate::proc::Fail> {
    use crate::proc::hx;
    let bad = |m: String| crate::proc::Fail { code: 2, msg: m };
    let (kv, pos) = pairs(args, &FLAVOUR_SWITCHES).map_err(bad)?;
    if !pos.is_empty() {
        return Err(bad("usage: h720-build --cave-check [--telem] [--playtest] [--agent] [--study] [--opt L] [--cave-size N]".into()));
    }
    let (mut f, mut opt_arg, mut cave_arg) = (Flags::default(), None, None);
    for (k, v) in &kv {
        match *k {
            "--telem" => f.telem = true,
            "--study" => f.study = true,
            "--playtest" => f.playtest = true,
            "--agent" => f.agent = true,
            "--dbg-stats" => f.dbg_stats = true,
            "--opt" => opt_arg = Some(*v),
            "--cave-size" => cave_arg = Some(py_int0(v).ok_or_else(|| bad(format!("--cave-size: invalid {v}")))?),
            "--cc" | "--copt" => {}
            _ => return Err(bad(format!("--cave-check: unknown {k}"))),
        }
    }
    if f.study && !f.telem {
        return Err(bad("--study needs --telem".into()));
    }
    let tc = toolchain(&kv);
    let opt = flavour::optimization(opt_arg, &tc.copt).map_err(bad)?;
    let (name, defines) = (f.flavour(), f.defines());
    let cave = cave_arg.unwrap_or_else(|| flavour::cave_size(name, &opt).unwrap_or(0));
    let off = cmod::occ_off(&defines);
    let t = crate::image::TempDir::new("h720-cave-")?;
    let (_, size) = cmod::build(&tc, root, &cmod::join(&t.path(), "gen"), &defines, i64::MAX, Some(&opt))?;
    let space = cave - off;
    if size > space {
        return Err(crate::proc::Fail::exit(format!(
            "cave overflow ({name}, -{opt}): C module 0x{} > room 0x{} (cave 0x{} - C offset 0x{}), over by {} bytes (0x{}). \
             Fix (D-arch-13): grow the cave in flavour.rs (CAVE_SIZES, page-aligned) by at least that much",
            hx(size),
            hx(space),
            hx(cave),
            hx(off),
            size - space,
            hx(size - space)
        )));
    }
    Ok(format!(
        "cave ok ({name}, -{opt}): C module 0x{} of room 0x{} (cave 0x{} - C offset 0x{}), 0x{} free\n",
        hx(size),
        hx(space),
        hx(cave),
        hx(off),
        hx(space - size)
    ))
}

/// `--cave-fit TAG [flavour flags] [--opt L] [--cave-size N] [--cc CC] [--copt -OX]` (#372): the whole cave of one flavour as
/// the build lays it out (C module + asm, no image): prints `cave <flavour>: size 0x.., used 0x.., free N B` and fails
/// (exit 1) on negative free bytes. TAG is the build tag (its length is in the cave); the gate passes its own.
fn cave_fit(root: &str, args: &[String]) -> Result<String, crate::proc::Fail> {
    use crate::proc::hx;
    let bad = |m: String| crate::proc::Fail { code: 2, msg: m };
    let (kv, pos) = pairs(args, &FLAVOUR_SWITCHES).map_err(bad)?;
    let [tag] = pos.as_slice() else {
        return Err(bad("usage: h720-build --cave-fit TAG [--telem] [--playtest] [--agent] [--study] [--opt L] [--cave-size N]".into()));
    };
    let (mut f, mut opt_arg, mut cave_arg) = (Flags::default(), None, None);
    for (k, v) in &kv {
        match *k {
            "--telem" => f.telem = true,
            "--study" => f.study = true,
            "--playtest" => f.playtest = true,
            "--agent" => f.agent = true,
            "--dbg-stats" => f.dbg_stats = true,
            "--opt" => opt_arg = Some(*v),
            "--cave-size" => cave_arg = Some(py_int0(v).ok_or_else(|| bad(format!("--cave-size: invalid {v}")))?),
            "--cc" | "--copt" => {}
            _ => return Err(bad(format!("--cave-fit: unknown {k}"))),
        }
    }
    if f.study && !f.telem {
        return Err(bad("--study needs --telem".into()));
    }
    let opt = flavour::optimization(opt_arg, &toolchain(&kv).copt).map_err(bad)?;
    let (cave, used) = crate::image::cave_fit(root, &f, &opt, tag, cave_arg)?;
    let line = fit_line(f.flavour(), cave, used);
    if let Some(over) = crate::image::cave_over(cave, used) {
        return Err(crate::proc::Fail::exit(format!(
            "{line}\nFAIL: cave overflow by {over} bytes (0x{}). Fix (D-arch-13): grow the cave in flavour.rs (CAVE_SIZES, page-aligned)",
            hx(over)
        )));
    }
    Ok(line + "\n")
}

/// The one line of `--cave-fit`: `cave <flavour>: size 0x.., used 0x.., free N B` (N negative on an overflow).
#[must_use]
pub fn fit_line(name: &str, cave: i64, used: i64) -> String {
    format!("cave {name}: size 0x{}, used 0x{}, free {} B", crate::proc::hx(cave), crate::proc::hx(used), cave - used)
}

/// `--gc-analysis OUT [flavour flags] [--opt L] [--cc CC] [--copt -OX]`: the analysis link of one flavour (`cmod::analysis`,
/// #116) in a per-run temp dir; writes the sorted discarded symbols, one per line, to OUT. Builds nothing that ships.
fn gc_analysis(root: &str, args: &[String]) -> Result<String, crate::proc::Fail> {
    let bad = |m: String| crate::proc::Fail { code: 2, msg: m };
    let (kv, pos) = pairs(args, &FLAVOUR_SWITCHES).map_err(bad)?;
    let [out] = pos.as_slice() else {
        return Err(bad("usage: h720-build --gc-analysis OUT [--telem] [--playtest] [--agent] [--study] [--opt L]".into()));
    };
    let (mut f, mut opt_arg) = (Flags::default(), None);
    for (k, v) in &kv {
        match *k {
            "--telem" => f.telem = true,
            "--study" => f.study = true,
            "--playtest" => f.playtest = true,
            "--agent" => f.agent = true,
            "--dbg-stats" => f.dbg_stats = true,
            "--opt" => opt_arg = Some(*v),
            "--cc" | "--copt" => {}
            _ => return Err(bad(format!("--gc-analysis: unknown {k}"))),
        }
    }
    let tc = toolchain(&kv);
    let opt = flavour::optimization(opt_arg, &tc.copt).map_err(bad)?;
    let t = crate::image::TempDir::new("h720-gc-")?;
    let (syms, compiled) = cmod::analysis(&tc, root, &cmod::join(&t.path(), "gen"), &f.defines(), Some(&opt))?;
    let lines = |v: &[String]| {
        let mut text = v.join("\n");
        if !text.is_empty() {
            text.push('\n');
        }
        text
    };
    if let Some(dir) = std::path::Path::new(out).parent() {
        std::fs::create_dir_all(dir).map_err(|e| crate::proc::Fail::os(&e, &dir.to_string_lossy()))?;
    }
    // #120: the symbols this flavour compiles, next to the list (`x.gc.txt` -> `x.defs.txt`)
    let defs = out.strip_suffix(".gc.txt").map_or_else(|| format!("{out}.defs"), |p| format!("{p}.defs.txt"));
    std::fs::write(&defs, lines(&compiled)).map_err(|e| crate::proc::Fail::os(&e, &defs))?;
    std::fs::write(out, lines(&syms)).map_err(|e| crate::proc::Fail::os(&e, out))?;
    // #121: the per-function byte hashes of the analysis objects (`x.gc.txt` -> `x.fnhash.txt`), input of `dupbin`
    let fnh = out.strip_suffix(".gc.txt").map_or_else(|| format!("{out}.fnhash"), |p| format!("{p}.fnhash.txt"));
    let hashes = crate::elfhash::dir_hashes(&cmod::join(&t.path(), "gen"))?;
    std::fs::write(&fnh, lines(&hashes)).map_err(|e| crate::proc::Fail::os(&e, &fnh))?;
    // the analysis objects and link script, so a human can see why a symbol was discarded (`x.gc.txt` -> `x.obj/`)
    if let Some(stem) = out.strip_suffix(".gc.txt") {
        let keep = format!("{stem}.obj");
        let _ = std::fs::remove_dir_all(&keep);
        if std::fs::create_dir_all(&keep).is_ok() {
            for e in std::fs::read_dir(cmod::join(&t.path(), "gen")).into_iter().flatten().flatten() {
                if e.path().extension().is_some_and(|x| x == "o" || x == "ld") {
                    let _ = std::fs::copy(e.path(), std::path::Path::new(&keep).join(e.file_name()));
                }
            }
        }
    }
    Ok(format!("{}: {} discarded symbol(s) -> {out}\n", f.flavour(), syms.len()))
}

/// `--isa-flags MANIFEST_JSON`.
fn isa(args: &[String]) -> Result<String, String> {
    let [m] = args else { return Err("usage: h720-build --isa-flags MANIFEST_JSON".into()) };
    let v = json::parse(m).map_err(|e| format!("--isa-flags: {e}"))?;
    Ok(match flavour::isa_flags(&v) {
        Ok(f) => Value::Obj(vec![("flags".into(), Value::strs(&f))]).dumps(None) + "\n",
        Err(e) => err(&e),
    })
}

/// The whole command line: (exit code, stdout not yet printed).
#[must_use]
pub fn main(args: &[String]) -> (i32, String) {
    let (root, rest) = match args {
        [flag, dir, rest @ ..] if flag == "--root" => (dir.clone(), rest),
        _ => (std::env::current_dir().map_or_else(|_| ".".into(), |d| d.to_string_lossy().into_owned()), args),
    };
    // #488: refuse a binary compiled before cmod.rs changed (not for the questions that never touch a cave offset)
    if !matches!(rest.first().map(String::as_str), Some("--isa-flags" | "--add-section" | "-h" | "--help")) {
        if let Err(e) = cmod::check_fresh(&root) {
            eprintln!("{e}");
            return (3, String::new());
        }
    }
    let usage_err = |e: String| {
        eprintln!("h720-build: {e}");
        (2, String::new())
    };
    match rest.first().map(String::as_str) {
        Some("--info") => info(&root, &rest[1..]).map_or_else(usage_err, |o| (0, o)),
        Some("--isa-flags") => isa(&rest[1..]).map_or_else(usage_err, |o| (0, o)),
        Some("--c-module") => match c_module(&root, &rest[1..]) {
            Ok(o) => (0, o),
            Err(f) => {
                eprintln!("{}", f.msg);
                (f.code, String::new())
            }
        },
        Some("--cave-check") => match cave_check(&root, &rest[1..]) {
            Ok(o) => (0, o),
            Err(f) => {
                eprintln!("{}", f.msg);
                (f.code, String::new())
            }
        },
        Some("--cave-fit") => match cave_fit(&root, &rest[1..]) {
            Ok(o) => (0, o),
            Err(f) => {
                eprintln!("{}", f.msg);
                (f.code, String::new())
            }
        },
        Some("--gc-analysis") => match gc_analysis(&root, &rest[1..]) {
            Ok(o) => (0, o),
            Err(f) => {
                eprintln!("{}", f.msg);
                (f.code, String::new())
            }
        },
        Some("--add-section") => xbe::cli(&rest[1..]),
        _ => (build_cmd(&root, rest), String::new()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::proc::argv;

    fn p(a: &[&str]) -> Result<Namespace, Stop> {
        parse(&argv(a))
    }
    fn usage(a: &[&str]) -> String {
        match p(a) {
            Err(Stop::Usage(m)) => m,
            other => panic!("{a:?}: {other:?}"),
        }
    }

    #[test]
    fn argparse_forms() {
        let ns = p(&["t1", "--tel", "--opt=O3", "--cave-size", "0x6_e000", "--play", "--image-size", "xploder"]).unwrap();
        assert_eq!((ns.tag.as_str(), ns.opt.as_deref(), ns.cave_size), ("t1", Some("O3"), Some(0x6_E000)));
        assert!(ns.flags.telem && ns.flags.playtest && !ns.flags.agent);
        assert_eq!(p(&["--force", "t2"]).unwrap().tag, "t2");
        assert_eq!(p(&["--he"]), Err(Stop::Help));
        assert_eq!(p(&["-h", "x", "--bogus"]), Err(Stop::Help));
        assert_eq!(usage(&[]), "the following arguments are required: tag");
        assert_eq!(usage(&["x", "--bogus", "y"]), "unrecognized arguments: --bogus y");
        assert_eq!(usage(&["--bogus"]), "the following arguments are required: tag");
        assert_eq!(usage(&["x", "--o", "O2"]), "ambiguous option: --o could match --opt, --out, --owner-test");
        assert_eq!(usage(&["x", "--opt"]), "argument --opt: expected one argument");
        assert_eq!(usage(&["x", "--opt", "--telem"]), "argument --opt: expected one argument");
        assert_eq!(usage(&["x", "--telem=1"]), "argument --telem: ignored explicit argument '1'");
        assert_eq!(usage(&["x", "--image-size", "foo"]), "argument --image-size: invalid choice: 'foo' (choose from 'exact', 'xploder')");
        assert_eq!(usage(&["x", "--cave-size", "zz"]), "argument --cave-size: invalid <lambda> value: 'zz'");
        assert_eq!(p(&["x", "--cave-size", "-5"]).unwrap().cave_size, Some(-5));
    }

    #[test]
    fn cli_rejects_unknown_level() {
        assert_eq!(usage(&["t125", "--opt", "O4"]), "argument --opt: invalid choice: 'O4' (choose from 'O2', 'Os', 'O3')");
        assert_eq!(main(&argv(&["t125", "--opt", "O4"])).0, 2);
    }

    #[test]
    fn flavour_rules_and_tags() {
        let r = |a: &[&str], copt: &str| resolve(p(a).unwrap(), copt);
        assert_eq!(r(&["t1"], "-O2").unwrap().tag, "t1");
        assert_eq!(r(&["t1"], "-O3").unwrap().tag, "t1-o3");
        assert_eq!(r(&["t1", "--opt", "O2"], "-O2").unwrap().tag, "t1-o2");
        assert_eq!(r(&["t1"], "-O1").unwrap_err(), "unsupported optimization O1 (use --opt O2, Os or O3)");
        assert_eq!(r(&["t1-o3", "--opt", "Os"], "-O2").unwrap_err(), "tag optimization suffix conflicts with --opt Os");
        assert!(r(&["x", "--playtest", "--telem"], "-O2").unwrap_err().starts_with("--playtest is a release-based"));
        assert!(r(&["xpta"], "-O2").unwrap_err().starts_with("the tag contains \"pta\""));
        assert!(r(&["x", "--agent"], "-O2").unwrap_err().starts_with("--agent is a modifier"));
        assert!(r(&["x", "--playtest", "--agent"], "-O2").unwrap_err().contains("must contain \"pta\""));
        assert_eq!(r(&["x", "--guard"], "-O2").unwrap_err(), "--guard requires --telem");
        assert!(r(&["xo", "--owner-test"], "-O2").unwrap_err().contains("never release"));
        assert!(r(&["x", "--owner-test", "--telem"], "-O2").unwrap_err().contains("ending in \"o\""));
        assert_eq!(
            r(&["t381dpta", "--playtest", "--agent", "--dbg-stats"], "-O2").unwrap_err(),
            "--dbg-stats is not supported on ptagent (it has no room in its cave for the debug lines)"
        );
        assert!(r(&["t381", "--dbg-stats"], "-O2").unwrap_err().contains("ending in \"d\""));
        assert!(r(&["t381dr", "--dbg-stats"], "-O2").is_ok());
        let a = r(&["t215cop", "--owner-test", "--playtest"], "-O2").unwrap();
        assert_eq!((a.flags.flavour(), a.opt.as_str()), ("playtest", "O2"));
    }

    #[test]
    fn helper_modes() {
        let (c, o) = main(&argv(&["--info", "--telem", "--opt", "O3", "--tag", "t1"]));
        assert_eq!(c, 0);
        let v = json::parse(&o).unwrap();
        assert_eq!(v.get("tag"), Some(&Value::Str("t1-o3".into())));
        assert_eq!(v.get("occ_off"), Some(&Value::Int(cmod::OCC_OFF_FR)));
        assert_eq!(v.get("cave_size"), Some(&Value::Int(0xC_9000)));
        assert_eq!(v.get("c_defines"), Some(&Value::strs(&["TELEM", "FLIGHTREC"])));
        let (_, o) = main(&argv(&["--info", "--defines", "", "--tag", "t-o3", "--opt", "Os"]));
        assert!(o.starts_with("{\"error\": \"tag optimization suffix conflicts"), "{o}");
        let (_, o) = main(&argv(&["--info", "--defines", "PLAYTEST"]));
        assert_eq!(json::parse(&o).unwrap().get("occ_off"), Some(&Value::Int(cmod::OCC_OFF_PT)));
        let (_, o) = main(&argv(&["--isa-flags", "{\"cave_size\": 4096, \"flags\": {\"agent\": 1, \"playtest\": true}}"]));
        assert_eq!(o, "{\"flags\": [\"--playtest\", \"--agent\", \"--opt\", \"O2\", \"--cave-size\", \"0x1000\"]}\n");
        assert_eq!(main(&argv(&["--isa-flags", "{\"flags\": {}}"])).1, "{\"error\": \"KeyError: 'cave_size'\"}\n");
        assert_eq!(main(&argv(&["--info", "--bogus", "1"])).0, 2);
    }

    #[test]
    fn python_int() {
        for (s, v) in
            [("0x6E000", 0x6_E000), ("4096", 4096), ("0o17", 15), ("0b101", 5), ("-0x10", -16), (" 1_000 ", 1000), ("0x_1f", 31), ("00", 0)]
        {
            assert_eq!(py_int0(s), Some(v), "{s}");
        }
        for s in ["zz", "010", "1__0", "_1", "0x", "", "1_"] {
            assert_eq!(py_int0(s), None, "{s}");
        }
    }
}
