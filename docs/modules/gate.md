# gate

## Purpose

Decide whether a change may merge: architecture compliance on the changed code, every check a child process, one table, a 20 min wall (`gate/crates/gate`).
Generate and check the code map in the same process family, with the bytes the Python generator produced (`gate/crates/codemap`).
Keep all host tooling in Rust from here on; console code stays C and assembly (`gate/crates/gate/src/lang.rs`).

## Owns

The Rust workspace under `gate/`: the runner (`gate/crates/gate`), the architecture checks (`gate/crates/archcheck`), the code map generator and check (`gate/crates/codemap`), the repository checks refcheck, seamtab, re lint and fragcheck (`gate/crates/checks`, 048g), `gate/python_baseline.txt`, `gate/deny.toml` and the emulator suite table `gate/emu_suites.toml` (which suites the gate runs, on which modules and flavours). The dynamic-load sites the emulator helper scan allows are a reviewed Rust constant, `LOAD_SITES` in `gate/crates/gate/src/emu.rs`, pinned by path, kind and exact line.
No runtime buffers or stock game hooks.

## Does NOT own

The checks it runs that live elsewhere: the host test modules under `tests/host`, the KEEP emulator suites `tests/emu_*.py` (their modules own what they test; the weekly tier `tests/run_all.py` runs all of them) and the product builds through the Rust build `gate/crates/build` (`h720-build`; build owns it). The data the repository checks read stays with its owners: the seam programs `tools/seam_progs.toml` (tooling; `src/seam_tab.h` is generated from it), the RE ledger `re/names.tsv`, the module docs fragcheck compares.
The offline map page (`gate map`, gate/crates/ctx; git-ignored output) reads what the gate generates.

## Entry points and who calls them

The PM and agents run `cd gate && cargo run --release -p gate -- --base origin/main` in a worktree before a merge.
`gate codemap --check|--write|--hooks|--sizes TAG|--card MODULE` is the code map command line; `gate --fix-codemap` builds the five measured flavours of HEAD and refreshes the size evidence.
`gate seamtab --write` regenerates `src/seam_tab.h` after a change to `tools/seam_progs.toml`; `gate frag BASE [HEAD]` prints fragcheck's report; `gate check refs|seamtab|relint` runs one repository check (`tools/re/re.py lint` hands over to the last).

## Budgets

Release cave bytes: zero; host tool. Per-frame GPU work: no runtime pass. Wall: 20 min hard limit (D-proc-78).

## Rules

- D-proc-78: the gate checks architecture compliance on the changed code within a 20 min wall; behaviour is proven on hardware. [check: gate wall limit]
- D-proc-79: the gate is Rust, no new Python, nothing bypasses the borrow checker (`forbid(unsafe_code)`, clippy pedantic). [check: gate selfcheck]
- D-proc-81: host tooling is Rust, console code is C or assembly; no new Python or host script, host scripts (Python, shell, Makefiles, CI run values) only shrink, the Python baseline only shrinks. [check: gate lang]
- D-proc-82: everything the gate runs is Rust, in the single `gate` application (subcommands, no separate host binaries); Python the gate does not run is out of scope for porting and stays shrink-only under D-proc-81. The context tools (#63 063a) are `gate map`, `gate pack`, `gate ask`, `gate commentdiff`, `gate rules` and `gate paint` (gate/crates/ctx); `h720-build` joins it in the next slice. [check: gate lang]
- D-arch-2: every source file has one module owner and the code map stays fresh. [check: gate codemap]
- D-proc-78 (#48, 048f): an emulator suite runs in the gate only when it guards what the console cannot recover from or report; every `tests/emu_*.py` is classified KEEP or STRIP once, KEEP runs on its modules' changes, cached by product fingerprint, and anything unclassified or underivable fails closed. [check: gate emu table, gate/crates/gate/src/emu.rs]
- D-proc-81 (#48, 048g): a ported check keeps the Python's verdicts, messages and counts, proven on main and on injected faults before the Python is deleted. [check: gate tests, gate/crates/checks]

## Design

The runner orders jobs longest-first and runs them in parallel; a check is a child process so one crash is one FAIL row (`gate/crates/gate/src/runner.rs`). Builds of base and head are cached by commit, build pipeline and stock image (`gate/crates/gate/src/builds.rs`). The KEEP emulator suites wait for the head build they need (job `needs`), and their passes are cached in `gate/target/emu-cache` by a fingerprint of the tag-masked image and symbols, the stock image and the suite's derived helper files (`gate/crates/gate/src/emu.rs`). The code map port keeps Python's semantics where they shape bytes: universal newlines, character lengths, csv quoting, repr of floats and strings, dict order (`gate/crates/codemap/src/py.rs`). The repository checks do the same for the Python 3.12 tokenizer's comment and string spans, lookbehind regexes and `difflib.SequenceMatcher` (`gate/crates/checks/src/refcheck.rs`, `gate/crates/checks/src/difflib.rs`); the seam header is assembled by a port of the nv2a-vsh subset its programs use (`gate/crates/checks/src/vsh.rs`).

## Open questions

The code map's export-backed hook refresh (`--hooks` with a local `re/export`) has no committed fixture; offline derivation is proven byte-identical.
