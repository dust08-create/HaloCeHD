# #276 result: psub (half-step) at the b30 elevator, the b30_battle jump and a10

Code: `src/dev/psub.c` unchanged (#268). New tool (old console path, archived in #634 S9; not in the repo): `psub276_job.py` (one bridge job per run: ensure_build with the set_good fallback, arm, per-section try/except, a teleport helper that pokes the player object's position and velocity, a wait-for-control poll). `psub_read.py` now printed `nan` instead of dividing by zero for a standing recording.
Hardware: ptagent build t268epta, ticket console time 1404 of 1800 s. Release bytes 0, no GPU work. Dumps (local only): `HaloCeHD/telemetry/276/`.

## What was measured

| spot | result |
|---|---|
| jump at the b30 elevator spot (scenario machine 120, `door small platform`, 2.176 -23.121 2.146) | measured: stock vs mode 2, 390 ticks, two standing jumps; no fall-through, but the standing surface is not confirmed to be the platform (see below) |
| b30_battle mode 2 | **FAIL: the game hangs at tick 151, the tick after the first take-off, twice (276-e, 276-g)** |
| a10 cost per 0x4B9D0 call | NOT measured: the player had no control within 180 s of the load |
| a10 stairs | NOT measured, cannot be reached by a poke (cause below) |

## b30 elevator (scene `b30_elev`, saved with scene-save from the core slot)

The player was put at the platform's x, y by poking position (obj +0xC) and zeroing velocity (obj +0x18) in b30 (scene-prepare b30_battle via=pc, then pause, poke, resume 4.5 s, core-save). It settled at z 2.1346 at the platform's x, y (platform object z 2.146, parent None). Recording `psub276e.inp`: stand 90 ticks, A (jump) at 90, stand, A at 240, stand to 390. The settled z 2.1346 is the floor height around the platform (2.135), not the platform's z 2.146, and the player's parent was None, so it was NOT shown that the player stood on the platform.

| | stock | mode 2 | delta |
|---|---|---|---|
| min z | 2.1346 | 2.1346 | 0 |
| standing-jump apex (above 2.1346), jump 1 at tick 90 | 0.29731 | 0.29729 | -0.01 % |
| standing-jump apex (above 2.1346), jump 2 at tick 240 | 0.29738 | 0.29734 | -0.01 % |
| path, max xy / max z difference over 390 ticks | | 0.0010 / 0.0341 | the z figure is the jump arc; "one phase step" is a guess, unverified |
| mode-2 launch corrections (`psub_nc`) | 0 | 2 (the two jumps) | |

No fall-through at the elevator spot: both modes land back at exactly 2.1346 after each jump and stay.

**Limit:** the platform machine stayed at 2.146 for the whole recording (it moves only when the level script triggers it), so this is a jump at the elevator spot, not a ride. The ride (the platform carrying the player up or down, a launch from a moving surface) was not exercised. Triggering it needs the level script or a poke of the device position, which this ticket did not have the console time for.

Cost per 0x4B9D0 call at the elevator (us, p50 / p99; the player call here is expensive because it stands on a machine object):

| | stock | mode 2 |
|---|---|---|
| player (exact trace, 390 calls) | 585.2 / 947.1 | 787.1 / 1394.1 |
| AI / other (histogram) | 41.2 / 130.6 | 41.2 / 118.0 |

Mode 2 is 1.35x the stock player call at p50.

## b30_battle mode 2: hang

Both runs of mode 2 (psub_on = 2) on the scene b30_battle ended the same way: the trace holds 151 player calls (ticks 0..150), `psub_nc` = 1 (the correction fired once, on the take-off at tick 150: vz 0.06822 in mode 1 became 0.06733), then the game stops. The next hw call found screen = menu, map = ui; the first run left `telemetry/crash_20261202_052807.txt`, a HANG WATCHDOG report (idle 10 s, no registers captured). The #268 beach run and the two elevator jumps with the same correction did not hang, and mode 1 (A+B without the correction) ran the full 390 ticks on b30_battle in #268. So the hang follows the correction on this scene; the cause was not found (the dump carries no instruction pointer; no console time was left for a second reproduction with the watchdog capture). It is deterministic in this scene (2 of 2, same tick). Evidence: run 1 (job 276-e) survives only as its job log, `276-e.log` line 177 (RESULT tn 151, nj_jv_nc [0,0,1], map ui); its dump was overwritten. The surviving dump is run 2 (job 276-g, `276-g.log` line 174). The crash file does not name the tick: the tick comes from the trace length.

Consequence: the #268 statement "no freeze or reset" holds for the beach and the elevator only. Mode 2 is a dev measurement switch (TELEM builds), so nothing ships, but the corrected jump is not safe on b30_battle until the cause is known. A next step is to run b30_battle in mode 2 with the code-poke site list watched, or to apply the correction one tick later (unverified idea).

Cost per call on b30_battle for the 151 calls that exist. Windows differ: player columns are the first 151 ticks (tick 150 = take-off) of each run; the AI stock figure is the WHOLE 390-tick stock run (11682 calls; the histogram cannot be cut by tick), the AI mode 2 figure is the 151-tick run (4743 calls):

| | player stock | A+B | mode 2 | AI stock p50/p99 | AI mode 2 p50/p99 |
|---|---|---|---|---|---|
| player: first 151 ticks; AI: stock 390 ticks, mode 2 151 ticks | 284.3 / 461.4 | 424.0 / 636.2 | 415.6 / 584.7 | 48.2 / 270.2 | 45.4 / 253.4 |

(the whole-run #268 figures are stock 140.3 / 461.4 and A+B 224.8 / 688.9.) Mode 2 costs about the same as A+B, as on the beach.

## a10 and its stairs

- **Cost:** `to_game a10 via=pc` was followed for 180 s: the cutscene flag cleared after about 100 s but `input_disabled` stayed set for the remaining 80 s (the scripted wake-up). No scene could be saved with control, so no a10 recording ran. (The a10 start scene can be saved once the script hands control over: wait longer than 3 min, or poll `input_disabled`.)
- **Stairs:** read from the map file, the only real stair geometry in a10 is bsp a10e (index 4): an 11-step flight, riser 0.103, treads 0.2 to 0.3 deep, from z 0 at (-84.5 .. -86.4, 23) to z 1.03, then a second flight to z 2.03 (decal `decal floor stair` at -84.26 23.23). The start bsp a10a (index 0, cryo bay) has no tread chain and no ramp. The game switches the loaded collision bsp only by script (`switch_bsp`), so a position poke into the a10e area drops the player out of the loaded geometry. Reaching the stairs needs the level played from the cryo bay to the a10e switch. Not done.
- The other maps checked (b30 bsps, a30, a50, b40, c10, c20, c40, d20, d40) have no tread chain of 6 steps or more; Halo stairs there are collision ramps. The beach slopes of #268 are the ramp case that was measured.

## Process notes

- `ensure_build t268epta` was refused because good.xbe held the same build (boot guard); fix: `set_good t274bpta` with `--budget 450`, then `ensure_build retry=true`. Two jobs and 98 s were lost to it.
- A scan of every machine, scenery and control object (3 peeks each, 885 objects, 0.77 s per object) was killed at 310 objects; `objrows` now reads one peek per machine and the tag name only near a given point.
- Default build t261mrpta restored at the end.
