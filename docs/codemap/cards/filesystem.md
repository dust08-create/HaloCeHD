# filesystem

Make ordinary mod file operations reusable (`fx_*`). Keep cache, ini, screenshot and bug-report writes recoverable (`sf_*`); Handle full disks and FATX directory limits predictably (`shotfs.c`).

State: default-on in release. verification not recorded.
Release cave: <span title="17804 bytes">17.4 KB</span> (includes alignment).

## Routines

- `fx_open` — fx_open: opens a requested file or folder with explicit access and creation rules (src/fsx.c:145)
- `fx_io` — fx_io: reads or writes the requested bytes and reports success only when the complete transfer finishes (src/fsx.c:168)
- `fx_close` — fx_close: closes a file handle after a settings, capture or report operation (src/fsx.c:159)
- `fz_busy` — fz_busy: checks whether stock Halo is busy loading so mod cache access can wait instead of competing for the drive (src/fsx.c:291)
- `fx_log_write` — fx_log_write: commits a crash or diagnostic report into a rotating four-slot history (src/fsx.c:570)
- `fx_rm` — fx_rm: deletes a file or empty folder when storage cleanup is requested (src/fsx.c:214)
- `fz_rbad` — fz_rbad: deletes a cache file that failed validation and removes its directory entry so it will be rebuilt (src/fsx.c:397)
- `fx_flush` — fx_flush: requests that an open file’s data and metadata reach disk before a report or cache write is committed (src/fsx.c:200)
- `ss_bug_new` — ss_bug_new: creates a new numbered problem-snapshot or crash-report folder (src/shotfs.c:300)
- `ss_shot_begin` — ss_shot_begin: makes room and opens a temporary screenshot file (src/shotfs.c:257)
- `fz_init` — fz_init: prepares the cache folder on first use and verifies stock reserved cache storage (src/fsx.c:356)
- `ss_shot_end` — ss_shot_end: finishes a successful screenshot by renaming the temporary file to its final name (src/shotfs.c:277)
- `fx_ini_save` — fx_ini_save: saves settings in a fixed-sized checked format without truncating the old file first (src/fsx.c:514)
- `fx_each` — fx_each: visits real entries in a folder with a bounded scan and lets a caller stop early (src/fsx.c:253)
- `fx_avail` — fx_avail: queries free space on the drive containing an open file before storage helpers create more data (src/fsx.c:223)
- `fx_ieq` — fx_ieq: compares file names without treating letter case as significant (src/fsx.c:76)
- `fx_crc` — fx_crc: calculates a checksum so saved settings, caches or logs can be checked for incomplete or damaged data (src/fsx.c:70)
- `fx_hex` — fx_hex: writes a number in hexadecimal when building a settings checksum or diagnostic report (src/fsx.c:69)
- 54 more supporting routines; request `--card filesystem --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: build (14), crash (1).
Called by: crash (10), dev (10), geaa (39), playtest (3).

## Buffers and lifetime

- `ss_pool`: <span title="7536 bytes">7.36 KB</span>; persistent (lazy)
- `pbuf`: <span title="4096 bytes">4 KB</span>; unknown
- `fx_dbuf`: <span title="2048 bytes">2 KB</span>; static in the cave
- `fx_dm_dir`: <span title="256 bytes">256 B</span>; static in the cave
- `fx_pb`: <span title="96 bytes">96 B</span>; static in the cave
- `ss_p`: <span title="96 bytes">96 B</span>; static in the cave
- `hm`: <span title="26 bytes">26 B</span>; static in the cave
- `fx_ini_path`: <span title="19 bytes">19 B</span>; static in the cave
- `fz_dir`: <span title="17 bytes">17 B</span>; static in the cave
- `ss_sk`: <span title="16 bytes">16 B</span>; static in the cave
- `fl`: <span title="12 bytes">12 B</span>; static in the cave
- `fz_home`: <span title="12 bytes">12 B</span>; static in the cave
- `fz_root`: <span title="8 bytes">8 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- Keep table-cache disk writes at load/pause and rebuild invalid entries; use temporary-file promotion for recoverable outputs. [no check yet]

## Mechanical flags

- ss_scan: 64 lines, 23 branches (threshold 120 lines / 20 branches)
- 2 buffers with unknown size
- 1 rules with no check

## Technique

```text
  Producer requests capture / report output
  Scan FATX names + space; select slot
  Write temporary output via fx_open
  Finish / promote or remove failed output
```

Facts are conservative static candidates; unknown means unresolved.
