# tooling

Build images and inspect source, tests, captures and retail knowledge (`tools/README.md`). Provide deterministic code maps and cited context (`codemap.build_index`, `pack.build_pack`); Keep host checks and reference checks runnable without a console (`gate/crates/checks/src/refcheck.rs`).

State: host-only. verification not recorded.
Release cave: <span title="0 bytes">0 B</span> (includes alignment).

## Routines

- `act` — act: reads whether the emulated render-target arena became active (tests/emu_arena.py:98)
- `apply` — apply: runs a resolution computation and application in the emulator, returning its selected render resolution (tests/emu_arena.py:102)
- `arena_checks` — arena_checks: verifies arena allocation, lifetime overlap, resource headers and byte accounting for one frame mode (tests/emu_arena.py:136)
- `check` — check: prints an arena-test assertion and records its name when it fails (tests/emu_arena.py:26)
- `d3dlog` — d3dlog: selects graphics calls from the arena test log while excluding heap bookkeeping (tests/emu_arena.py:106)
- `h_alloc` — h_alloc: supplies zeroed emulated heap memory for arena-test graphics headers (tests/emu_arena.py:63)
- `hdr` — hdr: reads an emulated graphics resource header for arena layout assertions (tests/emu_arena.py:80)
- `k_alloc` — k_alloc: emulates aligned physical allocation for the render-target arena tests (tests/emu_arena.py:40)
- `k_free` — k_free: emulates physical freeing and records invalid frees during arena tests (tests/emu_arena.py:52)
- `kbytes` — kbytes: counts the physical bytes still live in the arena test (tests/emu_arena.py:72)
- `knob` — knob: selects whether the arena path is enabled for the next test operation (tests/emu_arena.py:97)
- `mkhdr` — mkhdr: encodes and writes a test value into emulated console memory while a host fixture is prepared (tests/emu_arena.py:205)
- `pitch` — pitch: decodes a tested graphics resource&#x27;s row pitch from its header (tests/emu_arena.py:127)
- `place` — place: calls the arena slot-placement routine with a proposed offset, size and lifetime (tests/emu_arena.py:192)
- `put` — put: writes an arena-test control value into the emulated image (tests/emu_arena.py:96)
- `rt_globals_arena` — rt_globals_arena: checks that all render-target globals point to the expected arena headers (tests/emu_arena.py:296)
- `run_wb` — run_wb: runs the emulated render-stage wrapper up to its common path and reads the result flag (tests/emu_arena.py:218)
- `slots` — slots: reads the arena&#x27;s slot offsets, sizes and live-phase masks (tests/emu_arena.py:125)
- 1395 more supporting routines; request `--card tooling --routine NAME` for a contract.
- 1398 more supporting routines; request `--card tooling --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| none in patch table | — | — |

## Neighbours

Calls: no observed cross-module calls.
Called by: no observed cross-module calls.

## Buffers and lifetime

No indexed buffers.

## Knobs (source defaults)

No explicit knobs derived.

## Rules and check status

- D-proc-29: use HaloCeHD and its Issues as the repository source of truth; keep owner journals local and README blank until public V2. [no check yet]
- D-proc-31: keep invariants concise, living module documents current and generated maps synchronized; clean and verify the repository before pushing. [no check yet]
- D-proc-36 / D-proc-37: the code map is a bespoke tool (call graph, frame flow, memory, shape page); agents get the same data as text cards; paths into stock code are facts (addresses, names, preserved registers), never decompiled code. Keep engineering overviews at most 320 characters and distinct from contracts; preserve complete description coverage and fresh offline artifacts. [check: gate codemap]
More: [All module rules](../../../docs/modules/tooling.md).

## Mechanical flags

- Console: 797 lines, 0 branches (threshold 120 lines / 20 branches)
- Hw2: 768 lines, 0 branches (threshold 120 lines / 20 branches)
- Bridge: 474 lines, 0 branches (threshold 120 lines / 20 branches)
- 4 rules with no check

## Technique

```text
  Current source + module docs / ledgers
  Lexical index + authored flow + measured sizes
  Render offline map + sibling data files
  Freshness / links / evidence checks
```

Facts are conservative static candidates; unknown means unresolved.
