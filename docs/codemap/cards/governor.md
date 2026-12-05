# governor

Measure the work limiting frame rate (`gov_frame`). Choose quality or CPU-work changes that can improve the frame (`gov_frame`); Keep or undo changes according to measured benefit (`lr_*`, `gcs_*`).

State: default-on in release · g_gov_en=1. verification not recorded.
Release cave: <span title="31540 bytes">30.8 KB</span> (includes alignment).

## Routines

- `div_hook` — div_hook: replays cached triangle-index commands when safe and otherwise resumes the game’s ordinary indexed draw (src/asm/53_cpu_levers.asm:69)
- `att_wrap` — att_wrap: keeps attachment updates aligned with the selected animation update rate and measures their cost (src/asm/53_cpu_levers.asm:291)
- `nmx_wrap` — nmx_wrap: avoids rebuilding unchanged node matrices and measures actual rebuilds for later reuse decisions (src/asm/53_cpu_levers.asm:222)
- `aip_wrap` — aip_wrap: skips eligible perception updates at the selected reduction rate and measures updates that still run (src/asm/53_cpu_levers.asm:261)
- `ptl_new_wrap` — ptl_new_wrap: keeps only the configured fraction of new particles when the controller reduces particle workload (src/asm/53_cpu_levers.asm:6)
- `ld_vbl` — ld_vbl: measures the game’s wait for display synchronization (src/asm/47_waits_limiter.asm:104)
- `ld_slp` — ld_slp: measures the game’s sleep interval for frame pacing statistics (src/asm/47_waits_limiter.asm:177)
- `w10_end` — w10_end: closes command-buffer pressure timing and resumes the stock wait path (src/asm/47_waits_limiter.asm:78)
- `ptl_upd_wrap` — ptl_upd_wrap: measures the game’s particle update cost for governor estimates (src/asm/53_cpu_levers.asm:246)
- 90 more supporting routines; request `--card governor --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00012EBB / 0x00012EBB q_Sleep | `ld_slp` | -&gt; SleepEx(ms, 0) |
| 0x0005B3AC / 0x0005B190 q_object_shadow_caster_draw | `rm_lod_wrap` | draws the object and its attachments (+0xC8 child, +0xC4 sibling, recursive @0x5B47D) through render_model 0xA26B0 |
| 0x0005B420 / 0x0005B190 q_object_shadow_caster_draw | `rm_lod_wrap` | draws the object and its attachments (+0xC8 child, +0xC4 sibling, recursive @0x5B47D) through render_model 0xA26B0 |
| 0x0008A152 / 0x00089080 unnamed | `ptl_new_wrap` | description not established |
| 0x0008FC07 / 0x0008FB70 object_update | `nmx_wrap` | per-object update, called from the objects loop (0x900E0 |
| 0x0008FC46 / 0x0008FB70 object_update | `att_wrap` | per-object update, called from the objects loop (0x900E0 |
| 0x00090294 / 0x000900E0 q_objects_update | `obi_wrap` | per tick: walks the objects, calls object_update 0x8FB70 (RE.md object_update order, H) |
| 0x000BCA56 / 0x000BCA20 unnamed | `lim_wrap` | description not established |
| 0x000BD983 / 0x000BD420 q_main_loop | `lim_wrap` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x00108FFC / 0x00108FD0 q_effects_frame_update | `ptl_upd_wrap` | game_time_update @0xFAB5D after the ticks, real dt: effects / particles per frame (contains particles_update 0x10E7A0) |
More: [All hook facts, saves, paths and callbacks](../../../docs/codemap/hooks.tsv).

## Neighbours

Calls: crash (2), culler (6), dev (7), frame (11), geaa (1), gpu (5), playtest (1), profiling (1).
Called by: dev (6), gpu (4).
Calls: build (1), crash (2), culler (6), dev (7), frame (11), geaa (1), gpu (5), playtest (1).
Called by: dev (6), gpu (4), shadows (3).

## Buffers and lifetime

- `gl_svd`: <span title="128 bytes">128 B</span>; static in the cave
- `gov_gm_c`: <span title="104 bytes">104 B</span>; static in the cave
- `gov_gm_g`: <span title="104 bytes">104 B</span>; static in the cave
- `gf_ph`: <span title="100 bytes">100 B</span>; static in the cave
- `gov_ph`: <span title="100 bytes">100 B</span>; static in the cave
- `gph_avg`: <span title="100 bytes">100 B</span>; static in the cave
- `gw_ph`: <span title="100 bytes">100 B</span>; static in the cave
- `cl_saved`: <span title="64 bytes">64 B</span>; static in the cave
- `gu_h`: <span title="64 bytes">64 B</span>; static in the cave
- `gph_jit`: <span title="50 bytes">50 B</span>; static in the cave
- `rate_nm`: <span title="50 bytes">50 B</span>; static in the cave
- `glr`: <span title="32 bytes">32 B</span>; static in the cave
- `gov_last_met`: <span title="32 bytes">32 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `g_gm_cheap_set=1` (src/asm/42_gov_glue_ab.asm:307)
- `g_gm_kick=0` (src/asm/42_gov_glue_ab.asm:309)
- `g_gov_en=1` (src/asm/42_gov_glue_ab.asm:342)
- `g_pf_dist=0x40` (src/asm/53_cpu_levers.asm:215)
- `gov_shd_en=0 (C zero initialization)` (src/gov.c:106)
- `gov_res_aim=86u` (src/gov.c:185)
- `gov_res_up=80u` (src/gov.c:203)
- `gov_hist_head=12u` (src/gov.c:251)
- `gov_sig_def=5u` (src/gov.c:298)
- `gov_sig_pct=2u` (src/gov.c:298)
- `gcs_hold=2000000u` (src/gov.c:302)
- `seam_sbgl=0 (C zero initialization)` (src/gov.c:561)
- `seam_sbgo=0 (C zero initialization)` (src/gov.c:561)
More: [Module controls and context](../../../docs/modules/governor.md).

## Rules and check status

- D-arch-1: scheduling (a module separate from the governor) selects when and by which path work runs before the governor reduces eligible work; both use one cost model. [no check yet]

## Mechanical flags

- gov_frame: 323 lines, 137 branches (threshold 120 lines / 20 branches)
- gov_step: 195 lines, 26 branches (threshold 120 lines / 20 branches)
- stats_load_line: 122 lines, 15 branches (threshold 120 lines / 20 branches)
- lr_can: 43 lines, 21 branches (threshold 120 lines / 20 branches)
- 6 buffers with unknown size
- 7 hooks without named containing stock functions
- 1 rules with no check

## Technique

```text
  Frame / CPU busy / waits + completed GPU span
  Bottleneck + learned phase / lever estimates
  Eligible lever levels → assembly consumers
  Next frame measured; keep / undo tested change
```

Facts are conservative static candidates; unknown means unresolved.
