//! Python semantics the port has to keep: text-mode reads, `str.splitlines`, `str.strip`, `str.split()`, `csv`,
//! `html.escape`, `repr`, `re` word boundaries, and character (not byte) lengths.

use std::fmt::Write as _;
use std::path::Path;

/// `Path.read_text(encoding='utf-8', errors='replace')`: universal newlines, invalid UTF-8 replaced.
///
/// # Errors
/// The file cannot be read.
pub fn read_lossy(path: &Path) -> std::io::Result<String> {
    let bytes = std::fs::read(path)?;
    Ok(newlines(&String::from_utf8_lossy(&bytes)))
}

/// `Path.read_text()`: strict UTF-8 (a decode error is a `ValueError` in Python), universal newlines.
///
/// # Errors
/// The file cannot be read or is not UTF-8.
pub fn read_text(path: &Path) -> Result<String, String> {
    let bytes = std::fs::read(path).map_err(|e| io_msg(&e, path))?;
    let s = String::from_utf8(bytes).map_err(|_| format!("'utf-8' codec can't decode {}", path.display()))?;
    Ok(newlines(&s))
}

/// `open(path, newline='')`: strict UTF-8, newlines kept.
///
/// # Errors
/// The file cannot be read or is not UTF-8.
pub fn read_raw(path: &Path) -> Result<String, String> {
    let bytes = std::fs::read(path).map_err(|e| io_msg(&e, path))?;
    String::from_utf8(bytes).map_err(|_| format!("'utf-8' codec can't decode {}", path.display()))
}

/// The text Python prints for a failed open: `[Errno 2] No such file or directory: 'path'`.
#[must_use]
pub fn io_msg(e: &std::io::Error, path: &Path) -> String {
    let what = match e.kind() {
        std::io::ErrorKind::NotFound => "[Errno 2] No such file or directory".to_owned(),
        _ => e.to_string(),
    };
    format!("{what}: '{}'", path.display())
}

#[must_use]
pub fn newlines(s: &str) -> String {
    if s.contains('\r') { s.replace("\r\n", "\n").replace('\r', "\n") } else { s.to_owned() }
}

/// `str.isspace()`.
#[must_use]
pub fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// Regex `\w` for `str` patterns.
#[must_use]
pub fn word(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

/// `str.strip()`.
#[must_use]
pub fn strip(s: &str) -> &str {
    s.trim_matches(space)
}

/// `str.rstrip()`.
#[must_use]
pub fn rstrip(s: &str) -> &str {
    s.trim_end_matches(space)
}

/// `str.strip(chars)`.
#[must_use]
pub fn strip_set<'a>(s: &'a str, set: &str) -> &'a str {
    s.trim_matches(|c| set.contains(c))
}

/// `str.split()`.
#[must_use]
pub fn split_ws(s: &str) -> Vec<&str> {
    s.split(space).filter(|p| !p.is_empty()).collect()
}

/// `' '.join(s.split())`.
#[must_use]
pub fn squash(s: &str) -> String {
    split_ws(s).join(" ")
}

fn line_break(c: char) -> bool {
    matches!(c, '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

/// `str.splitlines(keepends)`.
#[must_use]
pub fn splitlines_keep(s: &str, keep: bool) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut it = s.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        if line_break(c) {
            let mut end = i + c.len_utf8();
            if c == '\r' && it.peek().is_some_and(|&(_, n)| n == '\n') {
                it.next();
                end += 1;
            }
            out.push(if keep { &s[start..end] } else { &s[start..i] });
            start = end;
        }
    }
    if start < s.len() {
        out.push(&s[start..]);
    }
    out
}

/// `str.splitlines()`.
#[must_use]
pub fn splitlines(s: &str) -> Vec<&str> {
    splitlines_keep(s, false)
}

/// `s[:n]` in characters.
#[must_use]
pub fn head(s: &str, n: usize) -> &str {
    s.char_indices().nth(n).map_or(s, |(i, _)| &s[..i])
}

/// `len(s)` in characters.
#[must_use]
pub fn len(s: &str) -> usize {
    s.chars().count()
}

/// Whether `\b` holds at byte offset `i` of `s`.
#[must_use]
pub fn boundary(s: &str, i: usize) -> bool {
    let before = s[..i].chars().next_back().is_some_and(word);
    let after = s[i..].chars().next().is_some_and(word);
    before != after
}

/// Byte offsets of `\bNAME\b` (NAME a literal) in `s`, as `re.finditer(r'\b' + re.escape(name) + r'\b', s)`.
#[must_use]
pub fn find_words(s: &str, name: &str) -> Vec<usize> {
    let mut out = Vec::new();
    if name.is_empty() {
        return out;
    }
    let mut from = 0;
    while let Some(p) = s[from..].find(name) {
        let at = from + p;
        if boundary(s, at) && boundary(s, at + name.len()) {
            out.push(at);
            from = at + name.len();
        } else {
            from = at + s[at..].chars().next().map_or(1, char::len_utf8);
        }
    }
    out
}

/// `html.escape(s, quote=True)`.
#[must_use]
pub fn html_escape(s: &str) -> String {
    let mut o = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '&' => o.push_str("&amp;"),
            '<' => o.push_str("&lt;"),
            '>' => o.push_str("&gt;"),
            '"' => o.push_str("&quot;"),
            '\'' => o.push_str("&#x27;"),
            _ => o.push(c),
        }
    }
    o
}

/// `str.casefold()` (lowercase is the same for the text these checks see, plus the German sharp s).
#[must_use]
pub fn casefold(s: &str) -> String {
    s.to_lowercase().replace('ß', "ss")
}

/// `repr(str)`.
#[must_use]
pub fn repr_str(s: &str) -> String {
    let q = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut o = String::new();
    o.push(q);
    for c in s.chars() {
        match c {
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if c == q => {
                o.push('\\');
                o.push(c);
            }
            c if (c as u32) < 0x20 || c as u32 == 0x7f => {
                let _ = write!(o, "\\x{:02x}", c as u32);
            }
            c => o.push(c),
        }
    }
    o.push(q);
    o
}

/// One `csv.writer(delimiter='\t', lineterminator='\n')` row (QUOTE_MINIMAL).
pub fn csv_row<S: AsRef<str>>(out: &mut String, fields: &[S]) {
    for (i, f) in fields.iter().enumerate() {
        if i > 0 {
            out.push('\t');
        }
        let f = f.as_ref();
        if f.contains(['\t', '"', '\n', '\r']) {
            out.push('"');
            out.push_str(&f.replace('"', "\"\""));
            out.push('"');
        } else {
            out.push_str(f);
        }
    }
    out.push('\n');
}

/// `csv.reader(stream, delimiter='\t')` over text read with `newline=''`: rows of fields, blank lines dropped as
/// `DictReader` does.
#[must_use]
pub fn csv_rows(text: &str) -> Vec<Vec<String>> {
    let mut rows = Vec::new();
    let mut row: Vec<String> = Vec::new();
    let mut field = String::new();
    let mut quoted = false;
    let mut in_quotes = false;
    let mut started = false;
    let cs: Vec<char> = text.chars().collect();
    let mut i = 0;
    let finish = |row: &mut Vec<String>, rows: &mut Vec<Vec<String>>| {
        if !row.is_empty() {
            rows.push(std::mem::take(row));
        }
    };
    while i < cs.len() {
        let c = cs[i];
        if in_quotes {
            if c == '"' {
                if cs.get(i + 1) == Some(&'"') {
                    field.push('"');
                    i += 1;
                } else {
                    in_quotes = false;
                }
            } else {
                field.push(c);
            }
        } else if c == '"' && !started {
            in_quotes = true;
            quoted = true;
            started = true;
        } else if c == '\t' {
            row.push(std::mem::take(&mut field));
            started = false;
            quoted = false;
        } else if c == '\n' || c == '\r' {
            if started || !row.is_empty() || quoted {
                row.push(std::mem::take(&mut field));
            }
            if c == '\r' && cs.get(i + 1) == Some(&'\n') {
                i += 1;
            }
            finish(&mut row, &mut rows);
            started = false;
            quoted = false;
        } else {
            field.push(c);
            started = true;
        }
        i += 1;
    }
    if started || !row.is_empty() || quoted {
        row.push(field);
    }
    finish(&mut row, &mut rows);
    rows
}

/// `csv.DictReader`: the header and one map per row (a missing value is None, as `restval`).
#[must_use]
pub fn dict_rows(text: &str) -> (Vec<String>, Vec<Vec<Option<String>>>) {
    let mut rows = csv_rows(text).into_iter();
    let header = rows.next().unwrap_or_default();
    let n = header.len();
    let body = rows
        .map(|r| {
            let mut v: Vec<Option<String>> = r.into_iter().map(Some).collect();
            v.resize(n, None);
            v.truncate(n);
            v
        })
        .collect();
    (header, body)
}

/// Python's `%.2f`.
#[must_use]
pub fn f2(v: f64) -> String {
    format!("{v:.2}")
}

/// `repr(float)`: shortest round trip, scientific outside 1e-4 .. 1e16.
#[must_use]
pub fn float_repr(v: f64) -> String {
    if v.is_nan() {
        return "nan".into();
    }
    if v.is_infinite() {
        return if v > 0.0 { "inf".into() } else { "-inf".into() };
    }
    if v == 0.0 {
        return if v.is_sign_negative() { "-0.0".into() } else { "0.0".into() };
    }
    let e = format!("{v:e}");
    let (mant, exp) = e.split_once('e').unwrap_or((&e, "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    let neg = mant.starts_with('-');
    let digits: String = mant.chars().filter(char::is_ascii_digit).collect();
    let sign = if neg { "-" } else { "" };
    if (-4..16).contains(&exp) {
        let n = i32::try_from(digits.len()).unwrap_or(0);
        let s = if exp >= n - 1 {
            format!("{digits}{}.0", "0".repeat(usize::try_from(exp - n + 1).unwrap_or(0)))
        } else if exp >= 0 {
            let k = usize::try_from(exp + 1).unwrap_or(0);
            format!("{}.{}", &digits[..k], &digits[k..])
        } else {
            format!("0.{}{digits}", "0".repeat(usize::try_from(-exp - 1).unwrap_or(0)))
        };
        format!("{sign}{s}")
    } else {
        let m = if digits.len() > 1 { format!("{}.{}", &digits[..1], &digits[1..]) } else { digits };
        let es = if exp < 0 { '-' } else { '+' };
        format!("{sign}{m}e{es}{:02}", exp.abs())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_text_rules() {
        assert_eq!(splitlines("a\nb\r\nc\x0cd\n"), vec!["a", "b", "c", "d"]);
        assert_eq!(splitlines_keep("a\nb", true), vec!["a\n", "b"]);
        assert_eq!(splitlines(""), Vec::<&str>::new());
        assert_eq!(head("é1234", 2), "é1");
        assert_eq!(find_words("a ab a_b b a", "a"), vec![0, 11]);
        assert_eq!(repr_str("it's"), "\"it's\"");
        assert_eq!(float_repr(1e-5), "1e-05");
        assert_eq!(float_repr(99.5), "99.5");
        assert_eq!(float_repr(100.0), "100.0");
        assert_eq!(float_repr(1e16), "1e+16");
        let mut s = String::new();
        csv_row(&mut s, &["a\tb", "c\"d", "e"]);
        assert_eq!(s, "\"a\tb\"\t\"c\"\"d\"\te\n");
        assert_eq!(csv_rows(&s), vec![vec!["a\tb".to_owned(), "c\"d".into(), "e".into()]]);
        assert_eq!(csv_rows("a\t\n\nb\tc\r\n"), vec![vec!["a".to_owned(), String::new()], vec!["b".into(), "c".into()]]);
    }
}
