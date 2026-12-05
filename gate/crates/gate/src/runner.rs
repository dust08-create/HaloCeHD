//! The job runner: child processes in parallel (at most `jobs` at once, longest first), each with its own log, under
//! one wall-clock deadline. Each job leads its own process group; at the deadline every running job's group (orphans
//! included) and its descendants are killed and FAIL. A finished job's group is killed too, so nothing outlives it.

use std::fmt::Write as _;
use std::fs::{self, File};
use std::io::{Read as _, Seek as _, SeekFrom};
use std::os::unix::process::CommandExt as _;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread::sleep;
use std::time::{Duration, Instant};

/// A child check: one command.
#[derive(Debug, Clone)]
pub struct Job {
    pub name: String,
    pub argv: Vec<String>,
    pub cwd: PathBuf,
    pub env: Vec<(String, String)>,
    /// rough seconds alone, for longest-first ordering
    pub est: u32,
    /// jobs (by name) that must PASS before this one starts; a need that FAILs or is not a job FAILs this one
    pub needs: Vec<String>,
    /// print the whole log of a job that PASSes too (a WARN-mode check lists its findings there, #326)
    pub show: bool,
}

impl Job {
    pub fn new(name: impl Into<String>, argv: &[&str], cwd: &Path, est: u32) -> Self {
        Job {
            name: name.into(),
            argv: argv.iter().map(|s| (*s).to_owned()).collect(),
            cwd: cwd.to_path_buf(),
            env: vec![],
            est,
            needs: vec![],
            show: false,
        }
    }
    #[must_use]
    pub fn show(mut self) -> Self {
        self.show = true;
        self
    }
    #[must_use]
    pub fn env(mut self, k: &str, v: &str) -> Self {
        self.env.push((k.to_owned(), v.to_owned()));
        self
    }
    #[must_use]
    pub fn needs(mut self, job: &str) -> Self {
        self.needs.push(job.to_owned());
        self
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    Pass,
    Fail,
    Skip,
}

impl Verdict {
    #[must_use]
    pub fn text(self) -> &'static str {
        match self {
            Verdict::Pass => "PASS",
            Verdict::Fail => "FAIL",
            Verdict::Skip => "SKIP",
        }
    }
}

/// One line of the summary table.
#[derive(Debug, Clone)]
pub struct Row {
    pub name: String,
    pub verdict: Verdict,
    pub secs: Option<f64>,
    /// seconds from the runner's start to the job's start, and its CPU seconds (user+system over its process group,
    /// sampled every 100 ms from /proc, so a lower bound: the last 100 ms and anything shorter are missed)
    pub start: Option<f64>,
    pub cpu: Option<f64>,
    pub note: String,
}

impl Row {
    pub fn new(name: impl Into<String>, verdict: Verdict, note: impl Into<String>) -> Self {
        Row { name: name.into(), verdict, secs: None, start: None, cpu: None, note: note.into() }
    }
}

struct Running {
    job: Job,
    child: Child,
    t0: Instant,
    log: PathBuf,
    /// largest CPU seconds seen for the job's process group (see [`group_cpu`]): a 100 ms sample, a lower bound
    cpu: f64,
}

/// CPU seconds (user+system+waited-for children) of the live members of each process group in `pgids`, from one scan
/// of /proc (`USER_HZ` is 100). A live member's time is not in its parent's waited-for time until it is reaped, so
/// nothing is counted twice; time of members that already exited and were reaped sits in their live parent's.
fn group_cpu(pgids: &[u32]) -> Vec<f64> {
    let mut sums = vec![0.0; pgids.len()];
    let Ok(rd) = fs::read_dir("/proc") else { return sums };
    for e in rd.flatten() {
        if !e.file_name().to_str().is_some_and(|s| s.bytes().all(|b| b.is_ascii_digit())) {
            continue;
        }
        let Ok(stat) = fs::read_to_string(e.path().join("stat")) else { continue };
        let Some(rest) = stat.rsplit_once(')').map(|(_, r)| r) else { continue };
        // after `pid (comm)`: state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt utime stime cutime cstime
        let f: Vec<&str> = rest.split_whitespace().collect();
        let Some(i) = f.get(2).and_then(|s| s.parse::<u32>().ok()).and_then(|g| pgids.iter().position(|p| *p == g)) else { continue };
        if f.len() > 14 {
            sums[i] += f[11..15].iter().filter_map(|s| s.parse::<f64>().ok()).sum::<f64>() / 100.0;
        }
    }
    sums
}

/// The note of a log: the cargo test totals when it has `test result:` lines, else its last non-empty line, shortened.
fn last_line(log: &Path) -> String {
    let text = fs::read(log).map(|b| String::from_utf8_lossy(&b).into_owned()).unwrap_or_default();
    let results: Vec<&str> = text.lines().filter_map(|l| l.trim().strip_prefix("test result: ")).collect();
    if !results.is_empty() {
        let count = |word: &str| -> u64 {
            results
                .iter()
                .flat_map(|r| r.split(';'))
                .filter_map(|p| p.trim().strip_suffix(word)?.split_whitespace().last()?.parse::<u64>().ok())
                .sum()
        };
        let mut note = format!("cargo test: {} passed, {} failed in {} test binaries", count("passed"), count("failed"), results.len());
        // #73: name the failing tests (`test path::name ... FAILED`), so the summary says which, not only how many
        let mut names: Vec<&str> = text.lines().filter_map(|l| l.trim().strip_prefix("test ")?.strip_suffix(" ... FAILED")).collect();
        names.dedup();
        if !names.is_empty() {
            let shown = names.iter().take(6).copied().collect::<Vec<_>>().join(", ");
            let more = if names.len() > 6 { format!(" (+{} more)", names.len() - 6) } else { String::new() };
            note = format!("{note}; FAILED: {shown}{more}");
        }
        return note;
    }
    let l = text.lines().rev().map(str::trim).find(|l| !l.is_empty()).unwrap_or("(no output)");
    let mut s: String = l.chars().take(110).collect();
    if l.chars().count() > 110 {
        s.push_str("...");
    }
    s
}

/// #189: the last [`TAIL_LINES`] non-empty lines of a failed job's log (each cut to [`TAIL_COLS`] characters), indented
/// under its FAIL line, so the gate's own log keeps the test name and traceback, not only the exit code. Bounded.
const TAIL_LINES: usize = 40;
const TAIL_COLS: usize = 200;

#[cfg(test)]
fn fail_tail(log: &Path) -> String {
    fail_tail_n(log, TAIL_LINES)
}

/// [`fail_tail`] with a line bound of `max_lines` (#202: `gate --static` shows a failed check's whole report).
fn fail_tail_n(log: &Path, max_lines: usize) -> String {
    // only the last 64 KiB is read; when the file is longer, the cut first line is dropped
    let mut buf = Vec::new();
    let mut cut = false;
    if let Ok(mut f) = File::open(log) {
        let len = f.metadata().map_or(0, |m| m.len());
        let from = len.saturating_sub(64 * 1024);
        cut = from > 0;
        if f.seek(SeekFrom::Start(from)).is_ok() {
            let _ = f.read_to_end(&mut buf);
        }
    }
    let text = String::from_utf8_lossy(&buf).into_owned();
    let mut it = text.lines();
    if cut {
        it.next();
    }
    let lines: Vec<&str> = it.map(str::trim_end).filter(|l| !l.trim().is_empty()).collect();
    let skip = lines.len().saturating_sub(max_lines);
    let mut s = String::new();
    if skip > 0 || cut {
        let _ = writeln!(s, "       | ... (at least {skip} earlier lines in {})", log.display());
    }
    for l in &lines[skip..] {
        let cut: String = l.chars().take(TAIL_COLS).collect();
        let _ = writeln!(s, "       | {cut}");
    }
    s
}

/// The descendants of `pid` (children first found by scanning /proc/*/stat for parent ids).
fn descendants(pid: u32) -> Vec<u32> {
    let mut parent_of = Vec::new();
    if let Ok(rd) = fs::read_dir("/proc") {
        for e in rd.flatten() {
            let Some(p) = e.file_name().to_str().and_then(|s| s.parse::<u32>().ok()) else { continue };
            let Ok(stat) = fs::read_to_string(e.path().join("stat")) else { continue };
            // pid (comm) state ppid ...: comm may hold spaces, so read after the last ')'
            let Some(rest) = stat.rsplit_once(')').map(|(_, r)| r) else { continue };
            if let Some(pp) = rest.split_whitespace().nth(1).and_then(|s| s.parse::<u32>().ok()) {
                parent_of.push((p, pp));
            }
        }
    }
    let mut out = Vec::new();
    let mut frontier = vec![pid];
    while let Some(q) = frontier.pop() {
        for &(p, pp) in &parent_of {
            if pp == q && !out.contains(&p) {
                out.push(p);
                frontier.push(p);
            }
        }
    }
    out
}

/// SIGKILL to a whole process group (each job leads its own, so orphans re-parented away from the job are in it too).
fn kill_group(pgid: u32) {
    let _ = Command::new("kill").args(["-KILL", "--", &format!("-{pgid}")]).stdout(Stdio::null()).stderr(Stdio::null()).status();
}

/// Kills a job at the wall limit: its process group, then any descendant that left the group, then the child.
fn kill_tree(child: &mut Child) {
    let pids = descendants(child.id());
    kill_group(child.id());
    if !pids.is_empty() {
        let mut cmd = Command::new("kill");
        cmd.arg("-KILL");
        for p in &pids {
            cmd.arg(p.to_string());
        }
        let _ = cmd.stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn spawn(job: &Job, logdir: &Path) -> Result<Running, String> {
    let safe: String = job.name.chars().map(|c| if c.is_ascii_alphanumeric() || c == '-' || c == '_' { c } else { '_' }).collect();
    let log = logdir.join(format!("{safe}.log"));
    let mut fh = File::create(&log).map_err(|e| format!("cannot create {}: {e}", log.display()))?;
    let _ = std::io::Write::write_all(&mut fh, format!("$ (cd {}; {})\n", job.cwd.display(), job.argv.join(" ")).as_bytes());
    let err = fh.try_clone().map_err(|e| e.to_string())?;
    let mut command = Command::new(&job.argv[0]);
    command.args(&job.argv[1..]).current_dir(&job.cwd).envs(job.env.iter().map(|(k, v)| (k.as_str(), v.as_str()))).env("PYTHONUNBUFFERED", "1");
    if let Some((k, v)) = crate::pool::held_env() {
        command.env(k, v); // D-proc-113: the gate holds every CPU slot; a run_all / build_all inside a job takes none
    }
    let child = command
        .stdin(Stdio::null())
        .stdout(fh)
        .stderr(err)
        .process_group(0)
        .spawn()
        .map_err(|e| format!("cannot start {}: {e}", job.argv[0]))?;
    Ok(Running { job: job.clone(), child, t0: Instant::now(), log, cpu: 0.0 })
}

/// Whether a pending job can start: `Some(Ok)` all its needs passed, `Some(Err(why))` one failed or can never run,
/// None while a need is still pending or running.
fn ready(job: &Job, rows: &[Row], names: &std::collections::BTreeSet<&str>) -> Option<Result<(), String>> {
    for n in &job.needs {
        if !names.contains(n.as_str()) {
            return Some(Err(format!("needs {n}, which is not a job of this run")));
        }
        match rows.iter().find(|r| &r.name == n).map(|r| r.verdict) {
            Some(Verdict::Pass) => {}
            Some(_) => return Some(Err(format!("needs {n}, which did not pass"))),
            None => return None,
        }
    }
    Some(Ok(()))
}

/// Each job's start priority (048i): its own estimate plus the largest priority among the jobs that need it, so a build
/// that the longest emulator suite waits for starts before a job that is longer alone but ends nothing (critical path
/// first). A need cycle is cut (its jobs fail anyway).
fn priorities(jobs: &[Job]) -> Vec<u64> {
    fn walk(i: usize, jobs: &[Job], memo: &mut [Option<u64>], on: &mut [bool]) -> u64 {
        if let Some(p) = memo[i] {
            return p;
        }
        if on[i] {
            return 0;
        }
        on[i] = true;
        let mut tail = 0;
        for (k, j) in jobs.iter().enumerate() {
            if j.needs.iter().any(|n| *n == jobs[i].name) {
                tail = tail.max(walk(k, jobs, memo, on));
            }
        }
        on[i] = false;
        let p = u64::from(jobs[i].est) + tail;
        memo[i] = Some(p);
        p
    }
    let mut memo = vec![None; jobs.len()];
    let mut on = vec![false; jobs.len()];
    (0..jobs.len()).map(|i| walk(i, jobs, &mut memo, &mut on)).collect()
}

/// Runs every job (a job with `needs` starts once they all passed), highest [`priorities`] first; returns one row per
/// job, in completion order.
#[must_use]
pub fn run(jobs: Vec<Job>, parallel: usize, deadline: Instant, wall_text: &str, logdir: &Path) -> Vec<Row> {
    run_tail(jobs, parallel, deadline, wall_text, logdir, TAIL_LINES)
}

/// [`run`] showing up to `tail_lines` lines of each failed job's log (the full gate keeps [`TAIL_LINES`]).
#[must_use]
pub fn run_tail(jobs: Vec<Job>, parallel: usize, deadline: Instant, wall_text: &str, logdir: &Path, tail_lines: usize) -> Vec<Row> {
    let prio = priorities(&jobs);
    let mut ranked: Vec<(u64, Job)> = prio.into_iter().zip(jobs).collect();
    ranked.sort_by_key(|(p, _)| std::cmp::Reverse(*p));
    let jobs: Vec<Job> = ranked.into_iter().map(|(_, j)| j).collect();
    let all: Vec<String> = jobs.iter().map(|j| j.name.clone()).collect();
    let names: std::collections::BTreeSet<&str> = all.iter().map(String::as_str).collect();
    let mut pending: Vec<Job> = jobs;
    let mut running: Vec<Running> = Vec::new();
    let mut rows = Vec::new();
    let began = Instant::now();
    loop {
        while running.len() < parallel.max(1) && Instant::now() < deadline {
            let mut pick = None;
            let mut k = 0;
            while k < pending.len() {
                match ready(&pending[k], &rows, &names) {
                    Some(Ok(())) => {
                        pick = Some(pending.remove(k));
                        break;
                    }
                    Some(Err(why)) => {
                        let j = pending.remove(k);
                        println!("  FAIL {:<34} {why}", j.name);
                        rows.push(Row::new(j.name, Verdict::Fail, why));
                    }
                    None => k += 1,
                }
            }
            let Some(job) = pick else { break };
            match spawn(&job, logdir) {
                Ok(r) => running.push(r),
                Err(e) => rows.push(Row::new(job.name, Verdict::Fail, e)),
            }
        }
        if running.is_empty() && pending.is_empty() {
            break;
        }
        if running.is_empty() && Instant::now() < deadline {
            // nothing runs and nothing pending can start: the needs form a cycle
            for j in pending.drain(..) {
                rows.push(Row::new(j.name, Verdict::Fail, "its needs wait on each other (a cycle)"));
            }
            break;
        }
        sleep(Duration::from_millis(100));
        let pgids: Vec<u32> = running.iter().map(|r| r.child.id()).collect();
        for (r, c) in running.iter_mut().zip(group_cpu(&pgids)) {
            r.cpu = r.cpu.max(c);
        }
        let mut k = 0;
        while k < running.len() {
            match running[k].child.try_wait() {
                Ok(None) => k += 1,
                done => {
                    let r = running.swap_remove(k);
                    kill_group(r.child.id()); // leftovers of a finished job (background processes) die with it
                    let secs = r.t0.elapsed().as_secs_f64();
                    let line = last_line(&r.log);
                    let (verdict, note) = match done {
                        Ok(Some(st)) if st.success() => (Verdict::Pass, line),
                        Ok(Some(st)) => {
                            (Verdict::Fail, format!("exit {}: {line}", st.code().map_or_else(|| "signal".into(), |c| c.to_string())))
                        }
                        _ => (Verdict::Fail, "lost the child process".into()),
                    };
                    let start = r.t0.duration_since(began).as_secs_f64();
                    println!("  {:<4} {:<34} {secs:7.1}s (start {start:.0}s, cpu {:.0}s)", verdict.text(), r.job.name, r.cpu);
                    if verdict == Verdict::Fail {
                        print!("{}", fail_tail_n(&r.log, tail_lines));
                    } else if r.job.show {
                        print!("{}", fail_tail_n(&r.log, 400));
                    }
                    rows.push(Row { name: r.job.name, verdict, secs: Some(secs), start: Some(start), cpu: Some(r.cpu), note });
                }
            }
        }
        if Instant::now() >= deadline {
            for mut r in running.drain(..) {
                kill_tree(&mut r.child);
                let secs = r.t0.elapsed().as_secs_f64();
                println!("  FAIL {:<34} {secs:7.1}s  killed at the wall limit", r.job.name);
                rows.push(Row {
                    name: r.job.name,
                    verdict: Verdict::Fail,
                    secs: Some(secs),
                    start: Some(r.t0.duration_since(began).as_secs_f64()),
                    cpu: Some(r.cpu),
                    note: format!("killed at the {wall_text} wall limit"),
                });
            }
            for j in pending.drain(..) {
                rows.push(Row::new(j.name, Verdict::Fail, format!("not started before the {wall_text} wall limit")));
            }
            break;
        }
    }
    rows
}

/// The summary table.
#[must_use]
pub fn table(rows: &[Row]) -> String {
    let w = rows.iter().map(|r| r.name.len()).max().unwrap_or(5).max(5);
    let mut s = format!("{:<w$}  {:<6} {:>8} {:>7} {:>7}  note\n", "check", "result", "seconds", "start", "cpu");
    for r in rows {
        let secs = r.secs.map_or_else(|| "-".to_owned(), |x| format!("{x:.1}"));
        let num = |x: Option<f64>| x.map_or_else(|| "-".to_owned(), |x| format!("{x:.1}"));
        let _ = writeln!(s, "{:<w$}  {:<6} {secs:>8} {:>7} {:>7}  {}", r.name, r.verdict.text(), num(r.start), num(r.cpu), r.note);
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    fn logdir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("gate-runner-{tag}-{}", std::process::id()));
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn pass_fail_and_last_line() {
        let d = logdir("pf");
        let jobs = vec![
            Job::new("ok", &["sh", "-c", "echo one; echo two"], &d, 1),
            Job::new("bad", &["sh", "-c", "echo oops >&2; exit 3"], &d, 2),
        ];
        let rows = run(jobs, 2, Instant::now() + Duration::from_secs(60), "60 s", &d);
        let ok = rows.iter().find(|r| r.name == "ok").unwrap();
        let bad = rows.iter().find(|r| r.name == "bad").unwrap();
        assert_eq!((ok.verdict, ok.note.as_str()), (Verdict::Pass, "two"));
        assert_eq!((bad.verdict, bad.note.as_str()), (Verdict::Fail, "exit 3: oops"));
        let _ = fs::remove_dir_all(d);
    }

    #[test]
    fn failed_job_keeps_its_traceback_bounded() {
        let d = logdir("tail");
        let log = d.join("t.log");
        // a unittest-shaped failure after 100 noise lines, with one over-long line
        let mut text = String::new();
        for i in 0..100 {
            let _ = writeln!(text, "noise {i}");
        }
        text.push_str("ERROR: test_x (test_deploy_safety.T)\nTraceback (most recent call last):\n  File \"t.py\", line 9\nAssertionError: boom\n");
        text.push_str(&"y".repeat(500));
        text.push('\n');
        fs::write(&log, text).unwrap();
        let t = fail_tail(&log);
        assert!(t.contains("ERROR: test_x") && t.contains("AssertionError: boom"), "{t}");
        assert!(!t.contains("noise 10\n") && t.contains("at least") && t.contains("earlier lines"), "{t}");
        // a multi-byte char straddling column 200 is cut on a char boundary, not a panic
        fs::write(&log, format!("{}\u{e9}z\n", "a".repeat(199))).unwrap();
        assert!(fail_tail(&log).contains(&format!("{}\u{e9}\n", "a".repeat(199))));
        // a log past 64 KiB: only its end is read, the cut first line is dropped
        let mut big = String::new();
        for i in 0..20000 {
            let _ = writeln!(big, "{i}");
        }
        fs::write(&log, format!("{big}last line\n")).unwrap();
        let t = fail_tail(&log);
        assert!(t.contains("at least") && t.trim_end().ends_with("| last line"), "{t}");
        // a missing log gives empty output
        assert_eq!(fail_tail(&d.join("no such log")), "");
        assert!(t.lines().count() <= TAIL_LINES + 1 && t.lines().all(|l| l.chars().count() <= TAIL_COLS + 9), "{t}");
        let _ = fs::remove_dir_all(d);
    }

    #[test]
    fn needs_wait_for_a_pass_and_fail_closed() {
        let d = logdir("needs");
        let order = d.join("order");
        let o = order.display().to_string();
        let jobs = vec![
            // the dependent job has the larger estimate, so plain longest-first would start it first
            Job::new("suite", &["sh", "-c", &format!("echo suite >> {o}")], &d, 9).needs("build"),
            Job::new("build", &["sh", "-c", &format!("sleep 0.3; echo build >> {o}")], &d, 1),
            Job::new("after bad", &["true"], &d, 5).needs("bad"),
            Job::new("bad", &["false"], &d, 1),
            Job::new("orphan", &["true"], &d, 1).needs("no such job"),
            Job::new("loop a", &["true"], &d, 1).needs("loop b"),
            Job::new("loop b", &["true"], &d, 1).needs("loop a"),
        ];
        let rows = run(jobs, 4, Instant::now() + Duration::from_secs(60), "60 s", &d);
        let get = |n: &str| rows.iter().find(|r| r.name == n).unwrap();
        assert_eq!(fs::read_to_string(&order).unwrap(), "build\nsuite\n");
        assert_eq!(get("suite").verdict, Verdict::Pass);
        assert_eq!((get("after bad").verdict, get("after bad").note.as_str()), (Verdict::Fail, "needs bad, which did not pass"));
        assert!(get("orphan").note.contains("not a job"), "{rows:?}");
        assert!(get("loop a").note.contains("cycle") && get("loop b").verdict == Verdict::Fail, "{rows:?}");
        assert_eq!(rows.len(), 7);
        let _ = fs::remove_dir_all(d);
    }

    #[test]
    fn critical_path_first() {
        let d = logdir("prio");
        let jobs = vec![
            Job::new("tests", &["true"], &d, 50),
            Job::new("build a", &["true"], &d, 25),
            Job::new("build b", &["true"], &d, 25),
            Job::new("suite b", &["true"], &d, 360).needs("build b"),
            Job::new("suite a2", &["true"], &d, 1).needs("build a"),
            Job::new("loop", &["true"], &d, 3).needs("loop"),
        ];
        assert_eq!(priorities(&jobs), [50, 26, 385, 360, 1, 3]);
        // one slot: the build the long suite waits for runs first, then the suite, before the longer-alone tests
        let order = d.join("order");
        let o = order.display().to_string();
        let mk = |n: &str, est| Job::new(n, &["sh", "-c", &format!("echo {n} >> {o}")], &d, est);
        let rows = run(
            vec![mk("tests", 50), mk("build", 25), mk("suite", 360).needs("build")],
            1,
            Instant::now() + Duration::from_secs(60),
            "60 s",
            &d,
        );
        assert_eq!(rows.len(), 3);
        assert_eq!(fs::read_to_string(&order).unwrap(), "build\nsuite\ntests\n");
        let _ = fs::remove_dir_all(d);
    }

    #[test]
    fn cpu_counts_the_work_of_descendants() {
        let d = logdir("cpu");
        // the work is in a child of the job's shell, which stays alive meanwhile
        let script = "python3 -c 'import time\nwhile time.process_time() < 1.0: pass'; sleep 0.3";
        let rows = run(vec![Job::new("busy", &["sh", "-c", script], &d, 1)], 1, Instant::now() + Duration::from_secs(120), "120 s", &d);
        let (secs, cpu) = (rows[0].secs.unwrap(), rows[0].cpu.unwrap());
        assert_eq!(rows[0].verdict, Verdict::Pass, "{rows:?}");
        assert!(cpu >= 0.5, "cpu {cpu} s of {secs} s wall: the child's work was not counted");
        let _ = fs::remove_dir_all(d);
    }

    #[test]
    fn cargo_test_totals() {
        let d = logdir("cargo");
        let log = d.join("t.log");
        fs::write(&log, "test result: ok. 83 passed; 0 failed; 0 ignored\nx\ntest result: ok. 5 passed; 1 failed; 0 ignored\n").unwrap();
        assert_eq!(last_line(&log), "cargo test: 88 passed, 1 failed in 2 test binaries");
        // the failing tests are named (#73), and the passing ones are not
        fs::write(
            &log,
            "test a::ok ... ok\ntest lock::a_stray ... FAILED\ntest b::bad ... FAILED\ntest result: FAILED. 1 passed; 2 failed; 0 ignored\n",
        )
        .unwrap();
        assert_eq!(last_line(&log), "cargo test: 1 passed, 2 failed in 1 test binaries; FAILED: lock::a_stray, b::bad");
        let _ = fs::remove_dir_all(d);
    }

    #[test]
    fn wall_limit_kills_the_child_and_its_descendants() {
        let d = logdir("wall");
        let marker = d.join("survived");
        // #73: the grandchild is found by its argv (not by a marker it would write after a fixed delay a loaded PC can overrun)
        // (a sleep length no other test process uses: two gate test runs at once must not see each other's sleeps)
        let grand = (7_000_000 + 2 * std::process::id()).to_string();
        let child = (7_000_001 + 2 * std::process::id()).to_string();
        let script = format!("(sleep {grand}; touch {}) & sleep {child}", marker.display());
        let t0 = Instant::now();
        let jobs = vec![Job::new("slow", &["sh", "-c", &script], &d, 1), Job::new("queued", &["true"], &d, 0)];
        let rows = run(jobs, 1, Instant::now() + Duration::from_secs(2), "2 s", &d);
        assert!(t0.elapsed() < Duration::from_secs(60), "the wall limit did not end the run");
        assert!(rows.iter().all(|r| r.verdict == Verdict::Fail), "{rows:?}");
        assert!(rows[0].note.contains("killed"), "{rows:?}");
        let end = Instant::now() + Duration::from_secs(30);
        while !sleepers(&grand).is_empty() && Instant::now() < end {
            sleep(Duration::from_millis(50));
        }
        assert_eq!(sleepers(&grand), Vec::<u32>::new(), "a grandchild outlived the wall limit");
        assert!(!marker.exists());
        let _ = fs::remove_dir_all(d);
    }

    /// Processes whose argv is exactly `sleep <secs>`.
    fn sleepers(secs: &str) -> Vec<u32> {
        let want = format!("sleep\0{secs}\0");
        fs::read_dir("/proc")
            .map(|rd| {
                rd.flatten()
                    .filter_map(|e| {
                        let pid = e.file_name().to_str()?.parse::<u32>().ok()?;
                        let cmd = fs::read(e.path().join("cmdline")).ok()?;
                        (cmd == want.as_bytes()).then_some(pid)
                    })
                    .collect()
            })
            .unwrap_or_default()
    }

    #[test]
    fn wall_limit_kills_orphans_of_the_job() {
        // `(sleep &)` re-parents the sleep away from the job's tree: only the process group still holds it
        let d = logdir("orphan");
        let secs = (8_000_000 + std::process::id()).to_string(); // (unique to this test process, see above)
        let secs = secs.as_str();
        let script = format!("(sleep {secs} &); sleep {secs}");
        let rows = run(vec![Job::new("orphans", &["sh", "-c", &script], &d, 1)], 1, Instant::now() + Duration::from_secs(2), "2 s", &d);
        assert_eq!(rows[0].verdict, Verdict::Fail);
        let end = Instant::now() + Duration::from_secs(30);
        while !sleepers(secs).is_empty() && Instant::now() < end {
            sleep(Duration::from_millis(50));
        }
        assert_eq!(sleepers(secs), Vec::<u32>::new(), "a sleep outlived the wall limit");
        let _ = fs::remove_dir_all(d);
    }
}
