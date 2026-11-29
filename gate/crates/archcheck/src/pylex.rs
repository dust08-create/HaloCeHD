//! A Python 3.12 tokenizer, enough for the hot-path check: names, numbers, strings (prefixes, triple quotes, PEP 701
//! f-strings with nested quotes), operators, logical-line ends and bracket pairs, with the indentation of each line.
//! It reports the syntax errors a tokenizer sees (unterminated strings, unbalanced brackets, stray characters); it is
//! not a full parser.

/// String literal kinds (only plain strings take part in the check's constant handling).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StrKind {
    Plain,
    Bytes,
    Format,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Tk {
    Name(String),
    /// `int`: Some(value) for an int literal that fits 128 bits; `is_int` false for floats / imaginary numbers
    Num {
        raw: String,
        is_int: bool,
        int: Option<i128>,
    },
    Str {
        value: String,
        kind: StrKind,
        raw: String,
    },
    Op(&'static str),
    Newline,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Token {
    pub tk: Tk,
    /// 1-based line of the first character
    pub line: usize,
    /// indentation column of the physical line the token starts a logical line on (tabs to multiples of 8)
    pub indent: usize,
}

/// A tokenizer-level syntax error.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LexError {
    pub msg: String,
    pub line: usize,
}

/// The tokens of a file, and for each bracket token the index of its partner (`usize::MAX` otherwise).
#[derive(Debug, Default)]
pub struct Lexed {
    pub toks: Vec<Token>,
    pub partner: Vec<usize>,
}

const OPS3: [&str; 5] = ["**=", "//=", ">>=", "<<=", "..."];
const OPS2: [&str; 19] = ["->", ":=", "**", "//", "<<", ">>", "<=", ">=", "==", "!=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "@="];
const OPS1: [&str; 23] =
    ["(", ")", "[", "]", "{", "}", ",", ":", ";", ".", "+", "-", "*", "/", "%", "@", "&", "|", "^", "~", "<", ">", "="];
const PREFIXES: [&str; 11] = ["r", "u", "b", "br", "rb", "f", "fr", "rf", "t", "tr", "rt"];

fn id_start(c: char) -> bool {
    c == '_' || c.is_alphabetic()
}

fn id_cont(c: char) -> bool {
    c == '_' || c.is_alphanumeric()
}

fn err(msg: impl Into<String>, line: usize) -> LexError {
    LexError { msg: msg.into(), line }
}

/// Python's int literal value (underscores, 0x / 0o / 0b); None when it does not fit.
fn int_value(raw: &str) -> Option<i128> {
    let s: String = raw.chars().filter(|&c| c != '_').collect();
    let lower = s.to_ascii_lowercase();
    let (digits, radix) = if let Some(d) = lower.strip_prefix("0x") {
        (d.to_owned(), 16)
    } else if let Some(d) = lower.strip_prefix("0o") {
        (d.to_owned(), 8)
    } else if let Some(d) = lower.strip_prefix("0b") {
        (d.to_owned(), 2)
    } else {
        (lower, 10)
    };
    i128::from_str_radix(&digits, radix).ok()
}

/// Stands in a decoded string for a `\N{...}` escape this decoder cannot name; the hot-path check treats a hook name
/// holding it as hot (stricter than Python, never laxer).
pub const UNDECODED: char = '\u{FFFF}';

/// The character of a `\N{name}` escape for the ASCII names (letters, digits, LOW LINE, SPACE, HYPHEN-MINUS, FULL
/// STOP), case-insensitive as in Python; None for any other name.
fn named_char(name: &str) -> Option<char> {
    const DIGITS: [&str; 10] = ["ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE"];
    let up = name.trim().to_ascii_uppercase();
    let one = |rest: &str| {
        let mut cs = rest.chars();
        let c = cs.next()?;
        (cs.next().is_none() && c.is_ascii_uppercase()).then_some(c)
    };
    if let Some(r) = up.strip_prefix("LATIN CAPITAL LETTER ") {
        return one(r);
    }
    if let Some(r) = up.strip_prefix("LATIN SMALL LETTER ") {
        return one(r).map(|c| c.to_ascii_lowercase());
    }
    if let Some(r) = up.strip_prefix("DIGIT ") {
        let d = DIGITS.iter().position(|x| *x == r)?;
        return char::from_digit(u32::try_from(d).ok()?, 10);
    }
    match up.as_str() {
        "LOW LINE" => Some('_'),
        "SPACE" => Some(' '),
        "HYPHEN-MINUS" => Some('-'),
        "FULL STOP" => Some('.'),
        _ => None,
    }
}

/// Decodes the escapes of a non-raw string body as Python does: simple escapes, octal `\ooo`, `\xhh`, `\uXXXX`,
/// `\UXXXXXXXX`, `\N{name}` (unknown names become `UNDECODED`); an unknown escape keeps its backslash.
fn unescape(body: &[char]) -> String {
    let mut out = String::new();
    let mut i = 0;
    while i < body.len() {
        let c = body[i];
        if c != '\\' || i + 1 >= body.len() {
            out.push(c);
            i += 1;
            continue;
        }
        let e = body[i + 1];
        i += 2;
        let simple = match e {
            '\n' => Some(None),
            '\\' => Some(Some('\\')),
            '\'' => Some(Some('\'')),
            '"' => Some(Some('"')),
            'n' => Some(Some('\n')),
            't' => Some(Some('\t')),
            'r' => Some(Some('\r')),
            'a' => Some(Some('\u{7}')),
            'b' => Some(Some('\u{8}')),
            'f' => Some(Some('\u{c}')),
            'v' => Some(Some('\u{b}')),
            _ => None,
        };
        if let Some(ch) = simple {
            out.extend(ch);
            continue;
        }
        if ('0'..='7').contains(&e) {
            let mut v = e.to_digit(8).unwrap_or(0);
            let mut k = 0;
            while k < 2 && i < body.len() && ('0'..='7').contains(&body[i]) {
                v = v * 8 + body[i].to_digit(8).unwrap_or(0);
                i += 1;
                k += 1;
            }
            out.push(char::from_u32(v).unwrap_or(UNDECODED));
            continue;
        }
        if e == 'N' && body.get(i) == Some(&'{') {
            let close = body[i..].iter().position(|&x| x == '}').map(|p| i + p);
            let name: Option<String> = close.map(|c| body[i + 1..c].iter().collect());
            out.push(name.as_deref().and_then(named_char).unwrap_or(UNDECODED));
            i = close.map_or(body.len(), |c| c + 1);
            continue;
        }
        let width = match e {
            'x' => 2,
            'u' => 4,
            'U' => 8,
            _ => 0,
        };
        let hex: String = body[i..(i + width).min(body.len())].iter().collect();
        if width > 0
            && hex.len() == width
            && let Some(ch) = u32::from_str_radix(&hex, 16).ok().and_then(char::from_u32)
        {
            out.push(ch);
            i += width;
            continue;
        }
        out.push('\\');
        out.push(e);
    }
    out
}

/// The end of a string literal whose opening quote is at `q` (prefix already read): (end index, decoded value).
fn scan_string(c: &[char], q: usize, prefix: &str, line: usize) -> Result<(usize, String), LexError> {
    let n = c.len();
    let quote = c[q];
    let triple = q + 2 < n && c[q + 1] == quote && c[q + 2] == quote;
    let lower = prefix.to_ascii_lowercase();
    let raw = lower.contains('r');
    let fmt = lower.contains('f') || lower.contains('t');
    let mut j = q + if triple { 3 } else { 1 };
    let body_start = j;
    let mut line = line;
    loop {
        if j >= n {
            let what = if triple { "unterminated triple-quoted string literal" } else { "unterminated string literal" };
            return Err(err(what, line));
        }
        let ch = c[j];
        if ch == '\\' {
            if j + 1 < n && c[j + 1] == '\n' {
                line += 1;
            }
            j += 2;
            continue;
        }
        if ch == '\n' {
            if !triple {
                return Err(err("unterminated string literal", line));
            }
            line += 1;
            j += 1;
            continue;
        }
        if fmt && ch == '{' {
            if j + 1 < n && c[j + 1] == '{' {
                j += 2;
            } else {
                let (e, l) = skip_fexpr(c, j + 1, line)?;
                j = e;
                line = l;
            }
            continue;
        }
        if triple {
            if ch == quote && j + 2 < n && c[j + 1] == quote && c[j + 2] == quote {
                let body = &c[body_start..j];
                let value = if raw { body.iter().collect() } else { unescape(body) };
                return Ok((j + 3, value));
            }
        } else if ch == quote {
            let body = &c[body_start..j];
            let value = if raw { body.iter().collect() } else { unescape(body) };
            return Ok((j + 1, value));
        }
        j += 1;
    }
}

/// Skips an f-string replacement field from just after its `{` to just after the matching `}`: (end, line).
fn skip_fexpr(c: &[char], from: usize, line: usize) -> Result<(usize, usize), LexError> {
    let n = c.len();
    let mut depth = 0usize;
    let mut j = from;
    let mut line = line;
    while j < n {
        let ch = c[j];
        match ch {
            '\'' | '"' => {
                let mut p = j;
                while p > from && c[p - 1].is_ascii_alphabetic() {
                    p -= 1;
                }
                let pre: String = c[p..j].iter().collect();
                let pre = if PREFIXES.contains(&pre.to_ascii_lowercase().as_str()) { pre } else { String::new() };
                let (e, _) = scan_string(c, j, &pre, line)?;
                line += c[j..e].iter().filter(|&&x| x == '\n').count();
                j = e;
                continue;
            }
            '(' | '[' | '{' => depth += 1,
            ')' | ']' => depth = depth.saturating_sub(1),
            '}' => {
                if depth == 0 {
                    return Ok((j + 1, line));
                }
                depth -= 1;
            }
            '\n' => line += 1,
            _ => {}
        }
        j += 1;
    }
    Err(err("f-string: expecting '}'", line))
}

/// The end of the number literal starting at `s`, and whether it is an int (not a float or imaginary number).
fn scan_number(c: &[char], s: usize) -> (usize, bool) {
    let n = c.len();
    let digits = |mut i: usize, ok: fn(char) -> bool| {
        while i < n && (ok(c[i]) || c[i] == '_') {
            i += 1;
        }
        i
    };
    if c[s] == '0' && s + 1 < n && matches!(c[s + 1], 'x' | 'X' | 'o' | 'O' | 'b' | 'B') {
        return (digits(s + 2, |x| x.is_ascii_hexdigit()), true);
    }
    let mut is_int = true;
    let mut i = digits(s, |x| x.is_ascii_digit());
    if i < n && c[i] == '.' {
        is_int = false;
        i = digits(i + 1, |x| x.is_ascii_digit());
    }
    if i < n && matches!(c[i], 'e' | 'E') {
        let k = if i + 1 < n && matches!(c[i + 1], '+' | '-') { i + 2 } else { i + 1 };
        if k < n && c[k].is_ascii_digit() {
            is_int = false;
            i = digits(k, |x| x.is_ascii_digit());
        }
    }
    if i < n && matches!(c[i], 'j' | 'J') {
        is_int = false;
        i += 1;
    }
    (i, is_int)
}

/// A name, or a string literal with its prefix, starting at `s`: (end, token).
fn scan_word(c: &[char], s: usize, line: usize) -> Result<(usize, Tk), LexError> {
    let n = c.len();
    let mut i = s;
    while i < n && id_cont(c[i]) {
        i += 1;
    }
    let word: String = c[s..i].iter().collect();
    let lower = word.to_ascii_lowercase();
    let quote = i < n && (c[i] == '\'' || c[i] == '"');
    if !quote || !(word.is_empty() || PREFIXES.contains(&lower.as_str())) {
        return Ok((i, Tk::Name(word)));
    }
    let (e, value) = scan_string(c, i, &word, line)?;
    let kind = if lower.contains('b') {
        StrKind::Bytes
    } else if lower.contains('f') || lower.contains('t') {
        StrKind::Format
    } else {
        StrKind::Plain
    };
    Ok((e, Tk::Str { value, kind, raw: c[s..e].iter().collect() }))
}

/// Bracket bookkeeping for the operator just pushed: openers stacked, closers paired with their opener.
fn pair(out: &mut Lexed, stack: &mut Vec<usize>, line: usize) -> Result<(), LexError> {
    let idx = out.toks.len() - 1;
    let Tk::Op(op) = out.toks[idx].tk else { return Ok(()) };
    match op {
        "(" | "[" | "{" => stack.push(idx),
        ")" | "]" | "}" => {
            let Some(open) = stack.pop() else {
                return Err(err(format!("unmatched '{op}'"), line));
            };
            let want = match &out.toks[open].tk {
                Tk::Op("(") => ")",
                Tk::Op("[") => "]",
                _ => "}",
            };
            if want != op {
                return Err(err(format!("closing parenthesis '{op}' does not match opening parenthesis"), line));
            }
            out.partner[open] = idx;
            out.partner[idx] = open;
        }
        _ => {}
    }
    Ok(())
}

/// Tokenizes a whole file (text with `\n` newlines).
///
/// # Errors
/// The syntax errors a tokenizer sees.
pub fn lex(src: &str) -> Result<Lexed, LexError> {
    let c: Vec<char> = src.chars().collect();
    let n = c.len();
    let mut out = Lexed::default();
    let mut stack: Vec<usize> = Vec::new();
    let mut i = 0;
    let mut line = 1;
    let mut at_bol = true;
    let mut indent = 0;
    let mut logical = false;
    let push = |out: &mut Lexed, tk: Tk, line: usize, indent: usize, logical: &mut bool| {
        out.toks.push(Token { tk, line, indent });
        out.partner.push(usize::MAX);
        *logical = true;
    };
    while i < n {
        if at_bol {
            let mut col = 0;
            while i < n && matches!(c[i], ' ' | '\t' | '\u{c}') {
                col = match c[i] {
                    ' ' => col + 1,
                    '\t' => (col / 8 + 1) * 8,
                    _ => 0,
                };
                i += 1;
            }
            at_bol = false;
            if !logical {
                indent = col;
            }
            continue;
        }
        let ch = c[i];
        match ch {
            ' ' | '\t' | '\u{c}' => i += 1,
            '#' => {
                while i < n && c[i] != '\n' {
                    i += 1;
                }
            }
            '\\' => {
                if i + 1 < n && c[i + 1] == '\n' {
                    i += 2;
                    line += 1;
                } else {
                    return Err(err("unexpected character after line continuation character", line));
                }
            }
            '\n' => {
                if stack.is_empty() && logical {
                    out.toks.push(Token { tk: Tk::Newline, line, indent });
                    out.partner.push(usize::MAX);
                    logical = false;
                }
                i += 1;
                line += 1;
                at_bol = true;
            }
            _ if ch == '\'' || ch == '"' || id_start(ch) => {
                let (e, tk) = scan_word(&c, i, line)?;
                push(&mut out, tk, line, indent, &mut logical);
                line += c[i..e].iter().filter(|&&x| x == '\n').count();
                i = e;
            }
            _ if ch.is_ascii_digit() || (ch == '.' && i + 1 < n && c[i + 1].is_ascii_digit()) => {
                let (e, is_int) = scan_number(&c, i);
                let raw: String = c[i..e].iter().collect();
                let int = if is_int { int_value(&raw) } else { None };
                push(&mut out, Tk::Num { raw, is_int, int }, line, indent, &mut logical);
                i = e;
            }
            _ => {
                let rest: String = c[i..(i + 3).min(n)].iter().collect();
                let op = OPS3
                    .iter()
                    .chain(OPS2.iter())
                    .chain(OPS1.iter())
                    .find(|op| rest.starts_with(**op))
                    .copied()
                    .ok_or_else(|| err(format!("invalid character '{ch}' (U+{:04X})", u32::from(ch)), line))?;
                i += op.chars().count();
                push(&mut out, Tk::Op(op), line, indent, &mut logical);
                pair(&mut out, &mut stack, line)?;
            }
        }
    }
    if let Some(&open) = stack.last() {
        let l = out.toks[open].line;
        return Err(err("'(' was never closed", l));
    }
    if logical {
        out.toks.push(Token { tk: Tk::Newline, line, indent });
        out.partner.push(usize::MAX);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kinds(src: &str) -> Vec<Tk> {
        lex(src).unwrap().toks.into_iter().map(|t| t.tk).collect()
    }

    #[test]
    fn fstring_with_nested_quotes_is_one_token() {
        let t = kinds("x = f\"{d[\"k\"]:>{w}} {{lit}}\"\n");
        assert_eq!(t.len(), 4);
        assert!(matches!(&t[2], Tk::Str { kind: StrKind::Format, .. }));
    }

    #[test]
    fn brackets_continue_lines_and_pair() {
        let l = lex("a = (1,\n     2)\nb\n").unwrap();
        let newlines = l.toks.iter().filter(|t| t.tk == Tk::Newline).count();
        assert_eq!(newlines, 2);
        assert_eq!(l.partner[2], 6);
    }

    #[test]
    fn errors_are_reported() {
        assert!(lex("x = 'abc\n").is_err());
        assert!(lex("x = (1\n").is_err());
        assert!(lex("x = 1)\n").is_err());
        assert!(lex("x = $\n").is_err());
        assert!(lex("s = '''a\nb'''\n").is_ok());
    }

    #[test]
    fn numbers() {
        let t = kinds("0x1D_6728 1.5 1e3 7j 0b11\n");
        let ints: Vec<Option<i128>> = t.iter().filter_map(|k| if let Tk::Num { int, .. } = k { Some(*int) } else { None }).collect();
        assert_eq!(ints, [Some(0x1D_6728), None, None, None, Some(3)]);
    }

    #[test]
    fn indentation_with_tabs() {
        let l = lex("def f():\n\tx = 1\n").unwrap();
        assert_eq!(l.toks[0].indent, 0);
        assert_eq!(l.toks[6].indent, 8);
    }
}
