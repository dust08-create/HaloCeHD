//! Integration check `reuse` (#199, slice S7.5 of #135, check 5a of #56): a registered pure value is computed once,
//! by its filler, and everything else reads the result.
//!
//! The registry is `docs/modules/pure.tsv` (`name<TAB>kind<TAB>field<TAB>filler<TAB>why`, `#` lines and blank lines
//! ignored): kind `fn` is a pure function (`proj_view`) whose only caller may be the filler; kind `in` is a raw input
//! (a hex address such as `0x2FC6C0`, with or without the `u` suffix, any padding) that only the filler may spell, and
//! so is every `#define` whose body names one (an alias, followed to a fixpoint). `field` is where the filler stores
//! the result (`fc_w.pv`); its part before the first `.` is the context struct. `filler` is a function. A third kind,
//! `tick`, names the roots of the tick path (a function, or a file whose every function is a root; `field` and
//! `filler` are `-`): a function reachable from a root over the code map's call edges may not name a context struct.
//!
//! Keys (set baseline `tests/integ_reuse_baseline.txt`): `call <fn> <path>:<caller>` (a call edge of the code map
//! index, C or asm, into a registered `fn` from anything but its filler), `raw <token> <path>:<fn or ->` (a registered
//! raw input or an alias of it in C or a header outside its filler; `-` is file scope, allowed only in the filler's own
//! file, where the filler's `#define`s live), `tick <struct> <path>:<fn>` (a function reachable from a tick root that
//! names the context struct). Reading the struct never exempts a recompute: the `call` and `raw` keys do not look at it.
//! A malformed registry, an undefined filler or function, or a stale tick root FAILs outright (not baselinable).
//! Known misses are listed in docs/modules/gate.md.

use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::sync::OnceLock;

use codemap::index::{Index, Kind, blank};
use regex::Regex;

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "reuse";

const TABLE: &str = "docs/modules/pure.tsv";

/// An `in` row below this is an offset or a constant, not an address: it would match everywhere in asm.
const IN_FLOOR: u64 = 0x10000;

const HEADER: &str = "reuse (#199, check 5a of #56, docs/modules/pure.tsv): `call F path:fn` calls the registered pure function F outside its filler; `raw T path:fn` spells the registered raw input T (or a #define alias of it) outside its filler (`-` is file scope); `tick S path:fn` names the context struct S on a path reachable from a registered tick root.\n\
A baseline only shrinks: read the filler's field instead (the value is computed once), then delete the row.";

/// One row of pure.tsv.
struct Row {
    name: String,
    kind: String,
    field: String,
    filler: String,
}

impl Row {
    /// The context struct the filler fills (`fc_w` of `fc_w.pv`), None for `-`.
    fn container(&self) -> Option<&str> {
        (self.field != "-").then(|| self.field.split('.').next().unwrap_or(&self.field))
    }
}

fn token_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"\b(?:0[xX][0-9a-fA-F]+[uUlL]*|[A-Za-z_]\w*)\b").expect("token regex"))
}

fn define_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"^\s*#\s*define\s+([A-Za-z_]\w*)(.*)$").expect("define regex"))
}

/// `text` with the comments blanked and the string and character literals kept: C inline asm (`__asm__("movl 0x2FAD20,%%eax")`,
/// D-arch-129) spells a registered address inside a string, and the check must see it.
fn c_comments_masked(text: &str) -> String {
    static R: OnceLock<Regex> = OnceLock::new();
    let r = R.get_or_init(|| Regex::new(r#"(?s)"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|/\*.*?\*/|//[^\n]*"#).expect("c comment regex"));
    r.replace_all(text, |c: &regex::Captures| if c[0].starts_with('/') { blank(&c[0]) } else { c[0].to_owned() }).into_owned()
}

/// The value of a hex literal (`0x2FC6C0u`).
fn hex_val(tok: &str) -> Option<u64> {
    let t = tok.strip_prefix("0x").or_else(|| tok.strip_prefix("0X"))?;
    u64::from_str_radix(t.trim_end_matches(['u', 'U', 'l', 'L']), 16).ok()
}

/// The rows of pure.tsv; the errors of a malformed table.
fn table(root: &std::path::Path) -> Result<Vec<Row>, Vec<String>> {
    let text = match std::fs::read_to_string(root.join(TABLE)) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => String::new(),
        Err(e) => return Err(vec![format!("{TABLE}: {e}")]),
    };
    let (mut out, mut bad) = (Vec::<Row>::new(), Vec::new());
    for (i, line) in text.lines().enumerate() {
        if line.trim().is_empty() || line.starts_with('#') {
            continue;
        }
        let f: Vec<&str> = line.splitn(5, '\t').collect();
        let at = i + 1;
        if f.len() != 5 || f.iter().any(|x| x.trim().is_empty()) {
            bad.push(format!("{TABLE}:{at}: want `name<TAB>kind<TAB>field<TAB>filler<TAB>why`, all five set"));
            continue;
        }
        let row = Row { name: f[0].to_owned(), kind: f[1].to_owned(), field: f[2].to_owned(), filler: f[3].to_owned() };
        match row.kind.as_str() {
            "fn" | "in" if row.field == "-" || row.filler == "-" => bad.push(format!("{TABLE}:{at}: a `{}` row needs a field and a filler", row.kind)),
            "in" if hex_val(&row.name).is_none() => bad.push(format!("{TABLE}:{at}: an `in` row names a hex literal, not {}", row.name)),
            "in" if hex_val(&row.name).is_some_and(|v| v < IN_FLOOR) => {
                bad.push(format!("{TABLE}:{at}: an `in` row names an address; {} is below 0x10000, an offset or a constant that would match everywhere", row.name));
            }
            "fn" | "in" | "tick" => {}
            k => bad.push(format!("{TABLE}:{at}: kind {k} is not fn, in or tick")),
        }
        if out.iter().any(|r| r.name == row.name && r.kind == row.kind) {
            bad.push(format!("{TABLE}:{at}: duplicate {} row for {}", row.kind, row.name));
        }
        out.push(row);
    }
    if bad.is_empty() { Ok(out) } else { Err(bad) }
}

/// Function line ranges per file: (first line, last line, name).
type Spans<'a> = HashMap<&'a str, Vec<(usize, usize, &'a str)>>;

/// The function whose line range holds `line` of `file`.
fn owner<'a>(spans: &Spans<'a>, file: &str, line: usize) -> Option<&'a str> {
    spans.get(file)?.iter().find(|(a, b, _)| *a <= line && line <= *b).map(|(_, _, n)| *n)
}

/// The value of a token that is a registered raw input or an alias of one.
fn value_of(tok: &str, ins: &HashMap<u64, &Row>, alias: &HashMap<String, u64>) -> Option<u64> {
    hex_val(tok).filter(|v| ins.contains_key(v)).or_else(|| alias.get(tok).copied())
}

/// The raw-input findings: every spelling of a registered token or of an alias outside the filler.
fn raw_sites(ix: &Index, funcs: &[&codemap::index::Sym], rows: &[Row], out: &mut BTreeMap<String, String>) {
    let ins: HashMap<u64, &Row> = rows.iter().filter(|r| r.kind == "in").filter_map(|r| Some((hex_val(&r.name)?, r))).collect();
    if ins.is_empty() {
        return;
    }
    let mut spans: Spans = HashMap::new();
    for s in funcs {
        spans.entry(s.file.as_str()).or_default().push((s.line, s.end, s.name.as_str()));
    }
    let text: Vec<(&str, Vec<String>)> = ix
        .files
        .iter()
        .filter(|(p, _)| p.ends_with(".c") || p.ends_with(".h"))
        .map(|(p, f)| (p.as_str(), c_comments_masked(&f.text).lines().map(str::to_owned).collect()))
        .collect();
    // aliases: a macro whose body names a registered token or an alias, to a fixpoint
    let mut alias: HashMap<String, u64> = HashMap::new();
    let defs: Vec<(&str, &str)> =
        text.iter().flat_map(|(_, ls)| ls.iter()).filter_map(|l| define_re().captures(l)).filter_map(|c| Some((c.get(1)?.as_str(), c.get(2)?.as_str()))).collect();
    loop {
        let mut grew = false;
        for (name, body) in &defs {
            if alias.contains_key(*name) {
                continue;
            }
            if let Some(v) = token_re().find_iter(body).find_map(|m| value_of(m.as_str(), &ins, &alias)) {
                alias.insert((*name).to_owned(), v);
                grew = true;
            }
        }
        if !grew {
            break;
        }
    }
    for (file, lines) in &text {
        for (i, l) in lines.iter().enumerate() {
            for m in token_re().find_iter(l) {
                let Some(v) = value_of(m.as_str(), &ins, &alias) else { continue };
                let r = ins[&v];
                let who = owner(&spans, file, i + 1);
                let allowed = match who {
                    Some(f) => f == r.filler,
                    None => funcs.iter().any(|s| s.name == r.filler && s.file == *file),
                };
                if !allowed {
                    out.insert(
                        format!("raw {} {file}:{}", r.name, who.unwrap_or("-")),
                        format!("spells {} ({}) as {}; only {} may, the rest reads {}", r.name, r.field, m.as_str(), r.filler, r.field),
                    );
                }
            }
        }
    }
}

/// The tick-path findings: a function reachable from a tick root that names a context struct.
fn tick_reads(ix: &Index, rows: &[Row], out: &mut BTreeMap<String, String>) {
    let roots: Vec<(usize, &str)> = ix
        .symbols
        .iter()
        .enumerate()
        .filter(|(_, s)| s.kind != Kind::Py)
        .filter_map(|(i, s)| rows.iter().find(|r| r.kind == "tick" && (r.name == s.name || r.name == s.file)).map(|r| (i, r.name.as_str())))
        .collect();
    let mut adj: HashMap<usize, Vec<usize>> = HashMap::new();
    for (a, b) in &ix.calls {
        if let (Some(&ci), Some(&ti)) = (ix.by_key.get(a), ix.by_key.get(b)) {
            adj.entry(ci).or_default().push(ti);
        }
    }
    let mut from: HashMap<usize, &str> = HashMap::new();
    let mut queue: VecDeque<usize> = VecDeque::new();
    for (i, root) in &roots {
        if from.insert(*i, root).is_none() {
            queue.push_back(*i);
        }
    }
    while let Some(i) = queue.pop_front() {
        let root = from[&i];
        for &t in adj.get(&i).map_or(&[][..], Vec::as_slice) {
            if let std::collections::hash_map::Entry::Vacant(e) = from.entry(t) {
                e.insert(root);
                queue.push_back(t);
            }
        }
    }
    let structs: Vec<(&str, Regex)> =
        rows.iter().filter_map(Row::container).collect::<BTreeSet<_>>().into_iter().map(|st| (st, Regex::new(&format!(r"\b{}\b", regex::escape(st))).expect("struct regex"))).collect();
    let fillers: BTreeSet<&str> = rows.iter().filter(|r| r.kind != "tick").map(|r| r.filler.as_str()).collect();
    for (&i, root) in &from {
        let s = &ix.symbols[i];
        if s.kind != Kind::Func || fillers.contains(s.name.as_str()) {
            continue;
        }
        for (st, re) in &structs {
            if re.is_match(&s.body) {
                out.insert(
                    format!("tick {st} {}:{}", s.file, s.name),
                    format!("{} names {st} and is reachable from the tick root {root}; the context is filled per render window, not per tick", s.name),
                );
            }
        }
    }
}

/// All findings (key to reason) and the registry errors.
fn findings(ix: &Index, rows: &[Row]) -> (BTreeMap<String, String>, Vec<String>) {
    let mut out = BTreeMap::new();
    let mut bad = Vec::new();
    let funcs: Vec<_> = ix.symbols.iter().filter(|s| s.kind == Kind::Func).collect();
    let defined = |n: &str| funcs.iter().any(|s| s.name == n);
    for r in rows {
        if r.kind != "tick" && !defined(&r.filler) {
            bad.push(format!("{TABLE}: {}: filler {} is not a C function of the tree", r.name, r.filler));
        }
        if r.kind == "fn" && !defined(&r.name) {
            bad.push(format!("{TABLE}: {} is not a C function of the tree", r.name));
        }
        if r.kind == "tick" && !ix.symbols.iter().any(|s| s.kind != Kind::Py && (s.name == r.name || s.file == r.name)) {
            bad.push(format!("{TABLE}: tick root {} is neither a function nor a file of the tree", r.name));
        }
    }
    if !bad.is_empty() {
        return (out, bad);
    }
    // `fn` rows: a call edge into the function from anything but the filler
    for (a, b) in &ix.calls {
        let (Some(&ci), Some(&ti)) = (ix.by_key.get(a), ix.by_key.get(b)) else { continue };
        let (c, t) = (&ix.symbols[ci], &ix.symbols[ti]);
        if c.kind == Kind::Py {
            continue;
        }
        for r in rows.iter().filter(|r| r.kind == "fn" && r.name == t.name && c.name != r.filler) {
            out.insert(
                format!("call {} {}:{}", r.name, c.file, c.name),
                format!("{} calls {}, whose value {} the filler {} computes once", c.name, r.name, r.field, r.filler),
            );
        }
    }
    raw_sites(ix, &funcs, rows, &mut out);
    tick_reads(ix, rows, &mut out);
    (out, bad)
}

/// The asm half's name (its baseline file and its row): `reuse_asm` (#448).
pub const NAME_ASM: &str = "reuse_asm";

const HEADER_ASM: &str = "reuse_asm (#448, D-arch-129, docs/modules/pure.tsv): `raw T path:label` spells the registered raw input T, or an equ / %define alias of it, in assembly, in any spelling (hex, 0h, $, h suffix, decimal); `-` is a directive or a macro body. The filler is C, so every asm site is a finding.\n\
A baseline only shrinks: take the value from C through the hook's C entry, or move the code to C (D-arch-129), then delete the row. A new key is fixed, not baselined.";

/// The assembler entry whose `%include` closure must be scanned whole.
const ENTRY: &str = "src/halo720.asm";

/// An assembler word: an identifier or a number in any spelling (`0x2FAD20`, `2FAD20h`, `$2FAD20`, `g_x`).
fn asm_word_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"[A-Za-z0-9_$@.?#~]+").expect("asm word regex"))
}

/// `NAME` of an assembler definition: `%define`, `%xdefine`, `%assign` (and the `i` forms) or `NAME equ`; (name, body).
fn asm_def_re() -> &'static [Regex; 2] {
    static R: OnceLock<[Regex; 2]> = OnceLock::new();
    R.get_or_init(|| {
        [
            Regex::new(r"(?i)^\s*%(?:i?x?define|i?assign)\s+([A-Za-z_.$?@][\w.$@#~?]*)(.*)$").expect("asm define regex"),
            Regex::new(r"(?i)^\s*([A-Za-z_.$?@][\w.$@#~?]*)\s*:?\s+equ\s+(.*)$").expect("asm equ regex"),
        ]
    })
}

fn asm_macro_re() -> &'static [Regex; 2] {
    static R: OnceLock<[Regex; 2]> = OnceLock::new();
    R.get_or_init(|| [Regex::new(r"(?i)^\s*%i?r?macro\b").expect("macro regex"), Regex::new(r"(?i)^\s*%endmacro\b").expect("endmacro regex")])
}

fn asm_include_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r#"(?mi)^[ \t]*%[ \t]*include[ \t]+(?:"([^"\n]+)"|'([^'\n]+)')"#).expect("include regex"))
}

/// The value of an assembler number in any spelling nasm takes (`0x`, `0h` prefix, `$`+digit, digit-led `..h`, decimal;
/// underscores allowed); None for an identifier, an octal or a binary literal.
fn asm_val(tok: &str) -> Option<u64> {
    let t: String = tok.chars().filter(|&c| c != '_').collect();
    let hex = |s: &str| if !s.is_empty() && s.bytes().all(|c| c.is_ascii_hexdigit()) { u64::from_str_radix(s, 16).ok() } else { None };
    let first = *t.as_bytes().first()?;
    if let Some(r) = t.strip_prefix("0x").or_else(|| t.strip_prefix("0X")) {
        return hex(r);
    }
    if let Some(r) = t.strip_prefix('$') {
        return if r.as_bytes().first()?.is_ascii_digit() { hex(r) } else { None };
    }
    if !first.is_ascii_digit() {
        return None;
    }
    if let Some(v) = t.strip_prefix("0h").or_else(|| t.strip_prefix("0H")).and_then(hex) {
        return Some(v);
    }
    if let Some(r) = t.strip_suffix(['h', 'H']) {
        return hex(r);
    }
    if t.bytes().all(|c| c.is_ascii_digit()) { t.parse().ok() } else { None }
}

/// An assembler file with `;` comments and one-line `"..."`, `'...'` and backquote literals blanked (newlines kept).
fn asm_masked(text: &str) -> String {
    static R: OnceLock<Regex> = OnceLock::new();
    let r = R.get_or_init(|| Regex::new(r#";[^\n]*|"[^"\n]*"|'[^'\n]*'|`[^`\n]*`"#).expect("asm mask regex"));
    r.replace_all(text, |c: &regex::Captures| blank(&c[0])).into_owned()
}

/// The logical lines of an assembler file (first physical line, text): masked, a `\` at the end of a line joins the next.
fn asm_logical(text: &str) -> Vec<(usize, String)> {
    let m = asm_masked(text);
    let mut out = Vec::new();
    let mut cur: Option<(usize, String)> = None;
    for (i, l) in m.lines().enumerate() {
        let t = l.trim_end();
        let (cont, body) = t.strip_suffix('\\').map_or((false, t), |b| (true, b));
        match cur.as_mut() {
            Some((_, s)) => {
                s.push(' ');
                s.push_str(body);
            }
            None => cur = Some((i + 1, body.to_owned())),
        }
        if !cont {
            out.extend(cur.take());
        }
    }
    out.extend(cur);
    out
}

/// The files `%include` reaches from the entry (every branch of every `%ifdef`) that the index does not hold; `gen/` is
/// generated and skipped. The reached files are added to `reached`.
fn asm_closure(ix: &Index, reached: &mut BTreeSet<String>) -> Vec<String> {
    let mut bad = Vec::new();
    if !ix.files.contains_key(ENTRY) {
        bad.push(format!("{ENTRY} is not in the code map index: the assembler entry must be scanned"));
        return bad;
    }
    let mut queue = VecDeque::from([ENTRY.to_owned()]);
    reached.insert(ENTRY.to_owned());
    while let Some(file) = queue.pop_front() {
        let Some(rec) = ix.files.get(&file) else { continue };
        for c in asm_include_re().captures_iter(&rec.text) {
            let t = c.get(1).or_else(|| c.get(2)).map_or("", |m| m.as_str());
            if t.split('/').any(|p| p == "gen") {
                continue;
            }
            let near = format!("{}/{t}", file.rsplit_once('/').map_or("", |(d, _)| d));
            match [format!("src/{t}"), near].into_iter().find(|p| ix.files.contains_key(p)) {
                Some(p) => {
                    if reached.insert(p.clone()) {
                        queue.push_back(p);
                    }
                }
                None => bad.push(format!("{file}: %include \"{t}\" is not in the code map index, so the addresses in it go unscanned (index it or drop the include)")),
            }
        }
    }
    bad
}

/// The asm findings: every spelling of a registered raw input, or of an alias of one, in assembly. Returns the errors
/// that FAIL outright (a file the build includes that nobody scans).
fn asm_sites(ix: &Index, rows: &[Row], out: &mut BTreeMap<String, String>) -> Vec<String> {
    let mut reached = BTreeSet::new();
    let bad = asm_closure(ix, &mut reached);
    if !bad.is_empty() {
        return bad;
    }
    let ins: HashMap<u64, &Row> = rows.iter().filter(|r| r.kind == "in").filter_map(|r| Some((hex_val(&r.name)?, r))).collect();
    if ins.is_empty() {
        return bad;
    }
    let files: Vec<(&str, Vec<(usize, String)>)> = ix
        .files
        .iter()
        .filter(|(p, _)| p.ends_with(".asm") || reached.contains(*p))
        .map(|(p, f)| (p.as_str(), asm_logical(&f.text)))
        .collect();
    let val = |tok: &str, alias: &HashMap<String, u64>| asm_val(tok).filter(|v| ins.contains_key(v)).or_else(|| alias.get(tok).copied());
    let def_of = |l: &str| asm_def_re().iter().find_map(|re| re.captures(l)).and_then(|c| Some((c.get(1)?.as_str().to_owned(), c.get(2)?.as_str().to_owned())));
    let defs: Vec<(String, String)> = files.iter().flat_map(|(_, ls)| ls.iter()).filter_map(|(_, l)| def_of(l)).collect();
    let mut alias: HashMap<String, u64> = HashMap::new();
    loop {
        let mut grew = false;
        for (name, body) in &defs {
            if !alias.contains_key(name) {
                if let Some(v) = asm_word_re().find_iter(body).find_map(|m| val(m.as_str(), &alias)) {
                    alias.insert(name.clone(), v);
                    grew = true;
                }
            }
        }
        if !grew {
            break;
        }
    }
    let mut spans: Spans = HashMap::new();
    for s in ix.symbols.iter().filter(|s| s.kind == Kind::Label) {
        spans.entry(s.file.as_str()).or_default().push((s.line, s.end, s.name.as_str()));
    }
    let mut datas: HashMap<&str, Vec<(usize, &str)>> = HashMap::new();
    for g in ix.globals.iter().filter(|g| g.kind == "asm data") {
        datas.entry(g.file.as_str()).or_default().push((g.line, g.name.as_str()));
    }
    for (file, lines) in &files {
        let mut in_macro = false;
        for (at, l) in lines {
            let directive = in_macro || l.trim_start().starts_with('%') || asm_def_re()[1].is_match(l);
            if asm_macro_re()[0].is_match(l) {
                in_macro = true;
            } else if asm_macro_re()[1].is_match(l) {
                in_macro = false;
            }
            for m in asm_word_re().find_iter(l) {
                let Some(v) = val(m.as_str(), &alias) else { continue };
                let r = ins[&v];
                let who = if directive {
                    "-"
                } else {
                    owner(&spans, file, *at)
                        .or_else(|| datas.get(file).and_then(|d| d.iter().filter(|(ln, _)| ln <= at).max_by_key(|(ln, _)| *ln).map(|(_, n)| *n)))
                        .unwrap_or("-")
                };
                out.entry(format!("raw {} {file}:{who}", r.name)).or_insert_with(|| {
                    format!("spells {} ({}) as {} in assembly; the filler {} is C: take the value from {} through the hook's C entry, or move the code to C", r.name, r.field, m.as_str(), r.filler, r.field)
                });
            }
        }
    }
    bad
}

/// Judges the assembly's spellings of registered raw inputs against the baseline.
#[must_use]
pub fn run_asm(ctx: &Ctx) -> Outcome {
    let rows = match table(ctx.root()) {
        Ok(r) => r,
        Err(e) => return Outcome::Fail(e),
    };
    if rows.is_empty() {
        return Outcome::Skip("reuse_asm check: docs/modules/pure.tsv has no rows");
    }
    let ix = match ctx.index() {
        Ok(ix) => ix,
        Err(e) => return Outcome::Fail(vec![format!("code map index: {e}")]),
    };
    let mut cur = BTreeMap::new();
    let bad = asm_sites(ix, &rows, &mut cur);
    if !bad.is_empty() {
        return Outcome::Fail(bad);
    }
    ctx.judge_set(NAME_ASM, HEADER_ASM, &cur)
}

/// Judges the reuse of registered pure values against the baseline.
#[must_use]
pub fn run(ctx: &Ctx) -> Outcome {
    let rows = match table(ctx.root()) {
        Ok(r) => r,
        Err(e) => return Outcome::Fail(e),
    };
    if rows.is_empty() {
        return Outcome::Skip("reuse check: docs/modules/pure.tsv has no rows");
    }
    let ix = match ctx.index() {
        Ok(ix) => ix,
        Err(e) => return Outcome::Fail(vec![format!("code map index: {e}")]),
    };
    let (cur, bad) = findings(ix, &rows);
    if !bad.is_empty() {
        return Outcome::Fail(bad);
    }
    ctx.judge_set(NAME, HEADER, &cur)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;
    use std::process::{Command, Stdio};

    const PURE: &str = "# registry\n\
proj_view\tfn\tfc_w.pv\tfc_window\tprojection once per window\n\
fc_half_tan\tfn\tfc_w.htan\tfc_window\thalf tangent once per window\n\
0x2FC6C0\tin\tfc_w.mirror\tfc_window\twindow words\n\
0x2FAD20\tin\tfc_w.split\tfc_window\tplayer count\n\
src/tick.c\ttick\t-\t-\ttick work\n";
    const PROJ: &str = "int proj_view(int *pv) { return pv != 0; }\n";
    const FCTX: &str = "#include \"hal/proj.c\"\n#include \"hal/fctx.h\"\n#define FC_WIN_WORDS 0x2FC6C0u\n#define FC_PLAYERS  0x2FAD20u\nstruct fc_win fc_w;\n\
static float fc_half_tan(void) { return 1.0f; }\n\
void fc_window(void)\n{\n    unsigned w = *(volatile unsigned *)FC_WIN_WORDS;\n    fc_w.htan = (int)fc_half_tan();\n    fc_w.ok = proj_view(&fc_w.pv) + (int)w;\n}\n";
    const FCTX_H: &str = "struct fc_win { int pv; int ok; int htan; };\nextern struct fc_win fc_w;\n";
    /// A render consumer that only reads the context.
    const FEAT: &str = "#include \"hal/fctx.h\"\nint shadow_ok(void) { return fc_w.ok; }\n";
    const TICK: &str = "int tk_step(void) { return 1; }\n";

    fn git(t: &Tmp, args: &[&str]) {
        let st = Command::new("git")
            .arg("-C")
            .arg(&t.0)
            .args(["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"])
            .args(args)
            .stdin(Stdio::null())
            .status()
            .expect("git");
        assert!(st.success(), "git {args:?}");
    }

    /// A repository shaped like main (a filler, a consumer reading the context, a raw site in `src/old.c`), baseline written and committed.
    fn repo(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put(TABLE, PURE);
        t.put("src/hal/proj.c", PROJ);
        t.put("src/hal/fctx.h", FCTX_H);
        t.put("src/fctx.c", FCTX);
        t.put("src/features/shadows.c", FEAT);
        t.put("src/tick.c", TICK);
        t.put("src/old.c", "unsigned old_read(void) { return *(volatile unsigned *)0x2fc6c0; }\n");
        t.put("tests/.keep", "");
        let Outcome::Pass(_) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        t
    }

    fn judge(t: &Tmp) -> Outcome {
        run(&Ctx::new(&t.0, "HEAD", false))
    }

    fn fails(t: &Tmp) -> Vec<String> {
        let Outcome::Fail(f) = judge(t) else { panic!("must FAIL: {:?}", judge(t)) };
        f
    }

    #[test]
    fn main_like_tree_passes_against_its_baseline() {
        let t = repo("reuse-main");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
        let b = std::fs::read_to_string(t.0.join("tests/integ_reuse_baseline.txt")).unwrap();
        let rows: Vec<&str> = b.lines().filter(|l| !l.starts_with('#')).collect();
        assert_eq!(rows.len(), 1, "only the raw site of old.c: the filler, its consumer and the tick file are clean: {b}");
        assert!(rows[0].starts_with("raw 0x2FC6C0 src/old.c:old_read\t"), "{b}");
    }

    #[test]
    fn proj_view_call_outside_the_filler_fails() {
        let t = repo("reuse-call");
        t.put("src/features/shadows.c", &format!("#include \"hal/proj.c\"\n{FEAT}int again(void) {{ int pv; return proj_view(&pv); }}\n"));
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("new key call proj_view src/features/shadows.c:again")), "{f:?}");
    }

    #[test]
    fn reading_the_context_passes_and_never_exempts_a_recompute() {
        let t = repo("reuse-read");
        t.put("src/features/shadows.c", &format!("{FEAT}int two(void) {{ return fc_w.ok + fc_w.htan; }}\n"));
        assert!(matches!(judge(&t), Outcome::Pass(_)), "an fc_w read passes: {:?}", judge(&t));
        t.put("src/features/shadows.c", &format!("#include \"hal/proj.c\"\n{FEAT}int both(void) {{ int pv; return fc_w.ok + proj_view(&pv); }}\n"));
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("call proj_view src/features/shadows.c:both")), "reading fc_w must not excuse the call: {f:?}");
    }

    #[test]
    fn tick_path_read_fails_directly_and_through_a_helper() {
        let t = repo("reuse-tick");
        t.put("src/tick.c", "#include \"hal/fctx.h\"\nint tk_step(void) { return fc_w.ok; }\n");
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("new key tick fc_w src/tick.c:tk_step")), "{f:?}");
        // a render helper nothing on the tick calls stays free; a tick root calling it makes it a tick read
        t.put("src/tick.c", "#include \"features/shadows.c\"\nint tk_step(void) { return render_help(); }\n");
        t.put("src/features/shadows.c", &format!("{FEAT}int render_help(void) {{ return fc_w.htan; }}\n"));
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("new key tick fc_w src/features/shadows.c:render_help")), "{f:?}");
        assert!(!f.iter().any(|l| l.contains("new key tick fc_w src/features/shadows.c:shadow_ok")),"unreached shadow_ok stays free: {f:?}");
    }

    #[test]
    fn raw_token_and_its_alias_outside_the_filler_fail() {
        let t = repo("reuse-raw");
        t.put("src/gpu_rs.c", "unsigned rs(void) { return *(volatile unsigned short *)0X002FC6C0; }\n");
        assert!(fails(&t).iter().any(|l| l.contains("new key raw 0x2FC6C0 src/gpu_rs.c:rs")));
        t.put("src/gpu_rs.c", "#define MY_WIN 0x2FC6C0\n#define MY_WIN2 (MY_WIN)\nunsigned rs(void) { return *(volatile unsigned short *)MY_WIN2; }\n");
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FC6C0 src/gpu_rs.c:rs")), "alias use: {f:?}");
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FC6C0 src/gpu_rs.c:-")), "alias define at file scope: {f:?}");
        // the filler's own aliases in its own file are free; another function of that file is not the filler
        t.put("src/gpu_rs.c", "");
        t.put("src/fctx.c", &format!("{FCTX}unsigned other(void) {{ return FC_PLAYERS; }}\n"));
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FAD20 src/fctx.c:other")), "{f:?}");
        assert!(!f.iter().any(|l| l.contains("src/fctx.c:fc_window")), "the filler itself stays free: {f:?}");
    }

    #[test]
    fn baselined_row_goes_stale_when_the_site_is_fixed() {
        let t = repo("reuse-stale");
        t.put("src/old.c", "unsigned old_read(void) { return 0; }\n");
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("stale key raw 0x2FC6C0 src/old.c:old_read")), "{f:?}");
    }

    #[test]
    fn bad_registry_fails_outright() {
        let t = repo("reuse-bad");
        for (table, want) in [
            ("proj_view\tfn\tfc_w.pv\tnosuch\twhy\n", "filler nosuch"),
            ("nosuch_fn\tfn\tfc_w.pv\tfc_window\twhy\n", "nosuch_fn is not a C function"),
            ("src/none.c\ttick\t-\t-\twhy\n", "tick root src/none.c"),
            ("proj_view\tbad\tf\tfc_window\twhy\n", "kind bad"),
            ("proj_view\tfn\tf\tfc_window\n", "all five set"),
            ("foo\tin\tf\tfc_window\twhy\n", "hex literal"),
            ("proj_view\tfn\tf\tfc_window\ta\nproj_view\tfn\tf\tfc_window\tb\n", "duplicate"),
        ] {
            t.put(TABLE, table);
            let f = fails(&t);
            assert!(f.iter().any(|l| l.contains(want)), "{table:?}: {f:?}");
        }
    }

    /// A repository shaped like main for the asm half: the entry includes `asm/a.asm`, whose text is `a`, baseline written and committed.
    fn asm_repo(tag: &str, a: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put(TABLE, PURE);
        t.put("src/halo720.asm", "BITS 32\n%include \"gen/occ_syms.inc\"\n%include \"asm/a.asm\"\n");
        t.put("src/asm/a.asm", a);
        t.put("tests/.keep", "");
        let Outcome::Pass(_) = run_asm(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        t
    }

    fn asm_fails(t: &Tmp) -> Vec<String> {
        let o = run_asm(&Ctx::new(&t.0, "HEAD", false));
        let Outcome::Fail(f) = o else { panic!("must FAIL: {o:?}") };
        f
    }

    fn asm_passes(t: &Tmp) {
        let o = run_asm(&Ctx::new(&t.0, "HEAD", false));
        assert!(matches!(o, Outcome::Pass(_)), "{o:?}");
    }

    #[test]
    fn planted_asm_push_fails() {
        let t = asm_repo("reuse-asm-push", "hook:\n    ret\n");
        asm_passes(&t);
        t.put("src/asm/a.asm", "%macro GETP 0\n    push 0x2FAD20\n%endmacro\nhook:\n    ret\n");
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FAD20 src/asm/a.asm:-")), "a macro body is `-`: {f:?}");
        t.put("src/asm/a.asm", "hook:\n    push 0x2FAD20\n    ret\n");
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FAD20 src/asm/a.asm:hook")), "{f:?}");
    }

    #[test]
    fn every_asm_spelling_fails() {
        let t = asm_repo("reuse-asm-spell", "hook:\n    ret\n");
        for (line, row) in [
            ("mov eax,[0x2FAD20]", "0x2FAD20"),
            ("cmp word [0x2FC6C0+2],0", "0x2FC6C0"),
            ("mov ax,[ebx+0x2FC6C0]", "0x2FC6C0"),
            ("dd 1,0x2FAD20", "0x2FAD20"),
            ("dw 2,0X2fad20", "0x2FAD20"),
            ("push 2FAD20h", "0x2FAD20"),
            ("push 0h2FAD20", "0x2FAD20"),
            ("push $2FAD20", "0x2FAD20"),
            ("push 0x2F_AD20", "0x2FAD20"),
            ("push 0x002FAD20", "0x2FAD20"),
            ("push 3124512", "0x2FAD20"),
        ] {
            t.put("src/asm/a.asm", &format!("hook:\n    {line}\n    ret\n"));
            let f = asm_fails(&t);
            assert!(f.iter().any(|l| l.contains(&format!("new key raw {row} src/asm/a.asm:hook"))), "{line}: {f:?}");
        }
    }

    #[test]
    fn asm_alias_macro_and_continuation_fail() {
        let t = asm_repo("reuse-asm-alias", "hook:\n    ret\n");
        t.put("src/asm/a.asm", "PL equ 0x2FAD20\nPL2 equ (PL)\n%macro GETP 0\n    mov eax,[PL2]\n%endmacro\nhook:\n    mov eax,[PL]\n    ret\n");
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FAD20 src/asm/a.asm:-")), "equ values and macro bodies: {f:?}");
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FAD20 src/asm/a.asm:hook")), "an alias use is a site: {f:?}");
        // an alias defined in another included file, used here; %define family
        t.put("src/halo720.asm", "BITS 32\n%include \"asm/b.asm\"\n%include \"asm/a.asm\"\n");
        t.put("src/asm/b.asm", "%xdefine WINW 0x2FC6C0\n");
        t.put("src/asm/a.asm", "hook:\n    mov ax,[WINW]\n    ret\n");
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FC6C0 src/asm/a.asm:hook")), "{f:?}");
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FC6C0 src/asm/b.asm:-")), "{f:?}");
        // a value on the continuation line belongs to the first line's label
        t.put("src/asm/b.asm", "");
        t.put("src/asm/a.asm", "hook:\n    push \\\n        0x2FAD20\n    ret\n");
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FAD20 src/asm/a.asm:hook")), "{f:?}");
    }

    #[test]
    fn asm_comments_strings_offsets_pass() {
        let t = asm_repo("reuse-asm-pass", "hook:\n    ret\n");
        t.put(
            "src/asm/a.asm",
            "; push 0x2FAD20 in a comment, it's fine\n\
hook:\n    mov eax,[eax+0x24]   ; [0x2FAD20] again\n    push 0x2FC6C4\n    push 0x2FAD2\n    push 0x2FAD200\n    push x2FAD20h\n    push 0x24\n    push 36\n\
msg: db \"0x2FAD20\", 0\n    db '2FAD20h', `0x2FAD20`\ng_0x2FAD20: dd 0\n    ret\n",
        );
        asm_passes(&t);
    }

    #[test]
    fn unscanned_include_fails_outright() {
        let t = asm_repo("reuse-asm-inc", "hook:\n    ret\n");
        t.put("src/halo720.asm", "BITS 32\n%include \"gen/occ_syms.inc\"\n%include \"asm/a.asm\"\n%ifdef X\n%include \"asm/missing.asm\"\n%endif\n");
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("missing.asm") && !l.contains("new key")), "{f:?}");
        std::fs::remove_file(t.0.join("src/halo720.asm")).unwrap();
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("src/halo720.asm is not in the code map index")), "{f:?}");
    }

    #[test]
    fn low_in_row_is_malformed() {
        let t = asm_repo("reuse-asm-low", "hook:\n    ret\n");
        t.put(TABLE, &format!("{PURE}0x24\tin\tfc_w.x\tfc_window\toffset\n"));
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("below 0x10000")), "{f:?}");
        let r = repo("reuse-c-low");
        r.put(TABLE, &format!("{PURE}0x24\tin\tfc_w.x\tfc_window\toffset\n"));
        assert!(fails(&r).iter().any(|l| l.contains("below 0x10000")));
    }

    #[test]
    fn c_inline_asm_string_fails() {
        let t = repo("reuse-c-asm");
        t.put("src/gpu_x.c", "/* 0x2FAD20 */\nvoid f(void) { /* 0x2FAD20 */ }  // 0x2FAD20\n");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "comments stay free: {:?}", judge(&t));
        t.put("src/gpu_x.c", "void f(void) { __asm__(\"movl 0x2FAD20,%%eax\"); }\n");
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("new key raw 0x2FAD20 src/gpu_x.c:f")), "{f:?}");
    }

    #[test]
    fn asm_row_goes_stale() {
        let t = asm_repo("reuse-asm-stale", "hook:\n    push 0x2FAD20\n    ret\n");
        asm_passes(&t);
        t.put("src/asm/a.asm", "hook:\n    push 0\n    ret\n");
        let f = asm_fails(&t);
        assert!(f.iter().any(|l| l.contains("stale key raw 0x2FAD20 src/asm/a.asm:hook")), "{f:?}");
    }

    #[test]
    fn main_like_asm_tree_passes_against_its_baseline() {
        let t = asm_repo("reuse-asm-main", "hook:\n    push 0x2FAD20\n    ret\ntbl: dd 1,0x2FC6C0\n    dd 0\n");
        asm_passes(&t);
        let b = std::fs::read_to_string(t.0.join("tests/integ_reuse_asm_baseline.txt")).unwrap();
        let rows: Vec<&str> = b.lines().filter(|l| !l.starts_with('#')).collect();
        assert_eq!(rows.len(), 2, "{b}");
        assert!(rows[0].starts_with("raw 0x2FAD20 src/asm/a.asm:hook\t"), "{b}");
        assert!(rows[1].starts_with("raw 0x2FC6C0 src/asm/a.asm:tbl\t"), "{b}");
        // a second site under a new label is a new key
        t.put("src/asm/a.asm", "hook:\n    push 0x2FAD20\n    ret\nother:\n    push 0x2FAD20\n    ret\ntbl: dd 1,0x2FC6C0\n");
        assert!(asm_fails(&t).iter().any(|l| l.contains("new key raw 0x2FAD20 src/asm/a.asm:other")));
    }
}
