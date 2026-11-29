//! A JSON reader that keeps what `json.loads` keeps: object key order, int versus float, and the last value of a
//! repeated key (at the first key's place). Plus `repr()` of a value, for the messages that quote one.

use std::fmt::Write as _;

use crate::py;

#[derive(Debug, Clone, PartialEq)]
pub enum Value {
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
}
