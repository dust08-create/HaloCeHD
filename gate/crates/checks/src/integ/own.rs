//! Integration check `own` (#113, slice of #56, D-arch-18 check 1): every C function and global belongs to exactly one
//! module, and a call crosses modules only into an entry point the owning module declares.
//!
//! Ownership is `docs/modules/modules.json` (module -> file globs, schema unchanged, matched with the code map's
//! `fnmatch`). A function, label or global whose file matches no module is `unowned <path>:<name>`; one whose file
//! matches several is `multi <path>:<name>`. A call edge of the code map index (`ix.calls`, the one `SYMBOLS.tsv` /
//! `CALLS.tsv` come from; no second parser) from module A into a symbol owned by B is `call A->B:<name>` unless
//! `docs/modules/entries.toml` lists the name under B. Edges that touch a symbol without exactly one owner are left to
//! the `unowned` / `multi` keys. Findings go through `ctx.judge_set` into `tests/integ_own_baseline.txt`.

use std::collections::{BTreeMap, BTreeSet};

use codemap::descr;
use codemap::index::{Index, Kind, fnmatch};

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "own";

const HEADER: &str = "ownership (#113, D-arch-18 check 1, #56): `call A->B:sym` is a call from module A to a symbol of B that B does not declare in docs/modules/entries.toml; `unowned path:sym` / `multi path:sym` is a function or global whose file matches no / several modules in docs/modules/modules.json.\n\
A baseline only shrinks: declare the entry or move the call, then delete the row.";

const ENTRIES: &str = "docs/modules/entries.toml";

type Modules = Vec<(String, Vec<String>)>;

/// The modules whose globs match `path`.
fn owners<'a>(path: &str, modules: &'a Modules) -> Vec<&'a str> {
    modules.iter().filter(|(_, g)| g.iter().any(|p| fnmatch(path, p))).map(|(m, _)| m.as_str()).collect()
}

/// module -> declared entry symbols, from `docs/modules/entries.toml` (`module = ["sym", ...]`).
fn entries(root: &std::path::Path) -> Result<BTreeMap<String, BTreeSet<String>>, String> {
    let text = std::fs::read_to_string(root.join(ENTRIES)).map_err(|e| format!("{ENTRIES}: {e}"))?;
    let table: toml::Table = text.parse().map_err(|e| format!("{ENTRIES}: {e}"))?;
    let mut out = BTreeMap::new();
    for (m, v) in table {
        let toml::Value::Array(a) = v else { return Err(format!("{ENTRIES}: {m} is not a list of symbol names")) };
        let mut set = BTreeSet::new();
        for s in a {
            let toml::Value::String(s) = s else { return Err(format!("{ENTRIES}: {m}: an entry that is not a string")) };
            set.insert(s);
        }
        out.insert(m, set);
    }
    Ok(out)
}

/// All findings, key to reason, plus the declaration errors (an entry for an unknown module or an undefined symbol).
fn findings(ix: &Index, modules: &Modules, entries: &BTreeMap<String, BTreeSet<String>>) -> (BTreeMap<String, String>, Vec<String>) {
    let mut out = BTreeMap::new();
    let mut bad = Vec::new();
    let one = |file: &str| -> Option<&str> {
        let o = owners(file, modules);
        (o.len() == 1).then(|| o[0])
    };
    let mut note = |file: &str, name: &str| match owners(file, modules).len() {
        1 => {}
        0 => {
            out.insert(format!("unowned {file}:{name}"), "no module glob matches the file (grandfathered, #113)".to_owned());
        }
        n => {
            out.insert(format!("multi {file}:{name}"), format!("{n} module globs match the file (grandfathered, #113)"));
        }
    };
    for s in ix.symbols.iter().filter(|s| s.kind != Kind::Py) {
        note(&s.file, &s.name);
    }
    for g in &ix.globals {
        note(&g.file, &g.name);
    }
    for (caller, callee) in &ix.calls {
        let (Some(&ci), Some(&ti)) = (ix.by_key.get(caller), ix.by_key.get(callee)) else { continue };
        let (c, t) = (&ix.symbols[ci], &ix.symbols[ti]);
        let (Some(a), Some(b)) = (one(&c.file), one(&t.file)) else { continue };
        if a != b && !entries.get(b).is_some_and(|e| e.contains(&t.name)) {
            out.insert(format!("call {a}->{b}:{}", t.name), format!("{a} calls {b}'s undeclared {} (grandfathered, #113)", t.name));
        }
    }
    for (m, syms) in entries {
        if !modules.iter().any(|(n, _)| n == m) {
            bad.push(format!("{ENTRIES}: {m} is not a module of docs/modules/modules.json"));
            continue;
        }
        for name in syms {
            let defined = ix.symbols.iter().any(|s| s.kind != Kind::Py && s.name == *name && one(&s.file) == Some(m.as_str()));
            if !defined {
                bad.push(format!("{ENTRIES}: {m} declares {name}, which no file of {m} defines"));
            }
        }
    }
    (out, bad)
}

/// Judges the ownership of the tree against the baseline.
#[must_use]
pub fn run(ctx: &Ctx) -> Outcome {
    let modules = match descr::modules(ctx.root()) {
        Ok(m) => m,
        Err(e) => return Outcome::Fail(vec![format!("docs/modules/modules.json: {e}")]),
    };
    let entries = match entries(ctx.root()) {
        Ok(e) => e,
        Err(e) => return Outcome::Fail(vec![e]),
    };
    let ix = match ctx.index() {
        Ok(ix) => ix,
        Err(e) => return Outcome::Fail(vec![format!("code map index: {e}")]),
    };
    let (cur, bad) = findings(ix, &modules, &entries);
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

    const MODS: &str = r#"{"a": ["src/a.c"], "b": ["src/b.c"], "c": ["src/c*.c"], "d": ["src/cx.c"]}"#;
    const A: &str = "void b_entry(void);\nvoid a_fn(void) { b_entry(); }\n";
    const B: &str = "void b_entry(void) { }\nint b_global = 3;\n";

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

    /// A repository with modules a and b, a calling b, baseline written by the check and committed.
    fn repo(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put("docs/modules/modules.json", MODS);
        t.put(ENTRIES, "a = []\nb = []\n");
        t.put("src/a.c", A);
        t.put("src/b.c", B);
        t.put("tests/.keep", "");
        let Outcome::Pass(_) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        t
    }

    fn judge(t: &Tmp) -> Outcome {
        run(&Ctx::new(&t.0, "HEAD", false))
    }

    #[test]
    fn baseline_holds_the_current_cross_call_and_passes() {
        let t = repo("own-clean");
        assert!(matches!(judge(&t), Outcome::Pass(_)));
        let b = std::fs::read_to_string(t.0.join("tests/integ_own_baseline.txt")).unwrap();
        assert!(b.contains("call a->b:b_entry\t"), "{b}");
        let rows: Vec<&str> = b.lines().filter(|l| !l.starts_with('#')).collect();
        assert_eq!(rows.len(), 1, "one row, no unowned or multi: {b}");
    }

    #[test]
    fn new_cross_module_call_fails_and_declaring_it_passes() {
        let t = repo("own-call");
        t.put("src/a.c", &format!("{A}void b2(void);\nvoid a_two(void) {{ b2(); }}\n"));
        t.put("src/b.c", &format!("{B}void b2(void) {{ }}\n"));
        let Outcome::Fail(f) = judge(&t) else { panic!("a new cross-module call must FAIL") };
        assert!(f.iter().any(|l| l.contains("new key call a->b:b2")), "{f:?}");
        t.put(ENTRIES, "a = []\nb = [\"b2\"]\n");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "declared in b's entries: {:?}", judge(&t));
    }

    #[test]
    fn same_module_call_is_free() {
        let t = repo("own-same");
        t.put("src/a.c", &format!("{A}void a2(void) {{ }}\nvoid a3(void) {{ a2(); }}\n"));
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
    }

    #[test]
    fn unowned_new_file_fails() {
        let t = repo("own-unowned");
        t.put("src/zz.c", "int zz_global = 1;\nvoid zz_fn(void) { }\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("an unowned file must FAIL") };
        assert!(f.iter().any(|l| l.contains("new key unowned src/zz.c:zz_fn")), "{f:?}");
        assert!(f.iter().any(|l| l.contains("new key unowned src/zz.c:zz_global")), "{f:?}");
    }

    #[test]
    fn overlapping_globs_are_multi() {
        let t = repo("own-multi");
        t.put("src/cx.c", "void cx_fn(void) { }\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("a file with two owners must FAIL") };
        assert!(f.iter().any(|l| l.contains("new key multi src/cx.c:cx_fn")), "{f:?}");
    }

    #[test]
    fn bad_declarations_fail() {
        let t = repo("own-bad");
        t.put(ENTRIES, "a = []\nb = [\"nosuch\"]\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("an undefined entry must FAIL") };
        assert!(f.iter().any(|l| l.contains("declares nosuch")), "{f:?}");
        t.put(ENTRIES, "zzz = []\n");
        assert!(matches!(judge(&t), Outcome::Fail(_)), "unknown module");
        t.put(ENTRIES, "a = \"x\"\n");
        assert!(matches!(judge(&t), Outcome::Fail(_)), "not a list");
    }
}
