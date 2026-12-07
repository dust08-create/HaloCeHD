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

/// The conditions that mark an assembly region as dev-only.
const DEV_FLAGS: [&str; 5] = ["TELEM", "PLAYTEST", "PTAGENT", "FLIGHTREC", "TICKSTUDY"];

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

/// Adds the labels of one assembly text to `dev` (inside a dev region, or `whole`) or `live`.
fn asm_labels(text: &str, whole: bool, dev: &mut BTreeSet<String>, live: &mut BTreeSet<String>) {
    // one frame per open %if: (the current branch is a dev branch, the else branch will be)
    let mut frames: Vec<(bool, bool)> = Vec::new();
    for raw in text.lines() {
        let line = raw.split(';').next().unwrap_or("").trim();
        if let Some(rest) = line.strip_prefix('%') {
            let (word, arg) = rest.split_once(char::is_whitespace).unwrap_or((rest, ""));
            let flag = DEV_FLAGS.contains(&arg.trim());
            match word {
                w if w.starts_with("if") => frames.push((w == "ifdef" && flag, w == "ifndef" && flag)),
                w if w.starts_with("elif") => {
                    if let Some(f) = frames.last_mut() {
                        *f = (w == "elifdef" && flag, false);
                    }
                }
                "else" => {
                    if let Some(f) = frames.last_mut() {
                        *f = (f.1, false);
                    }
                }
                "endif" => {
                    frames.pop();
                }
                _ => {}
            }
            continue;
        }
        let Some(name) = label_of(line) else { continue };
        if whole || frames.iter().any(|f| f.0) {
            dev.insert(name.to_owned());
        } else {
            live.insert(name.to_owned());
        }
    }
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
    let has_assign = st.iter().any(|t| *t == Tok::P('='));
    if let Some(p) = first_paren.filter(|_| !has_assign || body) {
        // a function definition has a body; a call-like macro or prototype has none
        let name = match st.get(p + 1) {
            Some(Tok::P('*')) => st[p + 1..].iter().find(|t| ids(t)).cloned(), // `T (*fp)(..)`
            _ => st[..p].iter().rev().find(|t| ids(t)).cloned(),
        };
        if let Some(Tok::Id(n)) = name {
            if body && !NOT_DECL.contains(&n.as_str()) && !matches!(st.get(p + 1), Some(Tok::P('*'))) {
                out.insert(n);
            } else if !body && matches!(st.get(p + 1), Some(Tok::P('*'))) {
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
        let idents: Vec<&String> = head.iter().filter_map(|t| if let Tok::Id(s) = t { Some(s) } else { None }).collect();
        // the first declarator needs a type before the name unless a struct body or tag supplied it
        if let Some(name) = idents.last() {
            if idents.len() >= 2 || n > 0 || tagged {
                out.insert((*name).clone());
            }
        }
    }
}

/// The file-scope definitions of one C file (functions with a body, variables), non-static.
#[must_use]
pub fn c_defs(src: &str) -> BTreeSet<String> {
    let toks = tokens(&strip_c(src));
    let (mut out, mut st): (BTreeSet<String>, Vec<Tok>) = (BTreeSet::new(), Vec::new());
    let mut i = 0;
    while i < toks.len() {
        match &toks[i] {
            Tok::P(';') => {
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
                let is_fn = st.iter().any(|t| *t == Tok::P('(')) && !st.iter().any(|t| *t == Tok::P('=')) && st.last() == Some(&Tok::P(')'))
                    || st.iter().any(|t| matches!(t, Tok::Id(x) if x == "__attribute__")) && st.iter().any(|t| *t == Tok::P('(')) && !st.iter().any(|t| *t == Tok::P('='));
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
            t => st.push(t.clone()),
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

/// The derived dev set of a tree: (map names that must not be in a release map, how many came from C, how many from asm).
///
/// # Errors
/// A source file cannot be read.
pub fn dev_symbols(root: &Path) -> Result<(BTreeSet<String>, usize, usize), String> {
    let src = root.join("src");
    let (mut c, mut asm_dev, mut asm_live) = (BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
    let mut cfiles = Vec::new();
    for d in ["dev", "playtest"] {
        walk(&src.join(d), &["c", "h"], &mut cfiles);
    }
    for f in &cfiles {
        let t = std::fs::read_to_string(f).map_err(|e| format!("{}: {e}", f.display()))?;
        c.extend(c_defs(&t).into_iter().map(|n| format!("OCC_{n}")));
    }
    let mut afiles = Vec::new();
    walk(&src, &["asm", "inc"], &mut afiles);
    for f in &afiles {
        let rel = f.strip_prefix(root).unwrap_or(f).to_string_lossy().replace('\\', "/");
        if rel.starts_with("src/gen/") {
            continue;
        }
        let whole = rel.starts_with("src/dev/") || rel.starts_with("src/playtest/");
        let t = std::fs::read_to_string(f).map_err(|e| format!("{}: {e}", f.display()))?;
        asm_labels(&t, whole, &mut asm_dev, &mut asm_live);
    }
    let asm: BTreeSet<String> = asm_dev.difference(&asm_live).cloned().collect();
    let c_n = c.len();
    // a C name an assembly label of a live region also spells (`OCC_x` equates are generated, never written) stays out
    let mut all = c;
    all.extend(asm.iter().cloned());
    Ok((all, c_n, asm.len()))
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
}

/// The check: (passed, report lines).
#[must_use]
pub fn check(i: &Input) -> (bool, Vec<String>) {
    let mut fail = Vec::new();
    let read = |p: &Path| std::fs::read(p).map_err(|e| format!("reldev: FAIL {}: {e}", p.display()));
    let text = |p: &Path| read(p).map(|b| String::from_utf8_lossy(&b).into_owned());
    let (dev, c_n, a_n) = match dev_symbols(i.root) {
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
    // the derived set must find itself in the dev flavours' maps, or the scanners read nothing
    let mut seen = BTreeSet::new();
    for m in i.dev_maps {
        match text(m) {
            Ok(t) => seen.extend(dev.intersection(&map_names(&t)).cloned()),
            Err(e) => return (false, vec![e]),
        }
    }
    if !i.dev_maps.is_empty() && (c_n == 0 || a_n == 0 || seen.is_empty()) {
        fail.push(format!(
            "derived dev set is not found in the dev maps ({c_n} C name(s), {a_n} asm label(s), {} seen): the source scan reads nothing",
            seen.len()
        ));
    }
    let leaked = leaks(&dev, &release);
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
            "reldev: release map holds none of {} dev symbol(s) ({c_n} C, {a_n} asm; {} seen in {} dev map(s)); {nrel} kernel import(s), stock {nstock}",
            dev.len(),
            seen.len(),
            i.dev_maps.len()
        );
        return (true, vec![l]);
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
        assert!(import_findings(&same, &stock, &BTreeMap::new()).is_empty());
        let extra = kernel_imports(&xbe(&[1, 2, 3, 99])).unwrap();
        let f = import_findings(&extra, &stock, &BTreeMap::new());
        assert_eq!(f.len(), 1, "{f:?}");
        assert!(f[0].contains("ordinal 99"));
        let al = allow("# c\n99\tneeded for x\n").unwrap();
        assert!(import_findings(&extra, &stock, &al).is_empty());
        let f = import_findings(&same, &stock, &al);
        assert!(f[0].contains("delete the row"), "{f:?}");
        assert!(allow("99\t\n").is_err() && allow("x\twhy\n").is_err() && allow("1\ta\n1\tb\n").is_err());
        assert!(kernel_imports(b"nope").is_err());
    }

    fn tree(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        t.put("src/dev/d.c", "int dev_var;\nvoid dev_fn(void) { }\n");
        t.put("src/asm/a.asm", "live_l:\n%ifdef TELEM\ndev_l:\n%endif\n");
        t.put("src/halo720.asm", "%include \"asm/a.asm\"\n");
        t
    }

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
        let (map, tm) = (t.0.join("rel.map"), vec![t.0.join("tel.map")]);
        let (x, s) = (t.0.join("rel.xbe"), t.0.join("stock.xbe"));
        check(&Input { root: &t.0, xbe: &x, stock: Some(&s), map: &map, dev_maps: &tm })
    }

    #[test]
    fn clean_release_passes() {
        let t = tree("reldev-ok");
        let (ok, out) = run(&t, &["live_l"], &["OCC_dev_var", "OCC_dev_fn", "dev_l"], &[1, 2, 3]);
        assert!(ok, "{out:?}");
        assert!(out[0].contains("none of 3 dev symbol(s)"), "{out:?}");
    }

    #[test]
    fn planted_dev_symbols_fail() {
        let t = tree("reldev-leak");
        for plant in ["OCC_dev_fn", "OCC_dev_var", "dev_l"] {
            let (ok, out) = run(&t, &["live_l", plant], &["OCC_dev_var", "OCC_dev_fn", "dev_l"], &[1, 2, 3]);
            assert!(!ok && out.iter().any(|l| l.contains(plant) && l.contains("release link map")), "{plant}: {out:?}");
        }
    }

    #[test]
    fn planted_kernel_import_fails_and_the_allowance_waives_it() {
        let t = tree("reldev-imp");
        let (ok, out) = run(&t, &["live_l"], &["OCC_dev_var", "OCC_dev_fn", "dev_l"], &[1, 2, 3, 77]);
        assert!(!ok && out.iter().any(|l| l.contains("ordinal 77")), "{out:?}");
        t.put(ALLOW, "77\tthe reason\n");
        assert!(run(&t, &["live_l"], &["OCC_dev_var", "OCC_dev_fn", "dev_l"], &[1, 2, 3, 77]).0);
    }

    #[test]
    fn a_scan_that_finds_nothing_in_the_dev_maps_fails() {
        let t = tree("reldev-blind");
        let (ok, out) = run(&t, &["live_l"], &["unrelated"], &[1, 2, 3]);
        assert!(!ok && out.iter().any(|l| l.contains("source scan reads nothing")), "{out:?}");
    }
}
