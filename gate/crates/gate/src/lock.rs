//! The box-wide gate lock (#74): one gate run at a time. Two gates started together used to share the cores, so each
//! ran at half speed and the 600 s wall (D-proc-86) measured the other gate's load as much as the change. A gate (and
//! anything that times gate jobs: `gate with-lock -- CMD`) takes an exclusive `flock` on one file before it starts any
//! job, waits for it when another run holds it, reports the wait separately, and starts its wall from the moment the
//! lock is taken. The lock dies with its holder (a killed gate releases it); children do not inherit the descriptor
//! (Rust opens close-on-exec), so a leftover child never keeps the box locked.

use std::fs::{File, OpenOptions, TryLockError};
use std::io::{Read as _, Seek as _, SeekFrom, Write as _};
use std::os::unix::fs::OpenOptionsExt as _;
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::{Duration, Instant};

/// The lock file on the box (the PM's WSL checkout and every worktree share /home/claude).
pub const BOX_LOCK: &str = "/home/claude/.gate.lock";
/// Set by `gate with-lock` for its command: the lock is held by an ancestor, so a nested gate or with-lock skips it.
const HELD_ENV: &str = "GATE_LOCK_HELD";
/// A waiter repeats "still waiting" this often.
const REPORT_EVERY: Duration = Duration::from_secs(30);
const POLL: Duration = Duration::from_millis(200);

/// Where the lock file is: `GATE_LOCK` when set (the tests), else [`BOX_LOCK`], else (no /home/claude: a developer's
/// own machine) next to the gate cache.
#[must_use]
pub fn path(fallback_dir: &Path) -> PathBuf {
    if let Some(p) = std::env::var_os("GATE_LOCK") {
        return PathBuf::from(p);
    }
    if Path::new("/home/claude").is_dir() { PathBuf::from(BOX_LOCK) } else { fallback_dir.join("gate.lock") }
}

/// The held lock: released when dropped or when the process ends.
#[derive(Debug)]
pub struct Held {
    _file: Option<File>,
    /// how long [`acquire`] waited
    pub waited: Duration,
}

/// Who holds the lock, as the holder wrote it (empty when unknown).
fn holder(file: &mut File) -> String {
    let mut s = String::new();
    if file.seek(SeekFrom::Start(0)).is_ok() {
        let _ = file.read_to_string(&mut s);
    }
    s.trim().to_owned()
}

/// Takes the exclusive lock on `path` (created when missing), waiting while another process holds it. `say` gets one
/// line when the wait starts (naming the holder) and one every 30 s after.
///
/// # Errors
/// The lock file cannot be opened or locked.
pub fn acquire(path: &Path, who: &str, say: &mut dyn FnMut(&str)) -> Result<Held, String> {
    // a command run by `gate with-lock` already holds the lock for the whole tree below it: a gate started inside it
    // must not wait on its own ancestor (it would deadlock)
    if std::env::var_os(HELD_ENV).is_some() {
        return Ok(Held { _file: None, waited: Duration::ZERO });
    }
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    }
    let mut file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o666)
        .open(path)
        .map_err(|e| format!("cannot open the gate lock {}: {e}", path.display()))?;
    let t0 = Instant::now();
    let mut last_report: Option<Instant> = None;
    loop {
        match file.try_lock() {
            Ok(()) => break,
            Err(TryLockError::WouldBlock) => {
                if last_report.is_none_or(|t| t.elapsed() >= REPORT_EVERY) {
                    // the holder writes its name just after taking the lock: give it a moment before naming "someone"
                    let h = holder(&mut file);
                    if !h.is_empty() || t0.elapsed() >= Duration::from_millis(500) {
                        let by = if h.is_empty() { "another gate run".to_owned() } else { h };
                        say(&format!(
                            "waiting for the gate lock {} ({by}); waited {:.0} s so far",
                            path.display(),
                            t0.elapsed().as_secs_f64()
                        ));
                        last_report = Some(Instant::now());
                    }
                }
                sleep(POLL);
            }
            Err(TryLockError::Error(e)) => return Err(format!("cannot lock {}: {e}", path.display())),
        }
    }
    let waited = t0.elapsed();
    // the lock is ours: say who we are for the next waiter (best effort; the lock, not this text, is the truth)
    let note = format!(
        "{who}, pid {}, since unix {}",
        std::process::id(),
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs())
    );
    if file.set_len(0).is_ok() && file.seek(SeekFrom::Start(0)).is_ok() {
        let _ = file.write_all(note.as_bytes());
    }
    Ok(Held { _file: Some(file), waited })
}

/// `gate with-lock [--] CMD ARGS...`: runs a command under the gate lock, for scripts that time gate jobs (a timing taken
/// while a gate runs measures the gate). Prints the wait on stderr, exits with the command's status.
pub fn with_lock_cmd(args: &[String], fallback_dir: &Path) -> std::process::ExitCode {
    let cmd = args.strip_prefix(&["--".to_owned()]).unwrap_or(args);
    let Some((prog, rest)) = cmd.split_first() else {
        eprintln!("usage: gate with-lock [--] CMD [ARGS...]");
        return std::process::ExitCode::from(2);
    };
    let held = match acquire(&path(fallback_dir), "gate with-lock", &mut |l| eprintln!("gate with-lock: {l}")) {
        Ok(h) => h,
        Err(e) => {
            eprintln!("gate with-lock: {e}");
            return std::process::ExitCode::from(2);
        }
    };
    eprintln!("gate with-lock: lock wait {:.1} s", held.waited.as_secs_f64());
    match std::process::Command::new(prog).args(rest).env(HELD_ENV, "1").status() {
        Ok(st) => std::process::ExitCode::from(u8::try_from(st.code().unwrap_or(1)).unwrap_or(1)),
        Err(e) => {
            eprintln!("gate with-lock: cannot start {prog}: {e}");
            std::process::ExitCode::from(127)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("gate-lock-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn a_second_taker_waits_until_the_first_drops() {
        let d = tmp("wait");
        let p = d.join("sub/gate.lock");
        let first = acquire(&p, "first", &mut |_| {}).unwrap();
        assert!(first.waited < Duration::from_secs(1));
        let p2 = p.clone();
        let th = std::thread::spawn(move || {
            let mut said = Vec::new();
            let held = acquire(&p2, "second", &mut |l| said.push(l.to_owned())).unwrap();
            (held.waited, said)
        });
        sleep(Duration::from_millis(700));
        drop(first);
        let (waited, said) = th.join().unwrap();
        assert!(waited >= Duration::from_millis(600), "{waited:?}");
        assert_eq!(said.len(), 1, "{said:?}");
        assert!(said[0].contains("first, pid"), "the waiter names the holder: {said:?}");
        let _ = std::fs::remove_dir_all(d);
    }
}
