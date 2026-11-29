//! gate - the Halo720 merge gate (D-proc-78, D-proc-79): architecture compliance on the changed code, every check a
//! child process, all in parallel, one summary table, exit 1 on any FAIL, a hard 20 min wall limit.
//!
//! usage: cargo run --release -p gate -- [--base origin/main] [--head HEAD] [-j N] [--wall SECS] [--no-builds]
//!        gate check alloc|stack|hotpath|selfcheck [--root DIR] [--dump]
//!
//! See gate/README.md for the checks and when each runs.
#![forbid(unsafe_code)]

mod builds;
mod git;
mod runner;

use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use runner::{Job, Row, Verdict};

const USAGE: &str = "usage: gate [--base REF] [--head REF] [-j N] [--wall SECS] [--no-builds]\n       gate check alloc|stack|hotpath|selfcheck [--root DIR] [--dump]";
/// D-proc-78: 20 min hard wall limit.
const WALL_SECS: u64 = 20 * 60;

struct Opts {
    base: String,
    head: String,
    jobs: usize,
    wall: u64,
    builds: bool,
}

fn parse(args: &[String]) -> Result<Opts, String> {
    let mut o = Opts {
        base: "origin/main".into(),
        head: "HEAD".into(),
        jobs: std::thread::available_parallelism().map_or(4, std::num::NonZero::get),
        wall: WALL_SECS,
        builds: true,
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
            "-h" | "--help" => return Err(String::new()),
            _ => return Err(format!("unknown argument {a}")),
        }
    }
    if o.wall > WALL_SECS {
        return Err(format!("--wall above the {WALL_SECS} s limit (D-proc-78)"));
    }
    Ok(o)
}

fn repo_root() -> Result<PathBuf, String> {
    let cwd = std::env::current_dir().map_err(|e| e.to_string())?;
    git::git(&cwd, &["rev-parse", "--show-toplevel"]).map(PathBuf::from)
}

/// `gate check NAME`: one architecture check in this process.
fn check(args: &[String]) -> ExitCode {
    let Some(name) = args.first() else {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    };
    let mut root = None;
    let mut dump = false;
    let mut it = args[1..].iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--root" => root = it.next().map(PathBuf::from),
            "--dump" => dump = true,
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
    let report = match name.as_str() {
        "alloc" => archcheck::alloc::run(&root),
        "stack" => archcheck::stack::run(&root),
        "hotpath" => archcheck::hotpath::run(&root),
        "selfcheck" => archcheck::selfcheck::run(&root),
        _ => {
            eprintln!("gate check: unknown check {name}\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    print!("{}", report.text());
    if report.ok { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}

/// Rough seconds alone of each host test module (measured on the 6-core WSL), for longest-first ordering only.
fn host_est(stem: &str) -> u32 {
    match stem {
        "test_codemap" => 190,
        "test_shape" => 80,
        "test_generated_in_sync" => 70,
        "test_codemap_agents" => 50,
        "test_build_folders" => 18,
        "test_fragcheck" | "test_re_tools" | "test_ctx_tools" => 12,
        _ => 5,
    }
}

fn host_jobs(tree: &Path) -> Vec<Job> {
    let mut names: Vec<String> = std::fs::read_dir(tree.join("tests/host"))
        .map(|rd| rd.flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect())
        .unwrap_or_default();
    names.retain(|n| n.starts_with("test_") && Path::new(n).extension().is_some_and(|e| e == "py"));
    names.sort();
    names
        .iter()
        .map(|n| {
            let stem = n.trim_end_matches(".py");
            Job::new(format!("host {stem}"), &["python3", "-m", "unittest", "discover", "-s", "tests/host", "-p", n], tree, host_est(stem))
        })
        .collect()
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

/// The checks that run on the head tree, and SKIP rows for those the change does not need.
fn tree_jobs(tree: &Path, changed: &[String], rows: &mut Vec<Row>) -> Result<Vec<Job>, String> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let exe = exe.to_string_lossy();
    let tree_s = tree.to_string_lossy().into_owned();
    let mut jobs = Vec::new();
    for c in ["alloc", "stack", "hotpath", "selfcheck"] {
        jobs.push(Job::new(c, &[&exe, "check", c, "--root", &tree_s], tree, 1));
    }
    jobs.push(Job::new("codemap", &["python3", "tools/ctx/codemap.py", "--check"], tree, 45));
    jobs.extend(host_jobs(tree));
    let cargo = std::env::var("CARGO").unwrap_or_else(|_| "cargo".into());
    let manifest = tree.join("gate/Cargo.toml").to_string_lossy().into_owned();
    let target = |sub: &str| tree.join("gate/target").join(sub).to_string_lossy().into_owned();
    jobs.push(
        Job::new("gate tests", &[&cargo, "test", "--workspace", "--manifest-path", &manifest], tree, 40)
            .env("CARGO_TARGET_DIR", &target("selftest")),
    );
    if !changed.iter().any(|f| f.starts_with("gate/")) {
        rows.push(Row::new("gate clippy", Verdict::Skip, "nothing under gate/ changed"));
        return Ok(jobs);
    }
    let clippy =
        [&cargo, "clippy", "--workspace", "--all-targets", "--manifest-path", &manifest, "--", "-D", "warnings", "-F", "unsafe_code"];
    jobs.push(Job::new("gate clippy", &clippy, tree, 40).env("CARGO_TARGET_DIR", &target("clippy")));
    let deps = |f: &String| f.ends_with("Cargo.toml") || f.ends_with("Cargo.lock") || f.ends_with("deny.toml");
    if changed.iter().any(|f| f.starts_with("gate/") && deps(f)) {
        let deny = [&cargo, "deny", "--manifest-path", &manifest, "check", "bans", "licenses", "sources"];
        jobs.push(Job::new("gate deny", &deny, tree, 5));
    } else {
        rows.push(Row::new("gate deny", Verdict::Skip, "no gate dependency file changed"));
    }
    Ok(jobs)
}

/// Prints the table and the totals (also written to the log dir); true when nothing failed.
fn report(rows: &mut [Row], o: &Opts, t0: Instant, logdir: &Path) -> bool {
    rows.sort_by(|a, b| a.name.cmp(&b.name));
    let wall = t0.elapsed().as_secs_f64();
    let count = |v: Verdict| rows.iter().filter(|r| r.verdict == v).count();
    let (np, nf, ns) = (count(Verdict::Pass), count(Verdict::Fail), count(Verdict::Skip));
    let summary = format!("{np} PASS, {nf} FAIL, {ns} SKIP; wall {wall:.0} s (limit {} s, -j {})", o.wall, o.jobs);
    let table = runner::table(rows);
    println!("\n{table}{summary}\nlogs: {}", logdir.display());
    let _ = std::fs::write(logdir.join("summary.txt"), format!("{table}{summary}\n"));
    nf == 0
}

/// The wall limit as people say it: "20 min", "90 s".
fn wall_text(secs: u64) -> String {
    if secs >= 60 && secs.is_multiple_of(60) { format!("{} min", secs / 60) } else { format!("{secs} s") }
}

fn gate(o: &Opts) -> Result<bool, String> {
    let t0 = Instant::now();
    let deadline = t0 + Duration::from_secs(o.wall);
    let root = repo_root()?;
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

    let mut rows: Vec<Row> = Vec::new();
    let mut jobs = tree_jobs(&tree, &changed, &mut rows)?;

    // the build pipeline of either side counts as product (a change that also drops an import is still caught)
    let pipe_of = |rev: &str| archcheck::pipeline::files(&|p: &str| git::show(&root, rev, p));
    let (pb, ph) = (pipe_of(&mb), pipe_of(&head));
    let pipe = archcheck::pipeline::Pipeline {
        files: pb.files.into_iter().chain(ph.files).collect(),
        wide: pb.wide.into_iter().chain(ph.wide).collect::<std::collections::BTreeSet<_>>().into_iter().collect(),
        py_literals: pb.py_literals.into_iter().chain(ph.py_literals).collect(),
    };
    let pipeline = &pipe.files;
    println!("build pipeline (product): {}", pipeline.iter().cloned().collect::<Vec<_>>().join(", "));
    if !pipe.wide.is_empty() {
        println!("build pipeline fails closed, all of tools/ is product: {}", pipe.wide.join("; "));
    }
    if !pipe.py_literals.is_empty() {
        let lits: Vec<&str> = pipe.py_literals.iter().map(String::as_str).collect();
        println!("build pipeline .py path literals (a changed file ending in one is product): {}", lits.join(", "));
    }
    let product: Vec<&String> = changed.iter().filter(|f| pipe.covers(f) || git::is_product(f, pipeline)).collect();
    let mut sides = Vec::new();
    if !o.builds {
        rows.push(Row::new("builds", Verdict::Skip, format!("--no-builds ({} product file(s) changed)", product.len())));
    } else if product.is_empty() {
        rows.push(Row::new(
            "builds",
            Verdict::Skip,
            "no product code changed (tools/ outside the build pipeline, tests/, docs/, gate/, *.md, root dotfiles)",
        ));
    } else {
        println!("product code changed ({} file(s)): building release, telem, playtest+agent of base and head", product.len());
        for (label, sha, reuse) in [("base", mb.as_str(), None), ("head", head.as_str(), head_wt.as_deref())] {
            match builds::prepare(&root, &cache, label, sha, pipeline, reuse) {
                Ok(side) => {
                    jobs.extend(builds::jobs(&side));
                    sides.push(side);
                }
                Err(e) => rows.push(Row::new(format!("build {label}"), Verdict::Fail, e)),
            }
        }
    }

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
    Ok(report(&mut rows, o, t0, &logdir))
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("check") {
        return check(&args[1..]);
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
    match gate(&o) {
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

    #[test]
    fn options() {
        let a = |v: &[&str]| v.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>();
        let o = parse(&a(&["--base", "main~1", "--head", "main", "-j", "3", "--no-builds"])).unwrap();
        assert_eq!((o.base.as_str(), o.head.as_str(), o.jobs, o.builds, o.wall), ("main~1", "main", 3, false, WALL_SECS));
        assert!(parse(&a(&["--wall", "1201"])).is_err());
        assert!(parse(&a(&["--bogus"])).is_err());
        assert_eq!((wall_text(1200), wall_text(30), wall_text(90)), ("20 min".into(), "30 s".into(), "90 s".into()));
    }
}
