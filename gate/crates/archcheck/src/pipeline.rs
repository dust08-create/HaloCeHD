//! pipeline - the build pipeline under tools/: tools/build.py and every tools module it imports, transitively. These
//! files set the release bytes and the C flags, so the gate treats a change to any of them as product code.
//!
//! Imports are read with `pylex` (`import a, b.c as d`, `from a.b import c`, at any nesting: build.py imports
//! build_c inside main()). build.py puts tools/ first on sys.path, so a name is a pipeline module when tools/<name>.py
//! or the package tools/<name>/__init__.py exists; anything else (the standard library) is not.

use std::collections::BTreeSet;

use crate::pylex::{Tk, lex};

pub const ENTRY: &str = "tools/build.py";

/// The first segment of each module an import statement names.
#[must_use]
pub fn imported(src: &str) -> Vec<String> {
    let Ok(l) = lex(src) else { return vec![] };
    let t = &l.toks;
    let name = |k: usize| match t.get(k).map(|x| &x.tk) {
        Some(Tk::Name(n)) => Some(n.as_str()),
        _ => None,
    };
    let op = |k: usize| match t.get(k).map(|x| &x.tk) {
        Some(Tk::Op(o)) => Some(*o),
        _ => None,
    };
    let mut out = Vec::new();
    let mut k = 0;
    while k < t.len() {
        match name(k) {
            Some("from") => {
                // relative imports (from . import x) are not tools-level modules
                if let Some(m) = name(k + 1).filter(|_| op(k + 1) != Some(".")) {
                    out.push(m.to_owned());
                }
                while k < t.len() && name(k) != Some("import") && t[k].tk != Tk::Newline {
                    k += 1;
                }
                // the names after `from x import` are attributes: skip to the end of the statement
                while k < t.len() && t[k].tk != Tk::Newline && op(k) != Some(";") {
                    k += 1;
                }
            }
            Some("import") => {
                k += 1;
                let mut expect = true;
                while k < t.len() && t[k].tk != Tk::Newline && op(k) != Some(";") {
                    match (&t[k].tk, expect) {
                        (Tk::Name(n), true) => {
                            out.push(n.clone());
                            expect = false;
                        }
                        (Tk::Op(","), _) => expect = true,
                        _ => {}
                    }
                    k += 1;
                }
            }
            _ => k += 1,
        }
    }
    out
}

/// The pipeline files (repository-relative), read through `read(path) -> contents` so it works on a checkout or on a
/// commit (`git show`).
pub fn files(read: &dyn Fn(&str) -> Option<String>) -> BTreeSet<String> {
    let mut seen = BTreeSet::new();
    let mut todo = vec![ENTRY.to_owned()];
    while let Some(f) = todo.pop() {
        let Some(src) = read(&f) else { continue };
        if !seen.insert(f) {
            continue;
        }
        for m in imported(&src) {
            for cand in [format!("tools/{m}.py"), format!("tools/{m}/__init__.py")] {
                if !seen.contains(&cand) && read(&cand).is_some() {
                    todo.push(cand);
                }
            }
        }
    }
    seen
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::util::testutil::repo_root;
    use std::collections::BTreeMap;

    #[test]
    fn import_forms() {
        let src = "import os, build_c as B, a.b\nfrom xbe_add_section import add_section, x\nif t:\n    from fr_imports import IMPORTS\nfrom . import rel\nimport re; import json\n";
        assert_eq!(imported(src), ["os", "build_c", "a", "xbe_add_section", "fr_imports", "re", "json"]);
    }

    #[test]
    fn transitive_and_stdlib_excluded() {
        let tree = BTreeMap::from([
            ("tools/build.py", "import os, re\nimport build_c\n"),
            ("tools/build_c.py", "from helper import f\n"),
            ("tools/helper.py", "import build_c\n"),
            ("tools/unrelated.py", ""),
        ]);
        let read = |p: &str| tree.get(p).map(|s| (*s).to_owned());
        let got: Vec<String> = files(&read).into_iter().collect();
        assert_eq!(got, ["tools/build.py", "tools/build_c.py", "tools/helper.py"]);
    }

    #[test]
    fn real_pipeline_holds_the_known_modules() {
        let root = repo_root();
        let read = |p: &str| std::fs::read_to_string(root.join(p)).ok();
        let got = files(&read);
        for f in ["tools/build.py", "tools/build_c.py", "tools/xbe_add_section.py", "tools/fr_imports.py"] {
            assert!(got.contains(f), "{f} missing from {got:?}");
        }
    }
}
