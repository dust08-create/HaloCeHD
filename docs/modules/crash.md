# crash

## Purpose

Preserve useful fault context (`crash_filter`).
Detect failed development boots and stalled frame progress (`hg_boot`, `hg_dpc_entry`).
Capture a focused camera-cluster failure record (`t163_*`).

## Owns

`src/asm/70_crash.asm`, `src/dev/hang.c`, `src/dev/trap163.c`; breadcrumbs and crash context, boot-guard and timer state.
D3D PGRAPH fatal context is recorded at 0x18A630/0x18A760 by the GPU ownership layer (`gown_dpc_hook`, `src/gpu_own.c`).
Camera trap watches cluster [0x2FEDC4], BSP [0x39BE58] and flood fault 0x533DA (`src/dev/trap163.c`).

Files: `src/asm/70_crash.asm`, `src/dev/hang.c`, `src/dev/trap163.c`.

## Does NOT own

GPU owns interpretation and restoration of D3D state; filesystem owns ordinary game-thread writes.
No diagnostic is permission to recover arbitrary hardware faults.

## Entry points and who calls them

`kernel_init` installs `crash_init`; the exception callback is `crash_filter` (`src/asm/10_core_hooks.asm`, `src/asm/70_crash.asm`).
`hg_boot` runs after ini load; Presents advance `hg_tick`; a periodic kernel DPC invokes `hg_dpc_entry`.
`hg_planned` marks intentional development reboots; `hg_stop` cancels the image-owned timer before relaunch (`src/dev/hang.c`).

## Budgets

Release map-linked C symbol bytes: 0 B across 0 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Release hang/trap C bytes: zero (`TELEM`/`PLAYTEST` and `FLIGHTREC` guards). Crash assembly and breadcrumbs remain. Per-frame GPU work: none in the watchdog/exception handlers (`hg_dpc_entry`, `crash_filter`).

## Rules

- D-geaa-10: permit handler-only recovery solely for an exact fault signature with stable, visually unnoticeable console evidence, preserved triple buffering and recovery counters. [no check yet]

## Design

Crash handling records context and breadcrumbs without normal per-frame exception work (`crash_filter`, `bc_add`). Development boot guard distinguishes pending, healthy and planned launches and permits only one fallback hop (`bg_rec`, `BG_PLANNED`, `hg_boot`). Healthy requires time, Presents and a load; a new build tag is a different attempt (`hg_tick`). A cold reset rather than a quick reboot clears inherited kernel expansion on failed fallback (`smc_reset_polled`).
The heartbeat watchdog extends known-long-stall limits; its DPC reads memory and uses the polled reset path, never game/D3D/file calls (`HG_HOLDX`, `hg_dpc_entry`). Crash handlers must not reuse ordinary game-thread helper contracts (`src/game_helpers.h`).
The recovery net described in Rules is not implemented in this source snapshot.

## Open questions

Crash-197 receiver-scissor mechanism and exact-signature recovery acceptance are not documented as resolved in this checkout.
A future matching PGRAPH LIMIT_COLOR/LIMIT_ZETA target-switch record reopens that bug; a different signature needs its own diagnosis.
