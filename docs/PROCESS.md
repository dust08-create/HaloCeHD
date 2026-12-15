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

- D-proc-42: main is pull-request-only, kept by the pre-push hook `tools/hooks/pre-push` in every checkout (GitHub does not enforce branch rules on a private free repository). [check: push-hook]
- D-proc-41: repository settings (branch protection, Issues) are changed through the browser with the owner signed in.
- D-proc-78 / D-proc-79 (retired) / D-proc-86: the merge gate is `h7 gate --merge` (docs/modules/gate.md): architecture compliance on the changed code, no per-check time verdict (retired by #873, D-proc-263; one whole-gate limit of 600 s remains), the gate itself Go (D-proc-142..144); behaviour is proven on hardware. Checks with shrinking baselines are listed in INVARIANTS (D-proc-70) and memory (D-proc-52); a new baseline file must be listed in `tools/h7/data/baselines.txt` first (#757).
- D-proc-86 (owner 11-29, supersedes D-proc-81 / D-proc-82 / D-proc-85): the per-check time verdict was retired by #873 (D-proc-263), one whole-gate limit of 600 s remains; no language rules for host tooling (pick what removes the bottleneck); console code is C/asm. The objective is to find and reduce process bottlenecks. [check: tools/h7/runner.go]
- D-proc-68 / D-proc-63 (the router code `tools/pm/routing/` was archived in #761; this is the rule it implemented): each ticket carries a route block; the router picks the cheapest agent proven on that ticket class (3 of the last 4 passed; demoted on 2 of the last 3 failed) and trials a cheaper one every third ticket; outcomes are recorded only through `route.py record`. Anthropic models only: push Haiku and Sonnet as far as they go, Opus where they fail. D-proc-62 / D-proc-64: work for the small-piece lane is handed out as located pieces (sites found first, a checker per piece) of at most 2 files and 800 lines read; the router enforces the limit (piece_lines, files). [check: none since #757; its test moves with the PM-tooling port, #737]
- D-proc-107: a SIMD line in every author and review brief (the board #58 rules list; the decision's own wording is not on any issue).
- D-proc-120 (owner 12-06, #55): the asm port includes a split-screen hardware check before #55 is called done. Quote: "Yes Worth a check".
- D-proc-121 (owner 12-06, #432): a hardware job that changes a game or mod setting restores the setting it found, before the lease is released, even when the job fails.
- D-proc-122 (owner 12-06, #435): compliance is found by tools, not by the owner: an automated audit of every rule over all existing C and asm; every finding becomes a ticket or a shrink-only baseline line, and the gate enforces each rule.
- D-proc-123 (owner 12-07, #435, Q7): the "no ticket refs in comments" rule is retired; the stray "governor" comments are cleaned up.
- D-proc-290 (owner 12-14, #866, replaces D-proc-124): a gate check with no FAIL in any gate run since the 50th most recent merge run is skipped by `h7 gate` and shown as expired (`h7 check ID` still runs it); core checks (emails, local_path, build, cave, isa, release, devcost) never expire.
- D-proc-125 (owner 12-07, #435, Q11): the #54 shrink test is proven on hardware.
- D-proc-126 (owner 12-07, #435, Q12): the #426 cold boot runs through `crash_test_job` (archived in #634 S9; the cold boot is now driven with `xbx`); if it hangs, the owner power-cycles the console.

## Author pre-check (#155, #757)

Each mechanical gate failure should cost an author one round. `h7` is installed at `toolchain/bin/h7.exe` (`go build -o toolchain/bin/h7.exe ./tools/h7`); `h7 help` is the whole surface.

- New worktree: `h7 wt task/N-name wt/N` (creates it and copies the git-ignored `base/defaultHaloCE.xbe`, sha-checked, and `re/maps/`). `h7 wt --remove wt/N` removes it. A checkout elsewhere sets `H7_BASE_XBE=<file>`.
- Author pass (seconds): `h7 check` judges the working tree against `origin/main` and runs only the checks the diff selects; `h7 check asm own -v` runs named ones and says why. It holds the `asm` baseline (non-blank, non-comment lines of each file under `src/` only shrink; a new global label also fails; move code out, never raise the baseline), the `own` rule (a call from one module into another must name a symbol listed for the callee in `docs/modules/entries.toml`), and `dead`, `dupbin`, `lever`, `reuse`, `reuse_asm`, `stack`, `meter`, `isa`.
- Fast cave check (10-30 s, any tree state, no commit needed): `h7 cave` (all three flavours in parallel; `h7 cave dev` for one). An overflow prints the bytes over; D-arch-13: grow the cave in `src/recipe/flavours.tsv`, page-aligned.
- Merge verdict: commit, `h7 merge-check` (does HEAD merge with origin/main), then `h7 gate --merge` (builds and judges the merge result, stamps `builds/gate/<head>.json`; contract in docs/modules/gate.md). Release byte delta: the gate prints `release: identical to main (sha)` or the module deltas (C module, asm part, image); authors quote that line on the ticket; never compare symbol files by hand.
- The code map is generated, not committed (D-proc-31, #753): `h7 map [TAG]` writes `builds/codemap/TAG/`; `docs/codemap/descriptions.tsv` is the hand-written input and a missing description prints a draft row, never blocks.
- D-proc-116/117, superseded by D-proc-232 Q1 and #757: the emulator suites and their harness are archived; behaviour is proven on the console. Freeze: no new emulator suite or emulator check.
- D-proc-113 (owner 12-04, #347), retired with the Python it governed (#757): `cpu_slots` and `build_all` are archived; `h7 build --all` builds the flavours in parallel inside one process and shares one content-addressed cache (`%LOCALAPPDATA%/h7/cache`, keyed on the git tree id of `src/`), and contention is judged by the per-check budgets.
- D-proc-128 (owner 12-07, #458): "go ahead and implement" the PM's three fixes for agent friction and token cost. Now: (1) `h7 check` is the one pre-gate command and the first gate run passes when it passes; (2) one shared build cache, the h7 cache above; (3) a `DESIGN:` line before any new gate check (pm_guard).
- D-proc-129 (owner 12-07, #455): "as long as overlapping runs still come in under the 10 minute limit for gates, it's fine, maybe have agents check system load first to see if another gate can run?" Rule: gate runs may overlap while each stays under its wall budget.
- D-proc-130 (owner 12-07, #487): console checks start from a saved scene (`agent/hw_scenes.json`, `scene-load`) that shows the effect under test, never a bare level load waiting out an intro; owner: "Why are we not using the saved vista scene with the pistol that has 2x zoom rather than loading a level and just guessing when the intro cutscene is gonna end?" A measure brief carries a `SCENE:` line (or `SCENE-NONE` with a reason), refused by pm_guard otherwise.

## Machines

- D-proc-66: the worker box is retired; tests and gates run in WSL on the laptop. No local-model work.
- D-proc-67: WSL has 6 of 12 threads and 8 of 16 GB (`.wslconfig`); gate wall time must come down within that.
- D-proc-23: numpy and Pillow in the PC's Python are approved (reinstall or upgrade needs no new question); any other Windows-side install needs the owner.
- D-proc-36: code-understanding tools may be installed in WSL for evaluation without asking.
- D-proc-34: the console-driving tools stay in the repository (`tools/hw.py`, `tools/xbox_agent.py`, `tools/hw_bridge.py`, `tools/agent_supervisor.pyw`, `tools/measure/`); the console is driven only through agent jobs. SUPERSEDED by D-proc-142..144 (#624, #634): those tools and the job flow are archived locally, the console is driven only through `xbx`.

## Usage and scheduling

- D-proc-14 / D-proc-18a: check usage before every launch; keep the 5-hour window under 90 %; the weekly stop line is 100 minus the days left to the Friday 18:00 reset.
- D-proc-17: the PM may loosen or remove its own process constraints, judged by tickets completed per token.
- D-proc-21 / D-proc-72: no scheduled check-ins or nightly jobs; work is driven by results arriving and by owner messages.
- D-arch-125 (owner 12-05): after the asm port (#55) is done, clean up all the existing C so it is organised to the new layout, then make sure the code map and the owner's code map view work so he can review the clean layout.
- D-arch-158 (owner 12-07, quoted on #55): besides the needed tooling and process fixes, the asm migration stays the priority, followed by a refactor pass on all the C code (#475) so every piece has correct ownership and cross-module interactions among the architectural modules (profiler, governor, scheduler); where a module is still incomplete, the code carries a clearly marked temporary / transitional flag so it is fully refactored once the owning module is done. Order: tooling and process fixes, then #55, then #475.
- D-arch-159 (owner 12-07, #233, #477): after the asm migration (#55) and before the #475 refactor, every module gets a skeleton / backbone and a closed design for its ownership (scheduler, memory manager as the only allocator, the profiler request API). The #477 skeleton slices may start early where migration slices need somewhere to register.
