# Process

How work reaches this repository. Product rules are in [INVARIANTS](INVARIANTS.md) and the module documents; this page holds the owner's decisions about the working loop, one line each with its ID. A rule here is either enforced by a check or written once; anything else is dropped (D-proc-35).

## Where things live

- D-proc-76 / D-proc-77: this GitHub repository is the only code home; work happens on branches of it and lands by pull request; no second checkout, copy or layout is kept that could be mistaken for the source.
- D-proc-29: tickets are GitHub Issues in this repository and go public with it at the V2 release, so write them accordingly; README stays blank until then; the owner's verbatim log and the PM journal stay local.
- D-proc-31: docs are minimal: INVARIANTS, this page, ARCHITECTURE, one living design doc per module and the generated code map (not committed).
- D-proc-44: bugs and live work are Issues; close superseded ones with a reason and mark duplicates instead of keeping parallel lists.
- D-proc-49: the project folder holds one clean clone of this repository beside the local-only parts (game files, builds, telemetry, screenshots, the agent folder); redundant copies may be removed.
- D-proc-50: anything that stacks (builds, captures, worktrees) is cleaned periodically; local-only evidence is kept.
- D-proc-75: an existing test method (for example the active-camo toggle) is recorded in the RE ledger and documented as a recipe here or in its module, so it is not rediscovered.

## Branches, checks and merge

- D-proc-42: main is pull-request-only, kept by the pre-push hook `tools/hooks/pre-push` in every checkout (GitHub does not enforce branch rules on a private free repository). [check: tests/host/test_push_hook.py]
- D-proc-41: repository settings (branch protection, Issues) are changed through the browser with the owner signed in.
- D-proc-78 / D-proc-79 / D-proc-86: the merge gate is `cargo run --release -p gate` (run in gate/; `--base origin/main --head HEAD` by default): architecture compliance on the changed code, 10 min hard wall limit (D-proc-86, was 20 min), the gate itself in Rust (gate/README.md); behaviour is proven on hardware. The gate also runs the six emulator suites of `gate/emu_suites.toml` (emu_hang, emu_fs, emu_mem64, emu_relcrash, emu_telem, emu_xnet: what the console cannot recover from or report, D-proc-116/117), only when the change touches their modules or helpers, cached by product fingerprint; checks with shrinking baselines are listed in INVARIANTS (D-proc-70) and memory (D-proc-52).
- D-proc-86 (owner 11-29, supersedes D-proc-81 / D-proc-82 / D-proc-85): the gate wall limit is 10 min; no language rules for host tooling (pick what removes the bottleneck); console code is C/asm. The objective is to find and reduce process bottlenecks. [check: gate wall limit]
- D-proc-68 / D-proc-63: each ticket carries a route block; `tools/pm/routing/route.py` picks the cheapest agent proven on that ticket class (3 of the last 4 passed; demoted on 2 of the last 3 failed) and trials a cheaper one every third ticket; outcomes are recorded only through `route.py record`. Anthropic models only: push Haiku and Sonnet as far as they go, Opus where they fail. D-proc-62 / D-proc-64: work for the small-piece lane is handed out as located pieces (sites found first, a checker per piece) of at most 2 files and 800 lines read; the router enforces the limit (piece_lines, files). [check: tests/host/test_routing.py]

## Author pre-check (#155)

Each mechanical gate failure should cost an author one round. In the worktree root, with `~/.cargo/bin` on PATH. Below, `gate` means `cargo run --release -p gate --manifest-path gate/Cargo.toml --` run from the worktree root.

- New worktree: `tools/wt_setup.sh task/N-name /home/claude/wt/N` (creates it and copies the git-ignored `base/` and `re/maps/`). Without `base/` the gate stops at once and prints the `cp -a /home/claude/ref/base base` fix.
- Fast integration pre-check (seconds, not the 3-minute full gate): `gate check integ --base $(git merge-base origin/main HEAD)`. Run it before every full gate. It holds the `asm` baseline (the count of non-blank, non-comment lines of each file under `src/asm/` may only shrink, for example `70_crash.asm` stays at or under 514; a new global label, a name ending in `:`, also fails as a new `label <name>` row in `tests/integ_asm_baseline.txt`; move code out, never raise the baseline), the `own` rule (a call from one module into another must name a symbol listed for the callee in `docs/modules/entries.toml`; add the entry or call an existing one), and `dup`, `dead`, `lever`, `reuse`.
- After any `src/` edit run `gate codemap --fix-drift` first (works on an uncommitted tree): it renumbers the cited lines of `docs/codemap/flow.json` and `figures/*.json` from their quoted text, then regenerates hooks.tsv, cards and reports. Commit `docs/codemap`. A citation whose text no longer exists is a real error and is left for you; one whose text is on a prototype and its definition goes to the definition (#185); only text on several definitions is not guessed: the gate prints "ambiguous: N candidates at lines ..." and you set the line.
- Code map after moving or adding functions, in this order (#185): (1) `gate codemap --fix-drift` (works uncommitted); if it prints rows for `descriptions.tsv`, append them and replace their two texts, run it again; (2) `git add -A src && git commit`; (3) `gate --fix-codemap` (size evidence: builds five flavours of HEAD; it refuses uncommitted `src/` before doing anything); (4) commit `docs/codemap`. `--fix-drift` ends with a `next (in this order)` line when steps 2-3 are still needed.
- Fast cave check (#159, 10-30 s, any tree state, no commit needed): after any `src/` edit that adds code, `cargo run -q --release --manifest-path gate/Cargo.toml -p build --bin h720-build -- --root . --cave-check --telem --study` (study is the largest C module; `--telem`, `--playtest`, `--playtest --agent` and no flag check the others; `--opt O3` the O3 caves; `--guard` and `--owner-test` flavours are not supported by the check, and `--study` without `--telem` is refused). It compiles and links the C module alone and compares it with the flavour's cave room (`CAVE_SIZES` minus the C offset). An overflow prints the bytes over and the fix (D-arch-13: grow the cave in flavour.rs, page-aligned). It does not see the asm part or the image end; `--fix-codemap` still does.
- D-proc-116/117 (owner 12-05, #374/#376): the emulator tier is cut to the six suites above plus their harness (`tests/emu_res.py`, `fatx_sim.py`, `uc_native.py`, `pf_ids.py`); the other 41 suites, their helpers, `tests/run_all.py` and `tests/known_failures.txt` are deleted (this retires the author `--touched` step of D-proc-112 and the run_all slot and wall rules of D-proc-113). Behaviour is proven on the console. The author test step is the gate. Freeze: no new emulator suite or emulator check is added without deleting one. The 6-slot pool of `tools/cpu_slots.py` stays for builds and the gate.
- D-proc-113 (owner 12-04, #347): one machine-wide pool of 6 CPU slots (`tools/cpu_slots.py`, flock files in `/home/claude/.cache/cpu-slots`; Rust side `gate/crates/gate/src/pool.rs`) is shared by every agent's builds and the gate, so two runs never put more than 6 busy processes on the 6 cores. `tools/build_all.py` takes one slot per build.py process; a run that finds none free waits and prints `slot wait N s` apart from its wall (job and build seconds start after the slot). The gate keeps its whole-run lock (#74) and, after it, takes ALL the slots (its jobs are multi-threaded cargo and test runs, so one slot per gate job would let a neighbour's load into the 600 s wall); the wait for the lock and the slots is the `lock wait`, not in the wall, and jobs under the gate run with `CPU_SLOTS_HELD` so a build inside the gate takes no slot. `tools/build_all.py` builds a snapshot of HEAD (`builds/.snap`, a detached worktree), so the author's tree can stay dirty and be edited during a long build; uncommitted edits are not in the build.

## Machines

- D-proc-66: the worker box is retired; tests and gates run in WSL on the laptop. No local-model work.
- D-proc-67: WSL has 6 of 12 threads and 8 of 16 GB (`.wslconfig`); gate wall time must come down within that.
- D-proc-23: numpy and Pillow in the PC's Python are approved (reinstall or upgrade needs no new question); any other Windows-side install needs the owner.
- D-proc-36: code-understanding tools may be installed in WSL for evaluation without asking.
- D-proc-34: the console-driving tools stay in the repository (`tools/hw.py`, `tools/xbox_agent.py`, `tools/hw_bridge.py`, `tools/agent_supervisor.pyw`, `tools/measure/`); the console is driven only through agent jobs.

## Usage and scheduling

- D-proc-14 / D-proc-18a: check usage before every launch; keep the 5-hour window under 90 %; the weekly stop line is 100 minus the days left to the Friday 18:00 reset.
- D-proc-17: the PM may loosen or remove its own process constraints, judged by tickets completed per token.
- D-proc-21 / D-proc-72: no scheduled check-ins or nightly jobs; work is driven by results arriving and by owner messages.
