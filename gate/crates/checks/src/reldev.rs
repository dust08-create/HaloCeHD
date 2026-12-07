//! `reldev` (#445): the release image holds no dev or playtest code.
//!
//! Two proofs on the head release build, which the gate already makes:
//!   1. Symbols. The NASM map of the release build (`builds/<tag>.map`: every assembly label and equate, and `OCC_<name>`
//!      for every C global) names no symbol that only a dev flavour defines. The dev set is derived from the sources, never
//!      listed by hand: the file-scope definitions of `src/dev/**` and `src/playtest/**` (C, as `OCC_<name>`), and every
//!      assembly label or equate defined inside a TELEM / PLAYTEST / PTAGENT / FLIGHTREC / TICKSTUDY region (or in a file
//!      of those two folders) and nowhere in a live region. The telem, ptagent and playtest maps are a cross-check: the
//!      derived set must find itself in them, or the scanner read nothing and the check FAILs (never a silent pass).
//!   2. Kernel imports. The release image's kernel thunk table holds the stock image's ordinals and nothing else, plus the
//!      rows of `tests/rel_kernel_allow.txt` (`ordinal<TAB>why`). A dev network or file import would show here. The game's
//!      own XNet (system link) is in the stock table, so it is allowed by construction.
//!
//! The C scan reads each file as the dev flavours and as the release compile it (every dev flag defined or none, braces
//! balanced), takes file-scope definitions, statics included (the map holds them as `OCC_<name>`), and keeps the names the
//! dev view defines and the release view does not. A coverage guard compares that set to the `OCC_` names the dev maps hold
//! and the release map lacks (at least 95 %).
//!
//! Limit: a static function the compiler inlined is not in the map, and a definition made by a macro is not seen by the C
//! scanner; dev strings and assets are not checked; the source folders stay the rule (`occ.c` opens `dev/` and `playtest/` only under build guards, the gate's folders test).

use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::path::{Path, PathBuf};

/// The allowance file of kernel ordinals, relative to the tree.
pub const ALLOW: &str = "tests/rel_kernel_allow.txt";

/// The conditions that mark a region (assembly or C) as dev-only. Each is set only by a dev flavour: TELEM, PLAYTEST, PTAGENT,
/// FLIGHTREC and TICKSTUDY by `c_defines`; OWNERTEST by `--owner-test` (the asm refuses it without TELEM or PLAYTEST);
/// HANGG and SHB_DEV are `%define`d in src/asm/00_header.asm under TELEM / PLAYTEST only; HLPROF is added to telem / study only
/// and RATE_LEV to owner-test playtest only (flavour.rs). RCTEST_STOP / RCTEST_EXC are added by `H720_RCTEST` to a release
/// or playtest TEST build (the gate's playtest build, never shipped); the gate's release build and the shipped one leave
/// it empty, so the test hooks (`rc_test_frame`) must not be in the release map. None is set in a release build.
const DEV_FLAGS: [&str; 12] = [
    "TELEM", "PLAYTEST", "PTAGENT", "FLIGHTREC", "TICKSTUDY", "OWNERTEST", "HANGG", "SHB_DEV", "HLPROF", "RATE_LEV", "RCTEST_STOP",
    "RCTEST_EXC",
];

/// Floors of the cross-check (today's real numbers, #445: C and asm dev names derived, 699 and 27 seen in the dev maps
/// (most asm dev labels are not map symbols), rounded down by about 15 % (C) and 25 % (asm)): the dev maps must contain at least this many of the derived C names and of the asm names.
pub const MIN_SEEN_C: usize = 600;
/// See [`MIN_SEEN_C`].
pub const MIN_SEEN_ASM: usize = 24;

/// The C scan must know (see every name defined in) this share of the `OCC_` names that the dev maps hold and the release map lacks.
pub const MIN_COVER_PCT: f64 = 95.0;

const C_KEYWORDS: [&str; 24] = [
    "if", "else", "for", "while", "do", "switch", "case", "return", "break", "continue", "goto", "sizeof", "int", "char", "void",
    "short", "long", "float", "double", "signed", "unsigned", "struct", "union", "enum",
];

/// The symbol names of a NASM map (`Value  Name` rows, value 8 hex digits).
#[must_use]
pub fn map_names(text: &str) -> BTreeSet<String> {
    text.lines()
        .filter_map(|l| {
            let mut it = l.split_whitespace();
            let (v, n) = (it.next()?, it.next()?);
            (it.next().is_none() && v.len() == 8 && v.bytes().all(|b| b.is_ascii_hexdigit())).then(|| n.to_owned())
        })
        .collect()
}

// ---------------------------------------------------------------- assembly

/// (names of an expression that are dev flags: (mentioned positively, mentioned negated)).
fn mentions(expr: &str) -> (bool, bool) {
    let id = |c: char| c.is_ascii_alphanumeric() || c == '_';
    let (mut pos, mut neg) = (false, false);
    for f in DEV_FLAGS {
        for (i, _) in expr.match_indices(f) {
            if expr[..i].chars().next_back().is_some_and(id) || expr[i + f.len()..].chars().next().is_some_and(id) {
                continue;
            }
            let mut before = expr[..i].trim_end().trim_end_matches('(').trim_end();
            before = before.strip_suffix("defined").unwrap_or(before).trim_end().trim_end_matches('(').trim_end();
            if before.ends_with('!') || before.ends_with("not") {
                neg = true;
            } else {
                pos = true;
            }
        }
    }
    (pos, neg)
}

/// The conditional stack of a source text: one frame per open `%if` / `#if`, (the current branch is a dev branch, the else
/// branch will be). Any expression that mentions a dev flag counts: positively mentioned, its then-branch is dev; only
/// negated (`ifndef`, `!defined(X)`), its else-branch is.
#[derive(Default)]
struct Frames(Vec<(bool, bool)>);

impl Frames {
    fn directive(&mut self, word: &str, expr: &str) {
        let (pos, neg) = mentions(expr);
        let branch = if word.ends_with("ndef") {
            (false, pos || neg)
        } else if pos {
            (true, false)
        } else {
            (false, neg)
        };
        match word {
            w if w.starts_with("if") => self.0.push(branch),
            w if w.starts_with("elif") => {
                if let Some(f) = self.0.last_mut() {
                    *f = branch;
                }
            }
            "else" => {
                if let Some(f) = self.0.last_mut() {
                    *f = (f.1, false);
                }
            }
            "endif" => {
                self.0.pop();
            }
            _ => {}
        }
    }

    fn dev(&self) -> bool {
        self.0.iter().any(|f| f.0)
    }
}

/// Adds the labels of one assembly text to `dev` (inside a dev region, or `whole`) or `live`.
fn asm_labels(text: &str, whole: bool, dev: &mut BTreeSet<String>, live: &mut BTreeSet<String>) {
    let mut frames = Frames::default();
    for src_line in text.lines() {
        let code = src_line.split(';').next().unwrap_or("").trim();
        if let Some(rest) = code.strip_prefix('%') {
            let (word, expr) = rest.split_once(char::is_whitespace).unwrap_or((rest, ""));
            frames.directive(word, expr);
            continue;
        }
        let Some(name) = label_of(code) else { continue };
        if whole || frames.dev() {
            dev.insert(name.to_owned());
        } else {
            live.insert(name.to_owned());
        }
    }
}

const CHR_NL: char = '\n';

/// What one view defines: `universe` is every dev flag (the static [`DEV_FLAGS`] and the derived ones), `defined` those of
/// them this view has. Any other macro (an unknown one, a header guard) is taken as defined, so every view chooses the
/// same branch for it and only the dev flags tell the views apart.
struct Env<'a> {
    universe: &'a BTreeSet<String>,
    defined: &'a BTreeSet<String>,
}

impl Env<'_> {
    fn is_def(&self, x: &str) -> bool {
        !self.universe.contains(x) || self.defined.contains(x)
    }
}

/// The value of a `#if` expression in one view.
fn eval_if(expr: &str, env: &Env) -> bool {
    let b = expr.as_bytes();
    let (mut toks, mut i) = (Vec::<String>::new(), 0usize);
    while i < b.len() {
        let c = b[i];
        if c.is_ascii_alphanumeric() || c == b'_' {
            let st = i;
            while i < b.len() && (b[i].is_ascii_alphanumeric() || b[i] == b'_') {
                i += 1;
            }
            toks.push(expr[st..i].to_owned());
        } else {
            if !c.is_ascii_whitespace() {
                // `&&`, `||` as one token; any other operator is one character
                if (c == b'&' || c == b'|') && b.get(i + 1) == Some(&c) {
                    toks.push(expr[i..i + 2].to_owned());
                    i += 1;
                } else {
                    toks.push(char::from(c).to_string());
                }
            }
            i += 1;
        }
    }
    let mut p = 0;
    or_expr(&toks, &mut p, env)
}

fn or_expr(t: &[String], p: &mut usize, d: &Env) -> bool {
    let mut v = and_expr(t, p, d);
    while t.get(*p).is_some_and(|x| x == "||") {
        *p += 1;
        v |= and_expr(t, p, d);
    }
    v
}

fn and_expr(t: &[String], p: &mut usize, d: &Env) -> bool {
    let mut v = not_expr(t, p, d);
    // anything that is not `&&` / `||` / `)` after an operand (a comparison, a number) is skipped
    while let Some(x) = t.get(*p) {
        if x == "&&" {
            *p += 1;
            v &= not_expr(t, p, d);
        } else if x == "||" || x == ")" {
            break;
        } else {
            *p += 1;
        }
    }
    v
}

fn not_expr(t: &[String], p: &mut usize, d: &Env) -> bool {
    match t.get(*p).map(String::as_str) {
        Some("!") => {
            *p += 1;
            !not_expr(t, p, d)
        }
        Some("(") => {
            *p += 1;
            let v = or_expr(t, p, d);
            if t.get(*p).is_some_and(|x| x == ")") {
                *p += 1;
            }
            v
        }
        Some("defined") => {
            *p += 1;
            let paren = t.get(*p).is_some_and(|x| x == "(");
            if paren {
                *p += 1;
            }
            let v = t.get(*p).is_none_or(|x| d.is_def(x));
            *p += 1;
            if paren && t.get(*p).is_some_and(|x| x == ")") {
                *p += 1;
            }
            v
        }
        Some(x) => {
            *p += 1;
            if d.universe.contains(x) {
                d.defined.contains(x)
            } else {
                !x.parse::<u64>().is_ok_and(|n| n == 0)
            }
        }
        None => true,
    }
}

/// One C file as one compile sees it.
struct View {
    /// The active lines; every other line (directive, inactive, comment tail) is blank, so line numbers are the file's.
    text: String,
    /// Per line: the line sits inside a conditional block (a header's include guard does not count).
    cond: Vec<bool>,
    /// The macros `#define`d on active lines.
    defines: BTreeSet<String>,
    /// The include guards of the file (`#ifndef X` / `#define X`): never a dev flag, whatever the file's view.
    guards: BTreeSet<String>,
}

/// One C file as the compile of a flavour sees it (`env`: the dev flags it defines; none for the release). Conditions on
/// other macros take their then-branch in every view. Directives are dropped, so a view has balanced braces.
fn c_view(text: &str, env: &Env) -> View {
    // frame: (parent active, a branch was taken, this branch is active, an include guard)
    let mut frames: Vec<(bool, bool, bool, bool)> = Vec::new();
    let mut v = View { text: String::with_capacity(text.len()), cond: Vec::new(), defines: BTreeSet::new(), guards: BTreeSet::new() };
    let (mut cont, mut in_comment, mut code_seen) = (false, false, false);
    // `#ifndef X` as the first thing of a file, followed by `#define X`: an include guard
    let mut guard_name: Option<String> = None;
    for l in text.lines() {
        let t = l.trim_start();
        let (inside, active) = (frames.iter().any(|f| !f.3), frames.last().is_none_or(|f| f.2));
        v.cond.push(inside);
        if in_comment {
            in_comment = !l.contains("*/");
            v.text.push(CHR_NL);
            continue;
        }
        if cont || t.starts_with('#') {
            if !cont {
                let d = t[1..].trim_start();
                let w_end = d.find(|c: char| !c.is_ascii_alphabetic()).unwrap_or(d.len());
                let (word, expr) = (&d[..w_end], d[w_end..].trim());
                let truth = |w: &str| match w {
                    "ifdef" | "elifdef" => env.is_def(expr),
                    "ifndef" | "elifndef" => !env.is_def(expr) || !env.universe.contains(expr),
                    _ => eval_if(expr, env),
                };
                match word {
                    "if" | "ifdef" | "ifndef" => {
                        let c = truth(word);
                        let first = frames.is_empty() && !code_seen && word == "ifndef";
                        guard_name = first.then(|| expr.to_owned());
                        frames.push((active, c, active && c, false));
                    }
                    "elif" | "elifdef" | "elifndef" => {
                        if let Some(f) = frames.last_mut() {
                            let c = !f.1 && truth(word);
                            f.2 = f.0 && c;
                            f.1 |= c;
                        }
                    }
                    "else" => {
                        if let Some(f) = frames.last_mut() {
                            f.2 = f.0 && !f.1;
                            f.1 = true;
                        }
                    }
                    "endif" => {
                        frames.pop();
                    }
                    "define" => {
                        let name: String = expr.chars().take_while(|c| c.is_ascii_alphanumeric() || *c == '_').collect();
                        if guard_name.take().is_some_and(|g| g == name)
                            && let Some(f) = frames.last_mut()
                        {
                            f.3 = true;
                            v.guards.insert(name.clone());
                        }
                        if active && !name.is_empty() {
                            v.defines.insert(name);
                        }
                    }
                    _ => {}
                }
                if word != "define" {
                    guard_name = guard_name.filter(|_| word == "ifndef");
                }
            }
            cont = l.trim_end().ends_with('\\');
            in_comment = l.rfind("/*").is_some_and(|a| l.rfind("*/").is_none_or(|b| b < a));
            v.text.push(CHR_NL);
            continue;
        }
        if !t.is_empty() {
            code_seen = true;
        }
        if active {
            v.text.push_str(l);
        }
        v.text.push(CHR_NL);
    }
    v
}

/// The dev flavours as the macros each defines (flavour.rs `c_defines`, `Flags::defines`; the asm `HANGG` / `SHB_DEV`
/// `%define`s of 00_header.asm): telem (+ study and the hot-loop profile), playtest, playtest + agent, and the owner-test
/// builds of telem and playtest (+ the rating lever). Every dev view is one of these, so a branch of mixed polarity
/// (`RATE_LEV && !TELEM`) is in the view that really takes it.
const FLAVOURS: [&[&str]; 7] = [
    &["PLAYTEST", "HANGG", "RCTEST_STOP", "RCTEST_EXC"],
    &["TELEM", "FLIGHTREC", "HANGG"],
    &["TELEM", "FLIGHTREC", "HANGG", "TICKSTUDY", "HLPROF"],
    &["PLAYTEST", "HANGG"],
    &["TELEM", "PLAYTEST", "PTAGENT", "HANGG"],
    &["PLAYTEST", "HANGG", "OWNERTEST", "SHB_DEV", "RATE_LEV"],
    &["TELEM", "FLIGHTREC", "HANGG", "OWNERTEST", "SHB_DEV"],
];

/// The dev flags of a set of C sources: the static [`DEV_FLAGS`] and every macro `#define`d in a branch that some dev
/// flavour's view takes and the release view does not (`FX_DEV`, `SC_FRESH`, `OCC_HYB`), to a fixpoint (a macro defined under
/// a derived flag is derived too). Also what each flavour defines. `texts`: (whole-dev file, text); the files of the dev
/// folders are not in the release view.
fn derive_flags(texts: &[(bool, &str)]) -> (BTreeSet<String>, Vec<BTreeSet<String>>) {
    let mut universe: BTreeSet<String> = DEV_FLAGS.iter().map(|s| (*s).to_owned()).collect();
    let mut defined: Vec<BTreeSet<String>> = FLAVOURS.iter().map(|f| f.iter().map(|s| (*s).to_owned()).collect()).collect();
    let none = BTreeSet::new();
    loop {
        let (mut all_dev, mut all_rel, mut guards) = (BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
        let mut seen: Vec<BTreeSet<String>> = vec![BTreeSet::new(); FLAVOURS.len()];
        for (whole, t) in texts {
            for (k, s) in seen.iter_mut().enumerate() {
                let v = c_view(t, &Env { universe: &universe, defined: &defined[k] });
                s.extend(v.defines);
                guards.extend(v.guards);
            }
            if !whole {
                all_rel.extend(c_view(t, &Env { universe: &universe, defined: &none }).defines);
            }
        }
        for s in &seen {
            all_dev.extend(s.iter().cloned());
        }
        let before = (universe.len(), defined.iter().map(BTreeSet::len).sum::<usize>());
        universe.extend(all_dev.difference(&all_rel).filter(|m| !guards.contains(*m)).cloned());
        for (d, s) in defined.iter_mut().zip(&seen) {
            d.extend(s.iter().filter(|m| universe.contains(*m)).cloned());
        }
        if before == (universe.len(), defined.iter().map(BTreeSet::len).sum::<usize>()) {
            return (universe, defined);
        }
    }
}

/// One C text split by its conditional regions: (the text inside a dev region, the live text). Directives are dropped.
fn c_regions(text: &str) -> (String, String) {
    let (mut dev, mut live) = (String::new(), String::new());
    let mut frames = Frames::default();
    // `cont`: a directive continues on the next line (backslash); `in_comment`: a comment opened on a directive line is open
    let (mut cont, mut in_comment) = (false, false);
    for l in text.lines() {
        let t = l.trim_start();
        if in_comment {
            in_comment = !l.contains("*/");
            continue;
        }
        if cont || t.starts_with('#') {
            if !cont {
                let d = t[1..].trim_start();
                let w_end = d.find(|c: char| !c.is_ascii_alphabetic()).unwrap_or(d.len());
                frames.directive(&d[..w_end], &d[w_end..]);
            }
            cont = l.trim_end().ends_with('\\');
            in_comment = l.rfind("/*").is_some_and(|a| l.rfind("*/").is_none_or(|b| b < a));
            continue;
        }
        let buf = if frames.dev() { &mut dev } else { &mut live };
        buf.push_str(l);
        buf.push('\n');
    }
    (dev, live)
}

/// `name:` or `name equ|db|dw|dd|dq|resX`: the defined name (no local `.x`, no macro-local `%%x`).
fn label_of(line: &str) -> Option<&str> {
    let end = line.find(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, '_' | '$' | '#' | '@' | '~' | '?')))?;
    let (name, rest) = line.split_at(end);
    if name.is_empty() || name.as_bytes()[0].is_ascii_digit() {
        return None;
    }
    let rest_t = rest.trim_start();
    let ok = rest.starts_with(':')
        || ["equ", "db", "dw", "dd", "dq", "resb", "resw", "resd", "resq"]
            .iter()
            .any(|k| rest_t.len() >= k.len() && rest_t[..k.len()].eq_ignore_ascii_case(k) && !rest_t[k.len()..].starts_with(|c: char| c.is_ascii_alphanumeric() || c == '_'));
    let dir = ["db", "dw", "dd", "dq", "equ"].iter().any(|k| name.eq_ignore_ascii_case(k));
    (ok && !dir && rest.starts_with(|c: char| c == ':' || c.is_whitespace())).then_some(name)
}

// ----------------------------------------------------------------------- C

/// Removes comments, string and character literals and preprocessor lines (with their continuations); keeps newlines.
/// An assembly label that opens a string literal (`"b42_tick:\n    call .."`, a top-level `__asm__`) is a definition too: it goes
/// to `labels` with its 0-based line.
fn strip_c(src: &str, labels: &mut Vec<(String, usize)>) -> String {
    let b = src.as_bytes();
    let (mut out, mut i, mut bol) = (String::with_capacity(src.len()), 0usize, true);
    while i < b.len() {
        let c = b[i];
        if c == b'/' && b.get(i + 1) == Some(&b'*') {
            i += 2;
            while i + 1 < b.len() && !(b[i] == b'*' && b[i + 1] == b'/') {
                if b[i] == b'\n' {
                    out.push('\n');
                }
                i += 1;
            }
            i += 2;
            out.push(' ');
        } else if c == b'/' && b.get(i + 1) == Some(&b'/') {
            while i < b.len() && b[i] != b'\n' {
                i += 1;
            }
        } else if c == b'"' || c == b'\'' {
            i += 1;
            let start = i;
            while i < b.len() && b[i] != c && b[i] != b'\n' {
                i += if b[i] == b'\\' { 2 } else { 1 };
            }
            if c == b'"' {
                let lit = src.get(start..i.min(src.len())).unwrap_or("");
                if let Some((name, rest)) = lit.split_once(':')
                    && name.starts_with(|ch: char| ch.is_ascii_alphabetic() || ch == '_')
                    && name.chars().all(|ch| ch.is_ascii_alphanumeric() || ch == '_')
                    && (rest.is_empty() || rest.starts_with("\\n"))
                {
                    labels.push((name.to_owned(), out.bytes().filter(|x| *x == b'\n').count()));
                }
            }
            i += 1;
            out.push_str("0 ");
            bol = false;
        } else if c == b'#' && bol {
            // a directive: to the end of the line, joined by backslash-newline
            while i < b.len() {
                if b[i] == b'\n' && (i == 0 || b[i - 1] != b'\\') {
                    break;
                }
                if b[i] == b'\n' {
                    out.push('\n');
                }
                i += 1;
            }
        } else {
            out.push(char::from(c));
            if c == b'\n' {
                bol = true;
            } else if !c.is_ascii_whitespace() {
                bol = false;
            }
            i += 1;
        }
    }
    out
}

#[derive(Debug, PartialEq, Eq, Clone)]
enum Tok {
    Id(String),
    P(char),
}

/// The tokens of a stripped text, and the 0-based line of each.
fn tokens(s: &str) -> (Vec<Tok>, Vec<usize>) {
    let (b, mut i, mut out, mut lines, mut line) = (s.as_bytes(), 0usize, Vec::new(), Vec::new(), 0usize);
    while i < b.len() {
        let c = b[i];
        if c.is_ascii_alphabetic() || c == b'_' {
            let st = i;
            while i < b.len() && (b[i].is_ascii_alphanumeric() || b[i] == b'_') {
                i += 1;
            }
            out.push(Tok::Id(s[st..i].to_owned()));
            lines.push(line);
        } else if c.is_ascii_digit() {
            while i < b.len() && (b[i].is_ascii_alphanumeric() || b[i] == b'.') {
                i += 1;
            }
            out.push(Tok::Id("0".to_owned()));
            lines.push(line);
        } else {
            if c == b'\n' {
                line += 1;
            } else if !c.is_ascii_whitespace() {
                out.push(Tok::P(char::from(c)));
                lines.push(line);
            }
            i += 1;
        }
    }
    (out, lines)
}

/// Macros that define a function or a variable named by their first argument (`PF_THUNK(fa_s_ai, ..)`, src/pf.h).
const DEF_MACROS: [&str; 1] = ["PF_THUNK"];

const NOT_DECL: [&str; 6] = ["__attribute__", "__declspec", "__asm__", "asm", "sizeof", "_Alignas"];

/// The names a file-scope statement defines (non-static, non-extern, non-typedef): function definitions and variables.
fn statement_names(raw: &[Tok], body: bool, out: &mut BTreeSet<String>) {
    // drop `__attribute__((..))` and friends with their parentheses
    let mut kept: Vec<Tok> = Vec::new();
    let mut i = 0;
    while i < raw.len() {
        if matches!(&raw[i], Tok::Id(x) if NOT_DECL.contains(&x.as_str()) && x != "sizeof") && raw.get(i + 1) == Some(&Tok::P('(')) {
            let mut depth = 0;
            while i < raw.len() {
                match raw[i] {
                    Tok::P('(') => depth += 1,
                    Tok::P(')') => depth -= 1,
                    _ => {}
                }
                i += 1;
                if depth == 0 && i > 0 && raw[i - 1] == Tok::P(')') {
                    break;
                }
            }
            continue;
        }
        kept.push(raw[i].clone());
        i += 1;
    }
    let st = kept.as_slice();
    let ids = |t: &Tok| matches!(t, Tok::Id(_));
    let word = |t: &Tok, w: &str| matches!(t, Tok::Id(x) if x == w);
    if st.iter().any(|t| word(t, "extern") || word(t, "typedef")) {
        return;
    }
    if let [Tok::Id(m), Tok::P('('), Tok::Id(n), ..] = st
        && DEF_MACROS.contains(&m.as_str())
    {
        out.insert(n.clone());
        return;
    }
    let mut first_paren = st.iter().position(|t| *t == Tok::P('('));
    // `u32 tab[1u + 2u * (N - 1u)];`: a bracket before the first parenthesis makes it an array, not a prototype
    if !body && let (Some(p), Some(b)) = (first_paren, st.iter().position(|t| *t == Tok::P('['))) {
        first_paren = (b > p).then_some(p);
    }
    let has_assign = st.contains(&Tok::P('='));
    // a definition names itself in its last top-level parameter list (`MACRO_NOT_ENDED T name(args) {`: the first group is junk)
    let first_paren = if body {
        let mut depth = 0;
        let mut last = first_paren;
        for (k, t) in st.iter().enumerate() {
            match t {
                Tok::P('(') => {
                    if depth == 0 {
                        last = Some(k);
                    }
                    depth += 1;
                }
                Tok::P(')') => depth -= 1,
                _ => {}
            }
        }
        last
    } else {
        first_paren
    };
    if let Some(p) = first_paren.filter(|_| !has_assign || body) {
        // a function definition has a body; a call-like macro or prototype has none
        let name = match st.get(p + 1) {
            Some(Tok::P('*')) => st[p + 1..].iter().find(|t| ids(t)).cloned(), // `T (*fp)(..)`
            _ => st[..p].iter().rev().find(|t| ids(t)).cloned(),
        };
        if let Some(Tok::Id(n)) = name {
            let fn_ptr = matches!(st.get(p + 1), Some(Tok::P('*')));
            if (body && !NOT_DECL.contains(&n.as_str()) && !fn_ptr) || (!body && fn_ptr) {
                out.insert(n);
            }
        }
        return;
    }
    // variables: declarators split at top-level commas, name = last identifier before `=` or `[`
    let tagged = st.iter().any(|t| word(t, "struct") || word(t, "union") || word(t, "enum"));
    let mut cleaned: Vec<&Tok> = Vec::new();
    let mut k = 0;
    while k < st.len() {
        if word(&st[k], "struct") || word(&st[k], "union") || word(&st[k], "enum") {
            k += if st.get(k + 1).is_some_and(ids) { 2 } else { 1 };
            continue;
        }
        cleaned.push(&st[k]);
        k += 1;
    }
    let (mut depth, mut cur, mut decls): (i32, Vec<&Tok>, Vec<Vec<&Tok>>) = (0, Vec::new(), Vec::new());
    for t in cleaned {
        match t {
            Tok::P('(' | '[' | '{') => depth += 1,
            Tok::P(')' | ']' | '}') => depth -= 1,
            Tok::P(',') if depth == 0 => {
                decls.push(std::mem::take(&mut cur));
                continue;
            }
            _ => {}
        }
        cur.push(t);
    }
    decls.push(cur);
    for (n, d) in decls.iter().enumerate() {
        let mut head: Vec<&Tok> = Vec::new();
        let mut depth = 0;
        for t in d {
            match t {
                Tok::P('=') if depth == 0 => break,
                Tok::P('[' | '(' | '{') => depth += 1,
                Tok::P(']' | ')' | '}') => depth -= 1,
                t if depth == 0 => head.push(t),
                _ => {}
            }
        }
        // a declarator is types, names and `*` only: `k < n` or `x++` is a statement of a function body split by a region
        if head.iter().any(|t| matches!(t, Tok::P(c) if *c != '*')) {
            continue;
        }
        let idents: Vec<&String> = head.iter().filter_map(|t| if let Tok::Id(s) = t { Some(s) } else { None }).collect();
        // the first declarator needs a type before the name unless a struct body or tag supplied it
        if let Some(name) = idents.last().filter(|_| idents.len() >= 2 || n > 0 || tagged) {
            out.insert((*name).clone());
        }
    }
}

/// The file-scope definitions of one C text (functions with a body, variables, statics included, `PF_THUNK`s, assembly labels).
#[must_use]
pub fn c_defs(src: &str) -> BTreeSet<String> {
    c_defs_at(src).into_keys().collect()
}

/// [`c_defs`] with the 0-based line each name's statement starts on (the first one, for a name defined twice).
#[must_use]
pub fn c_defs_at(src: &str) -> BTreeMap<String, usize> {
    let mut labels = Vec::new();
    let (toks, lines) = tokens(&strip_c(src, &mut labels));
    let mut out: BTreeMap<String, usize> = labels.into_iter().collect();
    let mut st: Vec<Tok> = Vec::new();
    let mut st_line = 0;
    let names = |st: &[Tok], body: bool, line: usize, out: &mut BTreeMap<String, usize>| {
        let mut found = BTreeSet::new();
        statement_names(st, body, &mut found);
        for n in found {
            out.entry(n).or_insert(line);
        }
    };
    let (mut i, mut parens) = (0, 0i32);
    while i < toks.len() {
        if st.is_empty() {
            st_line = lines[i];
        }
        match &toks[i] {
            Tok::P(';') if parens == 0 => {
                names(&st, false, st_line, &mut out);
                st.clear();
            }
            Tok::P('{') => {
                // matching close
                let mut depth = 0;
                let mut j = i;
                while j < toks.len() {
                    match toks[j] {
                        Tok::P('{') => depth += 1,
                        Tok::P('}') => {
                            depth -= 1;
                            if depth == 0 {
                                break;
                            }
                        }
                        _ => {}
                    }
                    j += 1;
                }
                let is_fn = st.contains(&Tok::P('(')) && !st.contains(&Tok::P('=')) && st.last() == Some(&Tok::P(')'))
                    || st.iter().any(|t| matches!(t, Tok::Id(x) if x == "__attribute__")) && st.contains(&Tok::P('(')) && !st.contains(&Tok::P('='));
                if is_fn {
                    names(&st, true, st_line, &mut out);
                    st.clear();
                } else {
                    // struct body or initializer: part of the statement
                    st.push(Tok::P('{'));
                    st.push(Tok::P('}'));
                }
                i = j;
            }
            t => {
                match t {
                    Tok::P('(') => parens += 1,
                    Tok::P(')') => parens -= 1,
                    _ => {}
                }
                st.push(t.clone());
            }
        }
        i += 1;
    }
    out
}

// -------------------------------------------------------------------- walk

fn walk(dir: &Path, exts: &[&str], out: &mut Vec<PathBuf>) {
    let Ok(rd) = std::fs::read_dir(dir) else { return };
    let mut es: Vec<_> = rd.flatten().map(|e| e.path()).collect();
    es.sort();
    for p in es {
        if p.is_dir() {
            walk(&p, exts, out);
        } else if p.extension().and_then(|e| e.to_str()).is_some_and(|e| exts.contains(&e)) {
            out.push(p);
        }
    }
}

/// The derived dev set of a tree.
#[derive(Debug, Default)]
pub struct DevSet {
    /// Every name that must not be in a release map: `OCC_<c name>` and assembly labels.
    pub all: BTreeSet<String>,
    /// Of those, the C names (`OCC_..`) and the assembly labels.
    pub c: BTreeSet<String>,
    pub asm: BTreeSet<String>,
    /// Every C name the scan saw defined in either view (`OCC_..`): the dev-only ones, the live ones and the shared.
    pub known: BTreeSet<String>,
    /// Names defined in a dev region and in a live one (C and asm): exempt, and reported.
    pub both: BTreeSet<String>,
    /// The dev flags beyond the static ones that the sources derive (`FX_DEV`, `SC_FRESH`, `OCC_HYB`, ...).
    pub derived_flags: BTreeSet<String>,
    /// Where the release view defines each C name (`OCC_..`): (file, 1-based line, inside a conditional block).
    pub live_sites: BTreeMap<String, Vec<(String, usize, bool)>>,
}

/// The derived dev set: C file-scope definitions of `src/dev/**` and `src/playtest/**` and inside dev-flag regions of every
/// other C file, assembly labels of dev regions and dev files, each minus what is also defined in a live region.
///
/// # Errors
/// A source file cannot be read.
pub fn dev_symbols(root: &Path) -> Result<DevSet, String> {
    let src = root.join("src");
    let (mut c_dev, mut c_live, mut c_frag) = (BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
    let (mut a_dev, mut a_live) = (BTreeSet::new(), BTreeSet::new());
    let mut files = Vec::new();
    walk(&src, &["c", "h", "asm", "inc"], &mut files);
    // (relative path, whole-dev file, text) of every source but the generated ones
    let mut texts: Vec<(String, bool, String)> = Vec::new();
    for f in &files {
        let rel = f.strip_prefix(root).unwrap_or(f).to_string_lossy().replace('\\', "/");
        if !rel.starts_with("src/gen/") {
            let whole = rel.starts_with("src/dev/") || rel.starts_with("src/playtest/");
            texts.push((rel, whole, std::fs::read_to_string(f).map_err(|e| format!("{}: {e}", f.display()))?));
        }
    }
    let c_texts: Vec<(bool, &str)> =
        texts.iter().filter(|(r, ..)| !r.ends_with(".asm") && !r.ends_with(".inc")).map(|(_, w, t)| (*w, t.as_str())).collect();
    let (universe, defined) = derive_flags(&c_texts);
    let none = BTreeSet::new();
    let mut live_sites: BTreeMap<String, Vec<(String, usize, bool)>> = BTreeMap::new();
    for (rel, whole, t) in &texts {
        if rel.ends_with(".asm") || rel.ends_with(".inc") {
            asm_labels(t, *whole, &mut a_dev, &mut a_live);
            continue;
        }
        for d in &defined {
            c_dev.extend(c_defs(&c_view(t, &Env { universe: &universe, defined: d }).text));
        }
        if !whole {
            let v = c_view(t, &Env { universe: &universe, defined: &none });
            for (n, line) in c_defs_at(&v.text) {
                live_sites.entry(format!("OCC_{n}")).or_default().push((rel.clone(), line + 1, v.cond.get(line).copied().unwrap_or(false)));
                c_live.insert(n);
            }
            c_frag.extend(c_defs(&c_regions(t).0));
        }
    }
    let both: BTreeSet<String> =
        c_frag.intersection(&c_live).map(|n| format!("OCC_{n}")).chain(a_dev.intersection(&a_live).cloned()).collect();
    let c: BTreeSet<String> = c_dev.difference(&c_live).map(|n| format!("OCC_{n}")).collect();
    let asm: BTreeSet<String> = a_dev.difference(&a_live).cloned().collect();
    let all = c.union(&asm).cloned().collect();
    let known = c_dev.union(&c_live).map(|n| format!("OCC_{n}")).collect();
    let derived_flags = universe.into_iter().filter(|f| !DEV_FLAGS.contains(&f.as_str())).collect();
    Ok(DevSet { all, c, asm, known, both, derived_flags, live_sites })
}

// ------------------------------------------------------------- the check

/// The leaked names: the derived dev set found in the release map, sorted.
#[must_use]
pub fn leaks(dev: &BTreeSet<String>, release: &BTreeSet<String>) -> Vec<String> {
    dev.intersection(release).cloned().collect()
}

// ----------------------------------------------------------------- imports

fn u32_at(d: &[u8], o: usize) -> Option<u32> {
    d.get(o..o + 4).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

/// The kernel import ordinals of an XBE image: the thunk table at the (XOR-decoded) kernel thunk address of the header,
/// one `0x80000000 | ordinal` word each until the zero word.
///
/// # Errors
/// The image is not an XBE, or the table lies outside its sections.
pub fn kernel_imports(d: &[u8]) -> Result<BTreeSet<u32>, String> {
    if d.get(..4) != Some(b"XBEH") {
        return Err("not an XBE (no XBEH magic)".to_owned());
    }
    let rd = |o: usize| u32_at(d, o).ok_or_else(|| "truncated XBE header".to_owned());
    let (base, nsec, shdr, thunk) = (rd(0x104)?, rd(0x11C)?, rd(0x120)?, rd(0x158)?);
    let sh = shdr.checked_sub(base).ok_or("section headers below the base address")? as usize;
    let secs: Vec<(u32, u32, u32)> = (0..nsec as usize)
        .map(|i| Ok((rd(sh + 56 * i + 4)?, rd(sh + 56 * i + 8)?, rd(sh + 56 * i + 12)?)))
        .collect::<Result<_, String>>()?;
    // retail then debug key: the decoded address must fall inside a section
    for key in [0x5B6D_40B6u32, 0xEFB1_F152] {
        let va = thunk ^ key;
        let Some(&(sva, _, raw)) = secs.iter().find(|(v, vs, _)| va >= *v && va - *v < *vs) else { continue };
        let mut off = raw as usize + (va - sva) as usize;
        let mut out = BTreeSet::new();
        loop {
            let w = u32_at(d, off).ok_or("kernel thunk table runs off the image")?;
            if w == 0 {
                return Ok(out);
            }
            out.insert(w & 0x7FFF_FFFF);
            off += 4;
            if out.len() > 4096 {
                return Err("kernel thunk table has no end".to_owned());
            }
        }
    }
    Err("kernel thunk address decodes outside every section (neither retail nor debug key)".to_owned())
}

/// The allowance rows: ordinal to why. A missing file is an empty list.
///
/// # Errors
/// A row is not `ordinal<TAB>why` with both written, or an ordinal is listed twice.
pub fn allow(text: &str) -> Result<BTreeMap<u32, String>, String> {
    let mut out = BTreeMap::new();
    for (n, l) in text.lines().enumerate().filter(|(_, l)| !l.trim().is_empty() && !l.starts_with('#')) {
        let Some((o, why)) = l.split_once('\t') else { return Err(format!("{ALLOW}:{}: want `ordinal<TAB>why`", n + 1)) };
        let ord: u32 = o.trim().parse().map_err(|_| format!("{ALLOW}:{}: `{}` is not a decimal ordinal", n + 1, o.trim()))?;
        if why.trim().is_empty() {
            return Err(format!("{ALLOW}:{}: the why must be written", n + 1));
        }
        if out.insert(ord, why.trim().to_owned()).is_some() {
            return Err(format!("{ALLOW}:{}: ordinal {ord} is listed twice", n + 1));
        }
    }
    Ok(out)
}

/// The import verdict: lines that FAIL (an ordinal beyond stock plus the allowance, or an allow row that is stale).
#[must_use]
pub fn import_findings(release: &BTreeSet<u32>, stock: &BTreeSet<u32>, allow: &BTreeMap<u32, String>) -> Vec<String> {
    let mut f = Vec::new();
    for o in release.difference(stock) {
        if !allow.contains_key(o) {
            f.push(format!("kernel import ordinal {o} is in the release image but not in the stock image (list it in {ALLOW} with a reason, or remove the import)"));
        }
    }
    for o in allow.keys() {
        if !release.contains(o) || stock.contains(o) {
            f.push(format!("{ALLOW}: ordinal {o} is not an extra import of the release image now: delete the row"));
        }
    }
    f
}

/// What the check reads: the tree, the release image and map, the stock image, the dev flavours' maps.
pub struct Input<'a> {
    pub root: &'a Path,
    pub xbe: &'a Path,
    pub stock: Option<&'a Path>,
    pub map: &'a Path,
    pub dev_maps: &'a [PathBuf],
    /// The cross-check floors: derived C names and asm labels the dev maps must contain ([`MIN_SEEN_C`], [`MIN_SEEN_ASM`]).
    pub floors: (usize, usize),
    /// `--write-residue FILE`: write the residue group there (the baseline) instead of judging it.
    pub residue_out: Option<&'a Path>,
}

/// The pinned residue, relative to the tree: the C names that the dev maps hold and the release map lacks, that the scan knows
/// as live definitions, and that are not derived dev-only (unreferenced live code the release link drops).
pub const RESIDUE: &str = "tests/rel_residue_baseline.txt";

/// `part / whole` as a fraction.
fn pct_of(part: usize, whole: usize) -> f64 {
    let f = |n: usize| f64::from(u32::try_from(n).unwrap_or(u32::MAX));
    f(part) / f(whole)
}

/// The `info:` line of the names defined in a dev region and a live one.
fn both_line(dev: &DevSet) -> Option<String> {
    (!dev.both.is_empty()).then(|| {
        format!(
            "  info: {} name(s) defined in a dev region and a live one (exempt): {}",
            dev.both.len(),
            dev.both.iter().cloned().collect::<Vec<_>>().join(" ")
        )
    })
}

/// What the scanner derives from one file (`gate check reldev --dump FILE`): C names of the dev view minus the release view
/// (statics included), or the dev-region labels of an assembly file.
///
/// # Errors
/// The file cannot be read.
pub fn dump(file: &Path) -> Result<Vec<String>, String> {
    let t = std::fs::read_to_string(file).map_err(|e| format!("{}: {e}", file.display()))?;
    if file.extension().is_some_and(|e| e == "asm" || e == "inc") {
        let (mut d, mut l) = (BTreeSet::new(), BTreeSet::new());
        asm_labels(&t, false, &mut d, &mut l);
        return Ok(d.difference(&l).map(|n| format!("asm {n}")).collect());
    }
    let norm = file.to_string_lossy().replace(char::from(92), "/");
    let whole = norm.contains("/dev/") || norm.contains("/playtest/");
    // the dev flags come from the whole `src` tree the file sits in (else from the file alone)
    let mut owned: Vec<(bool, String)> = vec![(whole, t.clone())];
    if let Some(src) = file.ancestors().find(|a| a.file_name().is_some_and(|n| n == "src")) {
        let mut cs = Vec::new();
        walk(src, &["c", "h"], &mut cs);
        owned = cs
            .iter()
            .filter_map(|p| {
                let n = p.to_string_lossy().replace(char::from(92), "/");
                Some((n.contains("/dev/") || n.contains("/playtest/"), std::fs::read_to_string(p).ok()?))
            })
            .collect();
    }
    let texts: Vec<(bool, &str)> = owned.iter().map(|(w, s)| (*w, s.as_str())).collect();
    let (universe, defined) = derive_flags(&texts);
    let mut dv = BTreeSet::new();
    for d in &defined {
        dv.extend(c_defs(&c_view(&t, &Env { universe: &universe, defined: d }).text));
    }
    let lv = if whole { BTreeSet::new() } else { c_defs(&c_view(&t, &Env { universe: &universe, defined: &BTreeSet::new() }).text) };
    let mut out: Vec<String> = dv.difference(&lv).map(|n| format!("dev  OCC_{n}")).collect();
    out.extend(dv.intersection(&lv).map(|n| format!("both OCC_{n}")));
    out.extend(lv.difference(&dv).map(|n| format!("live OCC_{n}")));
    Ok(out)
}

/// The check: (passed, report lines).
#[must_use]
pub fn check(i: &Input) -> (bool, Vec<String>) {
    let mut fail = Vec::new();
    let read = |p: &Path| std::fs::read(p).map_err(|e| format!("reldev: FAIL {}: {e}", p.display()));
    let text = |p: &Path| read(p).map(|b| String::from_utf8_lossy(&b).into_owned());
    let dev = match dev_symbols(i.root) {
        Ok(d) => d,
        Err(e) => return (false, vec![format!("reldev: FAIL {e}")]),
    };
    let release = match text(i.map) {
        Ok(t) => map_names(&t),
        Err(e) => return (false, vec![e]),
    };
    if release.len() < 100 {
        return (false, vec![format!("reldev: FAIL {}: only {} symbol(s): not a NASM map of a release build", i.map.display(), release.len())]);
    }
    // the derived set must find itself in the dev flavours' maps, by part and to a floor, or the scanners read too little
    let (mut seen_c, mut seen_a, mut dev_occ) = (BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
    for m in i.dev_maps {
        match text(m) {
            Ok(t) => {
                let names = map_names(&t);
                dev_occ.extend(names.iter().filter(|n| n.starts_with("OCC_") && !release.contains(*n)).cloned());
                seen_c.extend(dev.c.intersection(&names).cloned());
                seen_a.extend(dev.asm.intersection(&names).cloned());
            }
            Err(e) => return (false, vec![e]),
        }
    }
    let (c_n, a_n) = (dev.c.len(), dev.asm.len());
    if i.dev_maps.is_empty() {
        fail.push("no --dev-map: the derived dev set cannot be cross-checked against a dev build".to_owned());
    }
    if c_n == 0 || a_n == 0 {
        fail.push(format!("the source scan derived {c_n} C name(s) and {a_n} asm label(s): it reads nothing"));
    }
    if !i.dev_maps.is_empty() && (seen_c.len() < i.floors.0 || seen_a.len() < i.floors.1) {
        fail.push(format!(
            "the dev maps hold {} of {c_n} derived C name(s) (floor {}) and {} of {a_n} asm label(s) (floor {}): the source scan reads too little",
            seen_c.len(),
            i.floors.0,
            seen_a.len(),
            i.floors.1
        ));
    }
    // coverage: the C names the dev maps hold and the release map lacks must be (almost all) names the source scan derived
    let missed: Vec<&String> = dev_occ.iter().filter(|n| !dev.known.contains(*n)).collect();
    let derived = dev_occ.iter().filter(|n| dev.c.contains(*n)).count();
    let cover = if dev_occ.is_empty() { 100.0 } else { 100.0 * pct_of(dev_occ.len() - missed.len(), dev_occ.len()) };
    if cover < MIN_COVER_PCT {
        fail.push(format!(
            "the C scan knows {cover:.1} % of the {} OCC_ name(s) the dev maps hold and the release map lacks (floor {MIN_COVER_PCT} %); unknown {}: {}",
            dev_occ.len(),
            missed.len(),
            missed.iter().take(300).map(|n| n.as_str()).collect::<Vec<_>>().join(" ")
        ));
    }
    if let Some(k) = dev.c.iter().find(|n| C_KEYWORDS.contains(&&n[4..])) {
        fail.push(format!("{k} is a C keyword, not a definition: the source scan read a statement fragment as a name"));
    }
    // the residue: map-only names the scan knows but did not derive. Pinned; none may sit under a conditional block
    let residue: BTreeSet<&String> = dev_occ.iter().filter(|n| dev.known.contains(*n) && !dev.c.contains(*n)).collect();
    if let Some(out) = i.residue_out {
        let body: String = residue.iter().fold(String::new(), |mut s, n| {
            let _ = writeln!(s, "{n}");
            s
        });
        let head = format!("# the C names the dev maps hold and the release map lacks, defined live and not derived dev-only: code the release link drops as unreferenced (#445, checks::reldev). Only shrinks.\n{body}");
        if let Err(e) = std::fs::write(out, head) {
            fail.push(format!("{}: {e}", out.display()));
        }
    } else {
        let pinned: BTreeSet<String> = std::fs::read_to_string(i.root.join(RESIDUE))
            .unwrap_or_default()
            .lines()
            .filter(|l| !l.trim().is_empty() && !l.starts_with('#'))
            .map(|l| l.trim().to_owned())
            .collect();
        let grown: Vec<&&String> = residue.iter().filter(|n| !pinned.contains(**n)).collect();
        if !grown.is_empty() {
            fail.push(format!(
                "{} residue name(s) are not in {RESIDUE} (live code the release link drops; a new one may be dev code behind a macro the scan missed): {}",
                grown.len(),
                grown.iter().take(60).map(|n| n.as_str()).collect::<Vec<_>>().join(" ")
            ));
        }
        for n in &residue {
            for (file, line, _) in dev.live_sites.get(*n).into_iter().flatten().filter(|s| s.2) {
                fail.push(format!("residue name {n} is defined under a conditional block at {file}:{line}: a dev branch the scan took as live?"));
            }
        }
    }
    let leaked = leaks(&dev.all, &release);
    for n in &leaked {
        fail.push(format!("dev symbol {n} is in the release link map {} (defined in src/dev, src/playtest or a TELEM/PLAYTEST-only asm region)", i.map.display()));
    }
    // kernel imports
    let imports = (|| {
        let rel = kernel_imports(&read(i.xbe)?).map_err(|e| format!("reldev: {}: {e}", i.xbe.display()))?;
        let stock = match i.stock {
            Some(s) => kernel_imports(&read(s)?).map_err(|e| format!("reldev: {}: {e}", s.display()))?,
            None => return Err("reldev: no --stock image: the stock import set is the baseline".to_owned()),
        };
        let al = match std::fs::read_to_string(i.root.join(ALLOW)) {
            Ok(t) => allow(&t)?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => BTreeMap::new(),
            Err(e) => return Err(format!("{ALLOW}: {e}")),
        };
        Ok((import_findings(&rel, &stock, &al), rel.len(), stock.len()))
    })();
    let (nrel, nstock) = match imports {
        Ok((f, r, s)) => {
            fail.extend(f);
            (r, s)
        }
        Err(e) => {
            fail.push(e);
            (0, 0)
        }
    };
    if fail.is_empty() {
        let mut l = String::new();
        let _ = write!(
            l,
            "reldev: release map holds none of {} dev symbol(s) ({c_n} C, {a_n} asm; {} + {} seen in {} dev map(s)); {nrel} kernel import(s), stock {nstock}",
            dev.all.len(),
            seen_c.len(),
            seen_a.len(),
            i.dev_maps.len()
        );
        let mut out = vec![l];
        out.extend(both_line(&dev));
        out.push(format!(
            "  coverage: the scan knows {cover:.1} % of the {} OCC_ name(s) in the dev maps and not in release ({} unknown); {derived} are derived dev-only; residue {} (live code the release link drops as unreferenced, pinned in {RESIDUE}); unknown: {}",
            dev_occ.len(),
            missed.len(),
            residue.len(),
            missed.iter().take(40).map(|n| n.as_str()).collect::<Vec<_>>().join(" ")
        ));
        out.push(format!(
            "  dev flags derived from the sources (beyond the {} static): {} {}",
            DEV_FLAGS.len(),
            dev.derived_flags.len(),
            dev.derived_flags.iter().take(30).cloned().collect::<Vec<_>>().join(" ")
        ));
        return (true, out);
    }
    let mut out = vec![format!("reldev: FAIL {} finding(s)", fail.len())];
    out.extend(fail.into_iter().map(|f| format!("  {f}")));
    out.extend(both_line(&dev));
    (false, out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;

    fn names(v: &[&str]) -> BTreeSet<String> {
        v.iter().map(|s| (*s).to_owned()).collect()
    }

    fn map_text(v: &[&str]) -> String {
        let mut t = String::from("Value     Name\n");
        for (i, n) in v.iter().enumerate() {
            let _ = writeln!(t, "{:08X}  {n}", 0x1000 + i);
        }
        t
    }

    /// A tiny XBE: header with the kernel thunk table of `ords` in one section at VA 0x20000 (file offset 0x400).
    fn xbe(ords: &[u32]) -> Vec<u8> {
        let mut d = vec![0u8; 0x400 + 4 * (ords.len() + 1)];
        d[..4].copy_from_slice(b"XBEH");
        let w = |d: &mut Vec<u8>, o: usize, v: u32| d[o..o + 4].copy_from_slice(&v.to_le_bytes());
        w(&mut d, 0x104, 0x10000);
        w(&mut d, 0x11C, 1);
        w(&mut d, 0x120, 0x10000 + 0x200); // section header at file 0x200
        w(&mut d, 0x158, 0x20000 ^ 0x5B6D_40B6);
        w(&mut d, 0x200 + 4, 0x20000); // VA
        w(&mut d, 0x200 + 8, 0x1000); // VSize
        w(&mut d, 0x200 + 12, 0x400); // raw
        for (k, o) in ords.iter().enumerate() {
            w(&mut d, 0x400 + 4 * k, 0x8000_0000 | o);
        }
        d
    }

    #[test]
    fn map_names_read_value_name_rows_only() {
        let m = map_names("-- Symbols --\nValue Name\n0042BD3C  OCC_x\n00000005  GOR\nzzzz  nothex\n");
        assert_eq!(m, names(&["OCC_x", "GOR"]));
    }

    #[test]
    fn c_scanner_finds_definitions_not_declarations() {
        let src = "#include <x.h>\n#define M(a) a\nstatic int s1;\nextern int e1;\nint g1;\nint g2 = 3, g3[4] = {1,2};\nvoid proto(int);\n\
                   void def(int a) { int local; local = a; }\nstatic void sdef(void) {}\nstruct t { int a; };\nstruct t tv;\nstruct { int q; } anon;\n\
                   typedef struct { int z; } ty;\nvoid (*fp)(int);\nM(macro_made);\nconst char *msg = \"a;b{\"; /* int cmt; */\n\
                   u32 __attribute__((aligned(4))) attr_fn(void) { return 1; }\n";
        let d = c_defs(src);
        for n in ["g1", "g2", "g3", "def", "tv", "anon", "fp", "msg", "attr_fn", "s1", "sdef"] {
            assert!(d.contains(n), "{n} missing in {d:?}");
        }
        for n in ["e1", "proto", "local", "t", "ty", "cmt", "macro_made", "a", "q", "z"] {
            assert!(!d.contains(n), "{n} wrongly in {d:?}");
        }
    }

    #[test]
    fn asm_regions_follow_the_guards() {
        let t = "live_a:\n%ifdef TELEM\ndev_a:\nDEV_EQ equ 5\n%else\nelse_live:\n%endif\n%ifndef PLAYTEST\nrel_only:\n%else\npt_only:\n%endif\n\
                 %ifdef OTHER\nother_live:\n%endif\nboth:\n%ifdef TELEM\nboth:\n%endif\n";
        let (mut d, mut l) = (BTreeSet::new(), BTreeSet::new());
        asm_labels(t, false, &mut d, &mut l);
        assert_eq!(d, names(&["dev_a", "DEV_EQ", "pt_only", "both"]));
        assert_eq!(l, names(&["live_a", "else_live", "rel_only", "other_live", "both"]));
    }

    #[test]
    fn imports_equal_stock_pass_extra_fails_allow_waives_and_goes_stale() {
        let stock = kernel_imports(&xbe(&[1, 2, 3])).unwrap();
        assert_eq!(stock, [1, 2, 3].into_iter().collect());
        let same = kernel_imports(&xbe(&[3, 2, 1])).unwrap();
        assert_eq!(import_findings(&same, &stock, &BTreeMap::new()), Vec::<String>::new());
        let extra = kernel_imports(&xbe(&[1, 2, 3, 99])).unwrap();
        let f = import_findings(&extra, &stock, &BTreeMap::new());
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("ordinal 99"));
        let al = allow("# c\n99\tneeded for x\n").unwrap();
        assert_eq!(import_findings(&extra, &stock, &al), Vec::<String>::new());
        let f = import_findings(&same, &stock, &al);
        assert!(f[0].contains("delete the row"), "{f:?}");
        assert!(allow("99\t\n").is_err() && allow("x\twhy\n").is_err() && allow("1\ta\n1\tb\n").is_err());
        assert!(kernel_imports(b"nope").is_err());
    }

    fn tree(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        t.put("src/dev/d.c", "int dev_var;\nvoid dev_fn(void) { }\n");
        t.put("src/asm/a.asm", "live_l:\n%ifdef TELEM\ndev_l:\n%endif\n");
        t.put("src/halo720.asm", "%include \"asm/a.asm\"\n%if defined(TELEM) || defined(X)\nexpr_dev:\n%endif\n");
        t.put(
            "src/x.c",
            "int live_g;\n#ifdef TELEM\nuint32_t fc_wnd, fc_fills;\n#endif\n#if !defined(TELEM)\nint rel_only;\n#else\nint else_dev;\n#endif\n",
        );
        t
    }

    /// Every dev name of `tree()` in a dev map.
    const DEVS: &[&str] = &["OCC_dev_var", "OCC_dev_fn", "OCC_fc_wnd", "OCC_fc_fills", "OCC_else_dev", "dev_l", "expr_dev"];

    fn run(t: &Tmp, rel_syms: &[&str], tel_syms: &[&str], rel_ords: &[u32]) -> (bool, Vec<String>) {
        let filler: Vec<String> = (0..120).map(|i| format!("f{i}")).collect();
        let mut rel: Vec<&str> = filler.iter().map(String::as_str).collect();
        rel.extend_from_slice(rel_syms);
        let mut tel = rel.clone();
        tel.extend_from_slice(tel_syms);
        std::fs::write(t.0.join("rel.map"), map_text(&rel)).unwrap();
        std::fs::write(t.0.join("tel.map"), map_text(&tel)).unwrap();
        std::fs::write(t.0.join("rel.xbe"), xbe(rel_ords)).unwrap();
        std::fs::write(t.0.join("stock.xbe"), xbe(&[1, 2, 3])).unwrap();
        let tm = if tel_syms.is_empty() { vec![] } else { vec![t.0.join("tel.map")] };
        let (map, x, s) = (t.0.join("rel.map"), t.0.join("rel.xbe"), t.0.join("stock.xbe"));
        check(&Input { root: &t.0, xbe: &x, stock: Some(&s), map: &map, dev_maps: &tm, floors: (5, 2), residue_out: None })
    }

    #[test]
    fn clean_release_passes() {
        let t = tree("reldev-ok");
        let (ok, out) = run(&t, &["live_l"], DEVS, &[1, 2, 3]);
        assert!(ok, "{out:?}");
        assert!(out[0].contains("none of 7 dev symbol(s)"), "{out:?}");
    }

    #[test]
    fn planted_dev_symbols_fail() {
        let t = tree("reldev-leak");
        for plant in ["OCC_dev_fn", "OCC_dev_var", "dev_l", "OCC_fc_wnd", "expr_dev", "OCC_else_dev"] {
            let (ok, out) = run(&t, &["live_l", plant], DEVS, &[1, 2, 3]);
            assert!(!ok && out.iter().any(|l| l.contains(plant) && l.contains("release link map")), "{plant}: {out:?}");
        }
    }

    #[test]
    fn planted_kernel_import_fails_and_the_allowance_waives_it() {
        let t = tree("reldev-imp");
        let (ok, out) = run(&t, &["live_l"], DEVS, &[1, 2, 3, 77]);
        assert!(!ok && out.iter().any(|l| l.contains("ordinal 77")), "{out:?}");
        t.put(ALLOW, "77\tthe reason\n");
        assert!(run(&t, &["live_l"], DEVS, &[1, 2, 3, 77]).0);
    }

    #[test]
    fn a_scan_that_finds_nothing_in_the_dev_maps_fails() {
        let t = tree("reldev-blind");
        let (ok, out) = run(&t, &["live_l"], &["unrelated"], &[1, 2, 3]);
        assert!(!ok && out.iter().any(|l| l.contains("reads too little")), "{out:?}");
    }

    #[test]
    fn a_dev_set_half_missing_from_the_dev_maps_fails() {
        let t = tree("reldev-half");
        let (ok, out) = run(&t, &["live_l"], &DEVS[..3], &[1, 2, 3]);
        assert!(!ok && out.iter().any(|l| l.contains("reads too little")), "{out:?}");
    }

    #[test]
    fn no_dev_map_fails() {
        let t = tree("reldev-nomap");
        let (ok, out) = run(&t, &["live_l"], &[], &[1, 2, 3]);
        assert!(!ok && out.iter().any(|l| l.contains("no --dev-map")), "{out:?}");
    }

    #[test]
    fn a_name_in_a_dev_and_a_live_region_is_reported_not_flagged() {
        let t = tree("reldev-both");
        t.put("src/y.c", "int shared;
#ifdef PLAYTEST
int shared2;
#else
int shared2;
#endif
");
        let (ok, out) = run(&t, &["live_l", "OCC_shared2"], DEVS, &[1, 2, 3]);
        assert!(ok, "{out:?}");
        assert!(out.iter().any(|l| l.contains("info") && l.contains("OCC_shared2")), "{out:?}");
    }

    /// The real tree: names defined only under `#ifdef TELEM` in a non-dev file (src/fctx.c) are in the derived set.
    #[test]
    fn the_real_tree_derives_ifdef_telem_c_names() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
        let d = dev_symbols(&root).unwrap();
        assert!(d.c.contains("OCC_fc_wnd"), "fc_wnd missing: {} C names", d.c.len());
        assert!(d.c.len() >= MIN_SEEN_C && d.asm.len() >= MIN_SEEN_ASM, "{} C, {} asm", d.c.len(), d.asm.len());
        assert!(d.c.iter().all(|n| !C_KEYWORDS.contains(&&n[4..])), "a keyword among the derived names");
    }

    /// `#ifdef TELEM if (a) { #else if (b) { #endif` leaves one `{` per view: a later dev definition is still found, and no
    /// fragment name (`k`, `if`) is derived.
    #[test]
    fn an_unbalanced_region_fragment_loses_nothing() {
        let src = "void f(int a, int b) {\n#ifdef TELEM\n    if (a) {\n#else\n    if (b) {\n#endif\n        int k = 1; for (k = 0; k < b; k++) { }\n    }\n}\n\
                   #ifdef TELEM\nstatic u32 dev_static;\nu32 dev_global;\n#endif\nu32 live_global;\n";
        let (dv, lv) = (view_defs(src, &["TELEM"]), view_defs(src, &[]));
        assert!(dv.contains("dev_static") && dv.contains("dev_global") && !lv.contains("dev_static") && lv.contains("live_global"));
        for n in ["if", "k", "a", "b"] {
            assert!(!dv.contains(n) && !lv.contains(n), "{n}");
        }
    }

    /// The definitions of `src` in a view where the static dev flags `on` are defined.
    fn view_defs(src: &str, on: &[&str]) -> BTreeSet<String> {
        let uni: BTreeSet<String> = DEV_FLAGS.iter().map(|s| (*s).to_owned()).collect();
        let defined: BTreeSet<String> = on.iter().map(|s| (*s).to_owned()).collect();
        c_defs(&c_view(src, &Env { universe: &uni, defined: &defined }).text)
    }

    /// A flag macro `#define`d under TELEM in one file and used as `#ifdef <macro>` in another (and one defined under that, to
    /// a fixpoint) is a dev flag: the static under it is derived. A header's include guard is never one.
    #[test]
    fn a_macro_defined_only_under_a_dev_flag_is_a_dev_flag() {
        let t = tree("reldev-flags");
        t.put("src/m.h", "#ifndef M_H\n#define M_H\n#if defined(TELEM) || defined(PLAYTEST)\n#define MY_DEV 1\n#endif\n#ifdef MY_DEV\n#define MY_DEV2 1\n#endif\n#endif\n");
        t.put("src/u.c", "#ifdef MY_DEV\nstatic u32 hidden_dev;\n#endif\n#ifdef MY_DEV2\nu32 hidden_dev2;\n#endif\nu32 plain;\n");
        let d = dev_symbols(&t.0).unwrap();
        assert!(d.c.contains("OCC_hidden_dev") && d.c.contains("OCC_hidden_dev2") && !d.c.contains("OCC_plain"), "{:?}", d.c);
        assert!(d.derived_flags.contains("MY_DEV") && d.derived_flags.contains("MY_DEV2") && !d.derived_flags.contains("M_H"));
        assert!(d.live_sites["OCC_plain"].iter().all(|s| !s.2), "{:?}", d.live_sites["OCC_plain"]);
    }

    /// `PF_THUNK(name, ..)`, an array whose size has parentheses, and an assembly label opening a string are definitions.
    #[test]
    fn macro_array_and_asm_label_definitions_are_seen() {
        let d = c_defs("PF_THUNK(fa_s_x, PFI_X, 0x10);\nu32 tab[1u + 2u * (N - 1u)];\n__asm__(\".text\\n\" \"lbl_x:\\n ret\\n\" \"1: ret\\n\");\nvoid proto(int (a));\n");
        for n in ["fa_s_x", "tab", "lbl_x"] {
            assert!(d.contains(n), "{n} in {d:?}");
        }
        assert!(!d.contains("proto") && !d.contains("1"));
    }

    /// A branch of mixed polarity (`RATE_LEV && !TELEM`) is in the owner-test playtest view, so its definition is derived.
    #[test]
    fn a_mixed_polarity_branch_is_taken_by_its_flavour() {
        let src = "#if defined(RATE_LEV) && !defined(TELEM)\nu32 rate_only;\n#endif\n";
        assert!(view_defs(src, &["RATE_LEV", "PLAYTEST"]).contains("rate_only"));
        assert!(!view_defs(src, &["TELEM", "RATE_LEV"]).contains("rate_only") && !view_defs(src, &[]).contains("rate_only"));
        let t = tree("reldev-mixed");
        t.put("src/r.c", src);
        assert!(dev_symbols(&t.0).unwrap().c.contains("OCC_rate_only"));
    }

    /// The residue (map-only, known, not derived): a new name past the baseline FAILs; one under a conditional block FAILs.
    #[test]
    fn the_residue_is_pinned_and_never_conditional() {
        let t = tree("reldev-residue");
        let tel: Vec<&str> = DEVS.iter().copied().chain(["OCC_live_g"]).collect();
        let (ok, out) = run(&t, &["live_l"], &tel, &[1, 2, 3]);
        assert!(!ok && out.iter().any(|l| l.contains("not in tests/rel_residue_baseline.txt") && l.contains("OCC_live_g")), "{out:?}");
        t.put(RESIDUE, "# pinned\nOCC_live_g\n");
        let (ok, out) = run(&t, &["live_l"], &tel, &[1, 2, 3]);
        assert!(ok, "{out:?}");
        assert!(out.iter().any(|l| l.contains("residue 1")), "{out:?}");
        t.put("src/x.c", "#ifdef SOME_UNKNOWN\nint live_g;\n#endif\n");
        let (ok, out) = run(&t, &["live_l"], &tel, &[1, 2, 3]);
        assert!(!ok && out.iter().any(|l| l.contains("under a conditional block") && l.contains("OCC_live_g")), "{out:?}");
    }

    #[test]
    fn dump_names_statics_of_a_dev_file_and_a_dev_region() {
        let t = tree("reldev-dump");
        t.put("src/dev/s.c", "static u32 bu_k;\nstatic void sf(void) { }\n");
        let d = dump(&t.0.join("src/dev/s.c")).unwrap();
        assert!(d.iter().any(|l| l == "dev  OCC_bu_k") && d.iter().any(|l| l == "dev  OCC_sf"), "{d:?}");
    }

    #[test]
    fn eval_if_follows_the_dev_flags() {
        let uni: BTreeSet<String> = DEV_FLAGS.iter().map(|s| (*s).to_owned()).collect();
        let ev = |e: &str, on: &[&str]| {
            let defined: BTreeSet<String> = on.iter().map(|s| (*s).to_owned()).collect();
            eval_if(e, &Env { universe: &uni, defined: &defined })
        };
        let any = "defined(TELEM) || defined(PLAYTEST)";
        assert!(ev(any, &["TELEM"]) && ev(any, &["PLAYTEST"]) && !ev(any, &[]));
        let none = "!defined(TELEM) && !defined(PLAYTEST)";
        assert!(!ev(none, &["TELEM"]) && ev(none, &[]));
        // mixed polarity is true in the one flavour that takes it
        let mixed = "defined(RATE_LEV) && !defined(TELEM)";
        assert!(ev(mixed, &["RATE_LEV", "PLAYTEST"]) && !ev(mixed, &["TELEM"]) && !ev(mixed, &[]));
        assert!(ev("SOME_UNKNOWN_MACRO", &[]) && !ev("0", &["TELEM"]));
    }

    /// The coverage guard: a dev map holding many `OCC_` names the scan did not derive FAILs and lists them.
    #[test]
    fn low_coverage_of_the_dev_maps_fails() {
        let t = tree("reldev-cover");
        let mut tel: Vec<String> = DEVS.iter().map(|s| (*s).to_owned()).collect();
        tel.extend((0..40).map(|i| format!("OCC_missed{i}")));
        let tel: Vec<&str> = tel.iter().map(String::as_str).collect();
        let (ok, out) = run(&t, &["live_l"], &tel, &[1, 2, 3]);
        assert!(!ok && out.iter().any(|l| l.contains("scan knows") && l.contains("OCC_missed0")), "{out:?}");
    }
}
