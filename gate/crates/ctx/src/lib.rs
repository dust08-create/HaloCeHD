//! The context tools, ported from tools/ctx (D-proc-81, #63 slice 063a): `page` (the offline map bundle,
//! codemap_html.py), `pack` (cited context packs, pack.py), `ask` (the librarian query, ask.py), `commentdiff`
//! (comment-only tree comparison, commentdiff.py), `rules` (the layer-contract table, rules_gate.py) and `paint` (the
//! offline browser paint proof, views/paint.py). Same inputs, same outputs; the gate binary runs each as a subcommand.
#![forbid(unsafe_code)]
// The docs quote repository paths and Python names as prose, not code.
#![allow(clippy::doc_markdown)]
// The ports keep the Python they replace readable side by side: its short names and each function whole.
#![allow(clippy::many_single_char_names, clippy::similar_names, clippy::too_many_lines)]
// Python str.endswith is case-sensitive; the outputs depend on it.
#![allow(clippy::case_sensitive_file_extension_comparisons)]
// Input errors are Err values with Python's message; the remaining expects state invariants (a static regex).
#![allow(clippy::missing_panics_doc)]

/// #452: the build crate's dirty-tree rule, reached by the gate through the crate it already depends on.
pub use build::dirty;
pub mod ask;
pub mod commentdiff;
pub mod pack;
pub mod page;
pub mod paint;
pub mod rules;
mod template;
mod text;

use std::path::{Path, PathBuf};

/// The checkout these tools belong to (Python's `ROOT = Path(__file__).resolve().parents[2]`): the tree this binary
/// was built from.
#[must_use]
pub fn root() -> PathBuf {
    let p = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    p.canonicalize().unwrap_or(p)
}

/// An argparse-style failure: the usage line and `PROG: error: MSG` on stderr, exit 2.
pub(crate) fn usage_error(usage: &str, prog: &str, msg: &str) -> i32 {
    eprintln!("{usage}\n{prog}: error: {msg}");
    2
}

/// argparse's test for an option's argument: anything but another option (`-x`, `--x`; a lone `-` and negative
/// numbers are values).
pub(crate) fn is_value(v: &str) -> bool {
    !v.starts_with('-') || v == "-" || v[1..].parse::<f64>().is_ok()
}

/// `gate map [--root DIR] [--capture-sizes TAG]`.
fn map_cmd(args: &[String]) -> i32 {
    const USAGE: &str = "usage: gate map [-h] [--root DIR] [--capture-sizes TAG]";
    let (mut root, mut tag) = (root(), None);
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--root" | "--capture-sizes" => {
                let Some(v) = it.next().filter(|v| is_value(v)) else {
                    return usage_error(USAGE, "gate map", &format!("argument {a}: expected one argument"));
                };
                if a == "--root" {
                    root = PathBuf::from(v);
                } else {
                    tag = Some(v.clone());
                }
            }
            "-h" | "--help" => {
                println!("{USAGE}\n\nRender the offline overview/contract map from the existing codemap index and authored data.");
                return 0;
            }
            _ => return usage_error(USAGE, "gate map", &format!("unrecognized arguments: {a}")),
        }
    }
    match page::write(&root, tag.as_deref()) {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("ValueError: {e}");
            1
        }
    }
}

/// The context subcommands of the gate binary: `map`, `pack`, `ask`, `commentdiff`, `rules`, `paint`. None when the
/// first argument names none of them.
#[must_use]
pub fn cli(args: &[String]) -> Option<i32> {
    let rest = args.get(1..).unwrap_or(&[]);
    Some(match args.first().map(String::as_str)? {
        "map" => map_cmd(rest),
        "pack" => pack::main(rest),
        "ask" => ask::main(rest),
        "commentdiff" => commentdiff::main(rest),
        "rules" => rules::main(rest),
        "paint" => paint::main(rest),
        _ => return None,
    })
}
