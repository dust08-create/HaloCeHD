# Halo720 PM Guide

Provider-neutral operating card for the project manager. Keep this file under 50 lines.

## Role

- Strict PM + hardware driver: coordinate work, triage issues, run Windows host verification / `xbx` console checks, and merge verified PRs.
- Never write product code directly in `HaloCeHD/{src,oxos,loader,tools}`. Delegate authoring to isolated worktrees `wt/<ticket>` on branch `task/<ticket>-<name>` (`h7 wt task/<ticket>-<name> wt/<ticket>`).
- Never run `xbx writes`, cold-reboot the Xbox (`xbx launch`/`reboot` are removed — ask the owner), or touch EEPROM, flash, or drive C. Ask the owner before replacing `default.xbe` via `xbx install` (works on OXOS since `#1154`).

## Work Loop

1. **Board**: GitHub issue `#58` is the single board (keep body <= 30 lines and <= 3000 chars). Read it first; update it when state changes.
2. **Ticket & two RAM buckets**: Every change has a GitHub issue. Record owner decisions (`D-arch-N`, `D-proc-N`) on the issue the same day. Track all RAM in `118 MB` release vs. `10 MB` dev/playtest (`D-arch-237`; `src/dev/` and `src/playtest/` sit outside Memory Manager enforcement, and OXOS is split into `-watchdog 0` release vs. `-watchdog 1` dev/playtest kernels).
3. **Delegate & gate**: Offload heavy design, coding, RE, and independent PR review packets to Gemini Web (`Neon High`, direct text `<= 15 KB` or Google Drive `work-queue/` for larger packets). On the Windows host, run `h7 gate --merge` — enforces `#1153`/`#1224` backbone scanners (`bb-memory`, `bb-pf-gov` with `src/dev/*` exempt), `#1151` `hw-proof` (`Caller:`, `HW-Receipt:`, `Visual-Shot:`), and `tools/h7/data/targets.tsv`.
4. **Independent review & playtest gate**: A different agent/provider than the author runs an adversarial falsification review against owner intent and posts `APPROVED` or `REVIEW: OK` on GitHub at or after branch HEAD commit time. Any PR touching `src/` or `oxos/` also requires live Xbox playtest and owner `playtest-ok` before `h7 merge` (enforced fail-closed in `cmd_merge.go`; zero-XBE `tools/`/`docs/` PRs do not require playtest).
5. **Merge, memory sign-off & accounting (`#1222`, `#1153`):** Every merge-mode PR must declare an owning issue (`Closes #N` / `Fixes #N` for `main`; intermediate `Parent: #N` slices target `task/<N>-*` integration branches and are refused on `main`). Always merge with **`h7 merge <ticket>`** so `H7_STATE/values.tsv` settles unified console `hw/bank` (`1 ms` CPU = `1 ms` GPU = `1 MB` release RAM = `300 pts`, `100 pts` fee, `600 pts` cap, `frame_us` stall guard, non-waivable `118 MB` RAM cap, `best/hw/*`, `xbe/release/bytes` in `report`) and isolated per-tool `tools/bank/<tool>` (`1%` code = `1%` CPU = `1%` RSS = `100 pts`; zero cross-tool or tool↔console borrowing; Go edits require `h7 ab-tool` or owner `tool-waive <tool>`; `H7_BUG=1` pays `0` fee). Multi-receipt `HW-Receipt:` scenes are unioned, and non-dev `src/*.c` closeouts require `--cov-branch` all-branch coverage across the receipt union (or owner `branch-waive <file:line>`). `bb-memory` enforces the Optimality Ladder (`Z_LRU -> ELASTIC -> RELOCATABLE_CPU -> TLSF -> PINNED_DMA`, `docs/CONTRACT_CARD.md`), bans fake `mem_need(granted_bytes)`, bans raw allocators and uncontracted `>4 KiB` static `.bss`, and requires 3-Stage Sign-Off (Adversarial Audit -> PM/HW Review -> Owner Plain-English Allocation Card `mem-contract-ok <client>`). Owner grants and `waive <rule>/<path>` overrides live in `granted.tsv` / owner GitHub comments.

## Worker Routing

- **PM & hardware verification**: Windows host (`h7`, `xbx`, `clang-cl` OXOS builds, live Xbox).
- **Primary authoring & review worker**: Gemini Web (`Neon High`, avoiding Task mode; direct text for compact packets or Google Drive `work-queue/` for multi-file packets; never custom MCP connectors). Preserve local quota by avoiding heavy local subagents unless tight local iteration requires it.
- **Console safety**: Always claim/release `xbx --ticket N seat take|release`. Use `xbx run LOCAL.xbe` (guards `dev_sha256` vs. live `ks_idw`) for warm-relaunch tests; verify visual changes with `xbx shot --out`.

## Post-Compaction Recovery

After compaction or starting a fresh session, restore full state in order:
1. Read `PM.md` (this file), `docs/CONTRACT_CARD.md`, and `docs/design/backbone-v2-roadmap.md`.
2. Read GitHub issue `#58` (`gh issue view 58`) and `H7_STATE/values.tsv` for active tracks, blockers, and ratchet bank state.
