# tooling

Build images and inspect source, tests, captures and retail knowledge (`tools/README.md`). Provide deterministic code maps and cited context (`codemap.build_index`, `pack.build_pack`); Keep host checks and reference checks runnable without a console (`refcheck.check`).

State: host-only. verification not recorded.
Release cave: <span title="0 bytes">0 B</span> (includes alignment).

## Routines

- `asm_enclosing` — asm_enclosing: {position: nearest preceding non-local asm label, &#x27;&lt;top&gt;&#x27; before any} for each position (tests/check_alloc.py:107)
- `c_enclosing` — c_enclosing: {position: enclosing C function, &#x27;&lt;top&gt;&#x27; at file scope} for each position (tests/check_alloc.py:79)
- `c_func_name` — c_func_name: the function a file-scope &#x27;{&#x27; opens: the first `name(` in the header text that is not a keyword or type (tests/check_alloc.py:71)
- `hits` — hits: [(offset, kind, token)]: names, numeric slot values (normalised), kernel ordinals (tests/check_alloc.py:120)
- `judge` — judge: (new offenders, allowlisted count, stale allowlist keys) (tests/check_alloc.py:185)
- `load_allow` — load_allow: (dict &#x27;file:function&#x27; -&gt; reason, [(line_no, text)] of lines without a reason) (tests/check_alloc.py:171)
- `main` — main: scans the tree for direct contiguous allocations outside the memory module and fails on any not in the baseline (tests/check_alloc.py:196)
- `memory_files` — memory_files: the files of the &#x27;memory&#x27; module (docs/design/live/modules.json), as repo-relative paths (tests/check_alloc.py:161)
- `numval` — numval: the int of a NASM / C numeric spelling (tests/check_alloc.py:40)
- `rel_of` — rel_of: converts a scanned path into the repository-relative form used in the baseline (tests/check_alloc.py:143)
- `scan` — scan: every site under src/ as dicts {path, line, func, kind, token} (tests/check_alloc.py:147)
- `sites_in` — sites_in: [(line, function, kind, token)] for one file&#x27;s source text (tests/check_alloc.py:135)
- `strip` — strip: text with comments and string / char literals blanked to spaces (newlines kept, so offsets map to lines) (tests/check_alloc.py:47)
- `_Finder` — _Finder: walks a test&#x27;s syntax tree to find emulator hook registrations and their address ranges (tests/check_hotpath.py:90)
- `_const` — _const: an int literal (with + - * &lt;&lt; | &amp; and unary -) or None (tests/check_hotpath.py:43)
- `_hook_names` — _hook_names: the names in a hook-type expression: UC_HOOK_CODE, e[&#x27;UC_HOOK_CODE&#x27;], uc.UC_HOOK_CODE, a | b (tests/check_hotpath.py:27)
- 1405 more supporting routines; request `--card tooling --routine NAME` for a contract.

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
- D-proc-36 / D-proc-37: the code map is a bespoke tool (call graph, frame flow, memory, shape page); agents get the same data as text cards; paths into stock code are facts (addresses, names, preserved registers), never decompiled code. Keep engineering overviews at most 320 characters and distinct from contracts; preserve complete description coverage and fresh offline artifacts. [check: tools/ctx/codemap.py --check]
More: [All module rules](../../../docs/modules/tooling.md).

## Mechanical flags

- Hw2: 665 lines, 0 branches (threshold 120 lines / 20 branches)
- Console: 491 lines, 0 branches (threshold 120 lines / 20 branches)
- Sim: 374 lines, 0 branches (threshold 120 lines / 20 branches)
- 2 rules with no check

## Technique

```text
  Current source + module docs / ledgers
  Lexical index + authored flow + measured sizes
  Render offline map + sibling data files
  Freshness / links / evidence checks
```

Facts are conservative static candidates; unknown means unresolved.
