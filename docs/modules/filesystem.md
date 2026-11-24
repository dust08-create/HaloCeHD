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

## Design

Safe writes account for folder limits, name collisions, counter wrap and partial failure. Use temporary output and promotion rather than presenting a partial capture as complete (`src/shotfs.c`, `tests/fatx_sim.py`, `tests/emu_fs.py`). The cache root and ini/log writers share recovery behavior (`fx_*`, `fx_ldp`). Cache writes belong at load/pause; failed cache validation triggers a rebuild rather than session-wide disable (`seam_model_cache.c`).

## Open questions

A separately measured worst-case file latency and per-producer memory high-water budget are not documented.
