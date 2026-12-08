//! Integration check `lever` (#133, slice S6 of #56, D-arch-18 check 4, owner rule D-proc-96): every tunable is
//! classified, and a lever is a lever of the governor.
//!
//! `docs/modules/knobs.tsv` (`knob<TAB>class<TAB>lever id or -<TAB>why`, `#` lines and blank lines ignored, kept by the
//! owner) has one row per knob of the code map (`codemap::shape::controls`, the list the module cards print). The class
//! is `lever` (changes frame cost, so it trades quality), `fixed` (no frame-cost effect: debug, correctness, owner
//! settings) or `opt` (an always-on optimization: exact, or one whose visible change the owner judges negligible and
//! names his OK in the row; D-arch-138, D-arch-147; the check does not judge whether a knob deserves `opt`, the owner's
//! row does, and a lever id on an `opt` row is a finding like on a `fixed` row). The visibility rank lives only in
//! `lr_ord` of `src/gov.c`; the table never copies it.
//!
//! Keys (set baseline `tests/integ_lever_baseline.txt`): `unlisted <knob>` (no row), `class <knob>` (a class that is
//! none of `lever`, `fixed`, `opt`, or a lever id on a `fixed` row, or `-` on a `lever` row), `lever <knob>` (the id is not in
//! the `LR_*` enum of gov.c, or the enum id has no `LR_RK(rank, id)` row in `lr_ord`), `write <knob> <path>:<fn>` (a
//! `lever` knob written by a function that is neither in `src/gov.c` nor in the knob's owning module; writers are the
//! code map's lexical writes, so host-side pokes from `tools/hw.py` are not seen). A malformed table, a duplicate row or
//! a row for a knob the code map no longer has FAILs outright (not baselinable).

use std::collections::{BTreeMap, BTreeSet, HashMap};

use codemap::badges::Badges;
use codemap::descr;
use codemap::index::{Index, Kind};
use codemap::shape;

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "lever";

const TABLE: &str = "docs/modules/knobs.tsv";
const GOV: &str = "src/gov.c";

const HEADER: &str = "lever knobs (#133, D-arch-18 check 4, D-proc-96, #56): `unlisted K` has no row in docs/modules/knobs.tsv; `class K` has a class other than lever / fixed / opt or a lever id that does not match it; `lever K` names an id that is not in the LR_* enum of src/gov.c or has no lr_ord row; `write K path:fn` writes a lever knob outside src/gov.c and the knob's owning module.\n\
A baseline only shrinks: fix the table or move the write, then delete the row.";

/// One row of knobs.tsv.
struct Row {
    class: String,
    id: String,
}

/// knob -> row. Errors: a row that is not four tab fields, a duplicate knob.
fn table(root: &std::path::Path) -> Result<BTreeMap<String, Row>, Vec<String>> {
    let text = match std::fs::read_to_string(root.join(TABLE)) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => String::new(),
        Err(e) => return Err(vec![format!("{TABLE}: {e}")]),
    };
    let mut out = BTreeMap::new();
    let mut bad = Vec::new();
    for (i, line) in text.lines().enumerate() {
        if line.trim().is_empty() || line.starts_with('#') {
            continue;
        }
        let f: Vec<&str> = line.splitn(4, '\t').collect();
        if f.len() != 4 || f[0].is_empty() || f[1].is_empty() || f[2].is_empty() || f[3].trim().is_empty() {
            bad.push(format!("{TABLE}:{}: want `knob<TAB>class<TAB>lever id or -<TAB>why`, all four set", i + 1));
        } else if out.insert(f[0].to_owned(), Row { class: f[1].to_owned(), id: f[2].to_owned() }).is_some() {
            bad.push(format!("{TABLE}:{}: duplicate row for {}", i + 1, f[0]));
        }
    }
    if bad.is_empty() { Ok(out) } else { Err(bad) }
}

/// (the `LR_*` ids of the enum ending in `LR_N`, the ids that have an `LR_RK(rank, id)` row in `lr_ord`), read from gov.c.
fn lever_ids(root: &std::path::Path) -> (BTreeSet<String>, BTreeSet<String>) {
    let text = std::fs::read_to_string(root.join(GOV)).unwrap_or_default();
    let enum_re = regex::Regex::new(r"enum\s*\{([^}]*\bLR_N\b[^}]*)\}").expect("re");
    let ord_re = regex::Regex::new(r"(?s)\blr_ord\s*\[[^\]]*\]\s*=\s*\{(.*?)\};").expect("re");
    let rk_re = regex::Regex::new(r"LR_RK\(\s*\d+\s*,\s*(LR_\w+)\s*\)").expect("re");
    let ids = enum_re
        .captures(&text)
        .map(|c| c[1].split(',').map(str::trim).filter(|s| s.starts_with("LR_") && *s != "LR_N").map(str::to_owned).collect())
        .unwrap_or_default();
    let ord = ord_re.captures(&text).map(|c| rk_re.captures_iter(&c[1]).map(|m| m[1].to_owned()).collect()).unwrap_or_default();
    (ids, ord)
}

/// All findings (key to reason) plus the hard errors (a table row for a knob the code map does not have).
fn findings(
    ix: &Index,
    modules: &[(String, Vec<String>)],
    rows: &BTreeMap<String, Row>,
    ids: &BTreeSet<String>,
    ord: &BTreeSet<String>,
) -> (BTreeMap<String, String>, Vec<String>) {
    let av = Badges { files: HashMap::new(), lines: HashMap::new() };
    let knobs = shape::controls(ix, &av, modules);
    let mut out = BTreeMap::new();
    let mut bad = Vec::new();
    let names: BTreeSet<&str> = knobs.iter().map(|k| k.name.as_str()).collect();
    for k in rows.keys().filter(|k| !names.contains(k.as_str())) {
        bad.push(format!("{TABLE}: {k} is not a knob of the code map (delete the row)"));
    }
    for k in &knobs {
        let Some(row) = rows.get(&k.name) else {
            out.insert(format!("unlisted {}", k.name), format!("{}:{} has no row in {TABLE} (grandfathered, #133)", k.file, k.line));
            continue;
        };
        let lever = row.class == "lever";
        if !lever && row.class != "fixed" && row.class != "opt" {
            out.insert(format!("class {}", k.name), format!("class `{}` is none of lever, fixed, opt (grandfathered, #133)", row.class));
        } else if lever == (row.id == "-") {
            out.insert(format!("class {}", k.name), format!("a {} row has lever id `{}` (grandfathered, #133)", row.class, row.id));
        }
        if !lever {
            continue;
        }
        if row.id != "-" && !(ids.contains(&row.id) && ord.contains(&row.id)) {
            let why = if ids.contains(&row.id) { "has no lr_ord row" } else { "is not an LR_* id of src/gov.c" };
            out.insert(format!("lever {}", k.name), format!("lever id {} {why} (grandfathered, #133)", row.id));
        }
        let Some(owner) = k.module.as_deref() else { continue };
        for s in ix.symbols.iter().filter(|s| s.kind != Kind::Py && s.writes.contains(&k.name)) {
            if s.file != GOV && descr::owner(&s.file, modules) != Some(owner) {
                out.insert(
                    format!("write {} {}:{}", k.name, s.file, s.name),
                    format!("lever knob of {owner} written outside {GOV} and {owner} (grandfathered, #133)"),
                );
            }
        }
    }
    (out, bad)
}

/// Judges the lever knobs of the tree against the baseline.
#[must_use]
pub fn run(ctx: &Ctx) -> Outcome {
    let modules = match descr::modules(ctx.root()) {
        Ok(m) => m,
        Err(e) => return Outcome::Fail(vec![format!("docs/modules/modules.json: {e}")]),
    };
    let rows = match table(ctx.root()) {
        Ok(r) => r,
        Err(e) => return Outcome::Fail(e),
    };
    let ix = match ctx.index() {
        Ok(ix) => ix,
        Err(e) => return Outcome::Fail(vec![format!("code map index: {e}")]),
    };
    let (ids, ord) = lever_ids(ctx.root());
    let (cur, bad) = findings(ix, &modules, &rows, &ids, &ord);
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

    const MODS: &str = r#"{"a": ["src/a.c"], "b": ["src/b.c"], "g": ["src/gov.c"]}"#;
    const GOVC: &str = "enum { LR_X, LR_Y, LR_N };\nu8 lr_ord[LR_N] = { LR_RK(0, LR_X), 0xFFu };\nvoid gov_fn(void) { }\n";
    const A: &str = "int a_knob = 1; /* toggle */\nint a_fix = 0; /* toggle */\nvoid a_fn(void) { if (a_knob) { } if (a_fix) { } }\n";
    const B: &str = "void b_fn(void) { }\n";
    const TSV: &str = "# k\na_knob\tlever\tLR_X\tchanges frame cost\na_fix\tfixed\t-\tdebug\n";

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

    /// A repository with a lever knob and a fixed knob of module a, gov.c with LR_X ranked and LR_Y not, baseline committed.
    fn repo(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put("docs/modules/modules.json", MODS);
        t.put(TABLE, TSV);
        t.put("src/a.c", A);
        t.put("src/b.c", B);
        t.put(GOV, GOVC);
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
        let Outcome::Fail(f) = judge(t) else { panic!("must FAIL") };
        f
    }

    #[test]
    fn clean_tree_passes_with_an_empty_baseline() {
        let t = repo("lever-clean");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
        let b = std::fs::read_to_string(t.0.join("tests/integ_lever_baseline.txt")).unwrap();
        assert_eq!(b.lines().filter(|l| !l.starts_with('#')).count(), 0, "{b}");
    }

    #[test]
    fn knob_without_a_row_fails() {
        let t = repo("lever-unlisted");
        t.put("src/a.c", &format!("{A}int a_new = 0; /* toggle */\nvoid a_use(void) {{ if (a_new) {{ }} }}\n"));
        assert!(fails(&t).iter().any(|l| l.contains("new key unlisted a_new")), "{:?}", fails(&t));
        t.put(TABLE, &format!("{TSV}a_new\tfixed\t-\tdebug\n"));
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
    }

    #[test]
    fn lever_id_must_be_in_the_enum_and_ranked() {
        let t = repo("lever-id");
        t.put(TABLE, &TSV.replace("LR_X", "LR_NOPE"));
        assert!(fails(&t).iter().any(|l| l.contains("new key lever a_knob")), "{:?}", fails(&t));
        t.put(TABLE, &TSV.replace("LR_X", "LR_Y"));
        assert!(fails(&t).iter().any(|l| l.contains("new key lever a_knob")), "enum id without an lr_ord row");
        t.put(TABLE, &TSV.replace("LR_X", "LR_N"));
        assert!(fails(&t).iter().any(|l| l.contains("new key lever a_knob")), "LR_N is not a lever");
    }

    #[test]
    fn class_and_id_must_agree() {
        let t = repo("lever-class");
        t.put(TABLE, &TSV.replace("\tlever\t", "\tmaybe\t"));
        assert!(fails(&t).iter().any(|l| l.contains("new key class a_knob")), "{:?}", fails(&t));
        t.put(TABLE, &TSV.replace("a_fix\tfixed\t-", "a_fix\tfixed\tLR_X"));
        assert!(fails(&t).iter().any(|l| l.contains("new key class a_fix")), "fixed with an id");
        t.put(TABLE, &TSV.replace("\tlever\tLR_X", "\tlever\t-"));
        assert!(fails(&t).iter().any(|l| l.contains("new key class a_knob")), "lever without an id");
    }

    #[test]
    fn opt_class_is_known_and_an_unknown_class_still_fails() {
        let t = repo("lever-opt");
        t.put(TABLE, &TSV.replace("a_fix\tfixed\t-", "a_fix\topt\t-"));
        assert!(matches!(judge(&t), Outcome::Pass(_)), "opt with no id: {:?}", judge(&t));
        t.put(TABLE, &TSV.replace("a_fix\tfixed\t-", "a_fix\topt\tLR_X"));
        assert!(fails(&t).iter().any(|l| l.contains("new key class a_fix")), "opt with an id");
        t.put(TABLE, &TSV.replace("a_fix\tfixed\t-", "a_fix\toptional\t-"));
        assert!(fails(&t).iter().any(|l| l.contains("new key class a_fix")), "an unknown class");
    }

    #[test]
    fn lever_written_outside_gov_and_owner_fails() {
        let t = repo("lever-write");
        // the owner and gov.c may write; a fixed knob may be written by anyone
        t.put("src/a.c", &format!("{A}void a_set(void) {{ a_knob = 2; }}\n"));
        t.put(GOV, &format!("{GOVC}extern int a_knob;\nvoid gov_set(void) {{ a_knob = 3; }}\n"));
        t.put("src/b.c", "extern int a_fix;\nvoid b_fn(void) { a_fix = 9; }\n");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
        t.put("src/b.c", "extern int a_knob;\nvoid b_fn(void) { a_knob = 9; }\n");
        let f = fails(&t);
        assert!(f.iter().any(|l| l.contains("new key write a_knob src/b.c:b_fn")), "{f:?}");
        assert_eq!(f.iter().filter(|l| l.contains("write a_knob")).count(), 1, "only b writes it wrongly: {f:?}");
    }

    #[test]
    fn bad_table_fails() {
        let t = repo("lever-bad");
        t.put(TABLE, &format!("{TSV}ghost\tfixed\t-\tno such knob\n"));
        assert!(fails(&t).iter().any(|l| l.contains("ghost is not a knob")), "stale row");
        t.put(TABLE, &format!("{TSV}a_fix\tfixed\t-\ttwice\n"));
        assert!(fails(&t).iter().any(|l| l.contains("duplicate row for a_fix")), "duplicate");
        t.put(TABLE, &format!("{TSV}a_x\tfixed\n"));
        assert!(fails(&t).iter().any(|l| l.contains("want `knob")), "short row");
    }
}
