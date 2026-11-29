//! A JSON reader that keeps what `json.loads` keeps: object key order, int versus float, and the last value of a
//! repeated key (at the first key's place). Plus `repr()` of a value, for the messages that quote one.

use std::fmt::Write as _;

use crate::py;

#[derive(Debug, Clone, PartialEq, Default)]
pub enum Value {
    #[default]
    Null,
    Bool(bool),
    Int(i128),
    Float(f64),
    Str(String),
    Arr(Vec<Value>),
    Obj(Vec<(String, Value)>),
}

static NULL: Value = Value::Null;

impl Value {
    /// `d.get(key)` (Null when absent or not an object).
    #[must_use]
    pub fn get(&self, key: &str) -> &Value {
        match self {
            Value::Obj(o) => o.iter().find(|(k, _)| k == key).map_or(&NULL, |(_, v)| v),
            _ => &NULL,
        }
    }
    /// `d[key]` for writing (None when absent or not an object).
    pub fn get_mut(&mut self, key: &str) -> Option<&mut Value> {
        match self {
            Value::Obj(o) => o.iter_mut().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }
    /// `a[i]` for writing (None when out of range or not an array).
    pub fn idx_mut(&mut self, i: usize) -> Option<&mut Value> {
        match self {
            Value::Arr(a) => a.get_mut(i),
            _ => None,
        }
    }
    #[must_use]
    pub fn has(&self, key: &str) -> bool {
        matches!(self, Value::Obj(o) if o.iter().any(|(k, _)| k == key))
    }
    #[must_use]
    pub fn str(&self) -> &str {
        match self {
            Value::Str(s) => s,
            _ => "",
        }
    }
    #[must_use]
    pub fn as_str(&self) -> Option<&str> {
        match self {
            Value::Str(s) => Some(s),
            _ => None,
        }
    }
    #[must_use]
    pub fn arr(&self) -> &[Value] {
        match self {
            Value::Arr(a) => a,
            _ => &[],
        }
    }
    #[must_use]
    pub fn obj(&self) -> &[(String, Value)] {
        match self {
            Value::Obj(o) => o,
            _ => &[],
        }
    }
    #[must_use]
    pub fn int(&self) -> Option<i128> {
        match self {
            Value::Int(i) => Some(*i),
            Value::Bool(b) => Some(i128::from(*b)),
            _ => None,
        }
    }
    /// Python truthiness.
    #[must_use]
    pub fn truthy(&self) -> bool {
        match self {
            Value::Null => false,
            Value::Bool(b) => *b,
            Value::Int(i) => *i != 0,
            Value::Float(f) => *f != 0.0,
            Value::Str(s) => !s.is_empty(),
            Value::Arr(a) => !a.is_empty(),
            Value::Obj(o) => !o.is_empty(),
        }
    }
    #[must_use]
    pub fn is_bool(&self) -> bool {
        matches!(self, Value::Bool(_))
    }
    /// `repr()` of the value as Python prints the loaded object.
    #[must_use]
    pub fn repr(&self) -> String {
        let mut s = String::new();
        self.repr_into(&mut s);
        s
    }
    fn repr_into(&self, s: &mut String) {
        match self {
            Value::Null => s.push_str("None"),
            Value::Bool(true) => s.push_str("True"),
            Value::Bool(false) => s.push_str("False"),
            Value::Int(i) => {
                let _ = write!(s, "{i}");
            }
            Value::Float(f) => s.push_str(&py::float_repr(*f)),
            Value::Str(t) => s.push_str(&py::repr_str(t)),
            Value::Arr(a) => {
                s.push('[');
                for (i, v) in a.iter().enumerate() {
                    if i > 0 {
                        s.push_str(", ");
                    }
                    v.repr_into(s);
                }
                s.push(']');
            }
            Value::Obj(o) => {
                s.push('{');
                for (i, (k, v)) in o.iter().enumerate() {
                    if i > 0 {
                        s.push_str(", ");
                    }
                    s.push_str(&py::repr_str(k));
                    s.push_str(": ");
                    v.repr_into(s);
                }
                s.push('}');
            }
        }
    }
}

impl From<&str> for Value {
    fn from(s: &str) -> Self {
        Value::Str(s.to_owned())
    }
}

impl From<String> for Value {
    fn from(s: String) -> Self {
        Value::Str(s)
    }
}

impl From<&String> for Value {
    fn from(s: &String) -> Self {
        Value::Str(s.clone())
    }
}

impl From<bool> for Value {
    fn from(b: bool) -> Self {
        Value::Bool(b)
    }
}

impl From<usize> for Value {
    fn from(n: usize) -> Self {
        Value::Int(i128::try_from(n).unwrap_or(i128::MAX))
    }
}

impl From<i128> for Value {
    fn from(n: i128) -> Self {
        Value::Int(n)
    }
}

impl<T: Into<Value>> From<Option<T>> for Value {
    fn from(o: Option<T>) -> Self {
        o.map_or(Value::Null, Into::into)
    }
}

impl<T: Into<Value>> From<Vec<T>> for Value {
    fn from(v: Vec<T>) -> Self {
        Value::Arr(v.into_iter().map(Into::into).collect())
    }
}

/// A JSON object from (key, value) pairs, in that order.
#[must_use]
pub fn obj(pairs: Vec<(&str, Value)>) -> Value {
    Value::Obj(pairs.into_iter().map(|(k, v)| (k.to_owned(), v)).collect())
}

/// A list of strings.
#[must_use]
pub fn strs<S: AsRef<str>>(v: &[S]) -> Value {
    Value::Arr(v.iter().map(|s| Value::Str(s.as_ref().to_owned())).collect())
}

/// How `json.dumps` writes: `sort_keys`, `ensure_ascii`, compact `(',', ':')` or default `(', ', ': ')` separators,
/// or an `indent` (whose item separator is `,`).
#[derive(Debug, Clone, Copy, Default)]
pub struct Dumps {
    pub sort_keys: bool,
    pub ensure_ascii: bool,
    pub compact: bool,
    pub indent: Option<usize>,
}

/// `json.dumps(value, ...)`.
#[must_use]
pub fn dumps(v: &Value, o: Dumps) -> String {
    let mut s = String::new();
    dump_into(v, o, 0, &mut s);
    s
}

fn dump_str(t: &str, ascii: bool, s: &mut String) {
    s.push('"');
    for c in t.chars() {
        match c {
            '"' => s.push_str("\\\""),
            '\\' => s.push_str("\\\\"),
            '\n' => s.push_str("\\n"),
            '\r' => s.push_str("\\r"),
            '\t' => s.push_str("\\t"),
            '\u{8}' => s.push_str("\\b"),
            '\u{c}' => s.push_str("\\f"),
            c if (c as u32) < 0x20 || (ascii && (c as u32) > 0x7e) => {
                let mut buf = [0u16; 2];
                for u in c.encode_utf16(&mut buf) {
                    let _ = write!(s, "\\u{u:04x}");
                }
            }
            c => s.push(c),
        }
    }
    s.push('"');
}

fn dump_into(v: &Value, o: Dumps, depth: usize, s: &mut String) {
    let (item, key) = match (o.indent, o.compact) {
        (Some(_), _) => (",", ": "),
        (None, true) => (",", ":"),
        (None, false) => (", ", ": "),
    };
    let newline = |s: &mut String, d: usize| {
        if let Some(n) = o.indent {
            s.push('\n');
            s.push_str(&" ".repeat(n * d));
        }
    };
    match v {
        Value::Null => s.push_str("null"),
        Value::Bool(true) => s.push_str("true"),
        Value::Bool(false) => s.push_str("false"),
        Value::Int(i) => {
            let _ = write!(s, "{i}");
        }
        Value::Float(f) => {
            if f.is_nan() {
                s.push_str("NaN");
            } else if f.is_infinite() {
                s.push_str(if *f > 0.0 { "Infinity" } else { "-Infinity" });
            } else {
                s.push_str(&py::float_repr(*f));
            }
        }
        Value::Str(t) => dump_str(t, o.ensure_ascii, s),
        Value::Arr(a) => {
            if a.is_empty() {
                s.push_str("[]");
                return;
            }
            s.push('[');
            for (i, x) in a.iter().enumerate() {
                if i > 0 {
                    s.push_str(item);
                }
                newline(s, depth + 1);
                dump_into(x, o, depth + 1, s);
            }
            newline(s, depth);
            s.push(']');
        }
        Value::Obj(m) => {
            if m.is_empty() {
                s.push_str("{}");
                return;
            }
            let mut pairs: Vec<&(String, Value)> = m.iter().collect();
            if o.sort_keys {
                pairs.sort_by(|a, b| a.0.cmp(&b.0));
            }
            s.push('{');
            for (i, (k, x)) in pairs.into_iter().enumerate() {
                if i > 0 {
                    s.push_str(item);
                }
                newline(s, depth + 1);
                dump_str(k, o.ensure_ascii, s);
                s.push_str(key);
                dump_into(x, o, depth + 1, s);
            }
            newline(s, depth);
            s.push('}');
        }
    }
}

struct P<'a> {
    s: &'a [u8],
    i: usize,
}

impl P<'_> {
    fn ws(&mut self) {
        while self.i < self.s.len() && matches!(self.s[self.i], b' ' | b'\t' | b'\n' | b'\r') {
            self.i += 1;
        }
    }
    fn err<T>(&self, what: &str) -> Result<T, String> {
        // json.JSONDecodeError: "msg: line L column C (char P)", P counted in characters
        let before = String::from_utf8_lossy(&self.s[..self.i.min(self.s.len())]);
        let pos = before.chars().count();
        let line = before.matches('\n').count() + 1;
        let col = before.rfind('\n').map_or(pos + 1, |nl| pos - before[..nl].chars().count());
        Err(format!("{what}: line {line} column {col} (char {pos})"))
    }
    fn value(&mut self, depth: usize) -> Result<Value, String> {
        if depth > 500 {
            return self.err("nesting too deep");
        }
        self.ws();
        let Some(&c) = self.s.get(self.i) else { return self.err("Expecting value") };
        match c {
            b'{' => {
                self.i += 1;
                let mut o: Vec<(String, Value)> = Vec::new();
                self.ws();
                if self.s.get(self.i) == Some(&b'}') {
                    self.i += 1;
                    return Ok(Value::Obj(o));
                }
                loop {
                    self.ws();
                    if self.s.get(self.i) != Some(&b'"') {
                        return self.err("Expecting property name enclosed in double quotes");
                    }
                    let k = self.string()?;
                    self.ws();
                    if self.s.get(self.i) != Some(&b':') {
                        return self.err("Expecting ':' delimiter");
                    }
                    self.i += 1;
                    let v = self.value(depth + 1)?;
                    if let Some(slot) = o.iter_mut().find(|(kk, _)| *kk == k) {
                        slot.1 = v;
                    } else {
                        o.push((k, v));
                    }
                    self.ws();
                    match self.s.get(self.i) {
                        Some(b',') => self.i += 1,
                        Some(b'}') => {
                            self.i += 1;
                            return Ok(Value::Obj(o));
                        }
                        _ => return self.err("Expecting ',' delimiter"),
                    }
                }
            }
            b'[' => {
                self.i += 1;
                let mut a = Vec::new();
                self.ws();
                if self.s.get(self.i) == Some(&b']') {
                    self.i += 1;
                    return Ok(Value::Arr(a));
                }
                loop {
                    a.push(self.value(depth + 1)?);
                    self.ws();
                    match self.s.get(self.i) {
                        Some(b',') => self.i += 1,
                        Some(b']') => {
                            self.i += 1;
                            return Ok(Value::Arr(a));
                        }
                        _ => return self.err("Expecting ',' delimiter"),
                    }
                }
            }
            b'"' => Ok(Value::Str(self.string()?)),
            b't' if self.s[self.i..].starts_with(b"true") => {
                self.i += 4;
                Ok(Value::Bool(true))
            }
            b'f' if self.s[self.i..].starts_with(b"false") => {
                self.i += 5;
                Ok(Value::Bool(false))
            }
            b'n' if self.s[self.i..].starts_with(b"null") => {
                self.i += 4;
                Ok(Value::Null)
            }
            b'-' | b'0'..=b'9' => self.number(),
            _ => self.err("Expecting value"),
        }
    }
    fn number(&mut self) -> Result<Value, String> {
        let st = self.i;
        if self.s[self.i] == b'-' {
            self.i += 1;
        }
        let digits = |p: &mut Self| {
            let a = p.i;
            while p.i < p.s.len() && p.s[p.i].is_ascii_digit() {
                p.i += 1;
            }
            p.i > a
        };
        if !digits(self) {
            return self.err("Expecting value");
        }
        let mut float = false;
        if self.s.get(self.i) == Some(&b'.') {
            let save = self.i;
            self.i += 1;
            if digits(self) {
                float = true;
            } else {
                self.i = save;
            }
        }
        if matches!(self.s.get(self.i), Some(b'e' | b'E')) {
            let save = self.i;
            self.i += 1;
            if matches!(self.s.get(self.i), Some(b'+' | b'-')) {
                self.i += 1;
            }
            if digits(self) {
                float = true;
            } else {
                self.i = save;
            }
        }
        let t = std::str::from_utf8(&self.s[st..self.i]).map_err(|e| e.to_string())?;
        if float { t.parse().map(Value::Float).map_err(|e| e.to_string()) } else { t.parse().map(Value::Int).map_err(|e| e.to_string()) }
    }
    fn string(&mut self) -> Result<String, String> {
        self.i += 1;
        let mut out = String::new();
        loop {
            let st = self.i;
            while self.i < self.s.len() && self.s[self.i] != b'"' && self.s[self.i] != b'\\' {
                if self.s[self.i] < 0x20 {
                    return self.err("Invalid control character");
                }
                self.i += 1;
            }
            out.push_str(std::str::from_utf8(&self.s[st..self.i]).map_err(|e| e.to_string())?);
            match self.s.get(self.i) {
                Some(b'"') => {
                    self.i += 1;
                    return Ok(out);
                }
                Some(b'\\') => {
                    self.i += 1;
                    let Some(&e) = self.s.get(self.i) else { return self.err("Unterminated string") };
                    self.i += 1;
                    match e {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\u{8}'),
                        b'f' => out.push('\u{c}'),
                        b'n' => out.push('\n'),
                        b'r' => out.push('\r'),
                        b't' => out.push('\t'),
                        b'u' => {
                            let mut cp = self.hex4()?;
                            if (0xD800..0xDC00).contains(&cp) && self.s[self.i..].starts_with(b"\\u") {
                                let save = self.i;
                                self.i += 2;
                                let lo = self.hex4()?;
                                if (0xDC00..0xE000).contains(&lo) {
                                    cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                                } else {
                                    self.i = save;
                                }
                            }
                            out.push(char::from_u32(cp).unwrap_or('\u{fffd}'));
                        }
                        _ => return self.err("Invalid \\escape"),
                    }
                }
                _ => return self.err("Unterminated string starting at"),
            }
        }
    }
    fn hex4(&mut self) -> Result<u32, String> {
        let h = self.s.get(self.i..self.i + 4).and_then(|b| std::str::from_utf8(b).ok());
        let v = h.and_then(|h| u32::from_str_radix(h, 16).ok());
        match v {
            Some(v) => {
                self.i += 4;
                Ok(v)
            }
            None => self.err("Invalid \\uXXXX escape"),
        }
    }
}

/// `json.loads(text)`.
///
/// # Errors
/// The text is not JSON (the message names the position, like Python's).
pub fn parse(text: &str) -> Result<Value, String> {
    let mut p = P { s: text.as_bytes(), i: 0 };
    let v = p.value(0)?;
    p.ws();
    if p.i != p.s.len() {
        return p.err("Extra data");
    }
    Ok(v)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn order_types_and_repr() {
        let v = parse(r#"{"b": 1, "a": [true, null, 1.5, "x'y"], "b": 2, "u": "Ã©ðŸ˜€"}"#).unwrap();
        assert_eq!(v.obj().iter().map(|(k, _)| k.as_str()).collect::<Vec<_>>(), ["b", "a", "u"]);
        assert_eq!(v.get("b"), &Value::Int(2));
        assert_eq!(v.get("u").str(), "Ã©ðŸ˜€");
        assert_eq!(v.repr(), "{'b': 2, 'a': [True, None, 1.5, \"x'y\"], 'u': 'Ã©ðŸ˜€'}");
        assert!(parse("[1,]").is_err());
    }

    #[test]
    fn dumps_as_python() {
        let v = parse(r#"{"b": [1, 2.5, null, true], "a": "x\"é\n\u0001", "c": {}}"#).unwrap();
        let compact = Dumps { sort_keys: true, compact: true, ..Dumps::default() };
        assert_eq!(dumps(&v, compact), "{\"a\":\"x\\\"\u{e9}\\n\\u0001\",\"b\":[1,2.5,null,true],\"c\":{}}");
        let ascii = Dumps { ensure_ascii: true, ..Dumps::default() };
        assert_eq!(dumps(&v, ascii), "{\"b\": [1, 2.5, null, true], \"a\": \"x\\\"\\u00e9\\n\\u0001\", \"c\": {}}");
        let indent = Dumps { indent: Some(2), ..Dumps::default() };
        assert_eq!(dumps(&parse("{\"a\": [1], \"b\": []}").unwrap(), indent), "{\n  \"a\": [\n    1\n  ],\n  \"b\": []\n}");
    }
}
