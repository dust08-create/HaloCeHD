//! hotpath - task 048c (owner rule D-proc-70): a unicorn hook with a Python callback on a hot range is refused.
//!
//! A static check (nothing is emulated) over tests/*.py and tools/**/*.py. It flags a `hook_add(...)` call whose hook
//! type includes `UC_HOOK_CODE` or `UC_HOOK_MEM_*` (also through |) and whose scope is unbounded:
//!   - begin or end missing (unicorn then covers every address),
//!   - begin > end (every address),
//!   - begin and end both constant and the range wider than 0x1000 bytes (end is inclusive).
//!
//! Begin / end that are the same name plus or minus constants are judged by their width; different names or
//! expressions are flagged (width unknown). `uc_native.counter` / `code_filter` and the `uc_cache64` helpers are not
//! `hook_add` calls, so they pass by construction.
//!
//! An offender passes only if tests/hotpath_allow.txt has a line `file:function reason` (file relative to the repo
//! root, function = the innermost enclosing def, '<module>' at top level). The key is the function, not the line, so
//! edits do not break it; one entry therefore covers every hook in that function.
//!
//! The files are read by `pylex` / `pyexpr` (the former check used Python's `ast`): a file the tokenizer cannot read
//! fails the check, as a `SyntaxError` did.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::Path;

use crate::Report;
use crate::pyexpr::{Arg, Expr, call_args, hook_names, is_keyword, lin, unparse};
use crate::pylex::{LexError, Tk, Token, UNDECODED, lex};
use crate::util::{load_allow, py_glob, read_text, rel_of};

pub const ALLOW: &str = "tests/hotpath_allow.txt";
const MAX_BYTES: i128 = 0x1000;

/// One hot `hook_add` call: (line, enclosing function, why it is unbounded or None when bounded / not judged).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HotCall {
    pub line: usize,
    pub func: String,
    pub why: Option<String>,
}

/// A hot hook type; a name holding an escape the decoder could not name (`UNDECODED`) counts as hot, so the check is
/// never laxer than Python's.
fn is_hot(e: &Expr) -> bool {
    hook_names(e).iter().any(|n| n == "UC_HOOK_CODE" || n.starts_with("UC_HOOK_MEM_") || n.contains(UNDECODED))
}

/// Python's `'%x' % v`.
fn hex(v: i128) -> String {
    if v < 0 { format!("-{:x}", v.unsigned_abs()) } else { format!("{v:x}") }
}

/// None if the hook is bounded or cannot be judged; else the reason it is hot and unbounded.
fn scope_problem(args: &[Arg]) -> Option<String> {
    if args.iter().any(|a| matches!(a, Arg::Star(_) | Arg::KwStar(_))) {
        return None; // *args / **kw: cannot judge
    }
    let kw: HashMap<&str, &Expr> = args.iter().filter_map(|a| if let Arg::Kw(k, v) = a { Some((k.as_str(), v)) } else { None }).collect();
    let pos: Vec<&Expr> = args.iter().filter_map(|a| if let Arg::Pos(v) = a { Some(v) } else { None }).collect();
    let pick = |name: &str, at: usize| kw.get(name).copied().or_else(|| pos.get(at).copied());
    let (Some(b), Some(e)) = (pick("begin", 3), pick("end", 4)) else {
        return Some("begin or end missing (every address)".into());
    };
    let ((bb, bo), (eb, eo)) = (lin(b), lin(e));
    if bb.is_none() && eb.is_none() {
        if bo > eo {
            return Some(format!("begin 0x{} > end 0x{} (every address)", hex(bo), hex(eo)));
        }
        let w = eo - bo + 1;
        if w > MAX_BYTES {
            return Some(format!("literal range 0x{}..0x{} is {w} bytes (over 0x1000)", hex(bo), hex(eo)));
        }
        return None;
    }
    if bb == eb {
        let w = eo - bo + 1;
        if w <= 0 {
            return Some("end before begin on the same base (every address)".into());
        }
        if w > MAX_BYTES {
            return Some(format!("range on the same base {} is {w} bytes (over 0x1000)", bb.unwrap_or_default()));
        }
        return None;
    }
    Some(format!("bounds are different names or expressions ({} .. {}): width unknown", unparse(b), unparse(e)))
}

fn op_at(toks: &[Token], k: usize) -> Option<&'static str> {
    match toks.get(k).map(|t| &t.tk) {
        Some(Tk::Op(o)) => Some(o),
        _ => None,
    }
}

fn name_at(toks: &[Token], k: usize) -> Option<&str> {
    match toks.get(k).map(|t| &t.tk) {
        Some(Tk::Name(n)) => Some(n),
        _ => None,
    }
}

/// The first token of the primary expression that ends at token `q` (the start of a Call node's func).
fn primary_start(toks: &[Token], partner: &[usize], mut q: usize) -> usize {
    loop {
        match &toks[q].tk {
            Tk::Op(")" | "]" | "}") => {
                let o = partner[q];
                if o == usize::MAX {
                    return q;
                }
                if is_trailer(toks, o) {
                    q = o - 1;
                } else if o >= 2 && op_at(toks, o - 1) == Some(".") {
                    q = o - 2;
                } else {
                    return o;
                }
            }
            _ => {
                if q >= 2 && op_at(toks, q - 1) == Some(".") {
                    q -= 2;
                } else {
                    return q;
                }
            }
        }
    }
}

/// Whether the bracket opening at `o` is a trailer (a call or subscript of what precedes it), not an atom.
fn is_trailer(toks: &[Token], o: usize) -> bool {
    matches!(toks[o].tk, Tk::Op("(" | "["))
        && o > 0
        && match &toks[o - 1].tk {
            Tk::Name(n) => !is_keyword(n),
            Tk::Str { .. } | Tk::Op(")" | "]" | "}") => true,
            _ => false,
        }
}

/// For the `hook_add` name at token `i` that is called as `x.hook_add(...)`, `hook_add(...)` or through
/// parentheses (`(mu.hook_add)(...)`, `((hook_add))(...)`: Python's Call func is still the Attribute / Name):
/// (the `(` of the argument list, the first token of the call expression). None when it is not called.
fn call_paren(toks: &[Token], partner: &[usize], i: usize) -> Option<(usize, usize)> {
    let mut start = if i >= 2 && op_at(toks, i - 1) == Some(".") { primary_start(toks, partner, i - 2) } else { i };
    let mut j = i + 1;
    loop {
        match op_at(toks, j) {
            Some("(") => return Some((j, start)),
            Some(")") => {
                let o = partner[j];
                if o == usize::MAX || o + 1 != start || is_trailer(toks, o) {
                    return None; // `f(mu.hook_add)(...)` calls f's result, not hook_add
                }
                start = o;
                j += 1;
            }
            _ => return None,
        }
    }
}

/// For each token, the innermost enclosing `def` ('<module>' at top level): Python scopes by indentation, decorators
/// belong to the function they decorate, `class` bodies do not open a scope of their own.
fn functions(toks: &[Token]) -> Vec<String> {
    // logical lines: (first token, end) excluding the Newline
    let mut lines = Vec::new();
    let mut s = 0;
    for (k, t) in toks.iter().enumerate() {
        if t.tk == Tk::Newline {
            if k > s {
                lines.push((s, k));
            }
            s = k + 1;
        }
    }
    let def_name = |(a, _): (usize, usize)| {
        let k = if name_at(toks, a) == Some("async") { a + 1 } else { a };
        if name_at(toks, k) == Some("def") { name_at(toks, k + 1).map(str::to_owned) } else { None }
    };
    let mut owner = vec![String::from("<module>"); toks.len()];
    let mut stack: Vec<(String, usize)> = Vec::new();
    for (li, &(a, b)) in lines.iter().enumerate() {
        let indent = toks[a].indent;
        while stack.last().is_some_and(|(_, ind)| *ind >= indent) {
            stack.pop();
        }
        let name = if let Some(n) = def_name((a, b)) {
            stack.push((n.clone(), indent));
            n
        } else if op_at(toks, a) == Some("@") {
            let next = lines[li + 1..].iter().find(|&&(x, _)| op_at(toks, x) != Some("@"));
            match next.filter(|&&(x, _)| toks[x].indent == indent).and_then(|&l| def_name(l)) {
                Some(n) => n,
                None => stack.last().map_or_else(|| "<module>".into(), |(n, _)| n.clone()),
            }
        } else {
            stack.last().map_or_else(|| "<module>".into(), |(n, _)| n.clone())
        };
        for o in &mut owner[a..b] {
            o.clone_from(&name);
        }
    }
    owner
}

/// Every hot `hook_add` call of one source text, in source order.
///
/// # Errors
/// The tokenizer's syntax error.
pub fn hot_calls(src: &str) -> Result<Vec<HotCall>, LexError> {
    let l = lex(src)?;
    let toks = &l.toks;
    let owner = functions(toks);
    let mut out = Vec::new();
    for (i, func) in owner.iter().enumerate() {
        if name_at(toks, i) != Some("hook_add") {
            continue;
        }
        if i > 0 && matches!(name_at(toks, i - 1), Some("def" | "class")) {
            continue;
        }
        let Some((open, start)) = call_paren(toks, &l.partner, i) else { continue };
        let close = l.partner[open];
        if close == usize::MAX {
            continue;
        }
        let args = call_args(toks, &l.partner, open, close);
        let htype = args.iter().find_map(|a| match a {
            Arg::Pos(e) => Some(Some(e)),
            Arg::Star(_) => Some(None),
            _ => None,
        });
        let htype = match htype {
            Some(h) => h,
            None => args.iter().find_map(|a| if let Arg::Kw(k, v) = a { (k == "htype").then_some(v) } else { None }),
        };
        if !htype.is_some_and(is_hot) {
            continue;
        }
        out.push(HotCall { line: toks[start].line, func: func.clone(), why: scope_problem(&args) });
    }
    Ok(out)
}

/// An offender: (file, function, line, why).
pub type Offender = (String, String, usize, String);

/// (offenders, hot calls) for one source text.
///
/// # Errors
/// The tokenizer's syntax error.
pub fn find(src: &str, rel: &str) -> Result<(Vec<Offender>, usize), LexError> {
    let calls = hot_calls(src)?;
    let n = calls.len();
    let found = calls.into_iter().filter_map(|c| c.why.map(|w| (rel.to_owned(), c.func, c.line, w))).collect();
    Ok((found, n))
}

/// The scanned files: tests/*.py and tools/**/*.py, sorted.
#[must_use]
pub fn files(root: &Path) -> Vec<(String, std::path::PathBuf)> {
    let mut set = BTreeMap::new();
    for pat in ["tests/*.py", "tools/**/*.py"] {
        for p in py_glob(root, pat) {
            if p.is_file() {
                set.insert(rel_of(&p, root), p);
            }
        }
    }
    set.into_iter().collect()
}

/// Every hot call of the tree as `file:line in function: verdict` (the `--dump` view, for comparing with another
/// implementation).
#[must_use]
pub fn dump(root: &Path) -> Vec<String> {
    let mut out = Vec::new();
    for (rel, path) in files(root) {
        let src = read_text(&path).unwrap_or_default();
        match hot_calls(&src) {
            Ok(calls) => {
                out.extend(calls.into_iter().map(|c| format!("{rel}:{} in {}: {}", c.line, c.func, c.why.as_deref().unwrap_or("ok"))));
            }
            Err(e) => out.push(format!("{rel}: cannot parse: {} (line {})", e.msg, e.line)),
        }
    }
    out
}

/// The check: fails on any offender not in the allowlist, on an allowlist line without a reason, or on a file it
/// cannot read.
#[must_use]
pub fn run(root: &Path) -> Report {
    let mut r = Report::default();
    let allow = load_allow(&root.join(ALLOW));
    for (n, s) in &allow.bad {
        r.lines.push(format!("FAIL tests/hotpath_allow.txt:{n} needs `file:function reason`: {s}"));
    }
    let (mut offenders, mut errors, mut hot, mut allowed, mut used) = (Vec::new(), Vec::new(), 0, 0, BTreeSet::new());
    for (rel, path) in files(root) {
        let src = match read_text(&path) {
            Ok(s) => s,
            Err(e) => {
                errors.push(format!("{rel}: {e}"));
                continue;
            }
        };
        match find(&src, &rel) {
            Err(e) => errors.push(format!("{rel}: {} ({rel}, line {})", e.msg, e.line)),
            Ok((found, n)) => {
                hot += n;
                for (rel, func, line, why) in found {
                    let key = format!("{rel}:{func}");
                    if allow.allow.contains_key(&key) {
                        allowed += 1;
                        used.insert(key);
                    } else {
                        offenders.push((rel, func, line, why));
                    }
                }
            }
        }
    }
    for e in &errors {
        r.lines.push(format!("FAIL cannot parse {e}"));
    }
    for (rel, func, line, why) in &offenders {
        r.lines.push(format!("FAIL {rel}:{line} in {func}: hook_add with a Python callback on a hot range: {why}"));
        r.lines.push(format!(
            "     fix: uc_native.counter / code_filter, or a bounded begin/end; else allowlist `{rel}:{func} <reason>` in tests/hotpath_allow.txt"
        ));
    }
    for k in allow.allow.keys().filter(|k| !used.contains(*k)) {
        r.lines.push(format!("note: tests/hotpath_allow.txt entry {k} matches no offender (remove it)"));
    }
    if !allow.bad.is_empty() || !offenders.is_empty() || !errors.is_empty() {
        r.lines.push(format!("hotpath: FAILED ({} new offender(s))", offenders.len()));
        return r;
    }
    r.lines.push(format!("hotpath: {hot} hot hook_add call(s) checked, {allowed} allowlisted, 0 new offenders"));
    r.ok = true;
    r
}

#[cfg(test)]
mod tests {
    //! Ported from tests/test_check_hotpath.py: source snippets, no emulation; plus the whole check on temp trees and
    //! on the real tree.
    use super::*;
    use crate::util::testutil::{TempTree, repo_root};

    /// The offenders of one snippet, after the allowlist ('file:function' keys).
    fn offenders(src: &str, allow: &[&str]) -> Vec<Offender> {
        let (found, _) = find(src, "tests/x.py").unwrap();
        found.into_iter().filter(|f| !allow.contains(&format!("{}:{}", f.0, f.1).as_str())).collect()
    }
    fn n(src: &str) -> usize {
        offenders(src, &[]).len()
    }

    #[test]
    fn unbounded_code_hook_flagged() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb)"), 1);
    }

    #[test]
    fn bounded_code_hook_ok() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=0x1000, end=0x1010)"), 0);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=0x1000, end=0x1000)"), 0);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, None, 0x1000, 0x1FFF)"), 0); // positional, 0x1000 bytes
    }

    #[test]
    fn wide_literal_range_flagged() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=0x3CD000, end=0x444FFF)"), 1);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, None, 0x1000, 0x2000)"), 1); // 0x1001 bytes
    }

    #[test]
    fn inverted_range_flagged() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=0x2000, end=0x1000)"), 1);
    }

    #[test]
    fn missing_begin_or_end_flagged() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=0x1000)"), 1);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, end=0x1000)"), 1);
    }

    #[test]
    fn same_name_wide_flagged() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=CAVE, end=CAVE + 0x90000)"), 1);
    }

    #[test]
    fn same_name_small_ok() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=ad, end=ad + 0x20)"), 0);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=ad, end=ad)"), 0);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=S[\"x\"], end=S[\"x\"] + 3)"), 0);
    }

    #[test]
    fn different_names_flagged() {
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=CLO, end=CHI)"), 1);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=BASE, end=BASE + PB + 0x3000)"), 1);
        assert_eq!(n("mu.hook_add(UC_HOOK_CODE, cb, begin=0x10, end=S[\"x\"])"), 1);
    }

    #[test]
    fn allowlisted_function_ok() {
        let src = "def f():\n    mu.hook_add(UC_HOOK_CODE, cb)\n";
        assert_eq!(n(src), 1);
        assert_eq!(offenders(src, &["tests/x.py:f"]).len(), 0);
        // module level is keyed '<module>'; a different function is not covered
        assert_eq!(offenders("mu.hook_add(UC_HOOK_CODE, cb)", &["tests/x.py:g"]).len(), 1);
        assert_eq!(offenders("mu.hook_add(UC_HOOK_CODE, cb)", &["tests/x.py:<module>"]).len(), 0);
    }

    #[test]
    fn uc_native_helper_ok() {
        let src = "c = uc_native.counter(mu, 0x3CD000, 0x444FFF)\nf = uc_native.code_filter(mu, cb, {0x1000}, 0, -1)\n";
        assert_eq!(n(src), 0);
    }

    #[test]
    fn combined_flags_flagged() {
        assert_eq!(n("mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, cb)"), 1);
        assert_eq!(n("mu.hook_add(UC_HOOK_INTR | UC_HOOK_CODE, cb)"), 1);
        assert_eq!(n("mu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, cb, begin=0x10, end=0x1f)"), 0);
    }

    #[test]
    fn subscript_type_flagged() {
        assert_eq!(n("mu.hook_add(e[\"UC_HOOK_CODE\"], cb)"), 1);
    }

    #[test]
    fn other_hook_types_ignored() {
        assert_eq!(n("mu.hook_add(UC_HOOK_INTR, cb)"), 0);
        assert_eq!(n("mu.hook_add(UC_HOOK_INSN, cb, None, 1, 0, UC_X86_INS_IN)"), 0);
        assert_eq!(n("mu.hook_add(htype, cb)"), 0); // the type is a variable: not judged
    }

    #[test]
    fn escaped_hook_names_are_decoded() {
        // review 048d: Python decodes these to UC_HOOK_CODE and flags the hook
        assert_eq!(n(r#"mu.hook_add(e["UC_HOOK_\103ODE"], cb)"#), 1); // octal
        assert_eq!(n(r#"mu.hook_add(e["UC_HOOK_\x43ODE"], cb)"#), 1);
        assert_eq!(n(r#"mu.hook_add(e["UC_HOOK_\N{LATIN CAPITAL LETTER C}ODE"], cb)"#), 1);
        assert_eq!(n(r#"mu.hook_add(e["UC\N{low line}HOOK_CODE"], cb)"#), 1);
        // a name this decoder cannot resolve is treated as hot (stricter than Python, never laxer)
        assert_eq!(n(r#"mu.hook_add(e["UC_HOOK_\N{FULLWIDTH LATIN CAPITAL LETTER C}ODE"], cb)"#), 1);
        // decoded but not hot
        assert_eq!(n(r#"mu.hook_add(e["UC_HOOK_\111NTR"], cb)"#), 0);
    }

    #[test]
    fn parenthesised_callee_is_a_hook_add() {
        assert_eq!(n("(mu.hook_add)(UC_HOOK_CODE, cb)"), 1);
        assert_eq!(n("((hook_add))(UC_HOOK_CODE, cb)"), 1);
        assert_eq!(n("(mu.hook_add)(UC_HOOK_CODE, cb, begin=0x10, end=0x20)"), 0);
        assert_eq!(n("f(mu.hook_add)(UC_HOOK_CODE, cb)"), 0); // calls f's result
        assert_eq!(n("x = (mu.hook_add)\n"), 0); // not called
    }

    #[test]
    fn direct_ctypes_call_not_a_hook_add() {
        assert_eq!(n("uc_native._uclib.uc_hook_add(mu._uch, h, UC_HOOK_CODE, cfn, ud, 1, 0)"), 0);
    }

    #[test]
    fn allowlist_lines_need_reason() {
        let t = TempTree::new("hotallow");
        t.write("a.txt", "# comment\n\ntests/a.py:f a real reason\ntests/b.py:g\n");
        let a = load_allow(&t.0.join("a.txt"));
        assert_eq!(a.allow, BTreeMap::from([("tests/a.py:f".to_string(), "a real reason".to_string())]));
        assert_eq!(a.bad.iter().map(|b| b.0).collect::<Vec<_>>(), [4]);
    }

    #[test]
    fn scopes_lines_and_messages() {
        let src = "class C:\n    @deco(mu.hook_add(UC_HOOK_CODE, cb))\n    def m(self):\n        pass\n\n    x = (mu\n         .hook_add(UC_HOOK_CODE, cb, begin=CLO, end=CHI))\n";
        let (found, hot) = find(src, "tests/x.py").unwrap();
        assert_eq!(hot, 2);
        assert_eq!((found[0].1.as_str(), found[0].2), ("m", 2));
        assert_eq!((found[1].1.as_str(), found[1].2), ("<module>", 6));
        assert_eq!(found[1].3, "bounds are different names or expressions (CLO .. CHI): width unknown");
        let (found, _) = find("async def g():\n    await x\n    mu.hook_add(UC_HOOK_CODE, cb, *a)\n    mu.hook_add(UC_HOOK_MEM_READ, cb, 1, 0x2000, 0x1000)\n", "t").unwrap();
        assert_eq!(found, [("t".into(), "g".into(), 4, "begin 0x2000 > end 0x1000 (every address)".into())]);
    }

    #[test]
    fn unreadable_file_fails_the_check() {
        let t = TempTree::new("hotparse");
        t.write("tests/bad.py", "x = (1,\n");
        let r = run(&t.0);
        assert!(!r.ok);
        assert!(r.text().contains("FAIL cannot parse tests/bad.py"), "{}", r.text());
    }

    #[test]
    fn cli_offender_fails_and_allowlist_passes() {
        let t = TempTree::new("hotcli");
        t.write("tools/sub/x.py", "def f():\n    mu.hook_add(UC_HOOK_CODE, cb)\n");
        let r = run(&t.0);
        assert!(!r.ok);
        assert!(r.text().contains("FAIL tools/sub/x.py:2 in f"), "{}", r.text());
        t.write(ALLOW, "tools/sub/x.py:f reviewed\n");
        let r = run(&t.0);
        assert!(r.ok, "{}", r.text());
        assert!(r.text().contains("1 hot hook_add call(s) checked, 1 allowlisted"));
    }

    #[test]
    fn real_tree_passes() {
        let r = run(&repo_root());
        assert!(r.ok, "{}", r.text());
    }
}
