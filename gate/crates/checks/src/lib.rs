//! Halo720 repository checks ported from Python to Rust (D-proc-81, #48 slice 048g): `refcheck` (authored file
//! references resolve), `seamtab` (src/seam_tab.h is what `tools/seam_progs.toml` assembles to, with the NV2A
//! assembler `vsh` and the register-combiner encoder `rc`), `relint` (the RE ledger and its stock coverage) and `frag`
//! (fragcheck between two commits, with `difflib`). The gate runs each in its own `gate check` process.
#![forbid(unsafe_code)]
// The same crate-wide allows as codemap, for the same reasons: the ports keep the Python's index names
// (many_single_char_names) and each function whole, to read side by side (too_many_lines); the docs quote repository
// paths as prose (doc_markdown); Python `str.endswith` is case-sensitive and the verdicts depend on it
// (case_sensitive_file_extension_comparisons); input errors are `Err` values, the remaining `expect`s state
// invariants (missing_panics_doc).
#![allow(
    clippy::many_single_char_names,
    clippy::too_many_lines,
    clippy::doc_markdown,
    clippy::case_sensitive_file_extension_comparisons,
    clippy::missing_panics_doc
)]

pub mod difflib;
pub mod dpath;
pub mod frag;
pub mod integ;
pub mod rc;
pub mod refcheck;
pub mod reldev;
pub mod relint;
pub mod seamtab;
mod util;
pub mod vsh;
