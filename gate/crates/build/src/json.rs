//! The little JSON the build needs: the manifest written as Python's `json.dumps(man, indent=2)` wrote it (key order
//! kept, `ensure_ascii`), the CLI's one-line answers (`json.dumps(x)`), and a reader for a manifest handed to
//! `--isa-flags`. No dependency: the build crate compiles in every gate worktree.

use std::fmt::Write as _;

#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
    List(Vec<Value>),
    /// Key order kept.
    Obj(Vec<(String, Value)>),
}

impl Value {
    /// `d.get(k)` of an object.
    #[must_use]
    pub fn get(&self, k: &str) -> Option<&Value> {
        match self {
            Value::Obj(kv) => kv.iter().rev().find(|(x, _)| x == k).map(|(_, v)| v),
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
            Value::List(l) => !l.is_empty(),
            Value::Obj(o) => !o.is_empty(),
        }
    }
    /// A list of strings.
    #[must_use]
    pub fn strs<S: AsRef<str>>(v: &[S]) -> Value {
        Value::List(v.iter().map(|s| Value::Str(s.as_ref().to_owned())).collect())
    }
    /// `json.dumps(self, indent=indent)`.
    #[must_use]
    pub fn dumps(&self, indent: Option<usize>) -> String {
        let mut s = String::new();
        self.write(&mut s, indent, 0);
        s
    }
    fn write(&self, s: &mut String, indent: Option<usize>, depth: usize) {
        let nl = |s: &mut String, d: usize| {
            if let Some(n) = indent {
                s.push('\n');
                s.push_str(&" ".repeat(n * d));
            }
        };
        let sep = if indent.is_some() { "," } else { ", " };
        match self {
            Value::Null => s.push_str("null"),
            Value::Bool(b) => s.push_str(if *b { "true" } else { "false" }),
            Value::Int(i) => {
                let _ = write!(s, "{i}");
            }
            Value::Float(f) => {
                let _ = write!(s, "{f:?}");
            }
            Value::Str(t) => quote(s, t),
            Value::List(l) if l.is_empty() => s.push_str("[]"),
            Value::Obj(o) if o.is_empty() => s.push_str("{}"),
            Value::List(l) => {
                s.push('[');
                for (i, v) in l.iter().enumerate() {
                    if i > 0 {
                        s.push_str(sep);
                    }
                    nl(s, depth + 1);
                    v.write(s, indent, depth + 1);
                }
                nl(s, depth);
                s.push(']');
            }
            Value::Obj(o) => {
                s.push('{');
                for (i, (k, v)) in o.iter().enumerate() {
                    if i > 0 {
                        s.push_str(sep);
                    }
                    nl(s, depth + 1);
                    quote(s, k);
                    s.push_str(": ");
                    v.write(s, indent, depth + 1);
                }
                nl(s, depth);
                s.push('}');
            }
        }
    }
}

/// A JSON string as `json.dumps` writes it (`ensure_ascii`: non-ASCII as `\uXXXX`, surrogate pairs above the BMP).
fn quote(s: &mut String, t: &str) {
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
            c if !(' '..='~').contains(&c) => {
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

/// Parses one JSON document.
///
/// # Errors
/// Not JSON (the byte offset where it stops).
pub fn parse(text: &str) -> Result<Value, String> {
    let mut p = Parser { b: text.as_bytes(), i: 0 };
    let v = p.value()?;
    p.ws();
    if p.i != p.b.len() {
        return Err(format!("Extra data at {}", p.i));
    }
    Ok(v)
}

struct Parser<'a> {
    b: &'a [u8],
    i: usize,
}

impl Parser<'_> {
    fn ws(&mut self) {
        while self.b.get(self.i).is_some_and(u8::is_ascii_whitespace) {
            self.i += 1;
        }
    }
    fn err<T>(&self, what: &str) -> Result<T, String> {
        Err(format!("{what} at {}", self.i))
    }
    fn lit(&mut self, w: &str, v: Value) -> Result<Value, String> {
        if self.b[self.i..].starts_with(w.as_bytes()) {
            self.i += w.len();
            Ok(v)
        } else {
            self.err("Expecting value")
        }
    }
    fn value(&mut self) -> Result<Value, String> {
        self.ws();
        match self.b.get(self.i) {
            Some(b'n') => self.lit("null", Value::Null),
            Some(b't') => self.lit("true", Value::Bool(true)),
            Some(b'f') => self.lit("false", Value::Bool(false)),
            Some(b'"') => self.string().map(Value::Str),
            Some(b'[') => {
                self.i += 1;
                let mut l = Vec::new();
                self.ws();
                if self.b.get(self.i) == Some(&b']') {
                    self.i += 1;
                    return Ok(Value::List(l));
                }
                loop {
                    l.push(self.value()?);
                    self.ws();
                    match self.b.get(self.i) {
                        Some(b',') => self.i += 1,
                        Some(b']') => {
                            self.i += 1;
                            return Ok(Value::List(l));
                        }
                        _ => return self.err("Expecting ',' delimiter"),
                    }
                }
            }
            Some(b'{') => {
                self.i += 1;
                let mut o = Vec::new();
                self.ws();
                if self.b.get(self.i) == Some(&b'}') {
                    self.i += 1;
                    return Ok(Value::Obj(o));
                }
                loop {
                    self.ws();
                    if self.b.get(self.i) != Some(&b'"') {
                        return self.err("Expecting property name enclosed in double quotes");
                    }
                    let k = self.string()?;
                    self.ws();
                    if self.b.get(self.i) != Some(&b':') {
                        return self.err("Expecting ':' delimiter");
                    }
                    self.i += 1;
                    o.push((k, self.value()?));
                    self.ws();
                    match self.b.get(self.i) {
                        Some(b',') => self.i += 1,
                        Some(b'}') => {
                            self.i += 1;
                            return Ok(Value::Obj(o));
                        }
                        _ => return self.err("Expecting ',' delimiter"),
                    }
                }
            }
            Some(c) if *c == b'-' || c.is_ascii_digit() => {
                let st = self.i;
                while self.b.get(self.i).is_some_and(|c| c.is_ascii_digit() || b"+-.eE".contains(c)) {
                    self.i += 1;
                }
                let t = std::str::from_utf8(&self.b[st..self.i]).unwrap_or("");
                t.parse::<i64>().map(Value::Int).or_else(|_| t.parse::<f64>().map(Value::Float)).or_else(|_| self.err("Expecting value"))
            }
            _ => self.err("Expecting value"),
        }
    }
    fn hex4(&mut self) -> Result<u32, String> {
        let h = self.b.get(self.i..self.i + 4).and_then(|h| std::str::from_utf8(h).ok()).and_then(|h| u32::from_str_radix(h, 16).ok());
        self.i += 4;
        h.map_or_else(|| self.err("Invalid \\uXXXX escape"), Ok)
    }
    fn string(&mut self) -> Result<String, String> {
        self.i += 1;
        let mut out = Vec::new();
        loop {
            match self.b.get(self.i) {
                None => return self.err("Unterminated string"),
                Some(b'"') => {
                    self.i += 1;
                    return String::from_utf8(out).map_err(|e| e.to_string());
                }
                Some(b'\\') => {
                    let e = self.b.get(self.i + 1).copied();
                    self.i += 2;
                    let c = match e {
                        Some(b'"') => '"',
                        Some(b'\\') => '\\',
                        Some(b'/') => '/',
                        Some(b'b') => '\u{8}',
                        Some(b'f') => '\u{c}',
                        Some(b'n') => '\n',
                        Some(b'r') => '\r',
                        Some(b't') => '\t',
                        Some(b'u') => {
                            let mut u = self.hex4()?;
                            if (0xD800..0xDC00).contains(&u) && self.b[self.i..].starts_with(b"\\u") {
                                self.i += 2;
                                let lo = self.hex4()?;
                                u = 0x10000 + ((u - 0xD800) << 10) + (lo.wrapping_sub(0xDC00) & 0x3FF);
                            }
                            char::from_u32(u).unwrap_or('\u{fffd}')
                        }
                        _ => return self.err("Invalid \\escape"),
                    };
                    let mut buf = [0u8; 4];
                    out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
                }
                Some(&c) => {
                    out.push(c);
                    self.i += 1;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dumps_like_python() {
        let v = Value::Obj(vec![
            ("tag".into(), Value::Str("t\u{e9}\"1".into())),
            ("n".into(), Value::Int(-3)),
            ("flags".into(), Value::Obj(vec![("a".into(), Value::Bool(true)), ("b".into(), Value::Null)])),
            ("e".into(), Value::Obj(vec![])),
            ("l".into(), Value::strs(&["x", "y"])),
        ]);
        assert_eq!(
            v.dumps(Some(2)),
            "{\n  \"tag\": \"t\\u00e9\\\"1\",\n  \"n\": -3,\n  \"flags\": {\n    \"a\": true,\n    \"b\": null\n  },\n  \"e\": {},\n  \"l\": [\n    \"x\",\n    \"y\"\n  ]\n}"
        );
        assert_eq!(
            v.dumps(None),
            "{\"tag\": \"t\\u00e9\\\"1\", \"n\": -3, \"flags\": {\"a\": true, \"b\": null}, \"e\": {}, \"l\": [\"x\", \"y\"]}"
        );
        assert_eq!(parse(&v.dumps(Some(2))).unwrap(), v);
        assert_eq!(
            parse(" [1, 2.5, \"\\ud83d\\ude00\"] ").unwrap(),
            Value::List(vec![Value::Int(1), Value::Float(2.5), Value::Str("\u{1f600}".into())])
        );
        assert!(parse("{\"a\": }").is_err());
        assert!(parse("[1] x").is_err());
    }
}
