//! Child processes and failures in the shape `tools/build.py` had them: a `sys.exit('...')` is its message and exit 1,
//! an uncaught Python exception is exit 1 and the last line of its traceback (`subprocess.CalledProcessError:
//! Command '[...]' returned non-zero exit status 1.`, `AssertionError: ...`), so a caller that reads the last line
//! (`tools/build_all.py` `last_err`) reads the same text. The children inherit stdout and stderr as `check_call` did.

use std::io;
use std::path::Path;
use std::process::{Command, ExitStatus, Stdio};

/// A failed step: the exit code and what goes to stderr (empty: nothing).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fail {
    pub code: i32,
    pub msg: String,
}

impl Fail {
    /// `sys.exit(msg)`.
    #[must_use]
    pub fn exit(msg: impl Into<String>) -> Self {
        Fail { code: 1, msg: msg.into() }
    }
    /// An uncaught exception `kind` (`AssertionError`, `RuntimeError` ...) with its message (may be empty).
    #[must_use]
    pub fn raised(kind: &str, msg: &str) -> Self {
        Fail { code: 1, msg: if msg.is_empty() { kind.to_owned() } else { format!("{kind}: {msg}") } }
    }
    /// An OS error on `path` as Python names it (`FileNotFoundError: [Errno 2] No such file or directory: 'x'`).
    #[must_use]
    pub fn os(e: &io::Error, path: &str) -> Self {
        // (Windows: ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND are 2 / 3 with their own text; Python's names are ENOENT's)
        let missing = e.kind() == io::ErrorKind::NotFound;
        let code = if missing { 2 } else { e.raw_os_error().unwrap_or(0) };
        let kind = match code {
            1 | 13 => "PermissionError",
            2 => "FileNotFoundError",
            17 => "FileExistsError",
            20 => "NotADirectoryError",
            21 => "IsADirectoryError",
            _ => "OSError",
        };
        let text = if missing { "No such file or directory".to_owned() } else { e.to_string() };
        let text = text.rsplit_once(" (os error").map_or(text.as_str(), |(t, _)| t);
        Fail::raised(kind, &format!("[Errno {code}] {text}: {}", repr(path)))
    }
}

/// The result of a build step.
pub type Res<T> = Result<T, Fail>;

/// Python's `repr()` of a str (ASCII and the escapes paths and flags can hold).
#[must_use]
pub fn repr(s: &str) -> String {
    let q = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(q);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == q => {
                out.push('\\');
                out.push(c);
            }
            c if (c as u32) < 0x20 || c as u32 == 0x7f => {
                let _ = std::fmt::Write::write_fmt(&mut out, format_args!("\\x{:02x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push(q);
    out
}

/// `str(list_of_str)`.
#[must_use]
pub fn repr_list(argv: &[String]) -> String {
    format!("[{}]", argv.iter().map(|a| repr(a)).collect::<Vec<_>>().join(", "))
}

/// Python's `'%x' % v` (a negative value prints `-` then the digits, so `'0x%x'` gives `0x-10`).
#[must_use]
pub fn hx(v: i64) -> String {
    if v < 0 { format!("-{:x}", v.unsigned_abs()) } else { format!("{v:x}") }
}

fn command(argv: &[String], cwd: Option<&Path>) -> Command {
    let mut c = Command::new(&argv[0]);
    c.args(&argv[1..]);
    if let Some(d) = cwd {
        c.current_dir(d);
    }
    c
}

fn spawn_fail(e: &io::Error, argv: &[String]) -> Fail {
    Fail::os(e, &argv[0])
}

#[cfg(unix)]
fn exit_signal(st: ExitStatus) -> Option<i32> {
    use std::os::unix::process::ExitStatusExt as _;
    st.signal()
}

#[cfg(not(unix))]
fn exit_signal(_st: ExitStatus) -> Option<i32> {
    None
}

fn status_fail(st: ExitStatus, argv: &[String]) -> Fail {
    let how = match (st.code(), exit_signal(st)) {
        (Some(c), _) => format!("returned non-zero exit status {c}."),
        (None, Some(s)) => {
            let name = match s {
                1 => "SIGHUP",
                2 => "SIGINT",
                6 => "SIGABRT",
                9 => "SIGKILL",
                11 => "SIGSEGV",
                13 => "SIGPIPE",
                15 => "SIGTERM",
                _ => "SIG?",
            };
            format!("died with <Signals.{name}: {s}>.")
        }
        (None, None) => "returned non-zero exit status -1.".to_owned(),
    };
    Fail::raised("subprocess.CalledProcessError", &format!("Command '{}' {how}", repr_list(argv)))
}

/// `subprocess.check_call(argv, cwd=cwd)`: stdout and stderr inherited.
///
/// # Errors
/// The command cannot start or exits non-zero.
pub fn check_call(argv: &[String], cwd: Option<&Path>) -> Res<()> {
    let st = command(argv, cwd).stdin(Stdio::inherit()).status().map_err(|e| spawn_fail(&e, argv))?;
    if st.success() { Ok(()) } else { Err(status_fail(st, argv)) }
}

/// A tool's stdout as text; the CR LF of a Windows tool is LF, as Python's text mode reads it.
fn text(b: &[u8]) -> String {
    let s = String::from_utf8_lossy(b).into_owned();
    if cfg!(windows) { s.replace("\r\n", "\n") } else { s }
}

/// `subprocess.check_output(argv)`: stdout captured, stderr inherited.
///
/// # Errors
/// The command cannot start or exits non-zero.
pub fn check_output(argv: &[String]) -> Res<String> {
    let o = command(argv, None).stderr(Stdio::inherit()).output().map_err(|e| spawn_fail(&e, argv))?;
    if o.status.success() { Ok(text(&o.stdout)) } else { Err(status_fail(o.status, argv)) }
}

/// `subprocess.run(argv, capture_output=True, text=True)`: (exit code, stdout); stderr captured and dropped.
///
/// # Errors
/// The command cannot start.
pub fn run_quiet(argv: &[String], cwd: Option<&Path>) -> Res<(Option<i32>, String)> {
    let o = command(argv, cwd).stdin(Stdio::null()).output().map_err(|e| spawn_fail(&e, argv))?;
    Ok((o.status.code(), text(&o.stdout)))
}

/// The program for a build tool: `kind` is one of `cc`, `ld`, `objcopy`, `nm`, `nasm` (#393). Order: the env var
/// `H720_<KIND>` (`H720_CC`, `H720_LD`, `H720_OBJCOPY`, `H720_NM`, `H720_NASM`); on Windows the cross toolchain in
/// `H720_TOOLCHAIN` (default: the `toolchain\bin` beside the checkout, see `default_toolchain_dir`) as `<prefix>-<tool>.exe` for the prefixes `i686-elf-` and
/// `i386-elf-` (nasm: the NASM install under `%LOCALAPPDATA%\bin\NASM` or Program Files when it is not on PATH);
/// else the bare name (`gcc`, `ld`, `objcopy`, `nm`, `nasm`), the Linux default.
#[must_use]
pub fn tool(kind: &str) -> String {
    let env = format!("H720_{}", kind.to_ascii_uppercase());
    if let Ok(v) = std::env::var(&env)
        && !v.trim().is_empty()
    {
        return v;
    }
    let bare = if kind == "cc" { "gcc" } else { kind };
    if cfg!(windows) {
        if kind == "nasm" {
            if on_path("nasm") {
                return "nasm".to_owned();
            }
            let local = std::env::var("LOCALAPPDATA").map(|l| format!("{l}\\bin\\NASM\\nasm.exe")).unwrap_or_default();
            let found = [local.as_str(), "C:\\Program Files\\NASM\\nasm.exe"].into_iter().find(|p| !p.is_empty() && Path::new(p).is_file());
            return found.unwrap_or("nasm").to_owned();
        }
        let dir = std::env::var("H720_TOOLCHAIN").unwrap_or_else(|_| default_toolchain_dir());
        for prefix in ["i686-elf-", "i386-elf-"] {
            let f = Path::new(&dir).join(format!("{prefix}{bare}.exe"));
            if f.is_file() {
                return f.to_string_lossy().into_owned();
            }
        }
    }
    bare.to_owned()
}

/// `<project>\toolchain\bin`: the first parent of the current directory (then of this program) that holds one, which is the
/// project folder beside the checkout and its `wt` worktrees; `C:\h720\toolchain\bin` when none does.
fn default_toolchain_dir() -> String {
    let starts = [std::env::current_dir().ok(), std::env::current_exe().ok()];
    for start in starts.into_iter().flatten() {
        for a in start.ancestors() {
            let d = a.join("toolchain").join("bin");
            if d.join("i686-elf-gcc.exe").is_file() || d.join("i386-elf-gcc.exe").is_file() {
                return d.to_string_lossy().into_owned();
            }
        }
    }
    "C:\\h720\\toolchain\\bin".to_owned()
}

/// Whether `name` (with an executable extension on Windows) is a file in a directory of PATH.
fn on_path(name: &str) -> bool {
    let exts: &[&str] = if cfg!(windows) { &[".exe", ".cmd", ".bat"] } else { &[""] };
    std::env::var_os("PATH").is_some_and(|p| std::env::split_paths(&p).any(|d| exts.iter().any(|e| d.join(format!("{name}{e}")).is_file())))
}

/// `[tool(kind), args...]` as an owned argv.
#[must_use]
pub fn with_tool(kind: &str, args: &[&str]) -> Vec<String> {
    let mut v = vec![tool(kind)];
    v.extend(args.iter().map(|s| (*s).to_owned()));
    v
}

/// Owned argv from string slices.
#[must_use]
pub fn argv(a: &[&str]) -> Vec<String> {
    a.iter().map(|s| (*s).to_owned()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_shapes() {
        assert_eq!(hx(0x1d000), "1d000");
        assert_eq!(hx(-0x10), "-10");
        assert_eq!(repr("a'b"), "\"a'b\"");
        assert_eq!(repr_list(&argv(&["nasm", "-f"])), "['nasm', '-f']");
        let e = Fail::os(&io::Error::from_raw_os_error(2), "/x/base/defaultHaloCE.xbe");
        assert_eq!(e.msg, "FileNotFoundError: [Errno 2] No such file or directory: '/x/base/defaultHaloCE.xbe'");
        // a command that exits 1: `false` where it exists, `cmd /c exit 1` on Windows (no such binary there)
        let (fail, shown) = if cfg!(windows) { (argv(&["cmd", "/c", "exit 1"]), "['cmd', '/c', 'exit 1']") } else { (argv(&["false"]), "['false']") };
        let e = check_call(&fail, None).unwrap_err();
        assert_eq!(e.msg, format!("subprocess.CalledProcessError: Command '{shown}' returned non-zero exit status 1."));
        assert_eq!(check_call(&argv(&["no-such-tool-h720"]), None).unwrap_err().code, 1);
    }
}
