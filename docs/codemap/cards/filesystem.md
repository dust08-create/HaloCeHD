# filesystem

Make ordinary mod file operations reusable (`fx_*`). Keep cache, ini, screenshot and bug-report writes recoverable (`sf_*`); Handle full disks and FATX directory limits predictably (`shotfs.c`).

State: default-on in release. verification not recorded.
Release cave: <span title="17530 bytes">17.1 KB</span> (includes alignment).

## Routines

- `fx_io` — fx_io: reads or writes the requested bytes and reports success only when the complete transfer finishes (src/fsx.c:183)
- `fz_busy` — fz_busy: checks whether stock Halo is busy loading so mod cache access can wait instead of competing for the drive (src/fsx.c:307)
- `fx_open` — fx_open: opens a requested file or folder with explicit access and creation rules (src/fsx.c:160)
- `fx_close` — fx_close: closes a file handle after a settings, capture or report operation (src/fsx.c:174)
- `fz_rbad` — fz_rbad: deletes a cache file that failed validation and removes its directory entry so it will be rebuilt (src/fsx.c:419)
- `fz_dirp` — fz_dirp: builds the path to the mod’s cache folder or one cache file when a cache operation is requested (src/fsx.c:298)
- `fx_log_write` — fx_log_write: commits a crash or diagnostic report into a rotating four-slot history (src/fsx.c:642)
- `fx_flush` — fx_flush: requests that an open file’s data and metadata reach disk before a report or cache write is committed (src/fsx.c:215)
- `ss_bug_new` — ss_bug_new: creates a new numbered problem-snapshot or crash-report folder (src/shotfs.c:305)
- `ss_shot_begin` — ss_shot_begin: makes room and opens a temporary screenshot file (src/shotfs.c:262)
- `ss_shot_end` — ss_shot_end: finishes a successful screenshot by renaming the temporary file to its final name (src/shotfs.c:282)
- `fz_init` — fz_init: prepares the cache folder on first use and verifies stock reserved cache storage (src/fsx.c:376)
- `fx_ini_save` — fx_ini_save: saves settings in a fixed-sized checked format without truncating the old file first (src/fsx.c:577)
- `fz_note` — fz_note: keeps the in-memory list of the mod&#x27;s Z: cache files in step with a file&#x27;s new size, so the shared budget counts it (a size of 0 forgets the file) (src/fsx.c:428)
- `fz_mok` — fz_mok: opens the mod&#x27;s Z: cache for the loaded map&#x27;s model file: checks Z: is usable, pins the file so it is never evicted and marks it as just used (src/fsx.c:474)
- `fz_mbegin` — fz_mbegin: lets the GEAA model cache grow its file on Z: (shared budget, floor, folders) and counts the reserved size (src/fsx.c:485)
- 61 more supporting routines; request `--card filesystem --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: build (14), crash (1).
Called by: crash (10), dev (10), geaa (37), playtest (3).

## Buffers and lifetime

- `ss_pool`: <span title="7536 bytes">7.36 KB</span>; persistent (lazy)
- `pbuf`: <span title="4096 bytes">4 KB</span>; unknown
- `fx_dbuf`: <span title="2048 bytes">2 KB</span>; static in the cave
- `fx_dm_dir`: <span title="256 bytes">256 B</span>; static in the cave
- `fx_pb`: <span title="96 bytes">96 B</span>; static in the cave
- `ss_p`: <span title="96 bytes">96 B</span>; static in the cave
- `fz_pin`: <span title="44 bytes">44 B</span>; static in the cave
- `fx_ini_path`: <span title="19 bytes">19 B</span>; static in the cave
- `fx_crash_path`: <span title="17 bytes">17 B</span>; static in the cave
- `fx_debug_path`: <span title="17 bytes">17 B</span>; static in the cave
- `fz_dir`: <span title="17 bytes">17 B</span>; static in the cave
- `ss_sk`: <span title="16 bytes">16 B</span>; static in the cave
- `fl`: <span title="12 bytes">12 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- Keep table-cache disk writes at load/pause and rebuild invalid entries; use temporary-file promotion for recoverable outputs. [no check yet]
- D-arch-64: a release build writes to D: only `D:\screenshots` and `D:\halo_hd.ini`. `D:\crash.log`, `D:\debug.log`, `D:\bugs` and the old `D:\aa` cleanup are dev/playtest builds only (`FX_DEV` in `src/fsx.c`: in release `fx_log_write` opens nothing and the two names the asm crash filter passes are empty); crash recovery (the filter, the crumbs) still runs in release. The gate check is #238 slice 4. [no check yet]
More: [All module rules](../../../docs/modules/filesystem.md).

## Mechanical flags

- ss_scan: 64 lines, 23 branches (threshold 120 lines / 20 branches)
- 2 buffers with unknown size
- 4 rules with no check

## Technique

```text
  Producer requests capture / report output
  Scan FATX names + space; select slot
  Write temporary output via fx_open
  Finish / promote or remove failed output
```

Facts are conservative static candidates; unknown means unresolved.
