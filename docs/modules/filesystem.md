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

- #254 (#240 slice 1, D-arch-67 / D-arch-68 / D-arch-69; the file belongs to the dev module because it is called from `telem_net_tick` and uses `tl_readable`, the gate's ownership check refuses it here): `src/dev/disk_sim.c` is the slow-disk simulation's read-only hardware probe, TELEM builds only (0 release bytes), armed by the poke `ds_req = 1`, run once on the game thread by `telem_net_tick`. It changes nothing in the I/O path. It reads DeviceObject, DriverObject and the MajorFunction READ / WRITE pointers of `\Device\Harddisk0\Partition1`, `Partition0` and `\Device\CdRom0` (`ObReferenceObjectByName`, kernel ordinal 247, type `IoDeviceObjectType` = data export 70, then `ObfDereferenceObject` 250), and times 100 one-shot 1 ms KTIMERs (113, 149, 159) with `KeQueryPerformanceCounter` 126 / `KeQueryPerformanceFrequency` 127. Ledger: the exports Halo itself imports have `kimp_*` rows in `re/names.tsv`; 247 and 70 are not imported by the stock image (no VA), so they are cited here only. The SDK text has no kernel (DDK) pages: names and ordinals come from nxdk's `xboxkrnl.exe.def`, and the probe's own result is the hardware check. Results are read back by peeking `ds_r`, `ds_dv`, `ds_drv`, `ds_same`, `ds_tdelta`, `ds_tfreq`, `ds_done` (layout in the file's header comment).
  Hardware results (12-02, ptagent build of task/254-disk-probe, jobs 254-probe and 254-probe2, a ptagent build because a telem image of 0x46A000 is outside the checked range): ordinals 247 (status 0 for all three names) and 250 are confirmed. 70 is confirmed only as "the export is the OBJECT_TYPE itself, not a pointer to one" (reading a pointer from it gave 0xC0000024 STATUS_OBJECT_TYPE_MISMATCH; the address 0x80010C9C gave status 0). All three devices are type 3, size 0x78 (CD 0x48). Partition1 = device 0xD0008858, Partition0 = 0xD0008698, both with driver 0x80012550; CdRom0 = device 0xD00084E8, driver 0x800125B0. The Xbox MajorFunction order is CREATE 0, CLOSE 1, READ 2, WRITE 3 (driver +0x0C...), so READ is driver +0x14 and WRITE +0x18 (the first probe build read +0x18 / +0x1C, the second probe's raw dump showed it). HDD driver: CREATE and CLOSE 0x8002C06B, READ and WRITE both 0x8002A516, every other slot the not-supported stub 0x8001CAA5; DriverStartIo 0x8002A7F9. CD driver: READ 0x8002B99D, WRITE the stub 0x8001CAA5, StartIo 0x8002BE9E. So the HDD and the DVD do NOT share a driver (ds_same bit 0 = 0), Partition1 and Partition0 DO (bit 1 = 1) with identical read and write pointers (bits 3, 4 = 1) and different device objects (bit 2 = 0). Partition1's device dword 3 (+0x0C, MountedOrSelfDevice) is the Partition0 device 0xD0008698, and Partition0's is 0xD0008A18 (a third object, the disk, same type): the chain P1 to P0 to the disk is the evidence that a request can pass the same READ handler more than once (a hook of 0x8002A516 sees it for each level; one delay per top-level request, not per call, is needed). Whether it really re-dispatches is for slice 2's counter to show; reading pointers cannot prove it. Timers: `KeQueryPerformanceFrequency` = 3,375,000 Hz (0x337F98, not the CPU clock). 100 one-shot 1 ms timers took 6743 to 6748 ticks = 1.998 to 2.000 ms each (jitter under 2 us), except the first of a run (5962 and 4967 ticks = 1.77 and 1.47 ms): a 1 ms timer fires on the second clock tick, so the usable resolution is 1 ms with a 2 ms minimum wait. [hardware-verified 12-02]
- #258 (#240 slice 2; D-proc-101 owner: slow every HDD request as a stock 5400 rpm IDE drive on UDMA 2 would; D-arch-67 the game runs from an HDD folder, so every game read is an HDD read; D-arch-68 writes are slowed too and share one drive clock, seek latency stays in; D-arch-69 informed typical figures, no measured drive). Dev / TELEM only (`src/dev/disk_sim.c`, `src/dev/disk_model.h`; zero release bytes). The HDD driver's READ and WRITE dispatch pointers (driver dwords 5 and 6, both 0x8002A516, a data-pointer swap) point at `dk_wrap`, which reads the length and the absolute byte offset from the IRP's stack location (IRP+0x5C; +4 Length, +0xC ByteOffset; device extension +8 partition start), asks the pure model `disk_model.h` for the due time (virtual drive: svc = (sequential ? 0 : seek + rotation) + bytes / rate; seek linear 2 ms to 28 ms over 8 GiB, rotation 5.556 ms, 12 MB/s; the real drive's own time is not subtracted), and in stock mode marks the IRP pending, queues it (32 entries, `cli` region as a spin lock on the single CPU) and returns STATUS_PENDING; one system thread forwards each IRP to the original handler when it is due (timer floor 2 ms: a request due sooner is forwarded at once and the early error is not carried). Modes: ini `disk_slow=0|1|2` (off, stock, measure = statistics only, no delay), poke `dk_req` = mode + 1, PC command 19; the statistics are `dk_c` (control), `dk_s` (counters), `dk_dev` / `dk_devn` (calls per device), `dk_log` (the first requests raw). Safety after the 12-01 hard lock (t258dpta, #166 / #261): the thread runs at default priority and is lowered to PASSIVE at its start (`dk_c.irql0` / `irql1` record both), every wait is bounded (100 ms event, armed time + 50 ms timer) and an error return ends the thread and takes the hook out; the hook is installed only 10 s after the first map has loaded (`dk_tick`: Present 600 and `pbc_mapgen` >= 2, never at boot); `dk_watch` (from `hg_sec`, the clock ISR, memory only) restores both pointers when the forwarder's loop counter has not moved for 3 s; a hook left by an earlier image is repaired at resolve time; `dk_stop` (telem_kexec) puts the pointers back, flushes the queue and ends the thread before a quick reboot, `dk_restore` does the pointers in the reset path. `dk_parts` (poke) selects the hardware stages: 1 hook only, 2 thread only, 3 both (stock mode needs 3). A bugcheck during a run now resets the console and leaves a KBC record (#261). Host test: `tests/host/test_disk_model.py` (the product model, golden and random sequences against a second implementation). Not decided here: the per-device double dispatch (the handler has no IoCallDriver, so none is expected; the per-device counters show it), the stock calibration (slice 3).

## Design

Safe writes account for folder limits, name collisions, counter wrap and partial failure. Use temporary output and promotion rather than presenting a partial capture as complete (`src/shotfs.c`, `tests/fatx_sim.py`, `tests/emu_fs.py`). The cache root and ini/log writers share recovery behavior (`fx_*`, `fx_ldp`). Cache writes belong at load/pause; failed cache validation triggers a rebuild rather than session-wide disable (`seam_model_cache.c`).

Z: budget (#249): `fz_admit` is the one admission for both kinds of file: the budget first (the other files leave, oldest use first, never the written file or the pinned map's file; refused when only those are left and over the budget), then the floor (the mod's own oldest go back before the volume is declared full; `FZ_FULL` stops retries for the boot). `fz_wbegin` / `fz_wend` (`.sm`, written as `.s~` and renamed) and `fz_mbegin` / `fz_note` (`.smm`, appended in place by GEAA, which reports its committed size) share it and the `fz_tab` table. Tests: `tests/emu_gpu.py` (section 249: budget, floor, eviction order, the pinned map; the SEAM section for `.sm`), `tests/emu_fs.py` (release writes no log).

## Open questions

A separately measured worst-case file latency and per-producer memory high-water budget are not documented.
