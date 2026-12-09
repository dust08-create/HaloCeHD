# #291 (#218 S0): node-matrix consumers, calls and cost per frame, b30 and battle1 (step A baseline)

Measured on hardware, build t291cpta (ptagent, `src/dev/s291.c`), job 291-a, console 503 s. hw_profile stock (slow disk + g_slow_pm 1910), FRAME RATE target 60 (set_fps 1; governor target 16667 us read back), scripted pan_only route, 8 s warmup, then one row per Present: b30_battle 512 frames, battle1 (c40) 388 frames. Code: `src/dev/s291.c`, `src/helpers.h` (S291_* macros, TELEM only), one-line sites in interp.c, tick.c, occ_objects.c, seam_skin.c. Job: `s0_291_job.py` (old console path, archived in #634 S9; not in the repo). Raw rows: `telemetry/s291/t291cpta_20261202-095905/` (local only).

**Read first.** At the stock CPU neither scene gets near the 60 target: frame p50 68.7 ms (b30) and 91.9 ms (battle1), 2 game ticks per frame. All per-frame values below are per such a frame (about 2 ticks); per tick halve them. Time is NATIVE TSC (1400 cycles/us, raw rdtsc, the scope overhead of 31 cycles per call removed); `stock` = native x 1.91 (g_slow_pm / 1000), the project's 733 MHz estimate, as the culler V0 split does. 0x8DDF0 is timed by nmx_wrap's own region clock (brought back to native by /1.91).

| consumer [M] | b30 calls p50 / p99 | b30 stock us p50 / p99 | battle1 calls p50 / p99 | battle1 stock us p50 / p99 |
|---|---|---|---|---|
| nm_wrap total (nmx_pre + 0x8DDF0 + nmx_post) | 728 / 736 | 3673 / 3973 | 638 / 655 | 3720 / 4131 |
| of which 0x8DDF0 computed | 224 / 232 | 3068 / 3277 | 165 / 182 | 3136 / 3424 |
| ip_tick | 2 / 2 | 1100 / 1256 | 2 / 2 | 0.7 / 853 |
| ip_begin | 1 / 1 | 905 / 995 | 1 / 1 | 17 / 298 |
| ip_end | 1 / 1 | 298 / 361 | 1 / 1 | 3 / 4 |
| culler occ_part (CV_PART) | 211 / 232 | 738 / 951 | 106 / 111 | 435 / 604 |
| of which the Newton sqrt loop | 118 / 145 (nodes 410 mean) | 351 / 497 | 60 / 78 (nodes 250 mean) | 216 / 331 |
| GEAA SW_KSET (sems_draw setup) | 10 / 10 | 217 / 242 | 33 / 37 | 807 / 934 |
| GEAA SK_PROJ (sems_projx) | 1221 / 1221 | 581 / 668 | 3951 / 4505 | 1931 / 2245 |
| GEAA SK_FACEX path (sems_exact, includes its projections) | 1241 / 1244 (faces 1520) | 1283 / 1393 | 3215 / 3709 (faces 4097) | 3389 / 3875 |
| stock 0x7E530 | 132 / 239 | 170 / 232 | 135 / 167 | 191 / 235 |

Counts per frame (mean): nmx_pre sees 728 / 638 objects; 577 / 548 of them have no animation graph (+0x7C = -1, 79 % / 86 %); 499 / 472 are exact-skipped. 0x7E530 per call site (0x666D1 0x66856 0x6F7C0 0x74CCB 0xA2918): b30 0 / 31.5 / 100.1 / 0 / 8.3, battle1 0 / 54.8 / 59.1 / 0 / 21.8; 813 / 887 node rows uploaded. ip_begin looks at 57 objects (622 nodes) in b30, of which 51.5 % have no graph; in battle1 interpolation is idle (alpha 1000, steady 2 ticks per frame: consistent with ip_lazy, not read directly): 0.4 objects per frame, so interpolation costs nothing there.

## S1-S3 against the design's [E] (mean ms per frame at the stock CPU, upper bounds)

| slice | design [E] | b30 [M] | battle1 [M] | verdict |
|---|---|---|---|---|
| S1 culler sqrt (the whole Newton loop; the replacement costs a few sqrtss) | 0.2-0.7 ms | 0.35 | 0.22 | confirmed on both (battle1 at the low edge) |
| S2 composed-node memo (SW_KSET x memo hit share; an upper bound, the setup also holds the face pass) | 0.1-0.3 ms | 0.00 (hit 0.0 %: every part draw has its own node block) | 0.18 (hit 21.9 % of nodes; 51.8 % of draws repeat the previous key, so a last-key memo gets all of it) | confirmed on battle1, nothing on b30: smaller there |
| S3 interp identity skip (ip_tick + ip_begin x share of nodes; an upper bound, since ip_tick is not per-node whose 0x8DDF0 did not rewrite since the last render, 23.5 % of nodes / 14.5 % of objects in b30; prediction wrong for 19 of 16831 compares) | 0.1-0.5 ms | 0.39 | 0.00 (lazy interpolation already off) | confirmed on b30 at stock speed with interpolation blending; zero on battle1 only at this sub-30 fps rate (2.00 ticks per frame, alpha 1000): a faster frame would bring interpolation work back |

Not in the design table, found here: 0x8DDF0 itself costs 3.1 ms per frame (1.5 ms per tick) on both maps, 224 / 165 computed objects at about 7 us native each, and is 2-3x any other consumer; nmx_pre over every object adds 0.55 ms. SK_PROJ is 0.25 us native per vertex projection; battle1 has 3.2x the projections and 2.7x the exact calls of b30. SW_KSET is 4x larger on battle1 (33 parts per frame) than b30 (10).

## Cost of the counters and deltas

Off: one load and a branch per site. On: two rdtsc and two adds per scope, 31 cycles inside the interval and 66 cycles in all (measured at arm, 256 empty scopes); about 8000 scopes per frame on battle1 is about 0.4 ms native, so absolute frame times here carry it (frame p50 is inflated by roughly that). The `net` columns remove the 31 cycles per call, not the 35 outside it. Not verified: whether the extra frame time changes what the governor sheds (no lever change was read; levers were left as found).

Release bytes +0 (build_all: release and playtest d C +0). Dev bytes: final branch (t291d) ptagent, telem and study +6176 B each (ptagent C 0xcd0 free; the measured t291cpta was +5504 before the merge with main) ; dev caves telem 0xB8000 -> 0xBA000 and study 0xBA000 -> 0xBC000 (flavour.rs CAVE_SIZES, D-arch-13; needed, telem had 592 B free). ptagent image end stays 0x465000; telem (0x46F000) and study (0x471000) image ends are past the HW-checked 0x465000 (telem was already past it on main at 0x46D000) and need the PTE proof before any deploy. Row buffer 256 x 54 words = 55 KB from the extended pool (the measured build had 512 rows, 110 KB; the final branch has 256 so the fragmentation gate needs no resource note).

Console time used: 503 s of 1800 s (one job).

Notes: the measured build was t291cpta (512-row ring); the branch head (256 rows, plus the #286 merge and the opcode check) was not re-run, the measured code is otherwise unchanged. No earlier b30 stock frame-time baseline exists in docs/measure to compare the 68.7 ms against.
