# gate

The merge gate (D-proc-78, D-proc-79): architecture compliance on the changed code, every check a child process, all
in parallel, one summary table, exit 1 on any FAIL, a hard 20 min wall limit. Behaviour is proven on hardware, not
here. Rust only; the workspace forbids unsafe code and every crate inherits it.

```sh
cd gate
cargo run --release -p gate -- [--base origin/main] [--head HEAD] [-j N] [--wall SECS] [--no-builds]
cargo run --release -p gate -- check alloc|stack|hotpath|selfcheck [--root DIR] [--dump]
```

`--wall` can only lower the 1200 s limit. Each child leads its own process group; at the limit every running group (and any descendant) is killed and FAILs,
and checks not yet started FAIL. Logs: `gate/target/gate-logs/<time>-<pid>/<check>.log` and `summary.txt`.

## What runs

The changed files are `git diff --name-only --no-renames base...head` (printed first; a move lists both paths). The tree checks run on head: the current
checkout when head is its HEAD (uncommitted changes are noted), else a temporary worktree of head.

| check | what | when |
|---|---|---|
| alloc | direct contiguous allocations outside the memory module (tests/alloc_baseline.txt) | always |
| stack | asm stack reservations above 4096 bytes or not constant (tests/stack_baseline.txt) | always |
| hotpath | Python unicorn hooks on hot or unbounded ranges (tests/hotpath_allow.txt) | always |
| selfcheck | gate/Cargo.toml (TOML) sets workspace `unsafe_code = "forbid"`; every `cargo metadata` member has `[lints] workspace = true`; every `[package]` under gate/ is a member; every target src_path starts with `#![forbid(unsafe_code)]`; no path package outside the workspace and no git source that deny.toml `[sources] allow-git` does not list (`cargo metadata` with dependencies) | always |
| codemap | `python3 tools/ctx/codemap.py --check` (D-arch-2) | always |
| host test_* | each tests/host/test_*.py module as its own job (`python3 -m unittest discover -s tests/host -p <file>`) | always |
| gate tests | `cargo test --workspace` of this workspace (the checks' unit tests) | always |
| gate clippy | `cargo clippy --workspace --all-targets -- -D warnings -F unsafe_code` (pedantic) | a gate/ file changed |
| gate deny | `cargo deny check bans licenses sources` | a gate/ Cargo.toml, Cargo.lock or deny.toml changed |
| build / bytes | release, telem and playtest+agent of base and head; size and differing bytes per flavour | product code changed |

Product code is the build pipeline (tools/build.py and every tools module it imports, transitively, dotted and
`from tools import x` forms resolved, read at the merge base and at head) plus anything outside tools/, tests/,
docs/, gate/ that is not `*.md` or a root dotfile; any other change skips the builds. The pipeline fails closed: a
pipeline file that names `importlib`, `__import__` or `runpy`, calls `exec(`, runs a `.py` path through
`subprocess`, or holds a `tools/....py` literal makes all of tools/ product (the reasons are printed), and a changed
file ending in any `.py` path literal of the pipeline is product (build.py reads tests/emu_res.py that way). Builds call `python3 tools/build.py <tag> [--telem | --playtest --agent] --force` (porting build.py is a
later slice) in a worktree per commit under `$GATE_CACHE` (default `~/.cache/halo720-gate`), with the stock
base/defaultHaloCE.xbe copied from this checkout. The base side is the merge base. Outputs are cached by commit plus a sha256 of
the pipeline files and the stock xbe (`<cache>/<sha12>-<key>/<flavour>.xbe`), so a base is built once. Both sides use the same tags (gate-rel, gate-tel, gate-pta)
and the tag bytes are masked before counting, so a difference confined to the build tag is no change. The byte rows
report; they do not fail (release bytes have no limit, D-arch-13).

## The architecture checks

crates/archcheck ports tests/check_alloc.py, check_stack.py and check_hotpath.py with identical behaviour: same
inputs, same baseline / allow files, same messages and counts. `--dump` lists every site, stack instruction or hot
call; on main the lists equal the Python ones line for line (task 048d). The Python unit tests are ported as Rust
unit tests that run the real check on real temporary trees.

The hot-path check reads Python with its own tokenizer and expression parser (pylex, pyexpr) instead of `ast`.
Known differences, none seen on the tree: it reports only the syntax errors a tokenizer sees (unterminated strings,
unbalanced brackets, stray characters), a `hook_add` call written inside an f-string replacement field is not seen,
and integers beyond 128 bits are not constants.

## Dependencies

| crate | why |
|---|---|
| regex | the stack check's instruction patterns (Python `re` semantics: leftmost-first, lazy groups, no lookaround needed) |
| serde_json | docs/modules/modules.json (the memory module's files) |
| glob | Python `glob.glob` file sets: the memory module patterns, tests/*.py and tools/**/*.py |
| toml | the selfcheck reads the workspace and member manifests |
| sha2 | the build cache key |

Threads, processes, timing and the parallel runner are std only. `cargo deny check` (deny.toml) allows MIT and
Apache-2.0 licenses, crates.io only, no duplicate versions, no wildcards.

## Lints

The workspace sets `unsafe_code = "forbid"` and `clippy::pedantic` at warn, run with `-D warnings`. Crate-wide
allows, each with its reason in lib.rs: archcheck allows `many_single_char_names` (the ports keep the Python's index
names) and `doc_markdown` (the docs quote repository paths as prose). No other allow anywhere.

```sh
cargo test --workspace && cargo clippy --workspace --all-targets -- -D warnings -F unsafe_code && cargo deny check
```
