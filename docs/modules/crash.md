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
`hg_planned` marks intentional development reboots (before or after the healthy mark: state 2, strikes 0); `hg_stop` cancels the image-owned timer before relaunch (`src/dev/hang.c`).
Boot guard (#150): `h720boot.flg` is 92 B (`struct bg_rec`, `strikes` last; an 88 B record from an older build reads as torn = cleared once). Healthy at 60 s only says the menu came up. After it, only a crash-marked end takes a strike: `telem_relaunch_arm` (the crash catcher's relaunch, `crash_filter`) calls `hg_crashed` at PASSIVE, which writes state 3 (`BG_CRASH`; skipped while a mod file call is in flight or at DISPATCH). An end with no mark (power-off, dashboard exit, the `E X` relaunch, the watchdog reset: its DPC cannot write files and its reset ends at the dashboard, so no loop) takes none. A crash-marked end of the same id is strike 1; 2 in a row marks it bad and the next boot launches `good.xbe` (the dashboard when that fails too; `good.xbe` takes strikes too and goes to the dashboard). `hg_tick` forgives the strikes after 300 s up. Deploys: `tools/deploy_safety.py image_range_problem` refuses a build whose sidecar `image_end` exceeds the larger of `hw_checked_image_end` and the `HW_IMAGE_END_FLOOR` (0x465000) unless `image_range_proof` is passed (the PTE job, `--image-range-proof`; `ensure_build` and `set_good` take it too).

## Budgets

Release map-linked C symbol bytes: 0 B across 0 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Release hang/trap C bytes: zero (`TELEM`/`PLAYTEST` and `FLIGHTREC` guards). Crash assembly and breadcrumbs remain. Per-frame GPU work: none in the watchdog/exception handlers (`hg_dpc_entry`, `crash_filter`).

## Rules

- D-geaa-10: permit handler-only recovery solely for an exact fault signature with stable, visually unnoticeable console evidence, preserved triple buffering and recovery counters. [no check yet]

## Design

Crash handling records context and breadcrumbs without normal per-frame exception work (`crash_filter`, `bc_add`). Development boot guard distinguishes pending, healthy and planned launches and permits only one fallback hop (`bg_rec`, `BG_PLANNED`, `hg_boot`). Healthy requires time, Presents and a load; a new build tag is a different attempt (`hg_tick`). A cold reset rather than a quick reboot clears inherited kernel expansion on failed fallback (`smc_reset_polled`).
The heartbeat watchdog also counts before the first Present (#160): `hg_beat == 0` is measured from arm time with `hg_limit * 12` (default 120 s; the held-stall rules do not apply there), so an early-boot stall resets like a later one. Reboot gap (#183, parent #166): `hg_boot` arms the timer right after `hang_s` is read, before the flag-file I/O (`hang_s=0` still means no timer), so a hung flag open / read / write is caught. `telem_kexec` calls `hg_stop` as its last step, after `sti` and right before `HalReturnToFirmware(2)` (`KeCancelTimer` / `KeRemoveQueueDpc` need interrupts on), and `bg_launch` does the same around its quick reboot and re-arms if the call returns. The old image's timer cannot survive the quick reboot, so the gap is covered up to that call; only the kernel's own reload after it is uncoverable from our image. Known gaps (no software recovery): an `IF=0` hang (the timer interrupt never runs, so no DPC) and a bus stall; nothing in our image can reset those. Sites at IRQL 2 that are not provably bounded: `src/dev/telem.c:246-262`, `src/dev/fr.c:60-63`, `src/dev/fr.c:338-341`; the watchdog DPC runs at the same level and cannot preempt a spin there, so a hang inside one is not caught. The heartbeat watchdog extends known-long-stall limits; its DPC reads memory and uses the polled reset path, never game/D3D/file calls (`HG_HOLDX`, `hg_dpc_entry`). Crash handlers must not reuse ordinary game-thread helper contracts (`src/game_helpers.h`).
The recovery net described in Rules is not implemented in this source snapshot.

## Open questions

Crash-197 receiver-scissor mechanism and exact-signature recovery acceptance are not documented as resolved in this checkout.
A future matching PGRAPH LIMIT_COLOR/LIMIT_ZETA target-switch record reopens that bug; a different signature needs its own diagnosis.
