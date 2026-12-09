# #264 result: stock biped update vs two half steps (measure only)

The measurement code of #264 was asm (the psub asm file and 13 patch-table lines); it lives only at tag `evidence/264-psub-asm` and is not on main (asm freeze, D-arch-18). #268 ported it to C: `src/dev/psub.c` (naked call-site stubs, run-time patches as the old tl_codepoke did, removed in #634 S9; the xl cpoke op does it now); results of the re-measure: docs/measure/268_result.md.

Static classification: 46 provisional rows in re/names.tsv (task 264). Code: the psub asm file at the tag, now `src/dev/psub.c` (TELEM builds only, release bytes 0).
Hardware: ptagent build t264pta, scenes beach and b30_battle (both map b30), one synthetic tl_xin recording (390 ticks: 30 neutral, 120 forward, run-jump, 57 forward, 30 neutral, standing jump, 57 neutral, 60 strafe right, 30 neutral), stock vs `psub_on = 1`. Runs started on different ticks; paths were aligned by cross-correlation (residual about one tick of phase, 0.075 u).

## Run speed (units per tick)
| scene | stock walk | split walk | diff | stock strafe | split strafe |
|---|---|---|---|---|---|
| beach | 0.07502 | 0.07497 | -0.07 % | 0.0666 | 0.0666 |
| b30_battle | 0.07491 | 0.07495 | +0.05 % | not read | not read |

Criterion (within 1 %): PASS.

## Jump apex (rise above the take-off z)
| scene / jump | stock | split | diff |
|---|---|---|---|
| beach run-jump | 0.6526 | 0.6695 | +2.6 % |
| beach standing | 0.6526 | 0.6698 | +2.6 % |
| b30_battle run-jump | 0.6768 | 0.6898 | +1.9 % |
| b30_battle standing | 0.6526 | 0.6698 | +2.6 % |

Criterion (within 2 %): FAIL. Cause: not a bug. Per-tick Euler (v += control - g; pos += v) rises J/2 less than the continuous arc; half steps rise J/4 less, so the split is higher by J/4. With J = 0.0681 per tick (apex 0.65, g = 0.003565) J/4 = 0.0170, measured +0.0172. Proposed fix: J' = J - g/4 (psub_on = 2). NOT RUN ON HARDWARE.

## Clipping
No fall-through or clipping on the beach slopes or in b30_battle (beach min z 3.0889 stock vs 3.0886 split, path within one tick of phase). a10 stairs and b30 elevator: NOT MEASURED (a fresh a10 starts in the cryo cutscene, tn = 1; no scenes saved near stairs or the elevator).

## Cost per 0x4B9D0 call, microseconds (cycles / 733.33)
Histogram buckets 0.7 us, clamped at 178 us, over all calls since boot including idle and load ticks, so p99 and the means are unreliable.
| scene | player stock p50 | player split A+B p50 | share clamped (stock / split) | AI bipeds p50 |
|---|---|---|---|---|
| beach | 114 | 169 | 31 % / 15 % | 0 |
| b30_battle | 105 | >= 178 | 26 % / 54-67 % | 2-34 |
p99 is >= 178 us everywhere (not measured). A+B costs about 1.5-2x a stock player call.

## Console jobs (ticket budget 1800 s, used 1424 s)
| job | seconds | result |
|---|---|---|
| 264-a1 | 373 | ran, beach stock+split; trace wrapped, hist clamped |
| 264-a2 | 112 | failed at scene-prepare (poke: no reply) |
| 264-a3 | 714 | ran, beach, b30_battle, a10 (a10 useless); trace wrapped |
| 264-a4 | 142 | failed: to_game b30 via menu needs 612 s |
| 264-a5 | 55 | failed: same refusal, 364 s left |

## Next slice
Corrected jump (psub_on = 2), full non-wrapping trace with per-call cycles (build t264pta2, not run), p99, a10 stairs, b30 elevator. Reach b30 with `to_game b30 via=pc`.
