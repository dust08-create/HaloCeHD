//! The bounded integer-expression evaluator of tools/ctx/fragcheck.py `Sizes`: `#define` / `equ` / enum constants
//! and typedef sizes from every indexed file. An expression is evaluated the way `ast.parse(expr, mode='eval')` plus
//! the evaluator's node subset do: Python syntax, ints only, `+ - * / // % << >> | &`, unary `+ - ~`, names that
//! resolve to exactly one definition; anything else is unknown (None).

use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap};

use crate::index::{Index, Res, close_at, masked, re, split_args};
use crate::py;

const LIMIT: i128 = 1 << 63;

/// (name, file, kind, type) of a resource size lookup.
type ResKey = (String, String, String, Option<String>);

pub struct Sizes<'a> {
    ix: &'a Index,
    constants: HashMap<String, BTreeSet<String>>,
    local: HashMap<String, HashMap<String, BTreeSet<String>>>,
    types: HashMap<String, i128>,
    names: RefCell<HashMap<(String, String), Option<i128>>>,
    resources: RefCell<HashMap<ResKey, Option<i128>>>,
}

const TYPES: [(&str, i128); 26] = [
    ("char", 1),
    ("u8", 1),
    ("s8", 1),
    ("uint8_t", 1),
    ("int8_t", 1),
    ("short", 2),
    ("short int", 2),
    ("u16", 2),
    ("s16", 2),
    ("uint16_t", 2),
    ("int16_t", 2),
    ("int", 4),
    ("long", 4),
    ("long int", 4),
    ("u32", 4),
    ("s32", 4),
    ("float", 4),
    ("uint32_t", 4),
    ("int32_t", 4),
    ("size_t", 4),
    ("long long", 8),
    ("u64", 8),
    ("s64", 8),
    ("uint64_t", 8),
    ("int64_t", 8),
    ("double", 8),
];

#[derive(Debug, Clone, PartialEq)]
enum T {
    Num(Option<i128>),
    Name(String),
    Op(&'static str),
    End,
}

const KEYWORDS: [&str; 35] = [
    "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del", "elif", "else", "except",
    "finally", "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try",
    "while", "with", "yield",
];

/// Python tokens of an eval-mode expression; None for anything outside the evaluator's subset or a syntax error.
fn tokens(s: &str) -> Option<Vec<T>> {
    const OPS: [&str; 14] = ["**", "//", "<<", ">>", "(", ")", "+", "-", "*", "/", "%", "|", "&", "~"];
    let c: Vec<char> = s.chars().collect();
    let mut out = Vec::new();
    let mut i = 0;
    let mut depth = 0i32;
    let mut ended = false;
    while i < c.len() {
        let ch = c[i];
        if ch == ' ' || ch == '\t' || ch == '\u{c}' {
            i += 1;
            continue;
        }
        if ch == '#' {
            while i < c.len() && c[i] != '\n' {
                i += 1;
            }
            continue;
        }
        if ch == '\n' || ch == '\r' {
            if depth == 0 {
                ended = true;
            }
            i += 1;
            continue;
        }
        if ended {
            return None;
        }
        if ch.is_ascii_digit() || (ch == '.' && c.get(i + 1).is_some_and(char::is_ascii_digit)) {
            let st = i;
            while i < c.len() && (py::word(c[i]) || c[i] == '.') {
                i += 1;
            }
            let raw: String = c[st..i].iter().collect();
            out.push(T::Num(Some(int_literal(&raw)?)));
            continue;
        }
        if py::word(ch) {
            let st = i;
            while i < c.len() && py::word(c[i]) {
                i += 1;
            }
            let w: String = c[st..i].iter().collect();
            if KEYWORDS.contains(&w.as_str()) {
                return None;
            }
            out.push(T::Name(w));
            continue;
        }
        let rest: String = c[i..(i + 2).min(c.len())].iter().collect();
        let op = OPS.iter().find(|o| rest.starts_with(**o))?;
        match *op {
            "(" => depth += 1,
            ")" => depth -= 1,
            _ => {}
        }
        i += op.chars().count();
        out.push(T::Op(op));
    }
    out.push(T::End);
    Some(out)
}

/// A Python int literal (`0x1f`, `0o7`, `0b1`, `1_000`, `0`, `00`); None for floats, leading zeros or bad digits.
fn int_literal(raw: &str) -> Option<i128> {
    let lower = raw.to_ascii_lowercase();
    let (digits, radix) = if let Some(d) = lower.strip_prefix("0x") {
        (d, 16)
    } else if let Some(d) = lower.strip_prefix("0o") {
        (d, 8)
    } else if let Some(d) = lower.strip_prefix("0b") {
        (d, 2)
    } else {
        (lower.as_str(), 10)
    };
    let d = if radix == 10 { digits } else { digits.strip_prefix('_').unwrap_or(digits) };
    if d.is_empty() || d.starts_with('_') || d.ends_with('_') || d.contains("__") {
        return None;
    }
    let clean: String = d.chars().filter(|&ch| ch != '_').collect();
    if !clean.chars().all(|ch| ch.is_digit(radix)) {
        return None;
    }
    if radix == 10 && clean.len() > 1 && clean.starts_with('0') && !clean.chars().all(|ch| ch == '0') {
        return None;
    }
    i128::from_str_radix(&clean, radix).ok()
}

#[derive(Debug)]
enum E {
    Int(i128),
    Name(String),
    Un(&'static str, Box<E>),
    Bin(&'static str, Box<E>, Box<E>),
}

struct Parser {
    t: Vec<T>,
    i: usize,
}

impl Parser {
    fn peek(&self) -> &T {
        &self.t[self.i]
    }
    fn op(&self) -> Option<&'static str> {
        match self.peek() {
            T::Op(o) => Some(o),
            _ => None,
        }
    }
    fn bin(&mut self, ops: &[&'static str], next: fn(&mut Self) -> Option<E>) -> Option<E> {
        let mut l = next(self)?;
        while let Some(o) = self.op().filter(|o| ops.contains(o)) {
            self.i += 1;
            let r = next(self)?;
            l = E::Bin(o, Box::new(l), Box::new(r));
        }
        Some(l)
    }
    fn or(&mut self) -> Option<E> {
        self.bin(&["|"], Self::and)
    }
    fn and(&mut self) -> Option<E> {
        self.bin(&["&"], Self::shift)
    }
    fn shift(&mut self) -> Option<E> {
        self.bin(&["<<", ">>"], Self::arith)
    }
    fn arith(&mut self) -> Option<E> {
        self.bin(&["+", "-"], Self::term)
    }
    fn term(&mut self) -> Option<E> {
        self.bin(&["*", "/", "//", "%"], Self::factor)
    }
    fn factor(&mut self) -> Option<E> {
        if let Some(o) = self.op().filter(|o| ["+", "-", "~"].contains(o)) {
            self.i += 1;
            return Some(E::Un(o, Box::new(self.factor()?)));
        }
        let a = self.atom()?;
        // `**`, calls, subscripts and attributes are outside the subset
        if matches!(self.op(), Some("**" | "(")) {
            return None;
        }
        Some(a)
    }
    fn atom(&mut self) -> Option<E> {
        let t = self.peek().clone();
        self.i += 1;
        match t {
            T::Num(Some(v)) => Some(E::Int(v)),
            T::Name(n) => Some(E::Name(n)),
            T::Op("(") => {
                let e = self.or()?;
                (self.op() == Some(")")).then(|| self.i += 1)?;
                Some(e)
            }
            _ => None,
        }
    }
}

fn parse(expr: &str) -> Option<E> {
    let mut p = Parser { t: tokens(expr)?, i: 0 };
    let e = p.or()?;
    (*p.peek() == T::End).then_some(e)
}

impl<'a> Sizes<'a> {
    #[must_use]
    pub fn new(ix: &'a Index) -> Self {
        let mut s = Sizes {
            ix,
            constants: HashMap::new(),
            local: HashMap::new(),
            types: TYPES.iter().map(|(k, v)| ((*k).to_owned(), *v)).collect(),
            names: RefCell::new(HashMap::new()),
            resources: RefCell::new(HashMap::new()),
        };
        let def_re = re!(r"(?m)^\s*[#%]define\s+(\w+)[ \t]+([^\n]+)");
        let equ_re = re!(r"(?mi)^\s*(\w+)\s+equ\s+([^;\n]+)");
        let enum_re = re!(r"(?s)\benum\b[^{};]*\{([^{}]+)\}");
        let field_re = re!(r"(?s)^\s*(\w+)\s*(?:=\s*(.+))?$");
        let td_re = re!(r"\btypedef\s+([\w\s*]+?)\s+(\w+)\s*;");
        for (rel, f) in &ix.files {
            let clean = if rel.ends_with(".asm") { crate::index::masked_asm(&f.text) } else { masked(&f.text) };
            let mut defs: Vec<(String, String)> = Vec::new();
            for c in def_re.captures_iter(&clean) {
                defs.push((c[1].to_owned(), c[2].to_owned()));
            }
            for c in equ_re.captures_iter(&clean) {
                defs.push((c[1].to_owned(), c[2].to_owned()));
            }
            for b in enum_re.captures_iter(&clean) {
                let mut previous = "-1".to_owned();
                for field in split_args(&b[1]) {
                    let Some(m) = field_re.captures(&field) else { continue };
                    let expr = m.get(2).map_or_else(|| format!("({previous}) + 1"), |x| x.as_str().to_owned());
                    defs.push((m[1].to_owned(), expr));
                    m[1].clone_into(&mut previous);
                }
            }
            for (name, expr) in defs {
                let e = py::strip(&expr).to_owned();
                s.constants.entry(name.clone()).or_default().insert(e.clone());
                s.local.entry(rel.clone()).or_default().entry(name).or_default().insert(e);
            }
            for c in td_re.captures_iter(&clean) {
                if let Some(n) = s.type_size(&c[1]) {
                    s.types.insert(c[2].to_owned(), n);
                }
            }
        }
        s
    }

    #[must_use]
    pub fn type_size(&self, typ: &str) -> Option<i128> {
        if typ.contains('*') {
            return Some(4);
        }
        let t = re!(r"\b(?:static|const|volatile|unsigned|signed)\b").replace_all(typ, "");
        let key = py::squash(&t);
        self.types.get(if key.is_empty() { "int" } else { &key }).copied()
    }

    /// `value(expr, file)`.
    #[must_use]
    pub fn value(&self, expr: &str, file: &str) -> Option<i128> {
        self.value_in(expr, file, 0)
    }

    fn value_in(&self, expr: &str, file: &str, depth: usize) -> Option<i128> {
        if depth > 128 || py::len(expr) > 4096 || expr.contains(['"', '\'', '\\']) {
            return None;
        }
        let e = re!(r"\bsizeof\s*\(([^()]+)\)")
            .replace_all(expr, |c: &regex::Captures| self.type_size(&c[1]).map_or_else(|| "UNKNOWN_SIZE".to_owned(), |v| v.to_string()));
        let e = re!(r"(?i)\b(0x[0-9a-f]+|\d+)[ul]+\b").replace_all(&e, "${1}");
        let e = e.replace(" bytes", "");
        let tree = parse(py::strip(&e))?;
        let v = self.eval(&tree, file, depth)?;
        (0..=LIMIT).contains(&v).then_some(v)
    }

    fn name(&self, n: &str, file: &str, depth: usize) -> Option<i128> {
        let key = (file.to_owned(), n.to_owned());
        if let Some(v) = self.names.borrow().get(&key) {
            return *v;
        }
        // a name being resolved is unknown inside itself (the Python `seen` tuple)
        self.names.borrow_mut().insert(key.clone(), None);
        let opts = self.local.get(file).and_then(|m| m.get(n)).or_else(|| self.constants.get(n));
        let v = match opts {
            Some(o) if o.len() == 1 => o.iter().next().and_then(|d| self.value_in(d, file, depth + 1)),
            _ => None,
        };
        self.names.borrow_mut().insert(key, v);
        v
    }

    fn eval(&self, e: &E, file: &str, depth: usize) -> Option<i128> {
        match e {
            E::Int(v) => Some(*v),
            E::Name(n) => self.name(n, file, depth),
            E::Un(o, x) => {
                let v = self.eval(x, file, depth)?;
                match *o {
                    "+" => Some(v),
                    "-" => v.checked_neg(),
                    _ => Some(!v),
                }
            }
            E::Bin(o, l, r) => {
                let a = self.eval(l, file, depth)?;
                let b = self.eval(r, file, depth)?;
                if a.unsigned_abs().max(b.unsigned_abs()) > LIMIT.unsigned_abs() {
                    return None;
                }
                match *o {
                    "+" => a.checked_add(b),
                    "-" => a.checked_sub(b),
                    "*" => a.checked_mul(b),
                    "/" | "//" => {
                        if b == 0 {
                            return None;
                        }
                        let q = a.abs() / b.abs();
                        Some(if (a < 0) == (b < 0) { q } else { -q })
                    }
                    "%" => {
                        if b == 0 {
                            return None;
                        }
                        let m = a % b;
                        Some(if m != 0 && ((m < 0) != (b < 0)) { m + b } else { m })
                    }
                    "<<" if (0..=63).contains(&b) => a.checked_mul(1i128 << b),
                    ">>" if (0..=63).contains(&b) => Some(a >> b),
                    "|" => Some(a | b),
                    "&" => Some(a & b),
                    _ => None,
                }
            }
        }
    }

    /// `resource(r)`.
    #[must_use]
    pub fn resource(&self, r: &Res) -> Option<i128> {
        let key = (r.file.clone(), r.kind.clone(), r.size.clone(), r.typ.clone());
        if let Some(v) = self.resources.borrow().get(&key) {
            return *v;
        }
        let v = self.resource_size(r);
        self.resources.borrow_mut().insert(key, v);
        v
    }

    fn resource_size(&self, r: &Res) -> Option<i128> {
        let typ = r.typ.as_deref().unwrap_or("unknown");
        let mut expr = if r.size.is_empty() { format!("sizeof({typ})") } else { r.size.clone() };
        if expr.contains("inferred array bounds") && self.type_size(typ) == Some(1) {
            let lines = py::splitlines(&self.ix.files[&r.file].text);
            let text = lines.get(r.line.saturating_sub(1)..).unwrap_or(&[]).join("\n");
            let pat = format!(r#"\b{}\s*\[\s*\]\s*=\s*((?:"(?:\\.|[^"\\])*"\s*)+)"#, regex::escape(&r.name));
            if let Some(m) = regex::Regex::new(&pat).ok().and_then(|re| re.captures(&text).map(|c| c[1].to_owned())) {
                let mut n: i128 = 1;
                for lit in re!(r#""((?:\\.|[^"\\])*)""#).captures_iter(&m) {
                    for t in re!(r"\\(?:x[0-9a-fA-F]+|[0-7]{1,3}|.)|[^\\]").find_iter(&lit[1]) {
                        n += if t.as_str().starts_with('\\') { 1 } else { i128::try_from(t.as_str().len()).unwrap_or(0) };
                    }
                }
                return Some(n);
            }
        }
        if r.kind == "asm data" {
            let clean = masked(&expr);
            let starts: Vec<(usize, usize)> = re!(r"\bbytes\(").find_iter(&clean).map(|m| (m.start(), m.end())).collect();
            for (st, en) in starts.into_iter().rev() {
                let end = close_at(&clean, en - 1, b'(', b')');
                let inner = expr.get(en..end).unwrap_or("").to_owned();
                let rep = self.byte_string(&inner, &r.file);
                let tail = expr.get(end + 1..).unwrap_or("").to_owned();
                expr = format!("{}{rep}{tail}", &expr[..st]);
            }
        }
        if r.kind.starts_with("documented target") {
            let mut best: Option<f64> = None;
            for c in re!(r"(?i)\b(\d+(?:\.\d+)?)\s*(KiB|MiB|KB|MB|B)\b").captures_iter(&expr) {
                let n: f64 = c[1].parse().ok()?;
                let mult = match c[2].to_uppercase().as_str() {
                    "KB" | "KIB" => 1024.0,
                    "MB" | "MIB" => 1_048_576.0,
                    _ => 1.0,
                };
                let v = n * mult;
                best = Some(best.map_or(v, |b: f64| b.max(v)));
            }
            #[allow(clippy::cast_possible_truncation)]
            return best.map(|b| b.trunc() as i128);
        }
        if let Some(rest) = expr.strip_prefix("dimensions/") {
            let after = rest.split_once(':').map_or("", |(_, b)| b);
            let args = split_args(after);
            let pats: [(&regex::Regex, i128); 3] =
                [(re!(r"A8R8G8B8|X8R8G8B8|D24S8"), 4), (re!(r"R5G6B5|A1R5G5B5|D16"), 2), (re!(r"(?:^|_)A8$"), 1)];
            let bpp = pats.iter().find(|(p, _)| args.iter().skip(2).any(|a| p.is_match(a))).map(|x| x.1);
            if args.len() < 2 {
                return None;
            }
            let bpp = bpp?;
            let w = self.value(&args[0], &r.file)?;
            let h = self.value(&args[1], &r.file)?;
            return w.checked_mul(h)?.checked_mul(bpp);
        }
        self.value(&expr, &r.file)
    }

    fn byte_string(&self, args: &str, file: &str) -> String {
        let mut count: i128 = 0;
        for arg in split_args(args) {
            let cs: Vec<char> = arg.chars().collect();
            if cs.len() >= 2 && (cs[0] == '"' || cs[0] == '\'') && cs[cs.len() - 1] == cs[0] {
                let inner: String = cs[1..cs.len() - 1].iter().collect();
                count += i128::try_from(inner.len()).unwrap_or(0);
            } else if self.value(&arg, file).is_some() {
                count += 1;
            } else {
                return "UNKNOWN_BYTES".into();
            }
        }
        count.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_expression_subset() {
        let ix = Index::default();
        let s = Sizes::new(&ix);
        for (e, v) in [
            ("1 + 2 * 3", Some(7)),
            ("(1 << 4) | 1", Some(17)),
            ("0x10 // 3", Some(5)),
            ("-1", None),
            ("7 % 3", Some(1)),
            ("2 ** 3", None),
            ("1 ^ 2", None),
            ("010", None),
            ("00", Some(0)),
            ("1_000", Some(1000)),
            ("1.5", None),
            ("1 if 1 else 2", None),
            ("f(1)", None),
            ("4 # comment", Some(4)),
            ("(1 +\n 2)", Some(3)),
            ("1 +\n 2", None),
            ("16u", Some(16)),
            ("sizeof(u16) * 3", Some(6)),
            ("sizeof(struct x)", None),
            ("1 << 64", None),
            ("~0 & 0xff", Some(255)),
            ("-7 // 2", None),
            ("(0 - 7) // 2 + 10", Some(7)),
        ] {
            assert_eq!(s.value(e, ""), v, "{e}");
        }
    }

    /// #417: an apostrophe in an assembler comment must not hide the `equ` lines after it.
    #[test]
    fn asm_apostrophe_in_a_comment_keeps_later_equ() {
        let mut ix = Index::default();
        let text = "A_BEFORE equ 3
; the owner's note, one apostrophe
A_AFTER equ 5
B_NEXT equ A_AFTER + 1 ; it's
msg db 'x;y'
A_LAST equ 9
";
        ix.files.insert(
            "src/asm/00_header.asm".to_owned(),
            crate::index::FileRec { purpose: String::new(), lines: 6, text: text.to_owned(), conditions: vec![] },
        );
        let s = Sizes::new(&ix);
        for (e, v) in [("A_BEFORE", 3), ("A_AFTER", 5), ("B_NEXT", 6), ("A_LAST", 9)] {
            assert_eq!(s.value(e, "src/asm/00_header.asm"), Some(v), "{e}");
        }
        assert_eq!(crate::index::masked_asm(text).len(), text.len());
    }
}
