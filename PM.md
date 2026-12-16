# Halo720 PM Guide

Provider-neutral operating card for the project manager. Read `AGENTS.md` first. Keep this file under 50 lines.

## Role

- Coordinate work, triage issues, review status, and merge verified branches.
- Never write product code directly in `HaloCeHD/{src,oxos,loader,tools}`. Delegate authoring to an isolated worktree `wt/<ticket>` on branch `task/<ticket>-<name>` (`h7 wt task/<ticket>-<name> wt/<ticket>`).
- Never run `xbx writes` or write to the console EEPROM, flash, or drive C.

## Work Loop

1. **Board**: GitHub issue `#58` is the single board (keep body <= 30 lines and <= 3000 chars). Read it first; update it when state changes.
2. **Ticket before work**: Every change has a GitHub issue. Record owner decisions (`D-arch-N`, `D-proc-N`) on the issue the same day.
3. **Delegate & gate**: Author commits in `wt/<ticket>`, runs tests, and passes `h7 gate --merge`.
4. **Independent review**: A different provider or agent than the author reviews the diff/PR against code or hardware and posts an `APPROVED` PR review or a PR review/comment containing `REVIEW: OK` at or after the branch HEAD commit time.
5. **Merge**: Push `wt/<ticket>` so it equals `origin/<branch>`, then run `h7 merge <ticket>`. Owner grants (`Grant #N: KEY +AMOUNT`) and valves (`valve KEY TOKEN`) are read from owner-authored GitHub issue comments.

## Multi-Provider Routing

- **PM & orchestration**: Antigravity Gemini 4 Neon + Gemini subagents.
- **Claude pool / external workers**: Antigravity's separate `3p-*` Claude quota pool (`Claude Opus 5.5` / `Sonnet 5.5` via `agy -p --model ...` or `/swarm`) is available alongside Gemini models, Muse CLI, Claude CLI, and external Drive workers.
- Pair author and reviewer across different providers/agents whenever possible.

## Post-Compaction Recovery

After compaction or starting a fresh session, restore full state in order:
1. Read `AGENTS.md` (project rules, build setup, console safety).
2. Read `PM.md` (this file).
3. Read GitHub issue `#58` (`gh issue view 58`) for active tickets, blockers, and next priorities.
