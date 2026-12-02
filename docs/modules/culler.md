# culler

## Purpose

Decide which game geometry cannot contribute visible pixels (`occ_cull`, `occ_objects`).
Build a conservative small depth image from opaque geometry (`occ_raster.c`).
Feed visibility information to later draws and edge AA (`occ_publish`, `sem_vis`).

## Owns

The `occ*` visibility files, `gocc.c`, `cv0.c` and the two assembly glue files are listed in the module map.
`OW=256`, `OH=144`, `zbuf` and camera/object globals are declared in `src/occ.c`.
Camera position/forward/up are at 0x2FC6C8/0x2FC6D4/0x2FC6E0; object table is at [0x2FC6AC] (`CAM_POS`, `OBJ_TAB`).
Opaque BSP draw call 0x78654 redirects the stock 0x7A2F0 draw; caster culling owns 0x5A98E (`occ_draw` glue, `shd_pre`, patch table).

Files: `src/asm/45_occ_glue.asm`, `src/asm/52_cbsp.asm`, `src/dev/cv0.c`, `src/dev/gocc.c`, `src/occ.c`, `src/occ_cull.c`, `src/occ_draw.c`, `src/dev/occ_hyb.c`, `src/occ_level.c`, `src/occ_objects.c`, `src/occ_raster.c`, `src/occ_scenery.c`, `src/occ_tests.c`.

## Does NOT own

Shadow receiver scissoring belongs to shadows; AA edge selection belongs to GEAA.
The governor does not own the player's culler enable choice (`GL_OCC` is reserved/inert in `src/gov.c`).

## Entry points and who calls them

`occ_fhook` is called by `gm_wb` before sky work; the assembly wrapper calls C `occ_frame`.
`occ_draw` sees BSP geometry; `occ_objects` checks object bounds; `occ_cull` and `o3_sub` wrap later draws (`src/asm/45_occ_glue.asm`).
The collision BSP recursion enters `cbsp_node` through the 0x88B91 patch (`src/asm/52_cbsp.asm`, patch table).
occ.c includes dev/camo.c (TELEM; #51)

## Budgets

Release map-linked C symbol bytes: 128,731 B across 189 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Depth image: 256 × 144 × 2 = 73,728 B (`OW`, `OH`, `zbuf`). Per-frame GPU work: not documented for the production CPU path; dev paths are not a measured release budget.

## Rules

- Keep uncertain visibility conservative and restore stock indices before their next consumer. [no check yet]

## Design

Depth keys are reciprocal distance: larger is nearer; rasterization biases occluders away and tests use a conservative near bound (`QK`, `occ_raster.c`, `occ_cull.c`).
Alpha-tested geometry cannot safely fill holes as opaque occluders (`occ_draw`). Visibility is per window, so restoration and publishing must follow the window hooks (`occ_restore`, `occ_publish`).
The software path, scenery proxies and later-pass tests are distinct stages (`occ_scenery.c`, `occ_level.c`, `occ_objects.c`). The dev GPU and hybrid paths are experiments, controlled by `gocc_stage` and `hyb_on`; `cv0_on` gates their measurement support (`gocc.c`, `occ_hyb.c`, `cv0.c`).
The per-part bound cache (`part_info`, `occ_objects.c`) takes its radius with one `sse_sqrt` (D-arch-31, #170; always on, no toggle): it replaced a 30-step Newton loop (about 30 `divss` per cache fill). The caller `occ_part` runs inside the xmm save of `45_occ_glue.asm`. The stored radius is `sqrt(r2) * 1.001 + 0.001`; the old loop was within 1 ulp of the root, so the stored radius differs by at most 2 ulp, except a one-vertex part (r2 = 0) where the old loop left a 2^-30 residue. `tests/emu_occsqrt.py` proves it through the real compiled function (`--base` also compares the old build's cache entries and `occ_st` counters).
The per-node bound radius in `occ_part` is `occ_node_r` (`helpers.h`): one `sqrtss` times a 1.0000005 round-up (never below the exact root, so no false cull), `d < 1e-6` gives 0; it replaced a 24-step Newton divide loop per used node (#292, #218 S1; result: docs/measure/292_result.md; host test: tests/host/test_occ_sqrt.py).
Culler work may move between CPU and GPU, but arbitrary visibility suppression is not a governor lever (`GL_OCC`, `gov_occ_path`).

## Open questions

CPU/GPU hybrid promotion criteria and proven GPU-readback lifetime: not documented as accepted production behavior.
Per-scene conservative-cull hardware coverage remains a verification obligation (`tests/emu_res.py`, `tests/emu_hyb.py`).
