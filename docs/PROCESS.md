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
- D-proc-78 / D-proc-79: the merge gate is `cargo run --release -p gate` (run in gate/; `--base origin/main --head HEAD` by default): architecture compliance on the changed code, 20 min hard wall limit, Rust only (gate/README.md); behaviour is proven on hardware. The gate also runs the KEEP emulator suites of `gate/emu_suites.toml`, the few that guard what the console cannot recover from or report (a hang or crash before telemetry, a boot failure, a GPU lock-up, memory corruption that bricks the run, the telemetry link), only when the change touches their modules or helpers, cached by product fingerprint; every other suite is STRIP, and `tests/run_all.py` remains only as their weekly / on-demand emulator tier until later slices port or retire it; checks with shrinking baselines are listed in INVARIANTS (D-proc-70) and memory (D-proc-52).
- D-proc-81: all host tooling from here on is Rust, for speed and efficiency; anything that runs on the console stays C (or assembly). New tests and gate checks are Rust; existing Python only shrinks (gate/python_baseline.txt). [check: gate lang]
- D-proc-82: everything the gate runs is Rust, in the single `gate` application (subcommands, no separate host binaries); Python the gate does not run is out of scope for porting and stays shrink-only under D-proc-81. [check: gate lang]
- D-proc-68 / D-proc-63: each ticket carries a route block; `tools/pm/routing/route.py` picks the cheapest agent proven on that ticket class (3 of the last 4 passed; demoted on 2 of the last 3 failed) and trials a cheaper one every third ticket; outcomes are recorded only through `route.py record`. Anthropic models only: push Haiku and Sonnet as far as they go, Opus where they fail. D-proc-62 / D-proc-64: work for the small-piece lane is handed out as located pieces (sites found first, a checker per piece) of at most 2 files and 800 lines read; the router enforces the limit (piece_lines, files). [check: tests/host/test_routing.py]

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
