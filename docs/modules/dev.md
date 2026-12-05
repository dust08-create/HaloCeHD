# dev

## Purpose

Expose what the game and mod did through counters and records (`telem_frame`).
Sample CPU execution (`prof_isr`); the frame attribution (`fa_*`) is profiling's (`src/pf.c`).
Capture short frame bursts and developer diagnostics (`burst_post`, `fr_frame`).

## Owns

Telemetry/profiler/flight-recorder/burst/T0d files and shared stats/debug assembly are listed in the module map.
Record buffers, profiler histogram and GPU report slots belong to their producers (`tl_ring`, `prof.c`, `burst.c`, `t0d.c`).
Profiler uses the kernel sampling interrupt context; telemetry assembly wires stock imports and frame hooks (`prof_isr`, `src/dev/62_telem.asm`). Exact hook addresses per diagnostic are in the patch table; a consolidated address manifest is not documented.

Files: `src/asm/60_debug_tools.asm`, `src/asm/61_stats.asm`, `src/dev/62_telem.asm`, `src/dev/63_tick_study.asm`, `src/dev/burst.c`, `src/dev/camo.c`, `src/dev/disk_sim.c` (read-only HDD / DVD driver and timer probe, behind the `ds_req` poke; see the filesystem module's #254 rule), `src/dev/fr.c`, `src/fr_state.c`, `src/dev/prof.c`, `src/dev/scall.c` (#286: poke-driven switch_bsp / device position call behind `sc_cmd`), `src/dev/s291.c` (#291: node-matrix consumer counters, TELEM only), `src/dev/i303.c` (#303: ip_tick / ip_begin / ip_end stage rows beside the #291 rows, TELEM only; resource note: `s291_buf` grows from 55 KB to 134 KB (137216 B, 256 rows of the #291 layout then 256 rows of the #303 layout, extended pool, one allocation, one dump), dev flavours only), `src/dev/psub.c` (#268: the half-step player-biped measurement, behind the `psub_cmd` poke; run-time code patches like `tl_codepoke`, nothing patched until armed), `src/dev/t0d.c`, `src/dev/telem.c`.

## Does NOT own

Release feature behavior belongs to its feature; console transport/runtime deployment belongs outside this repository.
Shared stats/ini/screenshot assembly is included under its actual build conditionals, so the entire debug assembly group is not claimed to vanish in release (`src/halo720.asm`).

## Entry points and who calls them

`occ.c` conditionally includes telemetry, burst, T0d and profiler support; assembly calls `tl_*`/`telem_*` frame/command entries. `telem_relaunch_arm` (the crash catcher's relaunch) leaves the boot guard's crash mark through `hg_crashed` when it runs at PASSIVE (#150; the `E X` DPC path does not).
`fr_enter/exit`, `fr_frame` and `fr_load` publish breadcrumbs without GPU/disk work in the heartbeat (`src/dev/fr.c`).
`prof_isr` samples instruction addresses; host `tools/prof_attr.py` and `tools/fr_view.py` interpret captures.
`cm_frame` (TELEM) runs once per Present from `present_hook` after D3D Present; `popts_hotkey` (`src/asm/41_clear.asm`, gpu module) sets `cm_req` on BACK + L3 and `st_tags_dbg` (`src/asm/61_stats.asm`) shows `cm_on` (`src/dev/camo.c`).

## Budgets

Release map-linked C symbol bytes: 0 B across 0 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Telemetry-only C symbols in this module are absent from the release map. Shared stats assembly still ships. Per-frame GPU work from diagnostic capture is not a release budget (`burst.c`).

## Rules

- D-arch-77 (#288): the FPS stats line carries only the ` TEARS n` tag (`src/asm/61_stats.asm`); the ` UNCAPPED` tag left with the uncapped mode. [check: tests/emu_fps.py]
- D-arch-7: use console-calibrated instruction, branch and cache estimates only for relative CPU regressions, never as absolute milliseconds or NV2A timing. [no check yet]
- D-proc-32: keep dev-only code in src/dev and compile its shared release hooks empty. [no check yet]
- D-proc-74: the screenshot copy moves to the GPU / DMA for speed; only simultaneous writes to the same surface matter; keep its memory down (issue #50). [no check yet]

## Design

Build defines control resident work: TELEM includes developer hooks, while FLIGHTREC includes recorder/state tracking in telem/study rather than ptagent (`src/occ.c`, `gate/crates/build/src/flavour.rs:c_defines`). Diagnostic code must respect interrupt context; integer-only sampling/heartbeat paths cannot call game or D3D functions (`src/dev/prof.c`, `src/dev/fr.c`).
CPU estimates are relative: count instructions/branches/accesses, model 16 KiB L1 I/D and 128 KiB L2, then calibrate against console P6 counters; do not label estimates GPU time or absolute ms. Automatic hot-path flagging ranks measured frame shares and missed-vectorization/loop evidence before creating a kernel candidate. A C twin and equivalence/speed evidence remain required for a hand-written kernel. Complete automated calibration and ranking are not documented as present.
The agent's peek / poke ('M' / 'W') never stores into the read-only image sections (code: .text and XNET..BINK32M; data: .rdata and DOLBY; `re/names.tsv` xbe_text_section / xbe_xnet_section / xbe_rdata_section / xbe_dolby_section): a 'W' there gets the empty reply (`tl_ro`, hw.py `CODE_RANGES`). Game code is written only by the code poke 'K' (`tl_codepoke`: range and page checks first, then interrupts off and CR0.WP cleared around the store, read back, a status byte instead of a fault); the PC side is `hw.py poke ADDR HEX --code` (`tools/xbox_agent.py` cpoke), and hw.py refuses a plain poke into code before sending (`tests/host/test_code_poke.py`, `tests/emu_telem.py`).
Test recipe, active camo on the player (D-proc-75, issue #51; TELEM builds): BACK + L3 on any pad, or the poke `cm_req` = 1, toggles it at the next Present (`src/dev/camo.c`). Turning it on calls Halo's cheat body 0x109A80. A direct write of the unit fields does not give camo. Turning it off clears the fields the cheat set. A second request within 10 Presents is dropped. One console job, `agent/jobs/<id>.json` = `{"owner": "pm", "script": "tools/measure/hw_cmds_job.py", "args": [...]}` with the args `ensure_build TAG ;; scene-load beach ;; sleep 5 ;; peek cm_on ;; screenshot fetch=true ;; sleep 2 ;; screenshot fetch=true ;; buttons BACK,L3 ;; sleep 3 ;; peek cm_on ;; peek cm_n_on ;; screenshot fetch=true ;; buttons BACK,L3 ;; sleep 3 ;; peek cm_on ;; screenshot fetch=true` (each word is its own array element). Verify with two checks. `cm_on` reads 01000000 after the first press and 0 after the second. The camo-on screenshot shows the first-person weapon and hands see-through, against two camo-off shots as the base-versus-base control (D-proc-24). The FULL stats line also reads `CAMO ON|OFF`. Neither the counter nor the label is proof alone. A single peek of `g_camo_snapshot_count` 0x2E3594 is not a usable check: it is cleared at window begin and read 0 with camo on (#51 run, t051a). Known-good scenes: beach (b30; #51 run, weapon-region pixels over threshold 24: 11,470 off-vs-off control, 67,418 off-vs-on). battle1 (c40) is named on the ticket but was not re-run with this switch.
Burst capture owns its buffers and files only while requested, and mode switches invalidate captured surface assumptions (`burst.c`, `gown_bump`).

## Open questions

A measured overhead budget per flavour, complete counter publication and a calibrated regression model are not documented.
Folder separation and shared-block trimming are deferred source work.

## #264 / #268 half-step measurement

The dev switch that runs the player biped update as two half steps is `src/dev/psub.c` (#268, the C port of the #264 asm kept at tag `evidence/264-psub-asm`; asm freeze, D-arch-18): naked call-site stubs, 12 run-time patches written like `tl_codepoke` (interrupts off, CR0.WP cleared) only after the stock bytes matched, behind `psub_cmd` = 1 (arm) / 2 (disarm, restores every byte); TELEM builds only, release bytes 0. Modes `psub_on` 0 stock timed, 1 A+B, 2 A+B with J' = J - g/4. Results: docs/measure/264_result.md (#264), docs/measure/268_result.md (#268); PC-side tools: tools/measure/psub_job.py, psub_read.py. #280: mode 3 (psub_on = 3, job mode `stockj`) is the stock whole-tick call plus the mode 2 take-off correction. The b30_battle hangs seen with mode 2 (3 hangs in the first 3 mode 2 runs, then 0 of 9 mode 2 runs later (280-a splitj, 280-c, 280-d, plus 6 in 280-f), 1 clean mode 3 run (280-a stockj), and 6 clean stock control runs in 280-f; a loose bound, the early-session factor is still open) were a livelock of D3D's NV2A DPC on an unacknowledged PFIFO RUNOUT interrupt (INTR bit 4, never cleared by 0x18A7A0); the trigger is unknown and mode 2 is not cleared. The hang record now also carries RUNOUT status / put / get.

## #286 script-command call (switch_bsp, device position)

`src/dev/scall.c` (TELEM builds only, release bytes 0, `#include`d by telem.c after psub.c; no new asm, no patches of game code): `telem_net_tick` runs `sc_service` once per Present on the game thread, between ticks, when the PC has poked `sc_cmd`. The engine function is called from inline asm (`pushal`, ESI = the argument, `popal`), the way camo.c calls 0x109A80. PC recipe: poke `sc_arg` (and `sc_val` = a float's bits), then `sc_cmd`; peek `sc_state` (1 done, 0xE0000000 | n refused, nothing called), `sc_res`, `sc_tick`, `sc_grp`, `sc_bsp`, `sc_gval`, `sc_cyc`. The game must be running (a paused game does not service it).
- `sc_cmd` 1: `structure_bsp_switch` 0x58CD0 with SI = bsp index (what the HS `switch_bsp` wrapper 0xF2F70 calls). It loads the bsp synchronously (a10: 272 to 276 million cycles, about 0.37 s), the same index returns at once with AL 0.
- `sc_cmd` 2 / 3: device position, immediate (0x117A80) / by the device's motion (0x118280), `sc_arg` = the device's object index (type 7 / 8 / 9), the group is the s16 at device +0x1B4, as the HS wrappers 0xF0B50 / 0xF3990 read it. `sc_cmd` 4 / 5: the same with `sc_arg` = the group index.
- Job tooling: `tools/measure/scall286_job.py` (sections b30probe, b30look, a10probe, a10run, b30run; a job file carries `"ref": "<branch>"`, #111), `tools/measure/scall286_read.py` (the dumps), results `docs/measure/286_result.md`. Tests: `tests/host/test_scall286.py`.

## #291 node-matrix consumer inventory (#218 S0)

`src/dev/s291.c` (TELEM builds only, release bytes 0, `#include`d by telem.c after psub.c; no new asm) with the macro block `S291_*` in `src/helpers.h` (empty without TELEM) and one-line sites in `interp.c` (ip_tick / ip_begin / ip_end, A3 counts), `tick.c` (nmx_pre / nmx_post, no-graph count, the 0x8DDF0 rewrite flag), `occ_objects.c` (occ_part, its Newton sqrt loop), `seam_skin.c` (sems_draw setup = SW_KSET and the A2 node-block memo, sems_projx, sems_exact). Per Present one row of calls and native TSC cycles (raw rdtsc, no slow-down point) into a 256-row buffer (55 KB, extended pool); stock 0x7E530 is timed through run-time patches of its five call sites (naked C stub, bytes matched before any write, as psub.c). PC: `s291_cmd` 1 / 2 arm / disarm, `s291_run` 1 / 0 record; `tools/measure/s0_291_job.py` runs b30 and battle1 at the 60 target under hw_profile stock and prints the table (`docs/measure/291_result.md`). Cost: off one load + branch per site; on two rdtsc + two adds per scope (`s291_cal` cycles, measured at arm). Dev cave +0x2000 (telem, study); ptagent +6176 B. Test: tests/host/test_s291.py.

## #315 hot-loop profile of the culler and the GEAA passes (D-proc-108)

`src/dev/hl315.c` (OPT-IN: `#ifdef HLPROF`, which `h720-build` adds to telem / study only when `H720_HL=1` is in the environment, `gate/crates/build/src/flavour.rs`; without it telem, study, ptagent and release are byte-identical to a tree without #315; no new asm) with the macro block `HL_*` in `src/helpers.h` (empty without HLPROF). Build: `H720_HL=1 python3 tools/build_all.py t315hl --flavours t` (name such a tag ...hl: the manifest does not carry the switch); the telem cave grows 0x3000 with it. `HL_SCOPE(id)` opens an exclusive region on a stack: the raw TSC and RDPMC 0 / 1 between two switches go to the region on top (a child pauses its parent), so the regions partition the time and nothing is counted twice. Sites: every `CV_SCOPE` entry point of the culler (`occ*.c`) also opens its category as a region, plus the leaves `tri_hidden0` (box + tile test), `tri_exact` (setup, row loop) and `raster`, and on the GEAA side `sem_draw`, `sem_select`, `sem_fpass`, `sem_lpack`, `sem_compose`, `sem_tclook`, `se_lines` / `se_cdraw`, `semh_node`, `semk_draw`, `sems_draw`, `sems_projx`, `sems_exact`, the three builders, `sem_record`, `sem_pf`, `sem_psched`, `sem_bqrun`, `semh_frame` and `seam_post` (its own remainder). The per-call leaves (`tri_hidden0` family, `raster`, `sems_projx`) are gated by `HL_GATE`: every 8th call is measured (`hl_gmask`), the host scales it by `hl_gc / hl_gs` and takes the same time out of the parent (`hl_lcs`, the leaf's exclusive cycles under each parent).
The two P6 counters carry an event pair that rotates every Present inside ONE recording (`hl_ev`: PMC0 = DCU_LINES_IN, L2_LINES_IN, BUS_REQ_OUTSTANDING, RESOURCE_STALLS, BR_MISS_PRED_RETIRED, FLOPS, EMON_KNI_INST_RETIRED, MISALIGN_MEM_REF, DATA_MEM_REFS, UOPS_RETIRED, IFU_IFETCH_MISS; PMC1 = INST_RETIRED in most pairs). PMC0 belongs to the slow-down model (`telem_pmc_init`: L2_LINES_IN), so the job runs with `g_slow_pm` 1000 (model off, native times) and `hl_cmd 2` puts EvtSel0 / 1 back. Arming (`hl_cmd 1`) measures the cost of an empty scope pair (`hl_calw` wall cycles, `hl_calv` what the regions see) and runs an event self test per pair (workload A: 1000 x {fmul, addps, paddw + emms, a load across an 8 B boundary, a loop branch}; workload B: a 512 KB read sweep) so the codes are checked on the console, not only against the manual.
Resource: `hl_buf`, one block of 168103 words (672 KB, `HL_CAP` 1536 rows of `HL_ROW` words + the per-pair sums + the self test) from the extended pool at the first arm, never freed; `.bss` of the frame accumulators about 3 KB. `prof.c` gains (HLPROF only) the fine cave histogram: `prof_chist` (one bucket per `1 << prof_csh` bytes over `prof_ccl`, `prof_cn` buckets, the PC pokes the three before `prof_req` 5; the existing coarse cave bucket still counts every cave sample), allocated once like `prof_hist`; `tests/emu_prof.py` runs the real ISR over it, `tests/emu_hl315.py` the real regions. PC side: `tools/measure/hl315_lines.py` (the -g1 line table), `hl315_lib.py` (layout, analysis, attribution), `hl315_job.py` (the console job).
Counter programmers (#317 d): the P6 selectors are written by `telem_pmc_init` (boot: L2_LINES_IN / BUS_REQ_OUTSTANDING), `sem_pmframe` (`seam set mode=pmc1`), `i303_pmc1` (s291 arm) and now `hl_prog`. `hl_prog` overrides the first for the run only: arming refuses while `seam_pmc` is on (`hl_state` 0xE0000002), the job runs with the slow-down model off and `s291` disarmed, and `hl_cmd 2` writes the `telem_pmc_init` values back.
