# filesystem

## Purpose

Make ordinary mod file operations reusable (`fx_*`).
Keep cache, ini, screenshot and bug-report writes recoverable (`sf_*`).
Handle full disks and FATX directory limits predictably (`shotfs.c`).

## Owns

`src/fsx.c` and `src/shotfs.c`, file-operation busy state, name/folder scans and temporary-file promotion.
Kernel export/import calls are resolved by `kx_export` and file wrappers (`src/fsx.c`); no stock render hook is owned.

Files: `src/fsx.c`, `src/shotfs.c`.

## Does NOT own

Feature cache formats and screenshot rendering belong to their producers.
This is a synchronous game-thread file layer, not a DPC/crash-safe I/O service (`fx_busy`, `src/game_helpers.h`).

## Entry points and who calls them

Assembly ini/log/screenshot paths and C cache/report producers call `fx_*` and `sf_*`.
`occ.c` includes the file layer before `shotfs.c`, hang, telemetry and GEAA so its helpers are available to those users.

## Budgets

Release map-linked C symbol bytes: 17,118 B across 90 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- Keep table-cache disk writes at load/pause and rebuild invalid entries; use temporary-file promotion for recoverable outputs. [no check yet]
- D-arch-64: a release build writes to D: only `D:\screenshots` and `D:\halo_hd.ini`. `D:\crash.log`, `D:\debug.log`, `D:\bugs` and the old `D:\aa` cleanup are dev/playtest builds only (`FX_DEV` in `src/fsx.c`: in release `fx_log_write` opens nothing and the two names the asm crash filter passes are empty); crash recovery (the filter, the crumbs) still runs in release. The gate check is #238 slice 4. [no check yet]
- D-arch-64 / D-arch-63: every mod cache file (the SEAM edge cache `.sm` and the GEAA model cache `.smm`) lives in `Z:\h720\seam\` under ONE budget (`FZ_BUDGET`, 47 MiB = the stock `cache005.map` slot the five-slot patch freed, #244), ONE table and ONE least-recently-used eviction, with a 4 MiB free-space floor (`FZ_FLOOR`) over the growth of a write. The loaded map's `.smm` is pinned (`fz_pin`, set by `fz_mok`): never evicted, no 6 MiB cap of its own; only the budget and the floor bound it. A `.sm` file keeps its own 6 MiB cap (`FZ_SMCAP`). [no check yet]
- D-arch-65: the cache is best effort before the deadline; a refused or failed cache write only costs a rebuild. The mod's Z: files go and Z: stays off when Halo's own slots are missing (never starve Halo). [no check yet]

- #254 (#240 slice 1, D-arch-67 / D-arch-68 / D-arch-69; the file belongs to the dev module because it is called from `telem_net_tick` and uses `tl_readable`, the gate's ownership check refuses it here): `src/dev/disk_sim.c` is the slow-disk simulation's read-only hardware probe, TELEM builds only (0 release bytes), armed by the poke `ds_req = 1`, run once on the game thread by `telem_net_tick`. It changes nothing in the I/O path. It reads DeviceObject, DriverObject and the MajorFunction READ / WRITE pointers of `\Device\Harddisk0\Partition1`, `Partition0` and `\Device\CdRom0` (`ObReferenceObjectByName`, kernel ordinal 247, type `IoDeviceObjectType` = data export 70, then `ObfDereferenceObject` 250), and times 100 one-shot 1 ms KTIMERs (113, 149, 159) with `KeQueryPerformanceCounter` 126 / `KeQueryPerformanceFrequency` 127. Ledger: the exports Halo itself imports have `kimp_*` rows in `re/names.tsv`; 247 and 70 are not imported by the stock image (no VA), so they are cited here only. The SDK text has no kernel (DDK) pages: names and ordinals come from nxdk's `xboxkrnl.exe.def`, and the probe's own result (a valid object, a frequency near the CPU clock) is the hardware check. Results are read back by peeking `ds_r`, `ds_dv`, `ds_drv`, `ds_same`, `ds_tdelta`, `ds_tfreq`, `ds_done` (layout in the file's header comment). [no check yet]

## Design

Safe writes account for folder limits, name collisions, counter wrap and partial failure. Use temporary output and promotion rather than presenting a partial capture as complete (`src/shotfs.c`, `tests/fatx_sim.py`, `tests/emu_fs.py`). The cache root and ini/log writers share recovery behavior (`fx_*`, `fx_ldp`). Cache writes belong at load/pause; failed cache validation triggers a rebuild rather than session-wide disable (`seam_model_cache.c`).

Z: budget (#249): `fz_admit` is the one admission for both kinds of file: the budget first (the other files leave, oldest use first, never the written file or the pinned map's file; refused when only those are left and over the budget), then the floor (the mod's own oldest go back before the volume is declared full; `FZ_FULL` stops retries for the boot). `fz_wbegin` / `fz_wend` (`.sm`, written as `.s~` and renamed) and `fz_mbegin` / `fz_note` (`.smm`, appended in place by GEAA, which reports its committed size) share it and the `fz_tab` table. Tests: `tests/emu_gpu.py` (section 249: budget, floor, eviction order, the pinned map; the SEAM section for `.sm`), `tests/emu_fs.py` (release writes no log).

## Open questions

A separately measured worst-case file latency and per-producer memory high-water budget are not documented.
