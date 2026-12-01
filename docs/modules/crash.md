# crash

## Purpose

Preserve useful fault context (`crash_filter`).
Detect failed development boots and stalled frame progress (`hg_boot`, `hg_isr`, `hg_sec`).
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
`hg_boot` runs after ini load; Presents advance `hg_tick`; the kernel clock interrupt (IDT 0x30, IRQ0, 1 kHz) enters `hg_isr`, which calls `hg_sec` once per 1000 ms of `KeTickCount` (D-arch-44, #184).
`hg_planned` marks intentional development reboots (before or after the healthy mark: state 2, strikes 0); `hg_stop` puts the kernel's clock handler back in the IDT gate before relaunch (`src/dev/hang.c`).
Boot guard (#150): `h720boot.flg` is 92 B (`struct bg_rec`, `strikes` last; an 88 B record from an older build reads as torn = cleared once). Healthy at 60 s only says the menu came up. After it, only a crash-marked end takes a strike: `telem_relaunch_arm` (the crash catcher's relaunch, `crash_filter`) calls `hg_crashed` at PASSIVE, which writes state 3 (`BG_CRASH`; skipped while a mod file call is in flight or at DISPATCH). An end with no mark (power-off, dashboard exit, the `E X` relaunch, the watchdog reset: its clock ISR cannot write files and its reset ends at the dashboard, so no loop) takes none. A crash-marked end of the same id is strike 1; 2 in a row marks it bad and the next boot launches `good.xbe` (the dashboard when that fails too; `good.xbe` takes strikes too and goes to the dashboard). `hg_tick` forgives the strikes after 300 s up. Deploys: `tools/deploy_safety.py image_range_problem` refuses a build whose sidecar `image_end` exceeds the larger of `hw_checked_image_end` and the `HW_IMAGE_END_FLOOR` (0x465000) unless `image_range_proof` is passed (the PTE job, `--image-range-proof`; `ensure_build` and `set_good` take it too).

## Budgets

Release map-linked C symbol bytes: 0 B across 0 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Release hang/trap C bytes: zero (`TELEM`/`PLAYTEST` and `FLIGHTREC` guards). Crash assembly and breadcrumbs remain. Per-frame GPU work: none in the watchdog/exception handlers (`hg_isr`, `hg_sec`, `crash_filter`). #184: dev bytes -32 (telem), -32 (playtest), -96 (ptagent) against main (the timer / DPC objects and their kernel calls are gone, the ISR is a few dozen bytes); the ISR costs one counter increment and one tick compare per clock interrupt (about 1000 / s), `hg_sec` once a second.

## Rules

- D-geaa-10: permit handler-only recovery solely for an exact fault signature with stable, visually unnoticeable console evidence, preserved triple buffering and recovery counters. [no check yet]

## Design

Crash handling records context and breadcrumbs without normal per-frame exception work (`crash_filter`, `bc_add`). Development boot guard distinguishes pending, healthy and planned launches and permits only one fallback hop (`bg_rec`, `BG_PLANNED`, `hg_boot`). Healthy requires time, Presents and a load; a new build tag is a different attempt (`hg_tick`). A cold reset rather than a quick reboot clears inherited kernel expansion on failed fallback (`smc_reset_polled`).
The heartbeat watchdog also counts before the first Present (#160): `hg_beat == 0` is measured from arm time with `hg_limit * 12` (default 120 s; the held-stall rules do not apply there), so an early-boot stall resets like a later one. Reboot gap (#183, parent #166): `hg_boot` arms the watchdog right after `hang_s` is read, before the flag-file I/O (`hang_s=0` still means no watchdog), so a hung flag open / read / write is caught. `telem_kexec` calls `hg_stop` as its last step, after `sti` and right before `HalReturnToFirmware(2)`, and `bg_launch` does the same around its quick reboot and re-arms if the call returns. The old image's ISR cannot survive the quick reboot, so `hg_stop` writes the kernel's handler back into the gate (only if the gate still is `hg_isr`; the profiler's hook is already out). Coverage ends at that call and stays off until the next image's `hg_boot` re-arms: that reboot gap is not covered (#192, a later slice).
One mechanism (D-arch-44, #184): the watchdog runs from the clock interrupt, not from a timer DPC. A DPC runs only when the CPU drops below DISPATCH_LEVEL, so a CPU stuck at DISPATCH (a DPC that never returns, a spin at IRQL 2 such as `src/dev/telem.c:246-262`, `src/dev/fr.c:60-63`, `src/dev/fr.c:338-341`) starved it; the clock interrupt still fires there, so the ISR resets those too (planted by telem command 18 `HNG2`, hw.py `hang-test dispatch=true`; report `irql=02`). `hg_arm` takes the IDT 0x30 gate only when it is the kernel's present 32-bit interrupt gate (handler in 0x80010000..0x80200000), saves the handler in `hg_kern`, caches `&KeTickCount`; the ISR counts `hg_ints`, compares the tick and jumps to `hg_kern` (no EOI, flags and stack untouched; `cld` before `hg_sec`, since a gate leaves DF as the interrupted code had it). Chain: IDT, then `prof_isr` when the profiler is installed (`prof_check` accepts `hg_isr` as the handler it finds; uninstall puts `hg_isr` back), then `hg_isr`, then the kernel. The hang report from the ISR does not call `tl_fsend` (no-send flag `tl_kbc_nosend`: the interrupt may sit on top of an XNet send at IRQL 2); the persistent page is its copy (no page yet: the record is lost, never sent from the ISR, the reset still happens; the flag is cleared after the call so the bugcheck hook path keeps its own send rules).
Not covered (no software recovery): a spin with interrupts off (`IF=0`: the clock interrupt never arrives), a CPU frozen on a bus / MMIO access to a wedged GPU (no interrupt is taken), and code stuck at or above the clock IRQL (the kernel's clock handler still runs but the interrupt is masked by the IRQL, so `hg_isr` is not entered: not checked on hardware). The heartbeat watchdog extends known-long-stall limits; `hg_sec` reads memory and uses the polled reset path, never game/D3D/file/XNet calls (`HG_HOLDX`, `hg_sec`). Crash handlers must not reuse ordinary game-thread helper contracts (`src/game_helpers.h`).
The recovery net described in Rules is not implemented in this source snapshot.

## Open questions

Crash-197 receiver-scissor mechanism and exact-signature recovery acceptance are not documented as resolved in this checkout.
A future matching PGRAPH LIMIT_COLOR/LIMIT_ZETA target-switch record reopens that bug; a different signature needs its own diagnosis.
