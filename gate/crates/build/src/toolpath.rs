//! The program for a build tool (#393), the one lookup: `build::proc::tool` re-exports it and the gate's cache key
//! (`gate/crates/gate/src/builds.rs`, #458) includes this very file, so the key names the compiler the build runs.

use std::path::{Path, PathBuf};

/// What the lookup reads from the machine; the tests give it a fake one.
struct Probe<'a> {
    var: &'a dyn Fn(&str) -> Option<String>,
    is_file: &'a dyn Fn(&Path) -> bool,
    on_path: &'a dyn Fn(&str) -> bool,
    /// the places a `toolchain\bin` is looked for above: the current directory, then this program
    starts: Vec<PathBuf>,
    windows: bool,
}

/// The program for a build tool: `kind` is one of `cc`, `ld`, `objcopy`, `nm`, `nasm` (#393). Order: the env var
/// `H720_<KIND>` (`H720_CC`, `H720_LD`, `H720_OBJCOPY`, `H720_NM`, `H720_NASM`); on Windows the cross toolchain in
/// `H720_TOOLCHAIN` (default: the `toolchain\bin` beside the checkout, see `default_toolchain_dir`) as `<prefix>-<tool>.exe` for the prefixes `i686-elf-` and
/// `i386-elf-` (nasm: the NASM install under `%LOCALAPPDATA%\bin\NASM` or Program Files when it is not on PATH);
/// else the bare name (`gcc`, `ld`, `objcopy`, `nm`, `nasm`), the Linux default.
#[must_use]
pub fn tool(kind: &str) -> String {
    let var = |k: &str| std::env::var(k).ok();
    let is_file = |p: &Path| p.is_file();
    let on_path = |n: &str| on_path(n);
    let starts = [std::env::current_dir().ok(), std::env::current_exe().ok()].into_iter().flatten().collect();
    resolve(kind, &Probe { var: &var, is_file: &is_file, on_path: &on_path, starts, windows: cfg!(windows) })
}

fn resolve(kind: &str, p: &Probe<'_>) -> String {
    if let Some(v) = (p.var)(&format!("H720_{}", kind.to_ascii_uppercase()))
        && !v.trim().is_empty()
    {
        return v;
    }
    let bare = if kind == "cc" { "gcc" } else { kind };
    if p.windows {
        if kind == "nasm" {
            if (p.on_path)("nasm") {
                return "nasm".to_owned();
            }
            let local = (p.var)("LOCALAPPDATA").map(|l| format!("{l}\\bin\\NASM\\nasm.exe")).unwrap_or_default();
            let found = [local.as_str(), "C:\\Program Files\\NASM\\nasm.exe"].into_iter().find(|f| !f.is_empty() && (p.is_file)(Path::new(f)));
            return found.unwrap_or("nasm").to_owned();
        }
        let dir = (p.var)("H720_TOOLCHAIN").unwrap_or_else(|| default_toolchain_dir(p));
        for prefix in ["i686-elf-", "i386-elf-"] {
            let f = Path::new(&dir).join(format!("{prefix}{bare}.exe"));
            if (p.is_file)(&f) {
                return f.to_string_lossy().into_owned();
            }
        }
    }
    bare.to_owned()
}

/// `<project>\toolchain\bin`: the first parent of the current directory (then of this program) that holds one, which is the
/// project folder beside the checkout and its `wt` worktrees; `C:\h720\toolchain\bin` when none does.
fn default_toolchain_dir(p: &Probe<'_>) -> String {
    for start in &p.starts {
        for a in start.ancestors() {
            let d = a.join("toolchain").join("bin");
            if (p.is_file)(&d.join("i686-elf-gcc.exe")) || (p.is_file)(&d.join("i386-elf-gcc.exe")) {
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::{BTreeSet, HashMap};

    fn run(kind: &str, env: &[(&str, &str)], files: &[&str], path: &[&str], starts: &[&str]) -> String {
        let env: HashMap<String, String> = env.iter().map(|(k, v)| ((*k).to_owned(), (*v).to_owned())).collect();
        let files: BTreeSet<PathBuf> = files.iter().map(PathBuf::from).collect();
        let var = |k: &str| env.get(k).cloned();
        let is_file = |f: &Path| files.contains(f);
        let on_path = |n: &str| path.contains(&n);
        let p = Probe { var: &var, is_file: &is_file, on_path: &on_path, starts: starts.iter().map(PathBuf::from).collect(), windows: true };
        resolve(kind, &p)
    }

    /// #458 round 3: each rule of the one lookup, pinned (the gate's cache key reads the same function).
    #[test]
    fn each_lookup_rule() {
        // the env var of the tool wins; an empty one does not
        assert_eq!(run("cc", &[("H720_CC", "mycc")], &[], &[], &[]), "mycc");
        assert_eq!(run("cc", &[("H720_CC", " ")], &[], &[], &[]), "gcc");
        // H720_TOOLCHAIN is the only directory looked in (no fallthrough to the ancestors)
        let tc = Path::new("T").join("i686-elf-gcc.exe").to_string_lossy().into_owned();
        assert_eq!(run("cc", &[("H720_TOOLCHAIN", "T")], &[&tc], &[], &[]), tc);
        let beside = Path::new("/p").join("toolchain").join("bin").join("i686-elf-gcc.exe").to_string_lossy().into_owned();
        assert_eq!(run("cc", &[("H720_TOOLCHAIN", "T")], &[&beside], &[], &["/p/wt"]), "gcc");
        // the i386 prefix is the second choice
        let i386 = Path::new("T").join("i386-elf-ld.exe").to_string_lossy().into_owned();
        assert_eq!(run("ld", &[("H720_TOOLCHAIN", "T")], &[&i386], &[], &[]), i386);
        // no variable: the first `toolchain/bin` above the current directory, then above this program
        let dir = Path::new("/p").join("toolchain").join("bin");
        let (gcc, ld) = (dir.join("i686-elf-gcc.exe"), dir.join("i686-elf-ld.exe"));
        let files = [gcc.to_str().unwrap(), ld.to_str().unwrap()];
        assert_eq!(run("ld", &[], &files, &[], &["/p/wt/458", "/q"]), ld.to_string_lossy());
        assert_eq!(run("ld", &[], &files, &[], &["/q/x", "/p/h720/gate.exe"]), ld.to_string_lossy(), "the exe ancestors are the second start");
        // none found: the bare name
        assert_eq!(run("nm", &[], &[], &[], &["/q"]), "nm");
        // nasm: PATH first, then %LOCALAPPDATA%\bin\NASM, then Program Files, else bare
        assert_eq!(run("nasm", &[("LOCALAPPDATA", "L")], &["L\\bin\\NASM\\nasm.exe"], &["nasm"], &[]), "nasm");
        assert_eq!(run("nasm", &[("LOCALAPPDATA", "L")], &["L\\bin\\NASM\\nasm.exe", "C:\\Program Files\\NASM\\nasm.exe"], &[], &[]), "L\\bin\\NASM\\nasm.exe");
        assert_eq!(run("nasm", &[("LOCALAPPDATA", "L")], &["C:\\Program Files\\NASM\\nasm.exe"], &[], &[]), "C:\\Program Files\\NASM\\nasm.exe");
        assert_eq!(run("nasm", &[], &[], &[], &[]), "nasm");
    }
}
