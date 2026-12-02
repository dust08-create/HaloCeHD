# dev

Expose what the game and mod did through counters and records (`telem_frame`). Sample CPU execution and attribute frame time (`prof_isr`, `fa_*`); Capture short frame bursts and developer diagnostics (`burst_post`, `fr_frame`).

State: default-on in release. verification not recorded.
Release cave: <span title="30536 bytes">29.8 KB</span> (includes alignment).

## Routines

- `input_update_hook` — input_update_hook: captures a custom screenshot shortcut after the simulation ticks controller input and suppresses captured buttons from gameplay (src/asm/60_debug_tools.asm:360)
- `str_copy` — str_copy: appends an ASCII string without its terminator while formatting settings or reports (src/asm/60_debug_tools.asm:1508)
- `f_open` — f_open: opens a synchronous file for screenshots, logs or settings using the resolved kernel file HUD (src/asm/60_debug_tools.asm:58)
- `put_hex8_a` — put_hex8_a: writes an eight-digit hexadecimal value into an ASCII diagnostic string (src/asm/60_debug_tools.asm:996)
- `take_screenshot` — take_screenshot: captures the presented frame and writes a numbered image, optionally paired with visibility data (src/asm/60_debug_tools.asm:525)
- 252 more supporting routines; request `--card dev --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00049C8F / ? unnamed | `psub_k_stick` | description not established |
| 0x00049C9C / ? unnamed | `psub_k_stick` | description not established |
| 0x00049CB5 / ? unnamed | `psub_k_stick` | description not established |
| 0x00049CF4 / ? unnamed | `psub_k_g` | description not established |
| 0x0004A117 / ? unnamed | `psub_k_step` | description not established |
| 0x0004A1DE / ? unnamed | `psub_k_fneg` | description not established |
| 0x0004A1EB / ? unnamed | `psub_k_fpos` | description not established |
| 0x0004BF72 / ? unnamed | `psub_anim` | description not established |
| 0x0004C4AB / ? unnamed | `psub_phys` | description not established |
| 0x0004C6F5 / ? unnamed | `psub_cnt1` | description not established |
| 0x0004C8C2 / ? unnamed | `psub_cnt2` | description not established |
| 0x0004CBA4 / ? unnamed | `psub_call` | description not established |
| 0x000531E1 / 0x000531B0 render_camera_cluster_update | `t163_w1` | per player window (render_player_window 0x5D990 @0x5D9A8, unconditional): leaf = bsp3d_point_leaf(sbsp+0xB4, point) |
| 0x00053210 / 0x000531B0 render_camera_cluster_update | `t163_w2` | per player window (render_player_window 0x5D990 @0x5D9A8, unconditional): leaf = bsp3d_point_leaf(sbsp+0xB4, point) |
More: [All hook facts, saves, paths and callbacks](../../../docs/codemap/hooks.tsv).

## Neighbours

Calls: build (58), crash (14), culler (23), filesystem (10), frame (2), geaa (3), governor (6), gpu (25), memory (15), playtest (5).
Called by: build (5), crash (17), culler (9), frame (5), geaa (5), governor (7), gpu (7), memory (4), playtest (26).

## Buffers and lifetime

- `buf`: <span title="24 bytes">24 B</span>; static in the cave (src/dev/telem.c:648)
- `telem_vp`: <span title="84 bytes">84 B</span>; static in the cave (src/dev/telem.c:204)
- `tl_cur`: <span title="1040 bytes">1.02 KB</span>; static in the cave (src/dev/telem.c:215)
- `tl_ring`: <span title="1040 bytes">1.02 KB</span>; static in the cave (src/dev/telem.c:216)
- `tl_recb`: <span title="24 bytes">24 B</span>; static in the cave (src/dev/telem.c:604)
- `tl_playb`: <span title="24 bytes">24 B</span>; static in the cave (src/dev/telem.c:604)
- `tl_hdr`: <span title="64 bytes">64 B</span>; static in the cave (src/dev/telem.c:606)
- `buf`: <span title="1048560 bytes">1020 KB</span>; unknown
- `tl_recb`: <span title="1048560 bytes">1020 KB</span>; unknown
- `va`: <span title="77824 bytes">76 KB</span>; per frame
- `g_shot_buf`: <span title="65536 bytes">64 KB</span>; persistent (lazy)
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `g_slow_pm=1000` (src/dev/62_telem.asm:743)
- `cm_n_off=0 (C zero initialization)` (src/dev/camo.c:20)
- `cm_n_on=0 (C zero initialization)` (src/dev/camo.c:20)
- `cm_on=0 (C zero initialization)` (src/dev/camo.c:20)
- `cm_req=0 (C zero initialization)` (src/dev/camo.c:20)
- `t0d_on=0 (C zero initialization)` (src/dev/t0d.c:136)
- `t0d_reset=0 (C zero initialization)` (src/dev/t0d.c:140)
- `t0d_clk_req=0 (C zero initialization)` (src/dev/t0d.c:145)
- `t0d_snap_req=0 (C zero initialization)` (src/dev/t0d.c:147)
- `telem_apply_req=0 (C zero initialization)` (src/dev/telem.c:168)
More: [Module controls and context](../../../docs/modules/dev.md).

## Rules and check status

- D-arch-7: use console-calibrated instruction, branch and cache estimates only for relative CPU regressions, never as absolute milliseconds or NV2A timing. [no check yet]
- D-proc-32: keep dev-only code in src/dev and compile its shared release hooks empty. [no check yet]
- D-proc-74: the screenshot copy moves to the GPU / DMA for speed; only simultaneous writes to the same surface matter; keep its memory down (issue #50). [no check yet]

## Mechanical flags

- take_screenshot: 257 lines, 30 branches (threshold 120 lines / 20 branches)
- stats_opts_line: 229 lines, 13 branches (threshold 120 lines / 20 branches)
- stats_build: 196 lines, 17 branches (threshold 120 lines / 20 branches)
- tl_poll: 105 lines, 73 branches (threshold 120 lines / 20 branches)
- ini_extra_load: 186 lines, 39 branches (threshold 120 lines / 20 branches)
- telem_frame: 59 lines, 38 branches (threshold 120 lines / 20 branches)
- 20 buffers with unknown size
- 32 hooks without named containing stock functions
- 3 rules with no check

## Technique

```text
  Present / feature counters
  Collect frame record
  Batch records
  Send packet to configured host
```

Facts are conservative static candidates; unknown means unresolved.
