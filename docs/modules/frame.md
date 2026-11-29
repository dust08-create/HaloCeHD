# frame

## Purpose

Interpolate rendering between simulation ticks (`ip_begin` / `ip_end`).
Avoid unnecessary object/node work while preserving state (`nmx_pre`, `obi_pre`).
Attribute frame cost and maintain present pacing (`fa_frame`, `present_hook`).

## Owns

`src/interp.c`, `src/tick.c`, `src/fa.c`, `src/asm/31_present_pacing.asm`; interpolation/tag rows and attribution counters (`ip_tag`, `ip_nodes`, `fa_*`).
Tick hook 0xFAB11 calls stock 0x109760 through `ip_tick_wrap`; render hook 0xBD977 wraps 0xBCB30 (`src/asm/11_patch_table.asm`).
Node matrix call 0x8FC07 wraps 0x8DDF0; AI update 0x109793 and object update 0x1097E9 use attribution stubs (patch table).

Files: `src/asm/31_present_pacing.asm`, `src/fa.c`, `src/interp.c`, `src/tick.c`.

## Does NOT own

The flight recorder is dev observability; crash/hang monitoring is crash.
Frame attribution reports cost rather than deciding all governor quality policy.

## Entry points and who calls them

`ip_tick_wrap` snapshots simulation data before stock tick; `ip_render_wrap` applies/reverts render interpolation.
`nmx_pre/post`, `att_pre/post`, `aip_pre/post` and `obi_pre/post` wrap stock object/AI work.
`present_hook` maintains presentation flow; `fa_s_*` stubs bracket stock calls and publish attribution (`src/fa.c`).
present_hook calls cm_frame (TELEM, dev; #51)

## Budgets

Release map-linked C symbol bytes: 17,525 B across 167 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Per-frame GPU work: not documented.

## Rules

- Preserve triple-buffer benefits through crash fixes in adaptive and soft Present modes, including changes to stock functions when required. [no check yet]
- Restore interpolated transforms before simulation resumes. [check: tests/emu_interp.py]

## Design

Rendering must not leak interpolated transforms into the simulation; snapshot/apply/restore has explicit call boundaries (`src/interp.c`, `tests/emu_interp.py`). Tick detail and scenery node-matrix skips depend on object type, movement and visibility checks (`src/tick.c`, `tests/emu_nmx.py`). Attribution separates waits and dev overhead from useful CPU work so the governor can compare costs (`fa_frame`, `fa_window`).
The required scheduler remains separate from governor and must not use stale frame data as an AA fallback. Pacing must preserve triple buffering across soft/adaptive modes (`present_hook`).

## Open questions

Clock-scaled, multi-scene hardware validation of every skip class and interpolation edge case is not documented here.
Scheduling deadlines beyond the existing path controllers remain design work.
