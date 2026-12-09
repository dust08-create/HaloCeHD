# #286 result: a poke-driven script call, the a10e stairs and a b30 elevator ride

Code: `src/dev/scall.c` (TELEM builds, release bytes 0, ptagent +640 B: cave 0xadaf0 of 0xb0000, image end unchanged 0x465000; no GPU work, no allocation, no new asm, no game bytes patched). Tools (old console path, archived in #634 S9; not in the repo): `scall286_job.py`, `scall286_read.py`. Hardware: ptagent build t286bpta (main 286da291 + this branch). Ledger rows: `device_group_set_immediate_body` 0x117A80, `device_group_set_body` 0x118280, `device_group_data` 0x2FAB28 (provisional); `structure_bsp_switch` 0x58CD0 and the HS wrappers (`re/hs_functions.tsv`) were already there.

## What works (hardware)

| call | job | result |
|---|---|---|
| `sc_cmd` 1, `switch_bsp` 4 on a10 (start bsp 7) | 286-b, 286-c, 286-d | `sc_state` 1, AL 1, `sc_bsp` 4 afterwards (the log value), 272 to 276 million cycles (about 0.37 s at 733 MHz: the load is synchronous). No hang, no PFIFO RUNOUT. The a10 stairs bsp IS reachable by a poke now |
| `sc_cmd` 3, `device_set_position` on b30 machine 193 (`door small platform`, group 3) value 1.0 then 0.0 | 286-a, 286-b | refused value equal (AL 0, 1636 cycles); 1.0 to 0.0: AL 1, group value 0.0, device word +0x1B8 1.0 to 0.0 at once, 99,883 to 111,613 cycles |

## a10 stairs: NOT measured

With the bsp switched and the player put at the foot of the flight (-84.3, 23.2, 0.5) facing -x, input_disabled poked to 0, the player did not fall or move (z 0.5, velocity 0) for 2.5 s (286-b, 286-c, 286-d): the cryo cutscene freezes the player unit. Clearing the cutscene flag ([[0x2F9138]+9]) did not unfreeze it (286-d). Waiting for the cutscene to end first: 286-c (switch done early) saw cutscene still set after 220 s, 286-e (switch after the wait) saw it still set after 170 s; input_disabled was set again by the script every time it was poked clear. So no stock-vs-mode-2 run on the stairs exists. A next try needs the cutscene to end (a longer wait than 170 s from the load) or the player to be unfrozen by another field, then `a10run` of `scall286_job.py` does the rest (core-save, stock and splitj with a walking recording).

## b30 elevator ride: NOT measured

The only platform-like machine of the b30 map is `door small platform` (scenario machine 193 at 2.176 -23.121 2.146; tags with `elev` or `lift` in the name: none). Its position group is 3 and its position word +0x1B8 reads 1.0 in the scene `b30_elev`. Observed (286-a, 286-b):
- value 1.0 then nothing changes (equal value).
- Player put 0.6 above the platform origin (z 2.746): it ended at (2.63, -23.13, 3.125) one second later, i.e. pushed out of a solid up and 0.45 sideways; the platform object origin never moves (2.146), the device word goes to the new value at once, parent None. A call to 0.0 with that player beside it changed nothing for the player.
- Player at the scene's own spot (2.181, -23.121, 2.135) and the platform called to 0.0 (286-b): the player was pushed 0.32 in y in the first sample and the game then left the level for the main menu within the 5 s of polling (the player unit is gone: a crush death that deathless does not cover is the likely cause; not confirmed).
So the platform is a door-like machine whose collision moves with its animation, not an elevator that carries a standing player. No ride, no psub run. A mode 2 run was therefore not done there either; the hang record of #280 is not touched.

## Cost and budget

Jobs (console seconds): 286-a 351.5 (b30probe), 286-b 185.8 (b30look, a10probe), 286-c 310.1 (a10run, early switch), 286-d 93.7 (a10run, flag cleared), 286-e 226.5 (a10run, cutscene wait), 286-f 128.6 (restore of t261mrpta, done). The six jobs sum to 1296.2 s; the bridge total is 1300.5 of 1800 s (it counts about 4 s of overhead). Every job pays about 135 s of fixed cost (ensure_build, cold reboot at release).

## Open

1. a10 stairs: get the player unfrozen (a cutscene longer than 170 s from the load, or the unit field that freezes it), then run `scall286_job.py t286bpta --only a10run`.
2. b30: find a real moving platform (another map, or a machine whose motion is a translation) before spending console time; `sc_cmd` 3 / 5 drive any device by object or group index.
3. Dev hazard: a device call with the player in the way can end the level (menu); do not call it with the player near a closing door.
