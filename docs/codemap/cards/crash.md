# crash

Preserve useful fault context (`crash_filter`). Detect failed development boots and stalled frame progress (`hg_boot`, `hg_isr`, `hg_sec`); Capture a focused camera-cluster failure record (`t163_*`).

State: default-on in release. emulator only.
Release cave: <span title="2811 bytes">2.75 KB</span> (includes alignment).

## Routines

- `bc_add` — bc_add: records a small event with two values in the recent-execution history so a later crash report can show what happened first (src/asm/70_crash.asm:99)
- `crlf` — crlf: adds a line break while building a crash or diagnostic report (src/asm/70_crash.asm:338)
- `put_mod_state` — put_mod_state: adds current mod settings and drawing-state values to a crash or diagnostic report (src/asm/70_crash.asm:351)
- `crash_filter` — crash_filter: builds a report of the exception, registers, readable memory and recent events when the game crashes (src/asm/70_crash.asm:119)
- `rc_arm` — rc_arm: once per boot, makes KeBugCheckEx and KeBugCheck reset the console (src/crash_rel.c:57)
- `crash_init` — crash_init: prepares the crash buffer and installs the exception handler during startup so later faults can leave a report (src/asm/70_crash.asm:61)
- `put_breadcrumbs` — put_breadcrumbs: adds recent recorded events in oldest-first order to a crash or diagnostic report (src/asm/70_crash.asm:407)
- `kexport` — kexport: finds a console-kernel service by its export number when the crash helpers need a system operation (src/asm/70_crash.asm:77)
- `rc_reset` — rc_reset: the release kernel-stop handler (src/crash_rel.c:25)
- `rc_export` — rc_export: the address of a kernel export by ordinal, or 0 (src/crash_rel.c:46)
- `debug_log_write` — debug_log_write: builds and saves a requested diagnostic report containing mod state and recent events (src/asm/70_crash.asm:451)
- `addr_ok` — addr_ok: checks that a requested memory word is readable before a crash report follows that location (src/asm/70_crash.asm:306)
- `rc_patch` — rc_patch: overwrites the first six bytes of one kernel function with push rc_reset (src/crash_rel.c:38)
- `write_buf_file` — write_buf_file: saves a prepared crash or diagnostic report through the checked rotating-log writer, avoiding file access if an operation was already active (src/asm/70_crash.asm:470)
- `put_kv` — put_kv: adds a named numeric value to a crash or diagnostic report (src/asm/70_crash.asm:344)
- `dump_dwords` — dump_dwords: adds readable memory words to a crash report while avoiding pages the kernel says cannot be read (src/asm/70_crash.asm:271)
- 49 more supporting routines; request `--card crash --routine NAME` for a contract.
- 45 more supporting routines; request `--card crash --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: build (8), culler (2), dev (16), filesystem (24), memory (6), playtest (2).
Called by: build (1), dev (14), filesystem (2), governor (3), gpu (3), memory (3), playtest (14).
Calls: build (6), culler (2), dev (17), filesystem (21), memory (1), playtest (2).
Called by: build (1), dev (15), filesystem (2), governor (2), gpu (3), memory (3), playtest (14).

## Buffers and lifetime

- `b`: <span title="20480 bytes">20 KB</span>; per frame
- `g_crash_buf`: <span title="16384 bytes">16 KB</span>; allocated at boot
- `t163_cap`: <span title="1536 bytes">1.5 KB</span>; static in the cave
- `g_bc`: <span title="512 bytes">512 B</span>; static in the cave
- `t163_wring`: <span title="512 bytes">512 B</span>; static in the cave
- `t163_cn`: <span title="192 bytes">192 B</span>; static in the cave
- `t163_lring`: <span title="192 bytes">192 B</span>; static in the cave
- `t163_wlast`: <span title="128 bytes">128 B</span>; static in the cave
- `bc_names`: <span title="68 bytes">68 B</span>; static in the cave
- `t163_st`: <span title="64 bytes">64 B</span>; static in the cave
- `s_cr_inmod`: <span title="53 bytes">53 B</span>; static in the cave
- `cr_regnames`: <span title="48 bytes">48 B</span>; static in the cave
- `s_bcdm`: <span title="42 bytes">42 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `hg_drop=0 (C zero initialization)` (src/dev/hang.c:72)
- `hg_pgat=60u` (src/dev/hang.c:72)
- `hg_tries=0 (C zero initialization)` (src/dev/hang.c:72)
- `t163_on=0 (C zero initialization)` (src/dev/trap163.c:39)
- `t163_force=0 (C zero initialization)` (src/dev/trap163.c:41)
- `t163_force_cl=11u` (src/dev/trap163.c:41)

## Rules and check status

- D-geaa-10: permit handler-only recovery solely for an exact fault signature with stable, visually unnoticeable console evidence, preserved triple buffering and recovery counters. [no check yet]

## Mechanical flags

- crash_filter: 152 lines, 17 branches (threshold 120 lines / 20 branches)
- hg_ini: 48 lines, 24 branches (threshold 120 lines / 20 branches)
- 3 buffers with unknown size
- 1 rules with no check

## Technique

```text
  Exception callback
  Crash context + breadcrumbs → log
  Presents advance watchdog heartbeat
  Clock interrupt checks timeout → polled reset
```

Facts are conservative static candidates; unknown means unresolved.
