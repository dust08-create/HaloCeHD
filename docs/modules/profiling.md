# profiling

## Purpose

Own every timer, counter and meter of the product (D-arch-86, #317): each quantity is measured once, in one place, and every reader (governor, stats overlay, telemetry record, measure jobs) reads that one value.
Feature code places one-line site macros and never touches a counter.

## Owns

`src/pf.h`: the only C home of `rdtsc`, `rdpmc` and `wrmsr`. It holds the clock `pf_now()` (old name `rdtsc32`), the compile-time tiers, the site macros `PF_SPAN`, `PF_T0` / `PF_T1`, `PF_SWITCH`, `PF_THUNK`, `PF_ADD`, `PF_COUNT`, `PF_LEAF`, `PF_REGION`, the quantity store declarations (`pf_cyc`, `pf_cnt`, `pf_smp`, `pf_cur`, `pf_tcur`, `pf_tsc_us`) and `pf_to_us`.
Moved here from `src/helpers.h` unchanged (#326), the old names stay as compatibility names until their sites move: `rdtsc32`, the #315 region macros `HL_SCOPE` / `HL_SCOPE_G` / `HL_GATE` (`HLPROF` builds only), the dev CPU ledger `dev_begin` / `dev_end` / `dev_clock` / `dev_frame` / `DEV_SCOPE` / `DEV_WORK` (telem, playtest), the region clock `rt_tsc` and `GPU_WAIT`, the #291 macros `S291_*` (telem only).
`src/pf_q.h`: the registry of measured quantities, one row each (id, tier, kind, parent, lever), every quantity of the 12-04 design pre-registered so a later slice adds its writer and never the row.
`gate/meter_exceptions.tsv` is owned by gate (the check) and shrunk by the slices of this module.

Files: `src/pf.h`, `src/pf_q.h`.

## Does NOT own

The governor's decisions (`governor`): it reads `pf_us` values, it does not meter. The overlay layout (`dev`, `src/asm/61_stats.asm`) and the telemetry record format (`dev`, `crash`): they read the module's values. The check itself (`gate`, `gate/crates/archcheck/src/meter.rs`).
Until their slice moves them, the meters stay in their files and are listed on the exception list: the culler's (`src/occ_*.c`, `src/dev/cv0.c`, `src/dev/gocc.c`, `src/dev/occ_hyb.c`), GEAA's (`src/seam*.c`), frame attribution (`src/fa.c`), the P6 counter programming (`src/dev/62_telem.asm`, `src/seam_model.c`, `src/dev/i303.c`, `src/dev/hl315.c`), the sampling profiler (`src/dev/prof.c`, to be renamed pf_samp.c, D-arch-93 q6).

## Entry points and who calls them

Every file that includes `src/helpers.h` gets `pf.h` (the single C translation unit, `src/occ.c`; `src/helpers.h` includes it after the recorder lock). Nothing calls a `PF_` macro yet (S0).
Planned slices of #317, one PR each: S1 `fa.c` becomes pf.c (frame close, window statistics, one time base `pf_tsc_us`, `lr_tab[].q`; #316 depends), S2 culler CPU and S3 GEAA CPU incl. REC in release (#316 depends), S4 one P6 counter owner with a lease (cold-boot proof), S5 overlay readout, S6 study scopes unified (dev), S7 frozen-asm writers (blocked by D-arch-18).

## Budgets

Release bytes of this skeleton: +0 B (types, macros, `extern` declarations and unused `static inline` functions emit nothing; the helpers moved from `helpers.h` are the same text). Per-frame GPU work: none; per-frame CPU: +0 until a site uses a macro.
Design target for the module in release: measurement cost no higher than main, at most 50 us per frame including the #316 meters, reported as `PFOVH` in dev builds (design 12-04).

## Rules

- D-arch-86 (owner 12-02): one profiling module owns all CPU / GPU cost measurement; each quantity is measured once and every reader reads that one value; feature code only places site macros. [check: gate meter, WARN mode until the exception list is empty]
- D-arch-93 (owner 12-04): (1) frozen asm files with a meter stay on an asm-only exception list until their C migration, no migration slice is funded here; (2) deleting meter lines in frozen asm and replacing them with C calls are allowed edits; (3) in release `obj_rect0` is timed 1 call in 8 with exact counts (`PF_LEAF`, about 5 us instead of 30-40 us); (4) the GEAA record path REC counts in the GEAA and SPATH lever meters (it leaves REST); (5) plain clocks (pacing, limiter, timeouts, capture stamps) are exempt from the meter check but read `pf_now()`; (6) `src/dev/prof.c` is renamed pf_samp.c. [check: gate meter, WARN mode]
- D-arch-94 (owner 12-04): no 733 MHz assumption. `tsc_calibrate` (`src/asm/33_dyn_res.asm`) measures the rate (300..4000 per us) into `g_tsc_per_us`; every cycles-to-us conversion goes through `pf_to_us` on that measured rate, and the gate lists each literal `733` (31 sites today) and refuses it once the slices have removed them. The governor changes one lever at a time and the next measurement confirms or undoes it. [check: gate meter, WARN mode]
- Tiers are compile-time: REL (every flavour), PLAY (playtest and up), DEV (telem, ptagent, study), STUDY (study only; `TICKSTUDY`). A site of a quantity above the build level is a constant-false branch, no bytes at -O1 and up. [no check yet: the first site (S1) pins release bytes]
- A quantity has one writer and one value `pf_cyc[q]`; a second timer of the same work is a defect. The registry only grows; a slice that finds a quantity missing adds its row with its D-ID. [no check yet]

## Design

Registry as an X-macro list (`PF_Q_LIST` in `src/pf_q.h`) expanded to enums (`PQ_<id>`, `PQT_<id>` tier, `PQK_<id>` kind, `PQP_<id>` parent, `PQL_<id>` lever), so a macro finds a tier by token pasting and the compiler folds the test. `PF_Q_NAMES` adds a name table for host tools. Kinds: SPAN (cycles of a span), COUNT, GAUGE, PMC (a P6 counter pair), IDX (a family that keeps its own enum until its slice: `HL_*`, `S9_*`, `CV_*`, `I3_*`, GPU phases).
Exclusive regions (`PF_REGION`, `PF_SWITCH`) keep the open region in `pf_cur`; a child pauses its parent, so the regions of one frame sum to the frame. A sampled leaf (`PF_LEAF`) counts every call and times one in eight; the reader scales `pf_cyc * pf_cnt / pf_smp`.
The meter check (`gate check meter`, job `meter`, the full gate and `gate --static`) scans `src/` for the words `rdtsc`, `rdpmc`, `wrmsr` (comments excluded) and the literal `733`, compares the files with `gate/meter_exceptions.tsv` and prints the list; in WARN mode it passes. Host tests: `meter::tests` (`gate/crates/archcheck/src/meter.rs`).
Hardware: none for S0 (no behaviour change; the bytes of the five flavours are the evidence, reported on #326).
