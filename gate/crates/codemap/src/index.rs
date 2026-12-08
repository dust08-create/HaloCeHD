//! The source index (tools/ctx/codemap.py `build_index`): files, C functions, asm labels, Python definitions, named
//! storage, call edges, lexical reads / writes, resources, design sections, frame phases and patch hooks.
//!
//! Text positions are byte offsets. Where Python blanks a character with one space, this blanks it with one space per
//! UTF-8 byte, so `text` and its masked copies stay aligned byte for byte.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fmt::Write as _;
use std::path::{Path, PathBuf};

use regex::Regex;

use crate::py;

macro_rules! re {
    ($p:expr) => {{
        static R: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| regex::Regex::new($p).expect("valid regex"));
        &*R
    }};
}
pub(crate) use re;

pub const KW: [&str; 11] = ["if", "for", "while", "switch", "return", "sizeof", "do", "else", "case", "_Static_assert", "__attribute__"];

#[must_use]
pub fn is_kw(s: &str) -> bool {
    KW.contains(&s)
}

#[must_use]
pub fn call_re() -> &'static Regex {
    re!(r"\b([A-Za-z_]\w*)\s*\(")
}

#[must_use]
pub fn alloc_re() -> &'static Regex {
    re!(r"(?i)^(?:MmAllocate\w*|ExAllocate\w*|\w*alloc\w*|\w*Create(?:Tex(?:ture)?|RenderTarget|DepthStencilSurface|ImageSurface)\w*)$")
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Func,
    Label,
    Py,
}

impl Kind {
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Kind::Func => "func",
            Kind::Label => "label",
            Kind::Py => "py",
        }
    }
}

#[derive(Debug, Clone)]
pub struct Sym {
    pub name: String,
    pub kind: Kind,
    pub file: String,
    pub line: usize,
    pub end: usize,
    pub signature: String,
    pub body: String,
    pub raw_body: Option<String>,
    pub body_line: Option<usize>,
    pub flavour: String,
    pub exported: bool,
    pub summary: String,
    pub calls: Vec<String>,
    pub reads: Vec<String>,
    pub writes: Vec<String>,
    pub addresses: Vec<String>,
    pub phases: Vec<String>,
    pub regions: Vec<String>,
    pub visible: usize,
    /// `builds/*.map` evidence (`file:line`), only with the maps included
    pub maps: Vec<String>,
}

impl Sym {
    #[must_use]
    pub fn loc(&self) -> String {
        format!("{}:{}", self.file, self.line)
    }
    #[must_use]
    pub fn key(&self) -> String {
        format!("{}:{}:{}", self.file, self.line, self.name)
    }
    #[must_use]
    pub fn body_line(&self) -> usize {
        self.body_line.unwrap_or(self.line)
    }
}

#[derive(Debug, Clone)]
pub struct Glob {
    pub name: String,
    pub file: String,
    pub line: usize,
    pub typ: String,
    pub dims: Vec<String>,
    pub flavour: String,
    pub is_static: bool,
    pub size: String,
    pub local: bool,
    pub kind: &'static str,
    pub scalar: Option<bool>,
    pub summary: String,
    pub visible: usize,
    /// `builds/*.map` evidence (`file:line`), only with the maps included
    pub maps: Vec<String>,
}

impl Glob {
    #[must_use]
    pub fn key(&self) -> String {
        format!("{}:{}:{}", self.file, self.line, self.name)
    }
}

#[derive(Debug, Clone)]
pub struct Res {
    pub name: String,
    pub file: String,
    pub line: usize,
    pub owner: String,
    pub kind: String,
    pub size: String,
    pub flavour: String,
    pub lifetime: String,
    pub readers: Vec<String>,
    pub writers: Vec<String>,
    pub summary: Option<String>,
    pub typ: Option<String>,
    pub transient: bool,
    pub sites: Vec<String>,
}

impl Res {
    #[must_use]
    pub fn loc(&self) -> String {
        format!("{}:{}", self.file, self.line)
    }
}

#[derive(Debug, Clone)]
pub struct FileRec {
    pub purpose: String,
    pub lines: usize,
    pub text: String,
    pub conditions: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct Place {
    pub number: i64,
    pub file: String,
    pub line: usize,
}

#[derive(Debug, Clone)]
pub struct Hook {
    pub name: String,
    pub site: String,
    pub file: String,
    pub line: usize,
    pub target: String,
}

#[derive(Debug, Clone)]
pub struct Doc {
    pub name: String,
    pub file: String,
    pub line: usize,
    pub text: String,
}

#[derive(Debug, Clone, Default)]
pub struct Index {
    pub root: PathBuf,
    pub files: BTreeMap<String, FileRec>,
    pub symbols: Vec<Sym>,
    pub globals: Vec<Glob>,
    pub resources: Vec<Res>,
    pub sites: Vec<Res>,
    pub calls: Vec<(String, String)>,
    pub hooks: Vec<Hook>,
    /// insertion order kept (Python dict); sorted by number where shown
    pub phases: Vec<(String, Place)>,
    pub regions: HashMap<String, Place>,
    pub docs: Vec<Doc>,
    pub by_name: HashMap<String, Vec<usize>>,
    pub global_names: HashMap<String, Vec<usize>>,
    /// symbol key -> symbol index (last wins, as a Python dict comprehension)
    pub by_key: HashMap<String, usize>,
    /// the include closure of each file, by id (Sym.visible / Glob.visible)
    pub visible: Vec<BTreeSet<String>>,
}

impl Index {
    #[must_use]
    pub fn phase(&self, name: &str) -> Option<&Place> {
        self.phases.iter().find(|(k, _)| k == name).map(|(_, v)| v)
    }
    #[must_use]
    pub fn sym_visible(&self, s: &Sym, file: &str) -> bool {
        self.visible.get(s.visible).is_some_and(|v| v.contains(file))
    }
}

/// Blank every character except newlines, one space per byte.
#[must_use]
pub fn blank(s: &str) -> String {
    let mut o = String::with_capacity(s.len());
    for c in s.chars() {
        if c == '\n' {
            o.push('\n');
        } else {
            o.extend(std::iter::repeat_n(' ', c.len_utf8()));
        }
    }
    o
}

/// `masked(text)`: comments and literals blanked, positions and newlines kept.
#[must_use]
pub fn masked(text: &str) -> String {
    let r = re!(r#"(?s)/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"#);
    r.replace_all(text, |c: &regex::Captures| blank(&c[0])).into_owned()
}

/// `masked` for an assembler file (#417): `;` comments and one-line quoted literals blanked. The C mask would read an apostrophe in
/// a comment as the start of a character literal and blank everything up to the next apostrophe, newlines included.
#[must_use]
pub fn masked_asm(text: &str) -> String {
    let r = re!(r#";[^\n]*|"[^"\n]*"|'[^'\n]*'"#);
    r.replace_all(text, |c: &regex::Captures| blank(&c[0])).into_owned()
}

/// `split_args(text)`: top-level comma split, each part stripped.
#[must_use]
pub fn split_args(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let (mut start, mut depth) = (0usize, 0i64);
    for (i, c) in text.char_indices() {
        match c {
            '(' | '[' | '{' => depth += 1,
            ')' | ']' | '}' => depth -= 1,
            ',' if depth == 0 => {
                out.push(py::strip(&text[start..i]).to_owned());
                start = i + 1;
            }
            _ => {}
        }
    }
    out.push(py::strip(&text[start..]).to_owned());
    out
}

/// Byte offset of the last character (Python's `len(text) - 1`), 0 for an empty text.
#[must_use]
pub fn last_idx(text: &str) -> usize {
    text.char_indices().next_back().map_or(0, |(i, _)| i)
}

/// `close_at(text, start, left, right)`: the offset of the bracket closing the one at `start`, else the last char.
#[must_use]
pub fn close_at(text: &str, start: usize, left: u8, right: u8) -> usize {
    let b = text.as_bytes();
    let mut depth = 0i64;
    for (i, &c) in b.iter().enumerate().skip(start) {
        if c == left {
            depth += 1;
        } else if c == right {
            depth -= 1;
            if depth == 0 {
                return i;
            }
        }
    }
    last_idx(text)
}

/// The byte just past the character at `i`.
#[must_use]
pub fn after_char(text: &str, i: usize) -> usize {
    i + text[i..].chars().next().map_or(0, char::len_utf8)
}

fn summary(lines: &[&str], line: usize) -> String {
    let line = i64::try_from(line).unwrap_or(0);
    let mut i = line - 2;
    let stop = (line - 5).max(-1);
    while i > stop {
        let Some(l) = usize::try_from(i).ok().and_then(|i| lines.get(i)) else { break };
        let s = py::strip(l);
        if s.starts_with("/*") || s.starts_with("//") || s.starts_with(';') || s.starts_with('*') {
            let s = py::strip_set(s, " ;/*-");
            if py::len(s) > 3 {
                return py::head(s, 160).to_owned();
            }
        } else if !s.is_empty() {
            break;
        }
        i -= 1;
    }
    String::new()
}

/// `conditions(lines)`: the branch expression active at each line, without evaluating.
#[must_use]
pub fn conditions(lines: &[&str]) -> Vec<String> {
    let dir = re!(r"^\s*[#%](ifdef|ifndef|if|elifdef|elifndef|elif|else|endif)\b\s*(.*)");
    let mut stack: Vec<(Vec<String>, String)> = Vec::new();
    let mut result = Vec::with_capacity(lines.len());
    for line in lines {
        let joined: Vec<String> = stack.iter().map(|x| format!("({})", x.1)).collect();
        result.push(if joined.is_empty() { "all".to_owned() } else { joined.join(" && ") });
        let Some(m) = dir.captures(line) else { continue };
        let mut op = m[1].to_owned();
        let mut expr = py::strip(cut_comment(&m[2])).to_owned();
        match op.as_str() {
            "ifdef" | "ifndef" | "if" => {
                let value = match op.as_str() {
                    "ifdef" => format!("defined({expr})"),
                    "ifndef" => format!("!defined({expr})"),
                    _ => expr,
                };
                stack.push((vec![value.clone()], value));
            }
            "elif" | "elifdef" | "elifndef" | "else" if !stack.is_empty() => {
                if op == "elifdef" || op == "elifndef" {
                    expr = format!("{}defined({expr})", if op == "elifndef" { "!" } else { "" });
                    op = "elif".into();
                }
                let top = stack.last_mut().expect("non-empty");
                let mut value = format!("!({})", top.0.join(" || "));
                if op == "elif" {
                    value = format!("{value} && ({expr})");
                    top.0.push(expr);
                }
                top.1 = value;
            }
            "endif" if !stack.is_empty() => {
                stack.pop();
            }
            _ => {}
        }
    }
    result
}

/// `re.split(r'//|/\*|;', s)[0]`.
#[must_use]
pub fn cut_comment(s: &str) -> &str {
    let mut end = s.len();
    for pat in ["//", "/*", ";"] {
        if let Some(p) = s.find(pat) {
            end = end.min(p);
        }
    }
    &s[..end]
}

fn line_starts(text: &str) -> Vec<usize> {
    let mut v = vec![0];
    v.extend(text.match_indices('\n').map(|(i, _)| i + 1));
    v
}

fn line_at(starts: &[usize], p: usize) -> usize {
    starts.partition_point(|&s| s <= p)
}

#[allow(clippy::too_many_arguments)]
fn sym(name: &str, kind: Kind, rel: &str, line: usize, end: usize, signature: String, body: String, flavour: &str) -> Sym {
    Sym {
        name: name.to_owned(),
        kind,
        file: rel.to_owned(),
        line,
        end,
        signature,
        body,
        raw_body: None,
        body_line: None,
        flavour: flavour.to_owned(),
        exported: true,
        summary: String::new(),
        calls: vec![],
        reads: vec![],
        writes: vec![],
        addresses: vec![],
        phases: vec![],
        regions: vec![],
        visible: 0,
        maps: vec![],
    }
}

fn cond_at(cond: &[String], line: usize) -> String {
    cond.get(line.wrapping_sub(1)).cloned().unwrap_or_else(|| "all".into())
}

struct CScan<'a> {
    rel: &'a str,
    clean: &'a str,
    starts: &'a [usize],
    cond: &'a [String],
    lines: &'a [&'a str],
    globals: Vec<Glob>,
}

impl CScan<'_> {
    fn declaration(&mut self, decl: &str, off: usize, end: usize, local: bool) {
        if decl.is_empty() || decl.starts_with("typedef") || decl.starts_with("extern") || decl.starts_with("_Static_assert") {
            return;
        }
        let decl = re!(r"(?s)\{.*\}").replace(decl, "");
        let decl = py::strip(&decl);
        if decl.is_empty() || re!(r"^(?:struct|enum|union)\s+\w+$").is_match(decl) {
            return;
        }
        let mut parts = split_args(decl);
        let first = re!(
            r"(?s)^(?P<type>(?:(?:static|const|volatile|unsigned|signed|long|short)\s+)*(?:struct\s+\w+|enum\s+\w+|\w+))\s+(?P<rest>.+)"
        );
        let Some(m) = first.captures(&parts[0]) else { return };
        let typ = m["type"].to_owned();
        let rest = m["rest"].to_owned();
        parts[0] = rest;
        let lhs_re = re!(r"^(?P<ptr>(?:[\s*]|const\s+)*)(?P<name>[A-Za-z_]\w*)\s*(?P<dims>(?:\[[^\]]*\]\s*)*)$");
        for part in &parts {
            let lhs = py::strip(part.split_once('=').map_or(part.as_str(), |(a, _)| a));
            let Some(m) = lhs_re.captures(lhs) else { continue };
            let name = &m["name"];
            let pos = self.clean.get(off..end.max(off)).and_then(|s| s.find(name)).map(|p| p + off);
            let line = line_at(self.starts, pos.unwrap_or(off));
            let dims: Vec<String> = re!(r"\[([^\]]*)\]").captures_iter(&m["dims"]).map(|c| c[1].to_owned()).collect();
            let mut size = dims.iter().map(|d| format!("({d})")).collect::<Vec<_>>().join(" * ");
            if !dims.is_empty() {
                let _ = write!(size, " * sizeof({}{})", typ.replace("static ", ""), py::strip(&m["ptr"]));
            }
            if !dims.is_empty() && dims.iter().any(String::is_empty) {
                size = format!("sizeof({name}) (inferred array bounds)");
            }
            self.globals.push(Glob {
                name: name.to_owned(),
                file: self.rel.to_owned(),
                line,
                typ: typ.clone(),
                kind: if dims.is_empty() { "global" } else { "array" },
                dims,
                flavour: cond_at(self.cond, line),
                is_static: py::split_ws(&typ).contains(&"static"),
                size,
                local,
                scalar: None,
                summary: summary(self.lines, line),
                visible: 0,
                maps: vec![],
            });
        }
    }
}

fn blank_range(s: &mut String, a: usize, b: usize) {
    let mid = blank(&s[a..b]);
    s.replace_range(a..b, &mid);
}

/// `c_scan(rel, text)`.
fn c_scan(rel: &str, text: &str) -> (Vec<Sym>, Vec<Glob>) {
    let mut clean = masked(text);
    let attrs: Vec<usize> = re!(r"\b__attribute__\s*\(").find_iter(&clean).map(|m| m.start()).collect();
    for &st in attrs.iter().rev() {
        let Some(opening) = clean[st..].find('(').map(|p| p + st) else { continue };
        let end = after_char(&clean, close_at(&clean, opening, b'(', b')'));
        blank_range(&mut clean, st, end);
    }
    let clean_lines = py::splitlines_keep(&clean, true);
    let mut syntax_lines: Vec<String> = Vec::with_capacity(clean_lines.len());
    let mut continuation = false;
    for line in &clean_lines {
        let directive = continuation || re!(r"^[ \t]*#").is_match(line);
        syntax_lines.push(if directive { blank_all(line) } else { (*line).to_owned() });
        continuation = directive && py::rstrip(line).ends_with('\\');
    }
    let syntax: String = syntax_lines.concat();
    let lines = py::splitlines(text);
    let cond = conditions(&lines);
    let starts = line_starts(text);
    let mut depth: i64 = 0;
    let mut depths: Vec<i64> = Vec::with_capacity(syntax.len());
    let mut branches: Vec<(i64, Vec<i64>)> = Vec::new();
    let dre = re!(r"^\s*#(if|ifdef|ifndef|elif|else|endif)\b");
    for (original, line) in clean_lines.iter().zip(&syntax_lines) {
        if let Some(d) = dre.captures(original) {
            match &d[1] {
                "if" | "ifdef" | "ifndef" => branches.push((depth, vec![])),
                "else" | "elif" if !branches.is_empty() => {
                    let top = branches.last_mut().expect("non-empty");
                    top.1.push(depth);
                    depth = top.0;
                }
                "endif" if !branches.is_empty() => {
                    let (_, endings) = branches.pop().expect("non-empty");
                    depth = endings.into_iter().chain([depth]).max().unwrap_or(depth);
                }
                _ => {}
            }
        }
        for &c in line.as_bytes() {
            depths.push(depth);
            depth += i64::from(c == b'{') - i64::from(c == b'}');
        }
    }
    let func_re = re!(r"(?m)(?:^|[;}])[ \t\n]*(?P<type>[A-Za-z_][\w \t*]*?)[ \t*]+(?P<name>[A-Za-z_]\w*)\s*\((?P<args>[^;{}]*?)\)\s*\{");
    let mut funcs = Vec::new();
    let mut spans = Vec::new();
    let sb = syntax.as_bytes();
    for m in func_re.captures_iter(&syntax) {
        let a = m.name("type").expect("type").start();
        let b = m.get(0).expect("match").end() - 1;
        let name = &m["name"];
        if depths[a] != 0 || is_kw(name) {
            continue;
        }
        let end = (b + 1..sb.len()).find(|&i| sb[i] == b'}' && depths[i] == 1).unwrap_or_else(|| last_idx(&syntax));
        let line = line_at(&starts, a);
        let e1 = after_char(&syntax, end);
        let mut s = sym(
            name,
            Kind::Func,
            rel,
            line,
            line_at(&starts, end),
            py::squash(&text[a..b]),
            clean[b..e1].to_owned(),
            &cond_at(&cond, line),
        );
        s.exported = !py::split_ws(&m["type"]).contains(&"static");
        s.summary = summary(&lines, line);
        s.raw_body = Some(text[b..e1].to_owned());
        s.body_line = Some(line_at(&starts, b));
        funcs.push(s);
        spans.push((a, e1));
    }
    let mut scan = CScan { rel, clean: &clean, starts: &starts, cond: &cond, lines: &lines, globals: Vec::new() };
    let mut outside = syntax.clone();
    for &(a, b) in &spans {
        blank_range(&mut outside, a, b);
        let seg = &syntax[a..b];
        for m in re!(r"\bstatic\s+").find_iter(seg) {
            let off = a + m.start();
            if let Some(e) = syntax[off..b].find(';').map(|p| p + off) {
                scan.declaration(&syntax[off..e], off, e, true);
            }
        }
    }
    let (mut start, mut depth) = (0usize, 0i64);
    let ob = outside.as_bytes();
    for i in 0..ob.len() {
        let c = ob[i];
        depth += i64::from(c == b'{') - i64::from(c == b'}');
        if c != b';' || depth != 0 {
            continue;
        }
        let seg = &outside[start..i];
        let decl = py::strip(seg);
        let off = start + seg.len() - seg.trim_start_matches(py::space).len();
        start = i + 1;
        scan.declaration(decl, off, i, false);
    }
    (funcs, scan.globals)
}

fn blank_all(line: &str) -> String {
    " ".repeat(line.len())
}

/// `asm_scan(rel, text)`.
fn asm_scan(rel: &str, text: &str) -> (Vec<Sym>, Vec<Glob>) {
    let lines = py::splitlines(text);
    let cond = conditions(&lines);
    let label_re = re!(r"^\s*([A-Za-z_][\w.]*)\s*:\s*(.*)");
    let bare_re = re!(r"(?i)^(\w+)\s+((?:times\s+.+?\s+)?(?:d[bwdq]|res[bwdq])\s+.+)");
    let thunk_re = re!(r"^GM_THUNK\s+(\w+),\s*(GM_\w+)");
    let data_re = re!(r"(?i)^(?:(?:times)\s+(.+?)\s+)?(d[bwdq]|res[bwdq])\s+(.+)");
    let mut labels: Vec<(String, usize, bool)> = Vec::new();
    let mut globals: Vec<Glob> = Vec::new();
    let mut pending: Option<(String, usize)> = None;
    let mut current: Option<usize> = None;
    let mut name = String::new();
    for (i, raw) in lines.iter().enumerate() {
        let code = py::strip(raw.split(';').next().unwrap_or(""));
        let m = label_re.captures(code).or_else(|| bare_re.captures(code));
        let rest: String;
        if let Some(m) = m {
            m[1].clone_into(&mut name);
            rest = m[2].to_owned();
            pending = Some((name.clone(), i + 1));
            current = None;
            labels.push((name.clone(), i + 1, false));
        } else if let Some(t) = thunk_re.captures(code) {
            labels.push((t[1].to_owned(), i + 1, true));
            pending = None;
            current = None;
            continue;
        } else if pending.is_some() && !code.is_empty() && !code.starts_with("ALIGN") && !code.starts_with('%') {
            name = pending.as_ref().map(|p| p.0.clone()).unwrap_or_default();
            rest = code.to_owned();
        } else if current.is_some() && data_re.is_match(code) {
            rest = code.to_owned();
        } else {
            continue;
        }
        if let Some(d) = data_re.captures(&rest) {
            let count = d.get(1).map(|x| x.as_str().to_owned());
            let directive = d[2].to_owned();
            let value = d[3].to_owned();
            let lower = directive.to_lowercase();
            let unit = match lower.chars().last() {
                Some('b') => 1,
                Some('w') => 2,
                Some('d') => 4,
                _ => 8,
            };
            let mut n = if lower.starts_with("res") { value.clone() } else { split_args(&value).len().to_string() };
            if lower == "db" && value.contains(['"', '\'']) {
                n = format!("bytes({value})");
            }
            let size = format!("({}) * ({n}) * {unit} bytes", count.as_deref().unwrap_or("1"));
            if let Some(ci) = current {
                let g = &mut globals[ci];
                g.size = format!("{} + {size}", g.size);
                g.scalar = Some(false);
            } else {
                let ln = pending.as_ref().map_or(i + 1, |p| p.1);
                globals.push(Glob {
                    name: name.clone(),
                    file: rel.to_owned(),
                    line: ln,
                    typ: directive,
                    dims: vec![count.clone().unwrap_or_else(|| n.clone())],
                    flavour: cond_at(&cond, ln),
                    is_static: false,
                    size,
                    local: false,
                    kind: "asm data",
                    scalar: Some(count.is_none() && n == "1"),
                    summary: summary(&lines, ln),
                    visible: 0,
                    maps: vec![],
                });
                current = Some(globals.len() - 1);
            }
            pending = None;
        } else if !py::strip(&rest).is_empty() {
            pending = None;
            current = None;
        }
    }
    let data_names: BTreeSet<&str> = globals.iter().map(|g| g.name.as_str()).collect();
    let mut funcs = Vec::new();
    for (j, (name, line, thunk)) in labels.iter().enumerate() {
        if data_names.contains(name.as_str()) {
            continue;
        }
        let mut end = labels.get(j + 1).map_or(lines.len(), |l| l.1 - 1);
        if *thunk {
            end = *line;
        }
        let body: Vec<&str> =
            lines.get(line - 1..end.max(line - 1)).unwrap_or(&[]).iter().map(|l| l.split(';').next().unwrap_or("")).collect();
        let mut s = sym(name, Kind::Label, rel, *line, end, format!("{name}:"), body.join("\n"), &cond_at(&cond, *line));
        s.summary = summary(&lines, *line);
        funcs.push(s);
    }
    (funcs, globals)
}

/// `{n.lineno: n.end_lineno for n in ast.parse(text).body}` from the tokenizer's logical lines.
fn py_ends(text: &str) -> Result<HashMap<usize, usize>, String> {
    use archcheck::pylex::{Tk, lex};
    let lexed = lex(text).map_err(|e| format!("invalid syntax ({}, line {})", e.msg, e.line))?;
    let mut out = HashMap::new();
    let mut cur: Option<(usize, usize)> = None;
    let mut decorating = false;
    let mut first: Option<usize> = None;
    let name_of = |t: &archcheck::pylex::Token| match &t.tk {
        Tk::Name(n) => Some(n.clone()),
        _ => None,
    };
    for (i, t) in lexed.toks.iter().enumerate() {
        if t.tk != Tk::Newline {
            if first.is_none() {
                first = Some(i);
            }
            continue;
        }
        let Some(fi) = first.take() else { continue };
        let f = &lexed.toks[fi];
        let fname = name_of(f);
        let clause = matches!(fname.as_deref(), Some("else" | "elif" | "except" | "finally"));
        let defline = matches!(fname.as_deref(), Some("def" | "class" | "async"));
        if f.indent == 0 && decorating {
            if let Some(c) = cur.as_mut() {
                if defline {
                    c.0 = f.line;
                    decorating = false;
                }
                c.1 = t.line;
            }
        } else if f.indent == 0 && !(clause && cur.is_some()) {
            if let Some((k, e)) = cur.take() {
                out.insert(k, e);
            }
            cur = Some((f.line, t.line));
            decorating = f.tk == Tk::Op("@");
        } else if let Some(c) = cur.as_mut() {
            c.1 = t.line;
        }
    }
    if let Some((k, e)) = cur {
        out.insert(k, e);
    }
    Ok(out)
}

/// `posixpath.normpath`.
#[must_use]
pub fn normpath(p: &str) -> String {
    let abs = p.starts_with('/');
    let mut parts: Vec<&str> = Vec::new();
    for c in p.split('/') {
        match c {
            "" | "." => {}
            ".." => {
                if parts.last().is_some_and(|l| *l != "..") {
                    parts.pop();
                } else if !abs {
                    parts.push("..");
                }
            }
            c => parts.push(c),
        }
    }
    let s = parts.join("/");
    if abs {
        format!("/{s}")
    } else if s.is_empty() {
        ".".into()
    } else {
        s
    }
}

fn parent(rel: &str) -> &str {
    rel.rfind('/').map_or("", |i| &rel[..i])
}

/// `Path(parent) / name` as posix text.
#[must_use]
pub fn join(parent: &str, name: &str) -> String {
    if name.starts_with('/') || parent.is_empty() { name.to_owned() } else { format!("{parent}/{name}") }
}

/// Files under `dir` (recursive, dot files included, as `Path.glob('dir/**/*')`), relative, sorted.
fn walk_files(root: &Path, dir: &str, out: &mut Vec<String>) {
    let Ok(rd) = std::fs::read_dir(root.join(dir)) else { return };
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        let rel = format!("{dir}/{name}");
        let Ok(ft) = e.file_type() else { continue };
        let is_dir = if ft.is_symlink() { root.join(&rel).is_dir() } else { ft.is_dir() };
        if is_dir {
            if !ft.is_symlink() {
                walk_files(root, &rel, out);
            }
        } else if root.join(&rel).is_file() {
            out.push(rel);
        }
    }
}

/// The files of `dir` (one level) whose name ends in `suffix`, relative, sorted.
#[must_use]
pub fn list_dir(root: &Path, dir: &str, suffix: &str) -> Vec<String> {
    let mut v: Vec<String> = std::fs::read_dir(root.join(dir))
        .map(|rd| {
            rd.flatten()
                .map(|e| e.file_name().to_string_lossy().into_owned())
                .filter(|n| n.ends_with(suffix))
                .map(|n| format!("{dir}/{n}"))
                .filter(|p| root.join(p).is_file())
                .collect()
        })
        .unwrap_or_default();
    v.sort();
    v
}

/// Python's `fnmatch` `*` / `?` / `[...]` (here `*` crosses `/`, as fnmatch does).
#[must_use]
pub fn fnmatch(name: &str, pat: &str) -> bool {
    fn class(p: &[char], mut j: usize, c: char) -> Option<(bool, usize)> {
        j += 1;
        let neg = p.get(j) == Some(&'!');
        if neg {
            j += 1;
        }
        let start = j;
        let mut hit = false;
        while j < p.len() && (p[j] != ']' || j == start) {
            if j + 2 < p.len() && p[j + 1] == '-' && p[j + 2] != ']' {
                if p[j] <= c && c <= p[j + 2] {
                    hit = true;
                }
                j += 3;
            } else {
                if p[j] == c {
                    hit = true;
                }
                j += 1;
            }
        }
        if j >= p.len() {
            return None;
        }
        Some((hit != neg, j + 1))
    }
    fn go(n: &[char], p: &[char], i: usize, j: usize) -> bool {
        if j == p.len() {
            return i == n.len();
        }
        match p[j] {
            '*' => (i..=n.len()).any(|k| go(n, p, k, j + 1)),
            '?' => i < n.len() && go(n, p, i + 1, j + 1),
            '[' => match class(p, j, *n.get(i).unwrap_or(&'\0')) {
                Some((ok, nj)) => i < n.len() && ok && go(n, p, i + 1, nj),
                None => i < n.len() && n[i] == '[' && go(n, p, i + 1, j + 1),
            },
            c => i < n.len() && n[i] == c && go(n, p, i + 1, j + 1),
        }
    }
    // the two shapes the module globs take, without the backtracking matcher: a literal, and a literal then one `*`
    if !pat.contains(['?', '[']) {
        match pat.find('*') {
            None => return name == pat,
            Some(i) if i + 1 == pat.len() => return name.starts_with(&pat[..i]),
            Some(_) => {}
        }
    }
    let n: Vec<char> = name.chars().collect();
    let p: Vec<char> = pat.chars().collect();
    go(&n, &p, 0, 0)
}

fn resolve_in<T>(
    name: &str,
    file: &str,
    map: &HashMap<String, Vec<usize>>,
    items: &[T],
    ix: &Index,
    info: impl Fn(&T) -> (&str, usize, bool),
) -> Vec<usize> {
    let empty = Vec::new();
    let mut cands = map.get(name).unwrap_or(&empty);
    let occ = name.starts_with("OCC_");
    if cands.is_empty() && occ {
        cands = map.get(&name[4..]).unwrap_or(&empty);
    }
    let local: Vec<usize> = cands.iter().copied().filter(|&i| info(&items[i]).0 == file).collect();
    if !local.is_empty() {
        return local;
    }
    cands
        .iter()
        .copied()
        .filter(|&i| {
            let (_, vis, is_static) = info(&items[i]);
            occ || file.is_empty() || ix.visible.get(vis).is_some_and(|v| v.contains(file)) || !is_static
        })
        .collect()
}

/// `resolve(name, file, by_name)` over the symbols.
#[must_use]
pub fn resolve_sym(ix: &Index, name: &str, file: &str) -> Vec<usize> {
    resolve_in(name, file, &ix.by_name, &ix.symbols, ix, |s: &Sym| (s.file.as_str(), s.visible, !s.exported))
}

/// `resolve(name, file, global_names)` over the globals.
#[must_use]
pub fn resolve_glob(ix: &Index, name: &str, file: &str) -> Vec<usize> {
    resolve_in(name, file, &ix.global_names, &ix.globals, ix, |g: &Glob| (g.file.as_str(), g.visible, g.is_static))
}

fn accesses(body: &str, name: &str, asm: bool) -> (bool, bool) {
    let (mut read, mut write) = (false, false);
    if asm {
        const DEST: [&str; 17] =
            ["mov", "movzx", "movsx", "add", "sub", "and", "or", "xor", "inc", "dec", "not", "neg", "xchg", "xadd", "pop", "setz", "setnz"];
        for line in py::splitlines(body) {
            if !line.contains(name) {
                continue;
            }
            let t = py::strip(line);
            let Some(sp) = t.find(py::space) else { continue };
            let op = &t[..sp];
            let args = t[sp..].trim_start_matches(py::space);
            if op == "lea" {
                continue;
            }
            for (j, operand) in split_args(args).iter().enumerate() {
                if !operand_has(operand, name) {
                    continue;
                }
                let dest = j == 0 && DEST.contains(&op);
                write |= dest;
                read |= !dest || !["mov", "pop", "setz", "setnz"].contains(&op);
            }
        }
    } else {
        let tail_re = re!(r"^(?:\s*\[[^\]]*\]|\s*(?:->|\.)\s*\w+)*");
        for st in py::find_words(body, name) {
            let en = st + name.len();
            let b0 = body[..st].char_indices().rev().nth(2).map_or(0, |(i, _)| i);
            let before = py::rstrip(&body[b0..st]);
            let after = &body[en..];
            let tail = &after[tail_re.find(after).map_or(0, |m| m.end())..];
            let assign = assign_op(tail);
            let change = before.ends_with("++") || before.ends_with("--");
            let addr = before.ends_with('&');
            let call_arg = before.ends_with('(') || before.ends_with(',');
            write |= assign.is_some() || change || addr || call_arg;
            read |= assign.is_none_or(|a| a != "=") || change || addr;
        }
    }
    (read, write)
}

/// `re.match(r'\s*(\+\+|--|(?:<<|>>|[+*/%&|^\-])?=(?!=))', tail)[1]`.
fn assign_op(tail: &str) -> Option<&str> {
    let t = tail.trim_start_matches(py::space);
    if t.starts_with("++") || t.starts_with("--") {
        return Some(&t[..2]);
    }
    let op_len =
        if t.starts_with("<<") || t.starts_with(">>") { 2 } else { usize::from(t.starts_with(['+', '*', '/', '%', '&', '|', '^', '-'])) };
    if t[op_len..].starts_with('=') {
        if t[op_len + 1..].starts_with('=') {
            return None;
        }
        return Some(&t[..=op_len]);
    }
    None
}

/// `re.search(r'\[[^\]]*\b' + re.escape(name) + r'\b[^\]]*\]', operand)`.
fn operand_has(operand: &str, name: &str) -> bool {
    py::find_words(operand, name).into_iter().any(|st| {
        let pre = &operand[..st];
        let opened = match (pre.rfind('['), pre.rfind(']')) {
            (Some(o), Some(c)) => o > c,
            (Some(_), None) => true,
            _ => false,
        };
        opened && operand[st + name.len()..].contains(']')
    })
}

/// `asm_calls(body)`: (callee, match start, match end).
#[must_use]
pub fn asm_calls(body: &str) -> Vec<(String, usize, usize)> {
    let r = re!(r"\b(?:call|jmp|j[a-z]{1,3})\s+(?:dword\s+)?\[?(\w+)|FR_KCALL\s+\w+,\s*([^,\n]+),\s*(\w+)");
    r.captures_iter(body)
        .map(|c| {
            let m = c.get(0).expect("match");
            let name = if let Some(d) = c.get(1) {
                d.as_str().to_owned()
            } else {
                let orig = py::strip(&c[2]);
                if alloc_re().is_match(orig) { orig.to_owned() } else { c[3].to_owned() }
            };
            (name, m.start(), m.end())
        })
        .collect()
}

fn asm_arguments(body: &str, before: usize) -> Vec<String> {
    let mut registers: HashMap<String, String> = HashMap::new();
    let mut pushes: Vec<String> = Vec::new();
    let ls = py::splitlines(&body[..before]);
    let from = ls.len().saturating_sub(24);
    for line in &ls[from..] {
        let code = re!(r"^\s*\.\w+:").replace(line, "");
        let code = py::strip(&code);
        if let Some(m) = re!(r"^mov\s+(e[a-z]{2}),\s*(.+)").captures(code) {
            let v = registers.get(&m[2]).cloned().unwrap_or_else(|| m[2].to_owned());
            registers.insert(m[1].to_owned(), v);
        }
        if let Some(m) = re!(r"^(shr|shl)\s+(e[a-z]{2}),\s*(.+)").captures(code) {
            let cur = registers.get(&m[2]).cloned().unwrap_or_else(|| m[2].to_owned());
            let v = format!("({cur} {} {})", if &m[1] == "shr" { ">>" } else { "<<" }, &m[3]);
            registers.insert(m[2].to_owned(), v);
        }
        if let Some(m) = re!(r"^push\s+(?:dword\s+)?(.+)").captures(code) {
            pushes.push(registers.get(&m[1]).cloned().unwrap_or_else(|| m[1].to_owned()));
        }
        if re!(r"^(?:call|ret|FR_KCALL)\b").is_match(code) {
            registers.clear();
            pushes.clear();
        }
    }
    pushes
}

fn lifetime(name: &str, context: &str, is_static: bool) -> String {
    let text = format!("{name} {context}").to_lowercase();
    if is_static {
        return "boot (static storage; contents may change each frame)".into();
    }
    if re!(r"per.mode|mode_alloc|mode switch|per.map|map.load|bsp.load").is_match(&text) {
        return "per-map/mode (hint)".into();
    }
    if re!(r"per.frame|transient|shot|burst|scratch").is_match(&text) {
        return "per-frame/transient (hint)".into();
    }
    if re!(r"boot|perm|never freed").is_match(&text) {
        return "boot/persistent (hint)".into();
    }
    "unknown (inspect free/reset path)".into()
}

/// `' && '.join(dict.fromkeys(v for v in vals if v != 'all')) or 'all'`.
fn and_flavours(vals: &[&str]) -> String {
    let mut seen: Vec<&str> = Vec::new();
    for v in vals {
        if *v != "all" && !seen.contains(v) {
            seen.push(v);
        }
    }
    if seen.is_empty() { "all".into() } else { seen.join(" && ") }
}

fn allocation_sites(ix: &mut Index) -> Vec<Res> {
    const REGISTERS: [&str; 16] = ["eax", "ebx", "ecx", "edx", "esi", "edi", "esp", "ebp", "ax", "bx", "cx", "dx", "al", "bl", "cl", "dl"];
    let mut storage: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, g) in ix.globals.iter().enumerate() {
        storage.entry(g.name.clone()).or_default().push(i);
    }
    let declared: BTreeSet<(String, String)> = ix.resources.iter().map(|r| (r.file.clone(), r.name.clone())).collect();
    let mut seen: BTreeSet<(String, String)> = BTreeSet::new();
    let mut resources = Vec::new();
    let mut sites = Vec::new();
    let stop = re!(r"(?i)(?:free|untrack|note|fail|bytes|count|peak|init)");
    let assigned_re = re!(r"([A-Za-z_]\w*(?:(?:->|\.)\w+|\[[^\]]+\])*)\s*=\s*(?:\([^()]*\)\s*)*$");
    for s in &ix.symbols {
        if s.kind == Kind::Py {
            continue;
        }
        let asm = s.kind == Kind::Label;
        let body = &s.body;
        let matches: Vec<(String, usize, usize)> = if asm {
            asm_calls(body)
        } else {
            call_re()
                .captures_iter(body)
                .map(|c| {
                    let m = c.get(0).expect("match");
                    (c[1].to_owned(), m.start(), m.end())
                })
                .collect()
        };
        for (callee, begin, finish) in matches {
            if !alloc_re().is_match(&callee) || stop.is_match(&callee) {
                continue;
            }
            let mut line = s.line + body[..begin].matches('\n').count();
            if !asm {
                line = line + s.body_line() - s.line;
            }
            let mut bare = false;
            let mut name = String::new();
            let size: String;
            if asm {
                let pushes = asm_arguments(body, begin);
                let mut sz = pushes.last().cloned().unwrap_or_else(|| "unknown (register / tail-call ABI)".into());
                if callee.to_lowercase().contains("create") {
                    sz = format!("dimensions/ABI args: {}", pushes.iter().rev().cloned().collect::<Vec<_>>().join(", "));
                }
                size = sz;
                for following in py::splitlines(&body[finish..]).iter().take(9) {
                    let code = py::strip(following);
                    if re!(r"^(?:(?:call|j\w+|ret|FR_KCALL)\b|\w[\w.]*:)").is_match(code) {
                        break;
                    }
                    if let Some(a) = re!(r"^mov\s+\[(\w+)\],\s*eax$").captures(code) {
                        a[1].clone_into(&mut name);
                        break;
                    }
                    if re!(r"^(?:mov|pop|xor|lea|add|sub|and|or)\s+eax\b").is_match(code) {
                        break;
                    }
                }
            } else {
                let opening = body[begin..].find('(').map_or(usize::MAX, |p| p + begin);
                let (args, prefix_start) = if opening == usize::MAX {
                    (vec![String::new()], 0)
                } else {
                    let end = close_at(body, opening, b'(', b')');
                    let a = split_args(body.get(opening + 1..end.max(opening + 1)).unwrap_or(""));
                    let semi = body[..begin].rfind(';');
                    let brace = body[..begin].rfind('{');
                    (a, semi.max(brace).map_or(0, |p| p + 1))
                };
                let prefix = &body[prefix_start..begin];
                if let Some(a) = assigned_re.captures(prefix) {
                    let g = a.get(1).expect("group");
                    g.as_str().clone_into(&mut name);
                    bare = prefix[..g.start()].chars().all(py::space);
                }
                let mut size_arg = usize::from(callee == "se_palloc" || callee == "sem_talloc" || callee.contains("Create"));
                if re!(r"(?i)realloc|aligned_alloc|ExAllocatePool").is_match(&callee) {
                    size_arg = 1;
                }
                if callee == "posix_memalign" {
                    size_arg = 2;
                }
                let mut sz = args.get(size_arg).cloned().unwrap_or_else(|| "unknown".into());
                if callee.to_lowercase() == "calloc" && args.len() >= 2 {
                    sz = format!("({}) * ({})", args[0], args[1]);
                }
                if callee.contains("Create") {
                    sz = format!("dimensions/format: {}", args.join(", "));
                }
                size = sz;
            }
            let mut fallback = if name.is_empty() { format!("{callee} result in {}", s.name) } else { name.clone() };
            if asm && name.is_empty() {
                for following in py::splitlines(&body[finish..]).iter().take(9) {
                    if let Some(m) = re!(r"\bmov\s+\[(\w+)(?:[^\]]*)\],\s*eax\b").captures(following) {
                        m[1].clone_into(&mut fallback);
                        break;
                    }
                }
            }
            let f = &ix.files[&s.file];
            let tl = py::splitlines(&f.text);
            let lo = line.saturating_sub(5).min(tl.len());
            let hi = (line + 3).min(tl.len()).max(lo);
            let context = tl[lo..hi].join("\n");
            let fc = cond_at(&f.conditions, line);
            let site = Res {
                name: fallback.clone(),
                file: s.file.clone(),
                line,
                owner: s.file.clone(),
                kind: format!("allocation via {callee}"),
                size,
                flavour: and_flavours(&[&s.flavour, &fc]),
                lifetime: lifetime(&fallback, &format!("{context} {callee} {}", s.name), false),
                readers: vec![],
                writers: vec![format!("{} {}", s.loc(), s.name)],
                summary: None,
                typ: None,
                transient: false,
                sites: vec![],
            };
            sites.push(site.clone());
            let base = re!(r"^[A-Za-z_]\w*").find(&name).map(|m| m.as_str().to_owned());
            let mut destinations: Vec<usize> = Vec::new();
            match &base {
                Some(b) if !REGISTERS.contains(&b.as_str()) => {
                    let canonical = b.strip_prefix("OCC_").unwrap_or(b);
                    destinations =
                        resolve_in(canonical, &s.file, &storage, &ix.globals, ix, |g: &Glob| (g.file.as_str(), g.visible, g.is_static));
                    destinations.retain(|&gi| {
                        let g = &ix.globals[gi];
                        !g.local || (g.file == s.file && s.line <= g.line && g.line <= s.end)
                    });
                    if destinations.is_empty() && !(asm || bare) {
                        continue;
                    }
                }
                _ if callee.to_lowercase().contains("create") => name.clone_from(&fallback),
                _ => continue,
            }
            let identity = (s.file.clone(), name.clone());
            if seen.contains(&identity) || declared.contains(&identity) {
                continue;
            }
            seen.insert(identity);
            resources.push(Res { name, transient: destinations.is_empty(), ..site });
        }
    }
    ix.sites = sites;
    resources
}

fn design_sections(root: &Path, sources: Option<&BTreeMap<String, String>>) -> Vec<Doc> {
    let mut rels: BTreeSet<String> = source_paths(root, sources, "docs/modules", ".md").into_iter().collect();
    let arch = "docs/ARCHITECTURE.md";
    if sources.map_or_else(|| root.join(arch).is_file(), |s| s.contains_key(arch)) {
        rels.insert(arch.into());
    }
    let mut out = Vec::new();
    for rel in rels {
        let text = source_text(root, sources, &rel);
        let mut lines: Vec<&str> = py::splitlines(&text);
        lines.push("# END");
        let stem = rel.rsplit('/').next().unwrap_or(&rel);
        let mut heading = stem.rsplit_once('.').map_or(stem, |(a, _)| a).to_owned();
        let mut start = 0;
        for (i, line) in lines.iter().enumerate() {
            if line.starts_with('#') {
                if i > start {
                    out.push(Doc { name: heading.clone(), file: rel.clone(), line: start + 1, text: lines[start..i].join("\n") });
                }
                start = i;
                py::strip(line.trim_start_matches(['#', ' '])).clone_into(&mut heading);
            }
        }
    }
    out
}

fn doc_resources(ix: &Index, sources: Option<&BTreeMap<String, String>>) -> Vec<Res> {
    let rel = "docs/modules/memory.md";
    let present = sources.map_or_else(|| ix.root.join(rel).exists(), |s| s.contains_key(rel));
    if !present {
        return vec![];
    }
    let text = source_text(&ix.root, sources, rel);
    let mut out = Vec::new();
    let mut module = false;
    for (i, line) in py::splitlines(&text).iter().enumerate() {
        if line.starts_with("### Mod targets") {
            module = true;
        }
        if line.starts_with("## 3") {
            break;
        }
        if !line.starts_with('|') || line.starts_with("|---") {
            continue;
        }
        let cols: Vec<&str> = line.trim_matches('|').split('|').map(py::strip).collect();
        if cols.len() != 8 || cols[0] == "id / case" || cols[0] == "target" {
            continue;
        }
        let (name, glob, size, memory, writers, readers, valid, active) =
            (cols[0], cols[1], cols[2], cols[3], cols[4], cols[5], cols[6], cols[7]);
        let hay = format!("{glob} {name}");
        let wanted: BTreeSet<&str> = re!(r"`(\w+)`").captures_iter(&hay).map(|c| c.get(1).expect("g").as_str()).collect();
        let owners: BTreeSet<&str> = ix.symbols.iter().filter(|s| wanted.contains(s.name.as_str())).map(|s| s.file.as_str()).collect();
        let owner = if owners.is_empty() {
            if module { "mod (documented)".to_owned() } else { "Halo / D3D (stock)".to_owned() }
        } else {
            owners.into_iter().collect::<Vec<_>>().join(", ")
        };
        out.push(Res {
            name: name.replace(['*', '`'], ""),
            file: rel.into(),
            line: i + 1,
            owner,
            kind: "documented target (H/M/G confidence retained)".into(),
            size: format!("{size}; {memory}"),
            flavour: active.into(),
            lifetime: format!("{valid}; active: {active}"),
            readers: vec![readers.into()],
            writers: vec![writers.into()],
            summary: None,
            typ: None,
            transient: false,
            sites: vec![],
        });
    }
    out
}

fn source_paths(root: &Path, sources: Option<&BTreeMap<String, String>>, dir: &str, suffix: &str) -> Vec<String> {
    match sources {
        None => list_dir(root, dir, suffix),
        Some(s) => s
            .keys()
            .filter(|p| p.strip_prefix(dir).and_then(|r| r.strip_prefix('/')).is_some_and(|r| !r.contains('/') && r.ends_with(suffix)))
            .cloned()
            .collect(),
    }
}

fn source_text(root: &Path, sources: Option<&BTreeMap<String, String>>, rel: &str) -> String {
    match sources {
        Some(s) => s.get(rel).cloned().unwrap_or_default(),
        None => py::read_lossy(&root.join(rel)).unwrap_or_default(),
    }
}

/// `build_index(root, sources, include_maps=False)`.
///
/// # Errors
/// A Python file of the inventory does not parse.
pub fn build(root: &Path, sources: Option<&BTreeMap<String, String>>) -> Result<Index, String> {
    build_with(root, sources, false)
}

/// `build_index(root, sources, include_maps)`: with the maps, every `builds/*.map` symbol line is evidence on the
/// definition it names (a global first, else a routine), or a `map-only` global of its own.
///
/// # Errors
/// A Python file of the inventory does not parse.
pub fn build_with(root: &Path, sources: Option<&BTreeMap<String, String>>, include_maps: bool) -> Result<Index, String> {
    let mut ix = Index { root: root.to_path_buf(), ..Index::default() };
    let mut paths: Vec<String> = if let Some(s) = sources {
        s.keys().filter(|p| p.starts_with("src/") && !p.split('/').any(|c| c == "gen")).cloned().collect()
    } else {
        let mut v = Vec::new();
        walk_files(root, "src", &mut v);
        v.retain(|p| !p.split('/').any(|c| c == "gen"));
        v
    };
    paths.sort();
    let mut py_paths: BTreeSet<String> = BTreeSet::new();
    for dir in ["tools", "tests", "tools/ctx"] {
        py_paths.extend(source_paths(root, sources, dir, ".py"));
    }
    paths.extend(py_paths);
    let py_def = re!(r"^(?:def|class)\s+(\w+)");
    for rel in &paths {
        let text = source_text(root, sources, rel);
        let lines = py::splitlines(&text);
        let purpose = lines
            .iter()
            .take(8)
            .map(|l| py::strip_set(l, " ;/*#\""))
            .find(|s| py::len(s) > 8)
            .map_or_else(String::new, |s| py::head(s, 180).to_owned());
        let fname = rel.rsplit('/').next().unwrap_or(rel);
        let ext = fname.trim_start_matches('.').rsplit_once('.').map_or("", |(_, e)| e);
        let (funcs, globs) = match ext {
            "c" | "h" => c_scan(rel, &text),
            "asm" => asm_scan(rel, &text),
            "py" => {
                let ends = py_ends(&text).map_err(|e| format!("{rel}: {e}"))?;
                let mut f = Vec::new();
                for (i, line) in lines.iter().enumerate() {
                    if let Some(m) = py_def.captures(line) {
                        let ln = i + 1;
                        f.push(sym(
                            &m[1],
                            Kind::Py,
                            rel,
                            ln,
                            ends.get(&ln).copied().unwrap_or(ln),
                            (*line).to_owned(),
                            String::new(),
                            "all",
                        ));
                    }
                }
                (f, vec![])
            }
            _ => (vec![], vec![]),
        };
        let conds = conditions(&lines);
        let n = lines.len();
        ix.files.insert(rel.clone(), FileRec { purpose, lines: n, text: text.clone(), conditions: conds });
        ix.symbols.extend(funcs);
        ix.globals.extend(globs);
    }
    let maps: Vec<(String, String)> = if include_maps {
        source_paths(root, sources, "builds", ".map")
            .into_iter()
            .map(|rel| {
                let text = source_text(root, sources, &rel);
                (rel, text)
            })
            .collect()
    } else {
        vec![]
    };
    link(&mut ix, &maps);
    let res = allocation_sites(&mut ix);
    ix.resources.extend(res);
    let docs = doc_resources(&ix, sources);
    ix.resources.extend(docs);
    dedupe_resources(&mut ix);
    ix.docs = design_sections(root, sources);
    add_phases(&mut ix)?;
    Ok(ix)
}

/// Includes, visibility, flavour inheritance, static macros, calls, accesses and the storage resources.
fn link(ix: &mut Index, maps: &[(String, String)]) {
    let inc_re = re!(r#"^\s*[#%]include\s+"([^"\n]+)""#);
    let mut includes: HashMap<String, BTreeSet<String>> = HashMap::new();
    let mut inherited: HashMap<String, BTreeSet<String>> = HashMap::new();
    for (rel, f) in &ix.files {
        for (i, line) in py::splitlines(&f.text).iter().enumerate() {
            let Some(m) = inc_re.captures(line) else { continue };
            let target = normpath(&join(parent(rel), &m[1]));
            if ix.files.contains_key(&target) {
                includes.entry(rel.clone()).or_default().insert(target.clone());
                includes.entry(target.clone()).or_default().insert(rel.clone());
                inherited.entry(target).or_default().insert(f.conditions.get(i).cloned().unwrap_or_default());
            }
        }
    }
    let mut static_macros: BTreeSet<String> = BTreeSet::new();
    for f in ix.files.values() {
        for c in re!(r"(?m)^\s*#define\s+(\w+)\s+[^\n]*\bstatic\b").captures_iter(&f.text) {
            static_macros.insert(c[1].to_owned());
        }
    }
    let mut closure_id: HashMap<String, usize> = HashMap::new();
    let mut closure = |file: &str, vis: &mut Vec<BTreeSet<String>>| -> usize {
        if let Some(&id) = closure_id.get(file) {
            return id;
        }
        let mut seen: BTreeSet<String> = BTreeSet::new();
        let mut todo = vec![file.to_owned()];
        while let Some(rel) = todo.pop() {
            if !seen.insert(rel.clone()) {
                continue;
            }
            if let Some(n) = includes.get(&rel) {
                todo.extend(n.iter().filter(|x| !seen.contains(*x)).cloned());
            }
        }
        vis.push(seen);
        closure_id.insert(file.to_owned(), vis.len() - 1);
        vis.len() - 1
    };
    let inherit = |file: &str, flavour: &str| -> Option<String> {
        let b = inherited.get(file)?;
        if b.is_empty() || b.contains("all") {
            return None;
        }
        Some(format!("({}) && ({flavour})", b.iter().cloned().collect::<Vec<_>>().join(" || ")))
    };
    let mut vis = Vec::new();
    let macro_re = re!(r"\b[A-Z][A-Z_]+\b");
    for s in &mut ix.symbols {
        s.visible = closure(&s.file, &mut vis);
        if let Some(f) = inherit(&s.file, &s.flavour) {
            s.flavour = f;
        }
        if !s.signature.is_empty() {
            let head = s.signature.split('(').next().unwrap_or("");
            if macro_re.find_iter(head).any(|m| static_macros.contains(m.as_str())) {
                s.exported = false;
            }
        }
    }
    for g in &mut ix.globals {
        g.visible = closure(&g.file, &mut vis);
        if let Some(f) = inherit(&g.file, &g.flavour) {
            g.flavour = f;
        }
    }
    ix.visible = vis;
    for (i, s) in ix.symbols.iter().enumerate() {
        ix.by_name.entry(s.name.clone()).or_default().push(i);
        ix.by_key.insert(s.key(), i);
    }
    for (i, g) in ix.globals.iter().enumerate() {
        ix.global_names.entry(g.name.clone()).or_default().push(i);
    }
    if !maps.is_empty() {
        map_evidence(ix, maps);
    }
    let global_set: BTreeSet<String> = ix.global_names.keys().cloned().collect();
    let mut readers: HashMap<String, Vec<String>> = HashMap::new();
    let mut writers: HashMap<String, Vec<String>> = HashMap::new();
    let mut calls: BTreeSet<(String, String)> = BTreeSet::new();
    let word_re = re!(r"[A-Za-z_]\w*");
    let gor_re = re!(r"\bGOR_\w+");
    let occ_re = re!(r"\[(OCC_\w+)");
    for si in 0..ix.symbols.len() {
        let s = &ix.symbols[si];
        let asm = s.kind == Kind::Label;
        let names: BTreeSet<String> = if asm {
            asm_calls(&s.body).into_iter().map(|c| c.0).collect()
        } else {
            call_re().captures_iter(&s.body).map(|c| c[1].to_owned()).collect()
        };
        let mut s_calls = Vec::new();
        for name in names.iter().filter(|n| !is_kw(n)) {
            for ti in resolve_sym(ix, name, &s.file) {
                let t = &ix.symbols[ti];
                if ti != si && t.kind != Kind::Py {
                    calls.insert((s.key(), t.key()));
                    s_calls.push(t.key());
                }
            }
        }
        let cands: BTreeSet<&str> = word_re.find_iter(&s.body).map(|m| m.as_str()).filter(|w| global_set.contains(*w)).collect();
        let (mut r_, mut w_, mut a_) = (Vec::new(), Vec::new(), Vec::new());
        let me = format!("{} {}", s.loc(), s.name);
        for name in cands {
            let (read, write) = accesses(&s.body, name, asm);
            let address = asm && !read && !write;
            if address {
                a_.push(name.to_owned());
            }
            for gi in resolve_glob(ix, name, &s.file) {
                let g = &ix.globals[gi];
                if g.local && !(g.file == s.file && s.line <= g.line && g.line <= s.end) {
                    continue;
                }
                if read {
                    r_.push(g.name.clone());
                    readers.entry(g.key()).or_default().push(me.clone());
                }
                if write {
                    w_.push(g.name.clone());
                    writers.entry(g.key()).or_default().push(me.clone());
                }
                if address {
                    let note = format!("{me} (address; indirect access unknown)");
                    readers.entry(g.key()).or_default().push(note.clone());
                    writers.entry(g.key()).or_default().push(note);
                }
            }
        }
        if asm {
            let occ: BTreeSet<&str> = occ_re.captures_iter(&s.body).map(|c| c.get(1).expect("g").as_str()).collect();
            for name in occ {
                let (read, write) = accesses(&s.body, name, true);
                for gi in resolve_glob(ix, name, &s.file) {
                    let g = &ix.globals[gi];
                    if read {
                        r_.push(name[4..].to_owned());
                        readers.entry(g.key()).or_default().push(me.clone());
                    }
                    if write {
                        w_.push(name[4..].to_owned());
                        writers.entry(g.key()).or_default().push(me.clone());
                    }
                }
            }
        }
        let regions: BTreeSet<String> = gor_re.find_iter(&s.body).map(|m| m.as_str().to_owned()).collect();
        let s = &mut ix.symbols[si];
        s.calls = s_calls;
        s.reads = r_;
        s.writes = w_;
        s.addresses = a_;
        s.regions = regions.into_iter().collect();
    }
    ix.calls = calls.into_iter().collect();
    let res_re = re!(r"(?i)gsurf|buffer|pool|ring|surf|target");
    for g in &ix.globals {
        if (g.dims.is_empty() || g.scalar == Some(true)) && !res_re.is_match(&format!("{} {}", g.name, g.typ)) {
            continue;
        }
        let key = g.key();
        ix.resources.push(Res {
            name: g.name.clone(),
            file: g.file.clone(),
            line: g.line,
            owner: g.file.clone(),
            kind: g.kind.into(),
            size: g.size.clone(),
            flavour: g.flavour.clone(),
            lifetime: lifetime(&g.name, &g.summary, true),
            readers: readers.get(&key).cloned().unwrap_or_default(),
            writers: writers.get(&key).cloned().unwrap_or_default(),
            summary: Some(g.summary.clone()),
            typ: Some(g.typ.clone()),
            transient: false,
            sites: vec![],
        });
    }
}

/// The NASM map half of `build_index`: real / virtual / length / name or real / virtual / name columns.
fn map_evidence(ix: &mut Index, maps: &[(String, String)]) {
    let line_re = re!(r"^\s*(?:[0-9A-Fa-f]{4,16}\s+){1,3}([A-Za-z_][\w.]*)\s*$");
    ix.visible.push(BTreeSet::new());
    let nowhere = ix.visible.len() - 1;
    for (rel, text) in maps {
        let stem = rel.rsplit('/').next().unwrap_or(rel);
        let stem = stem.rsplit_once('.').map_or(stem, |(a, _)| if a.is_empty() { stem } else { a });
        for (i, line) in py::splitlines(text).iter().enumerate() {
            let Some(m) = line_re.captures(line) else { continue };
            let name = &m[1];
            let at = format!("{rel}:{}", i + 1);
            let globs = resolve_glob(ix, name, "");
            if !globs.is_empty() {
                for g in globs {
                    ix.globals[g].maps.push(at.clone());
                }
                continue;
            }
            let syms = resolve_sym(ix, name, "");
            if !syms.is_empty() {
                for s in syms {
                    ix.symbols[s].maps.push(at.clone());
                }
                continue;
            }
            ix.globals.push(Glob {
                name: name.to_owned(),
                file: rel.clone(),
                line: i + 1,
                typ: "map-only symbol".into(),
                dims: vec![],
                flavour: stem.to_owned(),
                is_static: false,
                size: "unknown".into(),
                local: false,
                kind: "map-only",
                scalar: None,
                summary: "owner/access unknown".into(),
                visible: nowhere,
                maps: vec![],
            });
        }
    }
    ix.global_names.clear();
    for (i, g) in ix.globals.iter().enumerate() {
        ix.global_names.entry(g.name.clone()).or_default().push(i);
    }
}

fn sorted_set(v: impl IntoIterator<Item = String>) -> Vec<String> {
    v.into_iter().collect::<BTreeSet<_>>().into_iter().collect()
}

fn dedupe_resources(ix: &mut Index) {
    let mut order: Vec<Res> = Vec::new();
    let mut at: HashMap<(String, String), usize> = HashMap::new();
    for r in std::mem::take(&mut ix.resources) {
        let key = (r.file.clone(), r.name.clone());
        if let Some(&i) = at.get(&key) {
            let first = &mut order[i];
            if first.sites.is_empty() {
                first.sites.push(first.loc());
            }
            first.sites.push(r.loc());
            if first.flavour != r.flavour {
                first.flavour = format!("{} || {}", first.flavour, r.flavour);
            }
            first.readers = sorted_set(first.readers.drain(..).chain(r.readers));
            first.writers = sorted_set(first.writers.drain(..).chain(r.writers));
        } else {
            at.insert(key, order.len());
            order.push(r);
        }
    }
    for r in &mut order {
        if !r.kind.starts_with("allocation") || r.name.contains(" result in ") {
            continue;
        }
        let Some(m) = re!(r"^[A-Za-z_]\w*").find(&r.name) else { continue };
        let base = m.as_str();
        let base = base.strip_prefix("OCC_").unwrap_or(base);
        for s in &ix.symbols {
            if s.reads.iter().any(|x| x == base) {
                r.readers.push(format!("{} {}", s.loc(), s.name));
            }
            if s.writes.iter().any(|x| x == base) {
                r.writers.push(format!("{} {}", s.loc(), s.name));
            }
        }
        r.readers = sorted_set(std::mem::take(&mut r.readers));
        r.writers = sorted_set(std::mem::take(&mut r.writers));
    }
    ix.resources = order;
}

fn add_phases(ix: &mut Index) -> Result<(), String> {
    let has_timing = ix.files.contains_key("src/asm/40_gpu_timing.asm");
    let gm_re = re!(r"^\s*(GM_\w+)\s+equ\s+(\d+)\b");
    let mut phases: Vec<(String, Place)> = Vec::new();
    for (rel, f) in &ix.files {
        if !rel.ends_with(".asm") || (has_timing && rel != "src/asm/40_gpu_timing.asm") {
            continue;
        }
        for (i, line) in py::splitlines(&f.text).iter().enumerate() {
            let Some(m) = gm_re.captures(line) else { continue };
            let Ok(n) = m[2].parse::<i64>() else { continue };
            if n <= 25 && !["GM_N", "GM_PH", "GM_NSETS", "GM_LITE"].contains(&&m[1]) {
                let p = Place { number: n, file: rel.clone(), line: i + 1 };
                if let Some(slot) = phases.iter_mut().find(|(k, _)| k == &m[1]) {
                    slot.1 = p;
                } else {
                    phases.push((m[1].to_owned(), p));
                }
            }
        }
    }
    let gor_re = re!(r"^\s*[#%]define\s+(GOR_\w+)\s+(\d+)");
    for (rel, f) in &ix.files {
        for (i, line) in py::splitlines(&f.text).iter().enumerate() {
            if let Some(m) = gor_re.captures(line)
                && let Ok(n) = m[2].parse::<i64>()
            {
                ix.regions.insert(m[1].to_owned(), Place { number: n, file: rel.clone(), line: i + 1 });
            }
        }
    }
    let names: BTreeSet<&str> = phases.iter().map(|(k, _)| k.as_str()).collect();
    let gm_word = re!(r"\bGM_\w+");
    for s in &mut ix.symbols {
        if s.kind == Kind::Label {
            let found: BTreeSet<&str> = gm_word.find_iter(&s.body).map(|m| m.as_str()).filter(|n| names.contains(n)).collect();
            s.phases = found.into_iter().map(str::to_owned).collect();
        }
    }
    let hook_file = "src/asm/11_patch_table.asm";
    if let Some(f) = ix.files.get(hook_file) {
        let pre = re!(r"^\s*PATCH_D32\s+(.+?),\s*(.+?),\s*(\w+)\s*(?:-|$)");
        let text = f.text.clone();
        for (i, line) in py::splitlines(&text).iter().enumerate() {
            let code = line.split(';').next().unwrap_or("");
            let Some(m) = pre.captures(code) else { continue };
            for si in resolve_sym(ix, &m[3], hook_file) {
                let s = &ix.symbols[si];
                ix.hooks.push(Hook { name: s.name.clone(), site: m[1].to_owned(), file: hook_file.into(), line: i + 1, target: s.key() });
            }
        }
    }
    let doc_text: Vec<&str> = ix.docs.iter().filter(|d| d.file.ends_with("/docs/modules/memory.md")).map(|d| d.text.as_str()).collect();
    let doc_text = doc_text.join("\n");
    // the anchors are data (docs/codemap/phase_anchors.tsv, #205), so a rename edits one row instead of this file
    for (phase, name) in crate::lanes::anchors(&ix.root)? {
        if !names.contains(phase.as_str()) {
            continue;
        }
        if doc_text.contains(name.as_str()) {
            for &si in ix.by_name.get(name.as_str()).map_or(&[][..], Vec::as_slice) {
                let s = &mut ix.symbols[si];
                if !s.phases.contains(&phase) {
                    s.phases.push(phase.clone());
                    s.phases.sort();
                }
            }
        }
    }
    ix.phases = phases;
    // caller phases flow along the call edges to the least fixed point
    let edges: Vec<(usize, usize)> = ix.calls.iter().filter_map(|(a, b)| Some((*ix.by_key.get(a)?, *ix.by_key.get(b)?))).collect();
    let mut sets: Vec<BTreeSet<String>> = ix.symbols.iter().map(|s| s.phases.iter().cloned().collect()).collect();
    let mut changed = true;
    while changed {
        changed = false;
        for &(a, b) in &edges {
            if a == b {
                continue;
            }
            let add: Vec<String> = sets[a].iter().filter(|p| !sets[b].contains(*p)).cloned().collect();
            if !add.is_empty() {
                sets[b].extend(add);
                changed = true;
            }
        }
    }
    for (s, set) in ix.symbols.iter_mut().zip(sets) {
        s.phases = set.into_iter().collect();
    }
    Ok(())
}
