# profiling

## Purpose

Own every timer, counter and meter of the product (D-arch-86, #317): each quantity is measured once, in one place, and every reader (governor, stats overlay, telemetry record, measure jobs) reads that one value.
Feature code places one-line site macros and never touches a counter.

## Owns

`src/pf.h`: the only C home of `rdtsc`, `rdpmc` and `wrmsr`. It holds the clock `pf_now()` (old name `rdtsc32`), the compile-time tiers, the site macros `PF_SPAN`, `PF_T0` / `PF_T1`, `PF_SWITCH`, `PF_THUNK`, `PF_ADD`, `PF_COUNT`, `PF_LEAF`, `PF_REGION`, the quantity store declarations (`pf_cyc`, `pf_cnt`, `pf_smp`, `pf_cur`, `pf_tcur`, `pf_tsc_us`) and `pf_to_us`.
Moved here from `src/helpers.h` unchanged (#326), the old names stay as compatibility names until their sites move: `rdtsc32`, the #315 region macros `HL_SCOPE` / `HL_SCOPE_G` / `HL_GATE` (`HLPROF` builds only), the dev CPU ledger `dev_begin` / `dev_end` / `dev_clock` / `dev_frame` / `DEV_SCOPE` / `DEV_WORK` (telem, playtest), the region clock `rt_tsc` and `GPU_WAIT`, the #291 macros `S291_*` (telem only).
`src/pf_q.h`: the registry of measured quantities, one row each (id, tier, kind, parent, lever), every quantity of the 12-04 design pre-registered so a later slice adds its writer and never the row. Ids are dense per flavour (a row of an off tier has id 0, `PQ_NONE`; the preprocessor counts the others in list order), the rows above the `LIVE` marker are the ones with a writer, and the stores are `PQ_LIVE` long.
`src/pf.c` (S1, #327; the former frame-attribution file, included by `src/occ.c` before `gov.c`): the frame core. The thunks `pf_pre` / `pf_post` and the stubs `fa_s_*` (the names are the asm patch table's), the governor's own scope `PF_GOV_SCOPE`, the frame close `pf_frame` (`pf_cyc[q]` -> `pf_us[q]`, the last finished frame), the window `pf_window` (`pf_mean[q]`, `pf_max[q]`, `pf_jit[q]`), the GPU idle split, the ATTR stats line (dev), the one time base `pf_tsc_us`, and in dev the stamp count and `Q_PFOVH`. The legacy readers keep the `fa_*` names as aliases (same bytes: the order of the arrays is the legacy bucket order) until S5.
`gate/meter_exceptions.tsv` is owned by gate (the check) and shrunk by the slices of this module.

Files: `src/pf.c`, `src/pf.h`, `src/pf_q.h`.

## Does NOT own

The governor's decisions (`governor`): it reads `pf_us` values, it does not meter. The overlay layout (`dev`, `src/asm/61_stats.asm`) and the telemetry record format (`dev`, `crash`): they read the module's values. The check itself (`gate`, `gate/crates/archcheck/src/meter.rs`).
Until their slice moves them, the meters stay in their files and are listed on the exception list: the culler's (`src/occ_*.c`, `src/dev/cv0.c`, `src/dev/gocc.c`, `src/dev/occ_hyb.c`), GEAA's (`src/seam*.c`), the P6 counter programming (`src/dev/62_telem.asm`, `src/seam_model.c`, `src/dev/i303.c`, `src/dev/hl315.c`), the sampling profiler (`src/dev/prof.c`, to be renamed pf_samp.c, D-arch-93 q6).

## Entry points and who calls them

Every file that includes `src/helpers.h` gets `pf.h` (the single C translation unit, `src/occ.c`; `src/helpers.h` includes it after the recorder lock). `src/occ.c` includes `src/pf.c` (S1); `gov_frame` calls `pf_frame` first and `pf_window` at each closed window; asm `gov_step` copies the measured rate into `pf_tsc_us` (its old name `gov_tsc_us` is an alias) and sets `pf_wait`; the asm patch table points the stock call sites at `fa_s_*`; `61_stats.asm` calls `fa_stats_line` (alias of `pf_stats_line`, dev). No `PF_` site macro has a user yet except the governor scope: a site of a quantity below the `LIVE` marker does not compile (`PF_CHK`).
Planned slices of #317, one PR each: S1 (done, #327) the frame attribution file becomes pf.c (frame close, window statistics, one time base `pf_tsc_us`, `lr_tab[].q`; #316 depends), S2 culler CPU and S3 GEAA CPU incl. REC in release (#316 depends), S4 one P6 counter owner with a lease (cold-boot proof), S5 overlay readout, S6 study scopes unified (dev), S7 frozen-asm writers (blocked by D-arch-18).

## Budgets

S0 skeleton: +0 B. S1 (#327), C module bytes vs main 58839a97 (build_all): release +160 B, playtest +160 B, telem -64 B, study -64 B, ptagent -96 B (the +160 of release is the stores, 14 quantity slots x 7 arrays, against the 10-bucket arrays of fa.c; its code shrank). Per-frame GPU work: none; per-frame CPU in release: not above main (the same 5 stubs and the same stamps; the close is the same 7 divisions and a window loop of 13 slots instead of 10; the cumulative-minus-previous of fa.c became read-and-clear). Dev adds one counter increment per thunk call and per `rt_tsc` (the stamp count behind `Q_PFOVH`).
Design target for the module in release: measurement cost no higher than main, at most 50 us per frame including the #316 meters, reported as `PFOVH` in dev builds (design 12-04).

## Rules

- D-arch-86 (owner 12-02): one profiling module owns all CPU / GPU cost measurement; each quantity is measured once and every reader reads that one value; feature code only places site macros. [check: gate meter, WARN mode until the exception list is empty]
- D-arch-93 (owner 12-04): (1) frozen asm files with a meter stay on an asm-only exception list until their C migration, no migration slice is funded here; (2) deleting meter lines in frozen asm and replacing them with C calls are allowed edits; (3) in release `obj_rect0` is timed 1 call in 8 with exact counts (`PF_LEAF`, about 5 us instead of 30-40 us); (4) the GEAA record path REC counts in the GEAA and SPATH lever meters (it leaves REST); (5) plain clocks (pacing, limiter, timeouts, capture stamps) are exempt from the meter check but read `pf_now()`; (6) `src/dev/prof.c` is renamed pf_samp.c. [check: gate meter, WARN mode]
- D-arch-94 (owner 12-04): no 733 MHz assumption. `tsc_calibrate` (`src/asm/33_dyn_res.asm`) measures the rate (300..4000 per us) into `g_tsc_per_us`; every cycles-to-us conversion goes through `pf_to_us` on that measured rate, and the gate lists each literal `733` (31 before S1, 1 after: the asm default `g_tsc_per_us dd 733` of the frozen `33_dyn_res.asm`) and refuses it once the slices have removed them. S1 moved every C reader (`gov_tsc_us`, `tl_us`, `t0d_k`, the `cv0` / `burst` / `seam*` fallbacks, `dev_frame`) to `pf_to_us` / `pf_k`. The governor changes one lever at a time and the next measurement confirms or undoes it. [check: gate meter, WARN mode]
- Tiers are compile-time: REL (every flavour), PLAY (playtest and up), DEV (telem, ptagent, study), STUDY (study only; `TICKSTUDY`). A site of a quantity above the build level is a constant-false branch, no bytes at -O1 and up. [no check yet: S1 pins release bytes: +160 B, reported above]
- A quantity has one writer and one value `pf_cyc[q]` (-> `pf_us[q]` -> `pf_mean[q]`); a second timer of the same work is a defect. The registry only grows; a slice that finds a quantity missing adds its row with its D-ID. [no check yet]
- D-arch-94 (#327): the governor's lever table names the ONE quantity that meters each lever's CPU (`lr_tab[].q`, `PQ_NONE` = none: the lever's CPU part is in REST). It must not be REST (the remainder is no meter) and no other lever's quantity may lie inside it (its registry parent chain would double count it). [check: gate meter, `lever_errors`; fails the gate, unlike the exception list]

## Design

Registry as an X-macro list (`PF_Q_LIST` in `src/pf_q.h`) expanded to enums (`PQ_<id>`, `PQT_<id>` tier, `PQK_<id>` kind, `PQP_<id>` parent, `PQL_<id>` lever), so a macro finds a tier by token pasting and the compiler folds the test. `PF_Q_NAMES` adds a name table for host tools. Kinds: SPAN (cycles of a span), COUNT, GAUGE, PMC (a P6 counter pair), IDX (a family that keeps its own enum until its slice: `HL_*`, `S9_*`, `CV_*`, `I3_*`, GPU phases).
Exclusive regions (`PF_REGION`, `PF_SWITCH`) keep the open region in `pf_cur`; a child pauses its parent, so the regions of one frame sum to the frame. A sampled leaf (`PF_LEAF`) counts every call and times one in eight; the reader scales `pf_cyc * pf_cnt / pf_smp`.
The meter check (`gate check meter`, job `meter`, the full gate and `gate --static`) scans `src/` for the words `rdtsc`, `rdpmc`, `wrmsr` (comments excluded) and the literal `733`, compares the files with `gate/meter_exceptions.tsv` and prints the list; in WARN mode it passes. Host tests: `meter::tests` (`gate/crates/archcheck/src/meter.rs`).
Per frame and window (S1): the thunks and the governor scope book cycles to `pf_cyc[q]`; `pf_frame` (first thing in `gov_frame`) converts the thunk sites and the derived buckets (culler and light clip from `gov_meter`, interpolation from `gov_cyc_ip`, governor from its scope) to `pf_us[q]` with one divisor `pf_k()`, clears `pf_cyc`, computes REST = cpu_us - the disjoint top-level buckets, adds the frame to the window sums; `pf_window` publishes mean / max and the window-to-window noise EMA (`pf_jit`, skipped when a lever level changed). The governor reads `pf_mean[lr_tab[id].q]` and `pf_jit[q]`. Dev: `rt_tsc` and the thunks count stamps, `pf_overhead` turns them into `Q_PFOVH` (stamps x the measured cost of one stamp; `hw.py frame attribution` shows `meter_overhead`: us, stamps per frame, stamps taken by `obj_rect0`).
Hardware (S1): one job, the ATTR buckets of main and of this branch in the same scene (`tools/hw.py frame attribution`), within noise.
