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
4. Build the kernel from `oxos/` with the command in the `build` row of `src/recipe/kernel.tsv`, then register it: `h7 kernel DIR/oxoskrnl.flat.exe`. It must match the pinned checksum.
5. `git config core.hooksPath tools/hooks` (refuses direct pushes to main).
6. `h7 build TAG --all` builds the three flavours: `release` (players), `playtest` (testers), `dev` (network control through `xbx`).

Builds are reproducible: the same commit and the same TAG give the same bytes anywhere. A different TAG changes the checksum. Reference, commit 5207bf56 with TAG `gate`: release SHA-256 starts with `1a7c6590`.

## Work on a ticket

1. Folder layout the tools expect: `PROJECT/HaloCeHD` (the one checkout, on main), `PROJECT/wt/N` (a worktree per ticket), `PROJECT/toolchain/bin` (compiler and built tools). One issue, one branch `task/N-name`, one pull request with `Closes #N`. `h7 wt task/N-name wt/N` makes a ready worktree. Search the code, the modules' documents and the issues before writing anything: most wasted work here was rebuilding something that existed.
2. While working: `h7 check` (seconds, only what the change touches). Before review: commit, then `h7 gate --merge`.
3. Every merge needs a review by someone other than the author, who checks claims against the code or the console, not against the description.
4. Push the branch (`wt/N` must equal `origin/BRANCH`), then `h7 merge N` gates the merge result and merges it. It reads the review from the plain-text file `PROJECT/.claude/pm/models.tsv` (the folder name is historical; any tool can write it): a tab-separated line `YYYY-MM-DDTHH:MM`, `outcome`, `N`, `review`, reviewer, `ok`|`fail`. Only the latest review line of the ticket counts, so a later `fail` cancels an earlier `ok`, and it must be dated at or after the branch's last commit (to the minute). It records a review that happened; never write one for a review that did not.
5. Report on the issue, including what was not tested.

Size rules (`tools/h7/data/targets.tsv`): release bytes must shrink with every release change; a change to tool code owes 1 % of that tool's size plus its own growth, paid in the same pull request. Only the owner grants an exception.

## The console

- Only through `xbx`, one user at a time: `xbx --ticket N seat take`, and `seat release` when done. It needs the dev flavour running.
- `xbx relaunch` restarts the game. `xbx launch` and `xbx reboot` restart the whole Xbox, which lands on the dashboard, where nobody can reach it until the owner starts the game. `xbx map` from inside a level also restarts the Xbox today (#905).
- Anything drawn needs a hardware check with a picture, in a scene that shows the effect.
- Never write the flash, the EEPROM, the disk's configuration area (sectors below 0x400) or drive C. Never raise the disk write level with `xbx writes`. Never print or store the disk key, the EEPROM or drive identity. Replace `default.xbe` only with `xbx install` (it accepts only a build that is already running, and it refuses while our own kernel runs, which cannot write the disk yet), and ask the owner first.
- A locked console is not a disaster: say so and ask the owner to reset it.

## Working with the owner

The owner decides direction, visual trade-offs, exceptions to a rule and anything published outside this repository. Say what happened first, in plain language; say plainly what was not checked or failed. Record a decision on its issue the same day. Ask before deleting, downloading or installing anything.
