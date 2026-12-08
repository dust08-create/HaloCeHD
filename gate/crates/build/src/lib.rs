//! build - the Halo 720p mod build (D-proc-81, #48 slice 048h). It makes, byte for byte, what `tools/build.py`,
//! `tools/build_c.py`, `tools/fr_guards.py`, `tools/fr_imports.py` and `tools/xbe_add_section.py` made:
//!
//! ```text
//! stock base/defaultHaloCE.xbe (sha256 checked)
//!  -> add a .cave section (xbe::add_section, size flavour::cave_size or --cave-size)
//!  -> InitFlags &= ~XINIT_LIMIT_DEVKIT_MEMORY (0x4)
//!  -> 5-byte hook at 0x15CB1: CALL 0x56960 -> CALL <cave VA>
//!  -> the C module (cmod::build: src/occ.c + the layer objects; gcc, ar, ld, objcopy, nm) in a per-run temp dir
//!  -> nasm src/halo720.asm -> cave bin (+ .map), size-checked, written to the cave
//!  -> builds/<tag>.xbe (+ .map .syms .nm .json manifest), commit, sha256 and cave usage printed
//! ```
//!
//! The binary `h720-build` ([`cli`]) takes `tools/build.py`'s argv (same flags, same messages and exit codes) and
//! answers the Python callers (`--info`, `--c-module`, `--isa-flags`, `--add-section`); `tools/build.py` and
//! `tools/build_c.py` are shims over it. No dependency beyond sha2: the gate compiles it in every build worktree.
#![forbid(unsafe_code)]

pub mod cli;
pub mod cmod;
pub mod dirty;
pub mod elfhash;
pub mod flavour;
pub mod fr;
pub mod image;
pub mod json;
pub mod proc;
mod toolpath;
pub mod xbe;
