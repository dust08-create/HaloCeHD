# Halo720: start here

For whoever works on this project next, person or agent, with any tool. It names no provider on purpose. Keep it short: replace a line rather than adding one.

## What this is

A mod that turns the original Xbox release of Halo: Combat Evolved into an HD, high-frame-rate game on real consoles: 480p to 1080i, better edge anti-aliasing (GEAA), occlusion culling, frame interpolation, a governor that trades quality for frame time, and our own kernel. The mod is C and assembly placed in a "cave" added to the game's `.xbe`. The console is a Pentium III (MMX and SSE1 at most) with an NV2A GPU. Priorities, in order: performance and memory on the console, correctness on real hardware, small code.

| Folder | Holds |
|---|---|
| `src/` | the mod; one owner module per file (`docs/modules/modules.json`) |
| `src/recipe/` | how an image is built: flavours, patches, the pinned kernel |
| `oxos/` | our kernel, a fork of kooscode/oxos (GPL-2.0), without any key |
| `loader/` | standalone loader (GPL-2.0, separate program) |
| `tools/` | PC programs, all Go: `h7` (build, checks, merge), `xbx` (console), `re` (reverse-engineering lookup), `oxosbuild`, `scratch` |
| `re/` | names, types and facts about the stock game |
| `docs/` | [ARCHITECTURE](docs/ARCHITECTURE.md), [INVARIANTS](docs/INVARIANTS.md), [PROCESS](docs/PROCESS.md), one document per module in `docs/modules` |

## Where the state is

- **Issue #58 is the board**: what is in progress, what waits on the owner, what comes next. Read it first; rewrite it when the state changes.
- Every other issue is one piece of work. Owner decisions are comments on the issue they belong to, with an ID (`D-arch-N`, `D-proc-N`); `h7 decision D-arch-N` finds one. A later decision wins; not every older one is marked as replaced (#862).
- Nothing on a PC is project state, except the local files below.

## Local files, never in this repository

The repository is public. Never commit or post: game, kernel or BIOS bytes, screenshots, memory dumps, keys, EEPROM contents, drive serials, local paths, personal data.

- `defaultHaloCE.xbe`, the stock game executable (owner's copy). `h7` checks its checksum.
- The stock game's map files and the Ghidra export (decompiled game code), used by `re`.
- Microsoft's Xbox SDK documentation.

## Set up and build (Windows)

1. Install git, the GitHub CLI `gh` (logged in with push rights; `h7 merge` uses it to open the pull request and close the issue), Go (version in `go.mod`), NASM 3.02, LLVM (clang and lld-link) and the `i686-elf` gcc 13.3.0 compiler: recipe in [tooling](docs/modules/tooling.md), "Windows toolchain". Set `H720_TOOLCHAIN` to the folder with `i686-elf-gcc.exe`, unless the checkout lives beside a `toolchain/bin` folder.
2. `go build -o ../toolchain/bin/h7.exe ./tools/h7`, the same for `xbx` (`./tools/xbx`), `re` and `scratch`. `h7 help` and `xbx help` describe every command.
3. Point `H7_BASE_XBE` at the stock executable, or put it in `base/`.
4. Build both OXOS kernels from `oxos/` with the `tools/oxosbuild` commands in `src/recipe/kernel.tsv`: `-watchdog 0` for `release` (`size`/`sha256`, no watchdog/crash exports `448..451`, **0** dev bytes in release) and `-watchdog 1` for `playtest`/`dev` (`dev_size`/`dev_sha256`, full watchdog + `448..451` inside the 10 MB dev/playtest bucket). Register both locally: `h7 kernel FILE --map MAP`. Both must match their pinned checksums.
5. `git config core.hooksPath tools/hooks` (refuses direct pushes to main).
6. `h7 build TAG --all` builds the three flavours: `release` (players), `playtest` (testers), `dev` (network control through `xbx`).

Builds are reproducible: the same commit and the same TAG give the same bytes anywhere. A different TAG changes the checksum. Reference, commit 5207bf56 with TAG `gate`: release SHA-256 starts with `1a7c6590`.

## Work on a ticket

1. Folder layout the tools expect: `PROJECT/HaloCeHD` (the one checkout, on main), `PROJECT/wt/N` (a worktree per ticket), `PROJECT/toolchain/bin` (compiler and built tools). One issue, one branch `task/N-name`, one pull request with `Closes #N`. `h7 wt task/N-name wt/N` makes a ready worktree. Search the code, the modules' documents and the issues before writing anything: most wasted work here was rebuilding something that existed.
2. While working: `h7 check` (seconds, only what the change touches). Before review: commit, then `h7 gate --merge`.
3. Every merge needs a review by someone other than the author, who checks claims against the code or the console, not against the description.
4. Push the branch (`wt/N` must equal `origin/BRANCH`), then `h7 merge N` gates the merge result, updates `H7_STATE/values.tsv` (`hw/bank`, `tools/bank/<tool>`, `best/hw/*`), and merges settled `Closes #N` PRs into `main` (intermediate `Parent: #N` slices must target the issue integration branch `task/<N>-*`, never `main`, `#1222`). Independent reviews come from GitHub PR reviews (`APPROVED` or a PR review/comment containing `REVIEW: OK` dated at or after the branch HEAD commit time); never fabricate a review.
5. Runtime/visual PRs must satisfy `#1151` + `#1222` (`check_hw_proof.go`): `Caller: <file:func>` (or `unwired-helper`), fresh `HW-Receipt: <repo-relative-json>` (`verdict: PASS`; multiple receipts allowed and unioned across scenes), `--cov-branch` all-branch basic-block coverage on non-dev `src/*.c` closeouts (or owner `branch-waive <file:line>`), and `Visual-Shot: <path-or-url>` for visual paths. Report on the issue, including what was not tested.

Size & backbone rules (`tools/h7/data/targets.tsv`, `#1153`, `#1222`):
- **Unified exchange-rate banks (`#1222`):** Console release XBE uses one unified `hw/bank` (`1.0 ms` CPU = `1.0 ms` GPU = `1.0 MB` release RAM = `300 pts`; `1% = 100 pts` fee on feature close, `0` on `H7_BUG=1` / `Kind: bug`, max bank `600 pts`; `frame_us` is a per-scene stall guardrail, `118 MB` physical RAM cap is non-waivable; `xbe/release/bytes` is `report`). Each PC tool executable (`h7`, `xbx`, `oxosbuild`, `xbepack`, `re`, `scratch`) has its own isolated `tools/bank/<tool>` (`1%` code = `1%` CPU = `1%` Peak RSS = `100 pts`; zero cross-tool or tool↔console borrowing; Go edits require `h7 ab-tool` or owner `tool-waive <tool>`).
- **Two RAM buckets:** `118 MB` release vs. `10 MB` dev/playtest reserve (`D-arch-237`; `src/dev/` and `src/playtest/` live outside Memory Manager enforcement).
- **Backbone gates (`#1153`):** `bb-memory`, `bb-pf-gov` (`src/dev/*` exempt), and `bb-sched` enforce module boundaries via shrink-only `tools/h7/data/*_exceptions.tsv`.
- **Tool code & checks:** Each PC tool executable ratchets down on owning issue closure (`tools/h7/checks` requires an owner grant). Only the owner grants exceptions.

## The console

- Only through `xbx`, one user at a time: `xbx --ticket N seat take`, and `seat release` when done. It needs the dev flavour running.
- `xbx run LOCAL.xbe` stages and warm-relaunches a scratch build (it checks local `kernel.tsv` `dev_sha256`/`sha256` against live `ks_idw` unless `--allow-kernel-swap` is passed). `xbx relaunch` (and `xbx map` from inside a level) warm-restarts the game.
- **`xbx` has NO cold-reboot commands** (`launch` and `reboot` are removed and refuse with exit 2). If a cold reset is ever required, ask the owner directly.
- Anything drawn needs a hardware check with a picture (`Visual-Shot:`), in a scene that shows the effect.
- Never write the flash, the EEPROM, the disk's configuration area (sectors below 0x400) or drive C. Never raise the disk write level with `xbx writes`. Never print or store the disk key, the EEPROM or drive identity. Replace `default.xbe` only with `xbx install` (works on OXOS since `#1154`; accepts only a build already running), and ask the owner first.
- Playtest/dev crash recovery overwrites a single `h720\crash\CRASH.BIN` (or `h720dev\crash\CRASH.BIN`) via OXOS exports `450`/`451`. A locked console is not a disaster: say so and ask the owner to reset it.

## Working with the owner

The owner decides direction, visual trade-offs, exceptions to a rule and anything published outside this repository. Say what happened first, in plain language; say plainly what was not checked or failed. Record a decision on its issue the same day. Ask before deleting, downloading or installing anything.
