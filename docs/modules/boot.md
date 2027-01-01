# boot

## Purpose

L0 early-boot, kernel detection, readable fatal-stop, low-level x86 port I/O, and boot-only `H7BOOT` section orchestration. See [backbone.md](backbone.md) (§2.1, §3.1) for the closed L0 layer contract (`#477` Phase B1 ownership split; Phase B1b moved the `rl_boot` call site out of `pf_pmc_boot` into dev-only `telem_boot` in `src/dev/62_telem.asm`).

## Owns

Matches `docs/modules/modules.json`:
- `src/kern.c` — running-kernel detection (`g_oxos` via export 445), stock/Cerbios contiguous-memory limit widening (`kern_boot`), readable bug-check stop (`kern_stop`), and kernel STICKY recovery-block helpers (`kern_rb_find`, `kern_rb_write`).
- `src/kio.h` — header-only x86 port I/O inline helpers (`kio_in8`/`16`/`32`, `kio_out8`/`16`/`32`) used by polled hardware code.
- `src/bootsec.c` — resident `H7BOOT` boot-only section loader/unloader (`ks_first`, `h7_kthunk[142]`, `XeLoadSection` / `XeUnloadSection`).
- `src/dev/boot_sec.c` — boot-only `H7BOOT` section entry (`boot_main`), unloaded before game init.

## Does NOT own

- `fb_pool` (`gpu`) or dev memory accounting (`dv_*`, `dev`).
- Synchronous file, cache, INI, screenshot, or save-import I/O — owned by [filesystem](filesystem.md).
- Post-mortem recovery harness (`src/dev/rl.c`), crash records, or Tier 2 probes — owned by [recovery](recovery.md) (dev/playtest only, `0 B` release).
- Typed projection, render-target, and scissor helpers — owned by [hal](hal.md).

## Entry points and who calls them

- `kernel_init` (`src/asm/10_core_hooks.asm`) calls `kern_boot` before Halo init and `fb_pool_init`.
- `fx_ini_load` (`src/fsx.c`) calls `ks_first` (`src/bootsec.c`) as its first statement to load, run, and unload `H7BOOT`.
- `src/dev/rl.c` (dev only) calls `kern_rb_find` / `kern_rb_write` for the kernel STICKY recovery block carrier.
- `src/dev/swap_hw.c` and `src/kern.c` include `src/kio.h` for polled x86 port access.
- Fatal boot refusals call `kern_stop` (`KeBugCheckEx` ordinal 96; OXOS status lines via export 414).

## Budgets

Release map-linked C symbol bytes: not yet measured separately after the Phase B1 ownership split (`0 B` delta from this docs/ownership move; `src/bootsec.c` keeps only `bs_find`/`ks_first` resident in release and `src/dev/boot_sec.c` unloads before game allocation). Per-frame GPU work: none.

## Rules

- L0 layer invariant ([backbone.md](backbone.md) §2.1): `boot` must never `#include` internal headers, read mutable globals, or call functions owned by higher layers (L1–L4).
- Integer-only cold code: `src/kern.c` and `src/bootsec.c` compile under `#pragma GCC target("no-sse,no-mmx")` and `Os` because they run at boot before `occ_xsave`.
- `H7BOOT` pages must unload via `XeUnloadSection` before Halo allocates memory; in release/playtest, a missing or failing `H7BOOT` section refuses back to the dashboard (`HalReturnToFirmware(2)`).
- No new kernel export assumptions without bounds-checking via `kx_has` (see `src/kern.c` for export 445).

## Design

Phase B1 of `#477` split boot-owned files (`src/kern.c`, `src/kio.h`, `src/bootsec.c`, `src/dev/boot_sec.c`) into L0 `boot` so ownership edges are cleanly broken. Phase B1b moved the `rl_boot()` call site from `pf_pmc_boot` (`src/pf.c`) to dev-only `telem_boot` (`src/dev/62_telem.asm`, called from `kernel_init` before `pf_pmc_boot` and `install_cold_boot_handler`), breaking the `profiling` → `recovery` edge at 0 B release / 0 B playtest; L0 `boot` itself makes no upward call. `#1507` excised `oxos_mm_v2` (Ordinal 453) from the pinned split OXOS kernels (`src/recipe/kernel.tsv`: release `-watchdog 0` shrunk to `222,048 B` / `40` kept pages; dev `-watchdog 1` shrunk to `250,720 B` / `47` kept pages).

`#1413` updates the pinned OXOS kernel (`src/recipe/kernel.tsv`) with upstream `kooscode/oxos` Dec 12–28 bugfixes (`#PF` at `IF=0`/high IRQL -> bug check `0x0A`, stock IRP completion & UAF fix, non-blocking IDE/DVD reset polling, doubled/trailing FATX/exFAT path separators, quick-reboot display-mode reset, HDD-boot DVD security reply, 1–2 TB single-`F:` FATX detection), Slice 2A upstream trims (`e410299`/`ffb6457`/`6b1250b`: cold-boot `.xkb` `InitVideo`/`CountDiskPowerCycle` preserving `#1062` quick-reboot mode reset, shared `core::WaitForObject`/`SignalEvent`/`SleepMilliseconds` helpers, 144-entry `XcShadow[0x90]`, `XK_SERIAL_NO_MARK`, and dead diagnostic removal), static `H720_BESPOKE` resident strips (including `.cci` removal `#1068`), and 4 KB-aligned boot-time conditional page reclaim (`.xkf_dvd`, `.xkf_exfat`, `.xkf_vdvd` via `oxos/kernel/src/memory/xkf_reclaim.h` + `XK_PERSIST` `H720XkfStats`), shrinking the `-watchdog 0` release kernel from `273,472 B` (`55` kept pages) to `234,336 B` (`44` kept pages / `3,360 B` spare on FATX HDD boot) and `-watchdog 1` dev kernel from `289,376 B` to `263,008 B` (`50` kept pages / `1,504 B` spare).

## Open questions

- Separate release symbol-byte attribution for `boot` in `docs/modules/boot.md` once the next `h7 map` snapshot is generated.
