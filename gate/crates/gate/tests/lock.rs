//! The gate lock and the fail-fast base/ check (#74), on real processes: the built `gate` binary is started twice (nothing
//! stubs the lock), and once inside a throwaway git repository.
#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::time::{Duration, Instant};

const GATE: &str = env!("CARGO_BIN_EXE_gate");

/// Git for Windows' `usr/bin` (`sh`, `true`, `sleep`): found from `git.exe`'s real path upwards, then `%ProgramFiles%\Git`. Never System32's
/// WSL `bash.exe`. None off Windows.
fn git_usr_bin() -> Option<PathBuf> {
    if !cfg!(windows) {
        return None;
    }
    let path = std::env::var_os("PATH").unwrap_or_default();
    let from_git = std::env::split_paths(&path)
        .map(|d| d.join("git.exe"))
        .find(|g| g.is_file())
        .map(|g| g.ancestors().skip(1).map(|a| a.join("usr").join("bin")).collect::<Vec<_>>())
        .unwrap_or_default();
    let fixed = ["ProgramFiles", "ProgramW6432"].iter().filter_map(std::env::var_os).map(|p| Path::new(&p).join("Git").join("usr").join("bin"));
    from_git.into_iter().chain(fixed).find(|u| u.join("sh.exe").is_file() && u.join("true.exe").is_file())
}

/// A command whose PATH starts with Git for Windows' usr/bin on Windows (always: a PATH `sh.exe` alone does not bring `true` or `sleep`),
/// so it and the gate children it starts find the POSIX tools. Panics with a clear message when Git for Windows is not found.
fn posix(prog: impl AsRef<std::ffi::OsStr>) -> Command {
    let mut c = Command::new(prog);
    if cfg!(windows) {
        let usr = git_usr_bin().expect("Git for Windows (usr/bin with sh, true, sleep) not found: put git.exe on PATH or install it under Program Files");
        let mut dirs = vec![usr];
        dirs.extend(std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default()));
        c.env("PATH", std::env::join_paths(dirs).expect("PATH"));
    }
    c
}

fn tmp(tag: &str) -> PathBuf {
    let d = std::env::temp_dir().join(format!("gate-lock-it-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).expect("temp dir");
    d
}

/// A path as a POSIX shell reads it (forward slashes: a backslash path loses its separators in `sh -c`).
fn sh_path(p: &Path) -> String {
    p.display().to_string().replace('\\', "/")
}

fn text(b: &[u8]) -> String {
    String::from_utf8_lossy(b).into_owned()
}

/// A `gate with-lock -- sh -c SCRIPT` child on `lock`.
fn with_lock(lock: &Path, script: &str) -> std::process::Child {
    let mut c = posix(GATE);
    c.args(["with-lock", "--", "sh", "-c", script])
        .env("GATE_LOCK", lock)
        .env_remove("GATE_LOCK_HELD") // a gate that runs these tests under with-lock must not leak its own
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt as _;
        c.process_group(0);
    }
    c.spawn().expect("start gate with-lock")
}

/// Polls until the lock file names THIS holder (the holder writes its pid right after taking the lock; an earlier holder's note
/// stays in the file after it exits, so any ", pid " would be a stale one: #73).
fn wait_holder(lock: &Path, holder: u32) {
    let t0 = Instant::now();
    let want = format!(", pid {holder},");
    // (on Windows the note sits in `<lock>.who`: the locked file itself cannot be read)
    let note = if cfg!(windows) { PathBuf::from(format!("{}.who", lock.display())) } else { lock.to_path_buf() };
    while !std::fs::read_to_string(&note).is_ok_and(|t| t.contains(&want)) {
        assert!(t0.elapsed() < Duration::from_secs(120), "no holder named in {}", lock.display());
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// SIGKILL to the child's whole process group (the gate and the command under it).
fn kill_group(child: &std::process::Child) {
    #[cfg(unix)]
    let _ = Command::new("kill").args(["-KILL", "--", &format!("-{}", child.id())]).status();
    #[cfg(not(unix))]
    let _ = Command::new("taskkill").args(["/T", "/F", "/PID", &child.id().to_string()]).status();
}

#[test]
fn two_gate_processes_run_one_after_the_other() {
    let d = tmp("two");
    let (lock, log, release) = (d.join("gate.lock"), d.join("order"), d.join("release"));
    // (no fixed sleep: a loaded PC can start the second gate long after a short first run ended, and then nothing overlaps)
    let script = format!("echo start >> {l}; while [ ! -e {r} ]; do sleep 0.05; done; echo end >> {l}", l = sh_path(&log), r = sh_path(&release));
    let a = with_lock(&lock, &script);
    wait_holder(&lock, a.id());
    let err_b = d.join("b.err");
    let mut b = posix(GATE);
    b.args(["with-lock", "--", "sh", "-c", &script]).env("GATE_LOCK", &lock).env_remove("GATE_LOCK_HELD").stdout(Stdio::null());
    let b = b.stderr(std::fs::File::create(&err_b).expect("b.err")).spawn().expect("start b");
    // the second one says it waits while the first still holds; only then does the first end
    let t0 = Instant::now();
    while !std::fs::read_to_string(&err_b).is_ok_and(|t| t.contains("waiting for the gate lock")) {
        assert!(t0.elapsed() < Duration::from_secs(300), "the second gate never said it waits");
        std::thread::sleep(Duration::from_millis(20));
    }
    std::thread::sleep(Duration::from_millis(1000));
    std::fs::write(&release, "go").expect("release");
    let a = a.wait_with_output().expect("a");
    let b = b.wait_with_output().expect("b");
    let (ea, eb) = (text(&a.stderr), std::fs::read_to_string(&err_b).expect("b.err"));
    assert!(a.status.success() && b.status.success(), "{ea} / {eb}");
    assert_eq!(std::fs::read_to_string(&log).expect("order log"), "start\nend\nstart\nend\n", "the two runs overlapped");
    // exactly one of them waited, said so, and reported the wait on its own line
    let waited: Vec<&String> = [&ea, &eb].into_iter().filter(|e| e.contains("waiting for the gate lock")).collect();
    assert_eq!(waited.len(), 1, "A: {ea}\nB: {eb}");
    assert!(waited[0].contains("with-lock, pid"), "the waiter names the holder: {}", waited[0]);
    let second = waited[0].lines().find(|l| l.contains("lock wait ")).expect("the wait line");
    let secs: f64 = second.rsplit("lock wait ").next().and_then(|s| s.trim_end_matches(" s").parse().ok()).expect("seconds");
    assert!((0.7..300.0).contains(&secs), "{second}");
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn a_killed_holder_frees_the_lock() {
    let d = tmp("kill");
    let lock = d.join("gate.lock");
    let mut holder = with_lock(&lock, "sleep 300");
    wait_holder(&lock, holder.id());
    holder.kill().expect("kill the gate, not its command");
    let _ = holder.wait();
    let t0 = Instant::now();
    let out = with_lock(&lock, "true").wait_with_output().expect("second");
    assert!(out.status.success(), "{}", text(&out.stderr));
    assert!(t0.elapsed() < Duration::from_secs(300), "waited on a dead holder: {:?}", t0.elapsed()); // the dead holder's command sleeps 300 s
    kill_group(&holder); // the orphaned command (it may outlive the lock; see gate/README.md)
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn a_gate_started_under_with_lock_does_not_wait_on_its_parent() {
    let d = tmp("nested");
    let lock = d.join("gate.lock");
    let script = format!("{} with-lock -- true", sh_path(Path::new(GATE)));
    let t0 = Instant::now();
    let out = with_lock(&lock, &script).wait_with_output().expect("nested");
    assert!(out.status.success(), "{}", text(&out.stderr));
    assert!(t0.elapsed() < Duration::from_secs(300), "deadlocked on its own ancestor: {:?}", t0.elapsed()); // a deadlock never ends
    let err = text(&out.stderr);
    assert!(err.contains("lock inherited from pid "), "{err}");
    assert!(!err.contains("ignored"), "{err}");
    let _ = std::fs::remove_dir_all(&d);
}

fn git(dir: &Path, args: &[&str]) {
    let st = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
        .args(args)
        .current_dir(dir)
        .status()
        .expect("git");
    assert!(st.success(), "git {args:?}");
}

/// A one-commit repository, with or without the stock xbe under `base/`.
fn repo(tag: &str, with_base: bool) -> PathBuf {
    let d = tmp(tag);
    git(&d, &["init", "-q", "-b", "main"]);
    std::fs::write(d.join("README.md"), "x\n").expect("write");
    git(&d, &["add", "."]);
    git(&d, &["commit", "-q", "-m", "one"]);
    if with_base {
        std::fs::create_dir_all(d.join("base")).expect("base dir");
        std::fs::write(d.join("base/defaultHaloCE.xbe"), "xbe").expect("xbe");
    }
    d
}

#[test]
fn a_missing_base_fails_before_the_lock_and_any_job() {
    let d = repo("nobase", false);
    let lock = d.join("gate.lock");
    let t0 = Instant::now();
    let out = posix(GATE).args(["--base", "HEAD", "--head", "HEAD"]).current_dir(&d).env("GATE_LOCK", &lock).output().expect("gate");
    assert_eq!(out.status.code(), Some(1));
    let (so, se) = (text(&out.stdout), text(&out.stderr));
    assert!(se.contains("base/ missing: cp -a <the PM checkout>/base base"), "{se}");
    assert!(!so.contains("running"), "a job was planned: {so}");
    assert!(!lock.exists(), "the lock was taken before the base/ check");
    assert!(t0.elapsed() < Duration::from_secs(300), "{:?}", t0.elapsed());
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn a_gate_run_waits_for_the_lock_and_its_wall_starts_after_it() {
    let d = repo("wait", true);
    let lock = d.join("gate.lock");
    // the holder lets go on the test's word, counted from the moment the gate run SAYS it waits (a fixed sleep from the holder's start
    // is shorter than a loaded Windows PC's gate startup, and then nothing waits)
    let release = d.join("release");
    let holder = with_lock(&lock, &format!("while [ ! -e {} ]; do sleep 0.05; done", sh_path(&release)));
    wait_holder(&lock, holder.id());
    let t_spawn = Instant::now();
    let mut run = posix(GATE)
        .args(["--no-builds", "--base", "HEAD", "--head", "HEAD"])
        .current_dir(&d)
        .env("GATE_LOCK", &lock)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .expect("gate");
    let said = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let reader = {
        use std::io::Read as _;
        let (said, mut pipe) = (said.clone(), run.stdout.take().expect("stdout"));
        std::thread::spawn(move || {
            let (mut all, mut buf) = (Vec::new(), [0u8; 4096]);
            while let Ok(n) = pipe.read(&mut buf) {
                if n == 0 {
                    break;
                }
                all.extend_from_slice(&buf[..n]);
                if text(&all).contains("waiting for the gate lock") {
                    said.store(true, std::sync::atomic::Ordering::SeqCst);
                }
            }
            all
        })
    };
    let t0 = Instant::now();
    while !said.load(std::sync::atomic::Ordering::SeqCst) {
        assert!(run.try_wait().expect("try_wait").is_none(), "the gate run ended without waiting");
        assert!(t0.elapsed() < Duration::from_secs(300), "the gate run never said it waits");
        std::thread::sleep(Duration::from_millis(50));
    }
    let t_said = Instant::now();
    std::thread::sleep(Duration::from_secs(if cfg!(windows) { 30 } else { 4 })); // a wait far longer than the run's own wall
    let hold = t_said.elapsed().as_secs_f64();
    std::fs::write(&release, "go").expect("release");
    run.wait().expect("gate run");
    let total = t_spawn.elapsed().as_secs_f64();
    let so = text(&reader.join().expect("reader"));
    let _ = holder.wait_with_output();
    assert!(so.contains("waiting for the gate lock"), "{so}");
    let waited: f64 = so
        .lines()
        .find_map(|l| l.strip_prefix("gate: lock wait "))
        .and_then(|l| l.split(' ').next()?.parse().ok())
        .expect("lock wait line");
    assert!((2.0..120.0).contains(&waited), "{waited}\n{so}");
    // the summary reports the wall from the lock and the wait apart; the wall does not include the 2 s wait
    let summary = so.lines().find(|l| l.contains("from the lock (limit")).expect("summary line");
    let wall: f64 = summary.split("wall ").nth(1).and_then(|s| s.split(' ').next()?.parse().ok()).expect("wall");
    // the wall excludes the wait: the run's whole time, less the wait, bounds it (2 s slack)
    assert!(
        wall <= total - waited + 2.0,
        "wall {wall} is more than the run {total} less the wait {waited} (hold {hold}): {summary}"
    );
    // the wait is real: the holder let go about `hold` s after the gate run said it waits
    assert!(
        waited >= hold - 1.0,
        "waited {waited} is short of the hold {hold} (wall {wall}, total {total}): {summary}"
    );
    assert!(summary.contains("lock wait "), "{summary}");
    let _ = std::fs::remove_dir_all(&d);
}

/// Starts `gate with-lock -- true` with `GATE_LOCK_HELD=held` (the lock is held by someone else).
fn stray(lock: &Path, held: &str, err: &Path) -> std::process::Child {
    posix(GATE)
        .args(["with-lock", "--", "true"])
        .env("GATE_LOCK", lock)
        .env("GATE_LOCK_HELD", held)
        .stdout(Stdio::null())
        .stderr(std::fs::File::create(err).expect("stray stderr file"))
        .spawn()
        .expect("stray")
}

#[test]
fn a_stray_held_value_waits_on_a_held_lock() {
    let d = tmp("stray");
    let lock = d.join("gate.lock");
    let canon = |l: &Path| l.canonicalize().expect("lock exists").display().to_string();
    // a dead pid
    let mut dead = posix("true").spawn().expect("true");
    let dead_pid = dead.id();
    dead.wait().expect("wait");
    let creator = with_lock(&lock, "true"); // creates the lock file so it can be canonicalised
    let _ = creator.wait_with_output();
    let mut other = posix("sleep").arg("30").spawn().expect("sleep"); // live, not an ancestor
    let c = canon(&lock);
    // #73: one holder that lets go only when told to (a fixed sleep a loaded PC can overrun would let a stray in unwaited)
    let release = lock.with_file_name("release");
    let holder = with_lock(&lock, &format!("while [ ! -e {} ]; do sleep 0.05; done", sh_path(&release)));
    wait_holder(&lock, holder.id());
    let me = std::process::id();
    let cases = [
        ("dead pid", format!("{dead_pid}:{c}")),
        ("live non-ancestor", format!("{}:{c}", other.id())),
        ("other path", format!("{me}:/nonexistent/other.lock")), // an ancestor, another lock
        ("legacy 1", "1".to_owned()),
    ];
    let mut runs: Vec<_> = cases
        .iter()
        .enumerate()
        .map(|(i, (name, v))| {
            let err = d.join(format!("stray{i}.err"));
            (*name, stray(&lock, v, &err), err)
        })
        .collect();
    // every stray says it is waiting, and none has finished, while the holder still holds
    let t0 = Instant::now();
    for (case, child, err) in &mut runs {
        while !std::fs::read_to_string(&*err).is_ok_and(|t| t.contains("waiting for the gate lock")) {
            assert!(
                child.try_wait().expect("try_wait").is_none(),
                "{case}: bypassed the held lock: {}",
                std::fs::read_to_string(&*err).unwrap_or_default()
            );
            assert!(t0.elapsed() < Duration::from_secs(120), "{case}: never said it waits");
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(child.try_wait().expect("try_wait").is_none(), "{case}: bypassed the held lock");
    }
    std::fs::write(&release, "go").expect("release");
    for (case, mut child, err) in runs {
        let status = child.wait().expect("stray");
        let err = std::fs::read_to_string(&err).expect("stray stderr");
        assert!(status.success(), "{case}: {err}");
        assert!(err.contains("GATE_LOCK_HELD ignored (stale/foreign)"), "{case}: {err}");
        assert!(!err.contains("lock inherited"), "{case}: {err}");
        assert!(err.contains("waiting for the gate lock"), "{case}: {err}");
    }
    let _ = holder.wait_with_output();
    let _ = other.kill();
    let _ = other.wait();
    let _ = std::fs::remove_dir_all(&d);
}

fn age(p: &Path, secs: u64) {
    let f = std::fs::File::options().write(true).open(p).expect("open tmp");
    f.set_modified(std::time::SystemTime::now() - Duration::from_secs(secs)).expect("set mtime");
}

#[test]
fn a_stale_gate_tmp_is_cleaned_and_a_live_writers_is_not() {
    let d = tmp("tmpclean");
    let docs = d.join("docs/codemap");
    std::fs::create_dir_all(&docs).expect("docs");
    let (stale, live) = (docs.join("hooks.tsv.gate-tmp"), docs.join("cards.md.gate-tmp"));
    let other = docs.join("keep.txt");
    for f in [&stale, &live, &other] {
        std::fs::write(f, "x").expect("write");
    }
    age(&stale, 3600);
    age(&other, 3600);
    // a live writer keeps writing: its file stays younger than the gate's 10 s grace however long a loaded PC takes to start the gate
    let (stop, toucher) = {
        let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        let (s2, l2) = (stop.clone(), live.clone());
        let h = std::thread::spawn(move || {
            while !s2.load(std::sync::atomic::Ordering::SeqCst) {
                age(&l2, 0);
                std::thread::sleep(Duration::from_millis(100));
            }
        });
        (stop, h)
    };
    let out = posix(GATE)
        .args(["with-lock", "--", "true"])
        .env("GATE_LOCK", d.join("gate.lock"))
        .env_remove("GATE_LOCK_HELD")
        .current_dir(&d)
        .output()
        .expect("gate");
    stop.store(true, std::sync::atomic::Ordering::SeqCst);
    toucher.join().expect("toucher");
    assert!(out.status.success(), "{}", text(&out.stderr));
    assert!(!stale.exists(), "the stale tmp stayed");
    assert!(live.exists(), "a live writer's tmp was deleted");
    assert!(other.exists(), "a file that is not a tmp was deleted");
    assert!(text(&out.stderr).contains("removed stale docs/codemap/hooks.tsv.gate-tmp"), "{}", text(&out.stderr));
    let _ = std::fs::remove_dir_all(&d);
}

/// D-proc-113: a `with-lock` command holds every CPU slot of the pool; a one-slot user (`tools/build_all.py`) holding a slot
/// makes the gate wait for it, and the wait is reported.
#[test]
fn the_lock_holder_owns_every_cpu_slot_and_waits_for_a_busy_one() {
    use std::fs::{File, OpenOptions, TryLockError};
    let d = tmp("slots");
    let (lock, slots) = (d.join("gate.lock"), d.join("slots"));
    std::fs::create_dir_all(&slots).expect("slot dir");
    let open = |i: usize| -> File {
        OpenOptions::new().read(true).write(true).create(true).truncate(false).open(slots.join(format!("slot{i}"))).expect("slot file")
    };
    // slot 1 is busy (a run_all job): the gate must wait for it, naming it
    let busy = open(1);
    busy.try_lock().expect("take slot 1");
    let marker = d.join("ran");
    let (release, err) = (d.join("release"), d.join("slots.err"));
    // (the command ends on the test's word, not after a fixed sleep a loaded PC can overrun before the slots are checked)
    let child = posix(GATE)
        .args(["with-lock", "--", "sh", "-c", &format!("echo ran > {m}; while [ ! -e {r} ]; do sleep 0.05; done", m = sh_path(&marker), r = sh_path(&release))])
        .env("GATE_LOCK", &lock)
        .env("CPU_SLOTS_DIR", &slots)
        .env("CPU_SLOTS_N", "3")
        .env_remove("GATE_LOCK_HELD")
        .env_remove("CPU_SLOTS_HELD")
        .stdout(Stdio::null())
        .stderr(std::fs::File::create(&err).expect("slots.err"))
        .spawn()
        .expect("start gate with-lock");
    // (no fixed sleep: a loaded PC can take longer than that to start the gate, which then never has to wait for the slot)
    let t0 = Instant::now();
    while !std::fs::read_to_string(&err).is_ok_and(|t| t.contains("waiting for CPU slot 1 of 3")) {
        assert!(t0.elapsed() < Duration::from_secs(300), "the gate never said it waits for slot 1");
        std::thread::sleep(Duration::from_millis(20));
    }
    assert!(!marker.exists(), "the command ran while a slot was busy");
    drop(busy);
    let t0 = Instant::now();
    while !marker.exists() {
        assert!(t0.elapsed() < Duration::from_secs(120), "the command never ran after the slot was freed");
        std::thread::sleep(Duration::from_millis(50));
    }
    // while the command runs, all three slots are held by the gate
    for i in 0..3 {
        let f = open(i);
        assert!(matches!(f.try_lock(), Err(TryLockError::WouldBlock)), "slot {i} was free under a holder");
    }
    std::fs::write(&release, "go").expect("release");
    let status = child.wait_with_output().expect("gate with-lock").status;
    let err = std::fs::read_to_string(&err).expect("slots.err");
    assert!(status.success(), "{err}");
    assert!(err.contains("waiting for CPU slot 1 of 3"), "{err}");
    for i in 0..3 {
        assert!(open(i).try_lock().is_ok(), "slot {i} stayed held after the gate ended");
    }
    let _ = std::fs::remove_dir_all(&d);
}

/// #362: a process that holds a CPU slot (a `run_all` job, a `build_all` build) and starts a gate that needs every slot used to
/// wait for ever on its own slot. The test stands for that holder: it holds slot 0 with a real flock and the shell exports
/// `CPU_SLOTS_HELD=<its pid>:<pool>` as `tools/cpu_slots.py` does. The gate must refuse at once (non-zero, a message), for
/// `with-lock` (the same path as the full gate), and a stale marker (a dead pid) must not refuse.
#[test]
fn a_gate_under_a_slot_holder_refuses_instead_of_waiting_for_its_own_slot() {
    use std::fs::OpenOptions;
    let d = tmp("selfslot");
    let (lock, slots) = (d.join("gate.lock"), d.join("slots"));
    std::fs::create_dir_all(&slots).expect("slot dir");
    let busy = OpenOptions::new().read(true).write(true).create(true).truncate(false).open(slots.join("slot0")).expect("slot file");
    busy.try_lock().expect("take slot 0 (the holder's)"); // the only slot of a pool of 1, really locked
    let run = |marker: &str| -> Output {
        posix("sh")
            .args(["-c", &format!("CPU_SLOTS_HELD={marker} exec {} with-lock -- true", sh_path(Path::new(GATE))), "sh"])
            .env("GATE_LOCK", &lock)
            .env("CPU_SLOTS_DIR", &slots)
            .env("CPU_SLOTS_N", "1")
            .env_remove("GATE_LOCK_HELD")
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("start")
            .wait_with_output()
            .expect("gate")
    };
    // the sh is the gate (exec), so its parent is this test: name the TEST as the holder (a live ancestor of the gate)
    let t0 = Instant::now();
    let out = run(&format!("{}:{}", std::process::id(), sh_path(&slots)));
    assert!(t0.elapsed() < Duration::from_secs(300), "waited instead of refusing: {:?}", t0.elapsed());
    assert!(!out.status.success(), "a gate under a slot holder ran");
    let err = text(&out.stderr);
    assert!(err.contains("refusing to wait for all CPU slots") && err.contains("CPU_SLOTS_HELD"), "{err}");
    drop(busy);
    // a marker naming a dead pid is no holder: with the slot free the gate runs
    let mut dead = posix("true").spawn().expect("true");
    let dead_pid = dead.id();
    dead.wait().expect("wait");
    let out = run(&format!("{dead_pid}:{}", sh_path(&slots)));
    assert!(out.status.success(), "a stale marker refused: {}", text(&out.stderr));
    let _ = std::fs::remove_dir_all(&d);
}
