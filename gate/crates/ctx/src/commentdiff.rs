//! The comment-only tree comparison (was tools/ctx/commentdiff.py): `commentdiff BEFORE AFTER` compares the
//! src C / header / NASM files and the Python build and context tools of two trees after removing comments (and
//! Python docstrings). C preprocessing tokens, NASM statement boundaries and quoted literals are kept; added or
//! removed files fail closed.
//!
//! Python is compared by its significant tokens (archcheck's tokenizer: names, numbers by value, strings by value,
//! adjacent literals joined, operators, statement ends, block indentation) with the module / class / def docstrings
//! dropped, where commentdiff.py compared `ast.dump`. The two can disagree on literal spelling: tokens are stricter
//! for `1.0` vs `1.00`, a trailing comma, a re-bracketing such as `(a)` for `a` and implicit concatenation split
//! differently, and laxer for the `u''` prefix (`u'a'` equals `'a'` here, ast.dump differs). The diff body of a
//! Python file lists tokens, not the AST dump.

use std::path::{Path, PathBuf};

use archcheck::pylex::{self, StrKind, Tk};
use checks::difflib::Matcher;
use codemap::py;
use regex::Regex;

macro_rules! re {
    ($p:expr) => {{
        static R: std::sync::LazyLock<Regex> = std::sync::LazyLock::new(|| Regex::new($p).expect("valid regex"));
        &*R
    }};
}

fn c_part() -> &'static Regex {
    re!(r#"(?s)"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|/\*.*?\*/|//[^\n]*"#)
}

fn asm_part() -> &'static Regex {
    re!(r#""[^"\n]*"|'[^'\n]*'|`(?:\\.|[^`\\])*`|;[^\n]*"#)
}

fn c_token() -> &'static Regex {
    re!(
        r#"(?:u8|[LuU])?(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|[A-Za-z_]\w*|(?:\d|\.\d)(?:[eEpP][+-]|[\w.])*|%:%:|>>=|<<=|\.\.\.|##|->|\+\+|--|<<|>>|<=|>=|==|!=|&&|\|\||\*=|/=|%=|\+=|-=|&=|\^=|\|=|<:|:>|<%|%>|%:|[^\s]"#
    )
}

fn asm_token() -> &'static Regex {
    re!(r#""[^"\n]*"|'[^'\n]*'|`(?:\\.|[^`\\])*`|[\w.$?@]+|<<|>>|==|!=|<=|>=|&&|\|\||[^\s]"#)
}

/// `strip_comments(text, suffix)`: comments become spaces, newlines, literals and token separation kept.
#[must_use]
pub fn strip_comments(text: &str, suffix: &str) -> String {
    let asm = suffix == ".asm";
    let pat = if asm { asm_part() } else { c_part() };
    pat.replace_all(text, |c: &regex::Captures| {
        let v = &c[0];
        let comment = if asm { v.starts_with(';') } else { v.starts_with("/*") || v.starts_with("//") };
        if comment { v.chars().map(|ch| if ch == '\n' { '\n' } else { ' ' }).collect() } else { v.to_owned() }
    })
    .into_owned()
}

/// `source_tokens(text, suffix)`: the code that must not change. C splices continued lines first; a NASM line and a
/// C directive line end in `<EOL>`.
#[must_use]
pub fn source_tokens(text: &str, suffix: &str) -> Vec<String> {
    let asm = suffix == ".asm";
    let spliced = if asm { text.to_owned() } else { re!(r"\\\r?\n").replace_all(text, "").into_owned() };
    let clean = strip_comments(&spliced, suffix);
    let tok = if asm { asm_token() } else { c_token() };
    let mut out = Vec::new();
    for line in py::splitlines(&clean) {
        let t: Vec<String> = tok.find_iter(line).map(|m| m.as_str().to_owned()).collect();
        if t.is_empty() {
            continue;
        }
        let eol = asm || t[0] == "#" || t[0] == "%:";
        out.extend(t);
        if eol {
            out.push("<EOL>".into());
        }
    }
    out
}

/// The significant tokens of Python source with the docstrings dropped (see the module note).
///
/// # Errors
/// What the tokenizer rejects, as `SyntaxError: msg (line N)`.
pub fn python_tokens(text: &str) -> Result<Vec<String>, String> {
    let lexed = pylex::lex(text).map_err(|e| format!("SyntaxError: {} (line {})", e.msg, e.line))?;
    let mut lines: Vec<(usize, Vec<&Tk>)> = Vec::new();
    let mut cur: Vec<&Tk> = Vec::new();
    let mut indent = 0;
    for t in &lexed.toks {
        if cur.is_empty() {
            indent = t.indent;
        }
        if t.tk == Tk::Newline {
            lines.push((indent, std::mem::take(&mut cur)));
        } else {
            cur.push(&t.tk);
        }
    }
    let only_strings = |v: &[&Tk]| !v.is_empty() && v.iter().all(|t| matches!(t, Tk::Str { kind: StrKind::Plain, .. }));
    let mut out: Vec<String> = Vec::new();
    let mut stack = vec![0usize];
    let mut expect_doc = true;
    for (ind, toks) in &lines {
        // a statement list split at top-level `;`
        let mut stmts: Vec<Vec<&Tk>> = vec![vec![]];
        let mut depth = 0i32;
        for t in toks {
            match t {
                Tk::Op("(" | "[" | "{") => depth += 1,
                Tk::Op(")" | "]" | "}") => depth -= 1,
                _ => {}
            }
            if **t == Tk::Op(";") && depth == 0 {
                stmts.push(vec![]);
            } else {
                stmts.last_mut().expect("one").push(t);
            }
        }
        stmts.retain(|s| !s.is_empty());
        if expect_doc && stmts.first().is_some_and(|s| only_strings(s)) {
            stmts.remove(0);
        }
        // a def / class header: its first body statement may be a docstring, inline or on the next line
        let mut header = false;
        let mut inline_body: Option<Vec<&Tk>> = None;
        if let Some(first) = stmts.first_mut() {
            let kw = |t: &Tk, w: &str| matches!(t, Tk::Name(n) if n == w);
            let is_def = first.first().is_some_and(|t| kw(t, "def") || kw(t, "class"))
                || (first.first().is_some_and(|t| kw(t, "async")) && first.get(1).is_some_and(|t| kw(t, "def")));
            if is_def {
                let mut d = 0i32;
                let colon = first.iter().position(|t| {
                    match t {
                        Tk::Op("(" | "[" | "{") => d += 1,
                        Tk::Op(")" | "]" | "}") => d -= 1,
                        _ => {}
                    }
                    d == 0 && **t == Tk::Op(":")
                });
                match colon {
                    Some(c) if c + 1 == first.len() => header = true,
                    // an inline body is its own statement, as on the next line (`def f(): x` == `def f():\n x`)
                    Some(c) => {
                        let body = first.split_off(c + 1);
                        if !only_strings(&body) {
                            inline_body = Some(body);
                        }
                    }
                    None => {}
                }
            }
        }
        if let Some(body) = inline_body {
            stmts.insert(1, body);
        }
        expect_doc = header;
        if stmts.is_empty() {
            continue;
        }
        while *ind < *stack.last().expect("base") {
            stack.pop();
            out.push("<DEDENT>".into());
        }
        if *ind > *stack.last().expect("base") {
            stack.push(*ind);
            out.push("<INDENT>".into());
        }
        for s in &stmts {
            let mut i = 0;
            while i < s.len() {
                match s[i] {
                    Tk::Str { kind: StrKind::Plain, .. } => {
                        let mut v = String::new();
                        while let Some(Tk::Str { value, kind: StrKind::Plain, .. }) = s.get(i) {
                            v.push_str(value);
                            i += 1;
                        }
                        out.push(py::repr_str(&v));
                        continue;
                    }
                    Tk::Str { value, kind: StrKind::Bytes, .. } => out.push(format!("b{}", py::repr_str(value))),
                    Tk::Num { int: Some(n), .. } => out.push(n.to_string()),
                    Tk::Str { raw, .. } | Tk::Num { raw, .. } => out.push(raw.clone()),
                    Tk::Name(n) => out.push(n.clone()),
                    Tk::Op(o) => out.push((*o).to_owned()),
                    Tk::Newline => {}
                }
                i += 1;
            }
            out.push("<NEWLINE>".into());
        }
    }
    Ok(out)
}

/// Python `Path.suffix`.
fn suffix(name: &str) -> &str {
    match name.rfind('.') {
        Some(i) if i > 0 && i + 1 < name.len() => &name[i..],
        _ => "",
    }
}

fn rglob(root: &Path, dir: &str, out: &mut Vec<String>) {
    let Ok(rd) = std::fs::read_dir(root.join(dir)) else { return };
    for e in rd.flatten() {
        let rel = format!("{dir}/{}", e.file_name().to_string_lossy());
        let symlink = e.file_type().is_ok_and(|t| t.is_symlink());
        out.push(rel.clone());
        if root.join(&rel).is_dir() && !symlink {
            rglob(root, &rel, out);
        }
    }
}

/// `sources(root)`: src C / header / NASM outside any `gen` directory, tools/build*.py and tools/ctx/*.py.
#[must_use]
pub fn sources(root: &Path) -> Vec<String> {
    let mut all = Vec::new();
    rglob(root, "src", &mut all);
    let mut out: Vec<String> = all
        .into_iter()
        .filter(|p| [".c", ".h", ".asm"].contains(&suffix(p.rsplit('/').next().unwrap_or(""))) && !p.split('/').any(|c| c == "gen"))
        .collect();
    for (dir, pre) in [("tools", "build"), ("tools/ctx", "")] {
        out.extend(
            codemap::index::list_dir(root, dir, ".py").into_iter().filter(|p| p.rsplit('/').next().is_some_and(|n| n.starts_with(pre))),
        );
    }
    out.sort();
    out.dedup();
    out
}

/// difflib `_format_range_unified`.
/// A difflib opcode: tag, a[i1..i2], b[j1..j2].
type Opcode<'a> = (&'a str, usize, usize, usize, usize);

fn range(start: usize, stop: usize) -> String {
    let (mut beginning, length) = (start + 1, stop - start);
    if length == 1 {
        return beginning.to_string();
    }
    if length == 0 {
        beginning -= 1;
    }
    format!("{beginning},{length}")
}

/// `difflib.unified_diff(a, b, fromfile, tofile, lineterm='')`.
#[must_use]
pub fn unified_diff(a: &[String], b: &[String], from: &str, to: &str) -> Vec<String> {
    let n = 3;
    let mut codes = Matcher::new(a, b, true).opcodes();
    if codes.is_empty() {
        codes.push(("equal", 0, 1, 0, 1));
    }
    if codes[0].0 == "equal" {
        let (t, i1, i2, j1, j2) = codes[0];
        codes[0] = (t, i1.max(i2.saturating_sub(n)), i2, j1.max(j2.saturating_sub(n)), j2);
    }
    let last = codes.len() - 1;
    if codes[last].0 == "equal" {
        let (t, i1, i2, j1, j2) = codes[last];
        codes[last] = (t, i1, i2.min(i1 + n), j1, j2.min(j1 + n));
    }
    let mut groups: Vec<Vec<Opcode>> = Vec::new();
    let mut group = Vec::new();
    for (tag, mut i1, i2, mut j1, j2) in codes {
        if tag == "equal" && i2 - i1 > 2 * n {
            group.push((tag, i1, i2.min(i1 + n), j1, j2.min(j1 + n)));
            groups.push(std::mem::take(&mut group));
            (i1, j1) = (i1.max(i2.saturating_sub(n)), j1.max(j2.saturating_sub(n)));
        }
        group.push((tag, i1, i2, j1, j2));
    }
    if !group.is_empty() && (group.len() != 1 || group[0].0 != "equal") {
        groups.push(group);
    }
    let mut out = Vec::new();
    for (k, g) in groups.iter().enumerate() {
        if k == 0 {
            out.push(format!("--- {from}"));
            out.push(format!("+++ {to}"));
        }
        let (first, last) = (g[0], g[g.len() - 1]);
        out.push(format!("@@ -{} +{} @@", range(first.1, last.2), range(first.3, last.4)));
        for &(tag, i1, i2, j1, j2) in g {
            if tag == "equal" {
                out.extend(a[i1..i2].iter().map(|l| format!(" {l}")));
                continue;
            }
            if tag == "replace" || tag == "delete" {
                out.extend(a[i1..i2].iter().map(|l| format!("-{l}")));
            }
            if tag == "replace" || tag == "insert" {
                out.extend(b[j1..j2].iter().map(|l| format!("+{l}")));
            }
        }
    }
    out
}

/// `compare(before, after)`: the differences, every selected file of both trees compared.
///
/// # Errors
/// A file that cannot be read, or Python a tokenizer rejects.
pub fn compare(before: &Path, after: &Path) -> Result<Vec<String>, String> {
    let (left, right) = (sources(before), sources(after));
    let mut all: Vec<&String> = left.iter().chain(&right).collect();
    // PurePath order: by path components, not by string
    all.sort_by(|a, b| a.split('/').cmp(b.split('/')));
    all.dedup();
    let mut out = Vec::new();
    for rel in all {
        let (l, r) = (left.contains(rel), right.contains(rel));
        if !l || !r {
            out.push(format!("{rel}{}", if l { ": removed" } else { ": added" }));
            continue;
        }
        let read = |root: &Path| crate::text::read_text(&root.join(rel));
        let (a, b) = (read(before)?, read(after)?);
        let sfx = suffix(rel.rsplit('/').next().unwrap_or(""));
        let (a, b) = if sfx == ".py" { (python_tokens(&a)?, python_tokens(&b)?) } else { (source_tokens(&a, sfx), source_tokens(&b, sfx)) };
        if a != b {
            out.push(format!("{rel}: non-comment difference"));
            out.extend(unified_diff(&a, &b, &format!("before/{rel}"), &format!("after/{rel}")).into_iter().take(40));
        }
    }
    Ok(out)
}

/// `commentdiff.py BEFORE AFTER`: the differences and their count; exit 1 when there is any.
#[must_use]
pub fn main(args: &[String]) -> i32 {
    const USAGE: &str = "usage: gate commentdiff [-h] before after";
    let pos: Vec<&String> = args.iter().filter(|a| !a.starts_with('-') || a.len() == 1).collect();
    if args.iter().any(|a| a == "-h" || a == "--help") {
        println!("{USAGE}\n\nCompare source trees after removing C/NASM comments and Python docstrings.");
        return 0;
    }
    if let Some(bad) = args.iter().find(|a| a.starts_with('-') && a.len() > 1) {
        return crate::usage_error(USAGE, "gate commentdiff", &format!("unrecognized arguments: {bad}"));
    }
    let [before, after] = pos.as_slice() else {
        let msg = if pos.len() > 2 {
            format!("unrecognized arguments: {}", pos[2..].iter().map(|s| s.as_str()).collect::<Vec<_>>().join(" "))
        } else {
            format!("the following arguments are required: {}", ["before", "after"][pos.len()..].join(", "))
        };
        return crate::usage_error(USAGE, "gate commentdiff", &msg);
    };
    match compare(&PathBuf::from(before), &PathBuf::from(after)) {
        Ok(d) => {
            for l in &d {
                println!("{l}");
            }
            let n =
                d.iter().filter(|x| x.contains(": non-comment difference") || x.ends_with(": added") || x.ends_with(": removed")).count();
            println!("{n} non-comment differences");
            i32::from(!d.is_empty())
        }
        Err(e) => {
            eprintln!("{e}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tok(s: &str, sfx: &str) -> Vec<String> {
        source_tokens(s, sfx)
    }

    /// test_commentdiff.py `test_c_literals_and_boundaries`.
    #[test]
    fn c_literals_and_boundaries() {
        let a = "int/**/x = 1; char *s = \"/* retained */ //\"; // history\n";
        let b = "int x=1; char *s=\"/* retained */ //\"; /* fact */\n";
        assert_eq!(tok(a, ".c"), tok(b, ".c"));
        for (a, b) in [("int x;", "intx;"), ("x + + y;", "x ++ y;"), ("\"a b\"", "\"ab\""), ("1e+2", "1e + 2"), ("L\"x\"", "L \"x\"")] {
            assert_ne!(tok(a, ".c"), tok(b, ".c"), "{a} / {b}");
        }
    }

    /// `test_c_line_splicing_and_preprocessor`.
    #[test]
    fn c_line_splicing_and_preprocessor() {
        assert_eq!(tok("// comment\\\ncontinued\nint x;", ".c"), tok("int x;", ".c"));
        assert_eq!(tok("#define X a \\\n + b\n", ".c"), tok("#define X a + b\n", ".c"));
        assert_ne!(tok("#define X\nint x;", ".c"), tok("#define X int x;", ".c"));
        assert_eq!(strip_comments("a/* multi\nline */b", ".c").matches('\n').count(), 1);
    }

    /// `test_asm_quotes_paths_and_statements`.
    #[test]
    fn asm_quotes_paths_and_statements() {
        let a = "db \"a;b\",'D:\\' ; comment\nret\n";
        let b = "db \"a;b\",'D:\\'\nret ; other\n";
        assert_eq!(tok(a, ".asm"), tok(b, ".asm"));
        assert_ne!(tok("mov eax, 1\nret", ".asm"), tok("mov eax, 1 ret", ".asm"));
        assert!(tok("db `a;\\`b` ; comment", ".asm").contains(&"`a;\\`b`".to_owned()));
    }

    /// `test_python_docstrings_only`.
    #[test]
    fn python_docstrings_only() {
        let p = |s: &str| python_tokens(s).unwrap();
        let a = "\"\"\"old\"\"\"\ndef f():\n \"\"\"contract\"\"\"\n return \"kept\"\n";
        let b = "def f():\n # contract\n return \"kept\"\n";
        assert_eq!(p(a), p(b));
        assert_ne!(p("x=\"old\""), p("x=\"new\""));
        assert_ne!(p("x=1\n\"expression\""), p("x=1"));
        assert_eq!(p("def f(): 'doc'; return 1\n"), p("def f(): return 1\n"));
        assert_eq!(p("class A:\n    'doc'\n    x = 1\n"), p("class A:\n    x = 1\n"));
        assert_ne!(p("if a:\n  b\nc\n"), p("if a:\n  b\n  c\n"));
        assert_eq!(p("x = 'a' \"b\"\n"), p("x = 'ab'\n"));
    }

    /// `test_tree_changes_fail_closed`.
    #[test]
    fn tree_changes_fail_closed() {
        let base = std::env::temp_dir().join(format!("commentdiff-{}", std::process::id()));
        let (a, b) = (base.join("a"), base.join("b"));
        for r in [&a, &b] {
            std::fs::create_dir_all(r.join("src")).unwrap();
            std::fs::write(r.join("src/a.c"), "int x; /* fact */").unwrap();
        }
        assert_eq!(compare(&a, &b).unwrap(), Vec::<String>::new());
        std::fs::write(b.join("src/a.c"), "int y;").unwrap();
        assert!(compare(&a, &b).unwrap().contains(&"src/a.c: non-comment difference".to_owned()));
        std::fs::remove_file(b.join("src/a.c")).unwrap();
        assert_eq!(compare(&a, &b).unwrap(), ["src/a.c: removed"]);
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn unified_diff_as_difflib() {
        let v = |s: &str| s.split(' ').map(str::to_owned).collect::<Vec<_>>();
        assert_eq!(
            unified_diff(&v("a b c d e f g h i j"), &v("a b c d x f g h i j"), "x", "y"),
            ["--- x", "+++ y", "@@ -2,7 +2,7 @@", " b", " c", " d", "-e", "+x", " f", " g", " h"]
        );
        assert_eq!(unified_diff(&v("a"), &v("a"), "x", "y"), Vec::<String>::new());
        assert_eq!(unified_diff(&v("a"), &[], "x", "y"), ["--- x", "+++ y", "@@ -1 +0,0 @@", "-a"]);
    }
}
