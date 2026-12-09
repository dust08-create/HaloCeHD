# #268 result: half-step re-measure in C

Code: `src/dev/psub.c` (C port of the #264 asm at tag `evidence/264-psub-asm`; naked call-site stubs, 12 run-time patches armed by the poke `psub_cmd` = 1 and restored by 2; TELEM builds only; release bytes +0, ptagent +2336 B). PC tools (old console path, archived in #634 S9; not in the repo): `psub_job.py`, `psub_read.py`.
Hardware: ptagent builds t268dpta (modes 0, 1) and t268epta (mode 2): mode 2 is compared with modes 0/1 of another build (cross-build; the two differ only in the mode-2 code), scene `beach` (b30) and `b30_battle` (b30, AI present), the #264 recording (390 ticks: forward, run-jump at 150, standing jump at 240, strafe 300-359), each run started by a core-load of the same scene. Every dump has exactly 390 player calls (trace) and the AI calls of the same 390 ticks.

## Install / restore
`SMOKE PASS` before every recording job: psub_state 0 -> 1, all 12 sites read back patched, then -> 0 and all 12 read back stock. No freeze, reset or crash in any job.

## Mode 2 (what it is)
The first try, J' = J - g/4 on the ctx +0x38 offset in half step A, changed nothing (mode 2 = mode 1 to 5 digits; the `psub_nj` debug counter that said that offset is never non-zero in A came from a dump that was not kept, so treat it as unconfirmed). Mode 2 is now the same J' applied to the vertical velocity of the launch tick (flag +0x424 bit 0 rises and vz > 0.02). Bit 0 means AIRBORNE, not jump pending, so a ramp, stair-step or elevator launch with vz > 0.02 can fire the correction too (one -0.00089 per launch; #276 measures that). In the mode-2 run `psub_nc` = 2 (the two jumps); modes 0 and 1 do not use it.

## Results, beach (b30)
| | stock | A+B (mode 1) | mode 2 |
|---|---|---|---|
| run speed /tick | 0.07455 | 0.07451 (-0.05 %) | 0.07451 (-0.05 %) |
| strafe /tick | 0.06663 | 0.06663 (0.00 %) | 0.06663 (0.00 %) |
| apex run-jump | 0.65212 | 0.66954 (+2.67 %) | 0.65261 (+0.07 %) |
| apex standing jump | 0.65262 | 0.66979 (+2.63 %) | 0.65286 (+0.04 %) |
| min z | 2.8178 | 2.8178 | 2.8178 |

Mode 2 apex within 2 %: PASS (+0.07 %, +0.04 %). Run speed within 1 %: PASS (-0.05 %). Min z is equal to 4 decimals (no fall-through on the beach slopes; max path separation 0.11 xy, 0.05 z, a phase of about one tick).
b30_battle (modes 0, 1 only; mode 2 not run, see below): run speed +0.00 %, apex +2.38 % / +2.63 % (mode 1), min z 1.4074 = stock; the strafe segment differs (stock 0.0626 vs 0.0661, +5.7 %, path separation 0.61): the stock run is the odd one (beach 0.0666 both), contact with an AI in that scene, not examined.
Note on the standing jump: in A+B the take-off tick already moves z (+0.034), so the reference z for the standing-jump apex is the tick before the press (psub_read.py, fixed in this slice).

## Cost per 0x4B9D0 call (us, 733.33 cycles/us, 1.4 us buckets up to 1.43 ms, none in the last bucket: unclamped). Player from the 390-call trace (exact), AI from the histogram of the same 390 ticks.
| scene | player stock p50 / p99 | player A+B p50 / p99 | player mode 2 p50 / p99 | AI p50 / p99 (stock run) | AI calls |
|---|---|---|---|---|---|
| beach (b30) | 108.6 / 208.4 | 151.2 / 291.9 | 154.8 / 296.6 | 0.7 / 179.4 | 7410 |
| b30_battle (b30) | 140.3 / 461.4 | 224.8 / 688.9 | not run | 48.2 / 270.2 | 11682 |
n = 390 per run leaves about 4 calls above p99, so p99 is coarse. A+B costs 1.39x (beach) to 1.60x (battle) a stock player call at p50, 1.40x / 1.49x at p99. a10: not measured.

## Not measured
- a10 stairs and b30 elevator (no clipping check): no scene exists near either and there was no console budget left to create them. The a10 start is the cryo cutscene; the object scan for the elevator (`--scan`, lists machine / scenery objects of the map with position and tag name) did not run.
- a10 cost numbers, b30_battle mode 2.

## Console jobs (ticket budget 1800 s, used 1467 s)
| job | seconds | result |
|---|---|---|
| 268-a1 | 195 | deploy + install check (job script bug in the check, not the code) |
| 268-a2 | 7 | refused: the lease was held by a #274 job |
| 268-b1 | 393 | install/restore PASS; beach modes 0, 1, 2 (first mode 2: no effect, see above) |
| 268-b2 | 305 | scene-prepare: poke no reply (see #266), nothing recorded |
| 268-b3 | 499 | beach mode 2; b30_battle modes 0, 1; core-load failed before b30_battle mode 2 |
| 268-b4 | 39 | refused: a redeploy of t268epta needs 405 s, 333 s left |
