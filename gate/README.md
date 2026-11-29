# gate

The merge gate (D-proc-78, D-proc-79): architecture compliance on the changed code, every check a child process, all
in parallel, one summary table, exit 1 on any FAIL, a hard 20 min wall limit. Behaviour is proven on hardware, not
here. Rust only; the workspace forbids unsafe code and every crate inherits it.

```sh
cd gate
cargo run --release -p gate -- [--base origin/main] [--head HEAD] [-j N] [--wall SECS] [--no-builds]
cargo run --release -p gate -- check alloc|stack|hotpath|selfcheck [--root DIR] [--dump]
cargo run --release -p gate -- codemap [--root DIR] --check|--write|--hooks|--sizes TAG [--builds DIR]|--card MODULE [--routine NAME]
cargo run --release -p gate -- --fix-codemap [-j N]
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
| lang | D-proc-81 on `git diff --name-status --no-renames base...head`, extensions case-insensitive: an added file is deny-by-default (Rust `.rs`/`.toml`, C/asm/headers, a listed data or document type, or a shell wrapper of at most 20 lines; `.py*`, other scripts, other languages, unknown types and extensionless `#!` files fail), and an added data or extensionless file outside docs/ and tests/fixtures/ that reads as code fails; tests/fixtures/ takes data of any type but no Python, script or executable; a modified file must not newly gain the executable bit; a modified host script must not grow, per file (one exception: lines added to a tests/host/ Python file that appear word for word in a Python file the range deletes; otherwise an owner waiver); any shell file over 20 lines fails, and an added shell line that runs an interpreter (python, node, perl, `$PY` ...) fails unless its target is a baselined .py (inline code, `-`, heredocs and piped stdin always fail); every tracked Python file is in gate/python_baseline.txt, every name there exists, and the baseline only shrinks (no name the merge-base baseline, or before it the merge-base Python, lacks); an added file under the console roots (pinned `src`, `src/asm`, plus the pipeline's) is C/asm/header/data, and the pipeline must still name `src`; a file it cannot read fails the check | always |
| codemap | `gate codemap --check` (D-arch-2, crates/codemap): descriptions, flow, figures, sizes partition, hooks.tsv, cards, the seven reports, every map link | always |
| seam_gen, refcheck, re lint | `python3 tools/seam_gen.py --check`, `python3 tools/ctx/refcheck.py`, `python3 tools/re/re.py lint` (were tests/host/test_generated_in_sync.py) | always |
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

## The code map

crates/codemap ports tools/ctx/codemap.py's generator and `--check` with the views, shape, hooks and card logic
they need (tools/ctx/views, codemap_html.py page data): same inputs, same generated bytes, same verdicts and messages.
On main a full regeneration is byte-identical for all seven reports, hooks.tsv and every card, and `--check` matched
Python on main and on 21 injected faults (task 048e). Python semantics that shape bytes are kept in py.rs (universal
newlines, character lengths, csv quoting, float and string repr, `str.splitlines`); lookaround regexes are hand-expanded.
The untracked offline bundle (map.html, map-data.js, source-data.js) stays with codemap_html.py, which calls this crate
for the derived files. codemap.py remains as the indexing library of pack, ask, fragcheck and codemap_html.

When the check fails only because the size evidence predates the src/ tree (sizes.tsv `source_sha256`), it prints one
`fix:` line naming `gate --fix-codemap`; the check still FAILs. `--fix-codemap` refuses uncommitted src/ changes, builds the
five measured flavours of HEAD (tags cm<sha7>{r,p,,s,pta}) in parallel in a cached worktree, captures sizes.tsv from
them and regenerates hooks.tsv, the cards and the reports; commit the result. Other stale derived files get a
`codemap --write` hint.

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
| regex | the stack check's instruction patterns (Python `re` semantics: leftmost-first, lazy groups, no lookaround needed); the code map's scanners; the lang check's pipeline literals |
| serde_json | docs/modules/modules.json (the memory module's files) |
| glob | Python `glob.glob` file sets: the memory module patterns, tests/*.py and tools/**/*.py |
| toml | the selfcheck reads the workspace and member manifests |
| sha2 | the build cache key; the code map's source digest (sizes.tsv `source_sha256`) |

Threads, processes, timing and the parallel runner are std only. `cargo deny check` (deny.toml) allows MIT and
Apache-2.0 licenses, crates.io only, no duplicate versions, no wildcards.

## Lints

The workspace sets `unsafe_code = "forbid"` and `clippy::pedantic` at warn, run with `-D warnings`. Crate-wide
allows, each with its reason in lib.rs: archcheck allows `many_single_char_names` (the ports keep the Python's index
names) and `doc_markdown` (the docs quote repository paths as prose). codemap allows the same two plus `similar_names` and
`too_many_lines` (the port keeps the Python's paired names and each function whole, to read side by side),
`case_sensitive_file_extension_comparisons` (Python `str.endswith` is case-sensitive and the bytes depend on it) and
`missing_panics_doc` (input errors are `Err` values; the remaining `expect`s state invariants), plus item-level
`cast_*` allows at the four integer/float conversions that reproduce Python arithmetic and one `too_many_arguments`;
the gate crate allows `too_many_lines` on `lang::violations` (one rule list, read top to bottom).
No other allow anywhere. The test profile is optimised (`[profile.dev] opt-level = 1`, dependencies at 3): the code map
tests index the whole tree.

```sh
cargo test --workspace && cargo clippy --workspace --all-targets -- -D warnings -F unsafe_code && cargo deny check
```
