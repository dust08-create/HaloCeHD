//! stack - task 044a (issue #44 rule 2b): an asm routine reserves at most `STACK_MAX` bytes of stack.
//!
//! The C module's frames are checked by the compiler (tools/build_c.py: -Werror=frame-larger-than=4096). This check
//! covers src/ asm (.asm .inc; comments removed). It finds every instruction that reserves stack and takes its size:
//!   `sub esp, X`          reserves X
//!   `add esp, -X`         reserves X (a positive add releases and is not judged)
//!   `lea esp, [esp-X]`    reserves X
//! with an optional size prefix (dword / word / byte / qword) and X a constant expression of literals (decimal, 0x hex,
//! NASM h suffix) and + - * << >> & | and parentheses, read with Python's literal rules (the former check parsed it
//! with `ast`). A reservation above `STACK_MAX` fails. An operand that is not a constant expression (a symbol, a memory
//! reference) fails too, unless it is listed in tests/stack_baseline.txt as `path:function reason` (function = the
//! nearest asm label, '<top>' before any). A baseline line that matches no offender is reported as stale (a note).

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::sync::LazyLock;

use regex::Regex;

use crate::Report;
use crate::alloc::strip;
use crate::util::{asm_labels, label_at, line_of, load_allow, py_strip, read_text, rel_of, walk_src};

pub const BASELINE: &str = "tests/stack_baseline.txt";
/// Bytes; a reservation above it fails (the same bound as the C flag).
pub const STACK_MAX: i128 = 4096;

static SIZE_PREFIX: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)^(?:dword|word|byte|qword|near|short)\s+").unwrap());
static H_SUFFIX: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b([0-9][0-9A-Fa-f]*)[hH]\b").unwrap());
static CHARSET: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[0-9A-Fa-fxX+\-*()<>&| \t]+$").unwrap());
static RESERVE: LazyLock<[(&'static str, Regex); 3]> = LazyLock::new(|| {
    [
        ("sub", Regex::new(r"(?m)\bsub\s+esp\s*,\s*(.*?)\s*$").unwrap()),
        ("add", Regex::new(r"(?m)\badd\s+esp\s*,\s*(.*?)\s*$").unwrap()),
        ("lea", Regex::new(r"(?m)\blea\s+esp\s*,\s*\[\s*esp\s*-\s*(.*?)\s*\]").unwrap()),
    ]
});

/// One stack instruction that is over the limit or not constant.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Offender {
    pub path: String,
    pub line: usize,
    pub func: String,
    /// None: the operand is not a constant
    pub n: Option<i128>,
    pub text: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Tok {
    Int(i128),
    /// a name, a float, or an int too big for this evaluator: never a constant result
    NotInt,
    Op(&'static str),
}

/// Python 3.12's tokenizer on the operand charset; None on a syntax error.
fn tokenize(t: &str) -> Option<Vec<Tok>> {
    let c: Vec<char> = t.chars().collect();
    let n = c.len();
    let ident = |k: usize| k < n && (c[k].is_ascii_alphanumeric() || c[k] == '_');
    let mut out = Vec::new();
    let mut i = 0;
    while i < n {
        let ch = c[i];
        if ch == ' ' || ch == '\t' {
            i += 1;
        } else if ch.is_ascii_digit() {
            let s = i;
            if ch == '0' && i + 1 < n && matches!(c[i + 1], 'x' | 'X' | 'b' | 'B') {
                let radix = if matches!(c[i + 1], 'x' | 'X') { 16 } else { 2 };
                i += 2;
                let ds = i;
                while i < n && c[i].is_digit(radix) {
                    i += 1;
                }
                if i == ds || ident(i) {
                    return None;
                }
                let digits: String = c[ds..i].iter().collect();
                out.push(i128::from_str_radix(&digits, radix).map_or(Tok::NotInt, Tok::Int));
                continue;
            }
            while i < n && c[i].is_ascii_digit() {
                i += 1;
            }
            if i < n && matches!(c[i], 'e' | 'E') {
                let mut k = i + 1;
                if k < n && matches!(c[k], '+' | '-') {
                    k += 1;
                }
                let ds = k;
                while k < n && c[k].is_ascii_digit() {
                    k += 1;
                }
                if k == ds || ident(k) {
                    return None;
                }
                i = k;
                out.push(Tok::NotInt);
                continue;
            }
            if ident(i) {
                return None;
            }
            let digits: String = c[s..i].iter().collect();
            if digits.starts_with('0') && digits.chars().any(|d| d != '0') {
                return None;
            }
            out.push(digits.parse::<i128>().map_or(Tok::NotInt, Tok::Int));
        } else if ch.is_ascii_alphabetic() || ch == '_' {
            while ident(i) {
                i += 1;
            }
            out.push(Tok::NotInt);
        } else {
            let two: String = c[i..(i + 2).min(n)].iter().collect();
            let op = match two.as_str() {
                "<<" => "<<",
                ">>" => ">>",
                "**" => "**",
                "<>" => return None,
                _ => match ch {
                    '+' => "+",
                    '-' => "-",
                    '*' => "*",
                    '(' => "(",
                    ')' => ")",
                    '<' => "<",
                    '>' => ">",
                    '&' => "&",
                    '|' => "|",
                    _ => return None,
                },
            };
            i += op.len();
            out.push(Tok::Op(op));
        }
    }
    Some(out)
}

/// Why an operand is not a constant int: a Python syntax error, or a node or value the evaluator refuses.
#[derive(Debug)]
struct NotConst;

/// A recursive-descent reader of Python's expression grammar restricted to the operand charset, evaluating as the
/// former `_ev` did: ints, unary + -, binary + - * << >> & |; anything else (names, floats, comparisons, `**`, a shift
/// outside 0..=32, a result above 2**40 in magnitude) is not a constant.
struct Eval<'a> {
    t: &'a [Tok],
    p: usize,
}

impl Eval<'_> {
    fn peek(&self) -> Option<Tok> {
        self.t.get(self.p).copied()
    }
    fn eat(&mut self, op: &str) -> bool {
        if matches!(self.peek(), Some(Tok::Op(o)) if o == op) {
            self.p += 1;
            true
        } else {
            false
        }
    }
    fn bin(op: &str, a: i128, b: i128) -> Result<i128, NotConst> {
        let v = match op {
            "+" => a.checked_add(b),
            "-" => a.checked_sub(b),
            "*" => a.checked_mul(b),
            "&" => Some(a & b),
            "|" => Some(a | b),
            _ => {
                if !(0..=32).contains(&b) {
                    return Err(NotConst);
                }
                let sh = u32::try_from(b).map_err(|_| NotConst)?;
                if op == "<<" { a.checked_mul(1i128 << sh) } else { Some(a >> sh) }
            }
        }
        .ok_or(NotConst)?;
        if v.unsigned_abs() > 1u128 << 40 {
            return Err(NotConst);
        }
        Ok(v)
    }
    /// comparison: a chain with `<` / `>` is a Compare node (never a constant)
    fn comparison(&mut self) -> Result<i128, NotConst> {
        let v = self.level(0)?;
        if self.eat("<") || self.eat(">") {
            self.level(0)?;
            return Err(NotConst);
        }
        Ok(v)
    }
    /// binary levels, loosest first: | & shifts + - *
    fn level(&mut self, lvl: usize) -> Result<i128, NotConst> {
        const LEVELS: [&[&str]; 5] = [&["|"], &["&"], &["<<", ">>"], &["+", "-"], &["*"]];
        if lvl == LEVELS.len() {
            return self.factor();
        }
        let mut v = self.level(lvl + 1)?;
        'outer: loop {
            for op in LEVELS[lvl] {
                if self.eat(op) {
                    let r = self.level(lvl + 1)?;
                    v = Self::bin(op, v, r)?;
                    continue 'outer;
                }
            }
            return Ok(v);
        }
    }
    fn factor(&mut self) -> Result<i128, NotConst> {
        if self.eat("-") {
            return self.factor().map(|v| -v);
        }
        if self.eat("+") {
            return self.factor();
        }
        let v = self.atom()?;
        if self.eat("**") {
            self.factor()?;
            return Err(NotConst);
        }
        Ok(v)
    }
    fn atom(&mut self) -> Result<i128, NotConst> {
        match self.peek() {
            Some(Tok::Int(v)) => {
                self.p += 1;
                Ok(v)
            }
            Some(Tok::Op("(")) => {
                self.p += 1;
                let v = self.comparison()?;
                if self.eat(")") { Ok(v) } else { Err(NotConst) }
            }
            _ => Err(NotConst),
        }
    }
}

/// The int a constant operand spells (size prefix allowed), or None when it is not a constant expression.
#[must_use]
pub fn literal(text: &str) -> Option<i128> {
    let t = SIZE_PREFIX.replace(py_strip(text), "");
    let t = H_SUFFIX.replace_all(&t, "0x$1");
    if t.is_empty() || !CHARSET.is_match(&t) {
        return None;
    }
    let toks = tokenize(&t)?;
    let mut e = Eval { t: &toks, p: 0 };
    let v = e.comparison().ok()?;
    (e.p == toks.len()).then_some(v)
}

/// (bytes reserved, or None when not a constant) for one stack instruction.
#[must_use]
pub fn reservation(kind: &str, operand: &str) -> Option<i128> {
    let v = literal(operand)?;
    if kind == "add" {
        return Some(if v < 0 { -v } else { 0 }); // add esp, positive releases: not a reservation
    }
    Some(v.max(0)) // sub esp, -X grows the stack, reserves nothing
}

/// Every stack instruction of src/ asm (an `Offender` record each, whatever its size), in scan order: file, then
/// sub / add / lea, then position.
#[must_use]
pub fn instructions(root: &Path) -> Vec<Offender> {
    let mut out = Vec::new();
    for path in walk_src(root, &[".asm", ".inc"]) {
        let Ok(src) = read_text(&path) else { continue };
        let chars = strip(&src, true);
        let text: String = chars.iter().collect();
        let labels = asm_labels(&chars);
        let rel = rel_of(&path, root);
        for (kind, pat) in RESERVE.iter() {
            for caps in pat.captures_iter(&text) {
                let (Some(whole), Some(op)) = (caps.get(0), caps.get(1)) else { continue };
                let op = op.as_str();
                let at = text[..whole.start()].chars().count();
                out.push(Offender {
                    path: rel.clone(),
                    line: line_of(&chars, at),
                    func: label_at(&labels, at),
                    n: reservation(kind, op),
                    text: format!("{kind} {op}"),
                });
            }
        }
    }
    out
}

/// Every stack instruction as `path:line in function: text = bytes` (the `--dump` view).
#[must_use]
pub fn dump(root: &Path) -> Vec<String> {
    instructions(root)
        .into_iter()
        .map(|s| {
            format!("{}:{} in {}: {} = {}", s.path, s.line, s.func, s.text, s.n.map_or_else(|| "not constant".into(), |v| v.to_string()))
        })
        .collect()
}

/// (offenders, judged, biggest) over src/ asm.
#[must_use]
pub fn scan(root: &Path) -> (Vec<Offender>, usize, i128) {
    let mut offenders = Vec::new();
    let mut judged = 0;
    let mut biggest = 0;
    for s in instructions(root) {
        if let Some(v) = s.n {
            judged += 1;
            biggest = biggest.max(v);
            if v <= STACK_MAX {
                continue;
            }
        }
        offenders.push(s);
    }
    offenders.sort_by(|a, b| (&a.path, a.line).cmp(&(&b.path, b.line)));
    (offenders, judged, biggest)
}

/// (offenders not in the baseline, stale baseline keys).
#[must_use]
pub fn judge(offenders: &[Offender], allow: &BTreeMap<String, String>) -> (Vec<Offender>, Vec<String>) {
    let mut used = BTreeSet::new();
    let mut fails = Vec::new();
    for s in offenders {
        let key = format!("{}:{}", s.path, s.func);
        if allow.contains_key(&key) {
            used.insert(key);
        } else {
            fails.push(s.clone());
        }
    }
    (fails, allow.keys().filter(|k| !used.contains(*k)).cloned().collect())
}

/// The check: fails on an offender not in the baseline, or on a baseline line without a reason.
#[must_use]
pub fn run(root: &Path) -> Report {
    let mut r = Report::default();
    let allow = load_allow(&root.join(BASELINE));
    let (offenders, judged, biggest) = scan(root);
    let (fails, stale) = judge(&offenders, &allow.allow);
    for (n, s) in &allow.bad {
        r.lines.push(format!("FAIL tests/stack_baseline.txt:{n} needs `path:function reason`: {s}"));
    }
    for s in &fails {
        match s.n {
            None => r.lines.push(format!("FAIL {}:{} in {}: stack operand is not a constant ({})", s.path, s.line, s.func, s.text)),
            Some(n) => r
                .lines
                .push(format!("FAIL {}:{} in {}: stack reservation of {n} bytes ({}), limit {STACK_MAX}", s.path, s.line, s.func, s.text)),
        }
        r.lines.push(format!(
            "     fix: move the locals to a static buffer, or allowlist `{}:{} <reason>` in tests/stack_baseline.txt",
            s.path, s.func
        ));
    }
    for k in &stale {
        r.lines.push(format!("note: tests/stack_baseline.txt entry {k} matches no offender (remove it)"));
    }
    if !allow.bad.is_empty() || !fails.is_empty() {
        r.lines.push(format!("stack: FAILED ({} new offender(s))", fails.len()));
        return r;
    }
    r.lines.push(format!(
        "stack: {judged} constant reservation(s) checked (largest {biggest}, limit {STACK_MAX}), {} baselined, 0 new",
        offenders.len()
    ));
    r.ok = true;
    r
}

#[cfg(test)]
mod tests {
    //! Ported from tests/test_check_stack.py: literals, reservation kinds, scans of temp trees, the whole check on temp
    //! trees and on the real tree, and the C frame flag of tools/build_c.py on a compiled snippet.
    use super::*;
    use crate::util::testutil::{TempTree, repo_root};
    use std::process::Command;

    fn tree(files: &[(&str, &str)]) -> TempTree {
        let t = TempTree::new("stack");
        for (rel, text) in files {
            t.write(rel, text);
        }
        t
    }

    fn run_tree(asm: &str, baseline: &str) -> (bool, String) {
        let t = tree(&[("src/asm/a.asm", asm), (BASELINE, baseline)]);
        let r = run(&t.0);
        (r.ok, r.text())
    }

    #[test]
    fn literal_spellings() {
        assert_eq!(literal("4096"), Some(4096));
        assert_eq!(literal("0x1000"), Some(4096));
        assert_eq!(literal("1000h"), Some(4096));
        assert_eq!(literal("0C0h"), Some(0xC0));
        assert_eq!(literal("dword 9000"), Some(9000));
        assert_eq!(literal("-9000"), Some(-9000));
    }

    #[test]
    fn literal_constant_arithmetic() {
        assert_eq!(literal("4096+8"), Some(4104));
        assert_eq!(literal("0x1000*2"), Some(8192));
        assert_eq!(literal("(0x800 << 1) | 4"), Some(0x1004));
    }

    #[test]
    fn literal_not_constant() {
        for s in ["FRAME", "eax", "[ebp+8]", "__import__(\"os\")", "1<<100", "9**9", ""] {
            assert_eq!(literal(s), None, "{s}");
        }
    }

    #[test]
    fn literal_python_syntax_edges() {
        assert_eq!(literal("0b101"), Some(5)); // 'b' is in the charset: a Python binary literal
        assert_eq!(literal("1e3"), None); // a float
        assert_eq!(literal("0123"), None); // leading zeros: a SyntaxError
        assert_eq!(literal("00"), Some(0));
        assert_eq!(literal("--5"), Some(5));
        assert_eq!(literal("4 < 5"), None); // a comparison
        assert_eq!(literal("1a"), None); // invalid decimal literal
        assert_eq!(literal("5 >> 1"), Some(2));
        assert_eq!(literal("1 << 33"), None); // shift outside 0..=32
        assert_eq!(literal("(1 << 32) * (1 << 9)"), None); // above 2**40
        assert_eq!(literal("()"), None);
    }

    #[test]
    fn reservation_kinds() {
        assert_eq!(reservation("sub", "9000"), Some(9000));
        assert_eq!(reservation("add", "-9000"), Some(9000));
        assert_eq!(reservation("add", "9000"), Some(0)); // positive add releases
        assert_eq!(reservation("lea", "9000"), Some(9000));
        assert_eq!(reservation("sub", "FRAME"), None);
    }

    #[test]
    fn deliberate_violation_found() {
        let t = tree(&[("src/asm/a.asm", "big:\n    sub esp, 4097\n    ret\n")]);
        let (off, _, _) = scan(&t.0);
        let got: Vec<(&str, &str, Option<i128>)> = off.iter().map(|o| (o.path.as_str(), o.func.as_str(), o.n)).collect();
        assert_eq!(got, [("src/asm/a.asm", "big", Some(4097))]);
    }

    #[test]
    fn each_hole_is_an_offender() {
        for line in [
            "add esp,-9000",
            "sub esp, dword 9000",
            "lea esp, [esp-9000]",
            "sub esp, 4096+8",
            "sub esp, 0x1000*2",
            "sub esp, FRAME",
            "sub esp, [ebp+8]",
            "add esp, FRAME",
        ] {
            let t = tree(&[("src/asm/a.asm", &format!("f:\n    {line}\n    ret\n"))]);
            assert_eq!(scan(&t.0).0.len(), 1, "{line}");
        }
    }

    #[test]
    fn clean_forms_pass() {
        let t = tree(&[(
            "src/asm/a.asm",
            "f:\n    sub esp, 528 ; sub esp, 9999\n    sub esp, 0x34\n    add esp, 9000\n    sub esp, 0x800*2\n    ret\n",
        )]);
        let (off, judged, _) = scan(&t.0);
        assert_eq!(off.len(), 0);
        assert_eq!(judged, 4);
    }

    #[test]
    fn comment_ignored() {
        let t = tree(&[("src/asm/a.asm", "f:\n    ret ; sub esp, 9000\n")]);
        assert_eq!(scan(&t.0).0.len(), 0);
    }

    #[test]
    fn c_files_not_scanned_by_this_check() {
        let t = tree(&[("src/a.c", "void f(void) { char b[9000]; (void)b; }\n")]);
        assert_eq!(scan(&t.0).0.len(), 0);
    }

    #[test]
    fn judge_baseline_and_stale() {
        let t = tree(&[("src/asm/a.asm", "f:\n    sub esp, FRAME\n    ret\n")]);
        let (off, _, _) = scan(&t.0);
        let allow = BTreeMap::from([("src/asm/a.asm:f".to_string(), "reason".to_string())]);
        assert_eq!(judge(&off, &allow), (vec![], vec![]));
        let old = BTreeMap::from([("src/asm/a.asm:old".to_string(), "r".to_string())]);
        assert_eq!(judge(&[], &old).1, ["src/asm/a.asm:old"]);
    }

    #[test]
    fn current_tree_passes() {
        let root = repo_root();
        let (off, _, _) = scan(&root);
        let allow = load_allow(&root.join(BASELINE));
        assert_eq!(allow.bad.len(), 0);
        assert_eq!(judge(&off, &allow.allow), (vec![], vec![]));
    }

    #[test]
    fn cli_holes_fail_with_path() {
        for line in ["add esp,-9000", "sub esp, dword 9000", "lea esp, [esp-9000]", "sub esp, 4096+8", "sub esp, 0x1000*2", "sub esp, 8192"]
        {
            let (ok, out) = run_tree(&format!("f:\n    {line}\n    ret\n"), "");
            assert!(!ok, "{line}\n{out}");
            assert!(out.contains("src/asm/a.asm:2 in f"), "{line}\n{out}");
        }
    }

    #[test]
    fn cli_symbolic_operand_fails_as_not_constant() {
        let (ok, out) = run_tree("f:\n    sub esp, FRAME\n    ret\n", "");
        assert!(!ok && out.contains("not a constant") && out.contains("src/asm/a.asm"), "{out}");
    }

    #[test]
    fn cli_clean_exits_zero() {
        let (ok, out) = run_tree("f:\n    sub esp, 0x800*2\n    add esp, 9000\n    ret\n", "");
        assert!(ok && out.contains("stack:"), "{out}");
    }

    #[test]
    fn cli_baselined_symbol_exits_zero() {
        let (ok, out) = run_tree("f:\n    sub esp, FRAME\n    ret\n", "src/asm/a.asm:f symbolic frame, reviewed\n");
        assert!(ok, "{out}");
    }

    #[test]
    fn cli_stale_is_a_note() {
        let (ok, out) = run_tree("f:\n    ret\n", "src/asm/a.asm:gone reason\n");
        assert!(ok && out.contains("note:"), "{out}");
    }

    #[test]
    fn cli_baseline_without_reason_fails() {
        let (ok, out) = run_tree("f:\n    ret\n", "src/asm/a.asm:f\n");
        assert!(!ok, "{out}");
    }

    #[test]
    fn cli_real_tree_exits_zero() {
        let r = run(&repo_root());
        assert!(r.ok, "{}", r.text());
    }

    struct BuildC {
        cc: String,
        base: Vec<String>,
        flags: Vec<String>,
        strict: Vec<String>,
    }

    /// The real C compiler and flags of tools/build_c.py (`CC`, `CFLAGS`, `cflags()`, `STRICT`), read from that
    /// module itself.
    fn build_c_flags() -> Option<BuildC> {
        let root = repo_root();
        let out = Command::new("python3")
            .current_dir(root.join("tools"))
            .args([
                "-c",
                "import build_c as B; print(B.CC); print('\\t'.join(B.CFLAGS)); print('\\t'.join(B.cflags())); print('\\t'.join(B.STRICT))",
            ])
            .output()
            .ok()?;
        let text = String::from_utf8(out.stdout).ok()?;
        let mut l = text.lines();
        let split = |s: Option<&str>| s.unwrap_or("").split('\t').map(str::to_owned).collect::<Vec<_>>();
        let cc = l.next()?.to_owned();
        Some(BuildC { cc, base: split(l.next()), flags: split(l.next()), strict: split(l.next()) })
    }

    fn compile(cc: &str, body: &str, flags: &[String]) -> std::process::Output {
        let t = TempTree::new("cframe");
        t.write("f.c", body);
        Command::new(cc).args(flags).arg("-c").arg(t.0.join("f.c")).arg("-o").arg(t.0.join("f.o")).output().unwrap()
    }

    const BIG: &str = "int f(void) { volatile char buf[5000]; buf[0] = 1; return buf[4999]; }\n";
    const SMALL: &str = "int f(void) { volatile char buf[64]; buf[0] = 1; return buf[63]; }\n";

    #[test]
    fn c_frame_flag_is_in_the_real_flags_and_fires() {
        let BuildC { cc, base, flags, strict } = build_c_flags().expect("tools/build_c.py readable by python3");
        let flag = "-Werror=frame-larger-than=4096".to_string();
        assert!(base.contains(&flag));
        assert!(flags.contains(&flag));
        // no compiler is a failure, not a skip: the frame flag must be proven on the real toolchain
        assert!(Command::new(&cc).arg("--version").output().is_ok_and(|o| o.status.success()), "C compiler {cc} missing");
        let r = compile(&cc, BIG, &flags);
        assert!(!r.status.success());
        assert!(String::from_utf8_lossy(&r.stderr).contains("larger than 4096"));
        let both: Vec<String> = flags.iter().chain(&strict).cloned().collect();
        assert!(!compile(&cc, BIG, &both).status.success());
        let r = compile(&cc, SMALL, &both);
        assert!(r.status.success(), "{}", String::from_utf8_lossy(&r.stderr));
    }
}
