# profiling

Own every timer, counter and meter of the product (D-arch-86, #317): each quantity is measured once, in one place, and every reader (governor, stats overlay, telemetry record, measure jobs) reads that one value. Feature code places one-line site macros and never touches a counter.

State: default-on in release. verification not recorded.
Release cave: <span title="6075 bytes">5.93 KB</span> (includes alignment).
Release cave: <span title="6029 bytes">5.89 KB</span> (includes alignment).

## Routines

- `pf_k` — pf_k: gives the one measured processor-clock rate (ticks per microsecond) as a divisor that is never zero (src/pf.h:65)
- `pf_now` — pf_now: reads the low part of the processor clock (src/pf.h:32)
- `pf_rec_cyc` — pf_rec_cyc: the GEAA record path&#x27;s CPU cycles of the frame so far (the sampled record leaf scaled by its exact call count plus the contrast poll), for the SEAM value and the dev readers that run before the frame closes (src/pf.c:170)
- `pf_ov_build` — pf_ov_build: builds the whole statistics text once a second for the overlay (src/pf_ov.c:448)
- `pf_frame` — pf_frame: collects the latest frame’s time in each measured part (ticks, AI, objects, effects, GEAA, culler, interpolation, governor) for the governor, separating busy work from waiting (src/pf.c:306)
- `pf_window` — pf_window: publishes average and maximum costs and their normal variation when the governor’s group of measured frames closes (src/pf.c:396)
- `pf_clear` — pf_clear: clears the totals of the current measurement window before a new one begins (src/pf.c:278)
- `pf_to_us` — pf_to_us: converts processor cycles to microseconds with the measured clock rate, never an assumed one (src/pf.h:64)
- `ov_n_l1` — ov_n_l1: line 1 of the release page: FPS and the state (src/pf_ov.c:211)
- `pf_wsamples` — pf_wsamples: publishes the window means of the GPU read-back sample rows and phase columns (src/pf.c:375)
- `pf_ms` — pf_ms: formats a measured duration in milliseconds for the performance overlay (src/pf.c:416)
- `ov_dec` — ov_dec: appends an unsigned decimal number to the overlay text (src/pf_ov.c:50)
- `pf_lw_t1` — pf_lw_t1: the end of a timed call of a sampled net leaf: books the elapsed cycles minus the waits booked inside it (src/pf.h:153)
- `pf_gov_end` — pf_gov_end: finishes measuring the governor’s own work and books it, net of the waits inside it, to its quantity so its cost is counted accurately (src/pf.c:266)
- `ov_ph` — ov_ph: one column of the GPU phase line (src/pf_ov.c:204)
- `ov_lab` — ov_lab: a label followed by a per-frame window mean (src/pf_ov.c:192)
- `ov_gms` — ov_gms: a GPU read-back row as milliseconds, or a dash without a window or a sample (src/pf_ov.c:191)
- 53 more supporting routines; request `--card profiling --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x0008FBE6 / 0x0008FB70 object_update | `OCC_fa_s_otyp` | per-object update, called from the objects loop (0x900E0 |
| 0x000BC8E5 / 0x000BC8E0 q_render_frame_nogame | `OCC_fa_s_snd` | main-loop else-path when game time is not running: sound update 0x28320 @0xBC8E5 (the 106a SND stub site), layout 0xBBA00, 0x5D260 |
| 0x000BCB43 / 0x000BCB30 render_frame_windows | `OCC_fa_s_snd` | builds window descs via 0xBBA00 (layout from g_window_bounds/title safe), calls 0x5DBC0 |
| 0x000BD867 / 0x000BD420 q_main_loop | `OCC_fa_s_netf` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD90F / 0x000BD420 q_main_loop | `OCC_fa_s_dir` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD92D / 0x000BD420 q_main_loop | `OCC_fa_s_obsv` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000FAADF / 0x000FA920 game_time_update | `OCC_fa_s_netg` | Stock tick loop CALL @0xFAB11 |
| 0x000FAB5D / 0x000FA920 game_time_update | `OCC_fa_s_fxf` | Stock tick loop CALL @0xFAB11 |
| 0x0010976B / 0x00109760 game_tick | `OCC_fa_s_c87` | one 30 Hz game tick (no register args): FPU control word, timers, ai_update, players, effects tick(dt), player control / first person, game engine, hs_update, object list, objects_update, players after, messages |
More: [All hook facts, saves, paths and callbacks](../../../docs/codemap/hooks.tsv).

## Neighbours

Calls: build (6), dev (3).
Called by: culler (8), dev (7), geaa (34), governor (5).

## Buffers and lifetime

- `s291_mod`: <span title="2048 bytes">2 KB</span>; static in the cave
- `pf_gph_cpu`: <span title="112 bytes">112 B</span>; static in the cave
- `pf_gph_us`: <span title="112 bytes">112 B</span>; static in the cave
- `pf_wph_cpu`: <span title="112 bytes">112 B</span>; static in the cave
- `pf_wph_us`: <span title="112 bytes">112 B</span>; static in the cave
- `s291_x`: <span title="104 bytes">104 B</span>; static in the cave
- `s291_c`: <span title="52 bytes">52 B</span>; static in the cave
- `s291_n`: <span title="52 bytes">52 B</span>; static in the cave
- `pf_gm`: <span title="12 bytes">12 B</span>; static in the cave
- `pf_gs`: <span title="12 bytes">12 B</span>; static in the cave
- `pf_tmp`: <span title="12 bytes">12 B</span>; static in the cave
- `cull_time`: <span title="8 bytes">8 B</span>; static in the cave
- `ov_fine`: size unknown; static in the cave
- `pf_cnt`: size unknown; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `ov_rel=0 (C zero initialization)` (src/pf_ov.c:14)

## Rules and check status

- D-arch-86 (owner 12-02): one profiling module owns all CPU / GPU cost measurement; each quantity is measured once and every reader reads that one value; feature code only places site macros. [check: gate meter, WARN mode until the exception list is empty]
More: [All module rules](../../../docs/modules/profiling.md).

## Mechanical flags

- 16 buffers with unknown size
- 2 rules with no check

## Technique

```text
  Shared helpers; no independent pipeline.
```

Facts are conservative static candidates; unknown means unresolved.
