//! Python expressions over the tokens of `pylex`: a precedence parser that models the nodes the hot-path check judges
//! (names, ints, strings, attributes, subscripts, calls, unary and binary arithmetic) and folds everything else
//! (lambdas, conditionals, comparisons, boolean operators, displays, comprehensions) into `Other` with a canonical
//! text, plus `unparse` with `ast.unparse`'s spelling and parenthesisation for the modelled nodes.

use std::fmt::Write as _;

use crate::pylex::{StrKind, Tk, Token};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BinOp {
    Add,
    Sub,
    Mult,
    Div,
    FloorDiv,
    Mod,
    MatMult,
    Pow,
    LShift,
    RShift,
    BitOr,
    BitXor,
    BitAnd,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UnOp {
    USub,
    UAdd,
    Invert,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Arg {
    Pos(Expr),
    Star(Expr),
    Kw(String, Expr),
    KwStar(Expr),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Expr {
    Name(String),
    Int(i128),
    Str(String),
    Attr(Box<Expr>, String),
    Sub(Box<Expr>, Box<Expr>),
    Call(Box<Expr>, Vec<Arg>),
    Bin(BinOp, Box<Expr>, Box<Expr>),
    Unary(UnOp, Box<Expr>),
    /// Anything else: canonical text, and whether it binds like an atom (a display, a literal) or looser than
    /// any operator (a conditional, a lambda, a comparison)
    Other {
        text: String,
        atomic: bool,
    },
}

const KEYWORDS: [&str; 35] = [
    "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del", "elif", "else", "except",
    "finally", "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try",
    "while", "with", "yield",
];

#[must_use]
pub fn is_keyword(w: &str) -> bool {
    KEYWORDS.contains(&w)
}

// ast.unparse precedences
const P_TEST: u8 = 3;
const P_BOR: u8 = 8;
const P_BXOR: u8 = 9;
const P_BAND: u8 = 10;
const P_SHIFT: u8 = 11;
const P_ARITH: u8 = 12;
const P_TERM: u8 = 13;
const P_FACTOR: u8 = 14;
const P_POWER: u8 = 15;
const P_ATOM: u8 = 17;

fn bin_prec(op: BinOp) -> u8 {
    match op {
        BinOp::BitOr => P_BOR,
        BinOp::BitXor => P_BXOR,
        BinOp::BitAnd => P_BAND,
        BinOp::LShift | BinOp::RShift => P_SHIFT,
        BinOp::Add | BinOp::Sub => P_ARITH,
        BinOp::Mult | BinOp::Div | BinOp::FloorDiv | BinOp::Mod | BinOp::MatMult => P_TERM,
        BinOp::Pow => P_POWER,
    }
}

fn bin_text(op: BinOp) -> &'static str {
    match op {
        BinOp::Add => "+",
        BinOp::Sub => "-",
        BinOp::Mult => "*",
        BinOp::Div => "/",
        BinOp::FloorDiv => "//",
        BinOp::Mod => "%",
        BinOp::MatMult => "@",
        BinOp::Pow => "**",
        BinOp::LShift => "<<",
        BinOp::RShift => ">>",
        BinOp::BitOr => "|",
        BinOp::BitXor => "^",
        BinOp::BitAnd => "&",
    }
}

fn prec(e: &Expr) -> u8 {
    match e {
        Expr::Bin(op, ..) => bin_prec(*op),
        Expr::Unary(..) => P_FACTOR,
        Expr::Other { atomic: false, .. } => P_TEST,
        _ => P_ATOM,
    }
}

/// Python's `repr` of a str.
#[must_use]
pub fn py_repr(s: &str) -> String {
    let q = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut out = String::new();
    out.push(q);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            _ if c == q => {
                out.push('\\');
                out.push(c);
            }
            _ if (c as u32) < 0x20 || c as u32 == 0x7f => {
                let _ = write!(out, "\\x{:02x}", c as u32);
            }
            _ => out.push(c),
        }
    }
    out.push(q);
    out
}

/// `ast.unparse` of the node.
#[must_use]
pub fn unparse(e: &Expr) -> String {
    unparse_in(e, P_TEST)
}

fn unparse_in(e: &Expr, ctx: u8) -> String {
    let s = match e {
        Expr::Name(n) => n.clone(),
        Expr::Int(v) => v.to_string(),
        Expr::Str(s) => py_repr(s),
        Expr::Other { text, .. } => text.clone(),
        Expr::Attr(v, a) => {
            let sep = if matches!(**v, Expr::Int(_)) { " ." } else { "." };
            format!("{}{sep}{a}", unparse_in(v, P_ATOM))
        }
        Expr::Sub(v, s) => format!("{}[{}]", unparse_in(v, P_ATOM), unparse_in(s, P_TEST)),
        Expr::Call(f, args) => {
            let a: Vec<String> = args
                .iter()
                .map(|a| match a {
                    Arg::Pos(x) => unparse_in(x, P_TEST),
                    Arg::Star(x) => format!("*{}", unparse_in(x, P_BOR)),
                    Arg::Kw(k, x) => format!("{k}={}", unparse_in(x, P_TEST)),
                    Arg::KwStar(x) => format!("**{}", unparse_in(x, P_BOR)),
                })
                .collect();
            format!("{}({})", unparse_in(f, P_ATOM), a.join(", "))
        }
        Expr::Bin(op, l, r) => {
            let p = bin_prec(*op);
            let (lp, rp) = if *op == BinOp::Pow { (p + 1, p) } else { (p, p + 1) };
            format!("{} {} {}", unparse_in(l, lp), bin_text(*op), unparse_in(r, rp))
        }
        Expr::Unary(op, x) => {
            let o = match op {
                UnOp::USub => "-",
                UnOp::UAdd => "+",
                UnOp::Invert => "~",
            };
            format!("{o}{}", unparse_in(x, P_FACTOR))
        }
    };
    if ctx > prec(e) { format!("({s})") } else { s }
}

/// Canonical text of a token range (for `Other`): ints in decimal, plain strings as `repr`, simple spacing.
#[must_use]
pub fn canon(toks: &[Token]) -> String {
    let mut out = String::new();
    let mut prev: Option<&Tk> = None;
    for t in toks {
        let piece = match &t.tk {
            Tk::Name(n) => n.clone(),
            Tk::Num { raw, int, .. } => int.map_or_else(|| raw.clone(), |v| v.to_string()),
            Tk::Str { value, kind: StrKind::Plain, .. } => py_repr(value),
            Tk::Str { raw, .. } => raw.clone(),
            Tk::Op(o) => (*o).to_owned(),
            Tk::Newline => continue,
        };
        let tight_before = matches!(&t.tk, Tk::Op(")" | "]" | "}" | "," | "." | ":" | ";"))
            || (matches!(&t.tk, Tk::Op("(" | "[")) && matches!(prev, Some(Tk::Name(_) | Tk::Str { .. } | Tk::Op(")" | "]"))));
        let tight_after = matches!(prev, Some(Tk::Op("(" | "[" | "{" | "." | "~")) | None);
        if !(tight_before || tight_after) {
            out.push(' ');
        }
        out.push_str(&piece);
        prev = Some(&t.tk);
    }
    out
}

/// Parser over one token slice.
struct P<'a> {
    t: &'a [Token],
    partner: &'a [usize],
    /// index of t[0] in the file's token vector (partner indices are file indices)
    base: usize,
    pos: usize,
}

struct Fail;

impl P<'_> {
    fn op(&self, k: usize) -> Option<&'static str> {
        match self.t.get(k).map(|t| &t.tk) {
            Some(Tk::Op(o)) => Some(o),
            _ => None,
        }
    }
    fn name(&self, k: usize) -> Option<&str> {
        match self.t.get(k).map(|t| &t.tk) {
            Some(Tk::Name(n)) => Some(n.as_str()),
            _ => None,
        }
    }
    fn is_kw(&self, k: usize, w: &str) -> bool {
        self.name(k) == Some(w)
    }
    fn close_of(&self, k: usize) -> Result<usize, Fail> {
        let c = self.partner[self.base + k];
        if c == usize::MAX || c < self.base || c - self.base >= self.t.len() {
            return Err(Fail);
        }
        Ok(c - self.base)
    }
    fn other(&self, lo: usize, hi: usize, atomic: bool) -> Expr {
        Expr::Other { text: canon(&self.t[lo..hi]), atomic }
    }

    /// expression (lambda / conditional level)
    fn test(&mut self) -> Result<Expr, Fail> {
        let s = self.pos;
        if self.is_kw(s, "lambda") {
            // a lambda runs to the end of its slice (its body cannot contain a top-level comma here)
            self.pos = self.t.len();
            return Ok(self.other(s, self.pos, false));
        }
        let e = self.disj()?;
        if self.is_kw(self.pos, "if") {
            self.pos += 1;
            self.disj()?;
            if !self.is_kw(self.pos, "else") {
                return Err(Fail);
            }
            self.pos += 1;
            self.test()?;
            return Ok(self.other(s, self.pos, false));
        }
        Ok(e)
    }
    fn disj(&mut self) -> Result<Expr, Fail> {
        let s = self.pos;
        let e = self.conj()?;
        if !self.is_kw(self.pos, "or") {
            return Ok(e);
        }
        while self.is_kw(self.pos, "or") {
            self.pos += 1;
            self.conj()?;
        }
        Ok(self.other(s, self.pos, false))
    }
    fn conj(&mut self) -> Result<Expr, Fail> {
        let s = self.pos;
        let e = self.inv()?;
        if !self.is_kw(self.pos, "and") {
            return Ok(e);
        }
        while self.is_kw(self.pos, "and") {
            self.pos += 1;
            self.inv()?;
        }
        Ok(self.other(s, self.pos, false))
    }
    fn inv(&mut self) -> Result<Expr, Fail> {
        let s = self.pos;
        if self.is_kw(s, "not") {
            self.pos += 1;
            self.inv()?;
            return Ok(self.other(s, self.pos, false));
        }
        self.comparison()
    }
    fn comp_op(&self) -> usize {
        match self.op(self.pos) {
            Some("<" | ">" | "==" | ">=" | "<=" | "!=") => 1,
            _ if self.is_kw(self.pos, "in") => 1,
            _ if self.is_kw(self.pos, "not") && self.is_kw(self.pos + 1, "in") => 2,
            _ if self.is_kw(self.pos, "is") => 1 + usize::from(self.is_kw(self.pos + 1, "not")),
            _ => 0,
        }
    }
    fn comparison(&mut self) -> Result<Expr, Fail> {
        let s = self.pos;
        let e = self.bin(0)?;
        if self.comp_op() == 0 {
            return Ok(e);
        }
        loop {
            let k = self.comp_op();
            if k == 0 {
                break;
            }
            self.pos += k;
            self.bin(0)?;
        }
        Ok(self.other(s, self.pos, false))
    }
    fn bin(&mut self, lvl: usize) -> Result<Expr, Fail> {
        const LEVELS: [&[(&str, BinOp)]; 6] = [
            &[("|", BinOp::BitOr)],
            &[("^", BinOp::BitXor)],
            &[("&", BinOp::BitAnd)],
            &[("<<", BinOp::LShift), (">>", BinOp::RShift)],
            &[("+", BinOp::Add), ("-", BinOp::Sub)],
            &[("*", BinOp::Mult), ("/", BinOp::Div), ("//", BinOp::FloorDiv), ("%", BinOp::Mod), ("@", BinOp::MatMult)],
        ];
        if lvl == LEVELS.len() {
            return self.factor();
        }
        let mut e = self.bin(lvl + 1)?;
        'outer: loop {
            let cur = self.op(self.pos);
            for (txt, op) in LEVELS[lvl] {
                if cur == Some(*txt) {
                    self.pos += 1;
                    let r = self.bin(lvl + 1)?;
                    e = Expr::Bin(*op, Box::new(e), Box::new(r));
                    continue 'outer;
                }
            }
            return Ok(e);
        }
    }
    fn factor(&mut self) -> Result<Expr, Fail> {
        let op = match self.op(self.pos) {
            Some("-") => Some(UnOp::USub),
            Some("+") => Some(UnOp::UAdd),
            Some("~") => Some(UnOp::Invert),
            _ => None,
        };
        if let Some(op) = op {
            self.pos += 1;
            let x = self.factor()?;
            return Ok(Expr::Unary(op, Box::new(x)));
        }
        self.power()
    }
    fn power(&mut self) -> Result<Expr, Fail> {
        let s = self.pos;
        let e = if self.is_kw(s, "await") {
            self.pos += 1;
            self.primary()?;
            self.other(s, self.pos, true)
        } else {
            self.primary()?
        };
        if self.op(self.pos) == Some("**") {
            self.pos += 1;
            let r = self.factor()?;
            return Ok(Expr::Bin(BinOp::Pow, Box::new(e), Box::new(r)));
        }
        Ok(e)
    }
    fn primary(&mut self) -> Result<Expr, Fail> {
        let mut e = self.atom()?;
        loop {
            match self.op(self.pos) {
                Some(".") => {
                    let Some(n) = self.name(self.pos + 1) else { return Err(Fail) };
                    let n = n.to_owned();
                    self.pos += 2;
                    e = Expr::Attr(Box::new(e), n);
                }
                Some("(") => {
                    let c = self.close_of(self.pos)?;
                    let args = self.sub_args(self.pos + 1, c);
                    self.pos = c + 1;
                    e = Expr::Call(Box::new(e), args);
                }
                Some("[") => {
                    let c = self.close_of(self.pos)?;
                    let inner = (self.pos + 1, c);
                    let flat = has_top(&self.t[inner.0..inner.1], &[":", ","]) || inner.0 == inner.1;
                    let slice = if flat { self.other(inner.0, inner.1, true) } else { self.sub_expr(inner.0, inner.1) };
                    self.pos = c + 1;
                    e = Expr::Sub(Box::new(e), Box::new(slice));
                }
                _ => return Ok(e),
            }
        }
    }
    fn atom(&mut self) -> Result<Expr, Fail> {
        let s = self.pos;
        let Some(t) = self.t.get(s) else { return Err(Fail) };
        match &t.tk {
            Tk::Name(n) if !is_keyword(n) => {
                self.pos += 1;
                Ok(Expr::Name(n.clone()))
            }
            Tk::Name(n) if n == "None" || n == "True" || n == "False" => {
                self.pos += 1;
                Ok(self.other(s, s + 1, true))
            }
            Tk::Num { int: Some(v), .. } => {
                self.pos += 1;
                Ok(Expr::Int(*v))
            }
            Tk::Num { .. } | Tk::Op("...") => {
                self.pos += 1;
                Ok(self.other(s, s + 1, true))
            }
            Tk::Str { .. } => {
                let mut value = String::new();
                let mut plain = true;
                while let Some(Tk::Str { value: v, kind, .. }) = self.t.get(self.pos).map(|t| &t.tk) {
                    plain &= *kind == StrKind::Plain;
                    value.push_str(v);
                    self.pos += 1;
                }
                Ok(if plain { Expr::Str(value) } else { self.other(s, self.pos, true) })
            }
            Tk::Op("(") => {
                let c = self.close_of(s)?;
                self.pos = c + 1;
                let inner = &self.t[s + 1..c];
                if inner.is_empty() || has_top(inner, &[",", ":="]) || has_top_kw(inner, &["for", "yield"]) {
                    return Ok(self.other(s, c + 1, true));
                }
                Ok(self.sub_expr(s + 1, c))
            }
            Tk::Op("[" | "{") => {
                let c = self.close_of(s)?;
                self.pos = c + 1;
                Ok(self.other(s, c + 1, true))
            }
            _ => Err(Fail),
        }
    }
    fn sub(&self, lo: usize, hi: usize) -> P<'_> {
        P { t: &self.t[lo..hi], partner: self.partner, base: self.base + lo, pos: 0 }
    }
    fn sub_expr(&self, lo: usize, hi: usize) -> Expr {
        let mut q = self.sub(lo, hi);
        parse_full(&mut q).unwrap_or_else(|| self.other(lo, hi, false))
    }
    fn sub_args(&self, lo: usize, hi: usize) -> Vec<Arg> {
        let q = self.sub(lo, hi);
        q.args()
    }
    /// The arguments of a call whose parentheses enclose this whole slice.
    fn args(&self) -> Vec<Arg> {
        let mut out = Vec::new();
        for (lo, hi) in split_args(self.t) {
            let seg = &self.t[lo..hi];
            let arg = if matches!(seg.first().map(|t| &t.tk), Some(Tk::Op("**"))) {
                Arg::KwStar(self.sub_expr(lo + 1, hi))
            } else if matches!(seg.first().map(|t| &t.tk), Some(Tk::Op("*"))) {
                Arg::Star(self.sub_expr(lo + 1, hi))
            } else if let (Some(Tk::Name(n)), Some(Tk::Op("="))) = (seg.first().map(|t| &t.tk), seg.get(1).map(|t| &t.tk)) {
                Arg::Kw(n.clone(), self.sub_expr(lo + 2, hi))
            } else {
                Arg::Pos(self.sub_expr(lo, hi))
            };
            out.push(arg);
        }
        out
    }
}

/// The slice parsed as one whole expression, or None when it is not one.
fn parse_full(q: &mut P<'_>) -> Option<Expr> {
    let e = q.test().ok()?;
    (q.pos == q.t.len()).then_some(e)
}

/// Whether a top-level (bracket depth 0) operator of `ops` occurs in the slice.
fn has_top(t: &[Token], ops: &[&str]) -> bool {
    let mut depth = 0usize;
    for tok in t {
        match &tok.tk {
            Tk::Op("(" | "[" | "{") => depth += 1,
            Tk::Op(")" | "]" | "}") => depth = depth.saturating_sub(1),
            Tk::Op(o) if depth == 0 && ops.contains(o) => return true,
            _ => {}
        }
    }
    false
}

fn has_top_kw(t: &[Token], kws: &[&str]) -> bool {
    let mut depth = 0usize;
    for tok in t {
        match &tok.tk {
            Tk::Op("(" | "[" | "{") => depth += 1,
            Tk::Op(")" | "]" | "}") => depth = depth.saturating_sub(1),
            Tk::Name(n) if depth == 0 && kws.contains(&n.as_str()) => return true,
            _ => {}
        }
    }
    false
}

/// Argument ranges of a call's inner slice: split at top-level commas, except inside a lambda's parameter list.
fn split_args(t: &[Token]) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut depth = 0usize;
    let mut start = 0;
    let mut in_lambda = false;
    for (k, tok) in t.iter().enumerate() {
        match &tok.tk {
            Tk::Op("(" | "[" | "{") => depth += 1,
            Tk::Op(")" | "]" | "}") => depth = depth.saturating_sub(1),
            Tk::Name(n) if depth == 0 && n == "lambda" => in_lambda = true,
            Tk::Op(":") if depth == 0 && in_lambda => in_lambda = false,
            Tk::Op(",") if depth == 0 && !in_lambda => {
                out.push((start, k));
                start = k + 1;
            }
            _ => {}
        }
    }
    if start < t.len() {
        out.push((start, t.len()));
    }
    out
}

/// The arguments of the call whose `(` is file token `open` and `)` is file token `close`.
#[must_use]
pub fn call_args(toks: &[Token], partner: &[usize], open: usize, close: usize) -> Vec<Arg> {
    let q = P { t: &toks[open + 1..close], partner, base: open + 1, pos: 0 };
    q.args()
}

/// The int an expression spells with + - * << | & and unary - (`_const`), or None.
#[must_use]
pub fn const_value(e: &Expr) -> Option<i128> {
    match e {
        Expr::Int(v) => Some(*v),
        Expr::Unary(UnOp::USub, x) => const_value(x).and_then(i128::checked_neg),
        Expr::Bin(op, l, r) => {
            let (a, b) = (const_value(l)?, const_value(r)?);
            match op {
                BinOp::Add => a.checked_add(b),
                BinOp::Sub => a.checked_sub(b),
                BinOp::Mult => a.checked_mul(b),
                BinOp::LShift => u32::try_from(b).ok().filter(|&s| s < 127).and_then(|s| a.checked_mul(1i128 << s)),
                BinOp::BitOr => Some(a | b),
                BinOp::BitAnd => Some(a & b),
                _ => None,
            }
        }
        _ => None,
    }
}

/// (base, offset): base None for a literal, else the text of the non-literal part; the value is base + offset
/// (`_lin`).
#[must_use]
pub fn lin(e: &Expr) -> (Option<String>, i128) {
    if let Some(c) = const_value(e) {
        return (None, c);
    }
    if let Expr::Bin(op @ (BinOp::Add | BinOp::Sub), l, r) = e {
        let (lb, lo) = lin(l);
        let (rb, ro) = lin(r);
        if *op == BinOp::Add {
            if lb.is_none() {
                return (rb, lo.saturating_add(ro));
            }
            if rb.is_none() {
                return (lb, lo.saturating_add(ro));
            }
        } else if rb.is_none() {
            return (lb, lo.saturating_sub(ro));
        }
    }
    (Some(unparse(e)), 0)
}

/// The names in a hook-type expression: `UC_HOOK_CODE`, `e['UC_HOOK_CODE']`, `uc.UC_HOOK_CODE`, `a | b`.
#[must_use]
pub fn hook_names(e: &Expr) -> Vec<String> {
    match e {
        Expr::Bin(BinOp::BitOr, l, r) => {
            let mut v = hook_names(l);
            v.extend(hook_names(r));
            v
        }
        Expr::Name(n) | Expr::Attr(_, n) => vec![n.clone()],
        Expr::Sub(_, s) => match &**s {
            Expr::Str(v) => vec![v.clone()],
            _ => vec![],
        },
        _ => vec![],
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pylex::lex;

    fn expr(src: &str) -> Expr {
        let l = lex(&format!("f({src})\n")).unwrap();
        let close = l.partner[1];
        match call_args(&l.toks, &l.partner, 1, close).remove(0) {
            Arg::Pos(e) => e,
            a => panic!("{a:?}"),
        }
    }

    #[test]
    fn unparse_matches_ast_unparse() {
        assert_eq!(unparse(&expr("CAVE+0x10")), "CAVE + 16");
        assert_eq!(unparse(&expr("(a + b) * c")), "(a + b) * c");
        assert_eq!(unparse(&expr("a - (b - c)")), "a - (b - c)");
        assert_eq!(unparse(&expr("S[\"x\"]")), "S['x']");
        assert_eq!(unparse(&expr("m.f(1, k=2)")), "m.f(1, k=2)");
        assert_eq!(unparse(&expr("-x")), "-x");
        assert_eq!(unparse(&expr("(a)")), "a");
    }

    #[test]
    fn constants_and_lin() {
        assert_eq!(const_value(&expr("0x1000 + 2 * 3")), Some(0x1006));
        assert_eq!(const_value(&expr("+1")), None); // unary + is not folded by _const
        assert_eq!(lin(&expr("CAVE + 0x90000")), (Some("CAVE".into()), 0x90000));
        assert_eq!(lin(&expr("0x10 + base - 4")), (Some("base".into()), 12));
        assert_eq!(lin(&expr("4 - base")), (Some("4 - base".into()), 0));
    }

    #[test]
    fn other_nodes() {
        assert!(matches!(expr("a if b else c"), Expr::Other { atomic: false, .. }));
        assert!(matches!(expr("[1, 2]"), Expr::Other { atomic: true, .. }));
        assert!(matches!(expr("lambda a, b: a"), Expr::Other { .. }));
        assert_eq!(hook_names(&expr("UC_HOOK_MEM_READ | uc.UC_HOOK_CODE | e['X']")), ["UC_HOOK_MEM_READ", "UC_HOOK_CODE", "X"]);
    }
}
