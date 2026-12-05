//! gate - the Halo720 merge gate (D-proc-78, D-proc-79), a hard 10 min wall limit (D-proc-86): architecture
//! compliance on the changed code, every check a child process, all in parallel, one summary table, exit 1 on any FAIL.
//!
//! usage: cargo run --release -p gate -- [--base origin/main] [--head HEAD] [-j N] [--wall SECS] [--no-builds]
//!        gate --static [--base origin/main] [-j N]      (#202: the static rule checks only, no builds, no emulator)
//!        gate --fix-codemap [-j N]
//!        gate check alloc|stack|hotpath|selfcheck|meter|refs|seamtab|relint [--root DIR] [--dump]
//!        gate check frag --base REF --head REF [--root DIR]
//!        gate check integ --base MB [--write-baseline] [--root DIR]
//!        gate frag BASE [HEAD] [--root DIR]
//!        gate seamtab --write|--print [--root DIR]
//!        gate codemap [--root DIR] --check|--fix-drift|--write|--hooks|--rename OLD=NEW [--rename ...]|--sizes TAG [--builds DIR]|--card MODULE [--routine NAME]
//!        gate with-lock [--] CMD [ARGS...]      (CMD under the box-wide gate lock, #74)
//!        gate emu-list [--root DIR]
//!        gate emu-touched --base REF [--head REF] [--root DIR]
//!        gate emu-run --tree DIR --suite NAME --flavour F --xbe X --map M --cache DIR --out DIR
//!        gate map|pack|ask|commentdiff|rules|paint ...   (the context tools, crates/ctx; was tools/ctx/*.py)
//! See gate/README.md for the checks and when each runs.
#![forbid(unsafe_code)]

mod builds;
mod emu;
mod git;
mod lock;
mod pool;
mod runner;

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use runner::{Job, Row, Verdict};

const USAGE: &str = "usage: gate [--base REF] [--head REF] [-j N] [--wall SECS] [--no-builds]\n       gate --static [--base REF] [-j N]      (the rule checks only, seconds, no builds; not a merge verdict)\n       gate --fix-codemap [-j N]\n       gate check alloc|stack|hotpath|selfcheck|meter|refs|seamtab|relint [--root DIR] [--dump]\n       gate check frag --base REF --head REF [--root DIR]\n       gate check dpath --xbe FILE [--stock FILE]\n       gate check integ --base MB [--write-baseline] [--no-analysis] [--root DIR]\n       gate frag BASE [HEAD] [--root DIR]\n       gate seamtab --write|--print [--root DIR]\n       gate codemap [--root DIR] --check|--fix-drift|--write|--hooks|--rename OLD=NEW [--rename ...]|--sizes TAG [--builds DIR]|--card MODULE [--routine NAME]\n       gate with-lock [--] CMD [ARGS...]\n       gate emu-list [--root DIR]\n       gate emu-run --tree DIR --suite NAME --flavour F --xbe X --map M --cache DIR --out DIR\n       gate map [--root DIR] [--capture-sizes TAG]\n       gate pack TASK [--max-tokens N] [--repo DIR] [-o FILE] [--module M ...]\n       gate ask QUESTION [--box HOST] [--haiku] [--repo DIR]\n       gate commentdiff BEFORE AFTER\n       gate rules [--root DIR]\n       gate paint --browser CHROME --out DIR [--root DIR]";
/// D-proc-86 (was D-proc-78's 20 min): 10 min hard wall limit.
const WALL_SECS: u64 = 10 * 60;

struct Opts {
    base: String,
    head: String,
    jobs: usize,
    wall: u64,
    builds: bool,
    fix_codemap: bool,
    /// #202: only the static rule checks, no builds, no emulator, no test jobs
    static_only: bool,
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

/// `gate check NAME`: one architecture check in this process.
fn check(args: &[String]) -> ExitCode {
    let Some(name) = args.first() else {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    };
    if name == "dpath" {
        return dpath_cmd(&args[1..]);
    }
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

/// Rough seconds alone of each host test module (measured on the 6-core WSL), for longest-first ordering only.
fn host_est(stem: &str) -> u32 {
    match stem {
        "test_re_tools" => 12,
        "test_console_budget" => 113,
        _ => 5,
    }
}

/// #278-4: host modules whose tests sleep in real time (most of their wall is waiting) and so run as N jobs, each `H720_SHARD=K/N`; the module's own
/// `load_tests` keeps the K-th balanced part (`tests/host/test_tool_nits.py` checks that the parts are the whole module, once).
const HOST_SHARDS: &[(&str, usize)] = &[("test_console_budget", 4)];

/// One job per tests/host module (or per shard of a module in [`HOST_SHARDS`]); `H720_GATE` names this gate binary (`tools/re/re.py lint` runs its relint).
fn host_jobs(tree: &Path, exe: &str) -> Vec<Job> {
    let mut names: Vec<String> = std::fs::read_dir(tree.join("tests/host"))
        .map(|rd| rd.flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect())
        .unwrap_or_default();
    names.retain(|n| n.starts_with("test_") && Path::new(n).extension().is_some_and(|e| e == "py"));
    names.sort();
    let mut jobs = Vec::new();
    for n in &names {
        let stem = n.trim_end_matches(".py");
        let argv = ["python3", "-m", "unittest", "discover", "-s", "tests/host", "-p", n];
        if let Some(&(_, count)) = HOST_SHARDS.iter().find(|(m, _)| *m == stem) {
            let est = host_est(stem) / u32::try_from(count).unwrap_or(1) + 1;
            for k in 0..count {
                let job = Job::new(format!("host {stem} {}/{count}", k + 1), &argv, tree, est);
                jobs.push(job.env("H720_GATE", exe).env("H720_SHARD", &format!("{k}/{count}")));
            }
        } else {
            jobs.push(Job::new(format!("host {stem}"), &argv, tree, host_est(stem)).env("H720_GATE", exe));
        }
    }
    jobs
}

/// #278-3: `tests/test_hw.py` (`tools/hw.py` against a mock agent, 212 tests, about 11 min whole) is split into this many `--shard K/N` jobs, each about a
/// minute, when a file that it exercises changed.
const HW_SHARDS: usize = 12;

/// The files `tests/test_hw.py` exercises: `tools/hw*.py`, `tools/measure/hw_*.py`, the test itself and what it loads (the run fixture, `prof_run`, `deploy_safety`).
fn hw_tests_apply(f: &str) -> bool {
    let py = Path::new(f).extension().is_some_and(|e| e == "py");
    let tools_hw = f.strip_prefix("tools/").is_some_and(|r| r.starts_with("hw") && !r.contains('/'));
    let measure_hw = f.strip_prefix("tools/measure/").is_some_and(|r| r.starts_with("hw_") && !r.contains('/'));
    py && (tools_hw || measure_hw || matches!(
            f,
            "tests/test_hw.py"
                | "tests/hw_run_fixture.py"
                | "tools/prof_run.py"
                | "tools/deploy_safety.py"
                | "tools/pngio.py"
                | "tools/crashlog.py"
                | "tools/aa_eval/seam_eval.py"
                | "tools/measure/trap163_job.py"
        ))
}

/// The `hw tests K/N` jobs when a changed file is one `hw_tests_apply` names, else one SKIP row.
fn hw_test_jobs(tree: &Path, changed: &[String], rows: &mut Vec<Row>) -> Vec<Job> {
    let Some(f) = changed.iter().find(|f| hw_tests_apply(f)) else {
        rows.push(Row::new("hw tests", Verdict::Skip, "no tools/hw*.py, tools/measure/hw_*.py or tests/test_hw.py change"));
        return vec![];
    };
    println!("hw tests: {HW_SHARDS} shard(s) of tests/test_hw.py ({f} changed)");
    (0..HW_SHARDS)
        .map(|k| Job::new(format!("hw tests {}/{HW_SHARDS}", k + 1), &["python3", "tests/test_hw.py", "--shard", &format!("{k}/{HW_SHARDS}")], tree, 60))
        .collect()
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
const BASE_FIX: &str = "cp -a /home/claude/ref/base base   (or make worktrees with tools/wt_setup.sh BRANCH DIR)";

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
    // #202: the holder's name is what a waiting gate prints once ("waiting for the gate lock ... (<who>, pid, since)")
    let branch = git::git(root, &["rev-parse", "--abbrev-ref", "HEAD"]).unwrap_or_default();
    let who = format!("a gate run of branch {branch} in {}", root.display());
    let held = lock::acquire(&lock::path(&cache_dir()), &who, &mut |l| println!("gate: {l}"))?;
    println!("gate: lock wait {:.1} s (the wall below counts from the lock and the CPU slots, D-proc-113)", held.waited.as_secs_f64());
    Ok(held)
}

fn cache_dir() -> PathBuf {
    if let Some(c) = std::env::var_os("GATE_CACHE") {
        return PathBuf::from(c);
    }
    let home = std::env::var_os("HOME").map_or_else(std::env::temp_dir, PathBuf::from);
    home.join(".cache/halo720-gate")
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

/// The checks that run on the head tree, and SKIP rows for those the change does not need.
fn tree_jobs(tree: &Path, changed: &[String], rows: &mut Vec<Row>) -> Result<Vec<Job>, String> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let exe = exe.to_string_lossy();
    let mut jobs = static_jobs(tree, &exe);
    jobs.extend(host_jobs(tree, &exe));
    jobs.extend(hw_test_jobs(tree, changed, rows));
    let cargo = std::env::var("CARGO").unwrap_or_else(|_| "cargo".into());
    let manifest = tree.join("gate/Cargo.toml").to_string_lossy().into_owned();
    let target = |sub: &str| tree.join("gate/target").join(sub).to_string_lossy().into_owned();
    // 048i: the longest job of every gate run (about 110 s of compile from cold), so it starts first; a fresh target dir
    // gains nothing from incremental state or debug info (cold compile 136 -> 110 s, 1.5 GB -> 134 MB on disk)
    jobs.extend(self_test_jobs(tree, &cargo, &manifest, &target("selftest")));
    if !changed.iter().any(|f| f.starts_with("gate/")) {
        rows.push(Row::new("gate clippy", Verdict::Skip, "nothing under gate/ changed"));
        return Ok(jobs);
    }
    let clippy =
        [&cargo, "clippy", "--workspace", "--all-targets", "--manifest-path", &manifest, "--", "-D", "warnings", "-F", "unsafe_code"];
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
/// the change does not touch is a SKIP row; the STRIP suites are one SKIP row (they run in `tests/run_all.py`).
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
    rows.push(Row::new(
        "emu strip",
        Verdict::Skip,
        format!("{} suite(s); the weekly tier was retired (D-proc-116, {TABLE})", table.strip.len(), TABLE = emu::TABLE),
    ));
    let picked = emu::select(&table, &modules, &closures, changed, product, pipeline);
    let n = picked.iter().filter(|p| p.is_some()).count();
    rows.push(Row::new(
        "emu table",
        Verdict::Pass,
        format!("{} KEEP, {} STRIP, every tests/emu_*.py classified; {n} KEEP suite(s) selected", table.keep.len(), table.strip.len()),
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
fn report(rows: &mut [Row], o: &Opts, t0: Instant, waited: Duration, logdir: &Path) -> bool {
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
    println!("\n{table}{summary}\nlogs: {}", logdir.display());
    let _ = std::fs::write(logdir.join("summary.txt"), format!("{table}{summary}\n"));
    nf == 0
}

/// The wall limit as people say it: "10 min", "90 s".
fn wall_text(secs: u64) -> String {
    if secs >= 60 && secs.is_multiple_of(60) { format!("{} min", secs / 60) } else { format!("{secs} s") }
}

/// The codemap check as a table row (its output goes to `codemap.log`; a failing one is printed too). `dirty` is
/// `git status --porcelain -- docs/codemap` of the checkout the check read (empty when it read a clean worktree): the
/// gate judges what is committed, so a map that only passes on uncommitted files FAILs.
fn codemap_row(o: &codemap::check::Outcome, secs: f64, logdir: &Path, dirty: &str) -> Row {
    let text = o.lines.join("\n");
    let _ = std::fs::write(logdir.join("codemap.log"), format!("{text}\n"));
    let first = o.lines.first().map_or("(no output)", String::as_str);
    let (verdict, note) = if o.regenerated > 0 {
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
    } else {
        (Verdict::Pass, first.to_owned())
    };
    Row { name: "codemap".into(), verdict, secs: Some(secs), start: None, cpu: None, note }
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
    fn finish(mut self, rows: &mut Vec<Row>, logdir: &Path, deadline: Instant, read: Option<&Path>) -> usize {
        match self.rx.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
            Ok((out, secs)) => {
                let dirty =
                    read.map_or(String::new(), |r| git::git(r, &["status", "--porcelain", "--", "docs/codemap"]).unwrap_or_default());
                rows.push(codemap_row(&out, secs, logdir, &dirty));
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

/// `gate emu-touched --base BASE [--head REV] [--root DIR]` (D-proc-112, `tests/run_all.py --touched`): prints one line
/// `<suite><TAB><why>` for every emulator suite, KEEP or STRIP, that the change BASE...HEAD touches, by the gate's own rules
/// (`emu::touched`: the suite file, a helper it loads, a module it names, the build pipeline).
fn emu_touched_cmd(args: &[String]) -> Result<(), String> {
    let (mut base, mut head, mut root) = (None, "HEAD".to_owned(), None);
    let mut it = args.iter();
    while let Some(a) = it.next() {
        let mut val = || it.next().cloned().ok_or_else(|| format!("{a} needs a value"));
        match a.as_str() {
            "--base" => base = Some(val()?),
            "--head" => head = val()?,
            "--root" => root = Some(PathBuf::from(val()?)),
            _ => return Err(format!("unknown argument {a}")),
        }
    }
    let base = base.ok_or("--base REV is required")?;
    let root = match root {
        Some(r) => r,
        None => repo_root()?,
    };
    let mb = git::git(&root, &["merge-base", &git::commit(&root, &base)?, &git::commit(&root, &head)?])?;
    let changed = git::changed(&root, &base, &head)?;
    let pipe = merged_pipeline(&root, &mb, &head);
    let is_product = |f: &str| pipe.covers(f) || git::is_product(f, &pipe.files);
    if !git::git(&root, &["status", "--porcelain"])?.is_empty() {
        eprintln!("note: uncommitted changes in {}: the diff is {base}...{head}, commit first to include them", root.display());
    }
    for (name, why) in emu::touched(&root, &changed, &is_product, &|f: &str| pipe.covers(f))? {
        println!("{name}	{why}");
    }
    Ok(())
}

#[allow(clippy::too_many_lines)]
fn gate(o: &Opts) -> Result<bool, String> {
    let root = repo_root()?;
    check_base(&root)?;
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

    let regenerated = codemap_run.finish(&mut rows, &logdir, deadline, in_place.then_some(root.as_path()));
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
    let ok = report(&mut rows, o, t0, lock.waited, &logdir);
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
const STATIC_SKIPS: [(&str, &str); 7] = [
    ("builds", "needs a build: release, telem, playtest, ptagent of base and head"),
    ("emu suites", "needs a build: the emulator suites run on the head image"),
    ("host tests", "tests/host unittest modules: some build or run tools, too slow for a seconds-long pass"),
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
/// fixing). It takes no gate lock, builds nothing, regenerates nothing and writes only logs under `gate/target`; it is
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
    jobs.push(Job::new("fragcheck", &[&exe_s, "check", "frag", "--base", &mb, "--head", &head, "--root", &root_s], &root, 6));
    jobs.push(integ_job(&exe_s, &root, &mb, &[], true));
    let mut rows: Vec<Row> = Vec::new();
    println!("running {} check(s) and the code map check, -j {}, wall limit {} s; logs in {}", jobs.len(), o.jobs, o.wall, logdir.display());
    // the code map check (the longest, it never writes here) runs beside the jobs, not before them
    rows.extend(runner::run_tail(jobs, o.jobs, deadline, &wall_text(o.wall), &logdir, STATIC_TAIL_LINES));
    codemap_run.finish(&mut rows, &logdir, deadline, None);
    for (name, why) in STATIC_SKIPS {
        rows.push(Row::new(name, Verdict::Skip, format!("--static: {why}")));
    }
    let ok = report(&mut rows, o, t0, Duration::ZERO, &logdir);
    let skipped: Vec<&str> = STATIC_SKIPS.iter().map(|(n, _)| *n).collect();
    println!(
        "gate --static: {} in {:.1} s; skipped (need a build or run only in the full gate): {}. Not a merge verdict: run the full gate.",
        if ok { "no finding" } else { "FINDINGS above, all of them" },
        t0.elapsed().as_secs_f64(),
        skipped.join(", ")
    );
    Ok(ok)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if let Some(code) = ctx::cli(&args) {
        return ExitCode::from(u8::try_from(code).unwrap_or(1));
    }
    if args.first().map(String::as_str) == Some("check") {
        return check(&args[1..]);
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
    if args.first().map(String::as_str) == Some("emu-run") {
        return emu::run_cmd(&args[1..]);
    }
    if args.first().map(String::as_str) == Some("emu-touched") {
        return match emu_touched_cmd(&args[1..]) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("gate emu-touched: {e}");
                ExitCode::FAILURE
            }
        };
    }
    if args.first().map(String::as_str) == Some("emu-list") {
        let root = match args.get(1..3) {
            Some([flag, dir]) if flag == "--root" => Ok(PathBuf::from(dir)),
            Some(_) => Err("gate emu-list: unknown argument".to_owned()),
            None => repo_root(),
        };
        return match root {
            Ok(r) => emu::list_cmd(&r),
            Err(e) => {
                eprintln!("{e}\n{USAGE}");
                ExitCode::from(2)
            }
        };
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

    /// #278-3: the hw tests run (as `--shard K/N` jobs, each shard once) when a file they exercise changed, and are one SKIP row otherwise.
    #[test]
    fn hw_tests_are_selected_by_the_changed_files() {
        let tree = Path::new("/nonexistent-tree");
        for f in ["tools/hw.py", "tools/hw_bridge.py", "tools/measure/hw_cmds_job.py", "tests/test_hw.py", "tests/hw_run_fixture.py", "tools/prof_run.py", "tools/pngio.py", "tools/crashlog.py", "tools/aa_eval/seam_eval.py", "tools/measure/trap163_job.py"] {
            let mut rows = Vec::new();
            let jobs = hw_test_jobs(tree, &[f.to_owned()], &mut rows);
            assert!(rows.is_empty(), "{f}");
            assert_eq!(jobs.len(), HW_SHARDS, "{f}");
            let want: Vec<String> = (0..HW_SHARDS).map(|k| format!("{k}/{HW_SHARDS}")).collect();
            let got: Vec<&str> = jobs.iter().map(|j| j.argv[3].as_str()).collect();
            assert_eq!(got, want.iter().map(String::as_str).collect::<Vec<_>>(), "every shard once");
            assert!(jobs.iter().all(|j| j.argv[..3] == ["python3", "tests/test_hw.py", "--shard"]), "{f}");
        }
        for f in ["tools/measure/psub_read.py", "tools/hw_notes.md", "tools/aa_eval/hw.py", "tests/test_aa_eval.py", "docs/hw.py", "src/hw.c"] {
            let mut rows = Vec::new();
            assert!(hw_test_jobs(tree, &[f.to_owned()], &mut rows).is_empty(), "{f}");
            assert!(rows.len() == 1 && rows[0].verdict == Verdict::Skip, "{f}");
        }
    }

    /// #278-4: `test_console_budget` is `HOST_SHARDS` jobs, each with its own `H720_SHARD=K/N`; other modules stay one job.
    #[test]
    fn console_budget_runs_as_parallel_shards() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
        let jobs = host_jobs(&root, "gate");
        let parts: Vec<&Job> = jobs.iter().filter(|j| j.name.starts_with("host test_console_budget")).collect();
        let &(_, count) = HOST_SHARDS.iter().find(|(m, _)| *m == "test_console_budget").expect("listed");
        assert_eq!(parts.len(), count);
        for (k, j) in parts.iter().enumerate() {
            assert!(j.env.contains(&("H720_SHARD".to_owned(), format!("{k}/{count}"))), "{}", j.name);
        }
        assert!(jobs.iter().filter(|j| j.name == "host test_re_tools").all(|j| !j.env.iter().any(|(k, _)| k == "H720_SHARD")));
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
        assert!(codemap_row(&o, 1.0, &d, "").note.contains("--fix-codemap --base origin/main"));
        assert!(codemap::shape::STALE_DIGEST.contains("--fix-codemap --base origin/main"), "the test panics carry the fix too");
        assert_eq!(stale_sizes_line(&codemap::check::Outcome { ok: true, ..Default::default() }), None);
        let _ = std::fs::remove_dir_all(d);
    }

    /// #74: a drift-only code map is regenerated in place but the run FAILs (the committed tree is what merges).
    #[test]
    fn regenerated_drift_fails_the_run() {
        let d = std::env::temp_dir().join(format!("gate-cm-row-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        let drift = codemap::check::Outcome { ok: true, lines: vec!["codemap OK: x".into()], regenerated: 3, ..Default::default() };
        let row = codemap_row(&drift, 1.0, &d, "");
        assert_eq!(row.verdict, Verdict::Fail);
        assert_eq!(row.note, "regenerated 3 derived file(s): commit docs/codemap and rerun");
        let clean = codemap::check::Outcome { ok: true, lines: vec!["codemap OK: x".into()], ..Default::default() };
        assert_eq!(codemap_row(&clean, 1.0, &d, "").verdict, Verdict::Pass);
        let dirty = codemap_row(&clean, 1.0, &d, " M docs/codemap/SYMBOLS.tsv");
        assert_eq!(dirty.verdict, Verdict::Fail, "a rerun on uncommitted regenerated files must not pass");
        assert!(dirty.note.contains("commit docs/codemap"), "{}", dirty.note);
        let o = Opts { base: "a".into(), head: "b".into(), jobs: 1, wall: 1, builds: false, fix_codemap: false, static_only: false };
        assert!(!report(&mut [row], &o, Instant::now(), Duration::ZERO, &d), "the gate exits non-zero");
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
