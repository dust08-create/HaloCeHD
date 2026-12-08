//! The box-wide gate lock (#74): one gate run at a time. Two gates started together used to share the cores, so each
//! ran at half speed and the 600 s wall (D-proc-86) measured the other gate's load as much as the change. A gate (and
//! anything that times gate jobs: `gate with-lock -- CMD`) takes an exclusive `flock` on one file before it starts any
//! job, waits for it when another run holds it, reports the wait separately, and starts its wall from the moment the
//! lock is taken. The lock dies with its holder (a killed gate releases it); children do not inherit the descriptor
//! (Rust opens close-on-exec), so a leftover child never keeps the box locked.
//!
//! D-proc-113 (#347): the lock stays whole-run, and once it is held the run also takes every slot of the box-wide CPU pool
//! (`pool.rs`, shared with `tools/build_all.py`, which takes one slot per process). The gate's jobs are
//! multi-threaded (cargo, test runs), so one slot per gate job would let a neighbour's load into the 600 s wall; the wait for
//! the slots counts in `waited`, which is not in the wall.

use std::fs::{File, OpenOptions, TryLockError};
use std::io::{Seek as _, SeekFrom, Write as _};
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::{Duration, Instant, SystemTime};

/// The lock file on a Linux box (the PM's WSL checkout and every worktree share /home/claude). Other machines (Windows,
/// a developer's own Linux) use the per-user gate cache, see [`path`].
pub const BOX_LOCK: &str = "/home/claude/.gate.lock";
/// Set by `gate with-lock` for its command as `<its pid>:<canonical lock path>`: the lock is held by that ancestor, so a
/// nested gate or with-lock skips it. Honoured only when the pid is alive, an ancestor of this process, and the path is
/// the lock about to be taken (#85); a stray or inherited value is ignored and the flock is waited on as normal.
const HELD_ENV: &str = "GATE_LOCK_HELD";
/// A derived-file temp (`write_if` in the code map writes `<file>.gate-tmp`, then renames) older than this before the
/// lock was taken belongs to a dead writer; a younger one may be a live writer's.
const TMP_GRACE: Duration = Duration::from_secs(10);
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
    if cfg!(unix) && Path::new("/home/claude").is_dir() { PathBuf::from(BOX_LOCK) } else { fallback_dir.join("gate.lock") }
}

/// The held lock: released when dropped or when the process ends.
#[derive(Debug)]
pub struct Held {
    _file: Option<File>,
    /// every CPU slot of the pool (D-proc-113), released with the lock
    _slots: Vec<File>,
    /// how long [`acquire`] waited
    pub waited: Duration,
}

/// Who holds the lock, as the holder wrote it (empty when unknown).
fn holder(path: &Path) -> String {
    read_note(path).trim().to_owned()
}

/// Where a holder's note for the lock file `path` lives. On Unix the note is the lock file's own text. On Windows `File::lock`
/// is a mandatory byte-range lock that also blocks reads of the file by other processes, so the note sits beside it.
#[must_use]
pub fn note_path(path: &Path) -> PathBuf {
    if cfg!(windows) {
        let mut s = path.as_os_str().to_owned();
        s.push(".who");
        PathBuf::from(s)
    } else {
        path.to_path_buf()
    }
}

/// The note of the holder of `path` (empty when none or unreadable).
#[must_use]
pub fn read_note(path: &Path) -> String {
    std::fs::read_to_string(note_path(path)).unwrap_or_default()
}

/// Writes the holder's note for `path`; `file` is the lock handle (the note is written through it on Unix). Best effort.
pub fn write_note(path: &Path, file: &mut File, text: &str) {
    if cfg!(windows) {
        let _ = std::fs::write(note_path(path), text);
    } else if file.set_len(0).is_ok() && file.seek(SeekFrom::Start(0)).is_ok() {
        let _ = file.write_all(text.as_bytes());
    }
}

/// Takes the exclusive lock on `path` (created when missing), waiting while another process holds it. `say` gets one
/// line when the wait starts (naming the holder) and one every 30 s after.
///
/// # Errors
/// The lock file cannot be opened or locked.
pub fn acquire(path: &Path, who: &str, say: &mut dyn FnMut(&str)) -> Result<Held, String> {
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    }
    let mut file = open_shared(path)
        .map_err(|e| format!("cannot open the gate lock {}: {e}", path.display()))?;
    // a command run by `gate with-lock` already holds the lock for the whole tree below it: a gate started inside it
    // must not wait on its own ancestor (it would deadlock). Anything else in the variable is not a holder.
    if let Some(v) = std::env::var_os(HELD_ENV) {
        let canon = path.canonicalize().unwrap_or_else(|_| path.to_path_buf());
        if let Some(pid) = inherited_from(&v.to_string_lossy(), &canon, std::process::id()) {
            say(&format!("lock inherited from pid {pid}"));
            return Ok(Held { _file: None, _slots: Vec::new(), waited: Duration::ZERO });
        }
        say("GATE_LOCK_HELD ignored (stale/foreign)");
    }
    // #362: before any wait: a process that already holds a CPU slot must not queue for all of them
    crate::pool::refuse_if_holding(path)?;
    let t0 = Instant::now();
    let mut last_report: Option<Instant> = None;
    loop {
        match file.try_lock() {
            Ok(()) => break,
            Err(TryLockError::WouldBlock) => {
                if last_report.is_none_or(|t| t.elapsed() >= REPORT_EVERY) {
                    // the holder writes its name just after taking the lock: give it a moment before naming "someone"
                    let h = holder(path);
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
    // the gate lock is ours: now wait for the runs that hold one CPU slot each (they finish on their own), then own them all
    let slots = crate::pool::take_all(path, who, say)?;
    let waited = t0.elapsed();
    clean_stale_tmp(SystemTime::now().checked_sub(TMP_GRACE), say);
    // the lock is ours: say who we are for the next waiter (best effort; the lock, not this text, is the truth)
    let note = format!(
        "{who}, pid {}, since unix {}",
        std::process::id(),
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs())
    );
    write_note(path, &mut file, &note);
    Ok(Held { _file: Some(file), _slots: slots, waited })
}

/// The per-worktree run guard (#498): `gate prep` and the gate share this worktree's target dirs, so a second one started
/// while the first runs is refused at once (never queued: the box lock orders runs, this one protects one tree). Dies
/// with its holder.
#[derive(Debug)]
pub struct TreeGuard {
    _file: File,
}

/// Takes the guard of the worktree `root` for `who` (a command name), or says who holds it.
///
/// # Errors
/// Another prep or gate run holds this worktree, or the guard file cannot be opened.
pub fn guard_tree(root: &Path, who: &str) -> Result<TreeGuard, String> {
    let path = root.join("gate/target/.run.lock");
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    }
    let mut file = open_shared(&path).map_err(|e| format!("cannot open {}: {e}", path.display()))?;
    match file.try_lock() {
        Ok(()) => {
            write_note(&path, &mut file, &format!("{who}, pid {}", std::process::id()));
            Ok(TreeGuard { _file: file })
        }
        Err(TryLockError::WouldBlock) => {
            let by = read_note(&path);
            Err(format!(
                "REFUSED: another {} is running in this worktree {} (they share its target dirs, so both would fail or lose the run). Wait for it to end, then run again.",
                if by.trim().is_empty() { "gate or gate prep run".to_owned() } else { format!("run ({})", by.trim()) },
                root.display()
            ))
        }
        Err(TryLockError::Error(e)) => Err(format!("cannot lock {}: {e}", path.display())),
    }
}

/// Opens (creating) a lock file that every user of the box can open (mode 0666 on Unix, where a umask may narrow it).
pub(crate) fn open_shared(path: &Path) -> std::io::Result<File> {
    let mut o = OpenOptions::new();
    o.read(true).write(true).create(true).truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt as _;
        o.mode(0o666);
    }
    o.open(path)
}

/// The pid named by a `GATE_LOCK_HELD` value when it is honoured: `<pid>:<path>` with that pid alive, an ancestor of
/// `me`, and the path equal to `canon` (the lock this process would take). None for anything else.
fn inherited_from(value: &str, canon: &Path, me: u32) -> Option<u32> {
    let (pid, held_path) = value.split_once(':')?;
    let pid: u32 = pid.parse().ok().filter(|p| *p > 1)?;
    if Path::new(held_path) != canon {
        return None;
    }
    // walk up from us: the claimed holder must be on the chain (a dead pid has no /proc entry, so it never is; a
    // recycled pid is not our ancestor)
    crate::sys::ancestors(me).contains(&pid).then_some(pid)
}

/// Removes `*.gate-tmp` files (a derived-file write that died before its rename) last modified before `cutoff`, under
/// the current directory and its `docs/` tree, where the code map writes them. Called with the lock held, so no other
/// gate is writing; a file newer than the cutoff may be a direct (unlocked) writer's and is left.
fn clean_stale_tmp(cutoff: Option<SystemTime>, say: &mut dyn FnMut(&str)) {
    let (Some(cutoff), Ok(cwd)) = (cutoff, std::env::current_dir()) else { return };
    let mut dirs = vec![(cwd.clone(), 0u8)];
    while let Some((dir, depth)) = dirs.pop() {
        let Ok(rd) = std::fs::read_dir(&dir) else { continue };
        for e in rd.flatten() {
            let p = e.path();
            let Ok(ty) = e.file_type() else { continue };
            if ty.is_dir() {
                // below the root only docs/ is searched
                if depth < 6 && (depth > 0 || e.file_name() == "docs") {
                    dirs.push((p, depth + 1));
                }
            } else if ty.is_file()
                && p.extension().is_some_and(|x| x == "gate-tmp")
                && e.metadata().and_then(|m| m.modified()).is_ok_and(|m| m < cutoff)
                && std::fs::remove_file(&p).is_ok()
            {
                say(&format!("removed stale {}", p.strip_prefix(&cwd).unwrap_or(&p).display().to_string().replace('\\', "/")));
            }
        }
    }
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
    let canon = path(fallback_dir).canonicalize().unwrap_or_else(|_| path(fallback_dir));
    let tag = format!("{}:{}", std::process::id(), canon.display());
    let mut command = std::process::Command::new(prog);
    command.args(rest).env(HELD_ENV, tag);
    if let Some((k, v)) = crate::pool::held_env() {
        command.env(k, v);
    }
    match command.status() {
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
        assert!(first.waited < Duration::from_secs(30), "an uncontended take waited: {:?}", first.waited);
        let p2 = p.clone();
        let (tx, rx) = std::sync::mpsc::channel();
        let dropped = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        let flag = dropped.clone();
        let th = std::thread::spawn(move || {
            let mut said = Vec::new();
            let held = acquire(&p2, "second", &mut |l| {
                said.push(l.to_owned());
                let _ = tx.send(());
            })
            .unwrap();
            (held.waited, said, flag.load(std::sync::atomic::Ordering::SeqCst))
        });
        // #73: release only once the second taker has said it is waiting (not after a fixed sleep a loaded PC can overrun), and
        // judge the decision (it took the lock only after the drop), not an elapsed time
        rx.recv_timeout(Duration::from_secs(60)).expect("the second taker never reported waiting");
        dropped.store(true, std::sync::atomic::Ordering::SeqCst);
        drop(first);
        let (waited, said, after_drop) = th.join().unwrap();
        assert!(after_drop, "the second taker had the lock before the first dropped");
        assert!(!waited.is_zero(), "{waited:?}");
        assert_eq!(said.len(), 1, "{said:?}");
        assert!(said[0].contains("first, pid"), "the waiter names the holder: {said:?}");
        let _ = std::fs::remove_dir_all(d);
    }

    /// #498: a second prep or gate in the same worktree is refused at once, naming the holder; another worktree and a
    /// later run (after the holder drops) are not.
    #[test]
    fn a_second_run_in_one_worktree_is_refused() {
        let (a, b) = (tmp("tree-a"), tmp("tree-b"));
        let first = guard_tree(&a, "gate prep").unwrap();
        let e = guard_tree(&a, "gate").unwrap_err();
        assert!(e.contains("REFUSED") && e.contains("gate prep, pid"), "{e}");
        assert!(guard_tree(&b, "gate").is_ok(), "another worktree is independent");
        drop(first);
        assert!(guard_tree(&a, "gate").is_ok(), "free after the holder ends");
        let _ = std::fs::remove_dir_all(a);
        let _ = std::fs::remove_dir_all(b);
    }
}
