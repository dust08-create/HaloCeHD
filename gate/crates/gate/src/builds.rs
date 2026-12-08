//! Builds of base and head (release, telem, playtest+agent), each in its own worktree with that tree's own build (the
//! Rust `h720-build` of gate/crates/build since 048h, run through cargo), cached by commit plus a hash of the build
//! pipeline files and the stock base xbe; and the byte delta between them.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::fs;
use std::path::{Path, PathBuf};

use sha2::{Digest, Sha256};

use crate::git::{show, worktree_add, worktree_remove};
use crate::runner::{Job, Row, Verdict};

/// (flavour, tag, build flags). The same tag on both sides, so the tag bytes never differ; they are masked anyway.
pub const FLAVOURS: [(&str, &str, &[&str]); 3] =
    [("release", "gate-rel", &[]), ("telem", "gate-tel", &["--telem"]), ("ptagent", "gate-pta", &["--playtest", "--agent"])];

/// The playtest flavour the gate builds beside [`FLAVOURS`] (#324): the plain `--playtest` image, built as a test build
/// with `H720_RCTEST=`[`PLAYTEST_RCTEST`] (below) so `emu_ptcrash` finds `rc_test_frame`. It is not in `FLAVOURS`: that list is
/// the analysis links' (`dead.rs` pins it), and a playtest link adds nothing the ptagent one does not show.
pub const PLAYTEST: (&str, &str, &[&str]) = ("playtest", "gate-pt", &["--playtest"]);

/// The `H720_RCTEST` setting of the gate's playtest build (the stop `emu_ptcrash` drives, after 900 `rc_test_frame` calls
/// as the suite's default `RCTEST_FRAMES`). The gate's playtest image is therefore a test build, never a shipped one.
pub const PLAYTEST_RCTEST: &str = "stop:900";

/// Every flavour the gate builds and the emulator suites may name: [`FLAVOURS`] and [`PLAYTEST`].
pub const BUILT: [(&str, &str, &[&str]); 4] = [FLAVOURS[0], FLAVOURS[1], FLAVOURS[2], PLAYTEST];

/// The environment a flavour's build sets: `H720_RCTEST` for every flavour (the playtest test build's value, else empty, which
/// `flavour.rs` reads as off), so an ambient setting never reaches the release build or the cache.
#[must_use]
pub fn flavour_env(flavour: &str) -> Vec<(String, String)> {
    let v = if flavour == PLAYTEST.0 { PLAYTEST_RCTEST } else { "" };
    vec![("H720_RCTEST".to_owned(), v.to_owned())]
}

/// The five flavours the code map measures (docs/codemap/sizes.tsv): (tag suffix, build flags). The `pta` suffix is
/// the one the build reserves for `--playtest --agent`.
pub const MEASURED: [(&str, &[&str]); 5] =
    [("r", &[]), ("p", &["--playtest"]), ("", &["--telem"]), ("s", &["--telem", "--study"]), ("pta", &["--playtest", "--agent"])];

/// Where a tree's Rust build lives (048h); a tree without it predates the port.
pub const BUILD_CRATE: &str = "gate/crates/build/Cargo.toml";

/// The argv (and environment) of one `--force` build of `tag` in the worktree `wt`: its own Rust build, `cargo run -q
/// --release -p build --bin h720-build -- --root WT TAG FLAGS --force` with the worktree's own target dir (never a
/// shared one: two trees' binaries would race for one path); a tree from before 048h (a merge base without the crate)
/// runs its own `python3 tools/build.py`.
#[must_use]
pub fn build_argv(wt: &Path, tag: &str, flags: &[&str]) -> (Vec<String>, Vec<(String, String)>) {
    let s = |p: &Path| p.to_string_lossy().replace('\\', "/");
    let (mut argv, env) = if wt.join(BUILD_CRATE).is_file() {
        let cargo = std::env::var("CARGO").unwrap_or_else(|_| "cargo".into());
        let manifest = s(&wt.join("gate/Cargo.toml"));
        let argv = [cargo.as_str(), "run", "-q", "--release", "--manifest-path", &manifest, "-p", "build", "--bin", "h720-build", "--"]
            .iter()
            .map(|a| (*a).to_owned())
            .chain(["--root".to_owned(), s(wt)])
            .collect();
        (argv, vec![("CARGO_TARGET_DIR".to_owned(), s(&wt.join("gate/target")))])
    } else {
        (vec![crate::sys::python(), "tools/build.py".to_owned()], vec![])
    };
    argv.push(tag.to_owned());
    argv.extend(flags.iter().map(|f| (*f).to_owned()));
    argv.push("--force".to_owned());
    (argv, env)
}

/// Where a tree's analysis link lists land: `<tree>/builds/analysis/<flavour>.gc.txt` (#116, #56 S4).
pub const ANALYSIS_DIR: &str = "builds/analysis";

/// The argv (and environment) of one analysis link of `flavour`'s build flags in `wt`: `h720-build --gc-analysis OUT
/// FLAGS` through the tree's own build crate, in the same target dir the builds use (cargo's lock serialises the compile).
#[must_use]
pub fn analysis_argv(wt: &Path, flavour: &str, flags: &[&str]) -> (Vec<String>, Vec<(String, String)>) {
    let (mut argv, env) = build_argv(wt, "", &[]);
    argv.truncate(argv.len() - 2); // the empty tag and `--force`
    argv.extend(["--gc-analysis".to_owned(), wt.join(ANALYSIS_DIR).join(format!("{flavour}.gc.txt")).to_string_lossy().replace('\\', "/")]);
    argv.extend(flags.iter().map(|f| (*f).to_owned()));
    (argv, env)
}

/// The argv (and environment) of one cave fit of `flavour` in `wt` (#372): `h720-build --cave-fit TAG FLAGS`, TAG the
/// flavour's own gate tag (its length is part of the cave), through the tree's own build crate.
#[must_use]
pub fn fit_argv(wt: &Path, tag: &str, flags: &[&str]) -> (Vec<String>, Vec<(String, String)>) {
    let (mut argv, env) = build_argv(wt, "", &[]);
    argv.truncate(argv.len() - 2); // the empty tag and `--force`
    argv.extend(["--cave-fit".to_owned(), tag.to_owned()]);
    argv.extend(flags.iter().map(|f| (*f).to_owned()));
    (argv, env)
}

/// The cave rows of `gate --static` (#372): one `cave <flavour>` job per flavour the gate builds ([`BUILT`], playtest with its test-build env; study is not built by the gate) (the C module's link and nasm, no image,
/// no emulator) that shows `cave <flavour>: size .., used .., free N B` and FAILs on negative free bytes. A tree
/// without the Rust build crate has none.
#[must_use]
pub fn cave_jobs(tree: &Path) -> Vec<Job> {
    if !tree.join(BUILD_CRATE).is_file() {
        return vec![];
    }
    BUILT
        .iter()
        .map(|(f, tag, flags)| {
            let (argv, mut env) = fit_argv(tree, tag, flags);
            env.extend(flavour_env(f)); // H720_RCTEST as in the real build (the playtest test build)
            let refs: Vec<&str> = argv.iter().map(String::as_str).collect();
            env.iter().fold(Job::new(format!("cave {f}"), &refs, tree, 20), |j, (k, v)| j.env(k, v)).show()
        })
        .collect()
}

/// The analysis rows of a gate run (#116): one `analysis <flavour>` job per flavour in `tree` when product code changed
/// (the list is the discarded symbols of an `--gc-sections` link, never shipped); otherwise one SKIP row per flavour
/// saying why. A tree without the Rust build crate cannot run it. The jobs carry the smallest estimate, so no job waits
/// for them and they start after every job that does.
#[must_use]
pub fn analysis(tree: &Path, run: Option<&str>) -> (Vec<Job>, Vec<Row>) {
    // #120: a list of an earlier run never outlives this decision, so the `dead` check reads this run's or none
    for (f, ..) in FLAVOURS {
        for ext in ["gc.txt", "defs.txt", "fnhash.txt"] {
            let _ = fs::remove_file(tree.join(ANALYSIS_DIR).join(format!("{f}.{ext}")));
        }
    }
    let why = match run {
        Some(w) => Some(w.to_owned()),
        None if !tree.join(BUILD_CRATE).is_file() => Some("this tree has no build crate".to_owned()),
        None => None,
    };
    if let Some(w) = why {
        return (vec![], FLAVOURS.iter().map(|(f, ..)| Row::new(format!("analysis {f}"), Verdict::Skip, w.clone())).collect());
    }
    // #126: one after the other (each needs the previous), so the analysis links hold one slot, not three, beside `gate tests`
    let mut prev: Option<String> = None;
    let jobs = FLAVOURS
        .iter()
        .map(|(f, _, flags)| {
            let (argv, env) = analysis_argv(tree, f, flags);
            let refs: Vec<&str> = argv.iter().map(String::as_str).collect();
            let mut job = env.iter().fold(Job::new(format!("analysis {f}"), &refs, tree, 1), |j, (k, v)| j.env(k, v));
            if let Some(p) = prev.replace(job.name.clone()) {
                job = job.needs(&p);
            }
            job
        })
        .collect();
    (jobs, vec![])
}

fn build_job(name: String, wt: &Path, tag: &str, flags: &[&str]) -> Job {
    build_job_env(name, wt, tag, flags, &[])
}

fn build_job_env(name: String, wt: &Path, tag: &str, flags: &[&str], extra: &[(String, String)]) -> Job {
    let (argv, mut env) = build_argv(wt, tag, flags);
    env.extend(extra.iter().cloned());
    let refs: Vec<&str> = argv.iter().map(String::as_str).collect();
    env.iter().fold(Job::new(name, &refs, wt, 25), |j, (k, v)| j.env(k, v))
}

/// The build jobs of `gate --fix-codemap`: builds/TAG{r,p,,s,pta} in the worktree `wt`.
#[must_use]
pub fn measured_jobs(wt: &Path, tag: &str) -> Vec<Job> {
    MEASURED
        .iter()
        .map(|(suffix, flags)| {
            let t = format!("{tag}{suffix}");
            build_job(format!("build {t}"), wt, &t, flags)
        })
        .collect()
}

pub const STOCK: &str = "base/defaultHaloCE.xbe";

/// One side (base or head) of the comparison.
#[derive(Debug)]
pub struct Side {
    pub label: &'static str,
    pub sha: String,
    /// cache/<sha>: <flavour>.xbe
    pub out: PathBuf,
    /// the worktree the builds run in; None when every flavour is cached
    pub wt: Option<PathBuf>,
    /// whether `wt` was made here (and is removed afterwards)
    pub owned: bool,
}

fn xbe(out: &Path, flavour: &str) -> PathBuf {
    out.join(format!("{flavour}.xbe"))
}

/// What one build leaves and the cache keeps: the image, and the map, symbols and build record the emulator suites
/// read beside it (a suite opens `<map stem>.syms`, `<map stem>.nm` and `<xbe stem>.json`; `.nm` holds the addresses of
/// the static functions and data a suite calls or reads, #250).
const OUTPUTS: [&str; 5] = ["xbe", "map", "syms", "nm", "json"];

/// The tag a flavour is built with.
#[must_use]
pub fn tag(flavour: &str) -> Option<&'static str> {
    BUILT.iter().find(|(f, ..)| *f == flavour).map(|(_, t, _)| *t)
}

/// Where a side's `flavour` build is for the emulator suites: (xbe, map, the build job to wait for). A side being
/// built points into its worktree (the job writes there); a cached side points into the cache.
#[must_use]
pub fn image(side: &Side, flavour: &str) -> Option<(PathBuf, PathBuf, Option<String>)> {
    let t = tag(flavour)?;
    Some(match &side.wt {
        Some(wt) => {
            let b = wt.join("builds");
            (b.join(format!("{t}.xbe")), b.join(format!("{t}.map")), Some(format!("build {} {flavour}", side.label)))
        }
        None => (xbe(&side.out, flavour), side.out.join(format!("{flavour}.map")), None),
    })
}

/// The cache key of one side: sha256 over the commit, the toolchain identity ([`toolchain_id`]), each build pipeline file at
/// that commit (path and bytes) and the stock base xbe, so a different stock image or pipeline never reuses a build.
#[must_use]
pub fn cache_key(commit: &str, pipeline: &[(String, Option<String>)], stock: &[u8], toolchain: &str) -> String {
    let mut h = Sha256::new();
    h.update(commit.as_bytes());
    // #458: the compiler, linker and assembler (the toolchain folder is untracked), so a new gcc never reuses an older image
    h.update(toolchain.as_bytes());
    for (path, text) in pipeline {
        h.update([0u8]);
        h.update(path.as_bytes());
        h.update([0u8]);
        h.update(text.as_deref().unwrap_or("\u{0}absent").as_bytes());
    }
    h.update([1u8]);
    h.update(stock);
    // #324: the flavours, their flags and environment (a changed H720_RCTEST setting never reuses an older playtest image)
    for (f, tag, flags) in BUILT {
        h.update([2u8]);
        h.update(format!("{f} {tag} {flags:?} {:?}", flavour_env(f)).as_bytes());
    }
    h.finalize().iter().take(8).fold(String::new(), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

/// The build crate's own tool lookup (`build::proc::tool`), included as a file: one lookup, so the cache key names the
/// compiler the build runs, without a new crate dependency (which would run the `gate deny` row).
#[path = "../../build/src/toolpath.rs"]
mod toolpath;

/// The first `--version` line of the compiler, linker and assembler the builds run (`absent` for one that does not start).
#[must_use]
pub fn toolchain_id() -> &'static str {
    static ID: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    ID.get_or_init(|| {
        ["cc", "ld", "nasm"]
            .iter()
            .map(|k| {
                let tool = toolpath::tool(k);
                let line = std::process::Command::new(&tool)
                    .arg("--version")
                    .output()
                    .ok()
                    .and_then(|o| String::from_utf8_lossy(&o.stdout).lines().next().map(str::to_owned));
                format!("{k}={}", line.unwrap_or_else(|| "absent".to_owned()))
            })
            .collect::<Vec<_>>()
            .join(";")
    })
}

/// The cache directory of `sha` (`<cache>/<sha12>-<key>`, [`cache_key`]) and whether all five flavours with every output are in it.
/// The one shared main-build cache (#458): the gate and `gate main-builds` read and write nothing else.
///
/// # Errors
/// The stock base file is missing.
pub fn out_dir(repo: &Path, cache: &Path, sha: &str, pipeline: &BTreeSet<String>) -> Result<(PathBuf, bool), String> {
    let stock =
        fs::read(repo.join(STOCK)).map_err(|e| format!("{}: {e} (the stock xbe every build patches)", repo.join(STOCK).display()))?;
    let files: Vec<(String, Option<String>)> = pipeline.iter().map(|p| (p.clone(), show(repo, sha, p))).collect();
    let out = cache.join(format!("{}-{}", &sha[..12.min(sha.len())], cache_key(sha, &files, &stock, toolchain_id())));
    let cached = complete(&out);
    Ok((out, cached))
}

/// How many builds of each side kind the cache keeps (#458: the last 3 shas of main).
pub const KEEP: usize = 3;

/// A cache directory used more recently than this is never pruned (a run in progress may be building on it).
pub const MIN_AGE: std::time::Duration = std::time::Duration::from_secs(15 * 60);

/// The side marker file in a cache directory: its text is the side label (`base` is main), its mtime the last use.
const SIDE_FILE: &str = ".side";

/// Removes the oldest cache directories beyond `keep` per side kind (never `current`, never one used in the last `min_age`).
/// Call it only under the gate lock ([`collect`] runs under it; [`touch`] is the lock-free cache hit). A directory is `<12 hex>-<16 hex>`
/// with a [`SIDE_FILE`]; anything else in the cache (`wt/`, the lock) is left alone. Returns the removed names.
pub fn prune(cache: &Path, current: &Path, keep: usize, min_age: std::time::Duration) -> Vec<String> {
    let mut kinds: BTreeMap<String, Vec<(std::time::SystemTime, PathBuf)>> = BTreeMap::new();
    for e in fs::read_dir(cache).into_iter().flatten().flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        let hex = |s: &str| s.bytes().all(|b| b.is_ascii_hexdigit());
        let ok = name.split_once('-').is_some_and(|(a, b)| a.len() == 12 && b.len() == 16 && hex(a) && hex(b));
        let marker = e.path().join(SIDE_FILE);
        let (Some(kind), true) = (fs::read_to_string(&marker).ok(), ok) else { continue };
        let when = fs::metadata(&marker).and_then(|m| m.modified()).unwrap_or(std::time::UNIX_EPOCH);
        kinds.entry(kind.trim().to_owned()).or_default().push((when, e.path()));
    }
    let mut gone = Vec::new();
    for mut v in kinds.into_values() {
        v.sort_by_key(|a| std::cmp::Reverse(a.0));
        for (_, p) in v.into_iter().skip(keep) {
            // a directory used in the last `min_age` may be the base of a run in progress: never removed (#458 round 2)
            let fresh = fs::metadata(p.join(SIDE_FILE)).and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).is_none_or(|a| a < min_age);
            if p != current && !fresh && fs::remove_dir_all(&p).is_ok() {
                gone.push(p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default());
            }
        }
    }
    gone
}

/// Prepares one side: nothing when cached, else a worktree with the stock base file (or `reuse`, a worktree of the
/// same commit made by the caller).
///
/// # Errors
/// The worktree cannot be made or the stock base file is missing.
pub fn prepare(
    repo: &Path,
    cache: &Path,
    label: &'static str,
    sha: &str,
    pipeline: &BTreeSet<String>,
    reuse: Option<&Path>,
) -> Result<Side, String> {
    let (out, cached) = out_dir(repo, cache, sha, pipeline)?;
    if cached {
        return Ok(Side { label, sha: sha.to_owned(), out, wt: None, owned: false });
    }
    let (wt, owned) = if let Some(r) = reuse {
        (r.to_path_buf(), false)
    } else {
        let wt = cache.join("wt").join(format!("{}-{}", &sha[..12.min(sha.len())], std::process::id()));
        fs::create_dir_all(cache.join("wt")).map_err(|e| e.to_string())?;
        worktree_add(repo, &wt, sha)?;
        (wt, true)
    };
    copy_stock(repo, &wt)?;
    Ok(Side { label, sha: sha.to_owned(), out, wt: Some(wt), owned })
}

/// Copies the git-ignored stock base/defaultHaloCE.xbe of `repo` into the worktree `wt` (builds and host tests need
/// it; a copy, never a link: build.py refuses a dirty tree).
///
/// # Errors
/// The stock file is missing or cannot be copied.
pub fn copy_stock(repo: &Path, wt: &Path) -> Result<(), String> {
    let stock = repo.join(STOCK);
    if wt.join(STOCK).is_file() {
        return Ok(());
    }
    if !stock.is_file() {
        return Err(format!("{} missing", stock.display()));
    }
    fs::create_dir_all(wt.join("base")).map_err(|e| e.to_string())?;
    fs::copy(&stock, wt.join(STOCK)).map(|_| ()).map_err(|e| format!("copy {STOCK}: {e}"))
}

/// The build jobs of one side (none when cached).
#[must_use]
pub fn jobs(side: &Side) -> Vec<Job> {
    let Some(wt) = &side.wt else { return vec![] };
    BUILT.iter().map(|(f, tag, flags)| build_job_env(format!("build {} {f}", side.label), wt, tag, flags, &flavour_env(f))).collect()
}

/// After the jobs: copies each passed build into the cache, removes an owned worktree; one row per cached side.
pub fn collect(repo: &Path, side: &Side, rows: &[Row]) -> Option<Row> {
    let Some(wt) = &side.wt else {
        stamp(side);
        return Some(Row::new(format!("build {}", side.label), Verdict::Skip, format!("cached ({})", &side.sha[..12])));
    };
    let _ = fs::create_dir_all(&side.out);
    for (f, tag, _) in BUILT {
        let passed = rows.iter().any(|r| r.name == format!("build {} {f}", side.label) && r.verdict == Verdict::Pass);
        if !passed {
            continue;
        }
        // the image last, so a complete xbe never sits beside a missing map (prepare checks all four anyway)
        for x in OUTPUTS.iter().rev() {
            let built = wt.join("builds").join(format!("{tag}.{x}"));
            let tmp = side.out.join(format!("{f}.{x}.{}.part", std::process::id()));
            if built.is_file() && fs::copy(&built, &tmp).is_ok() {
                let _ = fs::rename(&tmp, side.out.join(format!("{f}.{x}")));
            }
        }
    }
    if side.owned {
        worktree_remove(repo, wt);
    }
    if complete(&side.out) {
        stamp(side);
    }
    None
}

/// Whether `out` holds every output of every flavour.
fn complete(out: &Path) -> bool {
    BUILT.iter().all(|(f, ..)| OUTPUTS.iter().all(|x| fs::metadata(out.join(format!("{f}.{x}"))).is_ok_and(|m| m.is_file() && m.len() > 0)))
}

/// Marks `side.out` as used now without pruning (a cache hit outside the gate lock).
pub fn touch(side: &Side) {
    let _ = fs::write(side.out.join(SIDE_FILE), side.label);
}

/// Marks `side.out` as used now (its kind and mtime) and prunes the cache to [`KEEP`] per kind.
fn stamp(side: &Side) {
    let _ = fs::write(side.out.join(SIDE_FILE), side.label);
    if let Some(cache) = side.out.parent() {
        prune(cache, &side.out, KEEP, MIN_AGE);
    }
}

/// A copy of `img` with every occurrence of each tag zeroed (the build tag is not product content).
#[must_use]
pub fn mask(img: &[u8], tags: &[&[u8]]) -> Vec<u8> {
    let mut v = img.to_vec();
    for tag in tags.iter().filter(|t| !t.is_empty()) {
        let mut i = 0;
        while i + tag.len() <= v.len() {
            if &v[i..i + tag.len()] == *tag {
                v[i..i + tag.len()].fill(0);
                i += tag.len();
            } else {
                i += 1;
            }
        }
    }
    v
}

/// Bytes that differ between two images: positions past the shorter one count, and every occurrence of `tag` is
/// masked in both images (a difference confined to the build tag is no change).
#[must_use]
pub fn differing(old: &[u8], new: &[u8], tags: &[&[u8]]) -> usize {
    let (old, new) = (mask(old, tags), mask(new, tags));
    let common = old.iter().zip(&new).filter(|(x, y)| x != y).count();
    common + old.len().abs_diff(new.len())
}

/// One row per flavour: sizes, delta and differing bytes.
#[must_use]
pub fn compare(base: &Side, head: &Side) -> Vec<Row> {
    BUILT
        .iter()
        .map(|(f, tag, _)| {
            let name = format!("bytes {f}");
            match (fs::read(xbe(&base.out, f)), fs::read(xbe(&head.out, f))) {
                (Ok(a), Ok(b)) => {
                    let d = differing(&a, &b, &[tag.as_bytes()]);
                    let delta = i128::try_from(b.len()).unwrap_or(0) - i128::try_from(a.len()).unwrap_or(0);
                    let note = format!(
                        "base {} B, head {} B ({delta:+} B), {d} byte(s) differ{}",
                        a.len(),
                        b.len(),
                        if d == 0 { " (no change)" } else { "" }
                    );
                    Row::new(name, Verdict::Pass, note)
                }
                (a, _) => {
                    let which = if a.is_err() { base.label } else { head.label };
                    Row::new(name, Verdict::Fail, format!("no {which} build to compare"))
                }
            }
        })
        .collect()
}

/// The release sizes of one build (#545): the C module and the asm part from the build record, the image from the xbe.
#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub struct RelSize {
    pub c: i64,
    pub asm: i64,
    pub image: i64,
}

/// The integer after `"key":` in the build record (`<flavour>.json`, written by `h720-build`).
fn json_int(json: &str, key: &str) -> Option<i64> {
    let at = json.find(&format!("\"{key}\":"))? + key.len() + 3;
    let rest = json[at..].trim_start();
    let end = rest.find(|c: char| !(c.is_ascii_digit() || c == '-')).unwrap_or(rest.len());
    rest[..end].parse().ok()
}

/// The release sizes of the side's cached build, or why there is none.
fn rel_size(side: &Side) -> Result<RelSize, String> {
    let f = FLAVOURS[0].0;
    let json = fs::read_to_string(side.out.join(format!("{f}.json"))).map_err(|_| format!("no {} release build", side.label))?;
    let image = fs::metadata(xbe(&side.out, f)).map_err(|_| format!("no {} release build", side.label))?.len();
    let get = |k: &str| json_int(&json, k).ok_or_else(|| format!("{} build record lacks {k}", side.label));
    Ok(RelSize { c: get("occ_size")?, asm: get("asm_used")?, image: i64::try_from(image).unwrap_or(i64::MAX) })
}

/// The one printed line of the release byte delta, head vs base (#545). Reports only; never a verdict.
#[must_use]
pub fn delta_line(base: &Result<RelSize, String>, head: &Result<RelSize, String>) -> String {
    match (base, head) {
        (Ok(b), Ok(h)) => format!(
            "release delta: C module 0x{:x} -> 0x{:x} ({:+} B); asm part 0x{:x} -> 0x{:x} ({:+} B); image {} -> {} B ({:+} B)",
            b.c,
            h.c,
            h.c - b.c,
            b.asm,
            h.asm,
            h.asm - b.asm,
            b.image,
            h.image,
            h.image - b.image
        ),
        (Err(e), _) | (_, Err(e)) => format!("release delta: n/a ({e})"),
    }
}

/// The delta line of a run: `sides` is the [`Side`]s the run built or cached (empty without builds).
#[must_use]
pub fn release_delta(sides: &[Side], why_none: &str) -> String {
    match sides {
        [b, h] => delta_line(&rel_size(b), &rel_size(h)),
        _ => format!("release delta: n/a ({why_none})"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delta_line_format_and_na() {
        let b = RelSize { c: 0x5d0a0, asm: 0xfdfc, image: 2_990_080 };
        let h = RelSize { c: 0x5d220, asm: 0xfdfc, image: 2_990_080 };
        assert_eq!(
            delta_line(&Ok(b), &Ok(h)),
            "release delta: C module 0x5d0a0 -> 0x5d220 (+384 B); asm part 0xfdfc -> 0xfdfc (+0 B); image 2990080 -> 2990080 B (+0 B)"
        );
        assert!(delta_line(&Ok(h), &Ok(b)).contains("(-384 B)"));
        assert_eq!(delta_line(&Ok(b), &Err("no head release build".into())), "release delta: n/a (no head release build)");
        assert_eq!(delta_line(&Err("no base release build".into()), &Ok(h)), "release delta: n/a (no base release build)");
        assert_eq!(release_delta(&[], "--no-builds"), "release delta: n/a (--no-builds)");
    }

    #[test]
    fn json_int_reads_the_record() {
        let j = "{\n  \"asm_used\": 64988,\n  \"occ_size\": 381088,\n  \"image_end\": -1\n}";
        assert_eq!(json_int(j, "asm_used"), Some(64988));
        assert_eq!(json_int(j, "occ_size"), Some(381_088));
        assert_eq!(json_int(j, "image_end"), Some(-1));
        assert_eq!(json_int(j, "nope"), None);
    }

    #[test]
    fn rel_size_reads_a_cache_dir_and_reports_a_missing_build() {
        let d = std::env::temp_dir().join(format!("h720-545-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        let side = Side { label: "head", sha: String::new(), out: d.clone(), wt: None, owned: false };
        assert_eq!(rel_size(&side), Err("no head release build".to_owned()));
        fs::write(d.join("release.json"), "{\n  \"asm_used\": 10,\n  \"occ_size\": 20\n}").unwrap();
        fs::write(d.join("release.xbe"), [0u8; 7]).unwrap();
        assert_eq!(rel_size(&side), Ok(RelSize { c: 20, asm: 10, image: 7 }));
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn cache_key_covers_pipeline_and_stock() {
        let pipe = vec![("tools/build.py".to_string(), Some("a".to_string()))];
        let k = cache_key("c0ffee", &pipe, b"stock", "gcc 13");
        assert_eq!(k.len(), 16);
        assert_eq!(k, cache_key("c0ffee", &pipe, b"stock", "gcc 13"));
        assert_ne!(k, cache_key("c0ffee", &pipe, b"stock", "gcc 14"), "a new compiler is a new key");
        assert_ne!(k, cache_key("c0ffee", &pipe, b"stock2", "gcc 13"));
        assert_ne!(k, cache_key("c0ffee", &[("tools/build.py".to_string(), Some("b".to_string()))], b"stock", "gcc 13"));
        assert_ne!(k, cache_key("c0ffef", &pipe, b"stock", "gcc 13"));
    }

    #[test]
    fn the_playtest_build_is_a_test_build_beside_the_analysed_flavours() {
        // #324: the analysis list (dead.rs pins it) stays three; the built list adds the playtest image, with its H720_RCTEST
        assert_eq!(BUILT.map(|(f, ..)| f), ["release", "telem", "ptagent", "playtest"]);
        assert_eq!(tag("playtest"), Some("gate-pt"));
        assert_eq!(flavour_env("playtest"), [("H720_RCTEST".to_owned(), PLAYTEST_RCTEST.to_owned())]);
        assert!(["release", "telem", "ptagent"].iter().all(|f| flavour_env(f) == [("H720_RCTEST".to_owned(), String::new())]));
        let t = std::env::temp_dir().join(format!("gate-playtest-job-{}", std::process::id()));
        let j = build_job_env("build head playtest".into(), &t, PLAYTEST.1, PLAYTEST.2, &flavour_env("playtest"));
        assert!(j.argv.windows(2).any(|w| w == ["gate-pt", "--playtest"]), "{:?}", j.argv);
        assert!(j.env.iter().any(|(k, v)| k == "H720_RCTEST" && v == "stop:900"), "{:?}", j.env);
    }

    #[test]
    fn a_tree_builds_with_its_own_build() {
        let t = std::env::temp_dir().join(format!("gate-build-argv-{}", std::process::id()));
        let _ = fs::remove_dir_all(&t);
        fs::create_dir_all(t.join("gate/crates/build")).unwrap();
        let (old, env) = build_argv(&t, "gate-rel", &["--telem"]);
        assert_eq!(old, [crate::sys::python().as_str(), "tools/build.py", "gate-rel", "--telem", "--force"]);
        assert_eq!(env.len(), 0, "{env:?}");
        fs::write(t.join(BUILD_CRATE), "").unwrap();
        let (new, env) = build_argv(&t, "gate-pta", &["--playtest", "--agent"]);
        let ts = t.to_string_lossy().replace('\\', "/");
        assert!(!new.iter().any(|a| a.contains("python")), "{new:?}");
        assert_eq!(
            new[1..11],
            ["run", "-q", "--release", "--manifest-path", &format!("{ts}/gate/Cargo.toml"), "-p", "build", "--bin", "h720-build", "--"]
        );
        assert_eq!(new[11..], ["--root", &*ts, "gate-pta", "--playtest", "--agent", "--force"]);
        assert_eq!(env, [("CARGO_TARGET_DIR".to_owned(), format!("{ts}/gate/target"))]);
        let _ = fs::remove_dir_all(&t);
    }

    /// #372: one `cave <flavour>` job per flavour with the flavour's own gate tag, none for a tree without the build crate.
    #[test]
    fn cave_jobs_carry_each_flavours_tag_and_flags() {
        let t = std::env::temp_dir().join(format!("gate-cave-jobs-{}", std::process::id()));
        let _ = fs::remove_dir_all(&t);
        fs::create_dir_all(t.join("gate/crates/build")).unwrap();
        assert!(cave_jobs(&t).is_empty());
        fs::write(t.join(BUILD_CRATE), "").unwrap();
        let jobs = cave_jobs(&t);
        let names: Vec<&str> = jobs.iter().map(|j| j.name.as_str()).collect();
        assert_eq!(names, ["cave release", "cave telem", "cave ptagent", "cave playtest"]);
        let tail = |j: &Job| j.argv[j.argv.iter().position(|a| a == "--cave-fit").unwrap()..].to_vec();
        assert_eq!(tail(&jobs[0]), ["--cave-fit", "gate-rel"]);
        assert_eq!(tail(&jobs[2]), ["--cave-fit", "gate-pta", "--playtest", "--agent"]);
        assert_eq!(tail(&jobs[3]), ["--cave-fit", "gate-pt", "--playtest"]);
        assert!(jobs[3].env.iter().any(|(k, v)| k == "H720_RCTEST" && v == PLAYTEST_RCTEST), "{:?}", jobs[3].env);
        assert!(jobs[0].env.iter().any(|(k, v)| k == "H720_RCTEST" && v.is_empty()));
        let _ = fs::remove_dir_all(&t);
    }

    #[test]
    fn analysis_rows_and_argv() {
        let t = std::env::temp_dir().join(format!("gate-analysis-rows-{}", std::process::id()));
        let _ = fs::remove_dir_all(&t);
        fs::create_dir_all(t.join("gate/crates/build")).unwrap();
        // the `dead` check reads these names (#120)
        assert_eq!(checks::integ::dead::ANALYSIS_DIR, ANALYSIS_DIR);
        assert_eq!(checks::integ::dead::FLAVOURS, FLAVOURS.map(|(f, ..)| f));
        // an old list is deleted whatever the run decides
        fs::create_dir_all(t.join(ANALYSIS_DIR)).unwrap();
        fs::write(t.join(ANALYSIS_DIR).join("telem.gc.txt"), "old\n").unwrap();
        // no product change: one SKIP row per flavour, no job
        let (jobs, rows) = analysis(&t, Some("no product code changed"));
        assert!(!t.join(ANALYSIS_DIR).join("telem.gc.txt").exists(), "stale list must go");
        assert!(jobs.is_empty());
        let names: Vec<&str> = rows.iter().map(|r| r.name.as_str()).collect();
        assert_eq!(names, ["analysis release", "analysis telem", "analysis ptagent"]);
        assert!(rows.iter().all(|r| r.verdict == Verdict::Skip));
        // a tree without the build crate cannot run it
        let (jobs, rows) = analysis(&t, None);
        assert!(jobs.is_empty() && rows.len() == 3 && rows[0].note.contains("no build crate"));
        fs::write(t.join(BUILD_CRATE), "").unwrap();
        let (jobs, rows) = analysis(&t, None);
        assert!(rows.is_empty());
        assert_eq!(
            jobs.iter().map(|j| (j.name.as_str(), j.est, j.needs.as_slice())).collect::<Vec<_>>(),
            [
                ("analysis release", 1, &[][..]),
                ("analysis telem", 1, &["analysis release".to_owned()][..]),
                ("analysis ptagent", 1, &["analysis telem".to_owned()][..])
            ],
            "#126: the analysis links run one at a time"
        );
        let ts = t.to_string_lossy().replace('\\', "/");
        let pta = &jobs[2].argv;
        assert_eq!(pta[11..], ["--root", ts.as_str(), "--gc-analysis", &format!("{ts}/builds/analysis/ptagent.gc.txt"), "--playtest", "--agent"]);
        assert!(!pta.iter().any(|a| a == "--force" || a == "gate-pta"), "{pta:?}");
        assert_eq!(jobs[2].env, [("CARGO_TARGET_DIR".to_owned(), format!("{ts}/gate/target"))]);
        let _ = fs::remove_dir_all(&t);
    }

    /// #458: the one shared main-build cache keeps the last [`KEEP`] builds per side kind, never the one in use, and leaves
    /// anything else in the cache (wt/, the lock) alone.
    #[test]
    fn prune_keeps_the_last_three_per_kind() {
        let c = std::env::temp_dir().join(format!("gate-prune-{}", std::process::id()));
        let _ = fs::remove_dir_all(&c);
        let dir = |n: u32, kind: &str| {
            let d = c.join(format!("{n:012x}-{n:016x}"));
            fs::create_dir_all(&d).unwrap();
            fs::write(d.join(SIDE_FILE), kind).unwrap();
            std::thread::sleep(std::time::Duration::from_millis(30));
            d
        };
        let bases: Vec<PathBuf> = (1..=5).map(|n| dir(n, "base")).collect();
        let head = dir(9, "head");
        fs::create_dir_all(c.join("wt/keep")).unwrap();
        fs::write(c.join("gate.lock"), "").unwrap();
        let gone = prune(&c, &bases[4], KEEP, std::time::Duration::ZERO);
        assert_eq!(gone.len(), 2, "{gone:?}");
        assert!(!bases[0].exists() && !bases[1].exists() && bases[2].exists() && bases[3].exists() && bases[4].exists());
        assert!(head.exists() && c.join("wt/keep").exists() && c.join("gate.lock").exists());
        // the directory in use survives even when it is the oldest
        let old = dir(0xa, "base");
        fs::write(old.join(SIDE_FILE), "base").unwrap();
        let _ = prune(&c, &bases[2], 1, std::time::Duration::ZERO);
        assert!(bases[2].exists(), "the current directory is never removed");
        let _ = fs::remove_dir_all(c);
    }

    /// #458: a complete cache directory is "cached" and a second `prepare` makes no worktree and no jobs; the cache hit also
    /// stamps it (kind and last use) so [`prune`] counts it.
    #[test]
    fn a_complete_cache_directory_is_reused() {
        let t = std::env::temp_dir().join(format!("gate-reuse-{}", std::process::id()));
        let _ = fs::remove_dir_all(&t);
        let g = |args: &[&str]| {
            let o = std::process::Command::new("git")
                .arg("-C")
                .arg(&t)
                .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
                .args(args)
                .output()
                .unwrap();
            assert!(o.status.success(), "{args:?}");
            String::from_utf8_lossy(&o.stdout).trim().to_owned()
        };
        fs::create_dir_all(t.join("base")).unwrap();
        fs::write(t.join(STOCK), b"stock").unwrap();
        fs::write(t.join("f.txt"), "f").unwrap();
        g(&["init", "-q"]);
        fs::write(t.join(".gitignore"), "base/
").unwrap();
        g(&["add", "-A"]);
        g(&["commit", "-q", "-m", "x"]);
        let sha = g(&["rev-parse", "HEAD"]);
        let cache = t.join("cache");
        let pipe: BTreeSet<String> = BTreeSet::new();
        let (out, cached) = out_dir(&t, &cache, &sha, &pipe).unwrap();
        assert!(!cached);
        fs::create_dir_all(&out).unwrap();
        for (f, ..) in BUILT {
            for x in OUTPUTS {
                fs::write(out.join(format!("{f}.{x}")), "x").unwrap();
            }
        }
        let side = prepare(&t, &cache, "base", &sha, &pipe, None).unwrap();
        assert!(side.wt.is_none() && jobs(&side).is_empty(), "a complete directory builds nothing");
        let row = collect(&t, &side, &[]).expect("a cached side reports a row");
        assert!(row.note.starts_with("cached ("), "{}", row.note);
        assert_eq!(fs::read_to_string(out.join(SIDE_FILE)).unwrap(), "base");
        // one output missing: not cached
        fs::remove_file(out.join("release.map")).unwrap();
        assert!(!out_dir(&t, &cache, &sha, &pipe).unwrap().1);
        let _ = fs::remove_dir_all(t);
    }

    /// #458 round 2: a directory used in the last 15 min is never pruned (a run in progress may build on it), and a cache
    /// hit ([`touch`]) moves a directory to the front of the order, so "last 3" means last used.
    #[test]
    fn a_fresh_marker_is_not_pruned_and_a_hit_refreshes_the_order() {
        let c = std::env::temp_dir().join(format!("gate-fresh-{}", std::process::id()));
        let _ = fs::remove_dir_all(&c);
        let side = |n: u32| {
            let d = c.join(format!("{n:012x}-{n:016x}"));
            fs::create_dir_all(&d).unwrap();
            fs::write(d.join(SIDE_FILE), "base").unwrap();
            std::thread::sleep(std::time::Duration::from_millis(40));
            Side { label: "base", sha: format!("{n:040x}"), out: d, wt: None, owned: false }
        };
        let s: Vec<Side> = (1..=3).map(side).collect();
        let none = c.join("none");
        assert!(prune(&c, &none, 0, MIN_AGE).is_empty(), "every marker is fresh: nothing goes");
        assert!(s.iter().all(|x| x.out.exists()));
        // the oldest is used again: with room for one, it stays and the two newer ones go
        touch(&s[0]);
        let gone = prune(&c, &none, 1, std::time::Duration::ZERO);
        assert_eq!(gone.len(), 2, "{gone:?}");
        assert!(s[0].out.exists() && !s[1].out.exists() && !s[2].out.exists());
        let _ = fs::remove_dir_all(&c);
    }

    /// #458 round 2: an empty output file does not make a cache directory complete.
    #[test]
    fn an_empty_output_is_not_complete() {
        let d = std::env::temp_dir().join(format!("gate-empty-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        for (f, ..) in BUILT {
            for x in OUTPUTS {
                fs::write(d.join(format!("{f}.{x}")), "x").unwrap();
            }
        }
        assert!(complete(&d));
        fs::write(d.join("release.xbe"), "").unwrap();
        assert!(!complete(&d));
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn tag_only_difference_is_no_change() {
        let base = b"head\0gate-rel\0tail".to_vec();
        assert_eq!(differing(&base, &base.clone(), &[b"gate-rel"]), 0);
        let changed = b"head\0gate-rel\0taiL".to_vec();
        assert_eq!(differing(&base, &changed, &[b"gate-rel"]), 1);
        assert_eq!(differing(&base, &changed[..changed.len() - 2], &[b"gate-rel"]), 2);
        let old = b"AAAAgate-relBB".to_vec();
        let new = b"AAAAgate-xyzBB".to_vec();
        assert_eq!(differing(&old, &new, &[b"gate-rel", b"gate-xyz"]), 0); // both tags masked
        assert_eq!(differing(&old, &new, &[b"gate-rel"]), 8);
    }
}
