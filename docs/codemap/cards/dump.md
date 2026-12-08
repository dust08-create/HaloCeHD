# dump

Find out which RAM survives a restart, and later dump RAM in place before a fatal reset (#609, D-arch-174, D-arch-176, D-arch-177, D-arch-178 on #593). The first slice is D1 (#611): the RAM survival map probe (P1). The later slices (D2 polled ATA, D3 dumper, D4 next-boot ingest) add their own sections here.

State: dev-only. verification not recorded.
Release cave: <span title="0 bytes">0 B</span> (includes alignment).

## Routines

- `rs_early` — rs_early: as soon as the disk is usable on boot, compares RAM with what the previous run saved (src/dev/rsurv.c:238)
- `rs_tick` — rs_tick: once per frame, starts the survival probe when the PC asked for it, and does the next-boot compare if the early one did not run (src/dev/rsurv.c:244)
- `rs_compare` — rs_compare: on the next boot, hashes every RAM page again, compares with the saved table and writes the survival result file (src/dev/rsurv.c:183)
- `rs_compare_b` — rs_compare_b: runs the next-boot compare with the file-busy flag raised, and skips it on a kernel without the file calls (src/dev/rsurv.c:232)
- `rs_fail` — rs_fail: records why the probe stopped, closes the file (src/dev/rsurv.c:103)
- `rs_fill_markers` — rs_fill_markers: reserves small blocks of memory at fixed places and fills them with a pattern tied to their address, so the next boot can tell what the restart did to idle memory (src/dev/rsurv.c:76)
- `rs_go` — rs_go: before the reset, saves a hash of every RAM page to a file, then restarts the console the way the PC asked (src/dev/rsurv.c:106)
- `rs_hash_chunk` — rs_hash_chunk: hashes a run of RAM pages through the kernel&#x27;s direct mapping and counts the time (src/dev/rsurv.c:53)
- `rs_hash_page` — rs_hash_page: boils one <span title="4096 bytes">4 KB</span> page down to a 32-bit fingerprint (0 for an all-zero page) (src/dev/rsurv.c:42)
- `rs_img` — rs_img: reads this program&#x27;s load address and size from its own header (src/dev/rsurv.c:70)
- `rs_markers_check` — rs_markers_check: after the restart, checks each marker block against its pattern and counts intact, zeroed and overwritten pages (src/dev/rsurv.c:166)
- `rs_pat` — rs_pat: the pattern word a marker page holds at a physical address (src/dev/rsurv.c:40)
- `rs_rd` — rs_rd: reads an exact number of bytes from the open survival file (src/dev/rsurv.c:97)
- `rs_rdtsc` — rs_rdtsc: reads the processor&#x27;s cycle counter so the hash speed can be reported (src/dev/rsurv.c:52)
- `rs_total_pages` — rs_total_pages: asks the kernel how many memory pages the console has and how many are free (src/dev/rsurv.c:61)
- 1 more supporting routines; request `--card dump --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: build (10), crash (3), dev (4), memory (2).
Called by: dev (1), filesystem (1).

## Buffers and lifetime

- `va`: <span title="65536 bytes">64 KB</span>; unknown
- `rs_buf`: <span title="1024 bytes">1 KB</span>; static in the cave
- `rs_now`: <span title="1024 bytes">1 KB</span>; static in the cave
- `rs_hdr`: <span title="512 bytes">512 B</span>; static in the cave
- `rs_rhdr`: <span title="512 bytes">512 B</span>; static in the cave
- `rs_bmc`: <span title="64 bytes">64 B</span>; static in the cave
- `rs_win`: <span title="56 bytes">56 B</span>; static in the cave
- `rs_mkn`: <span title="28 bytes">28 B</span>; static in the cave
- `rs_mkphys`: <span title="28 bytes">28 B</span>; static in the cave
- `rs_xbe`: <span title="24 bytes">24 B</span>; static in the cave
- `off7`: <span title="8 bytes">8 B</span>; static in the cave
- `rs_off0`: <span title="8 bytes">8 B</span>; static in the cave

## Knobs (source defaults)

- `rs_req=0 (C zero initialization)` (src/dev/rsurv.c:27)
- `rs_seq=0 (C zero initialization)` (src/dev/rsurv.c:27)

## Rules and check status

- D-arch-178: the persist path (4) flushes its stage word to `D:\rsurv_tab.bin` before every `MmPersistContiguousMemory` call, so a refusal or hang leaves how far it got. [no check yet]
- A file error stops the probe before any reset (`rs_s.state` 0x22): nothing resets on a half-written table. [no check yet]

## Mechanical flags

- rs_go: 58 lines, 25 branches (threshold 120 lines / 20 branches)
- 2 rules with no check

## Technique

```text
  Reserve marker blocks
  Hash every page, save table, reset
  Next boot: hash again, compare with the table
  Check marker blocks
```

Facts are conservative static candidates; unknown means unresolved.
