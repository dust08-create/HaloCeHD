//! Integration check `dead` (#120, slice S5 of #56, D-arch-18 check 3): symbols nothing reaches.
//!
//! Input: the analysis link lists of #116 (`builds/analysis/<flavour>.gc.txt`, one symbol per line: what an
//! `ld --gc-sections` link of that flavour discarded, with the assembly's names as roots). The gate runs the three
//! `analysis <flavour>` rows first and `integ` waits for them (`needs`), so the lists are the head's; a tree where the
//! rows were skipped (no product code changed, `--no-builds`) has no list, and the check SKIPs (the gate deletes old
//! lists before it decides, so a stale one is never read). Some lists but not all is a FAIL, never a pass.
//!
//! A symbol is dead when it is discarded in EVERY flavour that compiles it (#120 rule); a symbol discarded in one flavour
//! but reached in another may be flavour-gated, so it is reported as info only in the PASS note, never a finding.
//! "Compiles it" = defined in that flavour's analysis objects: the analysis row writes `<flavour>.defs.txt` (every
//! defined symbol, by name and by section name) next to the gc list; a symbol absent from a flavour's gc list is reached
//! there when its defs list has it, and not compiled there otherwise. Findings are keyed by name (a compiler-numbered `x.7` by stem, flavours and count, see `keyed`); the reason lists the
//! flavours. Symbols that only a tool reads (`tools/syms_reader.py` reading the `.syms` file) are
//! live although the link cannot see it: `tests/integ_dead_allow.txt` lists them as `symbol<TAB>file<TAB>why`, and the
//! check verifies the file exists and still names the symbol, and that some flavour still discards it (a stale allow is
//! a symbol listed in no flavour at all, or a reader that no longer names it: FAIL, delete the row). Everything else goes through
//! `ctx.judge_set` into `tests/integ_dead_baseline.txt`.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "dead";

/// Where the analysis rows leave the lists, relative to the tree (the gate's `builds::ANALYSIS_DIR`; a test there pins it).
pub const ANALYSIS_DIR: &str = "builds/analysis";
/// The flavours of the lists (the gate's `builds::FLAVOURS`; a test there pins it).
pub const FLAVOURS: [&str; 3] = ["release", "telem", "ptagent"];

/// The tool-read allowlist.
pub const ALLOW: &str = "tests/integ_dead_allow.txt";

const HEADER: &str = "dead code (#120, D-arch-18 check 3, #56): a symbol the analysis link (`gate` row `analysis <flavour>`, ld --gc-sections with the assembly's names as roots) discarded in the flavours named. \
No linked code or assembly reaches it (the objects are built with inlining and cloning off; host-side C, tests and tools are not scanned): check for a host or test reader, then delete it or move it to the host tool. A symbol a tool reads by name goes in tests/integ_dead_allow.txt (symbol, reader file, why).\n\
A baseline only shrinks: delete the symbol (or make it live), then delete the row.";

/// `<tree>/builds/analysis/<flavour>.gc.txt`.
fn list_path(root: &Path, flavour: &str) -> std::path::PathBuf {
    root.join(ANALYSIS_DIR).join(format!("{flavour}.gc.txt"))
}

/// One flavour's analysis output: (discarded symbols, symbols the flavour compiles).
type Flavour = (BTreeSet<String>, BTreeSet<String>);

fn set_of(text: &str) -> BTreeSet<String> {
    text.lines().map(str::trim).filter(|l| !l.is_empty()).map(str::to_owned).collect()
}

/// Every flavour's lists; `Ok(None)` when none exists at all (the analysis rows did not run).
fn lists(root: &Path) -> Result<Option<BTreeMap<&'static str, Flavour>>, String> {
    let mut out = BTreeMap::new();
    let mut missing = Vec::new();
    for f in FLAVOURS {
        match std::fs::read_to_string(list_path(root, f)) {
            Ok(t) => {
                let defs = root.join(ANALYSIS_DIR).join(format!("{f}.defs.txt"));
                let d = std::fs::read_to_string(&defs)
                    .map_err(|e| format!("{ANALYSIS_DIR}/{f}.defs.txt: {e} (written next to the gc list by the analysis row)"))?;
                let (gc, defs) = (set_of(&t), set_of(&d));
                if let Some(x) = gc.iter().find(|s| !defs.contains(*s)) {
                    return Err(format!(
                        "{ANALYSIS_DIR}/{f}: {x} is in the gc list but not in the defs list (an empty or wrong defs list): the analysis row is broken"
                    ));
                }
                out.insert(f, (gc, defs));
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => missing.push(f),
            Err(e) => return Err(format!("{ANALYSIS_DIR}/{f}.gc.txt: {e}")),
        }
    }
    match missing.len() {
        0 => Ok(Some(out)),
        n if n == FLAVOURS.len() => Ok(None),
        _ => Err(format!("{ANALYSIS_DIR}: no list for {} (the analysis row of that flavour did not run)", missing.join(", "))),
    }
}

/// Whether `text` holds `word` as a whole identifier.
fn has_word(text: &str, word: &str) -> bool {
    let id = |c: char| c.is_ascii_alphanumeric() || c == '_';
    text.match_indices(word)
        .any(|(i, _)| !text[..i].chars().next_back().is_some_and(id) && !text[i + word.len()..].chars().next().is_some_and(id))
}

/// The allowlist: symbol to (reader file, why). A missing file is an empty list.
fn allow(root: &Path) -> Result<BTreeMap<String, (String, String)>, String> {
    let text = match std::fs::read_to_string(root.join(ALLOW)) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(BTreeMap::new()),
        Err(e) => return Err(format!("{ALLOW}: {e}")),
    };
    let mut out = BTreeMap::new();
    for (n, l) in text.lines().enumerate().filter(|(_, l)| !l.trim().is_empty() && !l.starts_with('#')) {
        let f: Vec<&str> = l.split('\t').map(str::trim).collect();
        let [sym, file, why] = f[..] else { return Err(format!("{ALLOW}:{}: want `symbol<TAB>file<TAB>why`", n + 1)) };
        if sym.is_empty() || file.is_empty() || why.is_empty() {
            return Err(format!("{ALLOW}:{}: symbol, file and why must all be written", n + 1));
        }
        if out.insert(sym.to_owned(), (file.to_owned(), why.to_owned())).is_some() {
            return Err(format!("{ALLOW}:{}: {sym} is listed twice", n + 1));
        }
    }
    Ok(out)
}

/// The allow rows that no longer hold: the reader file is gone or no longer names the symbol, or no flavour discards it.
fn stale(root: &Path, allow: &BTreeMap<String, (String, String)>, dead: &BTreeSet<&str>) -> Vec<String> {
    let mut bad = Vec::new();
    for (sym, (file, _)) in allow {
        let p = Path::new(file);
        let inside = !p.is_absolute() && !p.components().any(|c| matches!(c, std::path::Component::ParentDir));
        match inside.then(|| std::fs::read_to_string(root.join(p))) {
            None => bad.push(format!("{ALLOW}: {sym}: {file} is not a path inside the tree")),
            Some(Err(e)) => bad.push(format!("{ALLOW}: {sym}: cannot read {file} ({e}): delete the row")),
            Some(Ok(t)) if !has_word(&t, sym) => bad.push(format!("{ALLOW}: {sym}: {file} no longer names it: delete the row")),
            Some(Ok(_)) if !dead.contains(sym.as_str()) => {
                bad.push(format!("{ALLOW}: {sym} is not discarded by any analysis link now: delete the row"));
            }
            Some(Ok(_)) => {}
        }
    }
    bad
}

/// Judges the analysis lists of the tree against the allowlist and the baseline.
#[must_use]
pub fn run(ctx: &Ctx) -> Outcome {
    // #202: `gate --static` has no analysis link, and a list left by an earlier full run is not this tree's
    if ctx.analysis_off() {
        return Outcome::Skip("--no-analysis (gate --static): the analysis link lists need a build, run the full gate");
    }
    let lists = match lists(ctx.root()) {
        Ok(Some(l)) => l,
        Ok(None) => {
            return Outcome::Skip(
                "no analysis lists (builds/analysis): the analysis rows did not run (no product code changed or --no-builds)",
            );
        }
        Err(e) => return Outcome::Fail(vec![e]),
    };
    let allow = match allow(ctx.root()) {
        Ok(a) => a,
        Err(e) => return Outcome::Fail(vec![e]),
    };
    let (dead, gated) = classify(&lists);
    let listed: BTreeSet<&str> = lists.values().flat_map(|(gc, _)| gc.iter().map(String::as_str)).collect();
    let bad = stale(ctx.root(), &allow, &listed);
    if !bad.is_empty() {
        return Outcome::Fail(bad);
    }
    let cur = keyed(dead.into_iter().filter(|(s, _)| !allow.contains_key(s)).collect());
    let info = gated.iter().filter(|s| !allow.contains_key(*s)).count();
    match ctx.judge_set(NAME, HEADER, &cur) {
        Outcome::Pass(n) if info > 0 => {
            Outcome::Pass(format!("{n}; info only: {info} symbol(s) discarded in some flavours but reached in another"))
        }
        o => o,
    }
}

/// The symbol without the compiler's `.N` counter: GCC numbers a file-local static (`pm0.7`) in the order it emits them, so
/// unrelated code moves the number (#251). Only one trailing all-digit component after a non-empty stem is cut.
fn stem(sym: &str) -> Option<&str> {
    let (head, tail) = sym.rsplit_once('.')?;
    (!head.is_empty() && !tail.is_empty() && tail.bytes().all(|b| b.is_ascii_digit())).then_some(head)
}

/// The baseline rows of the dead symbols (#251). A plain name is its own key. A compiler-numbered symbol (`pm0.7`) is keyed
/// `<stem>.N@<flavours>` with ` #k` for the k-th (k >= 2) one of that stem and flavour set, so the baseline compares as a
/// multiset: a renumber keeps the key, a second dead symbol of the same stem is a new key (+1), a removed one leaves a stale
/// key. The gc list names no function, so the stem and the flavours are the finest scope the link output has.
fn keyed(dead: BTreeMap<String, Vec<&'static str>>) -> BTreeMap<String, String> {
    let mut seen: BTreeMap<String, usize> = BTreeMap::new();
    let mut out = BTreeMap::new();
    for (s, fl) in dead {
        let why = format!("unreached in {} (host and test readers not scanned; grandfathered, #120)", fl.join(","));
        let key = match stem(&s) {
            None => s,
            Some(st) => {
                let base = format!("{st}.N@{}", fl.join(","));
                let n = seen.entry(base.clone()).or_default();
                *n += 1;
                if *n == 1 { base } else { format!("{base} #{n}") }
            }
        };
        out.insert(key, why);
    }
    out
}

/// (dead: symbol to the flavours naming it, gated: symbols discarded in some flavour that compiles them but reached in
/// another that compiles them). A symbol is dead when every flavour that compiles it discards it (#120); a flavour that
/// does not compile it says nothing (the symbol is absent from its defined set).
fn classify(lists: &BTreeMap<&'static str, Flavour>) -> (BTreeMap<String, Vec<&'static str>>, BTreeSet<String>) {
    let (mut dead, mut gated) = (BTreeMap::new(), BTreeSet::new());
    let listed: BTreeSet<&String> = lists.values().flat_map(|(gc, _)| gc.iter()).collect();
    for s in listed {
        let compiles: Vec<&&'static str> =
            lists.iter().filter(|(_, (gc, defs))| defs.contains(s) || gc.contains(s)).map(|(f, _)| f).collect();
        let named: Vec<&'static str> = lists.iter().filter(|(_, (gc, _))| gc.contains(s)).map(|(f, _)| *f).collect();
        if named.len() == compiles.len() {
            dead.insert(s.clone(), named);
        } else {
            gated.insert(s.clone());
        }
    }
    (dead, gated)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;
    use std::process::{Command, Stdio};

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

    /// The three gc lists; every flavour compiles every symbol named in any of them (see `defs_put` to change that).
    fn lists_put(t: &Tmp, rel: &str, tel: &str, pta: &str) {
        t.put("builds/analysis/release.gc.txt", rel);
        t.put("builds/analysis/telem.gc.txt", tel);
        t.put("builds/analysis/ptagent.gc.txt", pta);
        for (f, s) in FLAVOURS.iter().zip([rel, tel, pta]) {
            t.put(&format!("builds/analysis/{f}.defs.txt"), s);
        }
    }

    fn defs_put(t: &Tmp, flavour: &str, defs: &str) {
        t.put(&format!("builds/analysis/{flavour}.defs.txt"), defs);
    }

    /// #202: `--no-analysis` SKIPs even over complete stale lists; without it the same tree is judged (here: a partial set FAILs).
    #[test]
    fn no_analysis_skips_over_stale_lists() {
        let t = Tmp::new("dead-static");
        t.put("builds/analysis/release.gc.txt", "x\n");
        let on = Ctx::new(&t.0, "HEAD", false).no_analysis(true);
        assert!(matches!(run(&on), Outcome::Skip(w) if w.contains("--no-analysis")));
        assert!(matches!(run(&Ctx::new(&t.0, "HEAD", false)), Outcome::Fail(_)), "the normal path reads the partial list");
    }

    #[test]
    fn dead_only_when_every_compiling_flavour_discards_it() {
        let t = Tmp::new("dead-rule");
        // x: discarded in release, reached in telem (compiled there): gated, info only. y: discarded in release only and
        // not compiled elsewhere: dead. z: discarded in all three: dead.
        lists_put(&t, "x\ny\nz\n", "z\n", "z\n");
        defs_put(&t, "release", "x\ny\nz\n");
        defs_put(&t, "telem", "x\nz\n");
        defs_put(&t, "ptagent", "z\n");
        let l = lists(&t.0).unwrap().unwrap();
        let (dead, gated) = classify(&l);
        assert_eq!(dead.keys().map(String::as_str).collect::<Vec<_>>(), ["y", "z"]);
        assert_eq!(dead["z"], ["ptagent", "release", "telem"]);
        assert_eq!(gated.iter().map(String::as_str).collect::<Vec<_>>(), ["x"]);
    }

    #[test]
    fn gated_symbols_are_info_and_missing_defs_fail() {
        let t = repo("dead-defs");
        // a is now compiled by ptagent too and reached there: no longer dead, so its baseline row is stale
        defs_put(&t, "ptagent", "a\nb\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("a symbol reached in one flavour is not dead") };
        assert!(f.iter().any(|l| l.contains('a')), "{f:?}");
        // an allow row for a symbol that is gated (listed in some flavour) is not stale
        t.put(ALLOW, "a\ttools/syms_reader.py\tx\n");
        std::fs::write(t.0.join("tools/syms_reader.py"), "a\n").unwrap();
        let Outcome::Fail(f) = judge(&t) else { panic!("b is still dead and baselined, a is gone from the baseline") };
        assert!(f.iter().all(|l| !l.contains("not discarded")), "{f:?}");
        std::fs::remove_file(t.0.join("builds/analysis/telem.defs.txt")).unwrap();
        assert!(matches!(judge(&t), Outcome::Fail(_)), "a gc list without its defs list must FAIL");
    }

    /// A repository with lists (a dead in release and telem, b dead in ptagent only), baseline written and committed.
    fn repo(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put("tests/.keep", "");
        t.put("tools/syms_reader.py", "x = syms['tool_read'] + 1\n");
        lists_put(&t, "a\n", "a\n", "b\n");
        let Outcome::Pass(_) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        t
    }

    fn judge(t: &Tmp) -> Outcome {
        run(&Ctx::new(&t.0, "HEAD", false))
    }

    #[test]
    fn no_lists_skips_and_a_partial_set_fails() {
        let t = Tmp::new("dead-none");
        assert!(matches!(run(&Ctx::new(&t.0, "HEAD", false)), Outcome::Skip(_)), "no list: the rows did not run");
        t.put("builds/analysis/telem.gc.txt", "a\n");
        t.put("builds/analysis/telem.defs.txt", "a\n");
        let Outcome::Fail(f) = run(&Ctx::new(&t.0, "HEAD", false)) else { panic!("a partial set must not skip or pass") };
        assert!(f[0].contains("no list for release, ptagent"), "{f:?}");
    }

    #[test]
    fn baseline_holds_the_union_with_the_flavours() {
        let t = repo("dead-base");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
        let b = std::fs::read_to_string(t.0.join("tests/integ_dead_baseline.txt")).unwrap();
        assert!(b.contains("a\tunreached in release,telem "), "{b}");
        assert!(b.contains("b\tunreached in ptagent "), "{b}");
        assert_eq!(b.lines().filter(|l| !l.starts_with('#')).count(), 2, "{b}");
    }

    #[test]
    fn new_dead_symbol_fails_and_a_fixed_one_must_leave_the_baseline() {
        let t = repo("dead-new");
        lists_put(&t, "a\nnew_dead\n", "a\n", "b\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("a new dead symbol must FAIL") };
        assert!(f.iter().any(|l| l.contains("new key new_dead")), "{f:?}");
        lists_put(&t, "a\n", "a\n", "");
        assert!(matches!(judge(&t), Outcome::Fail(_)), "a fixed symbol still in the baseline must FAIL (stale)");
    }

    #[test]
    fn allow_hides_a_tool_read_symbol_and_goes_stale_with_its_reader() {
        let t = repo("dead-allow");
        lists_put(&t, "a\ntool_read\n", "a\n", "b\n");
        assert!(matches!(judge(&t), Outcome::Fail(_)), "dead without an allow");
        t.put(ALLOW, "# c\ntool_read\ttools/syms_reader.py\tthe tool reads it through the .syms file\n");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
        // the reader stops naming it
        t.put("tools/syms_reader.py", "x = 1\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("an allow whose reader is gone must FAIL") };
        assert!(f[0].contains("no longer names it"), "{f:?}");
        // the reader is fine but the symbol is reached now (not in any list)
        t.put("tools/syms_reader.py", "x = syms['tool_read'] + 1\n");
        lists_put(&t, "a\n", "a\n", "b\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("an allow for a live symbol must FAIL") };
        assert!(f[0].contains("not discarded by any analysis link"), "{f:?}");
        // a word match only: tool_read2 does not justify tool_read
        t.put("tools/syms_reader.py", "x = syms['tool_read2']\n");
        lists_put(&t, "a\ntool_read\n", "a\n", "b\n");
        assert!(matches!(judge(&t), Outcome::Fail(_)), "whole identifier only");
    }

    #[test]
    fn bad_allow_rows_fail() {
        let t = repo("dead-badallow");
        for bad in [
            "only_two\ttools/syms_reader.py\n",
            "s\t\twhy\n",
            "s\t../x\twhy\n",
            "s\t/etc/passwd\twhy\n",
            "s\tnofile.py\twhy\n",
            "a\ttools/syms_reader.py\ty\na\ttools/syms_reader.py\ty\n",
        ] {
            t.put(ALLOW, bad);
            assert!(matches!(judge(&t), Outcome::Fail(_)), "{bad:?}");
        }
    }

    /// A repository whose release list holds `pm0.7`, committed with its baseline row.
    fn numbered(tag: &str, rel: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put("tests/.keep", "");
        lists_put(&t, rel, "", "");
        let Outcome::Pass(_) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        t
    }

    #[test]
    fn stem_cuts_one_trailing_number() {
        assert_eq!(stem("pm0.7"), Some("pm0"));
        assert_eq!(stem("g_x.0"), Some("g_x"));
        assert_eq!(stem("f.constprop.12"), Some("f.constprop"));
        for plain in ["gov_reset", "f.cold", "a.b", ".7", "x."] {
            assert_eq!(stem(plain), None, "{plain}");
        }
    }

    #[test]
    fn renumbered_local_passes() {
        let t = numbered("dead-renum", "gov_reset
pm0.7
");
        let b = std::fs::read_to_string(t.0.join("tests/integ_dead_baseline.txt")).unwrap();
        assert!(b.contains("pm0.N@release	"), "{b}");
        lists_put(&t, "gov_reset
pm0.6
", "", "");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "pm0.7 -> pm0.6 is the same symbol: {:?}", judge(&t));
        lists_put(&t, "gov_reset
pm0.28
", "", "");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
    }

    #[test]
    fn a_new_dead_symbol_with_a_known_stem_fails() {
        let t = numbered("dead-samestem", "pm0.7
");
        lists_put(&t, "pm0.7
pm0.9
", "", "");
        let Outcome::Fail(f) = judge(&t) else { panic!("a second dead pm0 is +1 and must FAIL") };
        assert!(f.iter().any(|l| l.contains("new key pm0.N@release #2")), "{f:?}");
        lists_put(&t, "pm0.7
qq.3
", "", "");
        let Outcome::Fail(f) = judge(&t) else { panic!("a new stem must FAIL") };
        assert!(f.iter().any(|l| l.contains("qq.N@release")), "{f:?}");
        // the same stem in a flavour the baseline does not hold it for is new too
        lists_put(&t, "pm0.7
", "pm0.3
", "");
        assert!(matches!(judge(&t), Outcome::Fail(_)), "another flavour is a new row");
    }

    #[test]
    fn a_removed_numbered_symbol_must_leave_the_baseline() {
        let t = numbered("dead-gone", "pm0.7
pm0.9
");
        let b = std::fs::read_to_string(t.0.join("tests/integ_dead_baseline.txt")).unwrap();
        assert!(b.contains("pm0.N@release #2	"), "{b}");
        lists_put(&t, "pm0.4
", "", "");
        let Outcome::Fail(f) = judge(&t) else { panic!("one of two gone: the baseline holds a stale row") };
        assert!(f.iter().any(|l| l.contains("pm0.N@release #2")), "{f:?}");
        // shrinking the baseline file to the one left is the accepted way (a subset of the merge base)
        t.put("tests/integ_dead_baseline.txt", &b.lines().filter(|l| !l.contains(" #2")).collect::<Vec<_>>().join("
"));
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
    }

    #[test]
    fn has_word_is_whole_identifier() {
        assert!(has_word("a(ss_prune_keep)", "ss_prune_keep"));
        assert!(!has_word("ss_prune_keep2", "ss_prune_keep"));
        assert!(!has_word("my_ss_prune_keep", "ss_prune_keep"));
        assert!(has_word("x ss_prune_keep ss_prune_keep2", "ss_prune_keep"));
    }
}
