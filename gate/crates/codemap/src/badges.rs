//! Build badges (tools/ctx/codemap_html.py `build_badges`): which of the five build variants see each file and line,
//! from the builder's -D sets and the guarded textual includes, with the build guards evaluated as Python does after
//! its `defined()` / name / `&&` / `||` / `!` rewrite.
//!
//! The -D sets, the strict standalone C sources and the cave capacities are the build's own (the Rust build crate,
//! gate/crates/build, since 048h: `flavour::c_defines`, `cmod::layer_src`, `flavour::CAVE_SIZES`), not a mirror of them.

use std::collections::{BTreeMap, HashMap};
use std::path::Path;

use build::flavour::{CAVE_SIZES, Flags, c_defines};

use crate::index::{Index, join, normpath, re};
use crate::py;

pub const ORDER: [&str; 5] = ["release", "playtest", "dev:telem", "dev:study", "dev:ptagent"];
pub const ALL: u8 = 0b1_1111;

/// The build flags of each badge, in [`ORDER`].
const BADGE_FLAGS: [Flags; 5] = [
    Flags { telem: false, guard: false, study: false, playtest: false, agent: false, owner_test: false, dbg_stats: false },
    Flags { telem: false, guard: false, study: false, playtest: true, agent: false, owner_test: false, dbg_stats: false },
    Flags { telem: true, guard: false, study: false, playtest: false, agent: false, owner_test: false, dbg_stats: false },
    Flags { telem: true, guard: false, study: true, playtest: false, agent: false, owner_test: false, dbg_stats: false },
    Flags { telem: false, guard: false, study: false, playtest: true, agent: true, owner_test: false, dbg_stats: false },
];

/// Badge masks of the alphabetical names (`sorted(availability.get(..))`).
#[must_use]
pub fn sorted_names(mask: u8) -> Vec<String> {
    let mut v: Vec<String> = ORDER.iter().enumerate().filter(|(i, _)| mask & (1 << i) != 0).map(|(_, b)| (*b).to_owned()).collect();
    v.sort();
    v
}

/// In the page's order.
#[must_use]
pub fn ordered_names(mask: u8) -> Vec<String> {
    ORDER.iter().enumerate().filter(|(i, _)| mask & (1 << i) != 0).map(|(_, b)| (*b).to_owned()).collect()
}

#[derive(Debug, Clone, Default)]
pub struct Badges {
    pub files: HashMap<String, u8>,
    /// file -> the flavour bits of each line, indexed by the 1-based line number (slot 0 is unused; a line past the end has none)
    pub lines: HashMap<String, Vec<u8>>,
}

impl Badges {
    #[must_use]
    pub fn line(&self, file: &str, line: usize) -> u8 {
        self.lines.get(file).and_then(|v| v.get(line)).copied().unwrap_or(0)
    }
    #[must_use]
    pub fn file(&self, file: &str) -> u8 {
        self.files.get(file).copied().unwrap_or(0)
    }
    /// `sorted(availability.get((file, line), ()))`.
    #[must_use]
    pub fn at(&self, file: &str, line: usize) -> Vec<String> {
        sorted_names(self.line(file, line))
    }
}

/// The builder facts: the strict standalone C sources and the default cave of each flavour.
#[derive(Debug, Clone)]
pub struct Builder {
    pub layer_src: Vec<String>,
    pub cave_sizes: BTreeMap<String, i128>,
}

/// The builder facts, from the build crate (the same code that builds; `root` is unused since 048h).
///
/// # Errors
/// None today (kept for the callers' shape).
pub fn builder(_root: &Path) -> Result<Builder, String> {
    Ok(Builder {
        layer_src: build::cmod::layer_src().iter().map(|s| (*s).to_owned()).collect(),
        cave_sizes: CAVE_SIZES.iter().map(|(n, s)| ((*n).to_owned(), i128::from(*s))).collect(),
    })
}

#[derive(Debug, Clone, Copy)]
enum V {
    Int(i128),
    Float(f64),
}

impl V {
    fn truthy(self) -> bool {
        match self {
            V::Int(i) => i != 0,
            V::Float(f) => f != 0.0,
        }
    }
    fn f(self) -> f64 {
        match self {
            #[allow(clippy::cast_precision_loss)]
            V::Int(i) => i as f64,
            V::Float(f) => f,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
enum T {
    Int(i128),
    Float(f64),
    Op(&'static str),
    End,
}

fn lex(s: &str) -> Result<Vec<T>, String> {
    const OPS: [&str; 22] =
        ["**", "//", "<<", ">>", "==", "!=", "<=", ">=", "(", ")", "+", "-", "*", "/", "%", "&", "|", "^", "~", "<", ">", "@"];
    let c: Vec<char> = s.chars().collect();
    let mut out = Vec::new();
    let mut i = 0;
    let bad = || format!("invalid syntax: {s}");
    while i < c.len() {
        let ch = c[i];
        if py::space(ch) {
            i += 1;
            continue;
        }
        if ch.is_ascii_digit() || (ch == '.' && c.get(i + 1).is_some_and(char::is_ascii_digit)) {
            let st = i;
            while i < c.len() && (py::word(c[i]) || c[i] == '.') {
                i += 1;
            }
            let raw: String = c[st..i].iter().collect();
            if let Some(v) = int_lit(&raw) {
                out.push(T::Int(v));
            } else if let Ok(f) = raw.replace('_', "").parse::<f64>() {
                out.push(T::Float(f));
            } else {
                return Err(bad());
            }
            continue;
        }
        if py::word(ch) {
            let st = i;
            while i < c.len() && py::word(c[i]) {
                i += 1;
            }
            let w: String = c[st..i].iter().collect();
            match w.as_str() {
                "and" => out.push(T::Op("and")),
                "or" => out.push(T::Op("or")),
                "not" => out.push(T::Op("not")),
                _ => return Err(format!("unsupported build guard: {s}")),
            }
            continue;
        }
        let rest: String = c[i..(i + 2).min(c.len())].iter().collect();
        let op = OPS.iter().find(|o| rest.starts_with(**o)).ok_or_else(bad)?;
        i += op.chars().count();
        out.push(T::Op(op));
    }
    out.push(T::End);
    Ok(out)
}

fn int_lit(raw: &str) -> Option<i128> {
    let lower = raw.to_ascii_lowercase();
    let (d, radix) = if let Some(d) = lower.strip_prefix("0x") {
        (d, 16)
    } else if let Some(d) = lower.strip_prefix("0o") {
        (d, 8)
    } else if let Some(d) = lower.strip_prefix("0b") {
        (d, 2)
    } else {
        (lower.as_str(), 10)
    };
    let d = if radix == 10 { d } else { d.strip_prefix('_').unwrap_or(d) };
    if d.is_empty() || d.starts_with('_') || d.ends_with('_') || d.contains("__") {
        return None;
    }
    let clean: String = d.chars().filter(|&x| x != '_').collect();
    if !clean.chars().all(|x| x.is_digit(radix)) {
        return None;
    }
    if radix == 10 && clean.len() > 1 && clean.starts_with('0') && !clean.chars().all(|x| x == '0') {
        return None;
    }
    i128::from_str_radix(&clean, radix).ok()
}

/// A Python expression over int / float constants with the operators build guards use, evaluated with Python's
/// semantics (`and` / `or` return an operand, comparisons chain, `/` is true division).
struct Eval<'a> {
    t: &'a [T],
    i: usize,
    src: &'a str,
}

type R = Result<V, String>;

impl Eval<'_> {
    fn op(&self) -> Option<&'static str> {
        match self.t[self.i] {
            T::Op(o) => Some(o),
            _ => None,
        }
    }
    fn unsupported(&self) -> String {
        format!("unsupported build guard: {}", self.src)
    }
    fn or(&mut self) -> R {
        let mut v = self.and()?;
        while self.op() == Some("or") {
            self.i += 1;
            let r = self.and()?;
            if !v.truthy() {
                v = r;
            }
        }
        Ok(v)
    }
    fn and(&mut self) -> R {
        let mut v = self.not()?;
        while self.op() == Some("and") {
            self.i += 1;
            let r = self.not()?;
            if v.truthy() {
                v = r;
            }
        }
        Ok(v)
    }
    fn not(&mut self) -> R {
        if self.op() == Some("not") {
            self.i += 1;
            let v = self.not()?;
            return Ok(V::Int(i128::from(!v.truthy())));
        }
        self.cmp()
    }
    fn cmp(&mut self) -> R {
        let first = self.bor()?;
        let mut left = first;
        let mut result: Option<bool> = None;
        while let Some(o) = self.op().filter(|o| ["==", "!=", "<", ">", "<=", ">="].contains(o)) {
            self.i += 1;
            let right = self.bor()?;
            let ok = compare(o, left, right);
            result = Some(result.unwrap_or(true) && ok);
            left = right;
        }
        Ok(result.map_or(first, |b| V::Int(i128::from(b))))
    }
    fn bin(&mut self, ops: &[&str], next: fn(&mut Self) -> R) -> R {
        let mut l = next(self)?;
        while let Some(o) = self.op().filter(|o| ops.contains(o)) {
            self.i += 1;
            let r = next(self)?;
            l = arith(o, l, r).ok_or_else(|| self.unsupported())?;
        }
        Ok(l)
    }
    fn bor(&mut self) -> R {
        self.bin(&["|"], Self::bxor)
    }
    fn bxor(&mut self) -> R {
        self.bin(&["^"], Self::band)
    }
    fn band(&mut self) -> R {
        self.bin(&["&"], Self::shift)
    }
    fn shift(&mut self) -> R {
        self.bin(&["<<", ">>"], Self::sum)
    }
    fn sum(&mut self) -> R {
        self.bin(&["+", "-"], Self::term)
    }
    fn term(&mut self) -> R {
        if self.op() == Some("@") {
            return Err(self.unsupported());
        }
        self.bin(&["*", "/", "//", "%"], Self::unary)
    }
    fn unary(&mut self) -> R {
        if let Some(o) = self.op().filter(|o| ["+", "-", "~"].contains(o)) {
            self.i += 1;
            let v = self.unary()?;
            return match (o, v) {
                ("+", v) => Ok(v),
                ("-", V::Int(i)) => Ok(V::Int(-i)),
                ("-", V::Float(f)) => Ok(V::Float(-f)),
                ("~", V::Int(i)) => Ok(V::Int(!i)),
                _ => Err(self.unsupported()),
            };
        }
        let a = self.atom()?;
        if matches!(self.op(), Some("**" | "(" | "@")) {
            return Err(self.unsupported());
        }
        Ok(a)
    }
    fn atom(&mut self) -> R {
        let t = self.t[self.i].clone();
        self.i += 1;
        match t {
            T::Int(v) => Ok(V::Int(v)),
            T::Float(f) => Ok(V::Float(f)),
            T::Op("(") => {
                let v = self.or()?;
                if self.op() != Some(")") {
                    return Err(format!("invalid syntax: {}", self.src));
                }
                self.i += 1;
                Ok(v)
            }
            _ => Err(format!("invalid syntax: {}", self.src)),
        }
    }
}

fn compare(o: &str, a: V, b: V) -> bool {
    let ord = match (a, b) {
        (V::Int(x), V::Int(y)) => x.partial_cmp(&y),
        _ => a.f().partial_cmp(&b.f()),
    };
    match o {
        "==" => ord == Some(std::cmp::Ordering::Equal),
        "!=" => ord != Some(std::cmp::Ordering::Equal),
        "<" => ord == Some(std::cmp::Ordering::Less),
        ">" => ord == Some(std::cmp::Ordering::Greater),
        "<=" => matches!(ord, Some(std::cmp::Ordering::Less | std::cmp::Ordering::Equal)),
        _ => matches!(ord, Some(std::cmp::Ordering::Greater | std::cmp::Ordering::Equal)),
    }
}

fn arith(o: &str, a: V, b: V) -> Option<V> {
    if let (V::Int(x), V::Int(y)) = (a, b) {
        return match o {
            "+" => x.checked_add(y).map(V::Int),
            "-" => x.checked_sub(y).map(V::Int),
            "*" => x.checked_mul(y).map(V::Int),
            "/" => (y != 0).then(|| V::Float(a.f() / b.f())),
            "//" => (y != 0).then(|| V::Int(x / y - i128::from(x % y != 0 && ((x < 0) != (y < 0))))),
            "%" => (y != 0).then(|| {
                let r = x % y;
                V::Int(if r != 0 && ((r < 0) != (y < 0)) { r + y } else { r })
            }),
            "<<" => (0..127).contains(&y).then(|| x.checked_mul(1i128 << y)).flatten().map(V::Int),
            ">>" => (y >= 0).then(|| V::Int(x >> y.min(127))),
            "&" => Some(V::Int(x & y)),
            "|" => Some(V::Int(x | y)),
            "^" => Some(V::Int(x ^ y)),
            _ => None,
        };
    }
    let (x, y) = (a.f(), b.f());
    match o {
        "+" => Some(V::Float(x + y)),
        "-" => Some(V::Float(x - y)),
        "*" => Some(V::Float(x * y)),
        "/" => (y != 0.0).then(|| V::Float(x / y)),
        "//" => (y != 0.0).then(|| V::Float((x / y).floor())),
        "%" => (y != 0.0).then(|| V::Float(x - y * (x / y).floor())),
        _ => None,
    }
}

/// `expression(expr, macros)`.
///
/// # Errors
/// What Python raises: a syntax error or an unsupported construct.
pub(crate) fn expression(expr: &str, macros: &HashMap<String, i128>) -> Result<bool, String> {
    let e = re!(r"defined\((\w+)\)").replace_all(expr, |c: &regex::Captures| i32::from(macros.contains_key(&c[1])).to_string());
    let e = re!(r"\b[A-Za-z_]\w*\b").replace_all(&e, |c: &regex::Captures| macros.get(&c[0]).copied().unwrap_or(0).to_string());
    let e = e.replace("&&", " and ").replace("||", " or ");
    let mut out = String::with_capacity(e.len());
    let cs: Vec<char> = e.chars().collect();
    for (i, &ch) in cs.iter().enumerate() {
        if ch == '!' && cs.get(i + 1) != Some(&'=') {
            out.push_str(" not ");
        } else {
            out.push(ch);
        }
    }
    let src = py::strip(&out).to_owned();
    let t = lex(&src)?;
    let mut ev = Eval { t: &t, i: 0, src: &src };
    let v = ev.or()?;
    if ev.t[ev.i] != T::End {
        return Err(format!("invalid syntax: {src}"));
    }
    Ok(v.truthy())
}

struct Walk<'a> {
    ix: &'a Index,
    bit: u8,
    out: &'a mut Badges,
}

impl Walk<'_> {
    fn walk(&mut self, path: &str, env: &mut HashMap<String, i128>, trail: &mut Vec<String>) -> Result<(), String> {
        let Some(f) = self.ix.files.get(path) else { return Ok(()) };
        if trail.iter().any(|t| t == path) {
            return Ok(());
        }
        *self.out.files.entry(path.to_owned()).or_default() |= self.bit;
        let dir = re!(r"^\s*[#%](ifdef|ifndef|if|elifdef|elifndef|elif|else|endif)\b\s*(.*)");
        let mut stack: Vec<(bool, bool)> = Vec::new();
        let mut on = true;
        // this file's line marks, taken out of the table while it is walked (an include never re-enters a file of the trail)
        let mut per_line: Option<Vec<u8>> = None;
        let parent = path.rfind('/').map_or("", |i| &path[..i]);
        for (ln0, line) in py::splitlines(&f.text).iter().enumerate() {
            let ln = ln0 + 1;
            if let Some(d) = dir.captures(line) {
                let op = &d[1];
                let mut guard = py::strip(crate::index::cut_comment(&d[2])).to_owned();
                if ["ifdef", "ifndef", "elifdef", "elifndef"].contains(&op) {
                    let neg = if op == "ifndef" || op == "elifndef" { "!" } else { "" };
                    guard = format!("{neg}defined({guard})");
                }
                match op {
                    "if" | "ifdef" | "ifndef" => {
                        let chosen = if on { expression(&guard, env)? } else { false };
                        stack.push((on, chosen));
                        on = on && chosen;
                    }
                    "elif" | "elifdef" | "elifndef" | "else" if !stack.is_empty() => {
                        let (par, taken) = *stack.last().expect("non-empty");
                        let chosen = par && !taken && (op == "else" || expression(&guard, env)?);
                        stack.last_mut().expect("non-empty").1 |= chosen;
                        on = chosen;
                    }
                    "endif" if !stack.is_empty() => {
                        on = stack.pop().expect("non-empty").0;
                    }
                    _ => {}
                }
                continue;
            }
            if !on {
                continue;
            }
            let marks = per_line.get_or_insert_with(|| std::mem::take(self.out.lines.entry(path.to_owned()).or_default()));
            if marks.len() <= ln {
                marks.resize(ln + 1, 0);
            }
            marks[ln] |= self.bit;
            if let Some(inc) = re!(r#"^\s*[#%]include\s+"([^"]+)""#).captures(line) {
                let target = normpath(&join(parent, &inc[1]));
                if self.ix.files.contains_key(&target) {
                    trail.push(path.to_owned());
                    self.walk(&target, env, trail)?;
                    trail.pop();
                }
            }
            if let Some(d) = re!(r"^\s*[#%]define\s+(\w+)").captures(line) {
                let end = d.get(0).expect("match").end();
                if !line[end..].starts_with('(') {
                    let rest = line[end..].trim_start_matches(py::space);
                    let val = py::strip(crate::index::cut_comment(rest));
                    let v = if val.is_empty() { 1 } else { py_int0(val.trim_end_matches(['u', 'U', 'l', 'L'])).unwrap_or(1) };
                    env.insert(d[1].to_owned(), v);
                }
            }
            if let Some(u) = re!(r"^\s*[#%]undef\s+(\w+)").captures(line) {
                env.remove(&u[1]);
            }
        }
        if let Some(v) = per_line {
            self.out.lines.insert(path.to_owned(), v);
        }
        Ok(())
    }
}

/// `int(s, 0)`.
fn py_int0(s: &str) -> Option<i128> {
    let s = py::strip(s);
    let (neg, body) = match s.as_bytes().first() {
        Some(b'-') => (true, &s[1..]),
        Some(b'+') => (false, &s[1..]),
        _ => (false, s),
    };
    if body.chars().next().is_some_and(|c| !c.is_ascii_digit()) {
        return None;
    }
    let v = int_lit(body)?;
    Some(if neg { -v } else { v })
}

/// `build_badges(index)`.
///
/// # Errors
/// A build guard Python cannot evaluate.
pub fn build(ix: &Index, b: &Builder) -> Result<Badges, String> {
    let mut out = Badges::default();
    for (bi, flags) in BADGE_FLAGS.iter().enumerate() {
        let bit = 1u8 << bi;
        let mut macros: HashMap<String, i128> = c_defines(flags).iter().map(|d| ((*d).to_owned(), 1)).collect();
        macros.insert("all".into(), 1);
        let mut w = Walk { ix, bit, out: &mut out };
        w.walk("src/occ.c", &mut macros.clone(), &mut vec![])?;
        let mut asm_env: HashMap<String, i128> = macros.iter().filter(|(k, _)| *k != "FLIGHTREC").map(|(k, v)| (k.clone(), *v)).collect();
        w.walk("src/halo720.asm", &mut asm_env, &mut vec![])?;
        for src in &b.layer_src {
            w.walk(src, &mut macros.clone(), &mut vec![])?;
        }
        for path in ix.files.keys() {
            let ext = path.rsplit('/').next().unwrap_or(path).trim_start_matches('.').rsplit_once('.').map_or("", |(_, e)| e);
            if path.starts_with("src/") && w.out.file(path) & bit == 0 && (ext == "h" || ext == "json") {
                w.walk(path, &mut macros.clone(), &mut vec![])?;
            }
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The badge -D sets are the build's (the sets the port mirrored before 048h).
    #[test]
    fn badge_defines_are_the_builds() {
        let got: Vec<Vec<&str>> = BADGE_FLAGS.iter().map(c_defines).collect();
        let want: [&[&str]; 5] =
            [&[], &["PLAYTEST"], &["TELEM", "FLIGHTREC"], &["TELEM", "FLIGHTREC", "TICKSTUDY"], &["TELEM", "PLAYTEST", "PTAGENT"]];
        assert_eq!(got, want);
        assert_eq!(BADGE_FLAGS.map(|f| f.flavour()), ["release", "playtest", "telem", "study", "ptagent"]);
    }

    #[test]
    fn build_guard_alternatives() {
        let m = |kv: &[(&str, i128)]| kv.iter().map(|(k, v)| ((*k).to_owned(), *v)).collect::<HashMap<_, _>>();
        assert!(expression("defined(TELEM) && !defined(PLAYTEST)", &m(&[("TELEM", 1)])).unwrap());
        assert!(!expression("defined(TELEM) && !defined(PLAYTEST)", &m(&[("PLAYTEST", 1)])).unwrap());
        assert!(!expression("SHD_RCV_SCIS || SHD_RCV_SKIP", &m(&[("SHD_RCV_SCIS", 0), ("SHD_RCV_SKIP", 0)])).unwrap());
        assert!(expression("X >= 2 && X < 4", &m(&[("X", 3)])).unwrap());
        assert!(expression("!X", &m(&[])).unwrap());
        assert!(expression("1 != 2", &m(&[])).unwrap());
        assert!(expression("defined X", &m(&[])).is_err());
        assert!(expression("X(1)", &m(&[])).is_err());
        assert!(expression("1UL", &m(&[])).is_err());
    }
}
