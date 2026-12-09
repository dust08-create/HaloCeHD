# #292 (#218 step A, S1): culler node-bound sqrt, Newton loop replaced by sqrtss with a round-up

Change: `occ_part` (src/occ_objects.c) takes each used node's radius with `occ_node_r(d)` (src/helpers.h): `d < 1e-6 -> 0`, else `sse_sqrt(d) * 1.0000005f`. It replaces 24 `divss` steps per node. sqrtss is correctly rounded (<= 2^-24 relative) and the multiply adds at most 2^-24 more, so the result is never below the exact root (no false cull); the round-up is 5e-7 relative, i.e. bounds only grow. The #291 scope (`S9_CVSQ`, `S9X_CVSQN`) still wraps the line, so the saving is measured with the same instrument.

Measured on hardware, build t292apta (ptagent, branch head of #292), job 292-b, same harness and settings as 291-a (`s0_291_job.py`, old console path, archived in #634 S9: hw_profile stock = slow disk + g_slow_pm 1910, FRAME RATE target 60, scripted pan_only route, 8 s warmup, one row per Present). Baseline = `docs/measure/291_result.md` (t291cpta, job 291-a). Times are per frame (about 2 game ticks), net of scope overhead; `stock` = native x 1.91. Raw rows are local (`telemetry/s291/t292apta_20261202-104316/`).

| per frame | b30 before | b30 after | battle1 before | battle1 after |
|---|---|---|---|---|
| S9_CVSQ calls p50 (nodes loop entered) | 118 | 132 | 60 | 59 |
| S9_CVSQ native us p50 net | 183.8 | 16.9 | 112.9 | 8.2 |
| S9_CVSQ stock us p50 / p99 | 351 / 497 | 32.2 / 39.5 | 216 / 331 | 15.7 / 23.2 |
| culler occ_part stock us p50 / p99 | 738 / 951 | 454 / 542 | 435 / 604 | 233 / 302 |
| S1 saving, mean stock ms/frame (design E 0.2-0.7) | 0.35 bound (before) -> 0.03 left | | 0.22 -> 0.02 | |
| frame p50 (us) / frames recorded | 68668 / 512 | 66976 / 256 | 91870 / 388 | 92538 / 256 |

Saving: the loop falls from 351 to 32 stock us (b30, about -0.32 ms per frame) and from 216 to 16 (battle1, about -0.20 ms). Frame p50 moves -1.7 ms on b30 and +0.7 ms on battle1; the repeat of the baseline in this session (job 292-c, t291cpta: b30 69174, battle1 88914) shows the run-to-run spread is about +-2-3 ms, so the frame p50 is not a result of this slice: the saving is read from the scope, not from the frame time. (The call count differs between runs because the route and ticks differ; the calls p50 are in the same band as the baseline.)

## Culling result

- Proof: `the retired test_occ_sqrt (#379)` compiles the real `helpers.h` with gcc and runs `occ_node_r` over 30 million squared distances (denormals, smallest normals, up to FLT_MAX, around 1e-6, random over a wide exponent range) against double `sqrt`: never below the exact root (0 of 30 M), worst overshoot 5.8e-7 relative, `d < 1e-6` exactly 0, NaN stays NaN, inf stays huge. Against the replaced Newton loop (kept in the test as the reference only) over 1e-6 .. 1e8 (10.9 M values): the new bound is never lower (0), at most 6.4e-7 relative higher. A part's cull outcome can therefore only change if its bound sits within about 5e-7 of a decision threshold, and only toward keeping more.
- Hardware counters (job 292-c, baseline t291cpta, occ_last sampled about once per second while rows are recorded: ptest, pocc, pbad, pbadm, pbads): b30 47 samples, ptest 216.6 / pocc 19.96 / pbad 0 / pbads 0 per sample; battle1 49 samples, ptest 94.0 / pocc 1.37 / pbad 0 / pbads 0. **Not obtained for the new build:** the job 292-d (same sampler on t292apta) was refused by the console budget gate (the scene load needs 608 s, 589 s were left of the 30 min), so no hardware pocc/pbad/pbads for t292apta exist. The 292-b run (before the sampler existed) did not read them; it shows no change in CVSQN (node count per frame 480 / 243, the same band as the baseline) and the game ran both scenes. The host proof above is the evidence for "same culling result"; a hardware counter pair for t292apta needs about 300 s more console time (a waiver on the ticket).
- Harness addition (archived in #634 S9): `s0_291_job.py` also sampled `occ_last` (ptest, pocc, pbad, pbadm, pbads) while the rows are recorded and prints one line per scene; it is in the branch.

## Cost

- Release bytes: -32 B (C), asm +0, cave -32 (t292ar vs main 32588d4f, build_all). Playtest, telem, study and ptagent: +0 each (dev caves unchanged). GPU work per frame: 0 (no draw, bind, clear or wait touched).
- Console time: 1330 s of 1800 s over five jobs: 292-a 277 s (failed: one poke without reply during the b30 menu navigation, before any measured code ran; console flake), 292-b 295 s (the measurement above), 292-c 450 s (baseline counters, t291cpta), 292-d 175 s (refused, see above), restore of the default build t261mrpta 132 s (done, health checked).
