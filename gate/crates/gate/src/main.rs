//! gate - the Halo720 merge gate (D-proc-78, D-proc-79), a hard 10 min wall limit (D-proc-86): architecture
//! compliance on the changed code, every check a child process, all in parallel, one summary table, exit 1 on any FAIL.
//!
//! usage: cargo run --release -p gate -- [--base origin/main] [--head HEAD] [-j N] [--wall SECS] [--no-builds]
//!        gate --static [--base origin/main] [-j N]      (#202: the static rule checks only, no builds, no emulator)
//!        gate --fix-codemap [-j N]
//!        gate prep [--base origin/main] [-j N]      (#458: the one pre-gate command: clean tree, clippy, code map, --static)
//!        gate main-builds [--print] [--base origin/main] [-j N]      (#458: the shared main-build cache; the path is the last line)
//!        gate check alloc|stack|hotpath|selfcheck|meter|refs|seamtab|relint [--root DIR] [--dump]
//!        gate check frag --base REF --head REF [--root DIR]
//!        gate check integ --base MB [--write-baseline] [--root DIR]
//!        gate frag BASE [HEAD] [--root DIR]
//!        gate seamtab --write|--print [--root DIR]
//!        gate codemap [--root DIR] --check|--fix-drift|--write|--hooks|--rename OLD=NEW [--rename ...]|--sizes TAG [--builds DIR]|--card MODULE [--routine NAME]
//!        gate with-lock [--] CMD [ARGS...]      (CMD under the box-wide gate lock, #74)
//!        gate emu-run --tree DIR --suite NAME --flavour F --xbe X --map M --cache DIR --out DIR
//!        gate map|pack|ask|commentdiff|rules|paint ...   (the context tools, crates/ctx; was tools/ctx/*.py)
//! See gate/README.md for the checks and when each runs.
#![forbid(unsafe_code)]

mod admit;
mod builds;
mod emu;
mod git;
mod lock;
mod pool;
mod runner;
mod sys;

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use runner::{Job, Row, Verdict};

const USAGE: &str = "usage: gate [--base REF] [--head REF] [-j N] [--wall SECS] [--no-builds] [--allow-dirty]\n       gate --static [--base REF] [-j N]      (the rule checks only, seconds, no builds; not a merge verdict)\n       gate --fix-codemap [-j N]\n       gate prep [--base REF] [-j N] [--allow-dirty]      (clean tree, clippy, code map, --static: run before the gate)\n       gate main-builds [--print] [--base REF] [-j N]      (the shared main-build cache: builds origin/main when missing, prints its path)\n       gate check alloc|stack|hotpath|selfcheck|meter|refs|seamtab|relint [--root DIR] [--dump]\n       gate check frag --base REF --head REF [--root DIR]\n       gate check dpath --xbe FILE [--stock FILE]\n       gate check integ --base MB [--write-baseline] [--no-analysis] [--root DIR]\n       gate frag BASE [HEAD] [--root DIR]\n       gate seamtab --write|--print [--root DIR]\n       gate codemap [--root DIR] --check|--fix-drift|--write|--hooks|--rename OLD=NEW [--rename ...]|--sizes TAG [--builds DIR]|--card MODULE [--routine NAME]\n       gate with-lock [--] CMD [ARGS...]\n       gate emu-run --tree DIR --suite NAME --flavour F --xbe X --map M --cache DIR --out DIR\n       gate map [--root DIR] [--capture-sizes TAG]\n       gate pack TASK [--max-tokens N] [--repo DIR] [-o FILE] [--module M ...]\n       gate ask QUESTION [--box HOST] [--haiku] [--repo DIR]\n       gate commentdiff BEFORE AFTER\n       gate rules [--root DIR]\n       gate paint --browser CHROME --out DIR [--root DIR]";
/// D-proc-86 (was D-proc-78's 20 min): 10 min hard wall limit.
const WALL_SECS: u64 = 10 * 60;

#[allow(clippy::struct_excessive_bools)] // independent command-line switches
struct Opts {
    base: String,
    head: String,
    jobs: usize,
    wall: u64,
    builds: bool,
    fix_codemap: bool,
    /// #202: only the static rule checks, no builds, no emulator, no test jobs
    static_only: bool,
    /// #452: run on a dirty tree (local experiments); prints a WARN
    allow_dirty: bool,
}

fn parse(args: &[String]) -> Result<Opts, String> {
    let mut o = Opts {
        base: "origin/main".into(),
        head: "HEAD".into(),
        jobs: std::thread::available_parallelism().map_or(4, std::num::NonZero::get),
        wall: WALL_SECS,
        builds: true,
        fix_codemap: false,
        static_only: false,
        allow_dirty: false,
    };
    let mut it = args.iter();
    while let Some(a) = it.next() {
        let mut val = || it.next().cloned().ok_or_else(|| format!("{a} needs a value"));
        match a.as_str() {
            "--base" => o.base = val()?,
            "--head" => o.head = val()?,
            "-j" => o.jobs = val()?.parse().map_err(|_| "-j needs a number".to_owned())?,
            "--wall" => o.wall = val()?.parse().map_err(|_| "--wall needs seconds".to_owned())?,
            "--no-builds" => o.builds = false,
            "--fix-codemap" => o.fix_codemap = true,
            "--static" => o.static_only = true,
            "--allow-dirty" => o.allow_dirty = true,
            "-h" | "--help" => return Err(String::new()),
            _ => return Err(format!("unknown argument {a}")),
        }
    }
    if o.static_only && (o.fix_codemap || o.head != "HEAD") {
        return Err("--static checks the working tree at HEAD: it takes neither --fix-codemap nor --head".to_owned());
    }
    if o.wall > WALL_SECS {
        return Err(format!("--wall above the {WALL_SECS} s limit (D-proc-86)"));
    }
    Ok(o)
}

fn repo_root() -> Result<PathBuf, String> {
    let cwd = std::env::current_dir().map_err(|e| e.to_string())?;
    git::git(&cwd, &["rev-parse", "--show-toplevel"]).map(PathBuf::from)
}

/// `gate check dpath --xbe FILE [--stock FILE]` (#257): reads one built image, no tree.
fn dpath_cmd(args: &[String]) -> ExitCode {
    let (mut xbe, mut stock) = (None, None);
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--xbe" => xbe = it.next().map(PathBuf::from),
            "--stock" => stock = it.next().map(PathBuf::from),
            _ => {
                eprintln!("gate check dpath: unknown argument {a}\n{USAGE}");
                return ExitCode::from(2);
            }
        }
    }
    let Some(x) = xbe else {
        eprintln!("gate check dpath needs --xbe FILE\n{USAGE}");
        return ExitCode::from(2);
    };
    let (ok, out) = checks::dpath::check(&x, stock.as_deref());
    for l in out {
        println!("{l}");
    }
    if ok { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}

/// `gate check reldev --xbe FILE --stock FILE --map FILE [--dev-map FILE ...] [--root DIR]` (#445): the release image and map.
fn reldev_cmd(args: &[String]) -> ExitCode {
    if let [flag, file] = args
        && flag == "--dump"
    {
        return match checks::reldev::dump(Path::new(file)) {
            Ok(v) => {
                for l in &v {
                    println!("{l}");
                }
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("{e}");
                ExitCode::FAILURE
            }
        };
    }
    let (mut xbe, mut stock, mut map, mut root) = (None, None, None, PathBuf::from("."));
    let mut dev_maps = Vec::new();
    let mut residue_out: Option<PathBuf> = None;
    let mut it = args.iter();
    while let Some(a) = it.next() {
        let v = it.next().map(PathBuf::from);
        match (a.as_str(), v) {
            ("--xbe", v) => xbe = v,
            ("--stock", v) => stock = v,
            ("--map", v) => map = v,
            ("--root", Some(v)) => root = v,
            ("--dev-map", Some(v)) => dev_maps.push(v),
            ("--write-residue", v) => residue_out = v,
            _ => {
                eprintln!("gate check reldev: bad argument {a}\n{USAGE}");
                return ExitCode::from(2);
            }
        }
    }
    let (Some(x), Some(m)) = (xbe, map) else {
        eprintln!("gate check reldev needs --xbe FILE --map FILE\n{USAGE}");
        return ExitCode::from(2);
    };
    let (ok, out) = checks::reldev::check(&checks::reldev::Input {
        root: &root,
        xbe: &x,
        stock: stock.as_deref(),
        map: &m,
        dev_maps: &dev_maps,
        floors: (checks::reldev::MIN_SEEN_C, checks::reldev::MIN_SEEN_ASM),
        residue_out: residue_out.as_deref(),
    });
    for l in out {
        println!("{l}");
    }
    if ok { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}

/// `gate check NAME`: one architecture check in this process.
fn check(args: &[String]) -> ExitCode {
    let Some(name) = args.first() else {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    };
    let mut root = None;
    let (mut dump, mut write_baseline, mut no_analysis) = (false, false, false);
    let (mut base, mut head) = (None, None);
    let mut it = args[1..].iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--root" => root = it.next().map(PathBuf::from),
            "--base" => base = it.next().cloned(),
            "--head" => head = it.next().cloned(),
            "--dump" => dump = true,
            "--write-baseline" => write_baseline = true,
            "--no-analysis" => no_analysis = true,
            _ => {
                eprintln!("gate check: unknown argument {a}\n{USAGE}");
                return ExitCode::from(2);
            }
        }
    }
    let root = match root.map_or_else(repo_root, Ok) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("gate check: {e}");
            return ExitCode::from(2);
        }
    };
    if dump {
        let lines = match name.as_str() {
            "alloc" => archcheck::alloc::dump(&root),
            "stack" => archcheck::stack::dump(&root),
            "hotpath" => archcheck::hotpath::dump(&root),
            _ => {
                eprintln!("gate check: --dump is for alloc, stack and hotpath\n{USAGE}");
                return ExitCode::from(2);
            }
        };
        for l in lines {
            println!("{l}");
        }
        return ExitCode::SUCCESS;
    }
    // the checks ported from Python (048g): their own report formats
    let lines = |ok: bool, lines: &[String]| {
        for l in lines {
            println!("{l}");
        }
        if ok { ExitCode::SUCCESS } else { ExitCode::FAILURE }
    };
    match name.as_str() {
        "refs" => {
            let (ok, out) = checks::refcheck::report(&root);
            return lines(ok, &out);
        }
        "seamtab" => {
            let (ok, out) = checks::seamtab::check(&root);
            return lines(ok, &[out]);
        }
        "relint" => {
            let (ok, out) = checks::relint::check(&root);
            return lines(ok, &[out]);
        }
        "integ" => {
            let Some(b) = base else {
                eprintln!("gate check integ needs --base MB\n{USAGE}");
                return ExitCode::from(2);
            };
            let (ok, out) = checks::integ::run_with(&root, &b, write_baseline, no_analysis);
            return lines(ok, &out);
        }
        "frag" => {
            let (Some(b), Some(h)) = (base, head) else {
                eprintln!("gate check frag needs --base REF --head REF\n{USAGE}");
                return ExitCode::from(2);
            };
            // the gate's row: WARN findings pass, a FAIL fails
            return match checks::frag::run(&root, &b, &h) {
                Ok(o) => lines(o.code() < 2, &[o.report()]),
                Err(e) => lines(false, &[checks::frag::fail_line(&e)]),
            };
        }
        _ => {}
    }
    let report = match name.as_str() {
        "alloc" => archcheck::alloc::run(&root),
        "stack" => archcheck::stack::run(&root),
        "hotpath" => archcheck::hotpath::run(&root),
        "selfcheck" => archcheck::selfcheck::run(&root),
        "meter" => archcheck::meter::run(&root),
        _ => {
            eprintln!("gate check: unknown check {name}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    print!("{}", report.text());
    if report.ok { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}

/// `--root DIR` among `args` (else the repository of the working directory), and the other arguments.
fn root_and_rest(args: &[String]) -> Result<(PathBuf, Vec<String>), String> {
    let mut root = None;
    let mut rest = Vec::new();
    let mut it = args.iter();
    while let Some(a) = it.next() {
        if a == "--root" {
            root = Some(PathBuf::from(it.next().ok_or("--root needs a value")?));
        } else {
            rest.push(a.clone());
        }
    }
    Ok((root.map_or_else(repo_root, Ok)?, rest))
}

/// `gate frag BASE [HEAD] [--root DIR]`: fragcheck as `tools/ctx/fragcheck.py` ran it (exit 0 OK, 1 WARN, 2 FAIL).
fn frag_cmd(args: &[String]) -> ExitCode {
    let (root, rest) = match root_and_rest(args) {
        Ok(x) => x,
        Err(e) => {
            println!("{}", checks::frag::fail_line(&e));
            return ExitCode::from(2);
        }
    };
    let (base, head) = match rest.as_slice() {
        [b] => (b.as_str(), "HEAD"),
        [b, h] => (b.as_str(), h.as_str()),
        _ => {
            eprintln!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    match checks::frag::run(&root, base, head) {
        Ok(o) => {
            println!("{}", o.report());
            ExitCode::from(o.code())
        }
        Err(e) => {
            println!("{}", checks::frag::fail_line(&e));
            ExitCode::from(2)
        }
    }
}

/// `gate seamtab --write|--print [--root DIR]`: generates `src/seam_tab.h` from `tools/seam_progs.toml`.
fn seamtab_cmd(args: &[String]) -> ExitCode {
    let (root, rest) = match root_and_rest(args) {
        Ok(x) => x,
        Err(e) => {
            eprintln!("gate seamtab: {e}");
            return ExitCode::from(2);
        }
    };
    let text = match checks::seamtab::generate(&root) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("gate seamtab: {e}");
            return ExitCode::FAILURE;
        }
    };
    match rest.iter().map(String::as_str).collect::<Vec<_>>().as_slice() {
        ["--print"] => {
            print!("{text}");
            ExitCode::SUCCESS
        }
        ["--write"] => {
            let out = root.join(checks::seamtab::OUT);
            match std::fs::write(&out, &text) {
                Ok(()) => {
                    println!("wrote {} {} bytes", out.display(), text.len());
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    eprintln!("gate seamtab: {}: {e}", out.display());
                    ExitCode::FAILURE
                }
            }
        }
        _ => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}

/// `gate codemap`: the code map (D-arch-2) of a tree, in this process.
fn codemap_cmd(args: &[String]) -> ExitCode {
    let mut root = None;
    let (mut mode, mut tag, mut builds, mut module, mut routine) = (None, None, None, None, None);
    let mut renames: Vec<String> = Vec::new();
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--root" => root = it.next().map(PathBuf::from),
            "--builds" => builds = it.next().map(PathBuf::from),
            "--routine" => routine = it.next().cloned(),
            "--check" | "--fix-drift" | "--write" | "--hooks" => mode = Some(a.clone()),
            "--rename" => {
                mode = Some(a.clone());
                renames.push(it.next().cloned().unwrap_or_default());
            }
            "--sizes" => {
                mode = Some(a.clone());
                tag = it.next().cloned();
            }
            "--card" => {
                mode = Some(a.clone());
                module = it.next().cloned();
            }
            _ => mode = Some(format!("?{a}")),
        }
    }
    let root = match root.map_or_else(repo_root, Ok) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("gate codemap: {e}");
            return ExitCode::from(2);
        }
    };
    let done = |r: Result<Vec<String>, String>| match r {
        Ok(wrote) => {
            for w in &wrote {
                println!("wrote {w}");
            }
            println!("codemap: {} file(s) changed", wrote.len());
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("gate codemap: {e}");
            ExitCode::FAILURE
        }
    };
    match (mode.as_deref(), tag, module) {
        (Some(m @ ("--check" | "--fix-drift")), ..) => {
            let o = if m == "--check" { codemap::check::check(&root) } else { codemap::check::fix_drift(&root) };
            for l in &o.lines {
                println!("{l}");
            }
            if o.ok { ExitCode::SUCCESS } else { ExitCode::FAILURE }
        }
        (Some("--rename"), ..) => match renames.iter().map(|r| codemap::rename::parse_pair(r)).collect::<Result<Vec<_>, _>>() {
            Ok(pairs) => done(codemap::rename::rename(&root, &pairs).map(|r| {
                r.notes.iter().for_each(|n| println!("codemap: {n}"));
                r.wrote
            })),
            Err(e) => done(Err(e)),
        },
        (Some("--write"), ..) => done(codemap::check::write_all(&root)),
        (Some("--hooks"), ..) => done(codemap::check::write_hooks(&root)),
        (Some("--sizes"), Some(tag), _) => done(codemap::check::write_sizes(&root, &tag, builds.as_deref())),
        (Some("--card"), _, Some(m)) => match codemap::check::load(&root).and_then(|d| codemap::check::card(&d, &m, routine.as_deref())) {
            Ok(text) => {
                print!("{text}");
                ExitCode::SUCCESS
            }
            Err(e) => {
                eprintln!("gate codemap: {e}");
                ExitCode::FAILURE
            }
        },
        _ => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}

/// `gate --fix-codemap`: refreshes the size evidence and everything derived from it. Builds the five measured
/// flavours of HEAD in a cached worktree (in parallel), captures sizes.tsv from them, then regenerates hooks.tsv, the
/// cards and the reports in this checkout. Refuses uncommitted product source (the evidence binds to HEAD's src/).
fn fix_codemap(o: &Opts) -> Result<bool, String> {
    let root = repo_root()?;
    // first, before the base check and the lock wait: the one thing the author must know is to commit src/ (#155)
    uncommitted_src(&root)?;
    check_base(&root)?;
    let _admitted = admit::admit(&cache_dir(), &mut |l| println!("gate: {l}"));
    let _lock = take_lock(&root)?;
    let t0 = Instant::now();
    let head = git::commit(&root, "HEAD")?;
    let cache = cache_dir();
    let wt = cache.join("wt").join(format!("fix-{}-{}", short(&head), std::process::id()));
    std::fs::create_dir_all(cache.join("wt")).map_err(|e| e.to_string())?;
    git::worktree_add(&root, &wt, &head)?;
    let result = (|| {
        builds::copy_stock(&root, &wt)?;
        let tag = format!("cm{}", &head[..7]);
        let logdir = root.join("gate/target/gate-logs").join(format!("fix-codemap-{}", std::process::id()));
        std::fs::create_dir_all(&logdir).map_err(|e| format!("{}: {e}", logdir.display()))?;
        println!("fix-codemap: building {} flavour(s) of {} as {tag}* in {}", builds::MEASURED.len(), short(&head), wt.display());
        let deadline = t0 + Duration::from_secs(WALL_SECS);
        let rows = runner::run(builds::measured_jobs(&wt, &tag), o.jobs, deadline, &wall_text(WALL_SECS), &logdir);
        let failed: Vec<&Row> = rows.iter().filter(|r| r.verdict != Verdict::Pass).collect();
        if !failed.is_empty() {
            print!("{}", runner::table(&rows));
            return Err(format!("{} build(s) failed; logs in {}", failed.len(), logdir.display()));
        }
        let mut wrote = codemap::check::write_sizes(&root, &tag, Some(&wt.join("builds")))?;
        wrote.extend(codemap::check::write_all(&root)?);
        Ok(wrote)
    })();
    git::worktree_remove(&root, &wt);
    let wrote = result?;
    for w in &wrote {
        println!("wrote {w}");
    }
    let o = codemap::check::check(&root);
    for l in &o.lines {
        println!("{l}");
    }
    println!("fix-codemap: {} file(s) changed in {:.0} s; commit them", wrote.len(), t0.elapsed().as_secs_f64());
    Ok(o.ok)
}

/// Rough seconds alone of one host test module, for longest-first ordering only.
const HOST_EST: u32 = 5;

/// #572: seconds one host test (or the load of its module) may run before `tests/host/gate_run.py` dumps every thread's
/// stack, names the module and the test, and kills the module's process tree. Measured alone: the slowest single tests are
/// `test_check_isa` `test_sse1_passes` 29.9 s, `test_sse2_mm_form_fails` 23.9 s and `test_sse2_xmm_fails` 15.8 s. The
/// slowest module passed in 396.7 s under -j 12 against 63.5 s alone (load factor 4.7 to 6.2), so 30 s alone is 140 to
/// 186 s loaded. 300 s is over 1.5x that worst case and well under the 600 s wall: a hang costs 5 min, not the wall. Each
/// module run logs its slowest test (`slowest: <id> N.N s`) for tuning this.
const HOST_TEST_LIMIT_SECS: u32 = 300;

/// The tool host tests that run only when their tool changes (#374 S3): test file -> the files it exercises (a path ending
/// in `/` is a folder). A change to one of them, or to the test file itself, runs the test; any other change is a SKIP row.
/// The other `tests/host` modules (process and tooling rules) always run.
const TOOL_TESTS: [(&str, &[&str]); 4] = [
    ("test_deploy_safety.py", &[
        "tools/deploy_safety.py",
        "tools/xbox_agent.py",
        "tools/fr_log.py",
        "tools/hw.py",
        "tools/hw_bridge.py",
        "tools/measure/pte_job.py",
    ]),
    ("test_deploy_boots.py", &["tools/xbox_agent.py", "tools/hw.py", "tools/deploy_safety.py", "tools/fr_log.py"]),
    ("test_crash_test_job.py", &["tools/measure/crash_test_job.py", "tools/hw.py", "tools/deploy_safety.py"]),
    ("test_routing.py", &["tools/pm/routing/"]),
];

/// The tool files of `test` that `changed` touches (empty: none, or `test` is not a tool test); the test file counts.
fn tool_test_hit<'a>(test: &str, changed: &'a [String]) -> Option<Vec<&'a str>> {
    let (_, files) = TOOL_TESTS.iter().find(|(t, _)| *t == test)?;
    let own = format!("tests/host/{test}");
    let hit: Vec<&str> = changed.iter().map(String::as_str).filter(|c| *c == own || files.iter().any(|f| c.starts_with(f))).collect();
    Some(hit)
}

/// One job per tests/host module; `H720_GATE` names this gate binary (`tools/re/re.py lint` runs its relint). A tool test
/// ([`TOOL_TESTS`]) whose tool files the change leaves alone is a SKIP row instead.
fn host_jobs(tree: &Path, exe: &str, changed: &[String], rows: &mut Vec<Row>) -> Vec<Job> {
    let mut names: Vec<String> = std::fs::read_dir(tree.join("tests/host"))
        .map(|rd| rd.flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect())
        .unwrap_or_default();
    names.retain(|n| n.starts_with("test_") && Path::new(n).extension().is_some_and(|e| e == "py"));
    names.sort();
    let mut jobs = Vec::new();
    for n in &names {
        let stem = n.trim_end_matches(".py");
        if tool_test_hit(n, changed).is_some_and(|hit| hit.is_empty()) {
            rows.push(Row::new(format!("host {stem}"), Verdict::Skip, "no change to its tool files or the test (#374 S3)"));
            continue;
        }
        let py = sys::python();
        let argv = [py.as_str(), "tests/host/gate_run.py", "-s", "tests/host", "-p", n];
        let limit = HOST_TEST_LIMIT_SECS.to_string();
        jobs.push(Job::new(format!("host {stem}"), &argv, tree, HOST_EST).env("H720_GATE", exe).env("H720_TEST_LIMIT", &limit));
    }
    jobs
}

/// `--fix-codemap` measures the builds of HEAD, so product source (src/) must be committed; says what to do.
///
/// # Errors
/// git fails, or src/ has uncommitted changes.
fn uncommitted_src(root: &Path) -> Result<(), String> {
    let dirty = git::git(root, &["status", "--porcelain", "--", "src"])?;
    if dirty.is_empty() {
        return Ok(());
    }
    Err(format!(
        "--fix-codemap needs src/ committed first (the size evidence binds to HEAD); run `git add -A src && git commit`, then re-run. \
         For line-number drift alone (no size change) `gate codemap --fix-drift` works on an uncommitted tree. Uncommitted:\n{dirty}"
    ))
}

/// What a missing `base/` needs (the stock xbe the builds and host tests read). A new worktree is best made with
/// `tools/wt_setup.sh BRANCH DIR`, which creates it and copies base/ and re/maps/.
const BASE_FIX: &str = "cp -a <the PM checkout>/base base   (or make worktrees with tools/wt_setup.sh BRANCH DIR)";

/// Fails fast, before the lock and any job: a checkout without `base/defaultHaloCE.xbe` fails its builds and host tests
/// minutes into the run.
fn check_base(root: &Path) -> Result<(), String> {
    if root.join("base/defaultHaloCE.xbe").is_file() {
        Ok(())
    } else {
        Err(format!("base/ missing: {BASE_FIX}   (run it in {})", root.display()))
    }
}

/// The box-wide lock (#74), with the wait reported; the wall of a run counts from the moment this returns.
fn take_lock(root: &Path) -> Result<lock::Held, String> {
    take_lock_to(root, &mut |l| println!("gate: {l}"))
}

/// [`take_lock`] saying its waits through `say` (`gate main-builds --print` keeps stdout for the path).
fn take_lock_to(root: &Path, say: &mut dyn FnMut(&str)) -> Result<lock::Held, String> {
    // #202: the holder's name is what a waiting gate prints once ("waiting for the gate lock ... (<who>, pid, since)")
    let branch = git::git(root, &["rev-parse", "--abbrev-ref", "HEAD"]).unwrap_or_default();
    let who = format!("a gate run of branch {branch} in {}", root.display());
    let held = lock::acquire(&lock::path(&cache_dir()), &who, say)?;
    say(&format!("lock wait {:.1} s (the wall below counts from the lock and the CPU slots, D-proc-113)", held.waited.as_secs_f64()));
    Ok(held)
}

fn cache_dir() -> PathBuf {
    if let Some(c) = std::env::var_os("GATE_CACHE") {
        return PathBuf::from(c);
    }
    sys::home().join(".cache/halo720-gate")
}

fn short(sha: &str) -> &str {
    &sha[..12.min(sha.len())]
}

/// Rough seconds alone of each gate test binary (measured on the 6-core WSL), for longest-first ordering only.
fn self_test_est(name: &str) -> u32 {
    match name {
        "codemap/tree" => 47,
        "build/folders" => 25,
        "ctx/ctx" => 20,
        "gate/lock" => 9,
        _ => 5,
    }
}

/// #131: the gate's own tests as one build job and one job per test binary that needs it, so the binaries run side by
/// side (`cargo test` runs them one after the other: ~75 s of the old 187 s job). The binaries come from the crates'
/// files (`src/lib.rs`, `src/main.rs` or `src/bin`, `tests/*.rs`, `tests/*/main.rs`), so a new test file is a new job;
/// a manifest with a `[[test]]` or `[lib]` section or a `path` other than `src/main.rs`, or a crate that cannot be read, falls back to the
/// one `cargo test --workspace` job (fail safe: nothing goes unrun). Doc tests run as their own job.
fn self_test_jobs(tree: &Path, cargo: &str, manifest: &str, target: &str) -> Vec<Job> {
    let env = |j: Job| j.env("CARGO_TARGET_DIR", target).env("CARGO_INCREMENTAL", "0").env("CARGO_PROFILE_DEV_DEBUG", "0");
    let whole = || vec![env(Job::new("gate tests", &[cargo, "test", "--workspace", "--manifest-path", manifest], tree, 200))];
    let names = |dir: &Path| -> Option<Vec<String>> {
        let mut v: Vec<String> = std::fs::read_dir(dir).ok()?.flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect();
        v.sort();
        Some(v)
    };
    let Some(crates) = names(&tree.join("gate/crates")) else { return whole() };
    let mut specs: Vec<(String, Vec<String>)> = Vec::new();
    for c in &crates {
        let dir = tree.join("gate/crates").join(c);
        let Ok(toml) = std::fs::read_to_string(dir.join("Cargo.toml")) else { return whole() };
        let odd_path = toml.lines().any(|l| l.trim_start().starts_with("path") && l.replace(' ', "") != "path=\"src/main.rs\"");
        if ["[[test]]", "[lib]"].iter().any(|k| toml.contains(k)) || odd_path {
            return whole();
        }
        let mut unit = Vec::new();
        if dir.join("src/lib.rs").is_file() {
            unit.push("--lib".to_owned());
        }
        if dir.join("src/main.rs").is_file() || dir.join("src/bin").is_dir() {
            unit.push("--bins".to_owned());
        }
        if !unit.is_empty() {
            specs.push((c.clone(), [vec!["-p".to_owned(), c.clone()], unit].concat()));
        }
        for t in names(&dir.join("tests")).unwrap_or_default() {
            let stem = t
                .strip_suffix(".rs")
                .map(str::to_owned)
                .or_else(|| dir.join("tests").join(&t).join("main.rs").is_file().then(|| t.clone()));
            if let Some(stem) = stem {
                specs.push((format!("{c}/{stem}"), vec!["-p".to_owned(), c.clone(), "--test".to_owned(), stem]));
            }
        }
    }
    if specs.is_empty() {
        return whole();
    }
    let build_name = "gate tests compile";
    let mut jobs = vec![env(Job::new(build_name, &[cargo, "test", "--workspace", "--no-run", "--manifest-path", manifest], tree, 120))];
    for (name, args) in specs {
        let mut argv = vec![cargo.to_owned(), "test".to_owned(), "--manifest-path".to_owned(), manifest.to_owned()];
        argv.extend(args);
        let argv: Vec<&str> = argv.iter().map(String::as_str).collect();
        jobs.push(env(Job::new(format!("gate tests {name}"), &argv, tree, self_test_est(&name))).needs(build_name));
    }
    let doc = [cargo, "test", "--workspace", "--doc", "--manifest-path", manifest];
    jobs.push(env(Job::new("gate tests doc", &doc, tree, 5)).needs(build_name));
    jobs
}

/// The in-process rule checks of the tree, as jobs: the part of the full gate that needs no build (and of `--static`).
fn static_jobs(tree: &Path, exe: &str) -> Vec<Job> {
    let tree_s = tree.to_string_lossy().into_owned();
    let mut jobs = Vec::new();
    for c in ["alloc", "stack", "hotpath", "selfcheck"] {
        jobs.push(Job::new(c, &[exe, "check", c, "--root", &tree_s], tree, 1));
    }
    // #326 (#317 S0): the profiling module's meter check, WARN mode: it passes and prints its exception list in the log
    jobs.push(Job::new("meter", &[exe, "check", "meter", "--root", &tree_s], tree, 1).show());
    // (the codemap check is not a job: it runs first, in `gate`, because it may regenerate files other jobs read)
    // generated files and link checks in sync with the tree, in Rust since 048g (were seam_gen.py --check, refcheck.py,
    // re.py lint)
    for (name, check, est) in [("seamtab", "seamtab", 1), ("refcheck", "refs", 2), ("re lint", "relint", 1)] {
        jobs.push(Job::new(name, &[exe, "check", check, "--root", &tree_s], tree, est));
    }
    jobs
}

/// The Pentium III rule (#374 S3): one `isa <flavour>` row per flavour the gate builds (release, telem, ptagent),
/// `tools/check_isa.py` on the head tree. Independent jobs, so the pool runs them side by side (about 30 s each, they
/// compile the C module themselves and do not wait for the gate's builds). The build does not run it, so this is its only
/// run on the real code (`tests/host/test_check_isa.py` feeds it scratch asm with SSE2 in it).
/// The ISA checker itself: a change to it runs the isa rows even when no product code changed.
const ISA_TOOL: &str = "tools/check_isa.py";

/// Whether the isa rows run: builds are on, and product code or the checker itself changed.
fn isa_wanted(builds: bool, product: bool, changed: &[String]) -> bool {
    builds && (product || changed.iter().any(|f| f == ISA_TOOL))
}

fn isa_jobs(tree: &Path) -> Vec<Job> {
    builds::FLAVOURS
        .iter()
        .map(|(f, _, flags)| {
            let py = sys::python();
            let mut argv = vec![py.as_str(), "tools/check_isa.py"];
            argv.extend(flags.iter());
            Job::new(format!("isa {f}"), &argv, tree, 30)
        })
        .collect()
}

/// The checks that run on the head tree, and SKIP rows for those the change does not need.
fn tree_jobs(tree: &Path, changed: &[String], rows: &mut Vec<Row>) -> Result<Vec<Job>, String> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let exe = exe.to_string_lossy();
    let mut jobs = static_jobs(tree, &exe);
    jobs.extend(host_jobs(tree, &exe, changed, rows));
    let cargo = std::env::var("CARGO").unwrap_or_else(|_| "cargo".into());
    let manifest = tree.join("gate/Cargo.toml").to_string_lossy().into_owned();
    let target = |sub: &str| tree.join("gate/target").join(sub).to_string_lossy().into_owned();
    let gate_changed = changed.iter().any(|f| f.starts_with("gate/"));
    // the architecture rule "the release build needs neither src/dev nor src/playtest" (gate/crates/build/tests/folders.rs): a
    // gate/ change already runs it inside `gate tests build/folders`, a src/ change runs it alone, anything else skips it
    if gate_changed {
        rows.push(Row::new("build folders", Verdict::Skip, "covered by gate tests build/folders (gate/ changed)"));
    } else if changed.iter().any(|f| f.starts_with("src/")) {
        let argv = [&cargo, "test", "--manifest-path", &manifest, "-p", "build", "--test", "folders"];
        jobs.push(
            Job::new("build folders", &argv, tree, 40)
                .env("CARGO_TARGET_DIR", &target("folders"))
                .env("CARGO_INCREMENTAL", "0")
                .env("CARGO_PROFILE_DEV_DEBUG", "0"),
        );
    } else {
        rows.push(Row::new("build folders", Verdict::Skip, "nothing under src/ or gate/ changed"));
    }
    if !gate_changed {
        // #374 S3: the gate's own tests, doc tests and clippy judge the gate's code, so they run only when it changed
        // (the compile alone was 125-168 s, the critical path of every run)
        rows.push(Row::new("gate tests", Verdict::Skip, "nothing under gate/ changed"));
        rows.push(Row::new("gate clippy", Verdict::Skip, "nothing under gate/ changed"));
        return Ok(jobs);
    }
    // 048i: the longest job of every gate run that changes gate/ (about 110 s of compile from cold), so it starts first; a
    // fresh target dir gains nothing from incremental state or debug info (cold compile 136 -> 110 s, 1.5 GB -> 134 MB)
    jobs.extend(self_test_jobs(tree, &cargo, &manifest, &target("selftest")));
    let clippy: Vec<&str> = std::iter::once(cargo.as_str()).chain(clippy_args(&manifest)).collect();
    jobs.push(Job::new("gate clippy", &clippy, tree, 60).env("CARGO_TARGET_DIR", &target("clippy")).env("CARGO_INCREMENTAL", "0"));
    let deps = |f: &String| f.ends_with("Cargo.toml") || f.ends_with("Cargo.lock") || f.ends_with("deny.toml");
    if changed.iter().any(|f| f.starts_with("gate/") && deps(f)) {
        let deny = [&cargo, "deny", "--manifest-path", &manifest, "check", "bans", "licenses", "sources"];
        jobs.push(Job::new("gate deny", &deny, tree, 5));
    } else {
        rows.push(Row::new("gate deny", Verdict::Skip, "no gate dependency file changed"));
    }
    Ok(jobs)
}

/// The emulator suites this change runs (`gate/emu_suites.toml`, `crate::emu`), each with the file that selected it. A
/// table that does not load, or a suite whose helpers cannot be derived, is a FAIL row (fail closed); a KEEP suite
/// the change does not touch is a SKIP row.
fn emu_plan(
    tree: &Path,
    changed: &[String],
    product: &dyn Fn(&str) -> bool,
    pipeline: &dyn Fn(&str) -> bool,
    rows: &mut Vec<Row>,
) -> Vec<(emu::Suite, String)> {
    let (table, modules) = match emu::load(tree) {
        Ok(x) => x,
        Err(e) => {
            rows.push(Row::new("emu table", Verdict::Fail, e));
            return vec![];
        }
    };
    let mut closures = Vec::new();
    let mut broken = BTreeSet::new();
    for s in &table.keep {
        match emu::closure(tree, &s.file()) {
            Ok(c) => closures.push(c),
            Err(e) => {
                rows.push(Row::new(format!("emu {}", s.name), Verdict::Fail, e));
                broken.insert(s.name.clone());
                closures.push(BTreeSet::new());
            }
        }
    }
    let picked = emu::select(&table, &modules, &closures, changed, product, pipeline);
    let n = picked.iter().filter(|p| p.is_some()).count();
    rows.push(Row::new(
        "emu table",
        Verdict::Pass,
        format!("{} suite(s), every tests/emu_*.py classified; {n} selected", table.keep.len()),
    ));
    let mut out = Vec::new();
    for (s, why) in table.keep.into_iter().zip(picked) {
        if broken.contains(&s.name) {
            continue;
        }
        match why {
            Some(w) => {
                println!("emu {}: selected by {w}; flavours {}", s.name, s.flavours.join(", "));
                out.push((s, w));
            }
            None => rows.push(Row::new(
                format!("emu {}", s.name),
                Verdict::Skip,
                format!("no change to modules {} or its helpers", s.modules.join(", ")),
            )),
        }
    }
    out
}

fn print_pipeline(pipe: &archcheck::pipeline::Pipeline) {
    println!("build pipeline (product): {}", pipe.files.iter().cloned().collect::<Vec<_>>().join(", "));
    if !pipe.wide.is_empty() {
        println!("build pipeline fails closed, all of tools/ is product: {}", pipe.wide.join("; "));
    }
    if !pipe.py_literals.is_empty() {
        let lits: Vec<&str> = pipe.py_literals.iter().map(String::as_str).collect();
        println!("build pipeline .py path literals (a changed file ending in one is product): {}", lits.join(", "));
    }
}

/// One `gate emu-run` job per selected suite and flavour, on the head build (waiting for its build job when it is
/// being built). Without a head side (`--no-builds`) the suites SKIP; a flavour with no head build FAILs.
fn emu_jobs(
    suites: &[(emu::Suite, String)],
    head: Option<&builds::Side>,
    tree: &Path,
    logdir: &Path,
    cache: &Path,
    rows: &mut Vec<Row>,
) -> Result<Vec<Job>, String> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let mut jobs = Vec::new();
    for (s, why) in suites {
        for f in &s.flavours {
            let name = format!("emu {} {f}", s.name);
            let Some(h) = head else {
                rows.push(Row::new(name, Verdict::Skip, format!("--no-builds (selected by {why})")));
                continue;
            };
            let Some((xbe, map, need)) = builds::image(h, f) else {
                rows.push(Row::new(name, Verdict::Fail, format!("no head {f} build (selected by {why})")));
                continue;
            };
            let out = logdir.join(format!("emu_{}.{f}.out", s.name));
            let paths = [exe.as_path(), tree, &xbe, &map, cache, &out].map(|p| p.to_string_lossy().into_owned());
            let [exe_s, tree_s, xbe_s, map_s, cache_s, out_s] = &paths;
            let argv = [
                exe_s.as_str(),
                "emu-run",
                "--tree",
                tree_s,
                "--suite",
                &s.name,
                "--flavour",
                f,
                "--xbe",
                xbe_s,
                "--map",
                map_s,
                "--cache",
                cache_s,
                "--out",
                out_s,
            ];
            let mut job = Job::new(name, &argv, tree, s.est);
            if let Some(n) = need {
                job = job.needs(&n);
            }
            jobs.push(job);
        }
    }
    Ok(jobs)
}

/// Prints the table and the totals (also written to the log dir); true when nothing failed.
fn report(rows: &mut [Row], o: &Opts, t0: Instant, waited: Duration, logdir: &Path, delta: &str) -> bool {
    rows.sort_by(|a, b| a.name.cmp(&b.name));
    let wall = t0.elapsed().as_secs_f64();
    let count = |v: Verdict| rows.iter().filter(|r| r.verdict == v).count();
    let (np, nf, ns) = (count(Verdict::Pass), count(Verdict::Fail), count(Verdict::Skip));
    let summary = format!(
        "{np} PASS, {nf} FAIL, {ns} SKIP; wall {wall:.0} s from the lock (limit {} s, -j {}); lock wait {:.0} s, not in the wall",
        o.wall,
        o.jobs,
        waited.as_secs_f64()
    );
    let table = runner::table(rows);
    println!("\n{table}{summary}\n{delta}\nlogs: {}", logdir.display());
    let _ = std::fs::write(logdir.join("summary.txt"), format!("{table}{summary}\n{delta}\n"));
    nf == 0
}

/// The central TSV of gate runs (#374 S3), outside every worktree so all runs share it: `GATE_RUNS_TSV`, else
/// `/home/claude/gate_runs.tsv` on the Linux box, else `gate_runs.tsv` in the gate cache directory (#393).
fn runs_path() -> PathBuf {
    std::env::var_os("GATE_RUNS_TSV").map_or_else(
        || if cfg!(unix) && Path::new("/home/claude").is_dir() { PathBuf::from("/home/claude/gate_runs.tsv") } else { cache_dir().join("gate_runs.tsv") },
        PathBuf::from,
    )
}

const RUNS_HEADER: &str = "date	branch	head	pass	fail	skip	wall_s	slowest_job	slowest_s";

fn unix_now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs())
}

/// `YYYY-MM-DDTHH:MM:SSZ` of a unix time (civil-from-days, proleptic Gregorian).
#[allow(clippy::many_single_char_names)]
fn utc(t: u64) -> String {
    let (days, rem) = (t / 86400, t % 86400);
    let z = i64::try_from(days).unwrap_or(0) + 719_468;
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

/// The branch column: the branch name, or the worktree directory name when HEAD is detached (or unreadable).
fn branch_label(branch: &str, root: &Path) -> String {
    if branch.is_empty() || branch == "HEAD" {
        root.file_name().map_or_else(|| "-".to_owned(), |n| n.to_string_lossy().into_owned())
    } else {
        branch.to_owned()
    }
}

/// One TSV line for a finished run: date, branch, head sha, PASS, FAIL, SKIP, wall seconds, the row with the most seconds and
/// its seconds (`-` and 0 when no row ran).
fn run_line(now: u64, branch: &str, head: &str, rows: &[Row], wall: f64) -> String {
    let count = |v: Verdict| rows.iter().filter(|r| r.verdict == v).count();
    let slow = rows.iter().filter_map(|r| r.secs.map(|s| (r.name.as_str(), s))).max_by(|a, b| a.1.total_cmp(&b.1));
    let (name, secs) = slow.unwrap_or(("-", 0.0));
    format!(
        "{}	{branch}	{}	{}	{}	{}	{wall:.0}	{name}	{secs:.0}",
        utc(now),
        short(head),
        count(Verdict::Pass),
        count(Verdict::Fail),
        count(Verdict::Skip)
    )
}

/// Appends `line` to the runs TSV (the header first when the file is new). The log is a convenience: a failed write is
/// one note, never a failed gate.
fn log_run(path: &Path, line: &str) {
    use std::io::Write as _;
    let write = || -> std::io::Result<()> {
        let new = std::fs::metadata(path).map_or(true, |m| m.len() == 0);
        let mut f = std::fs::OpenOptions::new().create(true).append(true).open(path)?;
        if new {
            writeln!(f, "{RUNS_HEADER}")?;
        }
        writeln!(f, "{line}")
    };
    if let Err(e) = write() {
        println!("gate: note: run line not written to {}: {e}", path.display());
    }
}

/// The wall limit as people say it: "10 min", "90 s".
fn wall_text(secs: u64) -> String {
    if secs >= 60 && secs.is_multiple_of(60) { format!("{} min", secs / 60) } else { format!("{secs} s") }
}

/// The codemap check as a table row (its output goes to `codemap.log`; a failing one is printed too). `dirty` is
/// `git status --porcelain -- docs/codemap` of the checkout the check read (empty when it read a clean worktree): the
/// gate judges what is committed, so a map that only passes on uncommitted files FAILs.
fn codemap_row(o: &codemap::check::Outcome, secs: f64, logdir: &Path, dirty: &str, sizes_deleted: bool) -> Row {
    let text = o.lines.join("\n");
    let _ = std::fs::write(logdir.join("codemap.log"), format!("{text}\n"));
    let first = o.lines.first().map_or("(no output)", String::as_str);
    let (verdict, note) = if sizes_deleted {
        println!("{text}");
        (Verdict::Fail, SIZES_DELETED.to_owned())
    } else if o.regenerated > 0 {
        // the committed code map was stale: fixed in place, but what is committed is what merges, so this run FAILs
        println!("{text}");
        (Verdict::Fail, format!("regenerated {} derived file(s): commit docs/codemap and rerun", o.regenerated))
    } else if !o.ok {
        println!("{text}");
        if let Some(l) = stale_sizes_line(o) {
            println!("{l}");
        }
        let fix = o.lines.iter().find(|l| l.starts_with("fix:")).map_or(String::new(), |f| format!(" | {f}"));
        (Verdict::Fail, format!("{first}{fix}"))
    } else if !dirty.is_empty() {
        println!("uncommitted under docs/codemap:\n{dirty}");
        (
            Verdict::Fail,
            "docs/codemap has uncommitted changes (the gate judges what is committed): commit docs/codemap and rerun".to_owned(),
        )
    } else if o.no_size_evidence {
        (Verdict::Pass, format!("{first} | no size evidence ({}) absent: the size checks were skipped", codemap::shape::SIZES))
    } else {
        (Verdict::Pass, first.to_owned())
    };
    Row { name: "codemap".into(), verdict, secs: Some(secs), start: None, cpu: None, note }
}

/// The sizes-deleted check (#553 review M1): a branch that removes `docs/codemap/sizes.tsv` would silently skip the
/// size gate, so the codemap row FAILs when the base has the file and the head has not. #554 (S3, owner OK) removes
/// this check and the `SIZES_DELETED` message deliberately, together with the file.
const SIZES_DELETED: &str = "sizes.tsv deleted on this branch: size evidence removed; only #554 (S3, owner OK) may do this";

/// Whether `rev` has `docs/codemap/sizes.tsv` committed.
fn has_sizes(root: &Path, rev: &str) -> bool {
    git::git(root, &["cat-file", "-e", &format!("{rev}:{}", codemap::shape::SIZES)]).is_ok()
}

/// The sizes-deleted check: the base has sizes.tsv and the head has not (neither having it is the post-#554 world).
fn sizes_deleted(root: &Path, base: &str, head: &str) -> bool {
    has_sizes(root, base) && !has_sizes(root, head)
}

/// #278: the one line that names the fix when the size evidence is stale, printed before any job runs: the ctx and codemap
/// tree tests of `gate tests` fail on the same stale digest, and their panics are not where an author looks first.
fn stale_sizes_line(o: &codemap::check::Outcome) -> Option<String> {
    o.stale_sizes.then(|| {
        "gate: size evidence is stale: commit src/, then run `gate --fix-codemap --base origin/main` (the ctx/ctx and codemap/tree test failures below are the same cause)".to_owned()
    })
}

/// Regenerate derived files in place only in a checkout that is not on `main` (the PM's own checkout stays untouched).
fn may_regenerate(root: &Path) -> bool {
    git::git(root, &["rev-parse", "--abbrev-ref", "HEAD"]).is_ok_and(|b| b != "main")
}

/// The code map check in a thread, started before the setup and finished before any job (it may rewrite files the
/// jobs read). Writes are atomic (rename), and dropping it joins the thread, so no exit path of `gate` leaves a derived
/// file half written.
struct CodemapRun {
    rx: std::sync::mpsc::Receiver<(codemap::check::Outcome, f64)>,
    handle: Option<std::thread::JoinHandle<()>>,
}

impl CodemapRun {
    /// `fix`: regenerate derived files when they alone drifted ([`codemap::check::fix_drift`]).
    fn start(tree: &Path, fix: bool) -> Self {
        let tree = tree.to_path_buf();
        let (tx, rx) = std::sync::mpsc::channel();
        let handle = std::thread::spawn(move || {
            let t = Instant::now();
            let out = if fix { codemap::check::fix_drift(&tree) } else { codemap::check::check(&tree) };
            let _ = tx.send((out, t.elapsed().as_secs_f64()));
        });
        CodemapRun { rx, handle: Some(handle) }
    }

    /// Waits for the check until the wall `deadline`, adds its row; returns how many derived files it regenerated.
    /// `read` is the checkout it read, when that is the working checkout (its docs/codemap must be committed).
    fn finish(mut self, rows: &mut Vec<Row>, logdir: &Path, deadline: Instant, read: Option<&Path>, deleted: bool) -> usize {
        match self.rx.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
            Ok((out, secs)) => {
                let dirty =
                    read.map_or(String::new(), |r| git::git(r, &["status", "--porcelain", "--", "docs/codemap"]).unwrap_or_default());
                rows.push(codemap_row(&out, secs, logdir, &dirty, deleted));
                out.regenerated
            }
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                // detach: its writes are atomic, and the gate ends at the wall
                self.handle = None;
                rows.push(Row::new("codemap", Verdict::Fail, "the code map check did not finish before the wall limit"));
                0
            }
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                rows.push(Row::new("codemap", Verdict::Fail, "the code map check panicked"));
                0
            }
        }
    }
}

impl Drop for CodemapRun {
    fn drop(&mut self) {
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

/// The build pipeline of either side counts as product (a change that also drops an import is still caught).
fn merged_pipeline(root: &Path, mb: &str, head: &str) -> archcheck::pipeline::Pipeline {
    let pipe_of = |rev: &str| archcheck::pipeline::files(&|p: &str| git::show(root, rev, p));
    let (pb, ph) = (pipe_of(mb), pipe_of(head));
    archcheck::pipeline::Pipeline {
        files: pb.files.into_iter().chain(ph.files).collect(),
        wide: pb.wide.into_iter().chain(ph.wide).collect::<BTreeSet<_>>().into_iter().collect(),
        py_literals: pb.py_literals.into_iter().chain(ph.py_literals).collect(),
    }
}

/// The integration checks (#84): one job, the code map index built once inside it, baselines measured against `mb`.
/// It waits for the analysis jobs (#120: the `dead` check reads their lists; one that fails keeps `integ` from running,
/// never from failing open).
/// `no_analysis` (#202, only `gate --static`): the job gets `--no-analysis`, so dead and dupbin ignore any list in the tree.
fn integ_job(exe: &str, tree: &Path, mb: &str, analysis: &[Job], no_analysis: bool) -> Job {
    let mut argv = vec![exe, "check", "integ", "--base", mb, "--root"];
    let root = tree.to_string_lossy();
    argv.push(&root);
    if no_analysis {
        argv.push("--no-analysis");
    }
    let job = Job::new("integ", &argv, tree, 2);
    analysis.iter().fold(job, |j, a| j.needs(&a.name))
}

#[allow(clippy::too_many_lines)]
fn gate(o: &Opts) -> Result<bool, String> {
    let root = repo_root()?;
    check_base(&root)?;
    // #455 (D-proc-129): measure the load before the lock and any build; the entry lists this run for the others until it ends
    let _admitted = admit::admit(&cache_dir(), &mut |l| println!("gate: {l}"));
    let lock = take_lock(&root)?;
    // the wall counts from the lock (#74), not from when the command was typed
    let t0 = Instant::now();
    let deadline = t0 + Duration::from_secs(o.wall);
    let base = git::commit(&root, &o.base)?;
    let head = git::commit(&root, &o.head)?;
    let mb = git::git(&root, &["merge-base", &base, &head])?;
    let changed = git::changed(&root, &o.base, &o.head)?;
    println!("gate: base {} ({}, merge base {}), head {} ({})", o.base, short(&base), short(&mb), o.head, short(&head));
    println!("changed files: git diff --name-only {}...{} ({} file(s))", o.base, o.head, changed.len());
    for f in &changed {
        println!("  {f}");
    }
    let cache = cache_dir();
    let here = git::commit(&root, "HEAD")?;
    let mut head_wt = None;
    let tree = if head == here {
        if !git::git(&root, &["status", "--porcelain"])?.is_empty() {
            println!("note: uncommitted changes in {}: the tree checks see them, the builds do not", root.display());
        }
        root.clone()
    } else {
        let wt = cache.join("wt").join(format!("head-{}-{}", short(&head), std::process::id()));
        std::fs::create_dir_all(cache.join("wt")).map_err(|e| e.to_string())?;
        git::worktree_add(&root, &wt, &head)?;
        if let Err(e) = builds::copy_stock(&root, &wt) {
            println!("note: head worktree without the stock xbe ({e}): host tests that build will fail");
        }
        head_wt = Some(wt.clone());
        wt
    };
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
    let logdir = root.join("gate/target/gate-logs").join(format!("{stamp}-{}", std::process::id()));
    std::fs::create_dir_all(&logdir).map_err(|e| format!("{}: {e}", logdir.display()))?;

    // the code map check, alongside the setup below and finished before any job starts: when the only errors are derived
    // files out of date (line numbers moved) and the tree is the checkout being worked in, it regenerates them, so
    // the author does not need a second round for drift alone
    let in_place = tree == root;
    let codemap_run = CodemapRun::start(&tree, in_place && may_regenerate(&root));
    let mut rows: Vec<Row> = Vec::new();
    let mut jobs = tree_jobs(&tree, &changed, &mut rows)?;
    // fragcheck of the range (was tools/ctx/fragcheck.py): WARN findings pass, a FAIL fails
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let (exe_s, root_s) = (exe.to_string_lossy().into_owned(), root.to_string_lossy().into_owned());
    jobs.push(Job::new("fragcheck", &[&exe_s, "check", "frag", "--base", &mb, "--head", &head, "--root", &root_s], &tree, 6));

    // the build pipeline of either side counts as product (a change that also drops an import is still caught)
    let pipe = merged_pipeline(&root, &mb, &head);
    let pipeline = &pipe.files;
    print_pipeline(&pipe);
    let is_product = |f: &str| pipe.covers(f) || git::is_product(f, pipeline);
    let product: Vec<&String> = changed.iter().filter(|f| is_product(f)).collect();
    let suites = emu_plan(&tree, &changed, &is_product, &|f: &str| pipe.covers(f), &mut rows);
    if isa_wanted(o.builds, !product.is_empty(), &changed) {
        jobs.extend(isa_jobs(&tree));
    } else {
        let why = if o.builds { "no product code and not tools/check_isa.py changed" } else { "--no-builds" };
        rows.extend(builds::FLAVOURS.iter().map(|(f, ..)| Row::new(format!("isa {f}"), Verdict::Skip, why)));
    }
    let mut sides = Vec::new();
    let skip = if !o.builds {
        Some("--no-builds")
    } else if product.is_empty() {
        Some("no product code changed")
    } else {
        None
    };
    let (an_jobs, an_rows) = builds::analysis(&tree, skip); // #116: off the critical path
    jobs.push(integ_job(&exe_s, &tree, &mb, &an_jobs, false)); // #120: after the analysis rows
    jobs.extend(an_jobs);
    rows.extend(an_rows);
    if !o.builds {
        rows.push(Row::new("builds", Verdict::Skip, format!("--no-builds ({} product file(s) changed)", product.len())));
    } else if product.is_empty() && suites.is_empty() {
        rows.push(Row::new(
            "builds",
            Verdict::Skip,
            "no product code changed (tools/ outside the build pipeline, tests/, docs/, gate/, *.md, root dotfiles) and no emulator suite selected",
        ));
    } else {
        let both = !product.is_empty();
        if both {
            println!("product code changed ({} file(s)): building release, telem, playtest, playtest+agent of base and head", product.len());
        } else {
            println!("no product code changed; building head for the selected emulator suite(s)");
            rows.push(Row::new("build base", Verdict::Skip, "no product code changed (head is built for the emulator suites only)"));
        }
        let wanted: &[(&'static str, &str, Option<&Path>)] =
            &[("base", mb.as_str(), None), ("head", head.as_str(), head_wt.as_deref())][usize::from(!both)..];
        for &(label, sha, reuse) in wanted {
            match builds::prepare(&root, &cache, label, sha, pipeline, reuse) {
                Ok(side) => {
                    if label == "base" {
                        let how = if side.wt.is_none() { "cached" } else { "not cached, building" };
                        println!("main builds: {how} ({}) {}", short(&side.sha), side.out.display());
                    }
                    jobs.extend(builds::jobs(&side));
                    sides.push(side);
                }
                Err(e) => rows.push(Row::new(format!("build {label}"), Verdict::Fail, e)),
            }
        }
    }
    let head_side = if o.builds { sides.iter().find(|s| s.label == "head") } else { None };
    jobs.extend(emu_jobs(&suites, head_side, &tree, &logdir, &root.join("gate/target/emu-cache"), &mut rows)?);
    // #257: the release image of head holds no \??\D: literal D-arch-74 does not allow (see checks::dpath)
    if let Some((xbe, _, need)) = head_side.and_then(|h| builds::image(h, "release")) {
        let xbe_s = xbe.to_string_lossy().into_owned();
        let stock_s = tree.join(builds::STOCK).to_string_lossy().into_owned();
        let argv = [exe_s.as_str(), "check", "dpath", "--xbe", &xbe_s, "--stock", &stock_s];
        let mut job = Job::new("dpath release", &argv, &tree, 1);
        if let Some(n) = need {
            job = job.needs(&n);
        }
        jobs.push(job);
    } else {
        let why = if o.builds {
            "no head release build in this run (no product code changed and no emulator suite selected)"
        } else {
            "--no-builds"
        };
        rows.push(Row::new("dpath release", Verdict::Skip, why));
    }

    // #445: the release image and map hold no dev or playtest code (see checks::reldev)
    if let Some((xbe, map, need)) = head_side.and_then(|h| builds::image(h, "release")) {
        let (xbe_s, map_s) = (xbe.to_string_lossy().into_owned(), map.to_string_lossy().into_owned());
        let stock_s = tree.join(builds::STOCK).to_string_lossy().into_owned();
        let tree_s = tree.to_string_lossy().into_owned();
        let mut argv = vec![
            exe_s.clone(),
            "check".to_owned(),
            "reldev".to_owned(),
            "--xbe".to_owned(),
            xbe_s,
            "--stock".to_owned(),
            stock_s,
            "--map".to_owned(),
            map_s,
            "--root".to_owned(),
            tree_s,
        ];
        let mut needs: Vec<String> = need.into_iter().collect();
        if let Some(h) = head_side {
            for (f, ..) in builds::BUILT.iter().filter(|(f, ..)| *f != "release") {
                if let Some((_, m, n)) = builds::image(h, f) {
                    argv.extend(["--dev-map".to_owned(), m.to_string_lossy().into_owned()]);
                    needs.extend(n);
                }
            }
        }
        let refs: Vec<&str> = argv.iter().map(String::as_str).collect();
        jobs.push(needs.iter().fold(Job::new("reldev release", &refs, &tree, 1), |j, n| j.needs(n)));
    } else {
        let why = if o.builds {
            "no head release build in this run (no product code changed and no emulator suite selected)"
        } else {
            "--no-builds"
        };
        rows.push(Row::new("reldev release", Verdict::Skip, why));
    }

    let regenerated = codemap_run.finish(&mut rows, &logdir, deadline, in_place.then_some(root.as_path()), sizes_deleted(&root, &base, &head));
    let wall_text = wall_text(o.wall);
    println!("running {} check(s), -j {}, wall limit {} s; logs in {}", jobs.len(), o.jobs, o.wall, logdir.display());
    rows.extend(runner::run(jobs, o.jobs, deadline, &wall_text, &logdir));
    let cached: Vec<Row> = sides.iter().filter_map(|s| builds::collect(&root, s, &rows)).collect();
    rows.extend(cached);
    if let [b, h] = sides.as_slice() {
        rows.extend(builds::compare(b, h));
    }
    if let Some(wt) = &head_wt {
        git::worktree_remove(&root, wt);
    }
    let delta = builds::release_delta(&sides, if o.builds { "no release build in this run: no product code changed" } else { "--no-builds" });
    let ok = report(&mut rows, o, t0, lock.waited, &logdir, &delta);
    let branch = git::git(&root, &["rev-parse", "--abbrev-ref", "HEAD"]).unwrap_or_default();
    let branch = branch_label(&branch, &root);
    log_run(&runs_path(), &run_line(unix_now(), &branch, &head, &rows, t0.elapsed().as_secs_f64()));
    if regenerated > 0 {
        println!(
            "gate: FAIL the committed code map was stale; regenerated {regenerated} file(s) in {}: git add docs/codemap, commit, rerun",
            root.display()
        );
    }
    Ok(ok)
}

/// Lines of a failed job's report that `--static` prints (the integ report of a real change is a few dozen lines).
const STATIC_TAIL_LINES: usize = 400;

/// What `--static` leaves to the full gate, and why (row name, note).
const STATIC_SKIPS: [(&str, &str); 8] = [
    ("builds", "needs a build: release, telem, playtest, ptagent of base and head"),
    ("emu suites", "needs a build: the emulator suites run on the head image"),
    ("host tests", "tests/host unittest modules (process rules and tool tests): they run tools, not a seconds-long pass"),
    ("isa", "tools/check_isa.py compiles the C module of each flavour (isa release, telem, ptagent; about 30 s each)"),
    ("gate tests", "cargo test of the gate workspace"),
    ("gate clippy", "cargo clippy of the gate workspace"),
    ("integ dead", "not judged inside integ (--no-analysis): needs the gc lists of an analysis link"),
    ("integ dupbin", "not judged inside integ (--no-analysis): needs the fnhash lists of an analysis link"),
];

/// `gate --static` (#202): only the checks that read the tree and never build: alloc, stack, hotpath, selfcheck, seamtab,
/// refcheck, re lint, fragcheck, the code map check and the integ checks (asm, own, dup, lever, reuse; `dead` and
/// `dupbin` are not judged: `integ --no-analysis`). Every job runs to the end, so one pass reports every finding, each
/// failed job with its whole report. Fragcheck (HEAD against the merge base) and the code map dirty check judge the
/// committed HEAD; the other jobs read the working tree, uncommitted files included (they are what the author is
/// fixing). It also runs the cave fit of each flavour (#372: C module link + nasm, no image; FAIL on negative free
/// bytes). It takes no gate lock, builds no image, regenerates nothing and writes only logs under `gate/target`; it is
/// not a merge verdict.
fn gate_static(o: &Opts) -> Result<bool, String> {
    let root = repo_root()?;
    let t0 = Instant::now();
    let deadline = t0 + Duration::from_secs(o.wall);
    let base = git::commit(&root, &o.base)?;
    let head = git::commit(&root, "HEAD")?;
    let mb = git::git(&root, &["merge-base", &base, &head])?;
    println!("gate --static: base {} ({}, merge base {}), head HEAD ({}), tree {}", o.base, short(&base), short(&mb), short(&head), root.display());
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
    let logdir = root.join("gate/target/gate-logs").join(format!("static-{stamp}-{}", std::process::id()));
    std::fs::create_dir_all(&logdir).map_err(|e| format!("{}: {e}", logdir.display()))?;
    let codemap_run = CodemapRun::start(&root, false);
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let (exe_s, root_s) = (exe.to_string_lossy().into_owned(), root.to_string_lossy().into_owned());
    let mut jobs = static_jobs(&root, &exe_s);
    jobs.extend(builds::cave_jobs(&root)); // #372: each flavour's cave size / used / free, FAIL on negative free
    jobs.push(Job::new("fragcheck", &[&exe_s, "check", "frag", "--base", &mb, "--head", &head, "--root", &root_s], &root, 6));
    jobs.push(integ_job(&exe_s, &root, &mb, &[], true));
    let mut rows: Vec<Row> = Vec::new();
    println!("running {} check(s) and the code map check, -j {}, wall limit {} s; logs in {}", jobs.len(), o.jobs, o.wall, logdir.display());
    // the code map check (the longest, it never writes here) runs beside the jobs, not before them
    rows.extend(runner::run_tail(jobs, o.jobs, deadline, &wall_text(o.wall), &logdir, STATIC_TAIL_LINES));
    codemap_run.finish(&mut rows, &logdir, deadline, None, sizes_deleted(&root, &base, &head));
    for (name, why) in STATIC_SKIPS {
        rows.push(Row::new(name, Verdict::Skip, format!("--static: {why}")));
    }
    let ok = report(&mut rows, o, t0, Duration::ZERO, &logdir, "release delta: n/a (--static builds nothing)");
    let skipped: Vec<&str> = STATIC_SKIPS.iter().map(|(n, _)| *n).collect();
    println!(
        "gate --static: {} in {:.1} s; skipped (need a build or run only in the full gate): {}. Not a merge verdict: run the full gate.",
        if ok { "no finding" } else { "FINDINGS above, all of them" },
        t0.elapsed().as_secs_f64(),
        skipped.join(", ")
    );
    Ok(ok)
}

/// #452: the one dirty-tree rule (`build::dirty`), applied first, before the base check, the admission and the lock, so a
/// refused run never waits for load. `Some(exit 2)` after printing the refusal (one line per dirty path).
fn refuse_dirty(who: &str, allow: bool) -> Option<ExitCode> {
    match repo_root().and_then(|r| ctx::dirty::enforce(&r, allow)) {
        Ok(()) => None,
        Err(e) => {
            eprintln!("{who}: REFUSED: {e}");
            Some(ExitCode::from(2))
        }
    }
}

/// The arguments of the gate's own clippy after the cargo binary: the `gate clippy` row and the prep step both use this one list (#498).
fn clippy_args(manifest: &str) -> [&str; 10] {
    ["clippy", "--workspace", "--all-targets", "--manifest-path", manifest, "--", "-D", "warnings", "-F", "unsafe_code"]
}

/// #498 (#442): the dirty-tree rule for prep, after the code map was regenerated: `Ok` when clean (or `allow`); when only
/// generated docs/codemap files are dirty, the one-line "commit them" refusal; otherwise the generic one-line-per-path
/// refusal. `regen` regenerates the code map first (prep passes `fix_drift`), so a regenerated map is never a surprise.
fn prep_dirty(root: &Path, allow: bool, regen: &mut dyn FnMut(&Path)) -> Result<(), String> {
    if allow || ctx::dirty::scan(root)?.tracked.is_empty() {
        return ctx::dirty::enforce(root, allow);
    }
    regen(root);
    let rep = ctx::dirty::scan(root)?;
    let only_map = !rep.tracked.is_empty()
        && rep.tracked.iter().all(|l| l.get(3..).is_some_and(|p| p.trim_matches('"').starts_with("docs/codemap/")));
    if only_map {
        return Err(format!(
            "only the generated code map is uncommitted ({} file(s) under docs/codemap/): commit the regenerated code map, then rerun prep",
            rep.tracked.len()
        ));
    }
    ctx::dirty::enforce(root, false)
}

/// The commit message of the code map regeneration `gate prep` commits itself (#505).
const PREP_COMMIT_MSG: &str = "regenerate code map (gate prep, #505)";

/// #505: the sizes step of prep. `needed` (sizes.tsv fails its round trip or its digest is stale, e.g. right after a
/// `merge=union` merge of main) runs `regen` (the builds and the sizes regeneration, as `--fix-codemap`) and, when that
/// leaves only docs/codemap files dirty, commits them with the worktree's git identity and prints one line, so the
/// remaining steps run in the same prep. Any other dirt is left uncommitted for the author (the #498 refusal's rule).
fn prep_sizes(root: &Path, needed: bool, regen: &mut dyn FnMut() -> Result<bool, String>) -> Result<(), String> {
    if !needed {
        println!("prep: the size evidence is current; no flavour builds needed");
        return Ok(());
    }
    if !regen()? {
        return Err("the code map check still fails after --fix-codemap (lines above)".to_owned());
    }
    let rep = ctx::dirty::scan(root)?;
    // a rename line is `R  old -> new`: both paths count
    let in_map = |l: &String| l.get(3..).is_some_and(|p| p.split(" -> ").all(|q| q.trim_matches('"').starts_with("docs/codemap/")));
    if rep.tracked.is_empty() || !rep.tracked.iter().all(in_map) {
        return Ok(()); // nothing regenerated, or other dirt: the author commits (prep's last line says how many files)
    }
    // never commit on main (the console agent pulls it with --ff-only) or on a detached HEAD
    let branch = git::git(root, &["symbolic-ref", "-q", "--short", "HEAD"]).unwrap_or_default();
    if matches!(branch.as_str(), "" | "main" | "master") {
        return Err(format!(
            "only the generated code map is uncommitted ({} file(s) under docs/codemap/): commit the regenerated code map, then rerun prep \
             (prep does not commit on main or a detached HEAD)",
            rep.tracked.len()
        ));
    }
    let untracked: Vec<String> = git::git(root, &["status", "--porcelain", "--untracked-files=all", "--", "docs/codemap"])?
        .lines()
        .filter_map(|l| l.strip_prefix("?? ").map(|p| p.trim_matches('"').to_owned()))
        .collect();
    git::git(root, &["add", "-u", "--", "docs/codemap"])?;
    git::git(root, &["commit", "-q", "-m", PREP_COMMIT_MSG, "--", "docs/codemap"])
        .map_err(|e| format!("{e} (set the identity: `git config user.email agent@halo720.local`)"))?;
    println!("prep: regenerated the size evidence and committed {} docs/codemap file(s) as \"{PREP_COMMIT_MSG}\"", rep.tracked.len());
    if !untracked.is_empty() {
        println!("prep: NOT committed, new untracked docs/codemap file(s): {} (git add them and commit)", untracked.join(", "));
    }
    Ok(())
}

/// One step of `gate prep`: its name and what it does (`Err` carries the fix).
type PrepStep<'a> = (&'static str, Box<dyn FnMut() -> Result<(), String> + 'a>);

/// Runs the steps in order and stops at the first failure: `Err` names the step and its fix, later steps never run.
///
/// # Errors
/// The first failing step.
fn run_steps(steps: &mut [PrepStep<'_>]) -> Result<(), String> {
    let n = steps.len();
    for (i, (name, run)) in steps.iter_mut().enumerate() {
        let t = Instant::now();
        println!("prep [{}/{n}] {name}", i + 1);
        if let Err(e) = run() {
            return Err(format!("prep FAILED at step {}/{n} ({name}): {e}", i + 1));
        }
        println!("prep [{}/{n}] {name}: ok ({:.0} s)", i + 1, t.elapsed().as_secs_f64());
    }
    Ok(())
}

/// `gate prep` (#458, D-proc-128): the one command to run before the gate, so the first gate run passes. Refuses a dirty
/// tree, runs the gate's clippy (when gate/ changed), the code map (`--fix-drift`, the exact descriptions.tsv rows still
/// missing, `--fix-codemap` when the size evidence is stale) and `--static`; stops at the first failure with the fix.
fn prep_cmd(args: &[String]) -> ExitCode {
    let o = match parse(args) {
        Ok(o) if !o.fix_codemap && !o.static_only && o.head == "HEAD" => o,
        Ok(_) => {
            eprintln!("gate prep: takes only --base REF, -j N and --allow-dirty\n{USAGE}");
            return ExitCode::from(2);
        }
        Err(e) => {
            if !e.is_empty() {
                eprintln!("gate prep: {e}");
            }
            eprintln!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    let root = match repo_root() {
        Ok(r) => r,
        Err(e) => {
            eprintln!("gate prep: {e}");
            return ExitCode::from(2);
        }
    };
    let _tree = match lock::guard_tree(&root, "gate prep") {
        Ok(g) => g,
        Err(e) => {
            eprintln!("gate prep: {e}");
            return ExitCode::from(2);
        }
    };
    let mut regen = |r: &Path| {
        println!("prep: tree is dirty; regenerating the code map first, so the refusal can say what to commit");
        codemap::check::fix_drift(r).lines.iter().for_each(|l| println!("{l}"));
    };
    if let Err(e) = prep_dirty(&root, o.allow_dirty, &mut regen) {
        eprintln!("gate prep: REFUSED: {e}");
        return ExitCode::from(2);
    }
    match prep(&o) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("gate: {e}");
            ExitCode::FAILURE
        }
    }
}

fn prep(o: &Opts) -> Result<(), String> {
    let root = repo_root()?;
    let t0 = Instant::now();
    let drift: std::cell::RefCell<Option<codemap::check::Outcome>> = std::cell::RefCell::new(None);
    let static_o = Opts { fix_codemap: false, static_only: true, head: "HEAD".into(), base: o.base.clone(), ..*o };
    let fix_o = Opts { fix_codemap: true, base: o.base.clone(), head: "HEAD".into(), ..*o };
    let mut steps: Vec<PrepStep<'_>> = vec![
        ("clippy", Box::new(|| prep_clippy(&root, &o.base))),
        (
            "archcheck pin",
            Box::new(|| {
                archcheck::pipeline::check_pinned(&|p: &str| std::fs::read_to_string(root.join(p)).ok())
                    .map_err(|e| format!("{e}
(the full gate's `pipeline::tests::real_pipeline_is_pinned` fails the same way)"))
            }),
        ),
        (
            "code map drift",
            Box::new(|| {
                let r = codemap::check::fix_drift(&root);
                r.lines.iter().for_each(|l| println!("{l}"));
                *drift.borrow_mut() = Some(r);
                Ok(())
            }),
        ),
        (
            "descriptions.tsv rows",
            Box::new(|| {
                let d = drift.borrow();
                let r = d.as_ref().ok_or("code map step did not run")?;
                if r.missing_descriptions {
                    return Err("add the descriptions.tsv rows printed above to docs/codemap/descriptions.tsv (any place: `codemap --fix-drift` sorts them by id) and replace BOTH texts of each \
                                (as printed they fail as placeholders), commit, re-run `gate prep`"
                        .to_owned());
                }
                Ok(())
            }),
        ),
        (
            "fix-codemap",
            Box::new(|| {
                let stale = drift.borrow().as_ref().is_some_and(|r| r.stale_sizes || r.sizes_round_trip);
                prep_sizes(&root, stale, &mut || fix_codemap(&fix_o))
            }),
        ),
        (
            "static",
            Box::new(|| {
                if gate_static(&static_o)? { Ok(()) } else { Err("findings above, all of them: fix, commit, re-run `gate prep`".to_owned()) }
            }),
        ),
    ];
    run_steps(&mut steps)?;
    println!("prep: {:.0} s", t0.elapsed().as_secs_f64());
    let n = ctx::dirty::scan(&root)?.tracked.len();
    if n == 0 {
        println!("prep OK: nothing to commit, run the gate");
    } else {
        println!("prep OK: commit {n} file(s) then run the gate");
    }
    Ok(())
}

/// The gate's own clippy (the same command and target dir as the `gate clippy` row), when the change touches gate/.
fn prep_clippy(root: &Path, base: &str) -> Result<(), String> {
    if !git::changed(root, base, "HEAD")?.iter().any(|f| f.starts_with("gate/")) {
        println!("prep: nothing under gate/ changed; clippy skipped (as the gate)");
        return Ok(());
    }
    let cargo = std::env::var("CARGO").unwrap_or_else(|_| "cargo".into());
    let manifest = root.join("gate/Cargo.toml");
    let st = std::process::Command::new(&cargo)
        .args(clippy_args(&manifest.to_string_lossy()))
        .env("CARGO_TARGET_DIR", root.join("gate/target/clippy"))
        .env("CARGO_INCREMENTAL", "0")
        .current_dir(root)
        .status()
        .map_err(|e| format!("{cargo}: {e}"))?;
    if st.success() { Ok(()) } else { Err("fix every clippy warning above (pedantic, -D warnings), commit, re-run `gate prep`".to_owned()) }
}

/// `gate main-builds [--print] [--base REF] [-j N]` (#458): the one shared main-build cache. Prints the cache path of
/// REF (default origin/main) as the last line of stdout, building the five flavours first when it is missing.
fn main_builds_cmd(args: &[String]) -> ExitCode {
    let (mut base, mut jobs) = ("origin/main".to_owned(), std::thread::available_parallelism().map_or(4, std::num::NonZero::get));
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--print" => {} // the path is always the last stdout line; the flag names that for a caller's script
            "--base" => base = it.next().cloned().unwrap_or_default(),
            "-j" => jobs = it.next().and_then(|v| v.parse().ok()).unwrap_or(0),
            _ => jobs = 0,
        }
    }
    if jobs == 0 || base.is_empty() {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    }
    match main_builds(&base, jobs) {
        Ok(out) => {
            // --print and the plain command both end with the path: stdout of a build run also carries the job lines
            println!("{}", out.display());
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("gate main-builds: FAIL {e}");
            ExitCode::FAILURE
        }
    }
}

/// The cache directory of `base` with all five flavours, built under the gate lock when missing (a second run waits on
/// the lock, then finds it built: one sha is never built twice). Status lines go to stderr.
fn main_builds(base: &str, jobs: usize) -> Result<PathBuf, String> {
    let root = repo_root()?;
    check_base(&root)?;
    let sha = git::commit(&root, base)?;
    let pipe = merged_pipeline(&root, &sha, &sha);
    let cache = cache_dir();
    let report = |side: &builds::Side, how: &str| eprintln!("main builds: {how} ({}) {}", short(&side.sha), side.out.display());
    let (out, cached) = builds::out_dir(&root, &cache, &sha, &pipe.files)?;
    if !cached {
        let _lock = take_lock_to(&root, &mut |l| eprintln!("gate: {l}"))?;
        let side = builds::prepare(&root, &cache, "base", &sha, &pipe.files, None)?;
        if side.wt.is_none() {
            builds::collect(&root, &side, &[]);
            report(&side, "cached, built by another run");
            return Ok(side.out);
        }
        eprintln!("main builds: not cached, building {} flavour(s) of {}", builds::BUILT.len(), short(&sha));
        let t0 = Instant::now();
        let logdir = root.join("gate/target/gate-logs").join(format!("main-builds-{}", std::process::id()));
        std::fs::create_dir_all(&logdir).map_err(|e| format!("{}: {e}", logdir.display()))?;
        let rows = runner::run(builds::jobs(&side), jobs, t0 + Duration::from_secs(WALL_SECS), &wall_text(WALL_SECS), &logdir);
        builds::collect(&root, &side, &rows);
        let failed: Vec<&Row> = rows.iter().filter(|r| r.verdict != Verdict::Pass).collect();
        if !failed.is_empty() || !builds::out_dir(&root, &cache, &sha, &pipe.files)?.1 {
            return Err(format!("{} build(s) failed; logs in {}", failed.len(), logdir.display()));
        }
        eprintln!("main builds: built in {:.0} s", t0.elapsed().as_secs_f64());
        return Ok(side.out);
    }
    let side = builds::prepare(&root, &cache, "base", &sha, &pipe.files, None)?;
    builds::touch(&side); // no prune outside the gate lock (a run in progress may build on an older sha)
    report(&side, "cached");
    Ok(out)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Some(code) = ctx::cli(&args) {
        return ExitCode::from(u8::try_from(code).unwrap_or(1));
    }
    if args.first().map(String::as_str) == Some("check") {
        return match args.get(1).map(String::as_str) {
            Some("dpath") => dpath_cmd(&args[2..]),
            Some("reldev") => reldev_cmd(&args[2..]),
            _ => check(&args[1..]),
        };
    }
    if args.first().map(String::as_str) == Some("codemap") {
        return codemap_cmd(&args[1..]);
    }
    if args.first().map(String::as_str) == Some("frag") {
        return frag_cmd(&args[1..]);
    }
    if args.first().map(String::as_str) == Some("seamtab") {
        return seamtab_cmd(&args[1..]);
    }
    if args.first().map(String::as_str) == Some("with-lock") {
        return lock::with_lock_cmd(&args[1..], &cache_dir());
    }
    if args.first().map(String::as_str) == Some("prep") {
        return prep_cmd(&args[1..]);
    }
    if args.first().map(String::as_str) == Some("main-builds") {
        return main_builds_cmd(&args[1..]);
    }
    if args.first().map(String::as_str) == Some("emu-run") {
        return emu::run_cmd(&args[1..]);
    }
    let o = match parse(&args) {
        Ok(o) => o,
        Err(e) => {
            if !e.is_empty() {
                eprintln!("gate: {e}");
            }
            eprintln!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    // #498: one prep or gate run per worktree (they share its target dirs)
    let _tree = match repo_root().map(|r| lock::guard_tree(&r, "gate")) {
        Ok(Ok(g)) => Some(g),
        Ok(Err(e)) => {
            eprintln!("gate: {e}");
            return ExitCode::from(2);
        }
        Err(_) => None,
    };
    if !o.static_only
        && !o.fix_codemap
        && let Some(code) = refuse_dirty("gate", o.allow_dirty)
    {
        return code;
    }
    match if o.fix_codemap {
        fix_codemap(&o)
    } else if o.static_only {
        gate_static(&o)
    } else {
        gate(&o)
    } {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(e) => {
            eprintln!("gate: FAIL {e}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// #131: every test file of the gate crates is a job of its own after one build, plus the unit tests and doc tests
    /// of each crate; nothing is left to a job that does not exist.
    #[test]
    fn self_test_jobs_cover_every_test_file() {
        let tree = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
        let jobs = self_test_jobs(&tree, "cargo", "gate/Cargo.toml", "t");
        let has = |n: &str| jobs.iter().any(|j| j.name == n);
        assert!(has("gate tests compile") && has("gate tests doc") && has("gate tests codemap/tree") && has("gate tests gate"));
        let files: usize = std::fs::read_dir(tree.join("gate/crates"))
            .unwrap()
            .flatten()
            .map(|c| {
                std::fs::read_dir(c.path().join("tests"))
                    .map_or(0, |d| d.flatten().filter(|e| e.path().extension().is_some_and(|x| x == "rs")).count())
            })
            .sum();
        let per_file = jobs.iter().filter(|j| j.argv.iter().any(|a| a == "--test")).count();
        assert_eq!(per_file, files);
        assert!(jobs.iter().filter(|j| j.name != "gate tests compile").all(|j| j.needs == ["gate tests compile"]));
    }

    fn files(v: &[&str]) -> Vec<String> {
        v.iter().map(|f| (*f).to_owned()).collect()
    }

    /// #374 S3: the gate's own test jobs and clippy run only when the change touches gate/; otherwise one SKIP row each says why.
    #[test]
    fn gate_self_tests_run_only_when_gate_changes() {
        let tree = Path::new("/nonexistent-gate-tree"); // no crates to read: the fail-safe single `gate tests` job
        let mut rows = Vec::new();
        let jobs = tree_jobs(tree, &files(&["src/pf.c", "docs/modules/gate.md", "tools/hw.py"]), &mut rows).unwrap();
        assert!(!jobs.iter().any(|j| j.name.starts_with("gate tests") || j.name == "gate clippy"), "no gate job without a gate change");
        let skip = |n: &str| rows.iter().find(|r| r.name == n).map(|r| (r.verdict, r.note.clone()));
        assert_eq!(skip("gate tests"), Some((Verdict::Skip, "nothing under gate/ changed".to_owned())));
        assert_eq!(skip("gate clippy").map(|x| x.0), Some(Verdict::Skip));
        // a gate change (a source file, a lock file) runs them, with no SKIP row for the tests
        for f in ["gate/crates/gate/src/main.rs", "gate/Cargo.lock"] {
            let mut rows = Vec::new();
            let jobs = tree_jobs(tree, &files(&[f]), &mut rows).unwrap();
            assert!(jobs.iter().any(|j| j.name == "gate tests") && jobs.iter().any(|j| j.name == "gate clippy"), "{f}");
            assert!(!rows.iter().any(|r| r.name == "gate tests"), "{f}");
        }
    }

    /// #374 S3: a tool host test runs only for its tool files or itself; the rule tests always run.
    #[test]
    fn tool_host_tests_run_only_when_their_tool_changes() {
        let d = std::env::temp_dir().join(format!("gate-host-sel-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("tests/host")).unwrap();
        for t in ["test_deploy_safety", "test_deploy_boots", "test_crash_test_job", "test_routing", "test_push_hook"] {
            std::fs::write(d.join(format!("tests/host/{t}.py")), "").unwrap();
        }
        let run = |changed: &[&str]| {
            let mut rows = Vec::new();
            let mut ran: Vec<String> = host_jobs(&d, "gate", &files(changed), &mut rows).into_iter().map(|j| j.name).collect();
            ran.sort();
            let mut skipped: Vec<String> = rows.iter().filter(|r| r.verdict == Verdict::Skip).map(|r| r.name.clone()).collect();
            skipped.sort();
            (ran, skipped)
        };
        let (ran, skipped) = run(&["src/pf.c"]);
        assert_eq!(ran, ["host test_push_hook"]);
        assert_eq!(skipped, ["host test_crash_test_job", "host test_deploy_boots", "host test_deploy_safety", "host test_routing"]);
        // hw.py is shared by three tests; the routing folder and a test file select one each
        let (ran, _) = run(&["tools/hw.py"]);
        assert_eq!(ran, ["host test_crash_test_job", "host test_deploy_boots", "host test_deploy_safety", "host test_push_hook"]);
        let (ran, _) = run(&["tools/hw_bridge.py"]);
        assert_eq!(ran, ["host test_deploy_safety", "host test_push_hook"]);
        let (ran, _) = run(&["tools/measure/pte_job.py"]);
        assert_eq!(ran, ["host test_deploy_safety", "host test_push_hook"]);
        let (ran, _) = run(&["tools/pm/routing/route.py"]);
        assert_eq!(ran, ["host test_push_hook", "host test_routing"]);
        let (ran, _) = run(&["tests/host/test_deploy_safety.py"]);
        assert_eq!(ran, ["host test_deploy_safety", "host test_push_hook"]);
        let _ = std::fs::remove_dir_all(d);
    }

    /// The fixture of the hang tests: a module whose second test spawns a 300 s sleeper (its pid in the returned file) and
    /// sleeps itself. Returns (dir, pidfile).
    fn hang_fixture(tag: &str) -> (PathBuf, PathBuf) {
        let d = std::env::temp_dir().join(format!("gate-hung-{tag}-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        let pidfile = d.join("child.pid");
        std::fs::write(
            d.join("test_hang_fixture.py"),
            [
                "import subprocess, sys, time, unittest",
                "class T(unittest.TestCase):",
                "    def test_quick(self):",
                "        pass",
                "    def test_sleeps_forever(self):",
                "        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])",
                &format!("        open(r'{}', 'w').write(str(p.pid))", pidfile.display()),
                "        time.sleep(300)",
                "",
            ]
            .join("\n"),
        )
        .unwrap();
        (d, pidfile)
    }

    fn shim() -> String {
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../tests/host/gate_run.py").to_string_lossy().into_owned()
    }

    /// #572: a hanging host test is killed at its limit, not at the wall, and the row names the module and the test.
    /// The real `tests/host/gate_run.py` runs a fixture module with a 3 s limit.
    #[test]
    fn hung_host_test_is_killed_at_its_limit_and_named() {
        let (d, _) = hang_fixture("row");
        let py = sys::python();
        let shim = shim();
        let argv = [py.as_str(), shim.as_str(), "-s", d.to_str().unwrap(), "-p", "test_hang_fixture.py"];
        let job = Job::new("host test_hang_fixture", &argv, &d, 1).env("H720_TEST_LIMIT", "3");
        let t0 = Instant::now();
        let rows = runner::run(vec![job], 1, Instant::now() + Duration::from_secs(120), "120 s", &d);
        assert!(t0.elapsed().as_secs() < 60, "killed at its limit, not at the 120 s wall: {:?}", t0.elapsed());
        let row = &rows[0];
        assert_eq!(row.verdict, Verdict::Fail);
        let log = std::fs::read_to_string(d.join("host_test_hang_fixture.log")).unwrap();
        assert!(log.contains("HUNG: host test_hang_fixture: test test_hang_fixture.T.test_sleeps_forever ran "), "{log}");
        assert!(row.note.contains("HUNG: host test_hang_fixture"), "{}", row.note);
        let _ = std::fs::remove_dir_all(d);
    }

    /// #572: the shim itself kills the subprocess tree of a hung test. It runs through a plain `Command`, so none of the
    /// runner's own cleanup (`kill_group` of a finished job) can hide a shim that killed nothing.
    #[test]
    fn hung_host_test_shim_kills_its_own_tree() {
        let (d, pidfile) = hang_fixture("tree");
        let out = std::process::Command::new(sys::python())
            .args([shim().as_str(), "-s", d.to_str().unwrap(), "-p", "test_hang_fixture.py"])
            .env("H720_TEST_LIMIT", "3")
            .stdin(std::process::Stdio::null())
            .output()
            .unwrap();
        let err = String::from_utf8_lossy(&out.stderr);
        assert!(!out.status.success(), "a hung module must exit non-zero");
        assert!(err.contains("HUNG: host test_hang_fixture"), "{err}");
        let pid: u32 = std::fs::read_to_string(&pidfile).unwrap().trim().parse().unwrap();
        std::thread::sleep(Duration::from_millis(500));
        assert!(!sys::process_table().iter().any(|(p, _)| *p == pid), "the hung test's subprocess {pid} survived the shim");
        let _ = std::fs::remove_dir_all(d);
    }

    /// The folders rule runs alone for a src/ change, rides on `gate tests` for a gate/ change, and skips otherwise.
    #[test]
    fn build_folders_rule_runs_once_or_skips() {
        let tree = Path::new("/nonexistent-gate-tree");
        let plan = |changed: &[&str]| {
            let mut rows = Vec::new();
            let jobs = tree_jobs(tree, &files(changed), &mut rows).unwrap();
            let alone = jobs.iter().any(|j| j.name == "build folders");
            let skip = rows.iter().find(|r| r.name == "build folders").map(|r| r.note.clone());
            (alone, skip)
        };
        let (alone, skip) = plan(&["src/pf.c"]);
        assert!(alone && skip.is_none());
        let (alone, skip) = plan(&["gate/crates/gate/src/main.rs", "src/pf.c"]);
        assert!(!alone && skip.is_some_and(|n| n.contains("gate tests build/folders")));
        let (alone, skip) = plan(&["docs/x.md"]);
        assert!(!alone && skip.is_some_and(|n| n.contains("nothing under src/")));
    }

    #[test]
    fn isa_runs_for_product_or_its_own_tool() {
        assert!(isa_wanted(true, true, &files(&["src/pf.c"])));
        assert!(isa_wanted(true, false, &files(&["tools/check_isa.py"])));
        assert!(!isa_wanted(true, false, &files(&["tools/hw.py"])));
        assert!(!isa_wanted(false, true, &files(&["tools/check_isa.py"])), "--no-builds skips it");
    }

    #[test]
    fn branch_column_names_the_worktree_when_detached() {
        assert_eq!(branch_label("task/1-x", Path::new("/home/claude/wt/383")), "task/1-x");
        assert_eq!(branch_label("HEAD", Path::new("/home/claude/wt/383")), "383");
        assert_eq!(branch_label("", Path::new("/home/claude/wt/383")), "383");
    }

    /// #374 S3: one independent `isa <flavour>` job per built flavour, so the pool runs them in parallel.
    #[test]
    fn isa_is_one_row_per_built_flavour() {
        let jobs = isa_jobs(Path::new("."));
        let names: Vec<&str> = jobs.iter().map(|j| j.name.as_str()).collect();
        assert_eq!(names, ["isa release", "isa telem", "isa ptagent"]);
        assert!(jobs.iter().all(|j| j.needs.is_empty() && j.est == 30 && j.argv[..2] == [sys::python().as_str(), "tools/check_isa.py"]));
        assert_eq!(jobs[1].argv[2..], ["--telem"]);
        assert_eq!(jobs[2].argv[2..], ["--playtest", "--agent"]);
    }

    /// #374 S3: one TSV line per run, a failed write never throws.
    #[test]
    fn run_line_and_log() {
        assert_eq!(utc(0), "1970-01-01T00:00:00Z");
        assert_eq!(utc(1_700_000_000), "2023-11-14T22:13:20Z");
        assert_eq!(utc(1_709_164_800 + 86_399), "2024-02-29T23:59:59Z");
        let mut slow = Row::new("gate tests", Verdict::Pass, "");
        slow.secs = Some(140.4);
        let mut fast = Row::new("alloc", Verdict::Fail, "");
        fast.secs = Some(1.0);
        let rows = [slow, fast, Row::new("isa", Verdict::Skip, "x")];
        let line = run_line(1_700_000_000, "task/1-x", "0123456789abcdef", &rows, 151.6);
        assert_eq!(line, "2023-11-14T22:13:20Z	task/1-x	0123456789ab	1	1	1	152	gate tests	140");
        assert!(run_line(0, "b", "h", &[], 0.0).ends_with("	0	0	0	0	-	0"));
        let d = std::env::temp_dir().join(format!("gate-runs-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        let f = d.join("runs.tsv");
        log_run(&f, "a	b");
        log_run(&f, "c	d");
        assert_eq!(std::fs::read_to_string(&f).unwrap(), format!("{RUNS_HEADER}
a	b
c	d
"));
        log_run(&d.join("no/such/dir/runs.tsv"), "x"); // unwritable: a note, no panic
        let _ = std::fs::remove_dir_all(d);
    }

    /// #278: stale size evidence names `gate --fix-codemap --base origin/main` in the row and in one line printed before the jobs.
    #[test]
    fn stale_size_evidence_names_the_fix() {
        let d = std::env::temp_dir().join(format!("gate-cm-stale-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        let fix = "fix: the size evidence predates this src/ tree; run: ".to_owned() + codemap::check::FIX_SIZES;
        let o = codemap::check::Outcome { ok: false, stale_sizes: true, lines: vec!["codemap FAIL".into(), fix], ..Default::default() };
        let line = stale_sizes_line(&o).expect("a line for stale evidence");
        assert!(line.contains("gate --fix-codemap --base origin/main"), "{line}");
        assert!(codemap_row(&o, 1.0, &d, "", false).note.contains("--fix-codemap --base origin/main"));
        assert!(codemap::shape::STALE_DIGEST.contains("--fix-codemap --base origin/main"), "the test panics carry the fix too");
        assert_eq!(stale_sizes_line(&codemap::check::Outcome { ok: true, ..Default::default() }), None);
        let _ = std::fs::remove_dir_all(d);
    }

    /// #553 review M1: a branch that deletes the committed sizes.tsv FAILs the codemap row; both trees having it, or
    /// neither (the world after #554), pass; the no-evidence note shows on the row.
    #[test]
    fn deleting_sizes_tsv_fails_the_codemap_row() {
        let d = std::env::temp_dir().join(format!("gate-cm-sizes-del-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("docs/codemap")).unwrap();
        let g = |args: &[&str]| {
            let o = std::process::Command::new("git")
                .arg("-C")
                .arg(&d)
                .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
                .args(args)
                .output()
                .unwrap();
            assert!(o.status.success(), "{args:?}: {}", String::from_utf8_lossy(&o.stderr));
        };
        g(&["init", "-q"]);
        std::fs::write(d.join("docs/codemap/sizes.tsv"), "x\n").unwrap();
        std::fs::write(d.join("a.txt"), "a\n").unwrap();
        g(&["add", "-A"]);
        g(&["commit", "-q", "-m", "with"]);
        g(&["tag", "with"]);
        std::fs::write(d.join("a.txt"), "b\n").unwrap();
        g(&["commit", "-qam", "still with"]);
        g(&["tag", "with2"]);
        g(&["rm", "-q", "docs/codemap/sizes.tsv"]);
        g(&["commit", "-q", "-m", "without"]);
        g(&["tag", "without"]);
        std::fs::write(d.join("a.txt"), "c\n").unwrap();
        g(&["commit", "-qam", "still without"]);
        g(&["tag", "without2"]);
        let clean = codemap::check::Outcome { ok: true, lines: vec!["codemap OK: x".into()], ..Default::default() };
        let row = |base: &str, head: &str| codemap_row(&clean, 1.0, &d, "", sizes_deleted(&d, base, head));
        let bad = row("with", "without");
        assert_eq!(bad.verdict, Verdict::Fail);
        assert_eq!(bad.note, "sizes.tsv deleted on this branch: size evidence removed; only #554 (S3, owner OK) may do this");
        assert_eq!(row("with", "with2").verdict, Verdict::Pass);
        assert_eq!(row("without", "without2").verdict, Verdict::Pass);
        assert_eq!(row("without", "with").verdict, Verdict::Pass, "adding the file back is fine");
        let none = codemap::check::Outcome { ok: true, lines: vec!["codemap OK: x".into()], no_size_evidence: true, ..Default::default() };
        let r = codemap_row(&none, 1.0, &d, "", false);
        assert_eq!(r.verdict, Verdict::Pass);
        assert!(r.note.contains("no size evidence"), "{}", r.note);
        let _ = std::fs::remove_dir_all(d);
    }

    /// #74: a drift-only code map is regenerated in place but the run FAILs (the committed tree is what merges).
    #[test]
    fn regenerated_drift_fails_the_run() {
        let d = std::env::temp_dir().join(format!("gate-cm-row-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        let drift = codemap::check::Outcome { ok: true, lines: vec!["codemap OK: x".into()], regenerated: 3, ..Default::default() };
        let row = codemap_row(&drift, 1.0, &d, "", false);
        assert_eq!(row.verdict, Verdict::Fail);
        assert_eq!(row.note, "regenerated 3 derived file(s): commit docs/codemap and rerun");
        let clean = codemap::check::Outcome { ok: true, lines: vec!["codemap OK: x".into()], ..Default::default() };
        assert_eq!(codemap_row(&clean, 1.0, &d, "", false).verdict, Verdict::Pass);
        let dirty = codemap_row(&clean, 1.0, &d, " M docs/codemap/SYMBOLS.tsv", false);
        assert_eq!(dirty.verdict, Verdict::Fail, "a rerun on uncommitted regenerated files must not pass");
        assert!(dirty.note.contains("commit docs/codemap"), "{}", dirty.note);
        let o = Opts { base: "a".into(), head: "b".into(), jobs: 1, wall: 1, builds: false, fix_codemap: false, static_only: false, allow_dirty: false };
        assert!(!report(&mut [row], &o, Instant::now(), Duration::ZERO, &d, "release delta: n/a (test)"), "the gate exits non-zero");
        let _ = std::fs::remove_dir_all(d);
    }

    /// #155: `--fix-codemap` on uncommitted src/ names the cure (commit, or `--fix-drift` for drift alone), and a
    /// missing base/ names the worktree helper.
    #[test]
    fn author_traps_name_their_fix() {
        let d = std::env::temp_dir().join(format!("gate-fixcm-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("src")).unwrap();
        std::fs::write(d.join("src/a.c"), "int a;\n").unwrap();
        let g = |args: &[&str]| {
            let o = std::process::Command::new("git")
                .arg("-C")
                .arg(&d)
                .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
                .args(args)
                .output()
                .unwrap();
            assert!(o.status.success(), "{args:?}");
        };
        g(&["init", "-q"]);
        g(&["add", "-A"]);
        g(&["commit", "-q", "-m", "x"]);
        assert!(uncommitted_src(&d).is_ok());
        std::fs::write(d.join("src/a.c"), "int a, b;\n").unwrap();
        let e = uncommitted_src(&d).unwrap_err();
        assert!(e.contains("git commit") && e.contains("--fix-drift") && e.contains("src/a.c"), "{e}");
        let e = check_base(&d).unwrap_err();
        assert!(e.contains("wt_setup.sh") && e.contains("cp -a"), "{e}");
        let _ = std::fs::remove_dir_all(d);
    }

    /// #452: `--allow-dirty` parses for the gate and for prep.
    #[test]
    fn allow_dirty_parses() {
        let a = |v: &[&str]| v.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>();
        assert!(parse(&a(&["--allow-dirty"])).unwrap().allow_dirty);
        assert!(!parse(&a(&[])).unwrap().allow_dirty);
    }

    /// #458: prep stops at the first failing step, names it and its fix, and never runs a later step.
    #[test]
    fn prep_stops_at_the_first_failure() {
        let ran = std::cell::RefCell::new(Vec::new());
        let step = |name: &'static str, res: Result<(), String>| -> PrepStep<'_> {
            let ran = &ran;
            (
                name,
                Box::new(move || {
                    ran.borrow_mut().push(name);
                    res.clone()
                }),
            )
        };
        let mut steps = vec![step("one", Ok(())), step("two", Err("do the fix".into())), step("three", Ok(()))];
        let e = run_steps(&mut steps).unwrap_err();
        assert!(e.contains("step 2/3") && e.contains("(two)") && e.contains("do the fix"), "{e}");
        assert_eq!(*ran.borrow(), ["one", "two"], "step three must not run");
        let mut ok = vec![step("a", Ok(())), step("b", Ok(()))];
        assert!(run_steps(&mut ok).is_ok());
    }

    /// #498: prep and the gate's clippy row run one command line (the step cannot pass what the gate fails).
    #[test]
    fn prep_clippy_is_the_gates_clippy() {
        let a = clippy_args("m/Cargo.toml");
        assert_eq!(a[..3], ["clippy", "--workspace", "--all-targets"]);
        assert!(a.windows(2).any(|w| w == ["-D", "warnings"]) && a.windows(2).any(|w| w == ["-F", "unsafe_code"]) && a.contains(&"m/Cargo.toml"));
    }

    /// #498 (#442): a dirty tree is first regenerated; only generated docs/codemap files left dirty give the one-line
    /// "commit the regenerated code map" refusal, anything else the generic refusal; a clean tree never regenerates.
    /// Real git repositories, the real dirty scan.
    #[test]
    fn prep_dirty_names_the_regenerated_code_map() {
        let git = |d: &Path, a: &[&str]| {
            let o = std::process::Command::new("git").arg("-C").arg(d).args(a).output().unwrap();
            assert!(o.status.success(), "{a:?}: {}", String::from_utf8_lossy(&o.stderr));
        };
        let d = std::env::temp_dir().join(format!("gate-prep-dirty-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("docs/codemap")).unwrap();
        std::fs::create_dir_all(d.join("src")).unwrap();
        std::fs::write(d.join("docs/codemap/FILES.md"), "one\n").unwrap();
        std::fs::write(d.join("src/a.c"), "int a;\n").unwrap();
        git(&d, &["init", "-q"]);
        git(&d, &["-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"]);
        git(&d, &["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]);
        let calls = std::cell::Cell::new(0);
        let mut regen = |_: &Path| calls.set(calls.get() + 1);
        assert!(prep_dirty(&d, false, &mut regen).is_ok());
        assert_eq!(calls.get(), 0, "a clean tree is not regenerated here");
        std::fs::write(d.join("docs/codemap/FILES.md"), "two\n").unwrap();
        let e = prep_dirty(&d, false, &mut regen).unwrap_err();
        assert_eq!(calls.get(), 1, "the map is regenerated before the refusal");
        assert!(e.contains("commit the regenerated code map, then rerun prep") && !e.contains('\n'), "{e}");
        std::fs::write(d.join("src/a.c"), "int b;\n").unwrap();
        let e = prep_dirty(&d, false, &mut regen).unwrap_err();
        assert!(e.contains("tracked file(s) changed") && e.contains("src/a.c"), "a source change keeps the generic refusal: {e}");
        assert!(prep_dirty(&d, true, &mut regen).is_ok(), "--allow-dirty passes");
        let _ = std::fs::remove_dir_all(d);
    }

    /// #505: two diverged branches that both changed sizes.tsv (each build's `@commit` row) merge cleanly under
    /// `merge=union` into a file that fails its round trip; the prep sizes step regenerates it (the real sizes capture
    /// over fixture build outputs; the flavour compilers are the only thing not run) and HEAD gains ONE commit that
    /// touches only docs/codemap. Other dirt left by the regeneration is not committed. Real git, real merge.
    #[test]
    fn prep_sizes_commits_the_regenerated_code_map_after_a_union_merge() {
        let d = std::env::temp_dir().join(format!("gate-prep-sizes-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        for sub in ["builds", "docs/modules", "docs/codemap", "src"] {
            std::fs::create_dir_all(d.join(sub)).unwrap();
        }
        let git = |a: &[&str]| git::git(&d, a).unwrap();
        let builds = |commit: &str| {
            for (suffix, flavour) in [("r", "release"), ("p", "playtest"), ("", "telem"), ("s", "study"), ("pta", "ptagent")] {
                let stem = d.join(format!("builds/test{suffix}"));
                let manifest = format!(
                    r#"{{"flags": {{"flavour": "{flavour}"}}, "cave_used": 32, "cave_size": 64, "asm_used": 8, "occ_size": 16, "commit": "{commit}"}}"#
                );
                std::fs::write(stem.with_extension("json"), manifest).unwrap();
                std::fs::write(stem.with_extension("map"), "00000010  OCC_OFF\nSection .text\n00000000 003B5000 unit\n").unwrap();
                std::fs::write(stem.with_extension("nm"), "003b5010 T unit\n").unwrap();
            }
            codemap::check::write_sizes(&d, "test", None).unwrap();
        };
        std::fs::write(d.join("docs/modules/modules.json"), r#"{"fixture": ["src/fixture.*"]}"#).unwrap();
        std::fs::write(d.join("src/fixture.c"), "void unit(void) {}\n").unwrap();
        std::fs::write(d.join(".gitattributes"), "docs/codemap/sizes.tsv merge=union\n").unwrap();
        git(&["init", "-q", "-b", "main"]);
        git(&["config", "user.name", "prep test"]);
        git(&["config", "user.email", "prep@test.local"]);
        builds("base");
        git(&["add", "-A", "--", ".gitattributes", "docs", "src"]);
        git(&["commit", "-q", "-m", "base"]);
        git(&["checkout", "-q", "-b", "a"]);
        builds("aaaa");
        git(&["commit", "-q", "-am", "a sizes"]);
        git(&["checkout", "-q", "-b", "b", "main"]);
        builds("bbbb");
        git(&["commit", "-q", "-am", "b sizes"]);
        git(&["merge", "-q", "--no-edit", "a"]);
        let e = codemap::check::sizes_round_trip_error(&d).expect("the union merge leaves two @commit rows per build");
        assert!(e.contains("rows differ from their own round trip"), "{e}");
        let count = || git(&["rev-list", "--count", "HEAD"]).parse::<usize>().unwrap();
        let before = count();
        let mut regen = || {
            builds("merged");
            Ok(codemap::check::sizes_round_trip_error(&d).is_none())
        };
        assert!(prep_sizes(&d, false, &mut regen).is_ok());
        assert_eq!(count(), before, "not needed: nothing runs");
        prep_sizes(&d, true, &mut regen).unwrap();
        assert_eq!(count(), before + 1, "one commit");
        assert_eq!(git(&["diff", "--name-only", "HEAD~1", "HEAD"]), "docs/codemap/sizes.tsv");
        assert_eq!(git(&["log", "-1", "--format=%s"]), PREP_COMMIT_MSG);
        assert!(git(&["status", "--porcelain", "--untracked-files=no"]).is_empty() && codemap::check::sizes_round_trip_error(&d).is_none());
        // other dirt beside the regenerated map is not committed: the author decides
        let mut regen = || {
            builds("again");
            std::fs::write(d.join("src/fixture.c"), "void unit(void) { }\n").unwrap();
            Ok(true)
        };
        prep_sizes(&d, true, &mut regen).unwrap();
        assert_eq!(count(), before + 1, "no commit with src/ dirt");
        assert!(git(&["status", "--porcelain", "--untracked-files=no"]).contains("src/fixture.c"));
        git(&["checkout", "-q", "--", "src"]);
        // an untracked new docs/codemap file is not staged and is named in the output; the tracked map is committed
        let mut regen = || {
            builds("fresh");
            std::fs::write(d.join("docs/codemap/new_card.md"), "new\n").unwrap();
            Ok(true)
        };
        prep_sizes(&d, true, &mut regen).unwrap();
        assert_eq!(count(), before + 2, "the tracked map is committed");
        assert!(git(&["status", "--porcelain"]).contains("?? docs/codemap/new_card.md"), "the untracked file stays untracked");
        assert_eq!(git(&["diff", "--name-only", "HEAD~1", "HEAD"]), "docs/codemap/sizes.tsv");
        // never a commit on main or a detached HEAD: the old one-line refusal
        let mut regen = || {
            builds("guard");
            Ok(true)
        };
        let total = count();
        git(&["checkout", "-q", "main"]);
        let e = prep_sizes(&d, true, &mut regen).unwrap_err();
        assert!(e.contains("commit the regenerated code map, then rerun prep") && !e.contains('\n'), "{e}");
        assert_eq!(git(&["rev-list", "--count", "HEAD"]), "1", "main is untouched (still its base commit)");
        git(&["checkout", "-q", "--", "docs"]);
        git(&["checkout", "-q", "--detach", "b"]);
        let e = prep_sizes(&d, true, &mut regen).unwrap_err();
        assert!(e.contains("commit the regenerated code map, then rerun prep"), "{e}");
        assert_eq!(count(), total, "no commit on a detached HEAD");
        let _ = std::fs::remove_dir_all(d);
    }

    #[test]
    fn options() {
        let a = |v: &[&str]| v.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>();
        let o = parse(&a(&["--base", "main~1", "--head", "main", "-j", "3", "--no-builds"])).unwrap();
        assert_eq!((o.base.as_str(), o.head.as_str(), o.jobs, o.builds, o.wall), ("main~1", "main", 3, false, WALL_SECS));
        assert_eq!(WALL_SECS, 600, "D-proc-86: the gate wall limit is 10 min");
        assert!(parse(&a(&["--wall", "601"])).is_err());
        assert_eq!(parse(&a(&["--wall", "600"])).unwrap().wall, 600);
        assert!(parse(&a(&["--bogus"])).is_err());
        assert!(parse(&a(&["--static", "--base", "main"])).unwrap().static_only);
        assert!(!o.static_only);
        // #202: only the static path passes `--no-analysis`; the full gate's integ job never does
        let has = |j: &Job| j.argv.iter().any(|a| a == "--no-analysis");
        let tree = Path::new("/t");
        assert!(has(&integ_job("gate", tree, "mb", &[], true)) && !has(&integ_job("gate", tree, "mb", &[], false)));
        assert!(parse(&a(&["--static", "--head", "main"])).is_err() && parse(&a(&["--static", "--fix-codemap"])).is_err());
        assert_eq!((wall_text(600), wall_text(30), wall_text(90)), ("10 min".into(), "30 s".into(), "90 s".into()));
    }
}
