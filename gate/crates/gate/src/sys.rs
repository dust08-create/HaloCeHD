//! Process facts the gate needs on both platforms (#393): the parent of a process, the descendants of a process, killing a
//! list of processes. Linux reads /proc. Windows takes the process table from one toolhelp snapshot made by the interpreter
//! (`python -c` with ctypes, about 0.1 s) and falls back to PowerShell's `Get-CimInstance` (about 3 s) when that fails; it
//! kills with `taskkill`. Windows has no process groups and the code is `unsafe`-free, so a job's tree is found by the
//! parent links of one table snapshot.

use std::process::{Command, Stdio};

/// `(pid, parent pid)` of every process.
#[cfg(unix)]
#[must_use]
pub fn process_table() -> Vec<(u32, u32)> {
    let mut out = Vec::new();
    if let Ok(rd) = std::fs::read_dir("/proc") {
        for e in rd.flatten() {
            let Some(p) = e.file_name().to_str().and_then(|s| s.parse::<u32>().ok()) else { continue };
            let Ok(stat) = std::fs::read_to_string(e.path().join("stat")) else { continue };
            // pid (comm) state ppid ...: comm may hold spaces, so read after the last ')'
            let Some(rest) = stat.rsplit_once(')').map(|(_, r)| r) else { continue };
            if let Some(pp) = rest.split_whitespace().nth(1).and_then(|s| s.parse::<u32>().ok()) {
                out.push((p, pp));
            }
        }
    }
    out
}

/// One toolhelp snapshot through the interpreter (about 0.1 s; PowerShell's `Get-CimInstance` below takes about 3 s).
#[cfg(windows)]
const TABLE_PY: &str = "import ctypes, ctypes.wintypes as w
class P(ctypes.Structure): _fields_ = [('s', w.DWORD), ('u', w.DWORD), ('id', w.DWORD), ('h', ctypes.c_size_t), ('m', w.DWORD), ('t', w.DWORD), ('pp', w.DWORD), ('c', ctypes.c_long), ('f', w.DWORD), ('e', ctypes.c_wchar * 260)]
k = ctypes.WinDLL('kernel32')
k.CreateToolhelp32Snapshot.restype = w.HANDLE
k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(P)]
h = k.CreateToolhelp32Snapshot(2, 0)
e = P(); e.s = ctypes.sizeof(P)
ok = k.Process32FirstW(h, ctypes.byref(e))
while ok:
    print(e.id, e.pp)
    ok = k.Process32NextW(h, ctypes.byref(e))
";

#[cfg(windows)]
#[must_use]
pub fn process_table() -> Vec<(u32, u32)> {
    let mut py = Command::new(python());
    py.args(["-I", "-c", TABLE_PY]);
    no_window(&mut py);
    if let Ok(o) = py.stdin(Stdio::null()).stderr(Stdio::null()).output() {
        let t = parse_table(&String::from_utf8_lossy(&o.stdout));
        if !t.is_empty() {
            return t;
        }
    }
    let mut c = Command::new("powershell");
    c.args([
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "Get-CimInstance Win32_Process | ForEach-Object { '{0} {1}' -f $_.ProcessId, $_.ParentProcessId }",
    ]);
    no_window(&mut c);
    let Ok(o) = c.stdin(Stdio::null()).stderr(Stdio::null()).output() else { return Vec::new() };
    parse_table(&String::from_utf8_lossy(&o.stdout))
}

/// `pid ppid` lines.
#[cfg(windows)]
fn parse_table(text: &str) -> Vec<(u32, u32)> {
    text.lines()
        .filter_map(|l| {
            let mut w = l.split_whitespace();
            Some((w.next()?.parse().ok()?, w.next()?.parse().ok()?))
        })
        .collect()
}

/// Keeps a helper process from opening a console window.
#[cfg(windows)]
pub fn no_window(c: &mut Command) {
    use std::os::windows::process::CommandExt as _;
    c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
}

/// The descendants of `pid` by parent links (a table snapshot).
#[must_use]
pub fn descendants(pid: u32) -> Vec<u32> {
    let table = process_table();
    let mut out: Vec<u32> = Vec::new();
    let mut frontier = vec![pid];
    while let Some(q) = frontier.pop() {
        for &(p, pp) in &table {
            if pp == q && p != pid && !out.contains(&p) {
                out.push(p);
                frontier.push(p);
            }
        }
    }
    out
}

/// Kills every pid in `pids` (SIGKILL / `taskkill /F`); a process that is already gone is not an error.
pub fn kill_pids(pids: &[u32]) {
    if pids.is_empty() {
        return;
    }
    #[cfg(unix)]
    {
        let mut cmd = Command::new("kill");
        cmd.arg("-KILL");
        for p in pids {
            cmd.arg(p.to_string());
        }
        let _ = cmd.stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
    #[cfg(windows)]
    {
        let mut cmd = Command::new("taskkill");
        cmd.arg("/F");
        for p in pids {
            cmd.args(["/PID", &p.to_string()]);
        }
        no_window(&mut cmd);
        let _ = cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
}

/// The interpreter for Python tools the gate starts: `H720_PY`, else `python` on Windows (where `python3` is a Store stub)
/// and `python3` elsewhere (#393).
#[must_use]
pub fn python() -> String {
    match std::env::var("H720_PY") {
        Ok(v) if !v.trim().is_empty() => v,
        _ => (if cfg!(windows) { "python" } else { "python3" }).to_owned(),
    }
}

/// The user's home: `HOME`, else `USERPROFILE` (Windows), else the temp dir.
#[must_use]
pub fn home() -> std::path::PathBuf {
    std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).map_or_else(std::env::temp_dir, std::path::PathBuf::from)
}

/// The ancestors of `pid`, nearest first, from ONE process-table snapshot (on Windows every snapshot starts a process, a Python
/// interpreter or, as the fallback, PowerShell, so a walk must not take one per step). Empty when `pid` is gone.
#[must_use]
pub fn ancestors(pid: u32) -> Vec<u32> {
    let table = process_table();
    let mut out: Vec<u32> = Vec::new();
    let mut cur = pid;
    while let Some(pp) = table.iter().find(|(p, _)| *p == cur).map(|(_, pp)| *pp).filter(|p| *p > 0) {
        if out.contains(&pp) || out.len() >= 4096 {
            break;
        }
        out.push(pp);
        cur = pp;
    }
    out
}

/// Windows: the cross toolchain folder (`<project>\toolchain\bin`) found from the gate's own working directory or program, so the
/// jobs it starts in a cached worktree elsewhere (the base build under the gate cache) use it too. None elsewhere, or when
/// `H720_TOOLCHAIN` is already set or no such folder is above the gate.
#[must_use]
pub fn toolchain_dir() -> Option<String> {
    if !cfg!(windows) || std::env::var_os("H720_TOOLCHAIN").is_some() {
        return None;
    }
    let starts = [std::env::current_dir().ok(), std::env::current_exe().ok()];
    for start in starts.into_iter().flatten() {
        for a in start.ancestors() {
            let d = a.join("toolchain").join("bin");
            if d.join("i686-elf-gcc.exe").is_file() || d.join("i386-elf-gcc.exe").is_file() {
                return Some(d.to_string_lossy().into_owned());
            }
        }
    }
    None
}

/// `(pid, executable name)` of every process (lower-cased), for checks that a pid still names the program it did (pid reuse, #455).
#[cfg(unix)]
#[must_use]
pub fn process_names() -> Vec<(u32, String)> {
    let mut out = Vec::new();
    if let Ok(rd) = std::fs::read_dir("/proc") {
        for e in rd.flatten() {
            let Some(p) = e.file_name().to_str().and_then(|s| s.parse::<u32>().ok()) else { continue };
            if let Ok(c) = std::fs::read_to_string(e.path().join("comm")) {
                out.push((p, c.trim().to_lowercase()));
            }
        }
    }
    out
}

#[cfg(windows)]
const NAMES_PY: &str = "import ctypes, ctypes.wintypes as w
class P(ctypes.Structure): _fields_ = [('s', w.DWORD), ('u', w.DWORD), ('id', w.DWORD), ('h', ctypes.c_size_t), ('m', w.DWORD), ('t', w.DWORD), ('pp', w.DWORD), ('c', ctypes.c_long), ('f', w.DWORD), ('e', ctypes.c_wchar * 260)]
k = ctypes.WinDLL('kernel32')
k.CreateToolhelp32Snapshot.restype = w.HANDLE
k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(P)]
h = k.CreateToolhelp32Snapshot(2, 0)
e = P(); e.s = ctypes.sizeof(P)
ok = k.Process32FirstW(h, ctypes.byref(e))
while ok:
    print(e.id, e.e.lower().replace(' ', '_'))
    ok = k.Process32NextW(h, ctypes.byref(e))
";

#[cfg(windows)]
#[must_use]
pub fn process_names() -> Vec<(u32, String)> {
    let mut py = Command::new(python());
    py.args(["-I", "-c", NAMES_PY]);
    no_window(&mut py);
    let Ok(o) = py.stdin(Stdio::null()).stderr(Stdio::null()).output() else { return Vec::new() };
    String::from_utf8_lossy(&o.stdout)
        .lines()
        .filter_map(|l| {
            let mut w = l.split_whitespace();
            Some((w.next()?.parse().ok()?, w.next()?.to_owned()))
        })
        .collect()
}
