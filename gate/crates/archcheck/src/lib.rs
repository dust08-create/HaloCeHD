//! Architecture checks of the Halo720 merge gate (ports of the former tests/check_alloc.py, tests/check_stack.py and
//! tests/check_hotpath.py, same inputs, baselines and verdicts), plus the gate's own `forbid(unsafe_code)` self-check.
//!
//! Each check is `run(root) -> Report`: the lines it prints and its verdict. The gate binary prints them and exits 1 on
//! a failing report; the unit tests call the same `run` on real temporary trees.
#![forbid(unsafe_code)]
// The ports keep the index names of the Python they replace (i, j, k, n, t), so the two read side by side.
#![allow(clippy::many_single_char_names)]
// The docs quote repository paths and Python identifiers (tests/x.py, src/gen, hook_add) as prose, not code.
#![allow(clippy::doc_markdown)]

pub mod alloc;
pub mod hotpath;
pub mod meter;
pub mod pipeline;
pub mod pyexpr;
pub mod pylex;
pub mod selfcheck;
pub mod stack;
pub mod util;

/// What a check prints and whether it passed.
#[derive(Debug, Default)]
pub struct Report {
    pub lines: Vec<String>,
    pub ok: bool,
}

impl Report {
    #[must_use]
    pub fn text(&self) -> String {
        let mut s = self.lines.join("\n");
        s.push('\n');
        s
    }
}
