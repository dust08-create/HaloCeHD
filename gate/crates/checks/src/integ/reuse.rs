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

use codemap::index::{Index, Kind, masked};
use regex::Regex;

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "reuse";

const TABLE: &str = "docs/modules/pure.tsv";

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
        .map(|(p, f)| (p.as_str(), masked(&f.text).lines().map(str::to_owned).collect()))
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
        assert!(f.iter().any(|l| l.contains("new key tick fc_w src/features/shadows.c:shadow_ok")) == false, "unreached shadow_ok stays free: {f:?}");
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
}
