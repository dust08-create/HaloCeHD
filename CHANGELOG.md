# HALO720 — CHANGELOG
Per-build history, newest first. What is true now is in archived STATE; how work happens is in docs/ARCHITECTUarchived RE.

## Task 042 P1: SEAM precompute - the whole BSP built on a new set's first frame, compact format, one budgeted arena (11-07; branch task/042-p1, not merged)
- Design: docs/modules/geaa.md r3 (cache-first stage plan P1-P5, storage / memory budgets, the slot-hit branch).
- seam.c: a new edge set is bulk-built WHOLE from Halo's structure BSP tag data (the culler's material filter; each material vertex
  welded once; faces / raw edges in a scratch pool freed after the build; flat edges dropped, kept edges numbered in first-reference
  order) = a COMPLETE set (no further build, no OPEN-edge hold, `miss` / `hflip` counters, H seeded -1 + voted). Fallback (no BSP data,
  a cap, the budget): the incremental build as before, shown as "SEAM PARTIAL" on the stats AA field.
- Format M (exact planes): 12 B positions, 32 B edge planes + 5 B side record (9 B telem), 6 B triangle records; the per-vertex memo
  is a 4096-entry direct-mapped cache. One arena with a byte budget (6 MB on 128 MB, 2 MB on stock 64 MB, MmQueryStatistics; telem
  `seam_arkb`) charged with every resident byte; incremental sets cap at 65,533 edges (was 131,072).
- The v3 disk cache (Z:\h720\seam\*.sm) is retired: reader / writer removed (P2 brings v4 = the resident layout); old files stay.
- Telem: pokes `seam_pre`, `seam_arkb`; seam_bst pre / prefail / prewhy / preus / premax / pretri / raw / flatd / matk / matx / brk / miss /
  hflip / arused / arpeak / arbud / scrpeak / cpl (cache_* counters gone); seam_cpu gains gather / select / rest max. hw.py updated.
- Tests: emu_gpu "SEAM precompute" (Halo's real 0x54010 and 0x58CD0 on a synthetic BSP, bulk = incremental, the 037 walk on a complete
  set, arena / stock budget, build time on the virtual TSC); emu_perf SEAM PARTIAL; test_hw.
## BUG-029 permanent range key: BSP surface identity (11-07, branch bug/029-rangekey)
- Default `sid` in all flavours: exact `(vb, first BSP surface ID, count, stride, vcount)` for a consecutive
  material run. Halo's sorted unique surface IDs let two endpoint reads prove consecutiveness; SEAM's mapping
  locates the run in the current window's list. Gapped/unmapped/other-window ranges compare saved indices on
  candidate hits. Hashes only select slots; an exact-mode hit never relies on a hash collision probability.
- `rbox` stays 60 B; no new pool. Existing aux bytes hold metadata (8 B/entry) and fallback snapshots
  (align4(6*ntri)); reset invalidates them. Added resident state: telem-only `rk_fallback` (4 B).
- Telem keeps `old`, `fp`, `full` controls and adds `hw.py occ key sid`; status/reset includes fallback lookups.
  Emulator tests cover actual surface-list mapping/refills and fallback exactness in release as well as telem.
- Owner HW v2.15-pta29, b30 beach: old 164 false / 32K hits with flashes; fp 138 / 203K (none seen yet);
  full 0 / 100K, no flashes; c_env full 1.28 ms vs fp 1.30 ms at 1.4 GHz. New SID HW confirmation pending.

## BUG-029 fix candidate: the env cull's range-cache key (11-07, branch bug/029-rangekey, not merged)
- src/occ_level.c `range_slot`: the key was vb, ntri, the first triangle, the last triangle's first two indices and the first
  vertex; it ignored the last triangle's 3rd index, every middle index, stride and vcount, so another range of the same vb / ntri
  with the same ends (Halo refills its dynamic index buffer every frame) took the entry and inherited its AABB, chunk boxes and
  temporal bytes; a box classed hidden culls the whole range or an 8-triangle chunk. Now a fixed-cost u32 fingerprint (vb, ntri,
  stride, vcount, first triangle, last triangle with all 3 indices, 16 samples spread over the capped list, three multiply chains)
  is stored in `rbox.fp` (the slot of the old l0 / l1; the struct is still 60 B) and picks the bucket; the other checks stay.
  Release cost: +128 instructions per lookup (emulator), no pass over the list. Limit: a swap of one surface inside a long list
  can still slip between the samples (numbers in archived BUG 029).
- Telem / study / pta only: `occ_rk_mode` (0 fingerprint, 1 old key, 2 whole-list hash experiment), `occ_rk_chk`, counters `rk_look` /
  `rk_hit` / `rk_false` (a hit whose whole index list differs), A/B poke `occ_cls_off` (no range / chunk classification);
  `hw.py occ status|cls on|off|key fp|old|full|reset`. Test: tests/emu_rangekey.py (suite `rangekey`).

## Task 041: SEAM is an AA menu entry; every other post-AA deleted (11-07, owner)
- AA menu: SEAM at display position 1 (after OFF), ini index 9 (a saved TFAA 1X loads as SEAM), valid in every
  resolution mode; at 1080I it is kept and skips (stats "SEAM SKIP"). Exclusive with MSAA.
- Deleted: TFAA 1X (tfaa.c, g_tfaa_on), the round-1/2 designs and picker (aa_r1, aa_play, AAPICK / AAPLAY, build.py
  --aapick, emu_aapick, aa_r1_gen, hwcap.py), aa1t0.c (post-AA T0 bench). Shared render-state helpers moved to gpu_rs.c.
- Stats overlay: "SEAM CPU x.x GPU x.x MS" in release, playtest and telem. Task-037 culler forcing now follows the menu.

## Task 036: ADAPTIVE QUALITY - the light radius sheds first again; BACK+UP retired (11-02, owner report)
- Audit: archived adaptive quality audit. The light-radius lever (GL_RAD) was wired but never chosen: its
  small steps failed the gov9 3% keep rule and then the gov10e significance gate (0.67 ms at 30 FPS), so the
  resolution (or nothing, without DYNAMIC RESOLUTION) took every GPU overload; since task 009 the specular phase had
  no lever at all.
- gov.c `gov_aqf`: while omni light passes draw (`gov_omni`, counted in 43_lights) and the light phases are >= 1% of
  the target, the radius is shed under GPU load before any resolution step (one step per window, kept without the
  noise judge; above 115% straight to level 4), with or without DYNAMIC RESOLUTION. Restore unchanged (size first,
  radius at the max size). GL_RAD linked to LIGHTS + SPL. perf_disable 2 (no light scissor) now clears the radius lever.
- BACK+UP live ADAPTIVE QUALITY toggle removed (the menu / ini option is the only switch); overlay line reads
  `ADAPTIVE QUALITY ON|OFF`. AAPICK telem: BACK+UP stays SEAM's debug mask. Menu help no longer mentions sky.
- Tests: emu_gov 36-1..36-6 (7 of them FAIL on main), emu_perf K3/K3b/K6/K7/K8, omni-pass count, BACK+UP inert; emu_aapick.

## Task 022: AA1 T1, TFAA 1X (10-31; branch task/022-aa1-t1, not merged)
- ANTI-ALIASING adds `TFAA 1X` (ini value 9, appended: ini values 0-8 unchanged). The list shows in display order,
  cheapest first (OFF, TFAA 1X, 2X, 2X QUINCUNX, 2X SS V / H, 4X, 4X GAUSSIAN, 4X SUPERSAMPLE, 4X SS GAUSSIAN; aa_p2i /
  aa_i2p map position <-> ini value). Offered in every mode, 1080I included; no D3D multisample type, so OFF <-> TFAA 1X
  applies without a frame-buffer reset. TFAA 2X / ADAPTIVE TFAA follow in T2.
- The pass (archived tfaa, every flavour): r3 §4.2's single-pass contrast-gated blend (4 half-pixel bilinear taps, luma
  gradients, w = 4 (dx^2 + dy^2), dst = lerp(C, C/2 + (N+S+E+W)/8, w), alpha test 0x10, RGB in place, explicit final
  combiner), after sun glow (gm_post's post-sun-glow path, task 018's, now in release), before the screen effects /
  HUD / dynamic-resolution upscale, inside gpu_ctx_save / restore; no depth / stencil bound. First 3D window only; not in
  split screen or on MSAA frames. Off: one compare + not-taken branch in gm_post. 1X chosen over 1X-2 (T0b: both pass
  the gate; a combiner simulator in emu_gpu shows 1X-2 shifting edges, worse than no AA at 4 of 6 angles); 1X-2 stays a
  telem toggle (`tfaa_var`).
- Stats: AA field `TFAA 1X` while passes ran since the last refresh, else `TFAA SKIP`; FULL adds its GPU span `n.n MS`
  (GSPAN_AA1(4), metered only while FULL; overflow marker skipped). Release counts tfaa_st only while an overlay is
  shown. Crash log `tfaa=`. gpu_span.c documents the one-gspan_frame-per-frame rule.
  archived xbox agent `_AA` lists every ini value (`2xssh`, `4xss`, `4xssg`, `tfaa1x` added; owner-approved edit 10-31).
- docs/ARCHITECTUarchived RE: agent-tool files (xbox_agent.py, agent_cmd.py, agent_supervisor.pyw) are owner-only.
- Tests: emu_gpu (the pass on Halo-like states, walker / restore, skips, spans, combiner simulator), emu_perf (menu,
  res_compute, gm_post cost off / call order on, stats incl. TFAA SKIP), emu_menu (display order, init / save map, skip
  and wrap), emu_d3d_rt (1080I), emu_playtest (crash `tfaa=`).

## Task 019: cave headroom (10-30)
- ptagent cave 0x60000 -> 0x70000 (95.1% -> 82.4%; image end 0x425000, the same as telem/study, which passed the task-008
  page-table check on HW). C-module offset for telem / study / playtest / ptagent is now one value, OCC_OFF_DEBUG 0x1C000
  (`tools/build_c.py`; was 0x1A800, ptagent 0x1B000): asm room >= 0x1744 in every flavour (study was 0x2DC, ptagent 0x748).
  Release stays 0x60000 / OCC_OFF 0x18000; its .xbe is byte-identical to the previous build of the same tag.
- `build.py` prints the asm part size and free room below OCC_OFF (new `asm_end` label, no code change).
- Tests/tools: code hooks, MmIsAddressValid stubs and the profiler readers cover the whole cave (< 0x425000, were 0x3FFFFF/0x400000);
  emu_res drops the obsolete g_fbpool_big loop.

## Task 017: all offered hardware AA types in the menu (10-26, owner request)
- ANTI-ALIASING lists 9 entries: the old six (same indexes, same ini values) + 2X SS HORIZONTAL (0x2021), 4X SUPERSAMPLE
  (0x2022), 4X SS GAUSSIAN (0x2222). Index 5 is now labelled 2X SS VERTICAL (same type 0x2012). Excluded by the owner:
  both 9-sample types (91 MiB at 720P); prefilter-format variants and hardware edge AA are out of scope.
- Supersample types (5-8) only in the direct modes (480P, 480P ANA, 720P); 480P WIDE / dynamic resolution / 1080I clamp
  them exactly as index 5 always was. The new types use the same surface sizes as 2X / 4X multisample (38.7 MiB of the
  42.5 MiB pool at 720P 4X), so no new memory case. `aa_ok` (30_res_modes) is the one rule; the AA spinner rows
  skip entries it rejects (`aa_menu_skip`, 20_menu), in both directions, and move a stored invalid value on.
- Stats overlay: 2-sample supersample shows ` H` / ` V`. archived xbox agent `_AA` needs the three new names (not edited).
- Tests: emu_d3d_rt (real InitFB x every type x mode with the pool modelled, res_switch into each offered type, aa_ok vs
  res_compute), emu_menu (skip logic), emu_perf (types, labels, stats names), emu_gpu (BUG-014 msaa_resolve sites with SS).

## Task 016: stats overlay cleanup (10-26, owner request)
- Layout per the 2026-10-26 audit: FPS / LIGHT / FULL tiers rebuilt (`docs/modules/dev.md` has the field map). Tier 2 shows
  `CPU n% OF FRAME  GPU EST n%  WAIT GPU a LIMIT b MS`; the debug tags (A/B slots, SLK, IPK, NET with LAN) are the last FULL line.
- Phase boundaries: the limiter, vsync and Sleep waits join `g_wait_run` (leave the phase CPU); GPU idle in the limiter
  (BUG-018's LM limiter stamp, slot 0x44E, no second marker) is the WAIT column and is removed from HUD GPU; the dynamic-resolution upscale has its own
  UPSC column (GPU and CPU); the culler (`occ_fhook`, `occ_cull`) is the CULL column and leaves CLR / BSP1 CPU.
  Governor inputs (`OCC_gov_ph`, `gm_*`) are untouched.
- Labels: SHADOW -> FLARE (lens-flare tests), DIFF -> ENVSHD (environment lightmap-shadow pass), IP -> IPK / LAN.
  HIZ field removed (hi-Z stays). LGT = hidden/tested. OCC CPU averaged over the second. DYN = live `g_dyn_H`/`g_dyn_maxH`.
  GPU EST is labelled (it includes the Present side since BUG-018), with the measured SPAN. `g_dyn_lavg` / `g_dyn_lb` removed (write-only). Lever list drops the reserved specular slot.
- RCV removed: `shd_wrap` no longer runs the receiver-pass test (`occ_shdbox`) nor counts it (release code change; see
  tasks/016 for the old-vs-new emulator comparison and the measured CPU saving).
- Build: telem / study / playtest C-module offset OCC_OFF 0x1A000 -> 0x1A800 (`tools/build_c.py`; the asm part had outgrown it). Release 0x18000 and ptagent 0x1B000 unchanged.
- GPU phase column WAIT renamed IDLE (the load line's `WAIT GPU` stays); the label reads `GPU` instead of `GPU EST` when there is no busy estimate.
- The 384 KB test-record buffer is freed (ExFreePool) when FULL goes off. The culler line reads `occ_last` through
  `OCC_ovf_<field>` symbols (no byte offsets).

## Task 009: governor specular-skip lever retired (10-25, owner request)
- GL_SPEC (lever 3, "omni specular pass skipped" under ADAPTIVE QUALITY) is retired by reservation: the slot stays
  (index 3: `OCC_gov_lv + 12`, telemetry `lv[3]`, overlay `LV o/t/r/s/d` keep their layout) but is inert (kind 0,
  max 0, allow bit 3 no longer set by the asm and cleared by gov_frame, level forced 0). Specular passes are always
  drawn; the light-radius lever (GL_RAD) is unchanged and still scales the specular pass's radius.
- No separate (manual / debug) toggle of the skip existed (g_gov_spec was written only from gov_lv[3]), so the skip in
  `lsc_common` (43_lights), `g_gov_spec`, the `g_spec_skip` / `g_spec_last` counters and the overlay's `SPEC SKIP`
  field are removed. In-game menu text never mentioned it.
- Shed order: with one visual lever fewer, a GPU-bound scene without phase data probes the decal LOD in the slot the
  specular probe used (~0.75 s sooner); with phase data the SPL phase no longer attracts a step (radius / decals /
  resolution take it, the resolution's 'discrete lever left' check no longer waits on GL_SPEC). Emulator scenarios:
  same final levels everywhere; the radius trace is frame-identical except K / M, where its one probe comes sooner.
- Tests: emu_perf K4 (SPL the biggest phase: GL_SPEC 0, radius sheds), K5 (poked GL_SPEC forced 0), GL_SPEC 0 over
  every governor scenario; emu_telem allow mask 0x1F -> 0x17.
- Cave: release +32 bytes; telem unchanged. Overlay: the SPEC SKIP field is gone, so VIS LATE moves left on that line.

## Task 003 dropped: occ_rdiv one-divide raster setup (10-25)
- HW A/B on paused b30 (v2.15-telem99, archived 2026 10 25 t003 rdiv ab): occ_rdiv 1 is **slower**: BSP+scenery
  +46.6 / +66.4 us per frame in two runs (noise floor 232 us), occ_ab2 raster +4.4% in every round; culling identical
  (hidden tris 1902, objs 77, rpix 41934). Keep rule not met -> drop.
- src/occ_raster.c: raster() back to the pre-rdiv (telem98) code, `u32 occ_rdiv` removed (text-identical to
  073d798^:src/occ.c). archived emu rdiv and its run_all SUITES entry removed. Tags v2.15-telem99 / gov11e stay
  as the historical rdiv builds.

## Task 001 restructure (10-25)
- git introduced: the canonical repo is `mod/` on the owner's PC (docs/ARCHITECTUarchived RE).
- Baseline commit 6dd01c0 = telem96 / gov11b (tags v2.15-telem96, v2.15-gov11b).
- Recovered commit 7af3cd7 = telem98 / gov11d (tags v2.15-telem98, v2.15-gov11d); see the next entry.
- B1 `tools/build.py`: builds only from a clean tree, writes a manifest per build (`builds/<tag>.json`), builds in a
  per-build temp gen dir, never reuses a tag.
- About 1.1 GB of old builds / tarballs / captures moved to `Halo720Project/_archive` (`archived INDEX` lists them).
- B5: the old 769-line archived STATE split into archived STATE, CHANGELOG.md, docs/ARCHITECTUarchived RE, archived MEASUREMENTS and
  archived DESIGN HISTORY, content moved verbatim.

## v2.15-telem97 / telem98 (debug) + release twins v2.15-gov11c / gov11d (10-25)
- telem97 / gov11c built 10-25 15:24 UTC, telem98 / gov11d 15:59 UTC, in a cloud session whose source did not sync.
  Recovered and committed as 7af3cd7; rebuilds are byte-identical (telem98 sha256 aeb9cdc3..., gov11d 9dddd44d...).
- Changes vs telem96 / gov11b (symbol diff + the session's handoff):
  - vertex position cache (occ_vpc) removed: measured no gain; depth-row prefetch removed: no gain.
  - gov11 culler cost: 8-triangle chunk boxes (occ_cht, occ_chmin, cht_cur), classified only when every triangle
    needs a test; cull pass ~12-15% cheaper on a paused b30 scene with identical culling.
  - visible-recently skip on at every culler level (~0.3 ms/frame CPU).
  - decal temporal skip.
  - Tick work (AI perception skip, light attachments, inert-object exact skip) is described in the telem83 and
    telem91 entries below.
- Cave: gov11d 88.1% of 0x48000; telem98 95.5% of 0x50000. All emu suites pass on both (tests/run_all.py, task 001 B3).
- telem98 is on the console. The untested "one divide" raster change was kept out of the source:
  docs/pending/occ_rdiv_untested.patch.

## Current builds
_Moved from archived STATE lines 6-275: its build log, newest first ("Current builds" was the section's title there)._
- **v2.15-telem96** (debug) / release twin **`v2.15-gov11b`** (cave 89.6%) = telem91 + **gov11: cheaper culler** (user
  10-25: "make the culler cheaper without decreasing the amount culled per frame significantly"). All emulator suites OK
  (emu_perf new: vertex position cache section; tests run it with occ_vpc 3). **NOT on HW yet** (console hung during
  the b30 load right after deploying telem95 - reset pending).
  - **HW culler profile (telem92, b30 beach, 1.4 GHz, per frame):** BSP occluder pass 1.01 ms (raster 0.68 for ~1,330
    tris / ~8,700 rows; rest = vertex fetches, 1,821 misses), env cull pass 1.37 ms (1,556 tests: near 390, tiles
    hidden 530, exact 637 at ~970 cycles each with only 4.3 rows / 12 texels = depth-buffer misses; 2,086 vertex
    misses), scenery occluders 0.53 ms, hi-Z 0.05. ~25% of all CPU work samples are culler code. archived ocs read,
    ocs_ex.py (TELEM ocs[20] counters), occ_stats.py (occ_last), ocs_ab.py / occ_ab2.py (A/B any OCC_ variable).
  - **Halo's vertex buffers are WRITE-COMBINED** (0x80000000 alias keeps the allocation's attributes): every vertex
    read = 3 uncached loads, prefetch is a no-op there. HW telem93: vertex prefetch alone -5% (BSP -63 us, env -68 us).
  - **gov11 changes (exact unless noted):** (1) occ_pf bits: 1 vertex prefetch 2 triangles ahead, 2 depth-buffer rows
    at tri_exact entry, 4 raster rows 2 ahead (bits 2 / 4 untested on HW); (2) **VERTEX POSITION CACHE** (occ_vpc):
    per level vertex buffer a cached 16 B/vertex copy (1 MB pool, EXALLOC; budget 24K vertices built a frame;
    keyed (vb, stride, count), 8-sample hash checked once a frame, pbc_mapgen reset; full / alloc fail = Halo's buffer);
    (3) no TSC pair per occluder triangle in release; (4) occ_tiny_bsp float (level occluder min area x2, 0.5) pokeable
    for an A/B of tiny occluders vs culled counts (lossy if raised); (5) occ_vt_force: the perf83 visible-recently skip
    (objects / parts / lights / shadows, 3-8 frames) also at governor level 0 (default 0: A/B first - visible->hidden
    culled up to 8 frames late); (6) decals get the same visible-recently skip (when vt is on).
  - **HW plan after the reset:** deploy telem96, b30; ocs_ab occ_vpc 0,1 and occ_pf 1,7 (BSP / env us, hidden counts);
    occ_ab2 occ_vt_force 0,1 (tests, culled counts, CPU); occ_ab2 occ_tiny_bsp 0x3F000000 / 0x40800000 (0.5 / 4).
  - **[Superseded by gov12 M0, task 021]** `occ_vt_force` is a no-op now: the visible-recently skip is unconditional and
    pokes to `occ_vt_force` are ignored (the variable stays a read-only 1 for tools). For an A/B of the skip poke
    **`occ_vt_on`** instead (initialised to 1; 0 = every object / part / light / shadow / decal re-tested each frame; a
    test-only override). So `occ_ab2 occ_vt_force 0,1` above now measures nothing: use `occ_ab2 occ_vt_on 0,1`.
    Watch for the hang: 2 hangs today, both during / right after a b30 load (telem91, telem95); not reproduced on
    telem91 after a reset (10+ min fine).
- (previous) - **v2.15-telem91** (debug) / release twin **`v2.15-gov10p`** (cave 87.9% of 0x48000) / study twin `v2.15-study91`
  (`build.py --telem --study`) = telem84 + **gov10g/h: the rest of the dynamic-tick options** (user 10-25: "continue
  looking for cpu gains until you have explored all dynamic tick options"). All emulator suites OK.
  HW 10-25 ~06:30 the console went silent ~40 s after loading b30 on telem91 (manual reset); **after the reset
  telem91 ran b30 for 10+ min without a problem** (hang not reproduced, cause unknown - keep an eye on it).
  **HW telem91 stock speed (slow 187, governor off, culler on), obi_on 0 vs 2, 14 interleaved pairs:** CPU -0.7 /
  -0.9 ms per frame (5 of 6 pairs lower in run 1), fps within noise (+-1). archived ab poke (generic A/B of any
  OCC_ variable). Governor ON at 187 (gov_watch): 20-29 fps, culler at level 1-2 of 4 (partly shed), interpolation
  shed at times; tick-detail next-step estimate only 56-87 us in that scene (few far / unseen objects after the
  landing) -> declined below the 666 us significance - the tick levers pay in the big battles, not there.
  - **Fresh tick map (study88, HW b30 beach, 1.4 GHz, 8.3 ms per tick):** objects 5.6 (type updates 2.3: drawn far
    bipeds 1.4 = 34 us each; node matrices 0.8-2.8 by scene; light attachments 0.5-1.5; steps ~0.4), AI 1.84
    (perception 0.79, decision state machine 0x14B230 0.40 = 20 us/actor, the other 15 calls ~0.45 together),
    effects 0.65 per FRAME (real dt; particles already a lever), rest of the tick 0.1.
  - **gov10g TICK DETAIL now covers LIGHT ATTACHMENTS** (tick.c att_*, asm att_wrap at object_update's CALL 0x8D760
    @0x8FC46; telem: nm_rwrap -> att_wrap). 0x8D760 = per light attachment: disconnect from the BSP clusters (0x565E0)
    + recompute its world position from the parent node matrix + flood / reconnect (0x92330 -> 0x52240 / 0x56670).
    Same classes / divisors / phase as the pose skip; drawn objects and projectiles only when AT REST (velocity +0x18
    / angular +0x3C; HW-checked: ~430 moving calls/s in battle). Meter att_full[class] added to the CL_TL estimate.
    HW telem86 b30 battle, governor off, levels 4/4 vs 0: attachments 45 -> 26 ms/s, node matrices 85 -> 59 ms/s,
    CPU 21.1 -> 19.5 ms. archived att ab, att_study.py.
  - **gov10h INERT OBJECTS (exact)** (tick.c obi_pre, asm obi_wrap at the objects loop's CALL 0x8FB70 @0x90294):
    scenery / placeholder / sound scenery whose whole object_update provably writes nothing (no anim graph, no
    object / periodic functions, no color changes, no overlay, no lights, no children, not animating, node matrices
    exact-skipped) is skipped whole. obi_on 0 / 1 count / 2 skip (default) / 3 verify. Damage info (tag +0x7C, 0x96430) counts as idle when +0xB6
    & 0x3060 clear, shield +0x8C not > 0 (or flag 4) and timers +0xB0 / +0xAC = -1 (its only write then is clearing
    +0xB7 bit 0x10). **HW study91 b30: VERIFY 68,916 would-skips run anyway, 0 changed a byte of the object;**
    skips ~6,600/s, objects tick 5.40 -> 4.26 ms per tick at 1.4 GHz (-21%, ~-2 ms per tick at stock speed). Rest
    rejected: overlay animation (tag +0x34 and +0x44: 0x90710 every tick) ~1,500/s. archived obi ab (study build).
  - **Explored and rejected:** physics / biped / unit update rate (fixed 1/30 s: half speed); AI decision rate
    (0x14E1EA clears the actor's 0x21-dword output block right before 0x14B230 every tick: a skipped tick = no orders;
    keeping stale orders changes combat for ~0.2 ms/tick); exact light skip after an exact node-matrix skip (~650/s
    = ~3 ms/s, but needs per-object state against stale lights after a lossy skip and lights created / switched while
    at rest; reconnect order changes cluster light lists); the effects update runs per frame on real dt (particles
    are the lever already).
- **v2.15-telem83** (debug, running on the console) / release twin **`v2.15-gov10l`** (cave **99.8%** of 0x3F000 - next
  feature needs the C module slimmed first) = telem79 + gov10f (user 10-24 23:48: "the same tick work for ai, physics,
  ... the culling savings are so significant I want ... it can stay on as much as possible"). All suites OK.
  - **Tick study (TELEM: 63_tick_study.asm RDTSC thunks at the tick's 16 calls, the AI per-actor update + its 17
    calls, object_update's steps; archived tt read; tests/emu_tt.py).** HW b30 beach at 1.4 GHz, 30 ticks/s: tick 8-9 ms
    per tick = objects 5.1-6.0 (type updates 0x90950 2.0-2.4: bipeds dominate, ~40 bipeds mostly DRAWN 25-40+ units away;
    node matrices; rest ~1.5 unattributed inside 0x900E0), AI 1.5-2.2 (28 actors x 70-100 us, perception 0x156770 = half,
    35-45 us / actor: line-of-sight rays), effects 0.4-0.5 per frame. At stock speed (slow 187) x1.87: the tick alone is
    ~13-17 ms per tick, ~20 ms per frame at 20 fps. Biped / unit updates (physics, movement collision) are the biggest
    tick cost; they are NOT rate-reducible without changing gameplay (fixed 1/30 s physics: a skipped update = the unit
    moves at half speed) - next: study their internals (0x4C980 -> 0x4B9D0, 0x44AD0) for exact savings.
  - **AI PERCEPTION DETAIL (tick.c aip_*, CL_AI 0-4):** perception every 2nd..4th tick for actors whose unit is in a
    tick-detail class (unseen / far, staggered by actor index); CALL @0x14E1D7 -> aip_wrap (stdcall, xmm saved).
    HW: level 4 = perception 45 -> 25 us per actor update (-0.2..0.4 ms per tick native in b30). Meter aip_full[class].
  - **Governor gov10f:** (1) lossy levers jump to the SMALLEST significant level (the AI's level 1 only covers unseen
    >= 40 = ~0 while the battle is in view; 3-4 reach drawn far actors). (2) **Keep the culler:** CPU-bound, the lossy
    CPU levers go FIRST; a zero-visual CPU lever (culler, light clip) is shed only when the frame is PREDICTED to get
    significantly faster with all its remaining work gone (CPU - met vs GPU + met x gpu_pm) - unless the resolution
    lever can absorb the GPU (compound move). (3) GPU-bound: CPU work comes back whenever predicted faster (CPU + back vs
    GPU - back x gpu_pm), not only with the CPU < 85% of the limit. emu_perf U (culler kept, interpolation shed: off
    would be GPU-bound at 41 ms) / U2 (culler trade settles at the balance point) / T (AI jumps to 3).
  - **HW telem83 b30 at stock speed (dropship landing):** ip off + tick detail 3 + AI 3 taken first; the culler still
    went off when the CPU reached 40-43 ms (GPU 38-39 with it off): at that moment the stock CPU is simply over even
    without the culler (tick ~13 ms per tick there). Lighter moments (occ_ab): culler on = 25.3 fps vs off 21.7.
- **v2.15-telem79** (debug) / release twin **`v2.15-gov10k`** (release cave grown 0x3E000 ->
  0x3F000, 99.2% - the C module needs slimming before the next big feature) = telem77 + **gov10e: lossy levers only
  where they pay** (user 10-24 22:37: "work on lossy levers for adaptive quality mode, ensure all these lossy levers
  ... reduce when they actually would significantly help towards reaching the framerate, keep the governor making
  smart decisions to shape to fit the current workload of the frame"). All emulator suites OK (emu_perf new L / P /
  Q / Q2 / R / S / O + AQ-off; emu_nmx tick detail).
  - **Significance + room:** every lossy step (visual GPU levers, resolution, lossy CPU levers) needs an EFFECTIVE gain
    >= gov_sig = max(gov_sig_pct 2% of the target, gov_sig_def 5% of the deficit). Effective = min(estimate, what the
    frame can lose on that side before the other side or the aim (92%) limits it: gov_room; both sides over and within
    5%: half credit, the other side is next). Declines counted (gov_declined).
  - **Estimates:** GPU levers = linked phase x step share (radius: area of the next 1/8 step; specular: all of SPL;
    decals 25%; object detail 8%) x glr (learned observed / estimated GPU gain of judged probes, EMA 0.5, clamped
    0.1..2, drifting back to 1 at 1/64 per window). Resolution: gr_down only when max(predicted GPU, CPU) is a
    significant gain over the limit (no resolution loss when the CPU is the next limit). Lossy CPU levers = METERED:
    gov_cyc_ip (rdtsc around ip_tick / ip_begin / ip_end), gov_cyc_ptl (particles_update 0x10E7A0 via CALL @0x108FFC ->
    ptl_upd_wrap), tkd_full[class] (node-matrix cycles x the divisor in force).
  - **Lossy CPU levers (were the fixed CPU stage):** CL_IP (1, vcost 2), CL_PTL (4), CL_TL (4, TICK DETAIL) chosen by
    effective gain per visual cost, CPU-bound + over + ADAPTIVE QUALITY on (gov_allow bit 7, asm). Judged (undo if
    worse). Restored most visible first whenever the CPU has room for the step's remembered cost (CPU + cost <= 85%
    of the target) - under, OR GPU-bound with the CPU below the GPU after the step (HW telem78: GPU-bound 28 ms, CPU
    15 ms kept interpolation off for nothing). gov_cs_lv = sum of levels (telemetry nibble), gov_cs_held counter.
  - **TICK DETAIL (tick.c tkd_*):** animated bipeds / vehicles not drawn in the last 2 frames or far from camera 0:
    pose (0x8DDF0) every 2nd..4th tick, staggered by object index; on skipped ticks every node position + the bounds
    centre follow the object's position change. Classes / divisors per level (tkd_div): unseen >= 40 / 15-40 / 5-15,
    drawn >= 40 / 25-40; never within 5 units (player unit / vehicle) or other types. HW telem78 b30 battle (10
    bipeds): level 4 = biped 8.5 -> 5.0 ms/s, vehicle 3.2 -> 2.1 ms/s (~0.15 ms per tick); level-1 estimate ~26
    us/frame -> the governor DECLINES it there (as intended: small). Bigger with many distant AI (a30 / c10 / b40?).
  - **HW telem79 b30 (1.4 GHz):** slow 187 CPU-bound (CPU 38 / GPU 40 ms): culler + light clip shed, interpolation
    shed, particles (est 0.06-0.18 ms) and tick detail (0.03-0.06 ms) declined (sig 0.67 ms), visual levers 0.
    slow 100 GPU-bound (CPU 17 / GPU 27-29 ms): interpolation + CPU levers given back, ~30 fps, nothing lossy held.
  - Tools: archived gov watch (governor view every N s), nm_read.py (lossy estimates, tick detail counters).
- **v2.15-telem77** (debug) / release twin **`v2.15-gov10j`** (cave 99.1% of 0x3E000) =
  telem73 + **exact node-matrix skip** (tick.c, nmx_on 2 default) + tick study counters (TELEM: nm_wrap / nm_rwrap,
  archived nm read). emu_nmx / pbc / perf / interp / cbsp / telem all OK.
- **TICK STUDY (telem74-77, 10-24 night; user: "what is heavy about the game tick", "dynamic tick ... visible and close
  objects tick higher"):** battle profile: objects_update 0x900E0 15% of CPU work -> per object 0x8FB70: type update
  via the type table 0x1FCB78 (+0x30: biped 0x4C980 1.5%, unit 0x44AD0 1.3%, weapon 0xC0EA0, item 0xC5230, scenery
  0x8A750), node matrices 0x8DDF0 (~6% incl. its matrix chain at 0x8E3B3 / 0xB5B40), map reconnect 0x8D760 2.5%
  (only when flagged), attachments; AI 0x14A162 4.2%. Game time counts ticks (animation frames, fuses, AI timers):
  no global tick-rate change. HW timing (b30 beach, 1.4 GHz): 0x8DDF0 ~340 calls a tick = 1.2 ms/tick; SCENERY 255 a
  tick (12 ms/s) recomputing identical matrices, bipeds 26 a tick (20 ms/s); unseen objects 37% of the time (unseen
  >= 40 units 25%); map reconnect 89 a tick, 0.35 ms/tick.
  **Node-matrix skip (exact):** 0x8DDF0's inputs for objects without an animation graph (+0x7C == -1) and without
  tag overlay functions (tag +0x44 == -1): flags +4, position +0xC, forward / up +0x24..+0x3B, scale +0x60, +0x7C..
  +0x87, parent +0xCC / +0xD0 (+ the parent's node matrix). Same 64-bit input hash + bounds (+0x50..+0x5F) unchanged
  since its last computation -> CALL skipped. HW verify mode (nmx_on 1, always compute + compare): 380K
  would-skips, 0 mismatches, 0 outside writes. Skips ~7500/s (88% of scenery). Scenery 12.4 -> 6.2 ms/s, all
  node matrices 37.5 -> 26-31 ms/s (~0.6% of CPU at 1.4 GHz, ~1.1% at the slow-187 clock). The skip check itself
  is ~0.65 us (cache misses on 32-byte P3 lines; telem75's 84 B entries + output checksum cost ~1 us = no gain ->
  16 B entries, prefetch, bounds-only tripwire).
  **SSE candidates checked:** collision leaf 0x86F50 already uses SSE (Halo's own); AI LOS 0x1721B0 / 0x171AF0 /
  0x156770 are traversal / dispatch code with a handful of x87 ops - not compute-bound, SSE would not help.
  **Next (lossy, governor lever "tick detail"):** animated objects unseen and far (bipeds: half the matrix time):
  node matrices every 2nd / 3rd tick (interpolation blends across), map reconnect unchanged; then AI LOS time-slicing.
- **v2.15-telem73** (debug) / release twin **`v2.15-gov10i`** (release cave 0x3E000) = telem72 with the push-buffer
  JUMP replay **ON by default** (pbc_on 4, pbj_k 8). telem72 is running on the console (a10, pbc_on 4, slow 100).
- **GPU INDEX REPLAY (telem70-72, 10-24 night; user: "keep exploring GPU replay, anything in the sdk")** - JUMP-based
  replay of static index streams replacing the CALL design. Why JUMP: the NV2A's RETURN does not clear the subroutine
  state (HW telem68 mode 3; Cxbx-R XbPushBuffer.cpp "the RET command is broken at the hw level"; **XDK docs
  (sdk docs/xboxsdk_docs_full.tar.gz on the PC), Push-Buffer Resources: "The GPU has no CALL or GOSUB command, only
  JUMP, so the interrupt is used to patch the return-address JUMP"**; the docs' headline use is exactly ours, "rendering
  large static index lists" without the CPU index copy (XGCompileDrawIndexedVertices), with a warning of "significant
  GPU overhead" for the JUMP pair). The XDK's RunPushBuffer GPU half is in Halo's D3D: PGRAPH software-method handler
  0x18A630 -> 0x18A430 (methods 0x300-0x320 via NOP data), 0x308 / 0x30C -> 0x18A3B0 applies fixups, writes the return
  JUMP, (0x308) parks the return point in 0x324C with the state bit clear (bookkeeping for D3D's GET readers).
  Ours, without the per-use interrupt: each use patches its copy's end JUMP to its own return point (pbj_commit,
  before KickOff's sfence + PUT); a copy is reused only once the GPU has passed the previous use's return point (GET
  mapped to a linear position with D3D's lap lengths [dev+0x3E8]; an MMIO GET read costs ~1 us, so at most one per
  pbj_tint = 700K TSC cycles, plus the GET values D3D itself reads); up to pbj_k copies per stream, all busy = stock
  draw. D3D's 4 GET-outside-the-ring readers (0x18804A / 0x18807B / 0x18847F / 0x188539) -> pbj_getfix ->
  pbj_gpos_at(the GET D3D read): GPU inside a copy = that use's JUMP word in the ring. pbj_* C is general-regs-only (no
  xsave around it). Modes: 0 off, 2 record + lookup only, 4 replay, 5 staged test (JUMP to an empty copy and back).
  tests/emu_pbc.py: pusher walk of every draw == stock, reuse / busy / K / wrap / gpos / patched 0x188030, modes 2/5.
  **HW (1.4 GHz box, b30, slow 187, PAUSED = deterministic scene, A/B alternating x4):** mode 5 and 4 stable, no
  hangs, screenshots identical (b30 + a10 cutscene), map change fine. telem70: 130 replays/frame but div_hook 4.2% of
  work (pbj_gpos = MMIO GET reads 2.0%, xsave/xrest) = no net gain -> telem71/72 (GET read rate limit, D3D's GET reused,
  no xsave, K 8): ~240 replays / 117K indices a frame not copied, busy ~25/frame; draw path CPU (copy loop + D3D draw +
  div_hook) 0.86 -> 0.49 ms/frame; **fps paused 23.46 -> 24.21 (telem72 k4) and 26.30 -> 27.00 (k8): +2.5..3%** (part
  likely UMA bandwidth: 230 KB less copying per frame). pbj_k 4 vs 8: +1.2%; pbc_min 24 / 128 / 512: 23.6 / 24.0 /
  22.4 fps (24 vs 128 within noise; 512 worse). Unpaused battle A/B: too noisy to resolve. Remaining overhead:
  div_hook ~1 us per draw (pbj_free's cold copy records) - next target if this path matters.
  **Cross-frame world replay (user 10-24 21:38) - sized, NOT built:** b30 battle profile (telem72, slow 187, pbc_on 4,
  3 x 6 s): structure_render_pass + its D3D work < 1.3% of CPU work, BSP visibility 0x53630 tree 2.6%, our BSP culler
  (occ_bsp_range) 5.7%, objects (0x5B190) 7.6%, render_window total 11%; the battle's CPU is the tick (main_game
  ~21%, 0x8FB70 14%, collision). BSP passes copy ~40K per-frame pool indices (0xD02xxxxx, rebuilt every frame from
  visibility). A cross-frame world replay would need: visible set unchanged (still computed every frame), VS camera /
  fog constant fixups, D3D shadow-state resync after the JUMP - for <= ~1-2% of CPU. Better targets: culler temporal
  reuse, object / tick work.
  Tools: archived pbj read (counters, PFIFO regs, pokes), archived ab quick (fps + governor CPU / GPU ms A/B),
  archived prof ab2 (short profile A/B within one 170 s shell call).
- **Earlier HW facts (CALL design, telem66-69):** telem66 hard lock = pool above the 64 MB push-buffer DMA object
  (KickOff masks PUT with 0x3FFFFFF) -> allocate with highest 0x03FFAFFF. Mode 2 (CPU side) fine: b30 125 streams /
  104 KB recorded. Mode 3 (CALL to a lone RETURN): game thread blocked at the next CALL (0x324C still active), kernel
  alive, erelaunch recovered. The copy loop is not prefetch-bound (telem69 pf_loop 0x40 / 0x180 / 0x300 = 4.01 / 4.04 /
  3.98% of work): memory bandwidth under GPU contention, only not copying helps. g_pf_dist 0x40.
- **v2.15-telem65** (debug) — ran on the console 10-24 ~18:55 = telem63 + gov10c CPU-stage judging (undo a
  step only when measurably worse) + object detail lever OFF by default (gov_odt_en). Release twin `v2.15-gov10f`.
- **HW results 10-24 evening (telem63-65, 1.4 GHz box):**
  - Collision self-test (b30): 350 rays + 350 spheres through 0x88E90 / 0x88110, x87 vs SSE: **0 mismatches**; the
    console's x87 control word is **0x27F (53-bit double precision)**. A/B profile (slow 187): 0x88B80 + cbsp_node
    1.06% -> 0.86% of all samples, 0x87EA0 + cbsp_sph unchanged -> **~0.2% of frame time**: these traversals are
    memory-bound (BSP nodes / planes), not compare-bound. Kept on (identical, harmless) - not a real win.
  - Draw counts (dc_read, b30 battle 720p, per frame): OBJ 229 indexed draws / 86K indices, FLR 60 / 30K, BSP passes
    (BSP1 + SHD + P2 + P4 + P6) ~66 / ~40K, SKY 8, TR1/TR2 21; total ~384 draws, 159K indices = 311 KB copied into the
    push buffer per frame. Objects dominate; a BSP push-buffer replay would save < 1/4 of the index copying here.
  - CPU stage (telem63, unjudged; b30 slow 187, dynres on): cs off 24.46 / 23.61 fps, CPU 34.3 / 35.2 ms; cs on
    26.17 / 25.34 fps, CPU 30.9 / 31.5 ms = **+7% fps, -10% CPU** - at level 5 (interp off + particles 1/4) for the
    whole battle (never under the target -> no restore). telem64 (kept only if > 2% and 2 sigma better): nearly every
    step undone (single steps < stock-CPU noise) -> no gain (cs on 21.8 / 23.2 vs off 23.7 / 22.2). telem65: undo only
    when measurably worse (as the zero-cost CPU levers).
  - Object detail lever (telem63, native speed, fixed 720p, GPU-bound b30, AQ on vs off): the governor kept levels 2-4
    but GPU 30.8-30.9 ms either way, fps the same in an AQ-on run that stayed at 0 -> **no measurable gain** in b30
    (the OBJ phase is not triangle-bound) -> off by default (gov_odt_en 0), like the shadow LOD it replaced.
- **10-24 17:55 HW: telem63 self-test crashed + hard-locked the console again** (crash in 0x8814A, result ptr ESI = 0):
  cbsp_scall passed the result buffer as an "m" operand read AFTER three pushes -> esp-relative operand off by 12.
  The emulator missed it because both runs wrote to the same wrong place and compared equal. Fixed (all inputs in
  registers, absolute call target; self-test now flags cbsp_err 3 / 4 when a result buffer is never written).
  Rule for inline asm that pushes: no "m"/"g" operands at all. Rebuilt telem63 (sha 440230e4) is on the PC.
- **v2.15-telem63** (debug, built + emulator-tested, unpacked on the PC) = telem62 + OBJECT DETAIL lever
  (lever 6, below). **Deploy this one** (it supersedes 61/62); release twin `v2.15-gov10d` (cave 99.0%).
- **v2.15-telem62** (debug, built + emulator-tested, unpacked on the PC, NOT on HW yet) = telem61 + gov10 CPU STAGE
  (below-30 interpolation shed + particle thinning, section below). `v2.15-gov10c` = release with everything
  (cave 99.0% of 0x3D000), emulator-tested. **Deploy this one when the console is back** (deploy telem62, START,
  load b30, `cbsp_test.py builds/v2.15-telem62.syms 500` once, then A/B profiles: cbsp_sse, gov_cs_en).
- **v2.15-telem61** (debug, built + emulator-tested, staged on the PC, NOT on HW yet) = telem59 + SSE collision
  BSP node tests (cbsp, below) + the on-console collision self-test. **The console hard-locked 10-24 15:43 on telem60**
  (needs a power cycle): telem60's self-test call wrapper declared ECX/EDX as inputs although the called game
  function clobbers them -> crash -> autorecover relaunched -> my script poked the next test into the fresh
  instance (on the ui map) -> second crash = hard lock. Fixed (outputs "+c"/"+d"; the test refuses without a running
  game; `archived cbsp test` refuses unless the console runs that build in a game map). Lesson: scripts that poke
  test triggers must re-check build / map / presents between steps (a relaunch looks like 'ok').
- **v2.15-telem59** (debug) — ran on the 1.4 GHz box 10-24 afternoon = telem55 + gov10 CPU work (section below):
  sampling profiler with stack scan, decal box cache + stacking grid, lazy / seen-only interpolation, 16-byte interp
  copies. Release cave grown 0x3C000 -> 0x3D000 (C module was full; `v2.15-gov10b` = release with all of it incl.
  cbsp, 98.8% full, emulator-tested, not on HW). telem56-58 = steps of the same work.
- **v2.15-telem45** (debug) — **running on the 1.4 GHz box as D:\dev.xbe (10-24 02:27)**, agent-22. = telem39 +
  gov_policy 1 default, AQ-off resolution fix, telemetry v3 (7 levers), shadow LOD lever (off: gov_shd_en 0),
  visible-lever chain, lever_left ignores penalized levers, bn wait rule (GPU >= 95% of CPU), render-to-temp ON by
  default with the zoom veto (hy_zoomed), mbench (cmd 17). g_tile_tmp still 0 (tiling only at a reset allocation;
  never tested as a default -> attended test first).
- Matrix tip: the FIRST combo after a deploy captures garbage (GPU 0 / 100% at target) -> start with a 'warmup' combo.
- **v2.14-gov6** (release) — `builds/v2.14-gov6.xbe`, sha `bb5080dd`, cave 0x39F38 / 0x3C000. HW (user,
  10-22): runs, better than gov5 on the stock box; **governor still needs tuning**. (Rebuilding the release with the
  cloud's gcc 13 gives a different but equivalent cave, sha `6d1ad259`; archived RE 2 "Reproducibility".)
- **v2.15-telem19** (debug, built + emulator-tested, not deployed) = telem18 + peeks / pokes check every page with
  MmIsAddressValid (a dump of unmapped 0x80049000 crashed the stock box 10-23 18:45).
- **v2.15-telem18** (debug) — **running on the console as `D:\dev.xbe`** (10-23 17:08) = telem16 + telemetry's own
  CPU measured per frame (TLR_CPU cost_us; HW: **0.021 ms/frame**) and only it booked as a wait (telem1-16 also hid
  the governor's CPU) + `get` without the size query (HW: NtQueryInformationFile size came back 0) + absolute
  playback ('Y' '@file': starts at the recording's own game tick; `bench` uses it + the virtual pad).
  **HW: the user's b30 beach recording (mod\recordings\b30_beach_rec0000.inp = console D:\rec0000.inp, 2943
  samples, ticks 1191-3273 = 109 s after the intro) replayed end to end with `bench map=b30 rec=rec0000.inp`:**
  fight CPU 15.3 ms mean, first 10 s 22.7 ms (the CPU hotspot), GPU 29.8 ms, 27.3 fps at 1.4 GHz native.
- **Replay drift (HW 10-23):** the b30 replay walked into a wall: pad recordings are per input read (= per rendered
  frame) and Halo integrates look / move per frame (stick x dt), so a different frame timing on replay = different
  aim -> divergence. Next: record / inject at the TICK level (the player-control state the simulation consumes:
  desired yaw / pitch, throttle, action flags) - deterministic and portable across boxes / slow-down modes.
  RE so far: pad struct 0x276A5C + p*0x28: +0 analog[8], +0x10.. button ticks, +0x20/+0x22/+0x24/+0x26 thumbs
  (dead-zoned, written at 0xE3AA0-0xE3BA7); [0x276A48] set -> the neutral pad 0x276AFC is read instead.
  Input abstraction ~0xE40F8-0xE4711 reads the thumbs, per-player config 0x2E45A0 + p*0x18 (button map bytes,
  0x2E45B4 word, 0x2E45B6/B7 bytes -> 0xE3D60; defaults written 0xE402B..0xE40E0 incl. floats 120 / 60);
  where its yaw / pitch output lands (player control globals; string '?player control globals' at 0x22E99B has no
  direct xref) is still open. User plays with **inverted Y**: levels loaded with map_name use the default profile
  config (not inverted) - find the invert flag in that config and add an agent / ini switch.
- Stock box (lightly overclocked, < 800 MHz): 192.168.12.215 (DHCP) - user FTPs dev.xbe there on request; switch
  `console_ip` in agent\config.json (+ reload_config), run the same sweep + bench = the ground truth for memcyc.
- **v2.15-telem16** (debug) = telem15 +
  virtual controller 1 (`vpad on=true`), rumble off by default (`rumble on=true`), PC input (`press buttons=START,A`),
  port I/O (`io port= size= [val=]`), and the slow-down mode-0 fix (pending busy carried to lim_wrap).
  vpad / press / rumble-off NOT yet verified on HW.
- **v2.15-telem15** (debug) — `builds/v2.15-telem15.xbe`, **running on the console as `D:\dev.xbe`** (deployed by the
  agent; default.xbe there is still telem11 = the power-cycle fallback). Debug caves 0x50000 (build.py `--telem`
  default; release 0x3C000). = gov6 + telemetry + the working network path + upload / kexec / map load / peek /
  poke / screenshot / reboot + input record / playback (telem12) + **burn-point CPU slow-down with PMC model
  (telem13)** + **emergency channel in the RX DPC** (telem13: eping / epeek / ereset work with the game thread hung)
  + **crash report over the link** (telem14: crash_filter sends its text before the file write) + **the font fix**.
  HW 10-23 (1.4 GHz box), all driven from Claude's shell: deploy_net (2.8 MB / 24 s + ~15 s kexec), load_map,
  capture, level -> level map switches (after the fix), crash report received.
- **v2.14-gov7** (release candidate, built, NOT on HW) = gov6 + the font fix only.
- **Font-cache crash (fixed in telem15 / gov7, affects every earlier build incl. the release):** the stats overlay
  cached `ui\small_ui` per map keyed on the tag-array pointer, which is identical for all SP maps -> any level ->
  level switch with the overlay on drew with the previous map's font datum -> NULL glyph table -> access violation
  at 0x4FB9D (from st_text) -> hard freeze; the crash filter then hung writing D:\crash.log (0 bytes). Fix:
  ui_map_load_hook zeroes st_font_map after every load. Likely BUGS #5 / #6.
  History of the link: telem1-9 secure system-link wrapper; telem10 sendto refuses our datagrams; telem11+ frames
  built by us and queued on XNet's NIC TX queue (`tl_raw_send`), sockets only receive.
- Ini: same keys as gov2; `cpu_slow=<percent>` (telem builds).
