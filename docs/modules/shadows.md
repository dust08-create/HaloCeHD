# shadows

## Purpose

Reduce shadow blur work when the shadow occupies little of the window (`shd_walk_begin`).
Select the matching caster or blurred texture for receivers (`shd_tex_index`).
Keep receiver scissoring isolated behind typed projection and target helpers (`shd_scis_life`).
Draw every shadow of a window into one bound atlas grant, in rounds, instead of one target switch per shadow (`shb_frame_walk`, knob `shb_on`, default 0).

## Owns

`src/features/shadows.c`, its header/manifest, `src/stock/thunks_shadows.asm` and the batch adapter `src/shd_batch.c`; one 64 B state object `shd_S`.
Four patch-table sites for the module: 0x5B151 receiver walk, 0x6AB70 blur, 0x6AB78 texture selection, 0x6B04B receiver draw (`src/features/shadows.json`).
Five batch sites: 0x5D512 walk call, 0x6AAD2 caster RT 2 bind, 0x6A886 blur RT 3 bind, 0x5B60C caster draw, 0x5B72C one walk object, plus the culler chain shd_pre -> `shb_t_setup` -> 0x6A910.
Reads shadow volume at EBX−0x34 through `stk_shadow`, and the camera view and window bounds from the window context `fc_w` (`src/hal/fctx.h`, read-only; filled once per window by `fc_window` in `src/fctx.c`, see docs/modules/frame.md). Stock RT 2/3 globals are 0x2E35BC/0x2E35C4 (`src/gpu_arena.c`, `src/stock/stock.h`).

Files: `src/features/shadows.c`, `src/features/shadows.h`, `src/features/shadows.json`, `src/stock/thunks_shadows.asm`, `src/shd_batch.c`.

## Does NOT own

Caster cull/LOD at 0x5A98E belongs to `shd_pre` in culler assembly; the batch consumes its verdict once, in the probe walk.
Lights and sky have their own legacy scissor writers; offscreen allocation belongs to memory (MEM v0 `mm_batch_get` / `mm_put`).
`src/shd_batch.c` is included by `src/occ.c` (old C unit) because MEM is not yet a `hal/` module; it moves next to `src/features/shadows.c` with the first memory move slice.

## Entry points and who calls them

`shd_t_walk` brackets stock receiver walk 0x54430 with `shd_walk_begin/end`.
`shd_t_blur` queries `shd_blur_wanted` before stock 0x6A630; `shd_t_texsel` chooses index 2/3.
`shd_t_rdraw` calls `shd_rdraw` and then chains through culler `o3_sub` to stock 0x7A3D0 (`src/stock/thunks_shadows.asm`). The cdecl bridge saves registers, flags and XMM state (`shd_ccall`).
`shb_t_walk` replaces the walk call at 0x5D512 with `shb_frame_walk` while `shb_on` is 1 and the arena is active; otherwise one compare and the stock call. Owner-test builds switch STOCK / BATCH 16-BIT with BACK + D-pad right / left (`shb_tick`, label at boot).

## Budgets

Release map-linked C symbol bytes: 431 B across 6 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

Permanent state is exactly 64 B (`_Static_assert` on `shd_state`); map/frame allocation is zero in `src/features/shadows.json`.
Batch: about 7 KB BSS in the image (two header sets 3.9 KB, probe records 2.5 KB, sort index 0.5 KB); 0 new arena bytes (the atlas is the quarter's bytes when the quarter is dead at SHD, else what MEM leaves).
GPU work per window with shadows: 2 target binds per round (atlas in, window back) instead of about 2N + N RT 3 binds, one colour clear per bound round, one full-image CopyRects to blur scratch per blurred map. CPU: the probe's gates + setup once per shadow object, then 2 setups per kept shadow.
Per-frame GPU savings and a release timing target are not documented; the intended outcome is fewer blur calls (`SST_BLUR_SKIP`, `SST_BLUR_KEPT`) and fewer target switches.

## Rules

- D-arch-8: small-shadow blur elimination and conservative receiver scissoring are always on in release once proven safe, with no release toggle. [no check yet]
- D-arch-14: replace the entire stock shadow function (caster + blur + receiver; receivers sample the atlas, no per-shadow copy); LIN_L8 goes in as a format option and is tested on hardware. [no check yet]
- D-geaa-13: atlas overflow is handled by rounds (tiling) before 64x64 demotion or dropping; extra binds are accounted through a maximum-rounds control (`shb_rmax` 4, `shb_rmax_m` 3 on a mirror frame). [no check yet]
- D-geaa-15 / D-geaa-15a: the fewest provably correct clears win: one clear per bound round over the planned map blocks, no per-slot clears; blur scratch is fully overwritten by a copy before each blur, proven by the two-caster ghost test through the real Clear. [check: tests/emu_shb.py]
- D-geaa-14: no crash-197 soak for the shadow batch; 197 counts as fixed by the batch once it is the default; a later crash with the same record reopens 197, otherwise it is a new bug. [no check yet]

## Design

Current release behavior is blur skipping only: `SHD_RCV_SCIS=0`, `SHD_RCV_SKIP=0`, `SHD_BLUR_MAX_PX=150` (`src/features/shadows.c`). The older manifest’s 100-pixel description is stale; the compiled define is authoritative. The larger padded volume-rectangle side is tested in window pixels, not the 128×128 shadow target. Receivers sample unblurred RT 2 if blur is skipped, otherwise RT 3 (`shd_walk_begin`, `shd_tex_index`).
The module state machine is idle → walk → receiver; each scissor lifetime event is explicit (`enum shd_phase`, `enum shd_life_ev`, `shd_scis_life`). A volume rectangle lives in NDC, converts to framebuffer space and finally to the bound target’s space. The target-tagged rectangle must match the live surface (`rect_rt_t`, `rt_current`, `scis_set`). No receiver scissor is active while caster/blur targets are bound. Stock GPU state is read through accessors rather than copied into shadow-owned flags (`stk_dev_scis`, `rt_current`).
The disabled receiver path intersects volume and clipped receiver geometry; invalid or oversized lists keep the stock draw (`SHD_TMAX`, `proj_tris`, `shd_rdraw`). `SHD_CLIP_CAP=0x7FFFFFFF` is not a measured safe CPU bound. Neither receiver skip nor scissoring should be described as shipping merely because the design contains them.
Shadow batch (built, default off, 16-bit R5G6B5 only): the stock walk 0x5B710 runs 1 + 2R times per window. PROBE: the culler's gate runs as always and `shb_setup` records (object, rank from `shd_rank`, blur flag) and returns 0, so nothing is drawn; culled shadows take no slot. `mm_batch_get` places a slot per kept shadow (128, 64 or dropped). Per round: CAST walk (only planned objects reach 0x5B4A0; the first caster bind binds the atlas, no zeta, and clears the planned blocks; each caster sets its slot viewport; caster draw; a blurred 128 map is copied to scratch and Halo's blur 0x6A630 runs relocated with its RT 3 bind skipped), one window bind back through Halo's 0x7E8A0, then RECV walk (RT 2 / RT 3 globals point at the slot header, caster draw skipped, stock receivers). A round that cast nothing runs no bind back and no receiver walk. Halo's RT 2 / RT 3 globals are restored after the walk.
Receivers keep stock order on the frame buffer (rounds are consecutive shadows in walk order). 64x64 maps are drawn without the blur. Swizzled B8 (8-bit) was refused by the chip at CLEAR_SURFACE and is removed; a linear LIN_L8 atlas (pitched B8 without Z / stencil / visibility, texel coordinates) is design only.
Hardware so far: the 16-bit atlas ran for ten minutes without fault (E1b PASS), frame time no slower than stock, battle1 shadow footprint equal to stock.
Camo and multi-round on hardware are NOT yet shown (job `tools/measure/shd_camo_round_job_220h.py`, `--camo`, `--hmax N`; the camo-with-batch arm is `tools/measure/shd_camo_arm_job_082.py`, issue #82: battle1 (b30_battle had almost no shadows in frame at tick 45), a preflight (shadows off vs stock below the overlay rows) before the arms, game paused for the camo toggle and its pictures before the pan, camo proven by state (flag 0x10, amount > 0.9) plus see-through pixels because g_camo_* stay 0 even when the weapon is see-through (hardware 11-29), 4 stock / 4 batch arms for IoU and frame time (Halo fa_frame_us windows, at least 3 per arm, the first pair a warm-up; too few windows is its own rc), an empty footprint is its own failure). Camo grant method: ONLY the #51 switch (poke `cm_req` = 1, Halo's cheat body 0x109A80 at the next Present, dev.md); writing the unit fields (players 0x2FAD28 +0x34, 0xD4 per element; objects 0x2FC6AC +0x34, 12 B, object +8; unit +0x1B4 flags, +0x32C amount) is NOT a grant and the job never does it (#79 did: flags 0x841 -> 0x851, and the picture showed no camo). In the #79 battle1 T45 frozen pose Halo never queued an active-camo part (g_camo_present 0x2E3591, snapshot done 0x2E3592, snapshot count 0x2E3594 and 0x2E3528 all 0), so the quarter camo snapshot did not run. Untested: the hs global rasterizer_active_camouflage 0x21FEEC, a longer unfrozen grant. Multi-round needs no patch: poke `mm_hmax` (atlas height cap, default 2048; round capacity H / 32 units, a 128 map = 4, a 64 map = 1, a round's first blur +4 for scratch) to 512 or 256 for >= 2 rounds on battle1 (up to 12 shadows per window); read `mm_st` MM_RND / MM_REQ / MM_RNDMAX, DEM and DROP must stay 0.
Acceptance combines hook decisions, stock memory writes, D3D state at phase boundaries, receiver coverage and saved work (`tests/emu_shadows.py`, `tests/emu_shb.py`, `tests/cbmc/scis_harness.c`). A projection test must prove that no changed receiver pixel lies outside the scissor, not merely that a smaller rectangle was produced. Console outcome evidence and the owner’s appearance check remain required.

## Open questions

A bounded and measured receiver clipping policy, the crash-197 scissor mechanism and hardware evidence for enabling receiver paths remain open (`SHD_CLIP_CAP`, `shd_scis_life`).
Making the batch the default, a camo-scene and a multi-round hardware run, the copy / blur timing on hardware (`shb_f1` mitigations), item 11 (hidden marines' shadows at the beach, counted by `shb_st` NORCV) and the LIN_L8 option are open. Formal-verifier trial completion and calibrated console CPU costs are not documented.
