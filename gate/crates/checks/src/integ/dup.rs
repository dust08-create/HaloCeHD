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

use super::{Ctx, Outcome};

/// The check's name (its baseline file and its row).
pub const NAME: &str = "dup";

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

/// All findings, key to reason: one per group of two or more distinct members with the same body.
fn findings(ix: &Index) -> BTreeMap<String, String> {
    let mut groups: BTreeMap<[u8; 32], BTreeSet<String>> = BTreeMap::new();
    for s in ix.symbols.iter().filter(|s| s.kind != Kind::Py) {
        if let Some(h) = hash(s) {
            groups.entry(h).or_default().insert(format!("{}:{}", s.file, s.name));
        }
    }
    groups
        .into_iter()
        .filter(|(_, m)| m.len() > 1)
        .map(|(h, m)| {
            let why = format!("{} copies of one body: share it (grandfathered, #115)", m.len());
            (format!("dup {:02x}{:02x}{:02x}{:02x} {}", h[0], h[1], h[2], h[3], m.into_iter().collect::<Vec<_>>().join(",")), why)
        })
        .collect()
}

/// Judges the duplicates of the tree against the baseline.
#[must_use]
pub fn run(ctx: &Ctx) -> Outcome {
    match ctx.index() {
        Ok(ix) => ctx.judge_set(NAME, &header(), &findings(ix)),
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
}
