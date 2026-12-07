# playtest

Collect useful evidence when a tester reports a problem (`pt_frame`). Pair screenshots with current state and crash information (`pt_state_fmt`); Identify the tested build on screen (`src/playtest/64_playtest.asm`).

State: playtest-only. verification not recorded.
Release cave: <span title="0 bytes">0 B</span> (includes alignment).

## Routines

- `pt_ckpt_hook` — pt_ckpt_hook: records an stock checkpoint, revert or game-state save/load event for the next tester problem report (src/playtest/64_playtest.asm:817)
- `pt_coreload_hook` — pt_coreload_hook: records an stock checkpoint, revert or game-state save/load event for the next tester problem report (src/playtest/64_playtest.asm:875)
- `pt_coresave_hook` — pt_coresave_hook: records an stock checkpoint, revert or game-state save/load event for the next tester problem report (src/playtest/64_playtest.asm:847)
- `pt_revert_hook` — pt_revert_hook: records an stock checkpoint, revert or game-state save/load event for the next tester problem report (src/playtest/64_playtest.asm:833)
- `pt_boot` — pt_boot: prepares tester capture buffers and the invalid-instruction exception bridge during startup, before a crash can need them (src/playtest/64_playtest.asm:42)
- `pt_crash_write` — pt_crash_write: creates a tester crash folder and saves the crash context and state report, allowing the ordinary crash log as fallback if folder creation fails (src/playtest/64_playtest.asm:967)
- `pt_draw` — pt_draw: draws the tester snapshot notice and the small build identity over the game HUD when requested (src/playtest/64_playtest.asm:786)
- `pt_fwrite_acc` — pt_fwrite_acc: writes part of a tester screenshot and accumulates how many bytes actually reached the file (src/playtest/64_playtest.asm:297)
- `pt_idt_restore` — pt_idt_restore: restores the kernel’s original invalid-instruction handler before a development warm reboot (src/playtest/64_playtest.asm:108)
- `pt_last_state` — pt_last_state: updates the tester’s last-known state file and records the worst file-write delay for later diagnosis (src/playtest/64_playtest.asm:896)
- `pt_overlay_flags` — pt_overlay_flags: reports whether the snapshot notice or paused-game build identity needs drawing on this frame (src/playtest/64_playtest.asm:764)
- `pt_snapshot` — pt_snapshot: starts a problem snapshot when the tester presses the capture control, pairing the screenshot with state and optional game-save evidence (src/playtest/64_playtest.asm:436)
- `nl` — nl: adds a line break to the tester state report (src/playtest/playtest.c:66)
- 32 more supporting routines; request `--card playtest --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x000BD536 / 0x000BD420 q_main_loop | `pt_revert_hook` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD5B8 / 0x000BD420 q_main_loop | `pt_ckpt_hook` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD5F4 / 0x000BD420 q_main_loop | `pt_revert_hook` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD61B / 0x000BD420 q_main_loop | `pt_revert_hook` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD69F / 0x000BD420 q_main_loop | `pt_coresave_hook` | Halo main loop (called by main_game 0x56960 @0x56973) |
| 0x000BD6B9 / 0x000BD420 q_main_loop | `pt_coreload_hook` | Halo main loop (called by main_game 0x56960 @0x56973) |

## Neighbours

Calls: crash (14), culler (8), dev (26), filesystem (3), memory (2).
Called by: build (1), crash (2), dev (5), frame (1), governor (1).

## Buffers and lifetime

- `g_pt_buf`: <span title="98304 bytes">96 KB</span>; allocated at boot
- `g_pt_cbuf`: <span title="65536 bytes">64 KB</span>; allocated at boot
- `pt_ft`: <span title="6144 bytes">6 KB</span>; static in the cave
- `pt_ud_ctx`: <span title="576 bytes">576 B</span>; static in the cave
- `g_pt_ntext`: <span title="128 bytes">128 B</span>; static in the cave
- `pt_path`: <span title="96 bytes">96 B</span>; static in the cave
- `s_pt_prov`: <span title="92 bytes">92 B</span>; static in the cave
- `pt_ud_rec`: <span title="80 bytes">80 B</span>; static in the cave
- `s_core_failed`: <span title="77 bytes">77 B</span>; static in the cave
- `s_core_cleared`: <span title="74 bytes">74 B</span>; static in the cave
- `s_core_open`: <span title="68 bytes">68 B</span>; static in the cave
- `s_core_notgame`: <span title="67 bytes">67 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- D-proc-26: provide a playable build with boot-active labelled Back + D-pad left/right mode cycling for visual trade-offs. [no check yet]
- D-proc-32: keep tester-only code in src/playtest and select it through the build flavour definitions. [no check yet]

## Mechanical flags

- 6 buffers with unknown size
- 2 rules with no check

## Technique

```text
  gov_frame timings
  1,024 × 3 u16 ring · 6,144 B
  Validated stock pointer reads + format snapshot
  Assembly appends settings / event log
```

Facts are conservative static candidates; unknown means unresolved.
