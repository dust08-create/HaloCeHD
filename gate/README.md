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
cargo run --release -p gate -- emu-list [--root DIR]     # the emulator suite table and each KEEP suite's helpers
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
  flock files in `/home/claude/.cache/cpu-slots`; `tests/run_all.py` and `tools/build_all.py` take one slot per process), waiting for
  those runs to finish; that wait is part of `lock wait`, not of the wall. Its jobs carry `CPU_SLOTS_HELD`, so a run_all inside the gate takes none.
  A full gate, `gate with-lock` and `--fix-codemap` started by a process that itself holds a slot (`CPU_SLOTS_HELD` names a live ancestor in this pool: a
  run_all job, a build_all build) refuse at once with `refusing to wait for all CPU slots` and a non-zero exit, instead of waiting for its own slot (#362).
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
| host test_* | each tests/host/test_*.py module as its own job (`python3 -m unittest discover -s tests/host -p <file>`); a module listed in `HOST_SHARDS` (gate/crates/gate/src/main.rs: test_console_budget, 4) runs as N jobs `host NAME K/N`, each with `H720_SHARD=K-1/N`, and the module's `load_tests` keeps one balanced part (#278) | always |
| hw tests K/N | `python3 tests/test_hw.py --shard K/N` for the `HW_SHARDS` (12) parts of tests/test_hw.py (tools/hw.py against a mock agent, 212 tests, ~11 min whole, ~2 min as 12 parts); a part that fails with at most 3 tests reruns those alone once (the tests use real-time windows and the host stalls); every test is in exactly one part (#278) | a `tools/hw*.py`, `tools/measure/hw_*.py`, `tests/test_hw.py`, `tests/hw_run_fixture.py`, `tools/prof_run.py` or `tools/deploy_safety.py` change |
| gate tests | `cargo test --workspace` of this workspace (the checks' unit tests), with `CARGO_INCREMENTAL=0` and `CARGO_PROFILE_DEV_DEBUG=0` (a fresh target dir: cold compile 136 -> 110 s alone, 048i) | always |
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

## Emulator suites

D-proc-78 keeps behaviour on hardware, so the gate runs only the emulator suites that guard what the console
cannot recover from or report: a hang or crash before telemetry is up, a boot failure, a GPU lock-up, memory or
arena corruption that bricks the run, the telemetry link itself. `emu_suites.toml` classifies every
`tests/emu_*.py` once, KEEP (with the modules it covers, the flavours it runs on and the concrete reason) or STRIP
(the default, with a one-line reason); STRIP suites stay runnable in the weekly / on-demand tier,
`python3 tests/run_all.py`. `gate emu-list` prints the table and each KEEP suite's helpers.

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
the head tree and is judged as tests/run_all.py's `allok` (exit 0, no check line printing FAIL, at least one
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

| suite | class | flavours (s per run, run_all -j 6 on main 157296e3) | reason |
|---|---|---|---|
| arena | KEEP | release 0.4, telem 1.0 | the offscreen arena overlays live render targets: an overlap or leak corrupts D3D surfaces or exhausts contiguous memory, a GPU fault with no telemetry out |
| d3d_rt | KEEP | release 1.0, telem 0.8 | D3D releasing the swap-chain front frees the frame buffer: a hard lock (HW 10-23) |
| fs | KEEP | release 9.2, telem 11.2 | the ini is parsed at boot before telemetry: a cut or garbage file must never fault (a boot loop); the crash-log write must never fault |
| fz | KEEP | release 0.2, telem 0.2 (#250: the nine "249" checks of emu_gpu's SEAM section, which took a 6 min run, alone, plus the .smm file-full fixture (sem_wstep): 10 checks; runs when src/fsx.c or src/seam*.c change) | the Z: cache budget (47 MiB for .sm + .smm, 4 MiB floor, LRU, the loaded map's file pinned): a wrong rule evicts the pinned map file or takes the space Halo's own Z: slots need, with no telemetry out |
| gown | KEEP | release 0.4, telem 0.4 | never push inside a D3D draw (a PGRAPH error locks the GPU); on telem the PGRAPH error-path hook 0x18A630 is the report path for that lock-up |
| hang | KEEP | telem 5.0, ptagent 5.0 | the boot guard and watchdog are the recovery from a build that hangs or crashes before telemetry |
| mem64 | KEEP | telem 0.8 | boot-time pools over the stock 64 MB wall fail at boot, before telemetry |
| pbc | KEEP | release 0.6, telem 0.8 | a push-buffer JUMP replayed before GET passed corrupts the push buffer: a GPU lock-up |
| playtest | KEEP | ptagent 37 alone, 59 in a cold gate (048i: the privileged-instruction hook filtered in C; was 248 alone, 395-820 in a gate) | pt_boot installs the #UD IDT gate and the XAPI crash filter writes the crash folders: a broken gate or filter turns a crash into a triple fault or a lost report (BUG-003); no section filter exists, so the whole suite runs, on ptagent only |
| telem | KEEP | telem 29, ptagent 28 alone (048i: the INT 0x80 virtual TSC in C; were 124 / 120) | the telemetry protocol is the only report and the agent's upload path |
| xnet | KEEP | telem 0.4, ptagent 0.4 | the telemetry frame through Halo's real XNet: if it breaks, the PC hears nothing |
| bug042 | STRIP | telem 0.2, study 0.2, ptagent 0.4 | dev probes; telemetry and the screen show a wrong stop or clear |
| cbsp | STRIP | release 4.6, telem 10.6, playtest 4.8, ptagent 5.4 | collision BSP equivalence; gameplay the console shows |
| dbg | STRIP | release 1.4, telem 1.8 | values to review, no checks; the ini path is in emu_fs |
| dev | STRIP | release 0.2, telem 3.8, study 3.4, playtest 0.4, ptagent 3.2 | dev CPU ledger and erasure; telemetry and the byte rows |
| fa | STRIP | release 1.0, telem 28.6, study 29.3, playtest 0.8, ptagent 29.3 | frame-time buckets; telemetry reports them |
| fps | STRIP | 0.6-0.8 on release, telem, playtest, ptagent | pacing; measured on the console |
| fr | STRIP | telem 0.4 | flight recorder contents; the console reports a bad record |
| game_helpers | STRIP | 0.4-0.6 on all five | memmove / ip_copy; a fault is caught by the crash catcher with telemetry up |
| geaa_stress | STRIP | telem 665 (FAIL on main) | performance and visual; playtest and telemetry |
| gov | STRIP | release 37, telem 58, playtest 41, ptagent 52 | governor steps; telemetry |
| gpu | STRIP | 770-900 per flavour (ptagent timed out at 900) | gpu_ctx and SEAM / model state; pictures on the console. Its run_all jobs: contrast 337-900, seammodel 596-900, seambudget 9-15, seamtime 2-3, wcread 900 (timeout) |
| hyb | STRIP | release 0.2, telem 4.4, playtest 0.2, ptagent 4.8 | culler hybrid, dev-only and off by default; telemetry |
| interp | STRIP | 0.6-1.0 | interpolation; visual |
| menu | STRIP | SKIP (needs re/maps/ui.map) | menu trees; visual |
| nmx | STRIP | 0.4-0.6 | node-matrix skip; visual, telemetry |
| perf | STRIP | release 90, telem 289, playtest 82, ptagent 330 | occlusion and costs; measured on the console |
| prof | STRIP | telem 2.4, study 2.6 | sampling histogram; telemetry |
| rangekey | STRIP | release 14, telem 204, playtest 18, ptagent 186 | cull range key; visual, telemetry |
| res | STRIP | SKIP in that run (run_all skips it without the v2.2 reference; the suite itself runs and skips only the two v2.2 comparisons) | resolution machinery; visual; the boot code it touches is guarded by arena, fs, hang and mem64 |
| shadows | STRIP | 0.4-0.8 | shadow equivalence; visual |
| shb | STRIP | 26-40 per flavour | batch policy; visual, telem lifetime checks (layout corruption stays in emu_arena) |
| shots | STRIP | release 30, telem 27, playtest 308, ptagent 349 (wcreadshots release 42) | screenshots; user-triggered, visible |
| t0d | STRIP | release 0.4, telem 7.5, playtest 0.2, ptagent 6.0 | measurement probes; telemetry |
| t0d2tools | STRIP | telem 19, ptagent 17 | PC-side bench tools, not product |
| trap | STRIP | 0.2-0.4 | BUG-046 diagnostic; telemetry |
| tt | STRIP | study 0.4 | tick-study thunks; telemetry |

The whole matrix took 2,931 s of wall at -j 6 (times above are under that load). In the gate on an otherwise idle
WSL the 18 KEEP pairs cost about 320 s of suite time cold: emu_playtest on ptagent (145 s) is the critical path,
emu_telem about 63 s per flavour, every other pair under 9 s (each run includes about 1 s of toolchain probing); a
warm run is a cache hit per pair. Gate walls (task 048f): the branch against main, all 10 suites selected by the
table change, 166 s cold; with the first 8 suites, 73 s cold / 54 s warm; a comment in src/dev/hang.c (module
crash: then fs, hang, telem; now also playtest) 97 s cold / 15 s warm; a tools/README.md change 57 s with no suite
and no build.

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
`rc.rs`, tools/aa_eval/rc.py's combiner encoder) and by seam_gen.py, which stays a library for tests/emu_gpu.py;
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
