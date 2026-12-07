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
//! Limit: a static function never reaches the map, and a declaration by a macro is not seen by the C scanner; the source
//! folders stay the rule (`occ.c` opens `dev/` and `playtest/` only under build guards, the gate's folders test).

use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::path::{Path, PathBuf};

/// The allowance file of kernel ordinals, relative to the tree.
pub const ALLOW: &str = "tests/rel_kernel_allow.txt";

/// The conditions that mark a region (assembly or C) as dev-only. Each is set only by a dev flavour: TELEM, PLAYTEST, PTAGENT,
/// FLIGHTREC and TICKSTUDY by `c_defines`; OWNERTEST by `--owner-test` (the asm refuses it without TELEM or PLAYTEST);
/// HANGG and SHB_DEV are `%define`d in src/asm/00_header.asm under TELEM / PLAYTEST only; HLPROF is added to telem / study only
/// and RATE_LEV to owner-test playtest only (flavour.rs). None is set in a release build. RCTEST_* is not listed: the
/// release test build sets it.
const DEV_FLAGS: [&str; 10] =
    ["TELEM", "PLAYTEST", "PTAGENT", "FLIGHTREC", "TICKSTUDY", "OWNERTEST", "HANGG", "SHB_DEV", "HLPROF", "RATE_LEV"];

/// Floors of the cross-check (today's real numbers, #445: 802 C and 292 asm dev names derived, 699 and 27 seen in the dev maps
/// (most asm dev labels are not map symbols), rounded down by about 15 % (C) and 25 % (asm)): the dev maps must contain at least this many of the derived C names and of the asm names.
pub const MIN_SEEN_C: usize = 600;
/// See [`MIN_SEEN_C`].
pub const MIN_SEEN_ASM: usize = 20;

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
fn strip_c(src: &str) -> String {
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
            while i < b.len() && b[i] != c && b[i] != b'\n' {
                i += if b[i] == b'\\' { 2 } else { 1 };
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

fn tokens(s: &str) -> Vec<Tok> {
    let (b, mut i, mut out) = (s.as_bytes(), 0usize, Vec::new());
    while i < b.len() {
        let c = b[i];
        if c.is_ascii_alphabetic() || c == b'_' {
            let st = i;
            while i < b.len() && (b[i].is_ascii_alphanumeric() || b[i] == b'_') {
                i += 1;
            }
            out.push(Tok::Id(s[st..i].to_owned()));
        } else if c.is_ascii_digit() {
            while i < b.len() && (b[i].is_ascii_alphanumeric() || b[i] == b'.') {
                i += 1;
            }
            out.push(Tok::Id("0".to_owned()));
        } else {
            if !c.is_ascii_whitespace() {
                out.push(Tok::P(char::from(c)));
            }
            i += 1;
        }
    }
    out
}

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
    if st.iter().any(|t| word(t, "static") || word(t, "extern") || word(t, "typedef")) {
        return;
    }
    let first_paren = st.iter().position(|t| *t == Tok::P('('));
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

/// The file-scope definitions of one C file (functions with a body, variables), non-static.
#[must_use]
pub fn c_defs(src: &str) -> BTreeSet<String> {
    let toks = tokens(&strip_c(src));
    let (mut out, mut st): (BTreeSet<String>, Vec<Tok>) = (BTreeSet::new(), Vec::new());
    let (mut i, mut parens) = (0, 0i32);
    while i < toks.len() {
        match &toks[i] {
            Tok::P(';') if parens == 0 => {
                statement_names(&st, false, &mut out);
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
                    statement_names(&st, true, &mut out);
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
    /// Names defined in a dev region and in a live one (C and asm): exempt, and reported.
    pub both: BTreeSet<String>,
}

/// The derived dev set: C file-scope definitions of `src/dev/**` and `src/playtest/**` and inside dev-flag regions of every
/// other C file, assembly labels of dev regions and dev files, each minus what is also defined in a live region.
///
/// # Errors
/// A source file cannot be read.
pub fn dev_symbols(root: &Path) -> Result<DevSet, String> {
    let src = root.join("src");
    let (mut c_dev, mut c_live) = (BTreeSet::new(), BTreeSet::new());
    let (mut a_dev, mut a_live) = (BTreeSet::new(), BTreeSet::new());
    let mut files = Vec::new();
    walk(&src, &["c", "h", "asm", "inc"], &mut files);
    for f in &files {
        let rel = f.strip_prefix(root).unwrap_or(f).to_string_lossy().replace('\\', "/");
        if rel.starts_with("src/gen/") {
            continue;
        }
        let whole = rel.starts_with("src/dev/") || rel.starts_with("src/playtest/");
        let t = std::fs::read_to_string(f).map_err(|e| format!("{}: {e}", f.display()))?;
        if rel.ends_with(".asm") || rel.ends_with(".inc") {
            asm_labels(&t, whole, &mut a_dev, &mut a_live);
        } else if whole {
            c_dev.extend(c_defs(&t));
        } else {
            let (d, l) = c_regions(&t);
            c_dev.extend(c_defs(&d));
            c_live.extend(c_defs(&l));
        }
    }
    let both: BTreeSet<String> =
        c_dev.intersection(&c_live).map(|n| format!("OCC_{n}")).chain(a_dev.intersection(&a_live).cloned()).collect();
    let c: BTreeSet<String> = c_dev.difference(&c_live).map(|n| format!("OCC_{n}")).collect();
    let asm: BTreeSet<String> = a_dev.difference(&a_live).cloned().collect();
    let all = c.union(&asm).cloned().collect();
    Ok(DevSet { all, c, asm, both })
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
    let (mut seen_c, mut seen_a) = (BTreeSet::new(), BTreeSet::new());
    for m in i.dev_maps {
        match text(m) {
            Ok(t) => {
                let names = map_names(&t);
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
        if !dev.both.is_empty() {
            out.push(format!(
                "  info: {} name(s) defined in a dev region and a live one (exempt): {}",
                dev.both.len(),
                dev.both.iter().cloned().collect::<Vec<_>>().join(" ")
            ));
        }
        return (true, out);
    }
    let mut out = vec![format!("reldev: FAIL {} finding(s)", fail.len())];
    out.extend(fail.into_iter().map(|f| format!("  {f}")));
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
        for n in ["g1", "g2", "g3", "def", "tv", "anon", "fp", "msg", "attr_fn"] {
            assert!(d.contains(n), "{n} missing in {d:?}");
        }
        for n in ["s1", "e1", "proto", "local", "sdef", "t", "ty", "cmt", "macro_made", "a", "q", "z"] {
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
        check(&Input { root: &t.0, xbe: &x, stock: Some(&s), map: &map, dev_maps: &tm, floors: (5, 2) })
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
    }
}
