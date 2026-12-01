//! Integration check `dup` (#115, slice of #56, D-arch-18 check 2): the same logic is not written twice.
//!
//! Every function and asm label of the code map index (`ix.symbols`, the index `own` shares; Python tools excluded)
//! that has a body is hashed by `codemap::reports::normalized_body` (comments and spacing dropped, string and char
//! literals kept whole: `"hello world"` and `"helloworld"` differ). A body shorter than `MIN_BODY` normalised bytes
//! is a stub (`return 0;`, a getter) and is not compared: two of those are not the same logic, just the same
//! one-liner. The rest are grouped by a hash of the body and the parameter types; a group of two or more distinct `path:name` members is the key
//! `dup <hash8> <path:name>,<path:name>,...` (members sorted, no line numbers, so a shifted line is not a finding).
//! This is the rule that was frag's `exact_duplicate` (#115 folded it here): it now covers the whole tree and is
//! baselined, `tests/integ_dup_baseline.txt`, instead of looking only at what a change adds.

use std::collections::{BTreeMap, BTreeSet};

use codemap::index::{Index, Kind, Sym};
use codemap::reports::normalized_body;
use sha2::{Digest, Sha256};

use super::{Ctx, Outcome, dead};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "dup";

/// The object-byte half (#121) judges against its own baseline, `tests/integ_dupbin_baseline.txt`: the source-level
/// baseline already exists at the merge base, and a baseline never grows, so a second class of rows needs a file of its
/// own (a new file is a first write). Same check, same row, one `dup` finding list to read.
pub const BIN_NAME: &str = "dupbin";

/// Smallest function (bytes of its `.text.<name>` section) the object-byte half compares. Measured on main (#121,
/// release analysis objects, relocations zeroed): the equal-byte groups are 1, 5 and 12 bytes (`ret`, a one-load getter, an
/// unlink of another list: same bytes, other data) and then 15, 18, 22 and 63; 14 drops the stubs and keeps every group
/// that is code.
pub const MIN_FN: usize = 14;

/// Smallest normalised body (bytes of `normalized_body`, braces included) that is compared. 20 skips `{ }`,
/// `{ return 0 ; }` and one-token getters but keeps a one-line `min` / `max` / clamp (25-30); measured on main (#115),
/// the groups are the same at 1 and 20, and none survive 40.
pub const MIN_BODY: usize = 20;

fn header() -> String {
    format!(
        "duplicates (#115, D-arch-18 check 2, #56): `dup <hash8> <path:name>,...` is a group of functions or asm labels whose normalised bodies (comments and spacing dropped, literals kept) are identical and at least {MIN_BODY} bytes long.\n\
A baseline only shrinks: share the code (one copy, the others call it), then delete the row."
    )
}

/// `u32 a, u32 *b` -> `u32,u32*`: the parameter types of a C signature (each parameter minus its trailing name,
/// spaces dropped; a parameter that is only a name keeps it). Empty when the signature has no parentheses.
fn param_types(sig: &str) -> String {
    let (Some(open), Some(close)) = (sig.find('('), sig.rfind(')')) else { return String::new() };
    if close <= open {
        return String::new();
    }
    sig[open + 1..close]
        .split(',')
        .map(|p| {
            let p = p.trim();
            let t = p.trim_end_matches(|c: char| c.is_alphanumeric() || c == '_').trim_end();
            (if t.is_empty() { p } else { t }).replace(' ', "")
        })
        .collect::<Vec<_>>()
        .join(",")
}

/// The hash of a symbol's normalised body and parameter types, None for a stub. The types are part of the identity:
/// `a < b ? a : b` over floats and over u32 is not one piece of logic (frag's old rule compared them too). An asm
/// label's body starts with its own `name:` line, which is dropped: the same code under two names is the same logic.
fn hash(s: &Sym) -> Option<[u8; 32]> {
    let body = normalized_body(s);
    let body = if s.kind == Kind::Label { body.strip_prefix(&format!("{} :", s.name)).unwrap_or(&body).trim_start() } else { &body };
    (body.len() >= MIN_BODY).then(|| Sha256::digest(format!("{}\n{body}", param_types(&s.signature)).as_bytes()).into())
}

/// All findings, key to reason: one per group of two or more distinct members with the same body; and the function
/// names of each group (what the object-byte half leaves out: the same code is reported once).
fn findings(ix: &Index) -> (BTreeMap<String, String>, Vec<BTreeSet<String>>) {
    let mut groups: BTreeMap<[u8; 32], BTreeSet<String>> = BTreeMap::new();
    for s in ix.symbols.iter().filter(|s| s.kind != Kind::Py) {
        if let Some(h) = hash(s) {
            groups.entry(h).or_default().insert(format!("{}:{}", s.file, s.name));
        }
    }
    let dups: Vec<([u8; 32], BTreeSet<String>)> = groups.into_iter().filter(|(_, m)| m.len() > 1).collect();
    let names = dups.iter().map(|(_, m)| m.iter().map(|k| k.rsplit_once(':').map_or(k.as_str(), |x| x.1).to_owned()).collect()).collect();
    let rows = dups
        .into_iter()
        .map(|(h, m)| {
            let why = format!("{} copies of one body: share it (grandfathered, #115)", m.len());
            (format!("dup {:02x}{:02x}{:02x}{:02x} {}", h[0], h[1], h[2], h[3], m.into_iter().collect::<Vec<_>>().join(",")), why)
        })
        .collect();
    (rows, names)
}

fn bin_header() -> String {
    format!(
        "duplicate function bytes (#121, D-arch-18 check 2, #56): `dupbin <name>,<name>,...` is a group of functions whose compiled bytes are identical in the analysis objects (relocations zeroed, string and float constants kept, at least {MIN_FN} bytes), in a pair the source-level `dup` does not already name.\n\
Share the code (one copy, the others call it), then delete the row. A baseline only shrinks."
    )
}

/// One flavour's `hash bytes name` lines: hash to (bytes, names), the groups of two or more distinct names only.
fn bin_groups(text: &str) -> Result<BTreeMap<String, (usize, BTreeSet<String>)>, String> {
    let mut by: BTreeMap<String, (usize, BTreeSet<String>)> = BTreeMap::new();
    for l in text.lines().filter(|l| !l.trim().is_empty()) {
        let f: Vec<&str> = l.split_whitespace().collect();
        let [h, n, name] = f[..] else { return Err(format!("bad line {l:?}: want `hash bytes name`")) };
        let n: usize = n.parse().map_err(|_| format!("bad size in {l:?}"))?;
        if n >= MIN_FN {
            by.entry(h.to_owned()).or_insert((n, BTreeSet::new())).1.insert(name.to_owned());
        }
    }
    by.retain(|_, (_, m)| m.len() > 1);
    Ok(by)
}

/// The object-byte findings of the three `builds/analysis/<flavour>.fnhash.txt` lists, key to reason; `Ok(None)` when
/// none exists (the analysis rows did not run). A group whose names all belong to one source-level group is left out.
fn bin_findings(root: &std::path::Path, covered: &[BTreeSet<String>]) -> Result<Option<BTreeMap<String, String>>, String> {
    let mut groups: BTreeMap<BTreeSet<String>, (usize, Vec<&str>)> = BTreeMap::new();
    let mut missing = Vec::new();
    for f in dead::FLAVOURS {
        let p = root.join(dead::ANALYSIS_DIR).join(format!("{f}.fnhash.txt"));
        match std::fs::read_to_string(&p) {
            Ok(t) => {
                for (_, (n, names)) in bin_groups(&t).map_err(|e| format!("{}: {e}", p.display()))? {
                    groups.entry(names).or_insert((n, Vec::new())).1.push(f);
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => missing.push(f),
            Err(e) => return Err(format!("{}: {e}", p.display())),
        }
    }
    match missing.len() {
        0 => {}
        n if n == dead::FLAVOURS.len() => return Ok(None),
        _ => return Err(format!("{}: no fnhash list for {} (the analysis row did not run)", dead::ANALYSIS_DIR, missing.join(", "))),
    }
    Ok(Some(
        groups
            .into_iter()
            .filter(|(names, _)| !covered.iter().any(|c| names.is_subset(c)))
            .map(|(names, (n, fl))| {
                let why = format!("{} functions of {n} identical bytes in {}: share it (grandfathered, #121)", names.len(), fl.join(","));
                (format!("{BIN_NAME} {}", names.into_iter().collect::<Vec<_>>().join(",")), why)
            })
            .collect(),
    ))
}

/// Judges the duplicates of the tree against the baseline.
#[must_use]
pub fn run(ctx: &Ctx) -> Outcome {
    match ctx.index() {
        Ok(ix) => {
            let (rows, covered) = findings(ix);
            let src = ctx.judge_set(NAME, &header(), &rows);
            let bin = match if ctx.analysis_off() { Ok(None) } else { bin_findings(ctx.root(), &covered) } {
                Ok(Some(b)) => ctx.judge_set(BIN_NAME, &bin_header(), &b),
                Ok(None) => Outcome::Pass(if ctx.analysis_off() {
                    "dupbin not judged: --no-analysis (gate --static), the fnhash lists need a build".to_owned()
                } else {
                    "dupbin not judged: no analysis lists (the analysis rows did not run)".to_owned()
                }),
                Err(e) => Outcome::Fail(vec![e]),
            };
            match (src, bin) {
                (Outcome::Pass(a), Outcome::Pass(b)) => Outcome::Pass(format!("{a}; {b}")),
                (Outcome::Fail(mut a), Outcome::Fail(b)) => {
                    a.extend(b);
                    Outcome::Fail(a)
                }
                (Outcome::Fail(a), _) | (_, Outcome::Fail(a)) => Outcome::Fail(a),
                (o, _) => o,
            }
        }
        Err(e) => Outcome::Fail(vec![format!("code map index: {e}")]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;
    use std::process::{Command, Stdio};

    /// 150 statements: far past `MIN_BODY` (the old frag test's long body).
    fn long() -> String {
        (0..150).map(|i| format!("x += {i};")).collect::<Vec<_>>().join(" ")
    }

    const OLD: &str = "int old_clamp(int x) { return x < 0 ? 0 : x; }\nint old_plus(int x) { return x + 1; }\n";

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

    /// A repository whose `src/core.c` is `src`, baseline written by the check and committed.
    fn repo(tag: &str, src: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put("src/core.c", src);
        t.put("tests/.keep", "");
        let Outcome::Pass(_) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        t
    }

    fn judge(t: &Tmp) -> Outcome {
        run(&Ctx::new(&t.0, "HEAD", false))
    }

    fn rows(t: &Tmp) -> Vec<String> {
        let b = std::fs::read_to_string(t.0.join("tests/integ_dup_baseline.txt")).unwrap();
        b.lines().filter(|l| !l.starts_with('#')).map(str::to_owned).collect()
    }

    #[test]
    fn stubs_and_distinct_bodies_are_not_duplicates() {
        // old_clamp / old_plus differ; two identical short bodies are stubs and are not compared
        let t = repo("dup-stub", &format!("{OLD}int stub_a(void) {{ return 7; }}\nint stub_b(void) {{ return 7; }}\n"));
        assert_eq!(rows(&t).len(), 0, "{:?}", rows(&t));
        assert!(matches!(judge(&t), Outcome::Pass(_)));
    }

    #[test]
    fn duplicates_fail_across_comments_spacing_and_long_bodies() {
        let l = long();
        let t = repo("dup-new", &format!("{OLD}int old_long(int x) {{ {l} return x; }}\n"));
        assert_eq!(rows(&t).len(), 0);
        // the same logic under another name, with a comment and other spacing, in a second file
        let l2 = l.replace(' ', "\n  ");
        t.put("src/other.c", &format!("int new_long(int x) {{ /* copy */ {l2} // tail\n return x; }}\n"));
        let Outcome::Fail(f) = judge(&t) else { panic!("a new duplicate must FAIL") };
        assert!(f.iter().any(|m| m.contains("new key dup ") && m.contains("src/core.c:old_long,src/other.c:new_long")), "{f:?}");
        // in one file too; another parameter name is another body, so only the identical one is a duplicate
        t.put("src/other.c", "");
        t.put("src/core.c", &format!("{OLD}int old_long(int x) {{ {l} return x; }}\nint again(int y) {{ {l} return y; }}\n"));
        assert!(matches!(judge(&t), Outcome::Pass(_)), "different parameter name");
        t.put("src/core.c", &format!("{OLD}int old_long(int x) {{ {l} return x; }}\nint again(int x) {{ {l}   return x; }}\n"));
        let Outcome::Fail(f) = judge(&t) else { panic!("a duplicate in one file must FAIL") };
        assert!(f.iter().any(|m| m.contains("src/core.c:again,src/core.c:old_long")), "{f:?}");
    }

    #[test]
    fn same_body_over_other_parameter_types_is_not_a_duplicate() {
        let t = repo(
            "dup-types",
            "static float minf(float a, float b) { return a < b ? a : b; }\nstatic unsigned min_u(unsigned a, unsigned b) { return a < b ? a : b; }\n",
        );
        assert_eq!(rows(&t).len(), 0, "{:?}", rows(&t));
        t.put("src/core.c", "static unsigned min_a(unsigned a, unsigned b) { return a < b ? a : b; }\nstatic unsigned min_b(unsigned lo, unsigned hi) { return lo < hi ? lo : hi; }\nstatic unsigned min_c(unsigned a, unsigned b) { return a < b ? a : b; }\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("the same types and body must FAIL") };
        assert!(f.iter().any(|m| m.contains("src/core.c:min_a,src/core.c:min_c")), "{f:?}");
    }

    #[test]
    fn a_changed_function_can_introduce_a_duplicate() {
        let l = long();
        let t = repo("dup-changed", &format!("int one(int x) {{ {l} return x; }}\nint two(int x) {{ {l} return x + 1; }}\n"));
        assert_eq!(rows(&t).len(), 0);
        t.put("src/core.c", &format!("int one(int x) {{ {l} return x; }}\nint two(int x) {{ {l} return x; }}\n"));
        assert!(matches!(judge(&t), Outcome::Fail(_)), "the edit makes two identical");
    }

    #[test]
    fn literals_stay_distinct() {
        let pad = long();
        let f = |a: &str, b: &str| {
            format!("int first(int x) {{ {pad} return consume(\"{a}\"); }}\nint second(int x) {{ {pad} return consume(\"{b}\"); }}\n")
        };
        let t = repo("dup-lit", &f("hello world", "helloworld"));
        assert_eq!(rows(&t).len(), 0, "{:?}", rows(&t));
        t.put("src/core.c", &f("hello world", "hello world"));
        assert!(matches!(judge(&t), Outcome::Fail(_)));
    }

    #[test]
    fn baselined_duplicates_pass_and_a_shifted_line_is_free() {
        let l = long();
        let src = format!("int a(int x) {{ {l} return x; }}\nint b(int x) {{ {l} return x; }}\n");
        let t = repo("dup-old", &src);
        let r = rows(&t);
        assert_eq!(r.len(), 1, "{r:?}");
        assert!(r[0].contains(" src/core.c:a,src/core.c:b\t"), "{r:?}");
        assert!(matches!(judge(&t), Outcome::Pass(_)));
        t.put("src/core.c", &format!("\n\n/* Shift only. */\n{src}"));
        assert!(matches!(judge(&t), Outcome::Pass(_)), "no line number in the key");
    }

    #[test]
    fn removing_a_duplicate_fails_as_stale_until_the_row_goes() {
        let l = long();
        let t = repo("dup-stale", &format!("int a(int x) {{ {l} return x; }}\nint b(int x) {{ {l} return x; }}\n"));
        t.put("src/core.c", &format!("int a(int x) {{ {l} return x; }}\nint b(int x) {{ {l} return x + 1; }}\n"));
        let Outcome::Fail(f) = judge(&t) else { panic!("a removed duplicate leaves a stale key") };
        assert!(f.iter().any(|m| m.contains("stale key dup ")), "{f:?}");
    }

    #[test]
    fn asm_labels_are_compared_too() {
        let body = "    mov eax, 1\n    add eax, ebx\n    shl eax, 2\n    xor ecx, ecx\n    mov edx, [ebp+8]\n    add edx, eax\n    mov [ebp+12], edx\n    ret\n";
        let t = repo("dup-asm", OLD);
        t.put("src/x.asm", &format!("la:\n{body}lb:\n{body}"));
        let Outcome::Fail(f) = judge(&t) else { panic!("duplicate asm labels must FAIL") };
        assert!(f.iter().any(|m| m.contains("src/x.asm:la,src/x.asm:lb")), "{f:?}");
    }

    /// The `fnhash` lists of a tree built from real objects: `src` compiled with the build's flags, the same list
    /// written for the three flavours (the analysis row writes one per flavour).
    fn put_hashes(t: &Tmp, tag: &str, src: &str) {
        let dir = std::env::temp_dir().join(format!("dupbin-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("t.c"), src).unwrap();
        let tc = build::cmod::Toolchain::from_env();
        let out = Command::new(&tc.cc)
            .args(tc.cflags(None))
            .args(["-ffunction-sections", "-fno-inline", "-fno-ipa-icf", "-fno-ipa-cp", "-c"])
            .arg(dir.join("t.c"))
            .arg("-o")
            .arg(dir.join("t.o"))
            .output()
            .unwrap();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        let lines = build::elfhash::dir_hashes(&dir.to_string_lossy()).unwrap().join("\n");
        let _ = std::fs::remove_dir_all(&dir);
        for f in dead::FLAVOURS {
            t.put(&format!("builds/analysis/{f}.fnhash.txt"), &format!("{lines}\n"));
        }
    }

    fn bin_rows(t: &Tmp) -> Vec<String> {
        let b = std::fs::read_to_string(t.0.join("tests/integ_dupbin_baseline.txt")).unwrap();
        b.lines().filter(|l| !l.starts_with('#')).map(str::to_owned).collect()
    }

    /// Two functions of other source and the same bytes (calls to other targets), and an odd one out.
    const CALLS: &str = "extern int foo(int); extern int bar(int);\n\
        int a_one(int x) { int y = foo(x + 1); return y * 3 + x + 5; }\n\
        int b_two(int x) { int y = bar(x + 1); return y * 3 + x + 5; }\n\
        int c_odd(int x) { int y = foo(x + 1); return y * 9 + x + 5; }\n";

    #[test]
    fn same_object_bytes_are_a_finding_baselined_and_gone_when_fixed() {
        let t = Tmp::new("dupbin-obj");
        git(&t, &["init", "-q"]);
        t.put("src/core.c", CALLS);
        t.put("tests/.keep", "");
        put_hashes(&t, "a", CALLS);
        let Outcome::Pass(_) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        let r = bin_rows(&t);
        assert_eq!(r.len(), 1, "{r:?}");
        assert!(r[0].starts_with("dupbin a_one,b_two\t"), "{r:?}");
        assert!(r[0].contains("in release,telem,ptagent"), "{r:?}");
        git(&t, &["add", "-A"]);
        git(&t, &["commit", "-q", "-m", "base"]);
        assert!(matches!(judge(&t), Outcome::Pass(_)));
        // a third copy is a new key
        let more = format!("{CALLS}int d_three(int x) {{ int y = foo(x + 1); return y * 3 + x + 5; }}\n");
        put_hashes(&t, "b", &more);
        let Outcome::Fail(f) = judge(&t) else { panic!("a bigger group is a new key") };
        assert!(f.iter().any(|m| m.contains("new key dupbin a_one,b_two,d_three")), "{f:?}");
        // fixed: the row is stale until deleted
        put_hashes(&t, "c", "int a_one(int x) { return x; }\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("a fixed duplicate leaves a stale key") };
        assert!(f.iter().any(|m| m.contains("stale key dupbin a_one,b_two")), "{f:?}");
    }

    #[test]
    fn a_pair_the_source_check_names_is_reported_once_and_stubs_are_skipped() {
        let l = long();
        let body = format!(
            "int a(int x) {{ {l} return x; }}\nint b(int x) {{ {l} return x; }}\nint s1(void) {{ return 7; }}\nint s2(void) {{ return 7; }}\n"
        );
        let t = Tmp::new("dupbin-cover");
        git(&t, &["init", "-q"]);
        t.put("src/core.c", &body);
        t.put("tests/.keep", "");
        put_hashes(&t, "d", &body);
        let Outcome::Pass(_) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("first write") };
        assert_eq!(rows(&t).len(), 1, "the source-level group");
        assert!(!t.0.join("tests/integ_dupbin_baseline.txt").exists() || bin_rows(&t).is_empty(), "{:?}", bin_rows(&t));
    }

    #[test]
    fn no_analysis_lists_leaves_the_object_half_unjudged_and_a_partial_set_fails() {
        let t = repo("dupbin-none", OLD);
        let Outcome::Pass(n) = judge(&t) else { panic!("no lists is not a failure") };
        assert!(n.contains("dupbin not judged"), "{n}");
        t.put("builds/analysis/release.fnhash.txt", "0123456789abcdef 20 f\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("some lists but not all must FAIL") };
        assert!(f.iter().any(|m| m.contains("no fnhash list for telem, ptagent")), "{f:?}");
    }

    /// #202: `--no-analysis` never reads a list: a stale partial set neither fails nor is judged, and a full stale set
    /// that holds a duplicate group (which the normal path would FAIL on) passes as "not judged".
    #[test]
    fn no_analysis_ignores_stale_fnhash_lists() {
        let t = repo("dupbin-static", OLD);
        t.put("builds/analysis/release.fnhash.txt", "0123456789abcdef 20 f\n");
        assert!(matches!(judge(&t), Outcome::Fail(_)), "the normal path judges the partial stale set");
        let off = || run(&Ctx::new(&t.0, "HEAD", false).no_analysis(true));
        let Outcome::Pass(n) = off() else { panic!("a stale partial list must not fail --no-analysis") };
        assert!(n.contains("dupbin not judged: --no-analysis"), "{n}");
        for f in dead::FLAVOURS {
            t.put(&format!("builds/analysis/{f}.fnhash.txt"), "0123456789abcdef 20 f\n0123456789abcdef 20 g\n");
        }
        assert!(matches!(judge(&t), Outcome::Fail(_)), "the normal path judges the stale duplicate group");
        assert!(matches!(off(), Outcome::Pass(n) if n.contains("not judged")), "--no-analysis does not read it");
    }
}
