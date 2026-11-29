# gate

## Purpose

Decide whether a change may merge: architecture compliance on the changed code, every check a child process, one table, a 20 min wall (`gate/crates/gate`).
Generate and check the code map in the same process family, with the bytes the Python generator produced (`gate/crates/codemap`).
Keep all host tooling in Rust from here on; console code stays C and assembly (`gate/crates/gate/src/lang.rs`).

## Owns

The Rust workspace under `gate/`: the runner (`gate/crates/gate`), the architecture checks (`gate/crates/archcheck`), the code map generator and check (`gate/crates/codemap`), `gate/python_baseline.txt` and `gate/deny.toml`.
No runtime buffers or stock game hooks.

## Does NOT own

The checks it runs that live elsewhere: the host test modules under `tests/host`, `tools/seam_gen.py --check`, `tools/ctx/refcheck.py`, `tools/re/re.py lint` and the product builds through `tools/build.py` (tooling and build own them).
The offline map page (`tools/ctx/codemap_html.py`, git-ignored output) reads what the gate generates.

## Entry points and who calls them

The PM and agents run `cd gate && cargo run --release -p gate -- --base origin/main` in a worktree before a merge.
`gate codemap --check|--write|--hooks|--sizes TAG|--card MODULE` is the code map command line; `gate --fix-codemap` builds the five measured flavours of HEAD and refreshes the size evidence.

## Budgets

Release cave bytes: zero; host tool. Per-frame GPU work: no runtime pass. Wall: 20 min hard limit (D-proc-78).

## Rules

- D-proc-78: the gate checks architecture compliance on the changed code within a 20 min wall; behaviour is proven on hardware. [check: gate wall limit]
- D-proc-79: the gate is Rust, no new Python, nothing bypasses the borrow checker (`forbid(unsafe_code)`, clippy pedantic). [check: gate selfcheck]
- D-proc-81: host tooling is Rust, console code is C or assembly; no new Python or host script, the Python baseline only shrinks. [check: gate lang]
- D-arch-2: every source file has one module owner and the code map stays fresh. [check: gate codemap]

## Design

The runner orders jobs longest-first and runs them in parallel; a check is a child process so one crash is one FAIL row (`gate/crates/gate/src/runner.rs`). Builds of base and head are cached by commit, build pipeline and stock image (`gate/crates/gate/src/builds.rs`). The code map port keeps Python's semantics where they shape bytes: universal newlines, character lengths, csv quoting, repr of floats and strings, dict order (`gate/crates/codemap/src/py.rs`).

## Open questions

The code map's export-backed hook refresh (`--hooks` with a local `re/export`) has no committed fixture; offline derivation is proven byte-identical.
