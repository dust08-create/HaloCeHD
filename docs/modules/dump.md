# dump

## Purpose

Find out which RAM survives a restart, and later dump RAM in place before a fatal reset (#609, D-arch-174, D-arch-176, D-arch-177, D-arch-178 on #593).
The first slice is D1 (#611): the RAM survival map probe (P1). The later slices (D2 polled ATA, D3 dumper, D4 next-boot ingest) add their own sections here.

## Owns

`src/dev/rsurv.c` (D1, #611; included by `src/occ.c` after `dev/dv_mem.c`, TELEM builds only): the survival probe, its two D: files and the `rs_*` pokes and globals. `tools/measure/rsurv_job.py` and `tests/host/test_rsurv_611.py` (listed in tooling).

Files: `src/dev/rsurv.c` (owner line: dump, D1 #611).

## Does NOT own

The reset funnel `smc_reset_polled` and the hang watchdog (`crash`: `hg_reset`, `hg_planned`), the quick reboot `telem_kexec` / `tl_launch_prep` (`dev`), the allocators `dv_contig_alloc` (`memory`) and the file layer (`filesystem`: `fx_busy`, `fx_ini_load` carries the one `rs_early` call).

## Entry points and who calls them

`rs_early` (called from `fx_ini_load` right after `hg_ini`, TELEM) and `rs_tick` (called from `dk_tick`, once per Present); both declared in `docs/modules/entries.toml`. The PC drives the probe with the pokes `rs_req`, `rs_seq`, `rs_xbe`, `rs_w_mb`, `rs_w_kb`.

## Budgets

Release bytes: 0 (the file is TELEM-only; the `fx_ini_load` call is under `#ifdef TELEM`). TELEM: about 7 KB of cave (the telem, study and ptagent caves grew by 0x1000, 0x1000 and 0x2000 for it). GPU work per frame: none; CPU: one `rs_tick` test per Present, and a one-off hash pass (about 0.3 s for 128 MB) when the PC pokes `rs_req`.

## Rules

- D-arch-178: the persist path (4) flushes its stage word to `D:\rsurv_tab.bin` before every `MmPersistContiguousMemory` call, so a refusal or hang leaves how far it got. [no check yet]
- A file error stops the probe before any reset (`rs_s.state` 0x22): nothing resets on a half-written table. [no check yet]

## Design

### Why

A dumper that runs in front of the reset (D3) only helps if RAM can be read from the next boot as well, for the hangs it cannot get out of (`cli`, GPU bus stall, once the DSP
can trigger the reset, #604). So the first question is which physical pages keep their contents over each way we can restart: (1) a quick reboot into an xbe, (2) the warm
SMC reset, (3) the 0xCF9 reset, and (4) a quick reboot after the pages were pinned with `MmPersistContiguousMemory` (D-arch-178).

### P1 probe (src/dev/rsurv.c, TELEM builds only)

0 release bytes: the file is compiled in TELEM / study / ptagent builds only (the `fsx.c` call is under `#ifdef TELEM`, the `disk_sim.c` call is in a TELEM-only file).
TELEM cost: about 7 KB of the telem cave (code about 3.5 KB, static buffers 3.3 KB; the buffers are zero bytes inside the cave image). The telem cave has 0x430 bytes left after it (build t611t), so the next telem addition needs the cave grown (D-arch-13).

**Before the reset** (poke `rs_req` = 1, 2, 3 or 4; carried out from `dk_tick` at Present 600 or later, because a boot-time reservation broke video, `telem.c`):
1. 64 KB marker blocks are reserved with `dv_contig_alloc` in seven physical windows (low RAM, about 32 MB, 64 MB, the dev kit's extra RAM above 64 MB, just below and above
   the 96 MB crash record page, the top MB of RAM) and filled with a pattern that is a function of the physical address. A window the kernel cannot give (for example inside mem64's wall)
   is skipped and simply missing from the report.
2. Every 4 KB page of RAM is hashed through the identity map (`0x80000000 + physical`, `MmIsAddressValid` per chunk) into `D:\rsurv_tab.bin`: a 512-byte header (path, seq, page count,
   the image extent from the XBE header, available pages, marker list, hash cycles, stage word) and one u32 per page. Hash 0 = an all-zero page, any other hash has bit 0 set.
3. The path runs: 1 `telem_launch_req` (the existing PC `X` / `launch_net` path: `hg_planned`, `telem_kexec`, `HalReturnToFirmware(2)`); 2 `cli; wbinvd; jmp hg_reset` (= `smc_reset_polled`);
   3 `cli; wbinvd;` then `0xCF9 = 0x0E`. Paths 2 and 3 call `hg_planned` first, so the boot guard takes no strike.
4. Path 4 first calls `MmPersistContiguousMemory(0x80000000 + phys, bytes, TRUE)` (ordinal 178, the call `fx_ldp` makes for one page) over all RAM except the window
   (`rs_w_mb` base in MB, default 64; `rs_w_kb` size in KB, default 16384; poke them to try other sizes), 4 MB per call. **Before each call the stage word (`0x100 | chunk`) is flushed into the table file**,
   so a refusal, a bugcheck or a hang leaves how far it got; `0x200` = all persisted, then the quick reboot as path 1. The call returns nothing, so "accepted" is read from the next boot: it boots, and the survival share.

   If a path cannot start, `rs_s.state` says why (0x20 bad request, 0x21 no RAM size, 0x22 file error with its NTSTATUS in `err`, 0x23 no launch page / no reset address) and nothing is reset.

**On the next boot** (`rs_early`, called from `fx_ini_load` right after `hg_ini`, the earliest point with D: mapped; `rs_tick` repeats it at the first Present if that call is missing) every page is hashed again, compared with the
table, and `D:\rsurv_res.bin` is written: a 512-byte header (counts, image extents before / after, available pages, marker verdicts, hash cycles, the path 4 stage) and 2 bits per page
(0 changed to non-zero, 1 same non-zero, 2 changed to zero, 3 same zero). The table's magic is then cleared, so a later boot never compares again. The peek globals are `rs_s` (struct `rs_stat`: state, err, path, seq, npages, counts, unmapped, when, markers, cycles; 0x10 = done, 0x11 no table, 0x12 bad table, 0x13 read / write error).
A zero page that stays zero proves nothing, which is why state 3 is kept apart from state 1.

**How to read it.** The next boot's own kernel and xbe load have overwritten some pages before the compare runs. So "changed" means "changed by the reset or by the early boot".
Two things tell the two apart: (a) the **marker blocks** are idle pages nobody else writes (their pattern is intact, zeroed, or overwritten), and (b) the report splits the changed pages into
those **inside this image's extent** (base and size of the running XBE, read from its header) and those **outside** it: the outside part is the kernel's and the loader's own use, which a
smaller next image would repeat unchanged, while the inside part is what the image itself covers. Also note that the pages of the dev image's own buffers, the file cache and the heap change
between the hash and the reset (the game thread is the one hashing, so the game is frozen, but DPCs and the file system still run): a handful of pages is noise. Top-of-RAM pages
belong to the GPU (the framebuffer and NV2A instance memory) and may change on their own.

**Small next image.** The probe cannot build a minimal image cheaply. What it gives is the split above (the kernel / loader footprint outside the image extent) plus path 1 with `--xbe NAME`, which launches any D: xbe
(a TELEM build with rsurv.c, for example an older small build, compares and reports; its own extent is in the header). Together they predict a shell xbe: its footprint is the outside part plus its own extent.

**Hash speed.** Scalar Fletcher-style loop (two adds per dword plus an OR; 4 KB in about 4 K cycles of ALU work). It is bound by the memory read (FSB 133 MHz x 64 bit), so MMX / SSE would not move it: rejected without a measurement.
Each pass records its cycle count (rdtsc around the hash only); the report prints MB/s. Estimate on the P3: 300 to 500 MB/s, 0.25 to 0.4 s for 128 MB.

### Running it (the PM, console job, about 25 min for paths 1 to 3, +5 min for path 4)

```
python tools\measure\rsurv_job.py t611t --paths 1,2,3          # then, separately and last:
python tools\measure\rsurv_job.py t611t --paths 4 --win-mb 64 --win-kb 16384
python tools\measure\rsurv_job.py t611t --paths 1 --xbe SMALL.xbe     # a small TELEM build uploaded as D:\SMALL.xbe
python tools\measure\rsurv_job.py --recover                    # after a path 4 hang and the owner's power cycle + console-up: how far the persist loop got
```

It deploys the build, waits for Present 700, pokes the probe, waits for the console to answer again, pulls `D:\rsurv_res.bin` to `telemetry/rsurv/`, prints the report. Local only: the files are
telemetry and never go in the repo (no game bytes).

### Results (the PM fills this in)

| Path | Date / job | Survived (same, non-zero) | Markers intact | Changed outside the image extent | Notes |
|---|---|---|---|---|---|
| 1 quick reboot, same xbe | | | | | |
| 1 quick reboot, small xbe | | | | | |
| 2 SMC reset | | | | | |
| 3 0xCF9 reset | | | | | |
| 4 persist + quick reboot (window MB / KB) | | | | | stage reached, boots? |

Survival ranges (physical, from the report):

| Path | Range | Size | Kept / lost |
|---|---|---|---|
| | | | |

## Open questions

- Does MmPersistContiguousMemory accept ranges that were never allocated as contiguous memory, and does the relaunch still boot (path 4)? Answered by the first path 4 run.
- How much of the old game RAM does a quick reboot into a small image leave intact? Path 1 with the same xbe and with --xbe gives the split; the table above holds the answer.
