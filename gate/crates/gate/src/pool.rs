//! The box-wide CPU slot pool (D-proc-113, #347), the Rust side of `tools/cpu_slots.py`: 6 slots, each an exclusive `flock`
//! on `<dir>/slot<i>`. `tests/run_all.py` and `tools/build_all.py` take ONE slot per busy process; the gate keeps its
//! whole-run lock (#74) and, once it has that, takes ALL the slots, so its wall is measured with no other run burning a core
//! (its jobs are multi-threaded cargo and test runs: one slot per gate job would let a neighbour's load into the 600 s wall).
//! The wait for the slots is part of the reported lock wait, not of the wall. A killed gate frees its slots (the flock dies
//! with the process); children do not inherit the descriptors (Rust opens close-on-exec).
//!
//! Jobs the gate starts carry `CPU_SLOTS_HELD=<gate pid>:<dir>`; `cpu_slots.py` takes no slot for a process with that live
//! ancestor, so a test run inside the gate (it may start `run_all.py`) cannot wait on slots its own gate holds.

use std::fs::{File, OpenOptions, TryLockError};
use std::os::unix::fs::OpenOptionsExt as _;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::thread::sleep;
use std::time::{Duration, Instant};

/// Slots in the pool (the 6 CPUs of the WSL box); `CPU_SLOTS_N` overrides it (the tests).
const N_DEFAULT: usize = 6;
const REPORT_EVERY: Duration = Duration::from_secs(30);
const POLL: Duration = Duration::from_millis(200);
/// Environment variable naming the live ancestor that holds every slot (`<pid>:<dir>`).
pub const HELD_ENV: &str = "CPU_SLOTS_HELD";

static HELD: OnceLock<String> = OnceLock::new();

/// The pool directory of the lock at `lock`: `CPU_SLOTS_DIR`, else the box pool `/home/claude/.cache/cpu-slots` for the box
/// lock (or `~/.cache/cpu-slots` on a developer's own machine), else `<lock>.slots`: a lock somewhere else (a test) has its own
/// pool, so it can neither wait on the box's runs nor hold them.
#[must_use]
pub fn dir(lock: &Path) -> PathBuf {
    if let Some(d) = std::env::var_os("CPU_SLOTS_DIR") {
        return PathBuf::from(d);
    }
    if lock == Path::new(crate::lock::BOX_LOCK) {
        return PathBuf::from("/home/claude/.cache/cpu-slots");
    }
    if lock.file_name().is_some_and(|n| n == "gate.lock") && lock.parent().is_some_and(|p| p.ends_with("halo720-gate")) {
        return std::env::var_os("HOME").map_or_else(std::env::temp_dir, PathBuf::from).join(".cache/cpu-slots");
    }
    let mut s = lock.as_os_str().to_owned();
    s.push(".slots");
    PathBuf::from(s)
}

#[must_use]
pub fn size() -> usize {
    std::env::var("CPU_SLOTS_N").ok().and_then(|v| v.parse().ok()).filter(|n| *n > 0).unwrap_or(N_DEFAULT)
}

/// `(CPU_SLOTS_HELD, value)` for a child, once this process holds every slot; None before that and in `--static` runs.
#[must_use]
pub fn held_env() -> Option<(&'static str, &'static str)> {
    HELD.get().map(|v| (HELD_ENV, v.as_str()))
}

/// Refuses (an `Err` with the reason) when `CPU_SLOTS_HELD` names a live ancestor of this process that holds a slot of the
/// pool of `lock`: a full gate, `gate with-lock` and `--fix-codemap` need ALL the slots, one of which that ancestor holds,
/// so waiting would never end (#362). A value that is not `<pid>:<dir>` of a live ancestor in this pool
/// (stale or foreign) is ignored, as `cpu_slots.py` does. The marker is cooperative: a process that clears it is not caught.
///
/// # Errors
/// An ancestor holds a slot.
pub fn refuse_if_holding(lock: &Path) -> Result<(), String> {
    let Some(v) = std::env::var_os(HELD_ENV) else { return Ok(()) };
    let v = v.to_string_lossy();
    let Some((pid, held_dir)) = v.split_once(':') else { return Ok(()) };
    let Some(pid) = pid.parse::<u32>().ok().filter(|p| *p > 1) else { return Ok(()) };
    let canon = |p: &Path| p.canonicalize().unwrap_or_else(|_| p.to_path_buf());
    if canon(Path::new(held_dir)) != canon(&dir(lock)) {
        return Ok(());
    }
    let mut cur = std::process::id();
    for _ in 0..4096 {
        match crate::lock::parent_of(cur).filter(|p| *p > 0) {
            None => return Ok(()),
            Some(p) if p == pid => {
                return Err(format!(
                    "refusing to wait for all CPU slots: this process runs under pid {pid}, which holds a slot of the pool ({HELD_ENV}={v}); \
                     a full gate, `gate with-lock` and `--fix-codemap` need every slot and would wait for that slot forever. \
                     Start it outside the run_all / build_all / cpu_slots run"
                ));
            }
            Some(p) => cur = p,
        }
    }
    Ok(())
}

/// Takes every slot in ascending order (every taker scans the same way and a one-slot taker never waits while holding
/// one, so two takers cannot deadlock; the whole-run lock already admits one all-slot taker at a time), waiting for
/// holders to finish. `say` gets a line when a wait starts and every 30 s after.
///
/// # Errors
/// A slot file cannot be opened or locked, or an ancestor of this process holds a slot ([`refuse_if_holding`]).
pub fn take_all(lock: &Path, who: &str, say: &mut dyn FnMut(&str)) -> Result<Vec<File>, String> {
    refuse_if_holding(lock)?;
    let d = dir(lock);
    std::fs::create_dir_all(&d).map_err(|e| format!("{}: {e}", d.display()))?;
    let (t0, mut last) = (Instant::now(), None::<Instant>);
    let mut files = Vec::new();
    for i in 0..size() {
        let p = d.join(format!("slot{i}"));
        let mut f = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .mode(0o666)
            .open(&p)
            .map_err(|e| format!("cannot open the CPU slot {}: {e}", p.display()))?;
        loop {
            match f.try_lock() {
                Ok(()) => break,
                Err(TryLockError::WouldBlock) => {
                    if last.is_none_or(|t| t.elapsed() >= REPORT_EVERY) {
                        let h = std::fs::read_to_string(&p).unwrap_or_default();
                        say(&format!(
                            "waiting for CPU slot {i} of {} ({}); waited {:.0} s so far",
                            size(),
                            if h.trim().is_empty() { "holder unknown" } else { h.trim() },
                            t0.elapsed().as_secs_f64()
                        ));
                        last = Some(Instant::now());
                    }
                    sleep(POLL);
                }
                Err(TryLockError::Error(e)) => return Err(format!("cannot lock {}: {e}", p.display())),
            }
        }
        note(&mut f, who);
        files.push(f);
    }
    let _ = HELD.set(format!("{}:{}", std::process::id(), d.display()));
    Ok(files)
}

fn note(f: &mut File, who: &str) {
    use std::io::{Seek as _, SeekFrom, Write as _};
    let t = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
    if f.set_len(0).is_ok() && f.seek(SeekFrom::Start(0)).is_ok() {
        let _ = f.write_all(format!("{who}, pid {}, since unix {t}", std::process::id()).as_bytes());
    }
}
