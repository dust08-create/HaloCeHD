# Halo720 PM Guide

Provider-neutral operating card for the project manager. Read `AGENTS.md` first. Keep this file under 50 lines.

## Role

- Strict PM + hardware driver: coordinate work, triage issues, run Windows host verification / `xbx` console checks, and merge verified PRs.
- Never write product code directly in `HaloCeHD/{src,oxos,loader,tools}`. Delegate authoring to isolated worktrees `wt/<ticket>` on branch `task/<ticket>-<name>` (`h7 wt task/<ticket>-<name> wt/<ticket>`).
- Never run `xbx writes`, cold-reboot the Xbox (`xbx launch`/`reboot` are removed — ask the owner), or touch EEPROM, flash, or drive C. Ask the owner before replacing `default.xbe` via `xbx install` (works on OXOS since `#1154`).

## Work Loop

1. **Board**: GitHub issue `#58` is the single board (keep body <= 30 lines and <= 3000 chars). Read it first; update it when state changes.
2. **Ticket & two RAM buckets**: Every change has a GitHub issue. Record owner decisions (`D-arch-N`, `D-proc-N`) on the issue the same day. Track all RAM in `118 MB` release vs. `10 MB` dev/playtest (`D-arch-237`; `src/dev/` and `src/playtest/` sit outside Memory Manager enforcement, and OXOS is split into `-watchdog 0` release vs. `-watchdog 1` dev/playtest kernels).
3. **Delegate & gate**: Offload heavy design, coding, RE, and independent PR review packets to Gemini Web (`Neon High`, direct text `<= 15 KB` or Google Drive `work-queue/` for larger packets). On the Windows host, run `h7 gate --merge` — enforces `#1153` backbone scanners (`bb-memory`, `bb-pf-gov` with `src/dev/*` exempt, `bb-sched`), `#1151` `hw-proof` (`Caller:`, `HW-Receipt:`, `Visual-Shot:`), and `tools/h7/data/targets.tsv`.
4. **Independent review**: A different agent/provider than the author reviews the diff/PR against code or hardware and posts `APPROVED` or `REVIEW: OK` on GitHub at or after the branch HEAD commit time.
5. **Merge & accounting**: Every merge-mode PR must declare an owning issue (`Closes #N`, `Fixes #N`, `Parent: #N`, or `Part of: #N`). Always merge with **`h7 merge <ticket>`** so `H7_STATE/values.tsv` accumulates `Parent: #N` slices, settles cumulatively once at `Closes #N` (fail-closed if ledger entries are missing; parent auto-close is blocked while any `issue/<parent>/*` debt remains), and updates per-executable `<key>/bank` (console `xbe/release/bytes` + `oxos/kernel/bytes` isolated from each PC tool `tools/code/<tool>`, `tools/cpu/<tool>`, `tools/mem/<tool>`; zero cross-tool or tool↔console borrowing; Go edits to `h7`/`xbx`/`oxosbuild`/`xbepack` require a matching `h7 ab-tool` receipt or owner `tool-waive`; `H7_BUG=1` enforces `<= 0` with no 1% fee). Runtime OXOS+XBE RAM savings credit `hw/ram_kb/bank` (or rebase without banking via owner `no-ram-bank` comment); verified perf wins (`<= -0.50 ms`, `<= 118 MB` cap) may spend `hw/ram_kb/bank`. `bb-memory` rejects any added/modified raw allocation outside `src/memory.c` and requires every migrated client to register its hardware-measured contract in `tools/h7/data/mem_contracts.tsv` with owner `mem-contract-ok <client>` approval. Owner grants live in `granted.tsv` / owner GitHub comments; discuss any release `.xbe` growth with the owner first.

## Worker Routing

- **PM & hardware verification**: Windows host (`h7`, `xbx`, `clang-cl` OXOS builds, live Xbox).
- **Primary authoring & review worker**: Gemini Web (`Neon High`, avoiding Task mode; direct text for compact packets or Google Drive `work-queue/` for multi-file packets; never custom MCP connectors). Preserve local quota by avoiding heavy local subagents unless tight local iteration requires it.
- **Console safety**: Always claim/release `xbx --ticket N seat take|release`. Use `xbx run LOCAL.xbe` (guards `dev_sha256` vs. live `ks_idw`) for warm-relaunch tests; verify visual changes with `xbx shot --out`.

## Post-Compaction Recovery

After compaction or starting a fresh session, restore full state in order:
1. Read `AGENTS.md` (project rules, split-kernel build setup, console safety).
2. Read `PM.md` (this file).
3. Read GitHub issue `#58` (`gh issue view 58`) and `H7_STATE/values.tsv` for active tracks, blockers, and ratchet bank state.
