//! The job runner: child processes in parallel (at most `jobs` at once, longest first), each with its own log, under
//! one wall-clock deadline. At the deadline every running child and its descendants are killed and FAIL.

use std::fmt::Write as _;
use std::fs::{self, File};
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
}

impl Job {
    pub fn new(name: impl Into<String>, argv: &[&str], cwd: &Path, est: u32) -> Self {
        Job { name: name.into(), argv: argv.iter().map(|s| (*s).to_owned()).collect(), cwd: cwd.to_path_buf(), env: vec![], est }
    }
    #[must_use]
    pub fn env(mut self, k: &str, v: &str) -> Self {
        self.env.push((k.to_owned(), v.to_owned()));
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
    pub note: String,
}

impl Row {
    pub fn new(name: impl Into<String>, verdict: Verdict, note: impl Into<String>) -> Self {
        Row { name: name.into(), verdict, secs: None, note: note.into() }
    }
}

struct Running {
    job: Job,
    child: Child,
    t0: Instant,
    log: PathBuf,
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
        return format!("cargo test: {} passed, {} failed in {} test binaries", count("passed"), count("failed"), results.len());
    }
    let l = text.lines().rev().map(str::trim).find(|l| !l.is_empty()).unwrap_or("(no output)");
    let mut s: String = l.chars().take(110).collect();
    if l.chars().count() > 110 {
        s.push_str("...");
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

fn kill_tree(child: &mut Child) {
    let pids = descendants(child.id());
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
    let child = Command::new(&job.argv[0])
        .args(&job.argv[1..])
        .current_dir(&job.cwd)
        .envs(job.env.iter().map(|(k, v)| (k.as_str(), v.as_str())))
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(fh)
        .stderr(err)
        .spawn()
        .map_err(|e| format!("cannot start {}: {e}", job.argv[0]))?;
    Ok(Running { job: job.clone(), child, t0: Instant::now(), log })
}

/// Runs every job; returns one row per job, in completion order.
#[must_use]
pub fn run(mut jobs: Vec<Job>, parallel: usize, deadline: Instant, wall_text: &str, logdir: &Path) -> Vec<Row> {
    jobs.sort_by_key(|j| std::cmp::Reverse(j.est));
    let mut pending: std::collections::VecDeque<Job> = jobs.into();
    let mut running: Vec<Running> = Vec::new();
    let mut rows = Vec::new();
    loop {
        while running.len() < parallel.max(1) && Instant::now() < deadline {
            let Some(job) = pending.pop_front() else { break };
            match spawn(&job, logdir) {
                Ok(r) => running.push(r),
                Err(e) => rows.push(Row::new(job.name, Verdict::Fail, e)),
            }
        }
        if running.is_empty() && pending.is_empty() {
            break;
        }
        sleep(Duration::from_millis(100));
        let mut k = 0;
        while k < running.len() {
            match running[k].child.try_wait() {
                Ok(None) => k += 1,
                done => {
                    let r = running.swap_remove(k);
                    let secs = r.t0.elapsed().as_secs_f64();
                    let line = last_line(&r.log);
                    let (verdict, note) = match done {
                        Ok(Some(st)) if st.success() => (Verdict::Pass, line),
                        Ok(Some(st)) => {
                            (Verdict::Fail, format!("exit {}: {line}", st.code().map_or_else(|| "signal".into(), |c| c.to_string())))
                        }
                        _ => (Verdict::Fail, "lost the child process".into()),
                    };
                    println!("  {:<4} {:<34} {secs:7.1}s", verdict.text(), r.job.name);
                    rows.push(Row { name: r.job.name, verdict, secs: Some(secs), note });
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
    let mut s = format!("{:<w$}  {:<6} {:>8}  note\n", "check", "result", "seconds");
    for r in rows {
        let secs = r.secs.map_or_else(|| "-".to_owned(), |x| format!("{x:.1}"));
        let _ = writeln!(s, "{:<w$}  {:<6} {secs:>8}  {}", r.name, r.verdict.text(), r.note);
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
    fn cargo_test_totals() {
        let d = logdir("cargo");
        let log = d.join("t.log");
        fs::write(&log, "test result: ok. 83 passed; 0 failed; 0 ignored\nx\ntest result: ok. 5 passed; 1 failed; 0 ignored\n").unwrap();
        assert_eq!(last_line(&log), "cargo test: 88 passed, 1 failed in 2 test binaries");
        let _ = fs::remove_dir_all(d);
    }

    #[test]
    fn wall_limit_kills_the_child_and_its_descendants() {
        let d = logdir("wall");
        let marker = d.join("survived");
        let script = format!("(sleep 3; touch {}) & sleep 30", marker.display());
        let t0 = Instant::now();
        let jobs = vec![Job::new("slow", &["sh", "-c", &script], &d, 1), Job::new("queued", &["true"], &d, 0)];
        let rows = run(jobs, 1, Instant::now() + Duration::from_millis(500), "0.5 s", &d);
        assert!(t0.elapsed() < Duration::from_secs(5));
        assert!(rows.iter().all(|r| r.verdict == Verdict::Fail), "{rows:?}");
        assert!(rows[0].note.contains("killed"));
        sleep(Duration::from_secs(4));
        assert!(!marker.exists(), "a grandchild outlived the wall limit");
        let _ = fs::remove_dir_all(d);
    }
}
