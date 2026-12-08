# tooling

Build images and inspect source, tests, captures and retail knowledge (`tools/README.md`). Provide deterministic code maps and cited context (`codemap.build_index`, `pack.build_pack`); Keep host checks and reference checks runnable without a console (`gate/crates/checks/src/refcheck.rs`).

State: host-only. verification not recorded.
Release cave: <span title="0 bytes">0 B</span> (includes alignment).

## Routines

- `Boot` — Boot: boots the patch with a simulated console filesystem for persistence and error-path tests (tests/emu_fs.py:37)
- `_spy` — _spy: records filesystem-busy state when a mocked file-create call occurs (tests/emu_fs.py:418)
- `check` — check: reports a filesystem assertion and records failed cases (tests/emu_fs.py:25)
- `crumbs` — crumbs: reads the most recent boot breadcrumb records for filesystem failure assertions (tests/emu_fs.py:488)
- `dmap_boot` — dmap_boot: creates a boot fixture with selectable drive mapping and symbolic-link failure behavior (tests/emu_fs.py:468)
- `prefix_ok` — prefix_ok: checks that loaded settings retain valid bounded values in the shared settings prefix (tests/emu_fs.py:62)
- `Boot` — Boot: models one fresh boot with persistent disk content for watchdog and restart tests (tests/emu_hang.py:39)
- `D` — D: test helper that lists the files on the simulated console disk by lower-case path (tests/emu_hang.py:196)
- `check` — check: reports a watchdog persistence assertion and records failed cases (tests/emu_hang.py:23)
- `dispatch_loop` — dispatch_loop: feeds a stalled DISPATCH-level game thread only 1 ms clock interrupts through the emulated gate and reports how long until the watchdog resets (tests/emu_hang.py:136)
- `flag_writes` — flag_writes: counts opens of the persistent watchdog flag during a boot test (tests/emu_hang.py:328)
- `hang_to_disk` — Test helper that runs a console to the 600th frame and then hangs it so the watchdog fires (tests/emu_hang.py:171)
- `hpage` — Test helper that reads the hang page bytes from the simulated console (tests/emu_hang.py:162)
- `hrec` — Test helper that decodes a hang page and checks its magic and checksum (tests/emu_hang.py:163)
- `kx_run` — kx_run: runs an emulated restart path whose real console counterpart never returns (tests/emu_hang.py:414)
- `mark_crash` — mark_crash: runs the real hg_crashed in a booted emulator, as the crash catcher does before its relaunch (tests/emu_hang.py:312)
- `recx` — recx: reads the boot record&#x27;s length and its two boot-stage words from the simulated disk for the hang test (tests/emu_hang.py:550)
- `read` — read: reads a JSON file (tools/hw_bridge.py:131)
- 813 more supporting routines; request `--card tooling --routine NAME` for a contract.
- `dispatch_loop` — dispatch_loop: feeds a stalled DISPATCH-level game thread only 1 ms clock interrupts through the emulated gate and reports how long until the watchdog resets (tests/emu_hang.py:123)
- `flag_writes` — flag_writes: counts opens of the persistent watchdog flag during a boot test (tests/emu_hang.py:242)
- `kx_run` — kx_run: runs an emulated restart path whose real console counterpart never returns (tests/emu_hang.py:328)
- `mark_crash` — mark_crash: runs the real hg_crashed in a booted emulator, as the crash catcher does before its relaunch (tests/emu_hang.py:226)
- `recx` — recx: reads the boot record&#x27;s length and its two boot-stage words from the simulated disk for the hang test (tests/emu_hang.py:472)
- `st` — st: checks whether the current watchdog fixture invoked its reset stub (tests/emu_hang.py:396)
- `Kernel` — Kernel: models physical-page occupancy and top-down contiguous allocation for stock-memory simulation tests (tests/emu_mem64.py:25)
- `boot` — boot: runs the memory-limit boot parser against supplied settings and development image size (tests/emu_mem64.py:85)
- `cfn` — cfn: calls an exported memory-limit routine and returns its emulated integer result (tests/emu_mem64.py:83)
- 830 more supporting routines; request `--card tooling --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: no observed cross-module calls.
Called by: no observed cross-module calls.

## Buffers and lifetime

No indexed buffers.

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- D-arch-77 (#288): the t0d2 bench has no V-sync OFF cell: `wanted_settings` refuses a `_v0` config and writes VSYNC ON (list position 0) for `_v1`; `t0d2_matrix.py` lost `--vsync-ab`. The xbox_agent ini table names the keys `vsyn3_*` (ON / SOFT / ADAPTIVE).
- D-proc-29: use HaloCeHD and its Issues as the repository source of truth; keep owner journals local and README blank until public V2. [no check yet]
- D-proc-31: keep invariants concise, living module documents current and generated maps synchronized; clean and verify the repository before pushing. [no check yet]
More: [All module rules](../../../docs/modules/tooling.md).

## Mechanical flags

- Bridge: 511 lines, 0 branches (threshold 120 lines / 20 branches)
- Sim: 445 lines, 0 branches (threshold 120 lines / 20 branches)
- Runner: 222 lines, 0 branches (threshold 120 lines / 20 branches)
- 5 rules with no check

## Technique

```text
  Current source + module docs / ledgers
  Lexical index + authored flow + measured sizes
  Render offline map + sibling data files
  Freshness / links / evidence checks
```

Facts are conservative static candidates; unknown means unresolved.
