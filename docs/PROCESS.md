# Process

How work reaches this repository: the owner's decisions about the working loop that are in force, one line each with its ID. Start with [AGENTS](../AGENTS.md) (setup, the loop, the console); product rules are in [INVARIANTS](INVARIANTS.md) and the module documents. A rule here is either enforced by a check or written once; anything else is dropped (D-proc-35). Retired rules were removed on 12-15 (#931); their history is on the issues (`h7 decision ID`) and in git.

## Where things live

- D-proc-76 / D-proc-77 / D-proc-49: this GitHub repository is the only code home; work happens on branches and lands by pull request; no second copy or layout is kept that could be mistaken for the source.
- D-proc-29: tickets are GitHub issues here, in public, so write them accordingly; README stays minimal until the V2 release; the owner's verbatim log stays local.
- D-proc-31: docs are minimal: AGENTS, INVARIANTS, this page, ARCHITECTURE, one living document per module, `docs/modules/backbone.md` as the single living architectural spec for the backbone modules (enforced mechanically by `h7 gate` `backbone-sync`), and the generated code map (not committed; `h7 map [TAG]`, with `docs/codemap/descriptions.tsv` as its hand-written input).
- D-proc-44 / D-proc-87: one ticket, one pull request; large work is a parent issue with one child per slice; close superseded issues with a reason, mark duplicates.
- D-proc-50: anything that stacks (builds, captures, worktrees) is cleaned periodically (`h7 tidy`, `xbx gc`); local evidence is kept.
- D-proc-75: an existing test method (for example the active-camo toggle) is recorded in the RE ledger and its module's document, so it is not rediscovered.

## Branches, checks and merge

- D-proc-42: main is pull-request-only, kept by `tools/hooks/pre-push` in every checkout. [check: push-hook]
- D-proc-86 / D-proc-263: the merge gate is `h7 gate --merge` ([gate](modules/gate.md)); no check has a time limit, the whole gate has one of 600 s. Find and fix the measured bottleneck of the process. [check: tools/h7/runner.go]
- D-proc-142 to D-proc-144 / D-proc-238: every PC program is Go; throwaway scripts run only through `tools/scratch`; console code is C and asm. [check: no-python]
- D-proc-232 (#757): the emulator suites are archived; behaviour is proven on the console. No new emulator suite or check.
- D-proc-52 / D-proc-70: existing violations are held in shrink-only baselines; a new baseline file is listed in `tools/h7/data/baselines.txt` first.
- D-proc-290 (#866): a gate check with no FAIL since the 50th most recent merge run is skipped by `h7 gate` and shown as expired (`h7 check ID` still runs it); core checks (emails, local_path, the build, cave, release, isa, devcost, gotest) never expire.
- D-proc-280: release bytes shrink on every release change; additions are paid by cuts elsewhere. [check: the xbe rows of tools/h7/data/targets.tsv]
- D-proc-293 / D-proc-299 (#866): a pull request that touches a tool row owes 1 % of it plus its own growth, paid by redesign in the same pull request; nothing is stored or carried over; behaviour is proven identical. Exceptions are the owner's. [check: tools/h7/data/targets.tsv]
- D-proc-107: an author and a reviewer both say whether SIMD (MMX, SSE1) applies to the change.
- D-proc-122: compliance is found by tools, not by the owner; every finding becomes a ticket or a shrink-only baseline line.
- D-proc-123: ticket references in code comments are allowed.
- D-proc-129: gate runs may overlap while each stays under its limit.

## Console work

- D-proc-217: one person or agent drives the console at a time (`xbx seat`).
- D-proc-155: a console task states the result to verify; whoever does it picks the means and plays the game live with visible feedback.
- D-proc-121: a job that changes a game or mod setting restores the setting it found, even when it fails.
- D-proc-130: checks start from a saved scene that shows the effect under test (`xbx scene ls`), never from a bare level load waiting out an intro.
- D-proc-241: `xbx install` may make a build that the console is already running the default one, with two backups.

## Order of the large refactors

- D-arch-125: after the asm port (#55), clean up the existing C to the new layout and make sure the code map works, so the owner can review it.
- D-arch-158: after #55, a refactor pass over all C (#475) so every piece has its correct owner; where a module is incomplete, the code carries a clear transitional marker.
- D-arch-159: between the two, every module gets a skeleton and a closed design for its ownership (#477).
- D-proc-120: the asm port includes a split-screen hardware check before #55 is called done.

## Hardware Verification Matrix & Situational Banking (Owner-Ratified 2026-12-18)
- **Tier 1 (Primary Target — every release / like-for-like bench):** 720p + Occlusion Culler ON + GEAA ON + Adaptive Quality (Governor) ON + **Soft VSync**, tested in two user profiles:
  1. **Crisp 30 (owner preference):** 30 FPS target, Dynamic Resolution OFF.
  2. **Fluid 60:** 60 FPS target, Dynamic Resolution ON (plus periodic dynres OFF check).
- **Tier 2 (Infrequent Full Matrix — pre-release or when touching those paths):** Purist all-off (Culler/GEAA/Governor OFF), 2-player & 4-player split-screen layouts, 2x MSAA, non-soft VSync modes, and 1080i (currently incomplete / lower priority).
- **APU / EP Audio Gate:** Any change touching the MCPX APU/EP (e.g., `#763` dev EP watchdog or `#664` DSP offload) requires an explicit audio verification check (clean stereo playback, zero crackles/dropouts, safe fail-closed behavior with 5.1 AC3 on vs. off — via listening check or `xbx` PCM/AC3 ring-buffer CRC).
- **Situational / Matrix-Dependent Ratchet Savings:** Unconditional default-suite savings credit `xbe/release/bytes/bank` automatically via `h7 merge`. Situational wins (e.g., `c40_reflect` planar reflections, heavy-caster or 60fps-only perf wins) go to owner judgement for banking (`c40_reflect` planar reflection savings are pre-approved as bankable once hardware-measured; freeing unused 1080i `fb_pool` or MSAA resolve padding is excluded from bank credit).

### Issue-Scoped 1% Ratchet, Bug Exclusion & Perf-to-Bank (Owner-Ratified 2026-12-18)
- **Feature / refactor parent issues (`step 1`):** Intermediate slice PRs tagged `Parent: #N` or `Part of #N` accumulate signed deltas into `issue/<N>/<key>` in `values.tsv` (`IssueSlice`) without charging a per-slice `1%` fee; hard caps (`xbe/playtest/extra`, `xbe/dev/region`, `oxos/kernel/bytes`) remain enforced on every PR. When the closing PR (`Closes #N`) lands (`IssueSettle`), the cumulative delta settles once against `1%` — surplus credits `xbe/release/bytes/bank`, while a non-growing shortfall draws from the bank (or needs an owner waiver).
- **Bug issues (`BugIssue` / `H7_BUG=1`):** Excluded from the automatic `1%` ratchet penalty and enforced at **`<= 0 B` growth** — savings below `0` credit `xbe/release/bytes/bank`, and growth draws from the bank (or needs an owner waiver).
- **Perf-to-bank carry-over (`PerfCredit`):** A verified hardware win of `>= 0.50 ms` active CPU or GPU span (even on headroom scenes) credits `1` step into `xbe/release/bytes/bank` (capped by the existing 2-step bank cap).
