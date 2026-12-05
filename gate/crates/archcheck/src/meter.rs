//! meter - the profiling module's gate check (#317 S0 = #326, D-arch-86, D-arch-93, D-arch-94), in WARN mode.
//!
//! Every `rdtsc` / `rdpmc` / `wrmsr` site (also `__builtin_ia32_rdtsc`, `__builtin_ia32_rdpmc`, `__rdtsc`) under `src/` outside the profiling module (`src/pf.h`, `src/pf_q.h`) is listed, and so is every literal
//! `733` (the old 733 MHz assumption: the measured rate is `pf_tsc_us`, D-arch-94). `gate/meter_exceptions.tsv` is the exception list of today's files,
//! `path<TAB>class<TAB>sites`, class `asm-only` (a frozen asm file, left until its C migration, D-arch-93 q1), `c` (a C file whose meter moves in a later
//! slice of #317) or `clock` (a plain clock: pacing, limiter, timeout, capture stamp; exempt from the meter rule but to move to `pf_now()`, D-arch-93 q5).
//! A file that is not on the list, or a file with more sites than its line says, or a line with no site left, is a WARNING. WARN mode never fails the
//! gate; the list only shrinks, and the slice that empties it turns the warnings into failures.

use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::path::Path;

use crate::Report;
use crate::util::{read_text, rel_of, walk_src};

/// The exception list, relative to the repository root.
pub const EXCEPTIONS: &str = "gate/meter_exceptions.tsv";
/// The files of the profiling module: the only C home of the counters.
const MODULE: [&str; 2] = ["src/pf.h", "src/pf_q.h"];
const WORDS: [&str; 6] = ["rdtsc", "rdpmc", "wrmsr", "__builtin_ia32_rdtsc", "__builtin_ia32_rdpmc", "__rdtsc"];
const CLASSES: [&str; 3] = ["asm-only", "c", "clock"];

fn word(c: char) -> bool {
    c == '_' || c.is_ascii_alphanumeric()
}

/// `text` without comments: `/* */` and `//` in C files, `;` to the end of the line in assembly. Line numbers are kept (a block comment keeps its newlines).
fn strip(text: &str, asm: bool) -> Vec<String> {
    let mut out = Vec::new();
    let mut block = false;
    for line in text.lines() {
        let c: Vec<char> = line.chars().collect();
        let mut s = String::new();
        let mut i = 0;
        while i < c.len() {
            if block {
                if c[i] == '*' && c.get(i + 1) == Some(&'/') {
                    block = false;
                    i += 1;
                }
            } else if asm {
                if c[i] == ';' {
                    break;
                }
                s.push(c[i]);
            } else if c[i] == '/' && c.get(i + 1) == Some(&'*') {
                block = true;
                i += 1;
            } else if c[i] == '/' && c.get(i + 1) == Some(&'/') {
                break;
            } else {
                s.push(c[i]);
            }
            i += 1;
        }
        out.push(s);
    }
    out
}

/// Occurrences of `needle` in `line` as a whole word (no letter, digit or underscore on either side).
fn count_word(line: &str, needle: &str) -> usize {
    let low = line.to_ascii_lowercase();
    let mut n = 0;
    let mut from = 0;
    while let Some(k) = low[from..].find(needle) {
        let at = from + k;
        let before = low[..at].chars().next_back();
        let after = low[at + needle.len()..].chars().next();
        if !before.is_some_and(word) && !after.is_some_and(word) {
            n += 1;
        }
        from = at + needle.len();
    }
    n
}

/// Occurrences of the literal `733` / `733u` (a decimal number: no digit, letter, underscore or `.` before it, none after the optional `u`).
fn count_733(line: &str) -> usize {
    let mut n = 0;
    let mut from = 0;
    while let Some(k) = line[from..].find("733") {
        let at = from + k;
        let before = line[..at].chars().next_back();
        let mut rest = line[at + 3..].chars();
        let mut after = rest.next();
        if matches!(after, Some('u' | 'U')) {
            after = rest.next();
        }
        if !before.is_some_and(|c| word(c) || c == '.') && !after.is_some_and(|c| word(c) || c == '.') {
            n += 1;
        }
        from = at + 3;
    }
    n
}

/// What the scan found: sites per file, and the lines with a 733 literal.
#[derive(Debug, Default)]
pub struct Scan {
    pub sites: BTreeMap<String, usize>,
    pub k733: Vec<String>,
}

#[must_use]
pub fn scan(root: &Path) -> Scan {
    let mut sc = Scan::default();
    for p in walk_src(root, &[".c", ".h", ".asm", ".inc"]) {
        let rel = rel_of(&p, root);
        if MODULE.contains(&rel.as_str()) {
            continue;
        }
        let Ok(text) = read_text(&p) else { continue };
        let asm = Path::new(&rel).extension().is_some_and(|e| e == "asm" || e == "inc");
        let mut sites = 0;
        for (no, line) in strip(&text, asm).iter().enumerate() {
            sites += WORDS.iter().map(|w| count_word(line, w)).sum::<usize>();
            if count_733(line) > 0 {
                sc.k733.push(format!("{rel}:{}", no + 1));
            }
        }
        if sites > 0 {
            sc.sites.insert(rel, sites);
        }
    }
    sc
}

/// The exception list: path -> (class, sites). A line that does not parse is returned as an error text.
fn load(root: &Path) -> (BTreeMap<String, (String, usize)>, Vec<String>) {
    let mut list = BTreeMap::new();
    let mut bad = Vec::new();
    let text = read_text(&root.join(EXCEPTIONS)).unwrap_or_default();
    for (i, line) in text.lines().enumerate() {
        let l = line.trim();
        if l.is_empty() || l.starts_with('#') {
            continue;
        }
        let f: Vec<&str> = l.split('\t').collect();
        match (f.as_slice(), f.get(2).and_then(|n| n.trim().parse::<usize>().ok())) {
            ([path, class, _], Some(n)) if CLASSES.contains(class) => {
                list.insert((*path).to_owned(), ((*class).to_owned(), n));
            }
            _ => bad.push(format!("{EXCEPTIONS}:{}: not `path<TAB>asm-only|c|clock<TAB>sites`: {l}", i + 1)),
        }
    }
    (list, bad)
}

/// The report of the WARN-mode check; `ok` is always true.
#[must_use]
pub fn run(root: &Path) -> Report {
    let sc = scan(root);
    let (list, bad) = load(root);
    let mut warns: Vec<String> = bad;
    let mut out = String::new();
    let total: usize = sc.sites.values().sum();
    let by = |class: &str| -> (usize, usize) {
        let mut files = 0;
        let mut sites = 0;
        for (p, n) in &sc.sites {
            if list.get(p).is_some_and(|(c, _)| c == class) {
                files += 1;
                sites += n;
            }
        }
        (files, sites)
    };
    let _ = writeln!(
        out,
        "meter (WARN mode, #326): {total} rdtsc / rdpmc / wrmsr site(s) in {} file(s) outside src/pf.h; exception list {EXCEPTIONS}",
        sc.sites.len()
    );
    for class in CLASSES {
        let (f, s) = by(class);
        let _ = writeln!(out, "  {class:<8} {f:>3} file(s) {s:>4} site(s)");
    }
    for (p, n) in &sc.sites {
        match list.get(p) {
            None => {
                warns.push(format!("NEW {p}: {n} site(s), not on the exception list"));
                let _ = writeln!(out, "  NEW      {p} {n}");
            }
            Some((class, was)) => {
                let _ = writeln!(out, "  {class:<8} {p} {n}");
                if n > was {
                    warns.push(format!("GREW {p}: {n} site(s), the list says {was}"));
                }
            }
        }
    }
    for (p, (_, was)) in &list {
        if !sc.sites.contains_key(p) {
            warns.push(format!("STALE {p}: listed with {was} site(s), none left: remove the line"));
        }
    }
    let _ = writeln!(out, "  literal 733 (D-arch-94: the rate is pf_tsc_us, measured): {} site(s)", sc.k733.len());
    for s in &sc.k733 {
        let _ = writeln!(out, "    733 {s}");
    }
    for w in &warns {
        let _ = writeln!(out, "  WARN {w}");
    }
    let _ = writeln!(
        out,
        "meter WARN-only: {} exception file(s) listed, {} warning(s), {} literal 733 site(s); the gate fails on them once the list is empty (#317)",
        list.len(),
        warns.len(),
        sc.k733.len()
    );
    Report { lines: out.lines().map(str::to_owned).collect(), ok: true }
}

#[cfg(test)]
mod tests {
    use super::{count_733, count_word, strip};

    #[test]
    fn words_need_boundaries() {
        assert_eq!(count_word("__asm__ volatile(\"rdtsc\" : \"=a\"(lo));", "rdtsc"), 1);
        assert_eq!(count_word("u32 t = rdtsc32();", "rdtsc"), 0);
        assert_eq!(count_word("    RDTSC", "rdtsc"), 1);
        assert_eq!(count_word("rdtsc\\n rdtsc", "rdtsc"), 2);
        assert_eq!(count_word("x = __builtin_ia32_rdtsc();", "rdtsc"), 0);
        assert_eq!(count_word("x = __builtin_ia32_rdtsc();", "__builtin_ia32_rdtsc"), 1);
    }

    fn tree(name: &str, files: &[(&str, &str)], list: &str) -> std::path::PathBuf {
        let root = std::env::temp_dir().join(format!("meter_fixture_{name}_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("src")).unwrap();
        std::fs::create_dir_all(root.join("gate")).unwrap();
        for (f, body) in files {
            std::fs::write(root.join(f), body).unwrap();
        }
        std::fs::write(root.join(super::EXCEPTIONS), list).unwrap();
        root
    }

    #[test]
    fn scan_counts_builtins_and_skips_the_module() {
        let root = tree("scan", &[("src/a.c", "u32 x = __builtin_ia32_rdtsc(); __rdtsc(); // rdtsc\n"), ("src/pf.h", "rdtsc rdtsc\n")], "");
        let sc = super::scan(&root);
        assert_eq!(sc.sites.get("src/a.c"), Some(&2));
        assert!(!sc.sites.contains_key("src/pf.h"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn warn_mode_new_grew_stale_and_always_ok() {
        let files = [("src/new.c", "rdtsc\n"), ("src/grew.c", "rdtsc\nrdpmc\n"), ("src/same.c", "wrmsr\n"), ("src/fewer.c", "rdtsc\n")];
        let list = "src/grew.c\tc\t1\nsrc/same.c\tc\t1\nsrc/fewer.c\tc\t3\nsrc/gone.c\tc\t2\n";
        let root = tree("warn", &files, list);
        let r = super::run(&root);
        let text = r.text();
        assert!(r.ok);
        assert!(text.contains("WARN NEW src/new.c"), "{text}");
        assert!(text.contains("WARN GREW src/grew.c"), "{text}");
        assert!(text.contains("WARN STALE src/gone.c"), "{text}");
        assert!(!text.contains("WARN NEW src/same.c") && !text.contains("WARN GREW src/same.c") && !text.contains("src/fewer.c: "), "{text}");
        assert!(text.contains("3 warning(s)"), "{text}");
        let _ = std::fs::remove_dir_all(&root);
        let clean = tree("clean", &[("src/a.c", "rdtsc\n")], "src/a.c\tc\t1\n");
        let r = super::run(&clean);
        assert!(r.ok && r.text().contains("0 warning(s)"));
        let _ = std::fs::remove_dir_all(&clean);
    }

    #[test]
    fn literal_733_is_decimal_only() {
        assert_eq!(count_733("x ? y : 733u;"), 1);
        assert_eq!(count_733("#define S 0x733u"), 0);
        assert_eq!(count_733("a = 1733;"), 0);
        assert_eq!(count_733("a = 733.5f;"), 0);
        assert_eq!(count_733("k = 733;"), 1);
    }

    #[test]
    fn comments_are_dropped() {
        let t = "a rdtsc /* b\nrdtsc */ c\nd // rdtsc\ne";
        let s = strip(t, false);
        assert_eq!(s.iter().map(|l| count_word(l, "rdtsc")).sum::<usize>(), 1);
        let a = strip("  rdtsc ; rdtsc\n", true);
        assert_eq!(count_word(&a[0], "rdtsc"), 1);
    }
}
