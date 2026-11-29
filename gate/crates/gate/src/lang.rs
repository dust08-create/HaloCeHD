//! `lang` (D-proc-81): host tooling is Rust, console code stays C. Checked on base...head without rename detection
//! (a rename is a delete plus an add), extensions compared case-insensitively:
//!
//! - an added file is deny-by-default: Rust (.rs, .toml), C / assembly / headers, a shell wrapper of at most 20 lines,
//!   or a listed data / document type; anything else fails (Python `.py*`, scripts, other languages, an
//!   extensionless file with a `#!` line, an unknown type); an added data or extensionless file outside docs/ and
//!   tests/fixtures/ whose lines read as code (`import `, `from x import`, `def `, `#!`, `function `) fails;
//! - tests/fixtures/ may hold data of any type, but not Python, a script or an executable file;
//! - a modified file must not newly gain the executable bit;
//! - a modified host script must not grow, per file. The one exception: lines added to a Python file under
//!   tests/host/ that appear word for word (whitespace aside) in a Python file deleted in the same range (moved tests);
//!   anything else needs an owner waiver on the ticket;
//! - any shell file over 20 lines fails, added or modified; an added line of a shell file, Makefile, `*.mk`, YAML,
//!   justfile, `CMake` file or package.json is judged bluntly, fail closed ([`judge_line`]): a backquote, or any
//!   expansion other than a plain `$VAR` the file assigns once to a clean literal, fails; after substitution and with
//!   quotes and backslashes removed, a python / pypy / ipython / jython substring anywhere on the line fails unless
//!   each is a call running a baselined .py given literally, and any interpreter call on anything else fails (inline
//!   code, `-c`, `-e`, `-`, a heredoc or piped stdin always fails); prose lines that name one fail too; so do any
//!   `<<`, a glob in a command word or one that could match an interpreter, and a comment naming an interpreter or an
//!   expansion; backslash-continued lines are joined and judged as one when any of them is added;
//! - every Python file in the tree is named in `gate/python_baseline.txt`, every name there still exists, and the
//!   baseline only shrinks: a name the merge-base baseline (or, before there was one, the merge-base tree's Python)
//!   lacks fails;
//! - an added file under the console source roots (`src`, `src/asm`, pinned, plus those the build pipeline names) is
//!   C, assembly, a header or data, and the pipeline must still name `src`;
//! - a file the check cannot read fails the check (never a count of 0).

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use crate::git;

/// The committed list of the Python files that predate D-proc-81 (generated from main).
pub const BASELINE: &str = "gate/python_baseline.txt";
/// The decision every failure cites.
pub const WHY: &str = "D-proc-81: host tooling is Rust (gate/), console code is C/asm";
/// A shell file at most this long is a wrapper, not tooling.
pub const SH_LINES: usize = 20;
/// Console source roots that hold whatever the pipeline says (the build compiles `src/` and nasm includes `src/asm`).
pub const PINNED_ROOTS: [&str; 2] = ["src", "src/asm"];

/// Interpreted languages other than Python and sh (all fail when added).
const SCRIPTS: [&str; 25] = [
    "ps1", "psm1", "psd1", "js", "mjs", "cjs", "jsx", "ts", "mts", "cts", "tsx", "rb", "pl", "pm", "lua", "bash", "zsh", "fish", "ksh",
    "csh", "bat", "cmd", "vbs", "php", "tcl",
];
/// What the console build compiles: C, headers, assembly and its includes (C is also the hot-path language of tests,
/// D-proc-70).
const CONSOLE_CODE: [&str; 5] = ["c", "h", "asm", "inc", "s"];
/// Plain data and documents (not a language).
const DATA: [&str; 26] = [
    "md", "txt", "tsv", "csv", "json", "jsonl", "yaml", "yml", "xml", "css", "svg", "png", "jpg", "jpeg", "gif", "bmp", "dds", "tga",
    "bin", "xbe", "map", "nm", "log", "lock", "diff", "patch",
];

fn ext(path: &str) -> String {
    let name = path.rsplit('/').next().unwrap_or(path);
    name.rfind('.').filter(|&i| i > 0).map_or_else(String::new, |i| name[i + 1..].to_ascii_lowercase())
}

fn shebang(text: &str) -> Option<&str> {
    text.lines().next().filter(|l| l.starts_with("#!"))
}

fn is_fixture(path: &str) -> bool {
    path.starts_with("tests/fixtures/")
}

/// What a file is, from its name and (for an extensionless file) its first line.
#[derive(Debug, PartialEq, Eq)]
enum Class {
    Python,
    Shell,
    Script(String),
    Rust,
    Console,
    Data,
    Other(String),
}

impl Class {
    fn host_script(&self) -> bool {
        matches!(self, Class::Python | Class::Shell | Class::Script(_))
    }
    fn shell(&self) -> bool {
        *self == Class::Shell || matches!(self, Class::Script(w) if w.starts_with('`') && w.contains("sh"))
    }
}

fn classify(path: &str, text: &str) -> Class {
    let e = ext(path);
    if e.starts_with("py") {
        return Class::Python;
    }
    match e.as_str() {
        "sh" => Class::Shell,
        "rs" | "toml" => Class::Rust,
        _ if SCRIPTS.contains(&e.as_str()) => Class::Script(format!(".{e}")),
        _ if CONSOLE_CODE.contains(&e.as_str()) => Class::Console,
        _ if DATA.contains(&e.as_str()) => Class::Data,
        "" => match shebang(text) {
            Some(l) if l.contains("python") => Class::Python,
            Some(l) => Class::Script(format!("`{l}`")),
            None => Class::Data,
        },
        _ => Class::Other(format!(".{e}")),
    }
}

/// The first line of a data file that reads as code, if any.
fn code_line(text: &str) -> Option<(usize, &str)> {
    static RE: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"^\s*(?:import\s+\S|from\s+\S+\s+import\s|def\s+\w+\s*\(|#!|function\s+\w)").expect("static regex")
    });
    text.lines().enumerate().find(|(_, l)| RE.is_match(l)).map(|(i, l)| (i + 1, l))
}

/// The code of a shell line: a `#` that starts a word outside quotes ends it (`echo "a #b"` keeps its `#b`).
fn shell_code(line: &str) -> &str {
    let (mut quote, mut escaped, mut prev_space) = (None::<char>, false, true);
    for (i, c) in line.char_indices() {
        if escaped {
            escaped = false;
        } else if let Some(q) = quote {
            if c == q {
                quote = None;
            } else if c == '\\' && q == '"' {
                escaped = true;
            }
        } else if c == '\\' {
            escaped = true;
        } else if c == '\'' || c == '"' {
            quote = Some(c);
        } else if c == '#' && prev_space {
            return &line[..i];
        }
        prev_space = c.is_whitespace() && quote.is_none();
    }
    line
}

/// Interpreter names: Python (python3, pypy3, ipython, jython, `$PY`, `${PYTHON}`, make's `$(PYTHON)` ...) and the
/// other script languages.
static INTERP: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
    regex::Regex::new(
        r"(?i)^(?:python[0-9.]*|pypy[0-9.]*|ipython[0-9.]*|jython[0-9.]*|py|node|nodejs|perl|ruby|php|lua|luajit|deno|bun|pwsh|powershell|tclsh|\$[{(]?py[a-z0-9_]*[})]?|\$[{(]?python[a-z0-9_]*[})]?)$",
    )
    .expect("static regex")
});

/// Whether a word names an interpreter (a path's last part counts: `/usr/bin/python3`; make's `@` / `-` / `+`
/// recipe prefixes do not hide it).
fn is_interpreter(w: &str) -> bool {
    let w = w.trim_start_matches(['@', '+']);
    INTERP.is_match(w.rsplit('/').next().unwrap_or(w))
}

/// The words of a shell command as the shell sees them: split at unquoted whitespace, quotes and backslashes removed
/// inside a word (`"python"3`, `py\thon3` and `pyth''on3` are all `python3`).
fn shell_words(command: &str) -> Vec<String> {
    let (mut words, mut cur, mut quote, mut escaped, mut any) = (Vec::new(), String::new(), None::<char>, false, false);
    for c in command.chars() {
        if escaped {
            cur.push(c);
            escaped = false;
        } else if c == '\\' && quote != Some('\'') {
            escaped = true;
            any = true;
        } else if let Some(q) = quote {
            if c == q {
                quote = None;
            } else {
                cur.push(c);
            }
        } else if c == '\'' || c == '"' {
            quote = Some(c);
            any = true;
        } else if c.is_whitespace() {
            if any || !cur.is_empty() {
                words.push(std::mem::take(&mut cur));
            }
            any = false;
        } else {
            cur.push(c);
        }
    }
    if any || !cur.is_empty() {
        words.push(cur);
    }
    words
}

/// Commands that run the command after them (their options and, for `env`, assignments skipped).
const WRAPPERS: [&str; 12] = ["timeout", "nohup", "env", "xargs", "exec", "time", "nice", "sudo", "command", "builtin", "stdbuf", "ionice"];

/// Whether a file runs command lines although it is no shell script: a Makefile (`Makefile`, `GNUmakefile`, `*.mk`),
/// a CI / YAML file (`*.yml`, `*.yaml`), a justfile, `CMakeLists.txt` / `*.cmake` or a `package.json`.
fn runs_commands(path: &str) -> bool {
    let name = path.rsplit('/').next().unwrap_or(path);
    matches!(name, "Makefile" | "makefile" | "GNUmakefile" | "justfile" | "Justfile" | ".justfile" | "CMakeLists.txt" | "package.json")
        || matches!(ext(path).as_str(), "mk" | "yml" | "yaml" | "just" | "cmake")
}

/// Python-family interpreter names, matched anywhere in a de-quoted line (`bash -c 'python3 -c 1'`, `shell: python
/// {0}`, `["python3", "-c"]`).
static PY_FAMILY: std::sync::LazyLock<regex::Regex> =
    std::sync::LazyLock::new(|| regex::Regex::new(r"(?i)(?:i?python|pypy|jython)").expect("static regex"));

/// A line with its quotes and backslashes removed (an escaped character kept).
fn flatten(line: &str) -> String {
    let (mut out, mut escaped) = (String::new(), false);
    for c in line.chars() {
        if escaped {
            out.push(c);
            escaped = false;
        } else if c == '\\' {
            escaped = true;
        } else if c != '\'' && c != '"' {
            out.push(c);
        }
    }
    out
}

/// The literal value of `NAME` when the file assigns it exactly once (`NAME=v`, `export` / `local` / `readonly` /
/// `declare` allowed), with no expansion in it and no interpreter in it; None otherwise.
fn literal_value(file: &str, name: &str) -> Option<String> {
    let values: Vec<String> = file
        .lines()
        .map(|l| flatten(shell_code(l)))
        .filter_map(|l| {
            let mut t = l.trim();
            for kw in ["export ", "local ", "readonly ", "declare "] {
                t = t.strip_prefix(kw).map_or(t, str::trim_start);
            }
            t.strip_prefix(name)?.strip_prefix('=').map(|v| v.split([' ', '\t', ';']).next().unwrap_or("").to_owned())
        })
        .collect();
    let [v] = values.as_slice() else { return None };
    let clean = !v.contains(['$', '`']) && !PY_FAMILY.is_match(v) && !v.split(['/', ':']).any(is_interpreter);
    clean.then(|| v.clone())
}

/// The logical lines of a command file: a physical line whose code ends in an unescaped backslash continues on the
/// next (the backslash and newline dropped, as the shell does). Each is (first line index, joined text, whether any
/// physical line of it is in `fresh`).
fn logical_lines(text: &str, fresh: &[&str]) -> Vec<(usize, String, bool)> {
    let mut out: Vec<(usize, String, bool)> = Vec::new();
    let mut open = false;
    for (i, l) in text.lines().enumerate() {
        let code = shell_code(l);
        let cont = (code.len() - code.trim_end_matches('\\').len()) % 2 == 1;
        let piece = if cont { &code[..code.len() - 1] } else { l };
        let added = fresh.contains(&l);
        match out.last_mut() {
            Some(last) if open => {
                last.1.push_str(piece);
                last.2 |= added;
            }
            _ => out.push((i, piece.to_owned(), added)),
        }
        open = cont;
    }
    out
}

/// Whether a word holds a shell glob (`?`, `*`, `[`, or a brace list `{a,b}` / `{1..3}`).
fn has_glob(w: &str) -> bool {
    w.contains(['?', '*', '[']) || (w.contains('{') && (w.contains(',') || w.contains("..")))
}

/// Whether a glob word's last path part could expand to an interpreter name (`pyth?n3`, `py*`, `n[o]de`, `*`).
fn glob_matches_interpreter(w: &str) -> bool {
    const NAMES: [&str; 22] = [
        "python",
        "python2",
        "python3",
        "python3.12",
        "pypy",
        "pypy3",
        "ipython",
        "ipython3",
        "jython",
        "py",
        "node",
        "nodejs",
        "perl",
        "ruby",
        "php",
        "lua",
        "luajit",
        "deno",
        "bun",
        "pwsh",
        "powershell",
        "tclsh",
    ];
    let last = w.rsplit('/').next().unwrap_or(w);
    let (mut re, mut chars) = (String::from("(?i)^"), last.chars());
    while let Some(c) = chars.next() {
        match c {
            '*' => re.push_str(".*"),
            '?' => re.push('.'),
            '[' => {
                chars.by_ref().find(|&c| c == ']');
                re.push('.');
            }
            '{' => {
                chars.by_ref().find(|&c| c == '}');
                re.push_str(".*");
            }
            c => re.push_str(&regex::escape(&c.to_string())),
        }
    }
    re.push('$');
    regex::Regex::new(&re).map_or(true, |r| NAMES.iter().any(|n| r.is_match(n)))
}

/// D-proc-81, blunt and fail closed: why an added command line (shell, other host script, Makefile, YAML ...) is
/// refused, or nothing. Every `$NAME` / `${NAME}` must be a name the file assigns once to a literal that passes (it is
/// substituted); any other expansion (`$(...)`, backquotes, `${X:-y}`, `$@`, `$1` ...) fails. On the de-quoted,
/// expanded line, a Python-family name anywhere fails unless every one is an interpreter word that runs a baselined
/// .py given literally; any other interpreter call fails as [`interpreter_calls`] finds it.
fn judge_line(line: &str, file: &str, baseline: &BTreeSet<String>, ran: &dyn Fn(&str) -> bool) -> Vec<String> {
    static VAR: std::sync::LazyLock<regex::Regex> =
        std::sync::LazyLock::new(|| regex::Regex::new(r"^\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))").expect("static regex"));
    let code = shell_code(line);
    let mut why = Vec::new();
    if code.contains('`') {
        why.push("a backquote command substitution".to_owned());
    }
    if line.contains("<<") {
        why.push("a heredoc or here-string (<<)".to_owned());
    }
    // a `#` may sit inside a string that spans lines, so a comment gets no cover either
    let comment = &line[code.len()..];
    if comment.contains(['$', '`'])
        || PY_FAMILY.is_match(comment)
        || comment.split(|c: char| !(c.is_alphanumeric() || c == '.')).any(is_interpreter)
    {
        why.push("a comment that names an interpreter or an expansion".to_owned());
    }
    let mut flat = flatten(code);
    let mut raw = code.to_owned();
    let mut seen = BTreeSet::new();
    for (i, _) in flat.match_indices('$') {
        match VAR.captures(&flat[i..]) {
            Some(c) => {
                let name = c.get(1).or_else(|| c.get(2)).map_or("", |m| m.as_str()).to_owned();
                if literal_value(file, &name).is_none() {
                    why.push(format!("${name} is not a name the file assigns once to a plain literal"));
                }
                seen.insert(name);
            }
            None => why.push(format!("an expansion ({}) that could form a command", flat[i..].chars().take(4).collect::<String>())),
        }
    }
    for name in &seen {
        if let Some(v) = literal_value(file, name) {
            for form in [format!("${{{name}}}"), format!("${name}")] {
                flat = flat.replace(&form, &v);
                raw = raw.replace(&form, &v);
            }
        }
    }
    if let Some(w) =
        flat.split(|c: char| c.is_whitespace() || "=:;|&()<>,".contains(c)).find(|w| has_glob(w) && glob_matches_interpreter(w))
    {
        why.push(format!("a glob ({w}) that could expand to an interpreter"));
    }
    let calls = interpreter_calls(&raw);
    let mut py_ok = 0;
    for (word, call) in &calls {
        match call {
            Err(e) => why.push(format!("runs an interpreter on {e}")),
            Ok(t) if !(Path::new(t).extension().is_some_and(|e| e.eq_ignore_ascii_case("py")) && baseline.contains(t)) => {
                why.push(format!("runs an interpreter on {t}, not a baselined .py"));
            }
            Ok(_) => py_ok += usize::from(PY_FAMILY.is_match(word)),
        }
    }
    if PY_FAMILY.find_iter(&flat).count() > py_ok {
        why.push("names a Python interpreter other than as running a baselined .py".to_owned());
    }
    why.extend(made_runs(&raw, ran));
    why
}

/// The command word of a shell command's words: after a YAML list item / key, assignments and wrappers (`timeout 5`,
/// `env X=1`, `sudo -u me` ...) and their options; its index.
fn command_word(words: &[String]) -> Option<usize> {
    let is_assignment = |w: &str| {
        w.split_once('=').is_some_and(|(name, _)| {
            !name.is_empty()
                && name.chars().all(|c| c == '_' || c.is_ascii_alphanumeric())
                && !name.starts_with(|c: char| c.is_ascii_digit())
        })
    };
    let mut at = 0;
    while words.get(at).is_some_and(|w| w == "-" || (w.ends_with(':') && !w.contains('='))) {
        at += 1;
    }
    while at < words.len() {
        let w = words[at].as_str();
        let option = at > 0 && WRAPPERS.contains(&words[at - 1].as_str()) && (w.starts_with('-') || w.parse::<f64>().is_ok());
        if !(is_assignment(w) || option || WRAPPERS.contains(&w)) {
            break;
        }
        at += 1;
    }
    (at < words.len()).then_some(at)
}

/// 048g review follow-up (a): a line that makes something it then runs. Refused: `chmod` setting an execute bit, a
/// `\x` / `\u` / octal escape (`printf` and `echo -e` spell any command with one, `\x70ython3`), and running a path
/// that is not a tracked file of the tree (`ran`): a command word with a `/` (`/tmp/x`, `./out/run`) or the script of
/// `sh` / `bash` / `dash` / `zsh` / `ksh` / `source` / `.`.
fn made_runs(raw: &str, ran: &dyn Fn(&str) -> bool) -> Vec<String> {
    static ESCAPE: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"\\(?:x[0-9A-Fa-f]|u[0-9A-Fa-f]|U[0-9A-Fa-f]|0[0-7]|[1-7][0-7]{2})").expect("static regex")
    });
    let mut why = Vec::new();
    if let Some(m) = ESCAPE.find(raw) {
        why.push(format!("holds the escape {} (printf / echo -e can spell a command with it)", m.as_str()));
    }
    let last = |w: &str| w.rsplit('/').next().unwrap_or(w).to_owned();
    // the commands, cut at `;` `|` `&` `(` `)` and backquotes outside quotes (a sed `\(a\)` is one word)
    let (mut commands, mut cur, mut quote, mut escaped) = (Vec::new(), String::new(), None::<char>, false);
    for c in shell_code(raw).chars() {
        if escaped {
            escaped = false;
        } else if c == '\\' && quote != Some('\'') {
            escaped = true;
        } else if let Some(q) = quote {
            if c == q {
                quote = None;
            }
        } else if c == '\'' || c == '"' {
            quote = Some(c);
        } else if ";|&()`".contains(c) {
            commands.push(std::mem::take(&mut cur));
            continue;
        }
        cur.push(c);
    }
    commands.push(cur);
    for command in &commands {
        let words = shell_words(command);
        if let Some(i) = words.iter().position(|w| last(w) == "chmod") {
            // the mode: the first word after the options; octal with an odd digit, or a symbolic `+x` / `=x`
            let exec = words[i + 1..].iter().find(|w| !w.starts_with('-')).is_some_and(|m| {
                let octal = !m.is_empty() && m.bytes().all(|b| (b'0'..=b'7').contains(&b));
                if octal { m.bytes().any(|b| (b - b'0') % 2 == 1) } else { m.split(',').any(|c| c.contains(['+', '=']) && c.contains('x')) }
            });
            if exec {
                why.push(format!("marks a file executable ({})", words[i..].join(" ")));
            }
        }
        let Some(at) = command_word(&words) else { continue };
        let cw = words[at].as_str();
        let script = if matches!(last(cw).as_str(), "sh" | "bash" | "dash" | "zsh" | "ksh" | "source" | ".") {
            words[at + 1..].iter().find(|w| !w.starts_with('-')).filter(|_| !words[at + 1..].iter().any(|w| w == "-c")).map(String::as_str)
        } else {
            None
        };
        for target in [Some(cw).filter(|w| w.contains('/')), script].into_iter().flatten() {
            if !ran(target) {
                why.push(format!("runs {target}, a path that is not a tracked file"));
            }
        }
    }
    why
}

/// Every interpreter call on a shell line: `Ok(target)` (a script file) or `Err(why)` (inline code, stdin, a module, no
/// target, an interpreter stored in a variable). The line is cut into commands at `;`, `|`, `&`, `(`, `)` and
/// backquotes, and an interpreter word anywhere in a command is a call, whatever precedes it (`timeout 5`, `nohup`,
/// `xargs`, `env X=1` ...); so is `NAME=python3` (the variable runs it later). Only a command that starts with `echo` /
/// `printf` prints its words instead of running them; a `#` word outside quotes ends the line.
fn interpreter_calls(line: &str) -> Vec<(String, Result<String, &'static str>)> {
    let line = shell_code(line);
    let mut calls = Vec::new();
    for command in line.split([';', '|', '&', '(', ')', '`']) {
        let owned = shell_words(command);
        let mut words: Vec<&str> = owned.iter().map(String::as_str).collect();
        // a YAML list item or key (`- run: python3 ...`) is no command word
        while words.first().is_some_and(|w| *w == "-" || (w.ends_with(':') && !w.contains('='))) {
            words.remove(0);
        }
        let is_assignment = |w: &str| {
            w.split_once('=').is_some_and(|(name, _)| {
                !name.is_empty()
                    && name.chars().all(|c| c == '_' || c.is_ascii_alphanumeric())
                    && !name.starts_with(|c: char| c.is_ascii_digit())
            })
        };
        // the command word: after assignments and wrappers (`timeout 5`, `env X=1`, `nohup` ...) and their options
        let mut at = 0;
        while at < words.len() {
            let w = words[at];
            let option = at > 0 && WRAPPERS.contains(&words[at - 1]) && (w.starts_with('-') || w.parse::<f64>().is_ok());
            if !(is_assignment(w) || option || WRAPPERS.contains(&w)) {
                break;
            }
            at += 1;
        }
        let command_word = words.get(at).copied();
        // a word that starts with `[` is the test command or a YAML / JSON list (`judge_line` still matches its glob against interpreters)
        if command_word.is_some_and(|w| has_glob(w) && !w.starts_with('[')) {
            calls.push((String::new(), Err("a glob in the command word (it may expand to one)")));
        }
        if command_word.is_some_and(|w| matches!(w, "echo" | "printf")) {
            continue;
        }
        // a command named through an expansion (`${P}on3`, `$(which python3)`, `"$X"`) cannot be resolved here
        if command_word.is_some_and(|w| w.contains('$') && !is_interpreter(w)) {
            calls.push((String::new(), Err("a command named through a variable or substitution")));
        }
        let assigned = |w: &&str| {
            w.split_once('=').is_some_and(|(_, value)| {
                is_assignment(w)
                    && (is_interpreter(value)
                        || value
                            .split(|c: char| !(c.is_alphanumeric() || matches!(c, '.' | '_' | '/')))
                            .any(|p| !p.is_empty() && is_interpreter(p)))
            })
        };
        if words.iter().any(assigned) {
            calls.push((String::new(), Err("a variable (NAME=interpreter)")));
        }
        let Some(at) = words.iter().position(|w| is_interpreter(w)) else { continue };
        let rest = &words[at + 1..];
        if rest.iter().any(|w| w.starts_with("<<") || w.starts_with("<(")) {
            calls.push((words[at].to_owned(), Err("heredoc or process substitution")));
            continue;
        }
        let mut call = Err("no script target (stdin)");
        for t in rest {
            match *t {
                "" => {}
                "-" => call = Err("stdin"),
                t if t.starts_with('<') => call = Err("stdin redirect"),
                t if t.starts_with("-c") || t.starts_with("-e") || t.starts_with("-E") || t.eq_ignore_ascii_case("-command") => {
                    call = Err("inline code");
                }
                t if t.starts_with("-m") => call = Err("a module"),
                t if t.starts_with('-') => continue,
                t if t.starts_with('>') || t.starts_with("2>") => continue,
                t => call = Ok(t.trim_start_matches("./").to_owned()),
            }
            break;
        }
        calls.push((words[at].to_owned(), call));
    }
    calls
}
/// The console source roots: the first path segment of every C or assembly path literal in the build pipeline
/// (the Rust build crate since 048h: `"src/hal/rt.c"`, `"src/halo720.asm"` ...), so a new source tree the build
/// starts to compile is covered too. The check adds [`PINNED_ROOTS`] and fails when this no longer holds `src`.
#[must_use]
pub fn console_roots(pipeline: &[Option<String>]) -> BTreeSet<String> {
    let lit = regex::Regex::new(r#"['"]([A-Za-z0-9_][\w./-]*)\.(?:c|asm|h)['"]"#).expect("static regex");
    pipeline
        .iter()
        .flatten()
        .flat_map(|t| lit.captures_iter(t).map(|c| c[1].to_owned()).collect::<Vec<_>>())
        .filter_map(|p| p.split_once('/').map(|(r, _)| r.to_owned()))
        .collect()
}

/// The facts the verdict needs, gathered from git (or a test).
pub struct Facts<'a> {
    /// `git diff --name-status --no-renames base...head`: (status letter, path)
    pub changes: &'a [(char, String)],
    /// every file tracked at head
    pub tracked: &'a BTreeSet<String>,
    /// the files tracked at head with the executable bit
    pub exec: &'a BTreeSet<String>,
    /// every file tracked at the merge base
    pub base_tracked: &'a BTreeSet<String>,
    /// the files tracked at the merge base with the executable bit
    pub base_exec: &'a BTreeSet<String>,
    /// `gate/python_baseline.txt` at head (None: missing)
    pub baseline: Option<&'a str>,
    /// a file's text at head; an error fails the check
    pub head: &'a dyn Fn(&str) -> Result<String, String>,
    /// a file's text at the merge base (None: absent there)
    pub base: &'a dyn Fn(&str) -> Option<String>,
    /// the roots the build pipeline names (see [`console_roots`])
    pub derived_roots: &'a BTreeSet<String>,
}

/// The baseline file names (one path per line; blank lines and `#` comments ignored).
#[must_use]
pub fn baseline_names(text: &str) -> BTreeSet<String> {
    text.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).map(str::to_owned).collect()
}

fn count(text: &str) -> usize {
    text.lines().count()
}

/// The non-whitespace bytes of a text (a script grows when its code does, however the lines are packed).
fn code_bytes(text: &str) -> usize {
    text.bytes().filter(|b| !b.is_ascii_whitespace()).count()
}

/// A line with all whitespace removed (the "word for word" comparison of moved test lines).
fn squash(l: &str) -> String {
    l.split_whitespace().collect()
}

/// The lines of `new` that `old` does not account for (multiset difference), blank lines skipped.
fn added_lines<'t>(old: &str, new: &'t str) -> Vec<&'t str> {
    let mut have: BTreeMap<&str, usize> = BTreeMap::new();
    for l in old.lines() {
        *have.entry(l).or_default() += 1;
    }
    new.lines()
        .filter(|l| {
            if let Some(n) = have.get_mut(*l).filter(|n| **n > 0) {
                *n -= 1;
                false
            } else {
                !l.trim().is_empty()
            }
        })
        .collect()
}

/// Every violation, one line each.
#[must_use]
#[allow(clippy::too_many_lines)]
pub fn violations(f: &Facts) -> Vec<String> {
    let mut out = Vec::new();
    let Some(baseline) = f.baseline.map(baseline_names) else {
        return vec![format!("{BASELINE} missing")];
    };
    if !f.derived_roots.contains("src") {
        out.push("the build pipeline no longer names src/ as console source: the console roots cannot be derived".into());
    }
    // the baseline only shrinks
    match (f.base)(BASELINE) {
        Some(old) => {
            let old = baseline_names(&old);
            for p in baseline.iter().filter(|p| !old.contains(*p)) {
                out.push(format!("{BASELINE} gained {p}: the baseline only shrinks (port the file to Rust instead)"));
            }
        }
        None => {
            for p in
                baseline.iter().filter(|p| !f.base_tracked.contains(*p) || (f.base)(p).is_none_or(|t| classify(p, &t) != Class::Python))
            {
                out.push(format!("{BASELINE} names {p}, which was no Python file at the merge base: the baseline only shrinks"));
            }
        }
    }
    let roots: BTreeSet<&str> = f.derived_roots.iter().map(String::as_str).chain(PINNED_ROOTS).collect();
    let under_root = |p: &str| roots.iter().any(|r| p.starts_with(&format!("{r}/")));
    let read = |p: &str, out: &mut Vec<String>| -> Option<String> {
        match (f.head)(p) {
            Ok(t) => Some(t),
            Err(e) => {
                out.push(format!("cannot read {p} at head: {e}"));
                None
            }
        }
    };
    // the lines of Python files this range deletes (moved tests may reappear under tests/host/)
    // a multiset: each deleted line pays for at most one added line, across the whole range
    let mut deleted_python: BTreeMap<String, usize> = BTreeMap::new();
    for (status, path) in f.changes.iter().filter(|(s, _)| *s == 'D') {
        match (f.base)(path) {
            Some(old) if classify(path, &old) == Class::Python => {
                for l in old.lines().map(squash).filter(|l| !l.is_empty()) {
                    *deleted_python.entry(l).or_default() += 1;
                }
            }
            Some(_) => {}
            None => out.push(format!("cannot read {path} at the merge base ({status})")),
        }
    }
    let mut texts: BTreeMap<&str, String> = BTreeMap::new();
    for (status, path) in f.changes {
        let p = path.as_str();
        if *status == 'D' {
            continue;
        }
        let Some(text) = read(p, &mut out) else { continue };
        let class = classify(p, &text);
        let exec = f.exec.contains(p);
        let lines = count(&text);
        let old = if *status == 'A' { None } else { (f.base)(p) };
        if *status != 'A' && old.is_none() {
            out.push(format!("cannot read {p} at the merge base ({status})"));
        }
        if *status != 'A' && exec && !f.base_exec.contains(p) {
            out.push(format!("{p} newly gained the executable bit"));
        }
        if *status == 'A' {
            if is_fixture(p) {
                if class.host_script() || exec {
                    out.push(format!("fixture {p} is a script or executable, not data (tests/fixtures holds data only)"));
                }
            } else {
                match &class {
                    Class::Python => out.push(format!("new Python file {p} (port it to Rust under gate/)")),
                    Class::Script(what) => out.push(format!("new host script {p} ({what}; host tooling is Rust under gate/)")),
                    Class::Other(what) => {
                        out.push(format!(
                            "new file {p} of an unlisted type ({what}): host tooling is Rust, add a data type to lang.rs DATA"
                        ));
                    }
                    Class::Data if !p.starts_with("docs/") => {
                        if let Some((n, l)) = code_line(&text) {
                            out.push(format!("new data file {p}:{n} reads as code ({}): host tooling is Rust", l.trim()));
                        }
                    }
                    _ => {}
                }
                if exec && matches!(class, Class::Data) {
                    out.push(format!("new executable {p} is not a listed script or data file"));
                }
            }
            if under_root(p) && !matches!(class, Class::Console | Class::Data) {
                out.push(format!("new console file {p} is not C, assembly or a header ({})", ext(p)));
            }
        }
        if class.host_script()
            && let Some(before) = old.as_deref()
            && (count(before) < lines || code_bytes(before) < code_bytes(&text))
        {
            // moved tests: every added line consumes one matching deleted line
            let mut pool = deleted_python.clone();
            let moved = class == Class::Python
                && p.starts_with("tests/host/")
                && added_lines(before, &text).iter().all(|l| pool.get_mut(&squash(l)).filter(|n| **n > 0).map(|n| *n -= 1).is_some());
            if moved {
                deleted_python = pool;
            } else {
                out.push(format!(
                    "host script {p} grew from {} to {lines} lines, {} to {} non-whitespace bytes (existing scripts only shrink; \
                     moved tests under tests/host/ must match a deleted Python file word for word; else an owner waiver)",
                    count(before),
                    code_bytes(before),
                    code_bytes(&text)
                ));
            }
        }
        if class.shell() && lines > SH_LINES {
            out.push(format!("shell file {p}: {lines} lines, over the {SH_LINES}-line wrapper cap (host tooling is Rust under gate/)"));
        }
        // shell files, other non-Python host scripts, Makefiles, YAML, justfiles, CMake and package.json: every
        // added line is judged by `judge_line` (lines already there are not re-judged, so existing ones may only go)
        if class.shell() || matches!(class, Class::Script(_)) || runs_commands(p) {
            let fresh = added_lines(old.as_deref().unwrap_or(""), &text);
            // a path a line runs: a tracked file, from the root or from the file's directory
            let dir = p.rfind('/').map_or("", |i| &p[..i]);
            let ran = |t: &str| {
                let t = t.trim_start_matches("./");
                !t.starts_with('/') && (f.tracked.contains(t) || f.tracked.contains(&format!("{dir}/{t}")))
            };
            for (i, l, added) in logical_lines(&text, &fresh) {
                if !added {
                    continue;
                }
                for why in judge_line(&l, &text, &baseline, &ran) {
                    out.push(format!("{p}:{}: shell line {why}: {}", i + 1, l.trim()));
                }
            }
        }
        texts.insert(p, text);
    }
    // every Python file in the tree (by extension, or an extensionless file whose #! names python)
    let mut head_py: BTreeSet<&str> = BTreeSet::new();
    for p in f.tracked {
        let e = ext(p);
        if e.starts_with("py") {
            head_py.insert(p);
        } else if e.is_empty() {
            let text = match texts.get(p.as_str()) {
                Some(t) => Some(t.clone()),
                None => read(p, &mut out),
            };
            if text.is_some_and(|t| classify(p, &t) == Class::Python) {
                head_py.insert(p);
            }
        }
    }
    for p in head_py.iter().filter(|p| !baseline.contains(**p)) {
        if !out.iter().any(|o| o.contains(*p)) {
            out.push(format!("Python file {p} is not in {BASELINE}"));
        }
    }
    for p in baseline.iter().filter(|p| !head_py.contains(p.as_str())) {
        out.push(format!("{BASELINE} names {p}, which is gone: drop the line"));
    }
    out
}

fn ls_tree(root: &Path, rev: &str) -> Result<(BTreeSet<String>, BTreeSet<String>), String> {
    let listing = git::git(root, &["ls-tree", "-r", rev])?;
    let mut tracked = BTreeSet::new();
    let mut exec = BTreeSet::new();
    for l in listing.lines() {
        let Some((meta, path)) = l.split_once('\t') else { return Err(format!("git ls-tree {rev}: unexpected line {l}")) };
        if meta.starts_with("100755") {
            exec.insert(path.to_owned());
        }
        tracked.insert(path.to_owned());
    }
    Ok((tracked, exec))
}

/// The `lang` check on `merge_base...head`: (ok, one-line note, the violations).
///
/// # Errors
/// git fails.
pub fn run(root: &Path, merge_base: &str, head: &str, pipeline: &[Option<String>]) -> Result<(bool, String, Vec<String>), String> {
    let diff = git::git(root, &["diff", "--name-status", "--no-renames", &format!("{merge_base}...{head}")])?;
    let changes: Vec<(char, String)> =
        diff.lines().filter_map(|l| l.split_once('\t').map(|(s, p)| (s.chars().next().unwrap_or(' '), p.to_owned()))).collect();
    let (tracked, exec) = ls_tree(root, head)?;
    let (base_tracked, base_exec) = ls_tree(root, merge_base)?;
    let baseline = git::show(root, head, BASELINE);
    let at_head = |p: &str| git::show(root, head, p).ok_or_else(|| format!("git show {head}:{p} failed"));
    let at_base = |p: &str| git::show(root, merge_base, p);
    let derived = console_roots(pipeline);
    let v = violations(&Facts {
        changes: &changes,
        tracked: &tracked,
        exec: &exec,
        base_tracked: &base_tracked,
        base_exec: &base_exec,
        baseline: baseline.as_deref(),
        head: &at_head,
        base: &at_base,
        derived_roots: &derived,
    });
    let note = match v.first() {
        None => format!(
            "no new Python or host script, none grew; {} baseline Python file(s); console roots {} ({WHY})",
            baseline.as_deref().map_or(0, |b| baseline_names(b).len()),
            derived.iter().map(String::as_str).chain(PINNED_ROOTS).collect::<BTreeSet<_>>().into_iter().collect::<Vec<_>>().join(",")
        ),
        Some(first) => format!("{first}{} ({WHY})", if v.len() > 1 { format!(" (+{} more)", v.len() - 1) } else { String::new() }),
    };
    Ok((v.is_empty(), note, v))
}
#[cfg(test)]
mod tests {
    use super::*;

    /// A synthetic range: `head` files (path, text), `base` files, the changes, executable paths and the baseline.
    struct Range {
        head: Vec<(&'static str, String)>,
        base: Vec<(&'static str, String)>,
        changes: Vec<(char, &'static str)>,
        exec: Vec<&'static str>,
        base_exec: Vec<&'static str>,
        baseline: String,
        pipeline: String,
        unreadable: Vec<&'static str>,
    }

    fn lines(n: usize) -> String {
        (0..n).fold(String::new(), |mut s, i| {
            s.push_str("echo ");
            s.push_str(&i.to_string());
            s.push('\n');
            s
        })
    }

    const BASE_LIST: &str = "tools/build.py\ntools/hw.py\n";

    /// The tree every test starts from: two baselined Python files, a short wrapper and the baseline itself.
    fn range() -> Range {
        let files = || {
            vec![
                ("tools/build.py", lines(10)),
                ("tools/hw.py", lines(10)),
                ("tools/run.sh", format!("# {}\n{}", "x".repeat(200), lines(4))),
            ]
        };
        let mut base = files();
        base.push((BASELINE, BASE_LIST.into()));
        Range {
            head: files(),
            base,
            changes: vec![],
            exec: vec![],
            base_exec: vec![],
            baseline: BASE_LIST.into(),
            pipeline: "LAYER_SRC = ['src/hal/rt.c']\n# nasm 'src/halo720.asm'".into(),
            unreadable: vec![],
        }
    }

    impl Range {
        fn add(mut self, path: &'static str, text: impl Into<String>) -> Self {
            self.head.retain(|(p, _)| *p != path);
            self.head.push((path, text.into()));
            self.changes.push(('A', path));
            self
        }
        fn modify(mut self, path: &'static str, text: impl Into<String>) -> Self {
            self.head.retain(|(p, _)| *p != path);
            self.head.push((path, text.into()));
            self.changes.push(('M', path));
            self
        }
        fn delete(mut self, path: &'static str) -> Self {
            self.head.retain(|(p, _)| *p != path);
            self.changes.push(('D', path));
            self
        }
        fn existing(mut self, path: &'static str, text: impl Into<String>) -> Self {
            let t = text.into();
            self.base.push((path, t.clone()));
            self.head.push((path, t));
            self
        }
        fn check(&self) -> Vec<String> {
            let set = |v: &[&'static str]| v.iter().map(|p| (*p).to_owned()).collect::<BTreeSet<String>>();
            let changes: Vec<(char, String)> = self.changes.iter().map(|(s, p)| (*s, (*p).to_owned())).collect();
            let tracked: BTreeSet<String> = self.head.iter().map(|(p, _)| (*p).to_owned()).collect();
            let base_tracked: BTreeSet<String> = self.base.iter().map(|(p, _)| (*p).to_owned()).collect();
            let head = |p: &str| {
                if self.unreadable.contains(&p) {
                    return Err("git show failed".to_owned());
                }
                self.head.iter().find(|(q, _)| *q == p).map(|(_, t)| t.clone()).ok_or_else(|| format!("{p} absent"))
            };
            let base = |p: &str| self.base.iter().find(|(q, _)| *q == p).map(|(_, t)| t.clone());
            let roots = console_roots(&[Some(self.pipeline.clone())]);
            violations(&Facts {
                changes: &changes,
                tracked: &tracked,
                exec: &set(&self.exec),
                base_tracked: &base_tracked,
                base_exec: &set(&self.base_exec),
                baseline: Some(&self.baseline),
                head: &head,
                base: &base,
                derived_roots: &roots,
            })
        }
    }

    fn fails(r: &Range, needle: &str) {
        let v = r.check();
        assert!(v.iter().any(|l| l.contains(needle)), "expected '{needle}' in {v:?}");
    }

    fn passes(r: &Range) {
        let v = r.check();
        assert!(v.is_empty(), "{v:?}");
    }

    #[test]
    fn roots_come_from_the_pipeline() {
        let r = console_roots(&[Some("FEATURE_SRC = ['src/features/shadows.c']\nX = 'lib/x.asm'".into()), None]);
        assert_eq!(r, BTreeSet::from(["lib".to_string(), "src".to_string()]));
        assert!(console_roots(&[]).is_empty());
    }

    #[test]
    fn clean_range_passes() {
        passes(
            &range()
                .modify("tools/hw.py", lines(8))
                .add("src/hal/new.c", "int x;\n")
                .add("src/x.h", "")
                .add("gate/crates/x/src/lib.rs", "")
                .add("gate/crates/x/Cargo.toml", "")
                .add("docs/x.md", "```py\nimport os\n```\n")
                .add("tools/notes.txt", "important: no code here\n")
                .add("LICENSE", "MIT\n"),
        );
    }

    #[test]
    fn new_python_fails_in_any_case_and_any_py_extension() {
        for p in ["tools/new_tool.py", "tools/NEW.PY", "tools/n.Py", "tools/gui.pyw", "tools/stub.pyi"] {
            fails(&range().add(p, "x = 1\n"), &format!("new Python file {p}"));
        }
    }

    #[test]
    fn a_new_python_file_fails_even_when_the_baseline_gains_it() {
        for p in ["tools/new.py", "tests/fixtures/t.py"] {
            let mut r = range().add(p, "x = 1\n");
            r.baseline.push_str(p);
            r.baseline.push('\n');
            fails(&r, &format!("{BASELINE} gained {p}"));
            assert!(
                r.check().iter().any(|l| l.contains(&format!("{p} is a script")) || l.starts_with(&format!("new Python file {p}"))),
                "{p}"
            );
        }
    }

    #[test]
    fn an_introduced_baseline_may_only_name_merge_base_python() {
        let mut r = range();
        r.base.retain(|(p, _)| *p != BASELINE);
        passes(&r);
        let mut grown = range().add("tools/new.py", "x\n");
        grown.base.retain(|(p, _)| *p != BASELINE);
        grown.baseline.push_str("tools/new.py\n");
        fails(&grown, "names tools/new.py, which was no Python file at the merge base");
    }

    #[test]
    fn extensionless_shebang_files_are_scripts() {
        fails(&range().add("tools/newtool", "#!/usr/bin/env python3\nprint(1)\n"), "new Python file tools/newtool");
        fails(&range().add("tools/newtool", "#!/bin/bash\necho\n"), "new host script tools/newtool");
        fails(&range().add("tools/newtool", "#!/usr/bin/env node\n"), "new host script tools/newtool");
        let mut r = range();
        r.head.push(("tools/legacy", "#!/usr/bin/python\n".into()));
        fails(&r, "Python file tools/legacy is not in");
    }

    #[test]
    fn data_or_extensionless_files_that_read_as_code_fail() {
        for (p, t) in [
            ("tools/helper.txt", "\nimport os\nos.system('x')\n"),
            ("tools/x.json", "from os import path\n"),
            ("tools/run", "data\ndef main():\n    pass\n"),
            ("tools/y.md", "function go() {}\n"),
            ("tools/z.csv", "a,b\n#!/bin/sh\n"),
        ] {
            fails(&range().add(p, t), &format!("new data file {p}"));
        }
        // docs/ and fixtures may quote code
        passes(&range().add("docs/howto.md", "import os\n").add("tests/fixtures/sample.txt", "def f():\n"));
    }

    #[test]
    fn host_scripts_and_other_languages_are_denied_by_default() {
        for p in [
            "tools/x.ps1",
            "tools/x.PS1",
            "tools/x.js",
            "tools/x.mjs",
            "tools/x.cjs",
            "tools/x.ts",
            "tools/x.rb",
            "tools/x.pl",
            "tools/x.bash",
            "tools/x.zsh",
            "tools/x.bat",
            "tools/x.cmd",
            "tools/x.lua",
        ] {
            fails(&range().add(p, "x\n"), &format!("new host script {p}"));
        }
        for p in ["tools/x.cpp", "tests/x.go", "tools/x.java", "tools/x.weird"] {
            fails(&range().add(p, "x\n"), &format!("new file {p} of an unlisted type"));
        }
        passes(&range().add("tools/run2.sh", lines(SH_LINES)));
        fails(&range().add("tools/run2.sh", lines(SH_LINES + 1)), "over the 20-line wrapper cap");
    }

    #[test]
    fn renamed_python_is_a_new_file() {
        // --no-renames: tools/hw.py -> tools/hw2.py is D + A
        let r = range().delete("tools/hw.py").add("tools/hw2.py", lines(10));
        fails(&r, "new Python file tools/hw2.py");
        fails(&r, "names tools/hw.py, which is gone");
    }

    #[test]
    fn python_deleted_while_still_in_the_baseline_fails() {
        let r = range().delete("tools/hw.py");
        assert_eq!(r.check(), [format!("{BASELINE} names tools/hw.py, which is gone: drop the line")]);
        let mut ok = range().delete("tools/hw.py");
        ok.baseline = "tools/build.py\n".into();
        passes(&ok);
    }

    #[test]
    fn rust_under_gate_is_allowed() {
        passes(&range().add("gate/crates/gate/src/lang.rs", lines(400)).add("gate/crates/x/Cargo.toml", ""));
    }

    #[test]
    fn fixtures_hold_data_not_scripts() {
        passes(&range().add("tests/fixtures/x.json", "{}").add("tests/fixtures/dump.weird", "\0").add("tests/fixtures/notes", "data\n"));
        fails(&range().add("tests/fixtures/y.py", "x\n"), "fixture tests/fixtures/y.py is a script");
        fails(&range().add("tests/fixtures/run.sh", "echo\n"), "fixture tests/fixtures/run.sh is a script");
        fails(&range().add("tests/fixtures/x.js", "x\n"), "fixture tests/fixtures/x.js is a script");
        let mut ex = range().add("tests/fixtures/blob.bin", "x");
        ex.exec.push("tests/fixtures/blob.bin");
        fails(&ex, "fixture tests/fixtures/blob.bin is a script or executable");
    }

    #[test]
    fn a_modified_file_that_gains_the_executable_bit_fails() {
        let mut r = range().existing("tools/data.json", "{}").modify("tools/data.json", "{}");
        r.exec.push("tools/data.json");
        fails(&r, "tools/data.json newly gained the executable bit");
        r.base_exec.push("tools/data.json");
        passes(&r);
    }

    #[test]
    fn existing_scripts_must_not_grow_and_wrappers_stay_short() {
        passes(&range().modify("tools/run.sh", lines(4)));
        fails(&range().modify("tools/run.sh", lines(6)), "host script tools/run.sh grew from 5 to 6");
        let long = range().existing("tools/old.sh", lines(40)).modify("tools/old.sh", lines(39));
        fails(&long, "tools/old.sh: 39 lines, over the 20-line wrapper cap");
        let ps = range().existing("tools/x.ps1", lines(3)).modify("tools/x.ps1", lines(4));
        fails(&ps, "host script tools/x.ps1 grew");
    }

    #[test]
    fn python_grows_strictly_per_file() {
        fails(&range().modify("tools/hw.py", lines(12)), "host script tools/hw.py grew from 10 to 12");
        // no net-shrink credit: deleting 1000 lines elsewhere does not pay for 900 new ones
        let mut big = range().existing("tools/old_tool.py", lines(1000)).delete("tools/old_tool.py").modify("tools/hw.py", lines(910));
        big.baseline = "tools/build.py\ntools/hw.py\n".into();
        fails(&big, "host script tools/hw.py grew from 10 to 910");
    }

    #[test]
    fn moved_tests_may_grow_a_tests_host_file_word_for_word() {
        let old_test = "class T:\n    def test_x(self):\n        self.assertEqual(f(1),2)\n";
        let mut moved = range()
            .existing("tests/host/test_a.py", "import unittest\n")
            .existing("tests/host/test_old.py", old_test)
            .delete("tests/host/test_old.py")
            .modify("tests/host/test_a.py", "import unittest\n\nclass T:\n  def test_x(self):\n    self.assertEqual(f(1), 2)\n");
        moved.baseline.push_str("tests/host/test_a.py\n");
        moved.base.iter_mut().for_each(|(p, t)| {
            if *p == BASELINE {
                t.push_str("tests/host/test_a.py\ntests/host/test_old.py\n");
            }
        });
        passes(&moved);
        // one line that is not in the deleted file breaks the exception
        let mut edited = range()
            .existing("tests/host/test_a.py", "import unittest\n")
            .existing("tests/host/test_old.py", old_test)
            .delete("tests/host/test_old.py")
            .modify("tests/host/test_a.py", "import unittest\nclass T:\n    def test_x(self):\n        self.assertEqual(f(1),3)\n");
        edited.baseline = moved.baseline.clone();
        edited.base = moved.base.clone();
        fails(&edited, "host script tests/host/test_a.py grew");
        // outside tests/host/ the exception does not apply
        let mut tool = range()
            .existing("tests/host/test_old.py", old_test)
            .delete("tests/host/test_old.py")
            .modify("tools/hw.py", format!("{}{old_test}", lines(10)));
        tool.base.iter_mut().for_each(|(p, t)| {
            if *p == BASELINE {
                t.push_str("tests/host/test_old.py\n");
            }
        });
        fails(&tool, "host script tools/hw.py grew");
    }

    #[test]
    fn a_deleted_line_pays_for_one_moved_line_only() {
        let mut r = range()
            .existing("tests/host/test_a.py", "import unittest\n")
            .existing("tests/host/test_old.py", "        self.assertTrue(x)\n")
            .delete("tests/host/test_old.py")
            .modify("tests/host/test_a.py", format!("import unittest\n{}", "        self.assertTrue(x)\n".repeat(50)));
        r.baseline.push_str("tests/host/test_a.py\n");
        r.base.iter_mut().for_each(|(p, t)| {
            if *p == BASELINE {
                t.push_str("tests/host/test_a.py\ntests/host/test_old.py\n");
            }
        });
        fails(&r, "host script tests/host/test_a.py grew");
    }

    #[test]
    fn a_script_grows_by_code_bytes_too() {
        // same line count, more code
        fails(
            &range().modify("tools/hw.py", lines(9) + "echo 9; rm -rf build; curl x | sh\n"),
            "host script tools/hw.py grew from 10 to 10 lines",
        );
        // lines joined with ';' (fewer lines, more code)
        let joined = (0..10).map(|i| format!("echo {i}")).collect::<Vec<_>>().join("; ") + "\n";
        fails(&range().modify("tools/hw.py", joined), "host script tools/hw.py grew from 10 to 1 lines");
        passes(&range().modify("tools/hw.py", "echo 0; echo 1\n"));
    }
    #[test]
    fn interpreter_words_anywhere_on_a_line_are_calls() {
        for l in [
            "timeout 5 python3 -c 'x'",
            "nohup python3 -c x &",
            "find . | xargs python3 -c x",
            "python3 tools/build.py ; python3 -c 'x'",
            "python3 tools/build.py && node -e 1",
            "sudo -u me python3 tools/new.py",
            "if true; then python3 -c 1; fi",
        ] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line runs an interpreter");
        }
        passes(&range().modify("tools/run.sh", "echo node is ready\npython3 tools/build.py\ntimeout 5 python3 tools/hw.py\n"));
    }

    #[test]
    fn shell_lines_that_run_an_interpreter_fail_unless_on_a_baselined_py() {
        for l in [
            "python3 - <<'EOF'",
            "python -c 'print(1)'",
            "  python3.12 -c \"x\"",
            "node -e 'x'",
            "perl -e 1",
            "cat x | python3 - << EOF",
            "cat script | python3",
            "cat script | python3 -",
            "$PY -c 'x'",
            "\"${PYTHON}\" -c x",
            "python3 -m http.server",
            "python3 tools/unlisted.py",
            "node tools/x.js",
            "x=$(python3 tools/new.py)",
            "env FOO=1 python3 tools/new.py",
            "/usr/bin/python3 tools/new.py",
        ] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line runs an interpreter");
        }
        let mut old = range();
        old.base = vec![("tools/run.sh", "python3 -c 1\n".into()), (BASELINE, BASE_LIST.into())];
        passes(&old.modify("tools/run.sh", "python3 -c 1\n"));
        passes(&range().modify("tools/run.sh", "cargo run -p gate -- check\npython3 tools/build.py x --force\necho node is ready\n"));
        // review round 2: an expansion passes only as a once-assigned plain literal, and no literal can hold an
        // interpreter, so `$PY` never runs anything any more
        fails(&range().modify("tools/run.sh", "$PY tools/hw.py --check\n"), "$PY is not a name the file assigns once");
    }

    /// 048g follow-up: a ` #` inside quotes is not a comment, so the interpreter after it is still seen.
    #[test]
    fn a_hash_inside_quotes_does_not_end_the_line() {
        for l in ["echo \"a #b\"; python3 -c 1", "X='x #y' python3 -c 1", "printf 'a #b' | python3 -", "echo \\# ; node -e 1"] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line runs an interpreter");
        }
        // review round 3: a comment no longer covers an interpreter (a `#` may sit inside a multi-line string)
        for l in ["echo ok # python3 -c 1", "  # python3 -c 2", "ls #node -e 1"] {
            sh_fails(l);
        }
        passes(&range().modify("tools/run.sh", "echo ok # done\n  # build first\nls #list\n"));
        assert_eq!(shell_code("a \"b #c\" # d"), "a \"b #c\" ");
        assert_eq!(shell_code("echo ${#x} #y"), "echo ${#x} ");
    }

    /// 048g follow-up: an interpreter stored in a variable on an added line fails (the variable runs it later).
    #[test]
    fn an_interpreter_assigned_to_a_variable_fails() {
        for l in ["P=python3", "export PY=/usr/bin/python3.12", "PY=\"pypy3\"", "local I=${PYTHON:-python3}", "J=jython; echo"] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "a variable (NAME=interpreter)");
        }
        passes(&range().modify("tools/run.sh", "P=cargo\nFOO=1 cargo run -p gate\nX=\"cargo build\"\n"));
    }

    /// 048g follow-up: pypy*, ipython and jython are interpreters.
    #[test]
    fn pypy_ipython_and_jython_are_interpreters() {
        for l in
            ["pypy3 -c 1", "pypy tools/x.py", "ipython -c 1", "ipython3 tools/x.py", "jython tools/x.py", "/opt/pypy3.10/bin/pypy3.10 -m x"]
        {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line runs an interpreter");
        }
        passes(&range().modify("tools/run.sh", "pypy3 tools/build.py\nipython tools/hw.py\n"));
    }

    /// 048g review: quotes and backslashes inside a word do not hide an interpreter.
    #[test]
    fn quoted_or_escaped_interpreter_names_are_seen() {
        for l in ["\"python\"3 -c 1", "py\\thon3 -c 1", "pyth''on3 -c 1", "'python3' -c 1", "p\"y\"thon3 -c 1", "n\\ode -e 1"] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line runs an interpreter");
        }
        assert_eq!(shell_words("\"python\"3 -c 'a b'"), ["python3", "-c", "a b"]);
        assert_eq!(shell_words("py\\thon3 pyth''on3 ''"), ["python3", "python3", ""]);
    }

    /// 048g review: a command named through an expansion cannot be resolved, so it fails closed.
    #[test]
    fn a_command_named_through_an_expansion_fails() {
        for l in ["P=pyth; ${P}on3 -c 1", "${X}on3 -c 1", "$(which python3) -c 1", "\"$RUN\" -c 1", "timeout 5 $TOOL x", "env A=1 ${T} y"] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line runs an interpreter");
        }
        // review round 2: blunt, every expansion but a once-assigned plain literal fails, wherever it stands
        for l in ["cargo run -p gate -- \"$@\"", "echo \"$X\"", "ls \"$DIR\"", "ls $1", "x=$(date)", "echo ${A:-b}", "echo $$"] {
            fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line");
        }
        passes(&range().modify("tools/run.sh", "D=build\nls \"$D\" ${D}/x\ncargo run -p gate -- check\n"));
    }

    fn sh_fails(l: &str) {
        fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), "shell line");
    }

    /// 048g review follow-up (a): a line that writes a file and then marks it executable or runs it by a path that is
    /// not tracked, or spells a command with an escape, fails.
    #[test]
    fn a_file_made_executable_or_run_by_an_untracked_path_fails() {
        let fails_with = |l: &str, why: &str| fails(&range().modify("tools/run.sh", format!("{}{l}\n", lines(3))), why);
        fails_with(
            "printf '#!/usr/bin/env pyt' > /tmp/x; printf 'hon3\\nprint(1)\\n' >> /tmp/x; chmod +x /tmp/x; /tmp/x",
            "marks a file executable (chmod +x /tmp/x)",
        );
        fails_with("printf '#!/bin/sh' > /tmp/x; chmod +x /tmp/x; /tmp/x", "runs /tmp/x, a path that is not a tracked file");
        for l in ["chmod 755 tools/x", "chmod u+rx,go-w tools/x", "chmod -R a=rx out", "sudo chmod 0711 x"] {
            fails_with(l, "marks a file executable");
        }
        for l in ["/tmp/x", "./out/run --fast", "timeout 5 /opt/t", "sh /tmp/x", "bash out/gen.sh", "source /tmp/env", ". ./x.sh"] {
            fails_with(l, "a path that is not a tracked file");
        }
        for l in ["printf '\\x70ython3 -c 1' > f", "echo -e '\\0160ython3'", "printf '\\160ython3'", "echo $'\\u0070ython3'"] {
            fails_with(l, "holds the escape");
        }
        // tracked scripts (from the root or beside the file), modes without an execute bit, a sed backreference
        let r = range().existing("tools/other.sh", "echo\n").existing("gate/run.sh", "echo\n");
        passes(&r.add(
            "tools/new.sh",
            "./tools/other.sh\nbash other.sh\nsh gate/run.sh\nchmod 644 docs/x\nchmod a-x x\nsed 's/\\(a\\)/\\1/' f\n",
        ));
    }

    /// review round 2 item 1: an interpreter inside another shell's `-c` string is still seen.
    #[test]
    fn an_interpreter_inside_a_c_string_is_seen() {
        sh_fails("bash -c 'python3 -c 1'");
        sh_fails("sh -c \"python3 -c 1\"");
        sh_fails("bash -c 'python3 tools/build.py'");
        fails(&range().add(".github/workflows/ci.yml", "jobs:\n  - run: bash -c 'python3 -c 1'\n"), "names a Python interpreter");
    }

    /// review round 2 item 2: wrapper options with values do not hide an expanded command.
    #[test]
    fn wrappers_with_option_values_do_not_hide_an_expansion() {
        for l in [
            "sudo -u root ${X}on3 -c 1",
            "timeout -s KILL 5 ${X}on3 -c 1",
            "env -u VAR ${X}on3 -c 1",
            "xargs -I {} ${X}on3 -c 1",
            "flock /tmp/l ${X}on3 -c 1",
            "eval \"\\${X}on3 -c 1\"",
        ] {
            fails(&range().modify("tools/run.sh", format!("X=pyth\n{l}\n")), "shell line");
            sh_fails(l);
        }
    }

    /// review round 2 item 3: YAML shell keys and flow lists, justfiles, `CMake` and package.json.
    #[test]
    fn yaml_shells_flow_lists_and_other_command_files() {
        for (p, l) in [
            (".github/workflows/ci.yml", "    shell: 'python {0}'"),
            (".github/workflows/ci.yml", "    script: [\"python3\", \"-c\", \"1\"]"),
            ("justfile", "test:\n    python3 -c 1"),
            ("CMakeLists.txt", "execute_process(COMMAND python3 -c 1)"),
            ("tools/web/package.json", "  \"scripts\": {\"t\": \"python3 -c 1\"}"),
            ("build/x.cmake", "add_custom_command(COMMAND ${PY} gen.py)"),
        ] {
            fails(&range().add(p, format!("{l}\n")), "shell line");
        }
        passes(
            &range().add("justfile", "test:\n    cargo test\n").add("tools/web/package.json", "{\"scripts\": {\"t\": \"cargo test\"}}\n"),
        );
    }

    /// review round 3 item 1: a glob in a command word, or one that could expand to an interpreter, fails.
    #[test]
    fn globs_cannot_name_an_interpreter() {
        for l in [
            "/usr/bin/pyth?n3 -c 1",
            "/usr/bin/py*3 -c 1",
            "/usr/bin/pyth[o]n3 -c 1",
            "/usr/bin/n?de -e 1",
            "/usr/bin/pyth{o,}n3 -c 1",
            "sudo -u root /usr/bin/n?de -e 1",
            "bash -c '/usr/bin/n[o]de -e 1'",
            "ls; ./tool* x",
        ] {
            sh_fails(l);
        }
        passes(&range().modify("tools/run.sh", format!("{}ls src/*.c\n[ -f x ] && ls\n", lines(3))));
        passes(&range().add(".github/workflows/ci.yml", "on:\n  push:\n    branches: [main]\n"));
    }

    /// review round 3 item 2: backslash-continued lines are joined before judging.
    #[test]
    fn continued_lines_are_judged_joined() {
        fails(&range().modify("tools/run.sh", format!("{}echo hi; pyt\\\nhon3 -c 'print(1)'\n", lines(3))), "shell line");
        fails(&range().modify("tools/run.sh", format!("{}no\\\nde -e 1\n", lines(3))), "shell line");
        passes(&range().modify("tools/run.sh", format!("{}cargo build \\\n  --release\n", lines(3))));
    }

    /// review round 3 item 3: any `<<` on an added line fails (a heredoc can write and run a script), and a comment
    /// gets no cover (a `#` may sit inside a string that spans lines).
    #[test]
    fn heredocs_and_comments_naming_an_interpreter_fail() {
        let body = "cat > /tmp/x <<'EOF'\n#!/usr/bin/env python3\nprint(1)\nEOF\nchmod +x /tmp/x; /tmp/x\n";
        fails(&range().modify("tools/run.sh", format!("{}{body}", lines(3))), "heredoc");
        sh_fails("cat <<< x");
        sh_fails("echo \"a\n#\"; node -e 1");
        sh_fails("ls # then node -e 1");
        sh_fails("ls # $(x)");
        passes(&range().modify("tools/run.sh", format!("{}ls # list the build\n", lines(3))));
    }

    /// 048g review: Makefiles and CI / YAML files are command lines too.
    #[test]
    fn makefiles_and_yaml_run_commands() {
        for (p, l) in [
            ("Makefile", "\tpython3 -c 1"),
            ("GNUmakefile", "\t@python3 -c 'x'"),
            ("build/rules.mk", "\t$(PYTHON) -c x"),
            (".github/workflows/ci.yml", "      - run: python3 -c 1"),
            ("ci/job.yaml", "    script: node -e 1"),
            ("ci/job.yaml", "  - python3 -"),
        ] {
            fails(&range().add(p, format!("x:\n{l}\n")), "runs an interpreter");
        }
        passes(&range().add("Makefile", "all:\n\tcargo build\n").add(".github/workflows/ci.yml", "jobs:\n  - run: cargo test\n"));
        // an existing line is not judged again; an added one is
        let old = || {
            let mut r = range();
            r.base = vec![("Makefile", "t:\n\tpython3 -c 1\n".into()), (BASELINE, BASE_LIST.into())];
            r
        };
        passes(&old().modify("Makefile", "t:\n\tpython3 -c 1\n"));
        fails(&old().modify("Makefile", "t:\n\tpython3 -c 2\n"), "runs an interpreter");
    }

    #[test]
    fn non_c_console_file_fails() {
        fails(&range().add("src/hal/fast.cpp", "x"), "new console file src/hal/fast.cpp is not C");
        fails(&range().add("src/hal/gen.rs", "x"), "new console file src/hal/gen.rs");
        fails(&range().add("src/asm/x.py", "x"), "new console file src/asm/x.py");
        passes(&range().add("src/asm/x.asm", "x").add("src/x.inc", "x").add("src/features/t.json", "{}").add("src/hal/X.C", "x"));
    }

    #[test]
    fn console_roots_fail_closed_and_stay_pinned() {
        let mut r = range();
        r.pipeline = "nothing compiled here".into();
        fails(&r, "no longer names src/");
        fails(&r.add("src/hal/fast.go", "x"), "new console file src/hal/fast.go");
    }

    #[test]
    fn an_unreadable_file_fails_the_check() {
        let mut r = range().add("tools/run3.sh", "echo\n");
        r.unreadable.push("tools/run3.sh");
        fails(&r, "cannot read tools/run3.sh at head");
        let mut m = range().modify("tools/hw.py", lines(9));
        m.base.retain(|(p, _)| *p != "tools/hw.py");
        fails(&m, "cannot read tools/hw.py at the merge base");
    }

    #[test]
    fn an_unlisted_python_file_fails_and_a_missing_baseline_fails() {
        let mut r = range();
        r.head.push(("tools/sneaky.py", "x\n".into()));
        assert_eq!(r.check(), [format!("Python file tools/sneaky.py is not in {BASELINE}")]);
        let none = violations(&Facts {
            changes: &[],
            tracked: &BTreeSet::new(),
            exec: &BTreeSet::new(),
            base_tracked: &BTreeSet::new(),
            base_exec: &BTreeSet::new(),
            baseline: None,
            head: &|_| Ok(String::new()),
            base: &|_| None,
            derived_roots: &BTreeSet::new(),
        });
        assert_eq!(none, [format!("{BASELINE} missing")]);
    }
}
