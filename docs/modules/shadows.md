# shadows

## Purpose

Reduce shadow blur work when the shadow occupies little of the window (`shd_walk_begin`).
Select the matching caster or blurred texture for receivers (`shd_tex_index`).
Keep receiver scissoring isolated behind typed projection and target helpers (`shd_scis_life`).

## Owns

`src/features/shadows.c`, its header/manifest and `src/stock/thunks_shadows.asm`; one 64 B state object `shd_S`.
Four patch-table sites: 0x5B151 receiver walk, 0x6AB70 blur, 0x6AB78 texture selection, 0x6B04B receiver draw (`src/features/shadows.json`).
Reads shadow volume at EBX−0x34 and camera/window data through `stk_shadow` and `stk_cam`. Stock RT 2/3 globals are 0x2E35BC/0x2E35C4 (`src/gpu_arena.c`, `src/stock/stock.h`).

Files: `src/features/shadows.c`, `src/features/shadows.h`, `src/features/shadows.json`, `src/stock/thunks_shadows.asm`.

## Does NOT own

Caster cull/LOD at 0x5A98E belongs to `shd_pre` in culler assembly.
Lights and sky have their own legacy scissor writers; offscreen allocation belongs to memory. The future batch-atlas implementation is absent from this checkout.

## Entry points and who calls them

`shd_t_walk` brackets stock receiver walk 0x54430 with `shd_walk_begin/end`.
`shd_t_blur` queries `shd_blur_wanted` before stock 0x6A630; `shd_t_texsel` chooses index 2/3.
`shd_t_rdraw` calls `shd_rdraw` and then chains through culler `o3_sub` to stock 0x7A3D0 (`src/stock/thunks_shadows.asm`). The cdecl bridge saves registers, flags and XMM state (`shd_ccall`).

## Budgets

Release map-linked C symbol bytes: 431 B across 6 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Permanent state is exactly 64 B (`_Static_assert` on `shd_state`); map/frame allocation is zero in `src/features/shadows.json`.
Per-frame GPU savings and a release timing target are not documented; the intended outcome is fewer blur calls (`SST_BLUR_SKIP`, `SST_BLUR_KEPT`).

## Rules

- Keep small-shadow blur elimination and conservative receiver scissoring always on in release once proven safe, with no release toggle. [no check yet]
- Handle atlas overflow with generic rounds before demotion or dropping, accounting for extra binds through a maximum-rounds control. [no check yet]
- Use the fewest proven-correct atlas clears and retain per-caster blur-scratch clears until two-caster emulator and console evidence excludes stale silhouettes. [no check yet]

## Design

Current release behavior is blur skipping only: `SHD_RCV_SCIS=0`, `SHD_RCV_SKIP=0`, `SHD_BLUR_MAX_PX=150` (`src/features/shadows.c`). The older manifest’s 100-pixel description is stale; the compiled define is authoritative. The larger padded volume-rectangle side is tested in window pixels, not the 128×128 shadow target. Receivers sample unblurred RT 2 if blur is skipped, otherwise RT 3 (`shd_walk_begin`, `shd_tex_index`).
The module state machine is idle → walk → receiver; each scissor lifetime event is explicit (`enum shd_phase`, `enum shd_life_ev`, `shd_scis_life`). A volume rectangle lives in NDC, converts to framebuffer space and finally to the bound target’s space. The target-tagged rectangle must match the live surface (`rect_rt_t`, `rt_current`, `scis_set`). No receiver scissor is active while caster/blur targets are bound. Stock GPU state is read through accessors rather than copied into shadow-owned flags (`stk_dev_scis`, `rt_current`).
The disabled receiver path intersects volume and clipped receiver geometry; invalid or oversized lists keep the stock draw (`SHD_TMAX`, `proj_tris`, `shd_rdraw`). `SHD_CLIP_CAP=0x7FFFFFFF` is not a measured safe CPU bound. Neither receiver skip nor scissoring should be described as shipping merely because the design contains them.
Intended atlas contract: collect caster work, bind and clear the atlas once per proven-correct round, draw receivers, then reuse memory for another round before demoting/dropping small shadows. Blur scratch may require a per-caster clear; retain it unless a real-clear two-caster emulator test and console image prove that one clear per round leaves no stale silhouette. Bind costs and `max rounds` must be measured. This checkout has no batch implementation.
Acceptance combines hook decisions, stock memory writes, D3D state at phase boundaries, receiver coverage and saved work (`tests/emu_shadows.py`, `tests/cbmc/scis_harness.c`). A projection test must prove that no changed receiver pixel lies outside the scissor, not merely that a smaller rectangle was produced. Console outcome evidence and the owner’s appearance check remain required.

## Open questions

A bounded and measured receiver clipping policy, the crash-197 scissor mechanism and hardware evidence for enabling receiver paths remain open (`SHD_CLIP_CAP`, `shd_scis_life`).
Atlas batching, rounds, minimum-clear proof and default-path acceptance are not implemented here. Formal-verifier trial completion and calibrated console CPU costs are not documented.
