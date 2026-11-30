//! Integration check `asm` (#109, slice of #56, D-arch-18 check 6): the assembly is frozen. Per `*.asm` / `*.inc` file
//! under `src/` (recursively) the count of non-blank, non-comment lines never grows, and the global labels (a name
//! ending in `:`, indented or not, not `.local`) are baselined: a new label FAILs. Macro-generated and colon-less
//! labels are covered by the line count only. Both go through `ctx.judge_counts` into one baseline,
//! `tests/integ_asm_baseline.txt`: a key `lines <path from the repo root>` counts lines, a key `label <name>` is 1. A shrink
//! passes only with the baseline lowered in the same change (the S0 rules in `baseline`).

use std::collections::BTreeMap;

use super::{Ctx, Outcome};
use crate::util::re;

/// The check's name (its baseline file and its row).
pub const NAME: &str = "asm";

const HEADER: &str = "asm frozen (#109, D-arch-18 check 6): `lines <path>` is the count of non-blank, non-comment lines, `label <name>` a global label.\n\
A baseline only shrinks: lower a count or delete a row in the change that removes the asm.";

/// The counts of one asm source: (code lines, global labels).
fn scan(text: &str) -> (u64, Vec<String>) {
    let mut lines = 0;
    let mut labels = Vec::new();
    for l in text.lines() {
        let t = l.trim();
        if t.is_empty() || t.starts_with(';') {
            continue;
        }
        lines += 1;
        if let Some(c) = re!(r"^\s*([A-Za-z_@$?][A-Za-z0-9_@$?#~]*):").captures(l) {
            labels.push(c[1].to_owned());
        }
    }
    (lines, labels)
}

/// The asm sources (`*.asm`, `*.inc`) under `dir`, recursively, as paths relative to `root` with `/`.
fn walk(root: &std::path::Path, dir: &std::path::Path, out: &mut Vec<String>) -> Result<(), String> {
    let rd = match std::fs::read_dir(dir) {
        Ok(rd) => rd,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(format!("{}: {e}", dir.display())),
    };
    for ent in rd {
        let p = ent.map_err(|e| format!("{}: {e}", dir.display()))?.path();
        if p.is_dir() {
            walk(root, &p, out)?;
        } else if p.extension().is_some_and(|x| x == "asm" || x == "inc") {
            let rel = p.strip_prefix(root).unwrap_or(&p);
            out.push(rel.components().map(|c| c.as_os_str().to_string_lossy().into_owned()).collect::<Vec<_>>().join("/"));
        }
    }
    Ok(())
}

/// Every asm source under `src/` as `lines <path>` / `label <name>` keys.
fn current(root: &std::path::Path) -> Result<BTreeMap<String, u64>, String> {
    let mut files = Vec::new();
    walk(root, &root.join("src"), &mut files)?;
    let mut out = BTreeMap::new();
    for rel in files {
        let text = std::fs::read(root.join(&rel)).map_err(|e| format!("{rel}: {e}"))?;
        let (n, labels) = scan(&String::from_utf8_lossy(&text));
        if n > 0 {
            out.insert(format!("lines {rel}"), n);
        }
        for l in labels {
            out.insert(format!("label {l}"), 1);
        }
    }
    Ok(out)
}
/// Judges the asm sources against the baseline.
#[must_use]
pub fn run(ctx: &Ctx) -> Outcome {
    match current(ctx.root()) {
        Ok(cur) => ctx.judge_counts(NAME, HEADER, &cur),
        Err(e) => Outcome::Fail(vec![e]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::Tmp;
    use std::process::{Command, Stdio};

    const SRC: &str = "; comment\n\nfoo:\n    mov eax, 1\n.local:\n    ret\nbar: nop\n  baz:\n";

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

    /// A repository with asm `SRC` whose baseline was written by the check itself and committed.
    fn repo(tag: &str) -> Tmp {
        let t = Tmp::new(tag);
        git(&t, &["init", "-q"]);
        t.put("src/asm/10_a.asm", SRC);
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
    fn scan_counts_code_lines_and_global_labels() {
        let (n, l) = scan(SRC);
        assert_eq!(n, 6, "comment and blank skipped, local and inline-label lines counted");
        assert_eq!(l, ["foo", "bar", "baz"], ".local is not global, an indented label is keyed");
    }

    #[test]
    fn unchanged_passes_and_baseline_has_the_rows() {
        let t = repo("asm-clean");
        assert!(matches!(judge(&t), Outcome::Pass(_)));
        let b = std::fs::read_to_string(t.0.join("tests/integ_asm_baseline.txt")).unwrap();
        assert!(b.contains("lines src/asm/10_a.asm\t6\n") && b.contains("label foo\t1\n") && b.contains("label baz\t1\n"), "{b}");
    }

    #[test]
    fn new_label_fails() {
        let t = repo("asm-label");
        t.put("src/asm/10_a.asm", &format!("{SRC}baz:\n"));
        let Outcome::Fail(f) = judge(&t) else { panic!("a new label must FAIL") };
        assert!(f.iter().any(|l| l.contains("new key label baz")), "{f:?}");
    }

    #[test]
    fn grown_file_fails() {
        let t = repo("asm-grown");
        t.put("src/asm/10_a.asm", &format!("{SRC}    nop\n"));
        let Outcome::Fail(f) = judge(&t) else { panic!("a grown file must FAIL") };
        assert!(f.iter().any(|l| l.contains("lines src/asm/10_a.asm grew to 7, baseline 6")), "{f:?}");
        // a new asm file is a new key too
        t.put("src/asm/10_a.asm", SRC);
        t.put("src/asm/11_b.asm", "    nop\n");
        assert!(matches!(judge(&t), Outcome::Fail(_)));
    }

    #[test]
    fn new_asm_in_a_subdirectory_fails() {
        let t = repo("asm-subdir");
        t.put("src/dev/70_new.asm", "    nop\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("a new nested .asm must FAIL") };
        assert!(f.iter().any(|l| l.contains("new key lines src/dev/70_new.asm")), "{f:?}");
        std::fs::remove_file(t.0.join("src/dev/70_new.asm")).unwrap();
        t.put("src/stock/x.inc", "    nop\n");
        assert!(matches!(judge(&t), Outcome::Fail(_)), ".inc counts too");
    }

    #[test]
    fn shrink_passes_with_the_baseline_lowered() {
        let t = repo("asm-shrink");
        // remove `bar:` (a label and a line); the baseline still says 5 and bar: FAIL until lowered
        t.put("src/asm/10_a.asm", "; comment\n\nfoo:\n    mov eax, 1\n.local:\n    ret\n  baz:\n");
        let Outcome::Fail(f) = judge(&t) else { panic!("an unlowered baseline must FAIL") };
        assert!(f.iter().any(|l| l.contains("lower the line")) && f.iter().any(|l| l.contains("stale key label bar")), "{f:?}");
        // --write-baseline lowers it, and then the shrink passes against the merge-base copy
        let Outcome::Pass(w) = run(&Ctx::new(&t.0, "HEAD", true)) else { panic!("shrink write") };
        assert!(w.contains("wrote"), "{w}");
        assert!(matches!(judge(&t), Outcome::Pass(_)), "{:?}", judge(&t));
    }
}
