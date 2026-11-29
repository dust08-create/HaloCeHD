//! Python text semantics the ports share: character counts and slices, `rsplit(sep, 1)[0]`, `repr` of lists and
//! dicts, `ast.get_docstring` of a module, the codemap `write_utf8`, `shlex.quote`, and the names of OS errors.

use std::path::Path;

use archcheck::pylex::{self, StrKind, Tk};
use codemap::py;

/// `len(s)`.
#[must_use]
pub fn chars(s: &str) -> usize {
    py::len(s)
}

/// `s[:n]`.
#[must_use]
pub fn head(s: &str, n: usize) -> &str {
    py::head(s, n)
}

/// `s.rsplit(sep, 1)[0]`.
#[must_use]
pub fn rsplit_first(s: &str, sep: char) -> &str {
    s.rsplit_once(sep).map_or(s, |(a, _)| a)
}

/// `repr(list_of_str)`.
#[must_use]
pub fn repr_list<S: AsRef<str>>(v: &[S]) -> String {
    format!("[{}]", v.iter().map(|s| py::repr_str(s.as_ref())).collect::<Vec<_>>().join(", "))
}

/// `repr(dict)` of string keys and already-rendered values, in order.
#[must_use]
pub fn repr_dict<K: AsRef<str>>(v: &[(K, String)]) -> String {
    format!("{{{}}}", v.iter().map(|(k, x)| format!("{}: {x}", py::repr_str(k.as_ref()))).collect::<Vec<_>>().join(", "))
}

/// `ast.get_docstring(ast.parse(text))`, whitespace-flattened callers aside: the module's first statement when it is
/// a plain string literal (implicitly concatenated parts included). None when there is none, or the tokenizer rejects
/// the file (the `SyntaxError` case).
#[must_use]
pub fn docstring(text: &str) -> Option<String> {
    let lexed = pylex::lex(text).ok()?;
    let mut value = String::new();
    let mut any = false;
    for t in &lexed.toks {
        match &t.tk {
            Tk::Str { value: v, kind: StrKind::Plain, .. } => {
                value.push_str(v);
                any = true;
            }
            Tk::Newline | Tk::Op(";") if any => return Some(cleandoc(&value)),
            _ => return None,
        }
    }
    any.then(|| cleandoc(&value))
}

/// `inspect.cleandoc(doc)`.
#[must_use]
pub fn cleandoc(doc: &str) -> String {
    let expanded: Vec<String> = doc.split('\n').map(expandtabs).collect();
    let mut margin = usize::MAX;
    for l in expanded.iter().skip(1) {
        let content = chars(l.trim_start_matches(py::space));
        if content > 0 {
            margin = margin.min(chars(l) - content);
        }
    }
    let mut lines: Vec<String> = Vec::new();
    for (i, l) in expanded.iter().enumerate() {
        if i == 0 {
            lines.push(l.trim_start_matches(py::space).to_owned());
        } else if margin < usize::MAX {
            lines.push(l.chars().skip(margin).collect());
        } else {
            lines.push(l.clone());
        }
    }
    while lines.last().is_some_and(String::is_empty) {
        lines.pop();
    }
    while lines.first().is_some_and(String::is_empty) {
        lines.remove(0);
    }
    lines.join("\n")
}

fn expandtabs(s: &str) -> String {
    let mut out = String::new();
    let mut col = 0;
    for c in s.chars() {
        if c == '\t' {
            let n = 8 - col % 8;
            out.push_str(&" ".repeat(n));
            col += n;
        } else {
            out.push(c);
            col = if c == '\n' || c == '\r' { 0 } else { col + 1 };
        }
    }
    out
}

/// codemap.py `write_utf8(path, text)`: each line right-stripped, UTF-8, `\n` line ends.
///
/// # Errors
/// The file cannot be written (Python's OSError text).
pub fn write_utf8(path: &Path, text: &str) -> Result<(), String> {
    let body: Vec<&str> = text.split('\n').map(py::rstrip).collect();
    std::fs::write(path, body.join("\n")).map_err(|e| os_error(&e, path))
}

/// The class name and text Python prints for a failed file operation.
#[must_use]
pub fn os_error(e: &std::io::Error, path: &Path) -> String {
    let (name, errno, what) = match e.kind() {
        std::io::ErrorKind::NotFound => ("FileNotFoundError", 2, "No such file or directory"),
        std::io::ErrorKind::PermissionDenied => ("PermissionError", 13, "Permission denied"),
        std::io::ErrorKind::IsADirectory => ("IsADirectoryError", 21, "Is a directory"),
        std::io::ErrorKind::NotADirectory => ("NotADirectoryError", 20, "Not a directory"),
        _ => return format!("OSError: {e}: '{}'", path.display()),
    };
    format!("{name}: [Errno {errno}] {what}: '{}'", path.display())
}

/// `Path(path).read_text(encoding='utf-8')`, failing with Python's exception line.
///
/// # Errors
/// The OSError or UnicodeDecodeError line.
pub fn read_text(path: &Path) -> Result<String, String> {
    let bytes = std::fs::read(path).map_err(|e| os_error(&e, path))?;
    match String::from_utf8(bytes) {
        Ok(s) => Ok(py::newlines(&s)),
        Err(e) => {
            let at = e.utf8_error().valid_up_to();
            let b = e.as_bytes()[at];
            Err(format!("UnicodeDecodeError: 'utf-8' codec can't decode byte 0x{b:02x} in position {at}: invalid start byte"))
        }
    }
}

/// `shlex.quote(s)`.
#[must_use]
pub fn shlex_quote(s: &str) -> String {
    if s.is_empty() {
        return "''".into();
    }
    if s.chars().all(|c| c.is_ascii_alphanumeric() || "@%+=:,./-_".contains(c)) {
        return s.to_owned();
    }
    format!("'{}'", s.replace('\'', "'\"'\"'"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_text_helpers() {
        assert_eq!(
            docstring("#!/usr/bin/env python3\n\"\"\"Build a pack.\n\n  More.\n\"\"\"\nimport x\n").as_deref(),
            Some("Build a pack.\n\nMore.")
        );
        assert_eq!(docstring("'a' 'b'\n").as_deref(), Some("ab"));
        assert_eq!(docstring("x = 1\n'not'\n"), None);
        assert_eq!(docstring("'a'.join(b)\n"), None);
        assert_eq!(docstring("b'bytes'\n"), None);
        assert_eq!(docstring("'''open\n"), None);
        assert_eq!(rsplit_first("a\nb\nc", '\n'), "a\nb");
        assert_eq!(repr_list(&["a", "it's"]), "['a', \"it's\"]");
        assert_eq!(repr_dict(&[("k", "2".to_owned())]), "{'k': 2}");
        assert_eq!(shlex_quote("a b'c"), "'a b'\"'\"'c'");
        assert_eq!(shlex_quote("host.x"), "host.x");
    }
}
