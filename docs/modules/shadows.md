# shadows

## Purpose

Reduce shadow blur work when the shadow occupies little of the window (`shd_walk_begin`).
Select the matching caster or blurred texture for receivers (`shd_tex_index`).
Receivers are drawn as stock: no receiver clip, skip or scissor (#845 removed the disabled paths; git history has them).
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
GPU work per window with shadows: 2 target binds per round (atlas in, window back) instead of about 2N + N RT 3 binds, one round clear over the non-blurred blocks and 64-cell region (run-split around blurred blocks), and one scratch clear per blurred map, which is cast into scratch and blurred into its slot with no CopyRects (#6; clear traffic unchanged, copy traffic -65,536 B per blurred map). CPU: the probe's gates + setup once per shadow object, then 2 setups per kept shadow.
Per-frame GPU savings and a release timing target are not documented; the intended outcome is fewer blur calls (`SST_BLUR_SKIP`, `SST_BLUR_KEPT`) and fewer target switches.

## Rules

- D-arch-8: small-shadow blur elimination and conservative receiver scissoring are always on in release once proven safe, with no release toggle. [no check yet]
- D-arch-14: replace the entire stock shadow function (caster + blur + receiver; receivers sample the atlas, no per-shadow copy; **no stock shadow fallback**). Under `MEM_OOM_REFUSE` / `oom_skip_opt` (when even `min_bytes` of the elastic grant is unavailable), fail closed by cleanly skipping optional shadow work or deferring to a free slot — never falling back to the heavier stock shadow path. `LIN_L8` (8-bit pitched `0x01`) goes in as a format option and requires Stage (b) register-combiner confirmation + S2c blur slot-edge bleed proof on hardware before default-on (`R5G6B5` stays the grant-time fallback until proven). [no check yet]
- Atomic caster+receiver coupling (`#6` / `task-355`): shadow casters and receivers are scheduled, deferred, or skipped as a single atomic unit; if a shadow pass is deferred or skipped for OOM/aliasing, receivers must never sample a stale or cleared atlas slot.
- Live-loop seams (`task-353`): `src/shd_batch.c` calls `sched_safe_point(1u, 0u)` before optional batch work (`SCHED_STALL_SKIP` on `oom_skip_opt != 0`), drives elastic round-cap step-down + 4-frame hysteresis recovery from `gov_plan_current()` (`shb_elastic_rmax()`), and reports live arena pressure via `gov_mem_report()`. `src/features/shadows.c` stays pure L3 (`hal/` + `stock/` only, fixed 64 B `shd_state`).
- D-geaa-13: atlas overflow is handled by rounds (tiling) before 64x64 demotion or dropping; extra binds are accounted through a maximum-rounds control (`shb_rmax` 4, `shb_rmax_m` 3 on a mirror frame). [no check yet]
- D-geaa-15 / D-geaa-15a: the fewest provably correct clears win: one round clear over the planned blocks that still need it (non-blurred 128 blocks and the 64-cell region; blurred blocks are fully overwritten by the blur), no per-slot clears; blur scratch is cleared before each blurred caster (the caster is sparse), so the two-caster ghost test through the real Clear must be re-proven for scratch residence (#6). [check: emu_shb]
- D-geaa-14: no crash-197 soak for the shadow batch; 197 counts as fixed by the batch once it is the default; a later crash with the same record reopens 197, otherwise it is a new bug. [no check yet]

## Design

Current release behavior is blur skipping only, with `SHD_BLUR_MAX_PX=150` (`src/features/shadows.c`). The larger padded volume-rectangle side is tested in window pixels, not the 128×128 shadow target. Receivers sample unblurred RT 2 if blur is skipped, otherwise RT 3 (`shd_walk_begin`, `shd_tex_index`).
The module state machine is idle → walk → receiver (`enum shd_phase`). A volume rectangle lives in NDC and converts to framebuffer space. No receiver scissor is ever set by this module; stock GPU state is read through accessors rather than copied into shadow-owned flags (`stk_dev_scis`, `rt_current`).
The disabled receiver clip, skip and scissor paths (`SHD_RCV_SKIP`, `SHD_RCV_SCIS`, `shd_scis_life`, `proj_tris` in `src/hal/proj_tri.c`) were removed in #845; `shd_rdraw` only marks the receiver phase and lets the stock draw go on. Bringing one back means restoring it from git history with a measured CPU bound and hardware evidence.
Shadow batch (built, default off, 16-bit R5G6B5 only): the stock walk 0x5B710 runs 1 + 2R times per window. PROBE: the culler's gate runs as always and `shb_setup` records (object, rank from `shd_rank`, blur flag) and returns 0, so nothing is drawn; culled shadows take no slot. `mm_batch_get` places a slot per kept shadow (128, 64 or dropped). Per round: CAST walk (only planned objects reach 0x5B4A0; the first caster bind binds the atlas, no zeta, and clears the planned non-blurred blocks and 64-cell region in runs; a blurred 128 caster sets the scratch viewport and clears scratch, any other caster sets its slot viewport; caster draw; for a blurred map the slot viewport is selected and Halo's blur 0x6A630 runs relocated, sampling scratch and writing the slot with its RT 3 bind skipped and no CopyRects, #6), one window bind back through Halo's 0x7E8A0, then RECV walk (RT 2 / RT 3 globals point at the slot header, caster draw skipped, stock receivers). A round that cast nothing runs no bind back and no receiver walk. Halo's RT 2 / RT 3 globals are restored after the walk.
Receivers keep stock order on the frame buffer (rounds are consecutive shadows in walk order). 64x64 maps are drawn without the blur. Swizzled B8 (8-bit) was refused by the chip at CLEAR_SURFACE and is removed; a linear LIN_L8 atlas (pitched B8 without Z / stencil / visibility, texel coordinates) is design only.
Hardware so far: the 16-bit atlas ran for ten minutes without fault (E1b PASS), frame time no slower than stock, battle1 shadow footprint equal to stock.
Camo and multi-round on hardware are NOT yet shown (the old jobs `shd_camo_round_job_220h.py` and, for the camo-with-batch arm, `shd_camo_arm_job_082.py` were archived in #634 S9; drive it with `xbx` now; issue #82: battle1 (b30_battle had almost no shadows in frame at tick 45), a preflight (shadows off vs stock below the overlay rows) before the arms, game paused for the camo toggle and its pictures before the pan, camo proven by state (flag 0x10, amount > 0.9) plus see-through pixels because g_camo_* stay 0 even when the weapon is see-through (hardware 11-29), 4 stock / 4 batch arms for IoU and frame time (Halo fa_frame_us windows, at least 3 per arm, the first pair a warm-up; too few windows is its own rc), an empty footprint is its own failure). Camo grant method: ONLY the #51 switch (poke `cm_req` = 1, Halo's cheat body 0x109A80 at the next Present, dev.md); writing the unit fields (players 0x2FAD28 +0x34, 0xD4 per element; objects 0x2FC6AC +0x34, 12 B, object +8; unit +0x1B4 flags, +0x32C amount) is NOT a grant and the job never does it (#79 did: flags 0x841 -> 0x851, and the picture showed no camo). In the #79 battle1 T45 frozen pose Halo never queued an active-camo part (g_camo_present 0x2E3591, snapshot done 0x2E3592, snapshot count 0x2E3594 and 0x2E3528 all 0), so the quarter camo snapshot did not run. Untested: the hs global rasterizer_active_camouflage 0x21FEEC, a longer unfrozen grant. Multi-round needs no patch: poke `mm_hmax` (atlas height cap, default 2048; round capacity H / 32 units, a 128 map = 4, a 64 map = 1, a round's first blur +4 for scratch) to 512 or 256 for >= 2 rounds on battle1 (up to 12 shadows per window); read `mm_st` MM_RND / MM_REQ / MM_RNDMAX, DEM and DROP must stay 0.
Acceptance combines hook decisions, stock memory writes, D3D state at phase boundaries, receiver coverage and saved work (`emu_shadows`, `emu_shb`, `tests/cbmc/scis_harness.c`). A projection test must prove that no changed receiver pixel lies outside the scissor, not merely that a smaller rectangle was produced. Console outcome evidence and the owner’s appearance check remain required.

### Slice S1 pre-registered A/B acceptance thresholds (`#6`, `disc-001`)

Thresholds below are **pre-registered before the first S1 arm runs** (converged `disc-001` plan: `03_gemini.md` + `04_muse.md` §2–§3). Post-hoc adjustments do not count as passing gates.

- **Tier scope:** Tier 1 only (`Crisp 30`, `dynres=off`; `Fluid 60`, `dynres=on`). Tier 2 (split-screen, MSAA, 1080i, purist) is out of scope. No APU/EP surface and no disk backing store (`E:`/`Z:`) in Phase 1; the atlas is an arena span (`MEM_CLASS_ARENA`).
- **Benchmark scenes & arm structure:** `a10_owner1`, `b30_warthog`, `dropship_shadow`, `char_shadows`, `c40_battle`, `c40_reflect` (PM confirms saved scene names). Standard template:
  `xbx --ticket 6 bench --scenes b30_warthog,a10_owner1 --samples 3 --frames 60 --base BASE.xbe --head HEAD.xbe --json`
  4 stock / 4 batch arms per run, at least 3 `fa_frame_us` windows per arm, first pair warm-up; too few windows or an empty shadow footprint is its own failure rc.
- **IoU pass gate:** Batch vs. stock active shadow footprint IoU `>= 0.95` (proposed cutline for PM confirmation before first S1 arm runs) with non-empty footprint on every shadow-bearing scene.
- **Frame-time criterion:** Batch median and p95 `fa_frame_us` no worse than stock beyond run-to-run noise. Traffic halving (L8 proxy) is not a `PerfCredit`; credit (`+1` step, cap 2) banks only on a hardware-measured `>= 0.50 ms` span win.
- **Capacity & overflow (`mm_st`):** `DEM == 0` and `DROP == 0` at normal caps (`shb_rmax = 4` plain, `shb_rmax_m = 3` mirror). Multi-round arm pokes `mm_hmax` to `512` or `256` to force `>= 2` rounds (`MM_RND >= 2`) with `DEM == 0` and `DROP == 0`.
- **S4b (`32×32` tail subdivision) trigger:** Open S4b only if S1 records sustained `DEM > 0` or `DROP > 0` at `shb_rmax = 4` / `shb_rmax_m = 3` across `>= 2` consecutive shadow-bearing windows (`shb_n > 0`) on a Tier 1 scene.
- **Camo arm:** Grant **only** via the `#51` switch (`cm_req = 1`, Halo's cheat body `0x109A80`). Require both state proof (`flags & 0x10`, `amount > 0.9`) and visible see-through pixels.
- **`shb_f1` sweep:** Compare `shb_f1 = 0` (single scratch), `1` (alternating second scratch via `MM_O_SCR2`), and `2` (`gown_idle` push before blur). Reserve a second scratch block only in rounds with `>= 2` blurred `128` maps and only if `f1 = 1` measurably beats `f1 = 0`.
- **`SHD_BLUR_MAX_PX` ceiling:** Keep the governor ceiling strictly at **`150 px`** (`src/features/shadows.c`) until owner visual A/B approval per tier. Candidate brackets (`[150, 200] px` Crisp 30, `[150, 240] px` Fluid 60) are **proposed, not approved**, and must not run live above `150 px` before sign-off.
- **Phase 1 kill criteria (`04_muse.md` §2.3):**
  1. S1 fails IoU, camo state+pixel proof, or `DEM == 0 && DROP == 0` at normal cap → `shb_on` remains default-off; S2–S5 do not start on top of it.
  2. S2 Stage 0/b shows the receiver combiner cannot consume a writable B8 channel, or linear B8 filtering is point-only in a way blur/receiver cannot tolerate → `LIN_L8` is parked for Phase 1, `R5G6B5` remains, and the probe result is recorded here so it is not re-probed.
  3. S2c stock blur works on B8 with zero slot-edge bleed → S3 (blur quad replacement / `0x6A886` hook retirement) is skipped.
  4. Any slice without a named byte pay source cannot merge to a release flavour; S2 probe stays dev/owner-test knobbed (`0 B` release while knobbed off).
- **Hook & ratchet rules:** Slice PRs carry `Parent: #6` (cumulative settle at 1% on closing PR, `<= 0 B` net target per slice vs. named pay source). Only blur RT 3 bind-skip (`0x6A886`) may retire under `#1072` in Phase 1 (and only if S3 lands); `D-geaa-13` (rounds → demotion → dropping, per-shadow rank preserved) and grant-time `R5G6B5` fallback hold across all slices.

### Slice S2 Stage 0 static `LIN_L8` (`0x01`) audit status

Summary from bundled repo sources (`src/shd_batch.c`, `src/features/shadows.c`, `03_gemini.md`, `04_muse.md`; full `defaultHaloCE.xbe` disassembly is not in the task bundle):

- **Caster (`0x6A910` / `0x5B190`):** `0x6A910` binds RT 2 at `0x6AAD2` (`0x7E8A0`, `DI=2`, `AL=0`, clear=1, colour=0), writes `PSTextureModes = 1` (`0x2FCF38 = 1 @0x6A9B5`, sampling stage 0), and sets no texture stage state.
- **Blur (`0x6A630`):** Samples tex case 2 (`RT 2`, `0x2E35BC`), binds RT 3 at `0x6A886` (`DI=3`, no clear), and sets `SetTextureStageState` (`0x182150`) for stages `0–3` (`address = 4`, `mip filter = 1` at `0x6A64D..0x6A68E`).
- **Receiver (`0x6AB50` / `0x5AE60`):** `0x6AB50 @0x6AB82..0x6AC94` configures stages `0–2` (8 entries restored by `shb_tss_rcv` in `src/shd_batch.c:247`).
- **Before S2 Stage (b) flash:** PM to confirm the three unbundled stock register-combiner words (`NV097_SET_COMBINER_COLOR_ICW`/`OCW`/`ALPHA_ICW`/`OCW`) at `0x5B190`/`0x6A910` (caster write channel), `0x6A630` (blur read/write channel), and `0x5AE60`/`0x6AB50` (receiver sampled channel: `A` vs `RGB`/`L`) to choose `A8` vs `L8`/`Y8` sampling over pitched `LIN_L8` (`0x01`, `>= 64 B` pitch alignment). Grant-time `R5G6B5` fallback remains fail-closed until Stages (a)–(d) pass on hardware.

## Open questions

A bounded and measured receiver clipping policy, the crash-197 scissor mechanism and hardware evidence for any receiver path remain open (the removed code is in git history before #845).
Making the batch the default, a camo-scene and a multi-round hardware run, the caster-in-scratch / blur timing on hardware (`shb_f1` mitigations; the CopyRects is deleted, #6, A/B pending), item 11 (hidden marines' shadows at the beach, counted by `shb_st` NORCV) and the LIN_L8 option are open. Formal-verifier trial completion and calibrated console CPU costs are not documented.
