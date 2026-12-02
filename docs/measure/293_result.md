# #293 (#218 S2): GEAA composed-node last-key memo, result

Code: `sems_nset` and `sems_mk` in `src/seam_skin.c` (called by `sems_draw`), `sem_fgen` in `src/seam_model.c`. Test: `tests/host/test_s293_memo.py`. Measured on hardware with `tools/measure/s0_291_job.py` (new `--shot`), build t293apta, job 293-a: same settings as 291-a (hw_profile stock, FRAME RATE target 60, pan_only route, 8 s warmup, 256 rows per scene). Raw rows: `telemetry/s291/t293apta_20261202-111924/` (local only).

## Memo key (every input of sems_comp, compared bit for bit)

`sems_comp(R, cam, m, C, cb)` reads only the window's R (16 floats), the window's cam (3 floats) and the node block `m` (13 floats at `mats + 13 * x`). The key is therefore: the node block base address `mats`, the frame counter `sem_fgen`, `f->R`, `f->cam`. `sem_fgen` is bumped at the top of `se_model_begin`: the node blocks live in `sem_frame->nodes`, written only by `sem_nfill` into fresh space (`used` only grows within a frame), but the two `sem_frames` slots reuse the same addresses in alternate frames with different content, and a freed and reallocated `sems_nd` is zeroed; both change the generation. The value is `sems_nd[x].K` and `.cam` in place plus a 64-bit mask of the nodes composed under the key (`sems_mk.ok`); a different key drops the mask, a node that fails `sems_comp` is never marked (the draw returns 0 as before). The margin bounds `hi` / `lo` depend on the part's bind sphere and are recomputed on every draw. The Halo matrices that interp (ip_begin / ip_end) rewrites are not an input: sems_draw reads its own copy of the node block, taken at record time. State 96 B (`sems_mk`: blk, gen, mask, R, cam).

## Parity

`tests/host/test_s293_memo.py` cuts the real `sems_comp` and `sems_nset` out of `src/seam_skin.c`, compiles them with gcc and replays 4000 draws twice, memo on and memo off (key broken before each call), comparing the return value, the node count and all 64 `sems_nd` entries (K, cam, hi, lo) bit for bit after every draw: 0 mismatches. The sequence has repeated blocks and windows with different masks, R-only and cam-only window changes, new blocks, a new frame generation at the same block address with different content, nodes that fail `sems_comp` (scale 0, a huge offset), node indices past the record's count, parts with and without a bind sphere. Memo on composes 4213 nodes against 7224 with it off. Mutation check: removing the generation, the cam or the R comparison from the key each makes the test fail. On hardware the result is not compared bit for bit (no per-edge dump in this job); the scene picture below only shows that GEAA still draws.

## Hardware numbers (stock CPU estimate, us per frame, p50 / p99)

| scene | SW_KSET before (291-a) | SW_KSET after (293-a) | memo hit (nodes) | draws repeating the key |
|---|---|---|---|---|
| b30_battle | 217 / 242 | 219 / 309 | 0.0 % | 0.0 % |
| battle1 | 807 / 934 | 837 / 980 | 24.1 % | 54.9 % |

The hit rate is the S291 counter (`SDHITL`, nodes the previous draw's key already had) on this build; it matches 291-a (21.9 % then, 24.1 % now, another run of the same route). **No saving is visible in SW_KSET: the changes (+2 and +30 us) are inside the run-to-run noise, and the frame times differ the same way (b30 p50 67.6 ms against 68.7, battle1 92.7 against 91.9).** The reason is that the 0.18 ms of the S0 table was an upper bound (SW_KSET x hit share), but SW_KSET is mostly the face pass of the same function (one `sem_fd` per face, 4097 faces on battle1); the memo removes only the `sems_comp` call of the hit nodes: about 63 of 264 nodes per frame on battle1, an estimated 0.01-0.03 ms at the stock CPU (instruction count, not measured separately). The S2 bound of the design (0.1-0.3 ms) is not reachable by this memo; the face pass would be the place to look (per face, not per node).

Scene picture on hardware: battle1 with GEAA on (frame stats show GEAA CPU 13.7, SKIN P/FP 61788/27206 edges), local only: `HaloCeHD/screenshots/shot1598.png` (b30: `shot1597.png`). Explosion fills the middle of the frame, outlines of the Covenant bodies are visible left of it.

## Bytes and GPU work

Release +384 B (C +384, asm +0; 96 B of it the state); playtest +416, telem +416, study +416, ptagent +416 (cave sizes unchanged, C free 0x890 on telem). GPU work per frame (binds, clears, waits): 0 added, no draw-call or shader code touched.

Console time: job 293-a 432 s, plus the restore job of the default build t261mrpta.
