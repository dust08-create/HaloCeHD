# gate

The merge gate (D-proc-78, D-proc-79, D-proc-86): architecture compliance on the changed code, every check a child
process, all in parallel, one summary table, exit 1 on any FAIL, a hard 10 min wall limit (D-proc-86). Behaviour is
proven on hardware, not here. The gate is Rust; the workspace forbids unsafe code and every crate inherits it. No
language rule applies to the rest of the host tooling (D-proc-86 superseded D-proc-81 / D-proc-82 / D-proc-85).

```sh
cd gate
cargo run --release -p gate -- [--base origin/main] [--head HEAD] [-j N] [--wall SECS] [--no-builds]
cargo run --release -p gate -- check alloc|stack|hotpath|selfcheck|refs|seamtab|relint [--root DIR] [--dump]
cargo run --release -p gate -- check frag --base REF --head REF [--root DIR]
cargo run --release -p gate -- frag BASE [HEAD] [--root DIR]          # fragcheck's report, exit 0 OK / 1 WARN / 2 FAIL
cargo run --release -p gate -- seamtab --write|--print [--root DIR]   # src/seam_tab.h from tools/seam_progs.toml
cargo run --release -p gate -- codemap [--root DIR] --check|--write|--hooks|--sizes TAG [--builds DIR]|--card MODULE [--routine NAME]
cargo run --release -p gate -- --fix-codemap [-j N]
cargo run --release -p gate -- codemap [--root DIR] --fix-drift                # --check, then --write when only derived files drifted
cargo run --release -p gate -- with-lock [--] CMD [ARGS...]                    # CMD under the box-wide gate lock (below)
cargo run --release -p gate -- map [--root DIR] [--capture-sizes TAG]        # the offline map bundle (docs/codemap/map.html + data)
cargo run --release -p gate -- pack TASK [--max-tokens N] [--repo DIR] [-o FILE] [--module M ...]   # cited context pack
cargo run --release -p gate -- ask QUESTION [--box HOST] [--haiku] [--repo DIR]   # librarian query; --haiku prints the prompt
cargo run --release -p gate -- commentdiff BEFORE AFTER                      # comment-only tree comparison
cargo run --release -p gate -- rules [--root DIR]                            # the layer-contract table, exit 1 on a FAIL
cargo run --release -p gate -- paint --browser CHROME --out DIR [--root DIR] # optional offline paint proof
```

`--wall` can only lower the 600 s limit. Plain `cargo run --release` in gate/ runs this binary (`default-run`). Jobs
start critical path first: a job's estimate plus the largest priority among the jobs that need it (a build the long
emulator suite waits for goes before `gate tests`). Each child leads its own process group; at the limit every running group (and any descendant) is killed and FAILs,
and checks not yet started FAIL. Logs: `gate/target/gate-logs/<time>-<pid>/<check>.log` and `summary.txt`.

## One gate at a time, base/, code map drift (#74)

- **CPU slots (D-proc-113, #347).** After the lock the gate also takes all 6 slots of the box-wide CPU pool (`pool.rs`, `tools/cpu_slots.py`:
  flock files in `/home/claude/.cache/cpu-slots`; `tools/build_all.py` takes one slot per process), waiting for
  those runs to finish; that wait is part of `lock wait`, not of the wall. Its jobs carry `CPU_SLOTS_HELD`, so a build inside the gate takes none.
  A full gate, `gate with-lock` and `--fix-codemap` started by a process that itself holds a slot (`CPU_SLOTS_HELD` names a live ancestor in this pool: a
  build_all build) refuse at once with `refusing to wait for all CPU slots` and a non-zero exit, instead of waiting for its own slot (#362).
- **Lock.** The gate (and `--fix-codemap`) takes an exclusive `flock` on `/home/claude/.gate.lock` (`GATE_LOCK` overrides
  the path; without /home/claude it is `gate.lock` in the gate cache) before it starts any job. A second gate waits, says
  who holds the lock, and prints `gate: lock wait N s` once it has it. The 600 s wall counts from the moment the lock is
  taken; the summary shows `wall N s from the lock ...; lock wait M s, not in the wall`. A killed gate frees the lock
  (it is released with the process; children do not inherit it). Anything that times gate jobs runs under the same lock:
  `gate with-lock -- CMD ARGS...` (a measurement taken while another gate runs measures that gate). The lock covers the
  gate process only: after a hard kill (SIGKILL) of a gate, its job children are not killed with it, and the command of a
  killed `with-lock` likewise, so either may outlive the lock and load the box. A command run by `with-lock` gets
  `GATE_LOCK_HELD=<with-lock pid>:<canonical lock path>`; a gate or `with-lock` started inside it skips the lock (so
  `with-lock -- gate` does not deadlock on its own ancestor) only when that pid is alive, an ancestor of the process and
  the path is the lock it would take, and says `lock inherited from pid N`. Any other value is ignored
  (`GATE_LOCK_HELD ignored (stale/foreign)`) and the gate waits on the flock as normal; a daemonized or reparented child
  therefore waits instead of inheriting. Once the lock is taken, `*.gate-tmp` files (an interrupted derived-file write)
  more than 10 s older than that moment are removed from the current directory and its `docs/` tree, so run the gate from
  the worktree root.
- **base/.** Before the lock and any job the gate checks `base/defaultHaloCE.xbe` and fails with
  `base/ missing: cp -a /home/claude/ref/base base` (`tools/wt_setup.sh` copies it into a worktree).
- **Code map drift.** The code map check runs first, in the gate process, alongside the setup. When its only errors are
  derived files out of date (hooks.tsv, cards, the seven reports: line numbers moved) and head is the checkout being
  worked in (head is the checkout's own HEAD, a detached worktree the gate is run from included), it regenerates them
  (`codemap --write`) in place and the row still FAILs ("regenerated N derived file(s): commit docs/codemap and rerun"),
  because what is committed is what merges. A rerun without committing FAILs too: when the gate reads the working
  checkout, any uncommitted change under docs/codemap fails the row. A checkout on `main` is never rewritten, and any
  other head fails and prints the one-line fix. The check runs in a thread whose file writes are atomic (rename); the
  gate joins it on every exit path and bounds its wait by the wall. A missing or obsolete description, flow or figure citation, or stale
  size evidence is never drift. `codemap --check` still never writes; `gate codemap --fix-drift` is the same
  step by hand, and `--write` now lists every missing description, as `--check` does.

- **Merging main (#217).** `.gitattributes` marks the generated code map files (sizes.tsv, hooks.tsv, the cards, the
  seven reports) and the hand-written descriptions.tsv `merge=union`: a built-in driver, no git config, so a branch
  behind main merges them without a conflict and no description row from either side is dropped (a row both sides
  edited differently stays twice and the check fails with "duplicate description ids"). The generated files are then stale by
  construction; `tools/merge_main.sh [REF]` merges, runs `gate --fix-codemap` and `codemap --fix-drift` (either may
  exit 1 on its own) when the check fails, and commits docs/codemap if a final `codemap --check` passes. Run it instead of a bare `git merge origin/main`; tests/host/test_codemap_merge.py
  is the repro.

## What runs

The changed files are `git diff --name-only --no-renames base...head` (printed first; a move lists both paths). The tree checks run on head: the current
checkout when head is its HEAD (uncommitted changes are noted), else a temporary worktree of head.

| check | what | when |
|---|---|---|
| alloc | direct contiguous allocations outside the memory module (tests/alloc_baseline.txt) | always |
| stack | asm stack reservations above 4096 bytes or not constant (tests/stack_baseline.txt) | always |
| hotpath | Python unicorn hooks on hot or unbounded ranges (tests/hotpath_allow.txt) | always |
| selfcheck | gate/Cargo.toml (TOML) sets workspace `unsafe_code = "forbid"`; every `cargo metadata` member has `[lints] workspace = true`; every `[package]` under gate/ is a member; every target src_path starts with `#![forbid(unsafe_code)]`; no path package outside the workspace and no git source that deny.toml `[sources] allow-git` does not list (`cargo metadata` with dependencies) | always |
| codemap | `gate codemap --check` (D-arch-2, crates/codemap): descriptions, flow, figures, sizes partition, hooks.tsv, cards, the seven reports, every map link | always |
| seamtab, refcheck, re lint | `gate check seamtab` (src/seam_tab.h equals what tools/seam_progs.toml and the seam2 submission assemble to), `gate check refs` (authored file references resolve), `gate check relint` (re/names.tsv rows and its coverage of the named src/stock/stock.h symbols); crates/checks, Rust since 048g (were seam_gen.py --check, refcheck.py, re.py lint) | always |
| fragcheck | `gate check frag` on merge-base..head (crates/checks frag, was tools/ctx/fragcheck.py): duplicate bodies, helper stems, new or grown resources without notes, GPU pushes outside an ownership region, stale living docs; a FAIL finding fails, WARN findings pass and are listed | always |
| integ | `gate check integ --base MB` (crates/checks integ, #84): the integration checks asm, own, dup, dead, lever, reuse on one shared code map index; SKIP stubs until their slices of #56 land | always |
| host test_* | each tests/host/test_*.py module as its own job (`python3 -m unittest discover -s tests/host -p <file>`): the kept rules tests test_push_hook, test_shell_exec_bit, test_no_window, test_codemap_merge, test_deploy_safety, test_deploy_boots, test_crash_test_job, test_routing, test_check_isa (#379; test_hw.py and its `hw tests K/N` shards are gone, D-proc-117). test_deploy_safety (tools/deploy_safety.py, xbox_agent.py, fr_log.py, hw.py, hw_bridge.py, measure/pte_job.py), test_deploy_boots (xbox_agent.py, hw.py, deploy_safety.py, fr_log.py), test_crash_test_job (tools/measure/crash_test_job.py, hw.py, deploy_safety.py) and test_routing (tools/pm/routing/) run only when one of their tool files or the test itself changed (#374 S3), else a SKIP row | always; the four tool tests when their files changed |
| isa release, isa telem, isa ptagent | `tools/check_isa.py` on the head tree, one independent job per flavour (parallel, ~30 s each): every instruction of the asm and C module is Pentium III (MMX + SSE1, nothing above; #374 S3). The build does not run it. `test_check_isa` tests the tool on scratch asm | product code or tools/check_isa.py changed (not with `--no-builds`) |
| build folders | `cargo test -p build --test folders`: the release build needs neither src/dev nor src/playtest (architecture rule, gate/crates/build/tests/folders.rs) | src/ changed; inside `gate tests` when gate/ changed (never twice), else SKIP |
| gate tests | `cargo test --workspace` of this workspace (the checks' unit tests), with `CARGO_INCREMENTAL=0` and `CARGO_PROFILE_DEV_DEBUG=0` (a fresh target dir: cold compile 136 -> 110 s alone, 048i) | a gate/ file changed (#374 S3; else one SKIP row `gate tests`) |
| gate clippy | `cargo clippy --workspace --all-targets -- -D warnings -F unsafe_code` (pedantic) | a gate/ file changed |
| gate deny | `cargo deny check bans licenses sources` | a gate/ Cargo.toml, Cargo.lock or deny.toml changed |
| build / bytes | release, telem and playtest+agent of base and head; size and differing bytes per flavour | product code changed (head alone when only a KEEP emulator suite needs it) |
| emu table | gate/emu_suites.toml loads: every tests/emu_*.py classified once, modules in modules.json, flavours built here, each KEEP suite's helpers derivable | always |
| emu NAME FLAVOUR | a KEEP emulator suite on the head build (`gate emu-run`), cached by product fingerprint (see below) | its modules, its file or a helper changed, or the pipeline, an unowned product file or the table |

Product code is the build pipeline (the Rust build crate gate/crates/build: its Cargo.toml and every .rs file its
`mod` declarations reach, plus tools/build.py and every tools module it imports, transitively, dotted and
`from tools import x` forms resolved, read at the merge base and at head) plus anything outside tools/, tests/,
docs/, gate/ that is not `*.md` or a root dotfile; any other change skips the builds. The pipeline fails closed: a
pipeline file that names `importlib`, `__import__` or `runpy`, calls `exec(`, runs a `.py` path through
`subprocess`, or holds a `tools/....py` literal makes all of tools/ product (the reasons are printed), and a changed
file ending in any `.py` path literal of the pipeline is product (the build reads tests/emu_res.py that way; a crate file using `#[path`, `include!`/`include_str!`/`include_bytes!`
or a `mod` with no file widens the same way). Builds call the tree's own Rust build, `cargo run --release -p build
--bin h720-build -- --root WT <tag> [--telem | --playtest --agent] --force` (target dir WT/gate/target; a base
without the crate falls back to `python3 tools/build.py`), in a worktree per commit under `$GATE_CACHE` (default `~/.cache/halo720-gate`), with the stock
base/defaultHaloCE.xbe copied from this checkout. The base side is the merge base. Outputs are cached by commit plus a sha256 of
the pipeline files and the stock xbe (`<cache>/<sha12>-<key>/<flavour>.xbe`), so a base is built once. Both sides use the same tags (gate-rel, gate-tel, gate-pta)
and the tag bytes are masked before counting, so a difference confined to the build tag is no change. The byte rows
report; they do not fail (release bytes have no limit, D-arch-13).

## Run log

Every full gate run (not `--static`) appends one line to a TSV outside the worktrees, so all runs share it: `$GATE_RUNS_TSV`, else
`/home/claude/gate_runs.tsv` (#374 S3). Columns: `date` (UTC), `branch`, `head` (12 chars), `pass`, `fail`, `skip`, `wall_s`,
`slowest_job`, `slowest_s`. A detached HEAD logs the worktree directory name as the branch. The header is written when the file is new. A write that fails prints one note; it never fails the gate.

## Emulator suites

D-proc-78 keeps behaviour on hardware, so the gate runs only the emulator suites that guard what the console
cannot recover from or report: a hang or crash before telemetry is up, a boot failure, a GPU lock-up, memory or
arena corruption that bricks the run, the telemetry link itself. `emu_suites.toml` classifies every
`tests/emu_*.py` once, as a KEEP row (the modules it covers, the flavours it runs on and the concrete reason); the table
holds the six suites of D-proc-116/117 and no STRIP row (the others were deleted).

Selection: a KEEP suite runs when a changed file is a product file owned (docs/modules/modules.json, the code map's
first-match fnmatch) by one of its modules, its own file or a helper it loads, a build pipeline file, a product file
no module owns, `emu_suites.toml` or `modules.json`. The helpers are derived, transitively, from the suite's imports
that resolve in the tree (the importing file's directory, tests/, tools/, the root and its `sys.path.insert`
directories; `from P import x` also tries the module P.x, relative imports search the package), every quoted path
literal, every `os.path.join(...)` / `Path / 'a' / 'b'` with literal pieces naming a tree file (the
`exec(open(os.path.join(..., 'emu_res.py')))` harness, fixtures) and every `X + '/a/b.json'` data path; on main the derived
set equals the files each KEEP suite opens at run time (checked with an audit hook, task 048f). Docs, other tests
and tools outside the closures and the pipeline select nothing. When no product changed but a suite is selected,
only head is built.

Each run is `gate emu-run` (a child job that waits for the head build of its flavour through the runner's `needs`):
it computes the product fingerprint, sha256 over the suite and flavour, the image, its `.syms`, its `.nm` (#250: the addresses of static functions and data) and its `.map` with
the build tag masked (`builds::mask`, the byte comparison's masking; the map without its `Source file:` / `Output
file:` header lines, which name a random temporary directory, so a moved label or a `_SLOT0` equate is a miss), the
stock xbe, the host toolchain (`python3 --version`; the unicorn and capstone the interpreter imports, version and
file, read with `python3 -c "import unicorn, capstone; ..."`, and no key at all, a FAIL, when it cannot say; the first
`--version` line of `$CC`, cc or gcc, and the `CC` and `EMU_NATIVE` settings) and every helper file; a hit in
`gate/target/emu-cache/<key>.pass` is a PASS without running; otherwise `python3 tests/emu_NAME.py xbe map` runs in
the head tree and is judged as `allok` (exit 0, no check line printing FAIL, at least one
verdict line, all `ALL OK`), and only a pass is cached. The build cache keeps `.map`, `.syms`, `.nm` and `.json` beside
each image for this.

Fail closed: an unclassified suite, a table name with no file, a module not in modules.json, a flavour the gate does
not build, a helper that cannot be read, a `.py` literal or literal join naming no file, any `__import__`, `runpy`,
`spec_from_file_location`, `SourceFileLoader` or `load_source` (`__import__` in any spelling, quoted for `getattr`
included), any `import_module` token that is not a call with a literal name, any `exec` / `compile` / `eval` word
that is not a call (spaces before the `(` allowed) whose code is a literal `.py` file of the tree (`open(P).read()...`,
`Path(...).with_name('x.py').read_text()...`, `compile(` of one, or a name assigned one and otherwise derived only
from itself): an attribute (`builtins.exec`), a quoted name (`getattr(builtins, 'exec')`; only a validated
`compile(` call's third argument, exactly `'exec'`, `'eval'` or `'single'`, may quote one) or a bare name (`f = exec`)
fails; any mention of `builtins` / `__builtins__`, `zipimport`, `pickle` / `marshal` loads, a `getattr(` whose name is
not one plain string literal or is a loader name (`'system'`), a `.lower()` / `.upper()` on a line that names a loader,
a process function (`subprocess.*`, `os.system`, `os.exec*`, `os.spawn*`) not called, or called with any argument that
is not literal, with `sys.executable` or a literal naming an interpreter or shell, or with a keyword such as
`executable=`, `shell=` or `env=`, and a loader module (`subprocess`, `os`, `pickle`, `marshal`, `importlib`,
`builtins` ...) aliased, used bare, reached through a dunder, or a loader name (or `*`) imported from it
(`from os import system`) fail, unless the hit is a reviewed site in `LOAD_SITES` (gate/crates/gate/src/emu.rs),
pinned by path, kind and exact trimmed line; a site that matches no hit fails the emu table; a `+` data path that is neither a tree file nor one the file writes with `open(..., 'w')`, a missing
image, `.map` or `.syms`, or a failed build it needs: FAIL.

| suite | flavours (s per run in the gate, cold) | reason |
|---|---|---|
| fs | release 4.5, telem 10.7 | the ini is parsed at boot before telemetry: a cut or garbage file must never fault (a boot loop); the crash-log write must never fault |
| hang | telem 14.3, ptagent 14.3 | the boot guard and watchdog are the recovery from a build that hangs or crashes before telemetry |
| mem64 | telem 4.0 | boot-time pools over the stock 64 MB wall fail at boot, before telemetry |
| relcrash | release 2.8 | a release kernel stop must end in the SMC cold reboot (#290), or a retail stop locks the console until a power cycle |
| telem | telem 23.9, ptagent 20.8 | the telemetry protocol is the only report and the agent's upload path |
| xnet | telem 0.5, ptagent 0.5 | the telemetry frame through Halo's real XNet: if it breaks, the PC hears nothing |

Six suites since D-proc-116/117 (owner 12-05); the harness (`tests/emu_res.py`, `fatx_sim.py`, `uc_native.py`,
`pf_ids.py`) is not a suite. A change to `gate/emu_suites.toml` selects all six: 99 PASS cold in a gate of 176 s wall
(the six cost about 20 s of suite time on the longest pair). No new suite or check is added without a deletion.

## The code map

crates/codemap ports tools/ctx/codemap.py's generator and `--check` with the views, shape, hooks and card logic
they need (tools/ctx/views, codemap_html.py page data): same inputs, same generated bytes, same verdicts and messages.
On main a full regeneration is byte-identical for all seven reports, hooks.tsv and every card, and `--check` matched
Python on main and on 21 injected faults (task 048e). Python semantics that shape bytes are kept in py.rs (universal
newlines, character lengths, csv quoting, float and string repr, `str.splitlines`); lookaround regexes are hand-expanded.
The untracked offline bundle (map.html, map-data.js, source-data.js) is `gate map` (crates/ctx page.rs, 063a), which
writes the derived files through this crate first.

## The context tools

crates/ctx (#63 063a) is the rest of tools/ctx as subcommands of this one binary: `map` (was
codemap_html.py with views/model.py, memory_facts.py, shape.py, hooks.py, units.py), `pack` (pack.py), `ask` (ask.py),
`commentdiff` (commentdiff.py), `rules` (rules_gate.py) and `paint` (views/paint.py); codemap.py and fragcheck.py
`Sizes` were already in crates/codemap. Same arguments and outputs; argparse errors name `gate NAME` instead of the
script. Parity on main 36cdad47: map.html, map-data.js and source-data.js byte-identical; `pack` on 8 tasks (module,
budget, tooling and C tasks) and `-o` identical; `ask --haiku` and 3 canned worker answers through a fake `ssh`
identical (audit record with the date masked); `rules` identical on main and 7 faults; `commentdiff` identical on
main, a comment-only edit and 3 C / asm faults; `paint` identical (stdout, map.html, paint-metrics.json) with a fake
browser on 5 scenarios. Known difference: commentdiff compares Python files by tokens with the docstrings dropped
(pylex), not `ast.dump`, so the two can disagree on literal spelling: stricter for `1.0` vs `1.00`, trailing commas,
re-bracketing, a moved inline body and implicit concatenation; laxer for the `u''` prefix. Its diff lines are tokens. tests/host/test_ctx_tools.py and test_commentdiff.py became Rust tests (crates/ctx tests/ctx.rs and unit
tests). The page template and views JavaScript stay data: template.rs, tools/ctx/views/*.js and shape.css.

## The repository checks

crates/checks (048g) ports tools/ctx/refcheck.py, `seam_gen.py --check`, `re.py lint` (knowledge.py `lint_names`) and
tools/ctx/fragcheck.py, each run as `gate check NAME` in its own job. Same verdicts, messages and counts: on main and
on 7 injected faults per check for refcheck and re lint, 9 for seamtab and 11 for fragcheck (plus real ranges), the
Python and Rust output matched byte for byte. Python semantics that shape the output are kept: the 3.12 tokenizer's
comment and string spans (refcheck reads prose there), lookbehind regexes hand-expanded, `difflib.SequenceMatcher`
(difflib.rs) for fragcheck's added notes, Counter multisets. The seam programs moved from seam_gen.py into
tools/seam_progs.toml, read by the Rust generator (`vsh.rs`, an assembler for a subset of nv2a-vsh 0.1.12's language,
Unlicense, that rejects whatever nv2a-vsh rejects and encodes the rest identically, checked against nv2a-vsh's own
verdicts on 797 fault edits in src/vsh_cases.json, three of which nv2a-vsh takes and the subset leaves out;
`rc.rs`, tools/aa_eval/rc.py's combiner encoder) and by seam_gen.py, which stays a library (its emulator suite was deleted, D-proc-116);
`gate seamtab --print` is byte-identical to seam_gen.py's output and to the checked-in header. re.py stays the RE
lookup CLI; `re.py lint` hands over to `gate check relint` (`$H720_GATE` or gate/target/release/gate), so
tools/re/box_apply_export.sh is unchanged. test_refcheck.py and test_fragcheck.py became Rust unit tests.

When the check fails only because the size evidence predates the src/ tree (sizes.tsv `source_sha256`), it prints one
`fix:` line naming `gate --fix-codemap`; the check still FAILs. `--fix-codemap` refuses uncommitted src/ changes, builds the
five measured flavours of HEAD (tags cm<sha7>{r,p,,s,pta}) in parallel in a cached worktree, captures sizes.tsv from
them and regenerates hooks.tsv, the cards and the reports; commit the result. Other stale derived files get a
`codemap --write` hint. The asm offsets in sizes.tsv (`@asm` and every asm symbol after the build-tag string) depend on
the length of BUILD_TAG: they describe a `cm<sha7>` build (plus the flavour suffix), so a capture
from builds with a tag of another length moves them without any code change (048h: a `t57c` capture became `cm<sha7>`).

## The integration checks

`gate check integ --base MB [--write-baseline] [--root DIR]` is one gate job (row `integ`; the gate passes the merge base). It builds the code map index
once, on the first check that asks for it (`Ctx::index`), and runs the six checks asm, own, dup, dead, lever and reuse, each one file
under crates/checks/src/integ/ (a slice of #56 replaces only its file). Until then a check reports `SKIP name: reason`; the last line is
`integ: N PASS, N FAIL, N SKIP`, and any FAIL fails the job.

A check judges its findings with `Ctx::judge_set` (key to reason) or `Ctx::judge_counts` (key to N) against `tests/integ_<check>_baseline.txt`:
`#` comment lines, then `key<TAB>reason` or `key<TAB>N` (N above 0). The file only shrinks:

- a finding with no line (new key) FAILs; a line with no finding (stale key) FAILs: delete it;
- a key the merge-base copy (`git show MB:path`) does not list FAILs; a file that does not exist at the merge base is a new baseline and has no copy to be measured against;
- a count above its baseline FAILs, and so does one below it (lower the line); a baseline count above the merge-base count FAILs.

`--write-baseline` writes the file only when none exists, or when the new one is a subset of it (keys dropped, counts lowered; kept keys keep
their reason); a superset is refused with the extra keys named.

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
| regex | the stack check's instruction patterns (Python `re` semantics: leftmost-first, lazy groups, no lookaround needed); the code map's scanners |
| serde_json | docs/modules/modules.json (the memory module's files, fragcheck's living docs); the seam2 combiner submission |
| glob | Python `glob.glob` file sets: the memory module patterns, tests/*.py and tools/**/*.py |
| toml | the selfcheck reads the workspace and member manifests; the gate reads emu_suites.toml and tools/seam_progs.toml (already in the lock, no new crate) |
| sha2 | the build cache key; the code map's source digest (sizes.tsv `source_sha256`); the emulator suite fingerprint; fragcheck's body hashes; the map page's map-data.js digest |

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
checks allows
`many_single_char_names`, `too_many_lines`, `doc_markdown`, `case_sensitive_file_extension_comparisons` and
`missing_panics_doc`, for codemap's reasons (lib.rs). ctx allows `doc_markdown`, `many_single_char_names`,
`similar_names`, `too_many_lines`, `case_sensitive_file_extension_comparisons` and `missing_panics_doc`, for codemap's
reasons, plus item-level `cast_precision_loss` where paint compares probe numbers as Python floats.
No other allow anywhere. The test profile is optimised (`[profile.dev] opt-level = 1`, dependencies at 3): the code map
tests index the whole tree.

```sh
cargo test --workspace && cargo clippy --workspace --all-targets -- -D warnings -F unsafe_code && cargo deny check
```
