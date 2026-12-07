//! Admission by load (#455, D-proc-129): before a gate run takes the lock (and builds anything) it measures the machine and either
//! starts or waits. Overlapping runs are fine while each stays under the 600 s wall (D-proc-86); what is not fine is a run that
//! starts into a machine that cannot finish it in time. Numbers behind the thresholds: the #458 PM gate took 561 s of 600 with two
//! other gate runs around it (so two other runs is already too many), the #408 gate waited 327 s on the lock, and a run alone is
//! well under half the wall. So: at most one other run (running or queued for the lock), the CPU not above 85 % busy over a
//! 3 s sample, and at least 2 GB of free RAM. A refused run prints one line, sleeps 15 s, then 30 s, then 60 s each time, and
//! measures again. It never starves: after 15 min of waiting it goes on to the lock whatever the load (the lock and the wall
//! still bound the run itself). Admitted runs are listed as files `<cache>/gate-queue/<pid>` until they end; a run that is only
//! waiting for admission is not listed, so waiters never count each other.

use std::path::{Path, PathBuf};
use std::time::Duration;

/// Other gate runs (holding or queued for the lock) tolerated when a run starts.
pub const MAX_OTHERS: usize = 1;
/// CPU busy percentage (over the sample) above which a run waits.
pub const MAX_BUSY_PCT: u32 = 85;
/// Free RAM (MB) below which a run waits.
pub const MIN_FREE_MB: u64 = 2048;
/// Longest total wait for admission; then the run goes on regardless.
pub const MAX_WAIT: Duration = Duration::from_secs(900);
/// Length of the CPU sample (the Windows probe sleeps the same 3 s itself).
#[cfg(unix)]
const SAMPLE: Duration = Duration::from_secs(3);

/// One measurement of the machine.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Load {
    /// CPU busy over the sample, percent
    pub busy_pct: u32,
    /// free RAM in MB
    pub free_mb: u64,
}

/// The decision for one measurement.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Decision {
    /// start (the reason is non-empty only when the wait cap forced it)
    Run(String),
    /// wait `retry_s` seconds and measure again
    Wait { retry_s: u64, why: String },
}

/// The pure rule. `others` = other admitted gate runs (holder plus queued for the lock), `waited` = time already spent waiting
/// for admission, `attempt` = how many refusals so far (for the backoff: 15 s, 30 s, 60 s, then 60 s).
#[must_use]
pub fn decide(load: Load, others: usize, waited: Duration, attempt: u32) -> Decision {
    let mut why = Vec::new();
    if others > MAX_OTHERS {
        why.push(format!("{others} gates running (max {MAX_OTHERS})"));
    }
    if load.busy_pct > MAX_BUSY_PCT {
        why.push(format!("cpu {} % busy (max {MAX_BUSY_PCT})", load.busy_pct));
    }
    if load.free_mb < MIN_FREE_MB {
        why.push(format!("free RAM {} MB (min {MIN_FREE_MB})", load.free_mb));
    }
    if why.is_empty() {
        return Decision::Run(String::new());
    }
    let why = why.join(", ");
    if waited >= MAX_WAIT {
        return Decision::Run(format!("waited {} s for admission, going on anyway ({why})", waited.as_secs()));
    }
    Decision::Wait { retry_s: 15u64.saturating_mul(1 << attempt.min(2)).min(60), why }
}

fn queue_dir(cache: &Path) -> PathBuf {
    cache.join("gate-queue")
}

/// An admitted run's entry in the queue directory; removed when dropped.
#[derive(Debug)]
pub struct Entry(Option<PathBuf>);

impl Drop for Entry {
    fn drop(&mut self) {
        if let Some(p) = self.0.take() {
            let _ = std::fs::remove_file(p);
        }
    }
}

/// Lists this process as an admitted run.
#[must_use]
pub fn register(cache: &Path) -> Entry {
    let d = queue_dir(cache);
    let p = d.join(std::process::id().to_string());
    if std::fs::create_dir_all(&d).is_ok() && std::fs::write(&p, b"").is_ok() { Entry(Some(p)) } else { Entry(None) }
}

/// The entries of `names` that are other live gate runs (counted) and the ones that are stale (listed): a pid that is gone, or
/// that now names a program other than a gate (pid reuse after a Ctrl-C or kill, when `Drop` never ran).
#[must_use]
pub fn count_others(names: &[String], alive: &[(u32, String)], me: u32) -> (usize, Vec<String>) {
    let mut n = 0;
    let mut stale = Vec::new();
    for s in names {
        match s.parse::<u32>() {
            Ok(p) if p == me => {}
            Ok(p) if alive.iter().any(|(q, name)| *q == p && name.starts_with("gate")) => n += 1,
            _ => stale.push(s.clone()),
        }
    }
    (n, stale)
}

/// Admitted runs other than this one (this one is already listed); stale entries are removed.
fn others(cache: &Path) -> usize {
    let d = queue_dir(cache);
    let names: Vec<String> = std::fs::read_dir(&d).map(|rd| rd.flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect()).unwrap_or_default();
    let alive = crate::sys::process_names();
    // an empty table means the probe failed: count the entries (minus our own) rather than call them all dead
    let (n, stale) = if alive.is_empty() { (names.len().saturating_sub(1), Vec::new()) } else { count_others(&names, &alive, std::process::id()) };
    for s in stale {
        let _ = std::fs::remove_file(d.join(s));
    }
    n
}

/// CPU busy percent and free MB from the two readings of `GetSystemTimes` / the kernel counters, taken [`SAMPLE`] apart.
#[cfg(windows)]
const SAMPLE_PY: &str = "import ctypes, ctypes.wintypes as w, time
k = ctypes.WinDLL('kernel32')
def t():
    a, b, c = w.FILETIME(), w.FILETIME(), w.FILETIME()
    k.GetSystemTimes(ctypes.byref(a), ctypes.byref(b), ctypes.byref(c))
    f = lambda x: (x.dwHighDateTime << 32) | x.dwLowDateTime
    return f(a), f(b) + f(c)
class M(ctypes.Structure): _fields_ = [('l', w.DWORD), ('load', w.DWORD), ('tp', ctypes.c_uint64), ('ap', ctypes.c_uint64), ('tf', ctypes.c_uint64), ('af', ctypes.c_uint64), ('tv', ctypes.c_uint64), ('av', ctypes.c_uint64), ('ae', ctypes.c_uint64)]
i0, t0 = t(); time.sleep(3); i1, t1 = t()
m = M(); m.l = ctypes.sizeof(M); k.GlobalMemoryStatusEx(ctypes.byref(m))
d = max(t1 - t0, 1)
print(int(round(100 * (d - (i1 - i0)) / d)), m.ap >> 20)
";

/// Measures the machine (takes about 3 s). None when it cannot be read: the run then goes on (a broken probe must not stop a gate).
#[cfg(windows)]
#[must_use]
pub fn sample() -> Option<Load> {
    let mut py = std::process::Command::new(crate::sys::python());
    py.args(["-I", "-c", SAMPLE_PY]);
    crate::sys::no_window(&mut py);
    let o = py.stdin(std::process::Stdio::null()).stderr(std::process::Stdio::null()).output().ok()?;
    parse_sample(&String::from_utf8_lossy(&o.stdout))
}

/// `busy_pct free_mb`.
#[must_use]
pub fn parse_sample(text: &str) -> Option<Load> {
    let mut w = text.split_whitespace();
    Some(Load { busy_pct: w.next()?.parse().ok()?, free_mb: w.next()?.parse().ok()? })
}

#[cfg(unix)]
fn cpu_times() -> Option<(u64, u64)> {
    let s = std::fs::read_to_string("/proc/stat").ok()?;
    let v: Vec<u64> = s.lines().next()?.split_whitespace().skip(1).filter_map(|x| x.parse().ok()).collect();
    let idle = v.get(3)? + v.get(4).copied().unwrap_or(0);
    Some((idle, v.iter().sum()))
}

#[cfg(unix)]
#[must_use]
pub fn sample() -> Option<Load> {
    let (i0, t0) = cpu_times()?;
    std::thread::sleep(SAMPLE);
    let (i1, t1) = cpu_times()?;
    let d = (t1 - t0).max(1);
    let busy_pct = u32::try_from(100 * (d - (i1 - i0).min(d)) / d).ok()?;
    let mem = std::fs::read_to_string("/proc/meminfo").ok()?;
    let kb: u64 = mem.lines().find(|l| l.starts_with("MemAvailable:"))?.split_whitespace().nth(1)?.parse().ok()?;
    Some(Load { busy_pct, free_mb: kb / 1024 })
}

/// True when admission does not apply: `GATE_ADMIT=off`, an explicit `GATE_LOCK` (the tests), or a lock inherited from `gate with-lock`.
fn skipped() -> bool {
    std::env::var("GATE_ADMIT").is_ok_and(|v| v == "off") || std::env::var_os("GATE_LOCK").is_some() || std::env::var_os("GATE_LOCK_HELD").is_some()
}

/// Waits until [`decide`] says run, then keeps this run listed as admitted (the entry must live as long as the run). The run lists
/// itself first and counts the others after the sample, so runs started together see each other; a run that must wait drops its
/// entry while it sleeps (waiters never count each other) and a pid-based jitter keeps simultaneous waiters from retrying in step.
pub fn admit(cache: &Path, say: &mut dyn FnMut(&str)) -> Entry {
    if skipped() {
        return Entry(None);
    }
    let t0 = std::time::Instant::now();
    let mut attempt = 0u32;
    loop {
        let entry = register(cache);
        let Some(load) = sample() else {
            say("admission: load unreadable, going on");
            return entry;
        };
        let n = others(cache);
        match decide(load, n, t0.elapsed(), attempt) {
            Decision::Run(note) => {
                if !note.is_empty() {
                    say(&format!("admission: {note}"));
                }
                say(&format!("admitted: cpu {} % busy, free RAM {} MB, {n} other gate(s)", load.busy_pct, load.free_mb));
                return entry;
            }
            Decision::Wait { retry_s, why } => {
                drop(entry);
                let retry_s = retry_s + u64::from(std::process::id() % 7);
                say(&format!("gate waiting: load {} % cpu, {n} gate(s) running: {why}; retry in {retry_s} s (waited {} s)", load.busy_pct, t0.elapsed().as_secs()));
                std::thread::sleep(Duration::from_secs(retry_s));
                attempt += 1;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const LIGHT: Load = Load { busy_pct: 30, free_mb: 8000 };

    #[test]
    fn light_machine_with_one_other_gate_is_admitted() {
        assert_eq!(decide(LIGHT, 0, Duration::ZERO, 0), Decision::Run(String::new()));
        assert_eq!(decide(LIGHT, 1, Duration::ZERO, 0), Decision::Run(String::new()));
    }

    #[test]
    fn two_other_gates_busy_cpu_or_low_ram_wait_with_backoff() {
        assert!(matches!(decide(LIGHT, 2, Duration::ZERO, 0), Decision::Wait { retry_s: 15, .. }));
        assert!(matches!(decide(Load { busy_pct: 90, ..LIGHT }, 0, Duration::ZERO, 1), Decision::Wait { retry_s: 30, .. }));
        assert!(matches!(decide(Load { free_mb: 1000, ..LIGHT }, 0, Duration::ZERO, 5), Decision::Wait { retry_s: 60, .. }));
        let Decision::Wait { why, .. } = decide(Load { busy_pct: 99, free_mb: 10 }, 3, Duration::ZERO, 0) else { panic!() };
        assert!(why.contains("3 gates") && why.contains("99 %") && why.contains("10 MB"), "{why}");
    }

    #[test]
    fn a_long_wait_never_starves() {
        let busy = Load { busy_pct: 100, free_mb: 100 };
        assert!(matches!(decide(busy, 5, MAX_WAIT.saturating_sub(Duration::from_secs(1)), 9), Decision::Wait { .. }));
        assert!(matches!(decide(busy, 5, MAX_WAIT, 9), Decision::Run(n) if n.contains("going on anyway")));
    }

    #[test]
    fn sample_text_and_queue_entries_parse() {
        assert_eq!(parse_sample("42 6000\n"), Some(Load { busy_pct: 42, free_mb: 6000 }));
        assert_eq!(parse_sample(""), None);
        let names: Vec<String> = ["10", "20", "30", "junk"].iter().map(|s| (*s).to_owned()).collect();
        let alive = [(10, "gate.exe".to_owned()), (30, "gate.exe".to_owned()), (40, "chrome.exe".to_owned())];
        let (n, stale) = count_others(&names, &alive, 10);
        assert_eq!(n, 1); // 30 alive and not me; 10 is me; 20 dead; junk stale
        assert_eq!(stale, ["20", "junk"]);
        // pid reuse: 40 now names a browser, so its leftover entry is stale
        let (n, stale) = count_others(&["40".to_owned()], &alive, 10);
        assert_eq!((n, stale), (0, vec!["40".to_owned()]));
    }

    /// the real probe on this machine (nothing stubbed): a plausible reading
    #[test]
    fn the_real_probe_reads_this_machine() {
        let l = sample().expect("probe");
        assert!(l.busy_pct <= 100 && l.free_mb > 0, "{l:?}");
    }

    #[test]
    fn entry_is_listed_while_held() {
        let d = std::env::temp_dir().join(format!("gate-admit-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        let e = register(&d);
        assert!(d.join("gate-queue").join(std::process::id().to_string()).is_file());
        drop(e);
        assert!(!d.join("gate-queue").join(std::process::id().to_string()).exists());
        let _ = std::fs::remove_dir_all(&d);
    }
}
