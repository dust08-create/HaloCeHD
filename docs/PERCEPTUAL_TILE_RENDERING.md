# Perceptual Tile Rendering: Hi-Z Color Pyramid, VRS, Anchor Reprojection & 2× FIR TAA

**Status:** Preliminary Living Architecture Design (Owner-ratified direction, `2026-12-26`)
**Tracking Issues:** `#1261` (GPU Hi-Z pyramid & perceptual tile extension), `#299` (NV2A CPU↔GPU feedback & depth tricks), `#216` (GEAA contrast skip), `#1297` (`ENVM`/`WLDN` pass optimizations), `#1298` (offscreen soft FX), `#147`/`#1004` (planar reflections)
**Owners:** `culler` (`src/occ_hyb.c`), `governor` (`src/gov.c`), `geaa` (`src/seam*.c`), `gpu` (`src/gpu_arena.c`, `src/gpu_rs.c`)

---

## 1. Design Goal & Full Motion-Spectrum Model

Halo CE on Xbox NV2A (720p, `6.4 GB/s` peak UMA DDR, no hardware VRS, no early-stencil, 4 TMUs/register combiners) is fill-rate and memory-bandwidth bound in heavy combat (`c40_battle` ~65 ms GPU) and static high-detail vistas. Global quality reductions hurt visual quality most when the player is **standing still** looking closely at the scene.

This architecture extends the existing `32×18` (`8×8`-texel) GPU Hi-Z depth pyramid (`#1261`) with a **`32×18` 16-bit (`LIN_R5G6B5`) color/luma/contrast/velocity pyramid** read back to the CPU on Frame `N+1` (`1,152 B` total, `< 0.03 ms` CPU). That single tiny tile grid drives **four complementary, zero-drift operating regimes across the entire motion spectrum**:

| Camera / Tile Regime | Active Technique | GEAA State | Visual Impact | Primary Saving |
| :--- | :--- | :--- | :--- | :--- |
| **Still / Frozen + High-Contrast Edge** | **2× Non-Recursive FIR TAA** (`0.5 Raw(N) + 0.5 Raw(N-1)`, `±0.25 px` jitter) | **OFF** (superseded by 2× temporal SSAA) | **Positive** (sharper than GEAA; fixes alpha-test/spec shimmer; 0 ghosting) | Cuts GEAA CPU + GPU on all static edges |
| **Still / Frozen + Low-Contrast Interior** | **Anchor-Frame `Z = 0.0` Early-Z Reprojection** (`1:1` exact reuse, rolling `1/4` refresh) | **OFF** | **0 / 5** (exact `1:1` texels; 0 resampling blur) | Skips ~50–75% of world shading via Early-Z |
| **Slow / Medium Pan (Skybox & Distant Low-Parallax)** | **Anchor-Frame `Z = 0.0` Early-Z Reprojection** directly from `Raw_Anchor` (`M_anchor * inv(M_curr)`) | **OFF** | **~0.5 / 5** (max 1 bilinear tap ever; 0 cumulative blur) | Skips skybox & far-terrain/wall shading across multi-frame holds |
| **Dynamic / Moving High-Contrast Edges** | Fresh `100% Raw(N)` render | **ON (ONLY here)** | **0 / 5** (zero ghosting on enemies/weapons/FX) | GEAA shrinks to a small screen subset |
| **Fast Camera Pan / Dark / Low-Contrast Tiles** | **Tile-Aware Governor / Perceptual VRS** (AF drop, `MIPMAPLODBIAS` ramp, mesh LOD bias, detail/bump/shadow skip) | **OFF** | **~0.5–1 / 5** (hidden by motion / darkness / fog) | Massive TMU/DRAM/pixel-shader reduction during turns & shadows |

---

## 2. Preempt-Queue `32×18` Color/Luma/Contrast/Velocity Pyramid (`#1261`)

### 2.1 GPU 1-Pass `2×2` Min/Max/Avg Downsample (`< 0.03 ms` GPU, `1,152 B` CPU Readback)
- **Why not plain bilinear alone?** Plain box-filter downsampling averages high-frequency checkerboards to mid-gray, destroying contrast information.
- **NV2A 1-pass solution (pre-Present GPU preempt slot S15 in `src/occ_hyb.c:hyb_present`):**
  1. Hardware bilinear downsample finished Frame `N` backbuffer -> `64×36` (already cheap or aliased in scratch) and run one tiny **`32×18` (`576`-pixel, `< 0.005 ms`)** 4-TMU draw call sampling the `2×2` taps of `64×36` and packing directly into **`LIN_R5G6B5` (pitch `64 B`, `1,152 B` total)**:
     - **R (5 bits):** `luma_max` — conservative max brightness (drives dark-tile skips and whole-scene `GLOW` bloom gate).
     - **G (6 bits):** `contrast = luma_max - luma_min` — true local tile contrast (preserved across downsampling; drives GEAA skip and mip bias).
     - **B (5 bits):** `luma_avg` — mean luma for Frame `N` vs Frame `N-1` temporal delta.
  2. CPU reads **only `1,152 bytes` (`36` PIII cache lines)** after the existing `hy_z_fence` retires (zero GPU stall) — **the CPU never reads `1280×720`, `256×144`, or `64×36` color.**

### 2.2 Dual Velocity Estimator (`< 0.03 ms` CPU, PIII MMX / Scalar SSE1)
Combining two cheap estimators catches **both** camera rotation/translation (even on flat untextured walls) **and** moving objects/explosions/flashes (even when the camera is stationary):
1. **Analytical Camera Reprojection Velocity (`~576` ops, `< 0.015 ms`):** Using `CAM_POS` (`0x2FC6C8`), `CAM_FWD` (`0x2FC6D4`) delta `(d_yaw, d_pitch, d_pos)` and the `32×18` Hi-Z `z_min` depth tile: `vel_cam = |d_yaw|*K_rot + |d_pitch|*K_rot + (|d_pos|*K_tr) / z_min`.
2. **Temporal `R5G6B5` Color Delta (`< 0.01 ms`, PIII MMX `psadbw`):** Compare `vrs_col[N & 1]` vs `vrs_col[(N-1) & 1]` (`1,152 B` ping-pong cached RAM) using MMX `psrlw` / `pand` / `packuswb` / `psadbw` with a single `HY_EMMS()`.
3. Combined per-tile motion: `tile.vel = max(vel_cam, d_luma)`.

### 2.3 Coarse Early-Out Min/Max Pyramid (`32×18 -> 16×9 -> 8×5 -> 4×3`, `~3 KB` L1-Resident)
Identical to Hi-Z depth early-out, CPU builds 3 coarse mip levels (`576 + 144 + 40 + 12 = 772` entries total, `< 0.005 ms`):
- **`max(luma_max)`** — 1 read immediately answers *"is this entire cluster / shadow receiver in darkness?"*
- **`max(contrast)`** — 1 read immediately answers *"is this entire region low-contrast?"*
- **`min(velocity)`** — 1 read immediately answers *"is this entire cluster moving fast enough to push mips/AF/LOD?"*
- **`reproj_and` / `dirty_or` bitmasks** — 1 bitmask check skips whole `4×4` tile blocks when dirtied by objects or parallax edges.

Large BSP clusters and objects query the coarsest level covering their projected screen bbox (`1–4` L1 reads) and drill down only when mixed.

---

## 3. Tile-Aware Governor Weighting & Perceptual VRS Levers (`gov.c`)

All VRS knobs register as standardized `gov.c` levers (or tile-weighted offsets on existing levers) obeying `docs/CONTRACT_CARD.md`.

### 3.1 Ranked 9-Pass Perceptual Tile-LOD Catalog
| Rank | Pass & Verified XBE Hook | Built-in LOD / Lever | Tile Trigger | Est. Saving | Visual Impact (0–5) |
|---:| :--- | :--- | :--- | :--- | :--- |
| 1 | `ENVM` (`0x758E0`) | Drop AF/trilinear -> bilinear + `+0.5..+2.0` `MIPMAPLODBIAS`; skip Stage 1/2 detail | `vel > T_v` or `contrast < T_c` | `1.5–4.0 ms` GPU | `0.5–1` |
| 2 | `P4 REFL` (`0x75C10`) / `P1 SPLM` (`0x769D0`) | Bump -> flat cubemap (`GL_WLDN` path) or skip specular lightmap | `luma_max < T_dark` or `vel > T_v` | `1.0–3.5 ms` GPU | `1` (vs `4/5` globally!) |
| 3 | `GEAA` (`#216` contrast skip list) | Skip edge extrusion on tile bbox | `contrast < T_c`, `vel > T_v`, or **TAA-active** | `0.8–2.0 ms` GPU + `0.3 ms` CPU | `0.5` |
| 4 | `SHD` (`0x5B4A0`, `0x6A630`, `shd_batch.c`) | Skip shadow caster if receiver sits in already-dark tiles; skip 4-tap blur (`0x6A630`) on fast tiles | `luma_max < T_dark` / `vel > T_v` | `0.8–2.5 ms` GPU | `1` |
| 5 | `OBJ` (`render_model` `0xA26B0`) | Bias stock 5-rung mesh LOD (`superhigh..superlow`) radius; skip bump/detail | `vel > T_v` or peripheral dark tile | `0.6–1.8 ms` GPU + `0.4 ms` CPU | `1–1.5` |
| 6 | `SPEC` (`0x93DD0`) / `LGT` (`0x76D80`) | Skip specular highlight draw or tighten omni light radius | `luma_max < T_dark`, `> T_sat`, or `vel > T_v` | `0.5–1.5 ms` GPU | `1` |
| 7 | `DEC2` (`0x7C200`) | Raise screen-size cull floor & cap stacking depth per tile | `vel > T_v` or `luma_max < T_dark` | `0.3–1.0 ms` GPU | `0.5–1` |
| 8 | `FX` (`particles_render` `0x59D80`, `GLOW`) | Gate entire `GLOW` pass when scene `max(luma_max) < T_bloom`; raise min particle px diameter (`0x5A430`) | `max_luma < T_bloom` / `vel > T_v` | `0.4–1.2 ms` GPU | `0.5–1.5` |
| 9 | `WLD1` (`0x54740` / `0x77FE0`) | Push `+1` mip bias / skip bump/detail on fast-panning opaque world | `vel > T_v_high` | `0.4–1.0 ms` GPU | `1.5–2` |

### 3.2 Seam & Pop Prevention Rules (Mandatory)
1. **Conservative min-over-bbox:** Every BSP cluster or object takes the *least aggressive* degradation among the tiles its projected bbox covers — a bright/static corner of a large wall never blurs because its far corner is dark.
2. **Continuous mip bias ramp:** Step `MIPMAPLODBIAS` smoothly in `0.25`-unit increments as a function of tile velocity/luma rather than hard snapping.
3. **Temporal hysteresis:** Fast attack (degrade within 1 frame of fast motion) + smooth 4–6 frame fade-back when camera stops turning so detail restores seamlessly without popping.

---

## 4. Anchor-Frame Non-Recursive Early-Z Reprojection (Zero Cumulative Blur)

### 4.1 Why Anchor-Frame Reprojection Eliminates Cumulative Error
Cumulative blur only happens when resampling an already-resampled image (`bilinear(bilinear(bilinear(...)))`). Reprojecting **directly from an unblended `Raw_Anchor` frame** (`M_anchor * inv(M_curr)`) guarantees every reprojected pixel is **always at most 1 single bilinear tap away from a fresh render**, regardless of hold length:
- **Frozen / Still Camera (`delta_cam == 0`):** Exact `1:1` texel copy has **zero resampling blur**. Static interior tiles can be held across multiple frames (e.g., rolling `1/4`-tile refresh per frame = **~75% world shading skipped**) while dynamic objects, lighting changes, FP weapon, and HUD render at full 60 FPS on top.
- **Slow Pans (Skybox & Distant Low-Parallax Tiles):** Skybox and far background tiles (identified by Hi-Z depth) reproject cleanly from `Raw_Anchor` across multiple frames using sub-pixel bilinear UV reprojection until cumulative rotation, parallax, or age exceeds a tunable threshold, then refresh into the anchor.

### 4.2 NV2A `Z = 0.0` Early-Z Masking (Zero Invasive Per-Pass Hooks)
Because NV2A has **Early-Z** (and no early-stencil):
1. At frame start (before Halo's `WLD1`..`FX` world render loop), for every tile cleared for reprojection, draw its `Raw_Anchor` reprojected quad into `Color` **AND stamp `Z = 0.0`** into `D24S8`.
2. When Halo's normal world render loop (`WLD1`, `ENVM`, `DEC2`, `SPEC`, `P1..P6`, `OBJ`, `FX`) executes immediately after, **NV2A Early-Z rejects every pixel in every reprojected tile automatically** with zero per-pass shader rewrites.
3. Halo clears depth before rendering the **first-person weapon and HUD**, so FP weapon and HUD always render fresh at full 60 FPS on top.

### 4.3 Disocclusion & Ghosting Guard Band (Mandatory)
A tile (plus its **1-tile 4-neighbor guard band**) is forced **dirty (fresh render)** whenever ANY of the following holds:
- Touched by any dynamic object's previous-frame OR current-frame screen bbox (`occ_objects`),
- Touched by the previous-frame OR current-frame FP weapon silhouette,
- Adjacent-tile Hi-Z depth jump exceeds the parallax discontinuity threshold (foreground/background silhouette edge),
- Temporal `psadbw` color delta exceeds the lighting/animation threshold (gunfire, animated shaders, flickering lights, water).

---

## 5. Conservative Zero-Ghosting 2× FIR Temporal AA & Per-Tile GEAA Handoff

- **Zero-Drift 2-Tap FIR Blend:** Apply alternating 2-frame sub-pixel projection jitter `(-0.25, -0.25) <-> (+0.25, +0.25)` on static scenes and blend **`0.5 * Raw(N) + 0.5 * Reproj(Raw(N-1))`** on output. Because `Raw(N-1)` is **never** itself blended or reprojected, **cumulative error is strictly zero**, worst-case sample age is **1 frame (`16.6 ms`)**, and NV2A does **not** need an expensive 9-tap YCoCg neighborhood clamp.
- **Strict 4-Condition Zero-Ghosting Gate:** Enable 2× FIR TAA **only** on static high-contrast tiles passing (1) near-zero camera motion, (2) tight `psadbw` temporal color delta, (3) zero previous/current dynamic object or FP weapon overlap (+ 1-tile guard band), and (4) zero Hi-Z depth discontinuity. Any failing tile outputs **`100% Raw(N)`** -> **zero ghosting possible.**
- **Per-Tile GEAA Handoff:** Turn **GEAA OFF** on every tile covered by 2× FIR TAA (and on low-contrast / fast-pan tiles). GEAA runs **only** on dynamic/moving high-contrast edges — cutting GEAA CPU/GPU work dramatically while upgrading static edges to full 2× temporal supersampling.

---

## 6. Memory Architecture & Triple-Buffering Flip-Stall Preservation (`0 B` Default)

| Mode / Console | Buffer Strategy | Extra RAM | Flip-Stall Risk |
| :--- | :--- | ---: | :--- |
| **1-Frame FIR TAA (All Consoles, 720p Non-AA)** | Read `BB[(n-1) % 3]` directly from Halo's existing 3-deep `NV_PGRAPH_SURFACE` flip ring (`0x188D70`) while rendering `BB[n % 3]` | **`0 B`** | **Zero** (keeps full 3-deep triple buffering!) |
| **Multi-Frame `Raw_Anchor` — Zero-RAM Flip-Ring Pin** | On still/slow views (where reprojection cuts 40–75% GPU fill well below vblank), pin 1 of the 3 backbuffers as `BB_anchor` and ping-pong the other 2 (`BB_a <-> BB_b`). Rolling single-tile refreshes overwrite just that `40×40` tile (`6.4 KB` 2D blit) into `BB_anchor` in the pre-Present preempt pass. **Instantly unpin back to full 3-deep triple buffering** whenever motion or near-vblank load rises. | **`0 B`** | **Zero where pacing matters** (auto-unpins under load) |
| **Multi-Frame `Raw_Anchor` — 128 MB Elastic Anchor (Optional)** | Elastic `MEM_PROFILE_CONTINUOUS` `R5G6B5` anchor (`1.76 MiB` at 720p, `min = 0 B`, auto-shrunk to `0 B` under pressure or on 64 MB consoles) for simultaneous 3-deep triple buffering + multi-frame anchor. | **`0..1.76 MiB`** (elastic) | **Zero** |
| **Color Hi-Z / Perceptual Tile Grid** | `vrs_col[2]` (`32×18` `LIN_R5G6B5` = `2,304 B`) + `vrs_tiles` + coarse pyramid (`~3 KB` BSS) | **`~5.3 KB`** | N/A |

*Note: MSAA modes are 128 MB-only; 64 MB consoles automatically operate on the `0 B` flip-ring path without special-case branches via the Memory Manager.*

---

## 7. Companion NV2A Depth & Pass Decisions (Locked `2026-12-26`)

1. **Keep `D24S8` for main scene depth (`#299`):**
   - `F16` (`e4m12`) is **NO-GO** for main depth: forward Z collapses to 12 bits over `[0.5, 1.0]`, and even Reverse-Z (`~2.4 cm` step at 100 m) is tight for decals/coplanar BSP surfaces while dropping the 8-bit hardware stencil used by 5 live modes in `0x7F210`.
   - Near-16 / Far-24 dual depth buffers are **NO-GO**: `+1.84 MiB` extra RAM, mid-frame `PGRAPH`/`PFB_TILE` flush, and straddling BSP triangles drawn twice.
   - `DOT_ZW` Depth-as-MRT on `P1+P4` is **NO-GO**: `P4 REFL` saturates all 4 TMUs and `DOT_ZW` disables Early-Z / Z-compression.
   - **Viable `#299` depth prototype:** Dirty-bbox 16px-aligned sub-rect `NV09F_IMAGE_BLIT` `D24S8` save/restore (`~0.80 ms` @ 25% screen vs `~3.20 ms` full 720p, `0 B` net RAM via `gpu_arena.c` `< 64 MiB` `PFB_TILE` limit `0x181C90`).
2. **Zero-Loss Pass Wins Shipped First:**
   - **`#1297` S5:** Eliminate BSP `P2 RMASK` (`0x75780`) on standard `base_map.alpha` shaders (verified `0x769D0` `P1 SPLM` is already RGB-only `0x00010101`; only mask `DEC2` `0x7C200` and `SPEC` `0x93DD0` to RGB-only).
   - **`#1316`:** Skip BSP Pass 6 atmospheric/planar fog (`0x74D10`) when `0x2FC8B8 <= 0.0f && 0x2FC8E4 <= 0.0f`.
   - **`#1298`:** Half-res (`640×360`) additive particles aliased over existing `gpu_arena.c` `AR_Q` (`921.6 KB` = `0 B` net RAM).
   - **`#147` / `#1004`:** `R5G6B5` + `D3DRS_DITHERENABLE` + free hardware bilinear composite on planar reflections (folded into `#1004` full planar-reflection redesign).

---

## 8. Staged Implementation & Verification Roadmap

Every slice starts behind a `#ifdef TELEM` A/B toggle (`0` release bytes), proves visual quality via paired Xbox 1.6 screenshots + owner sign-off, and passes 4-scene ABBA + 100% `--cov-branch` before promoting to release:

- **Slice 1 (`#1261` S2 — Telemetry & Tile Grid):** Pre-Present S15 `32×18` `2×2` min/max/avg `LIN_R5G6B5` downsample + N+1 CPU MMX `psadbw` + camera reprojection velocity + coarse `16×9/8×5/4×3` pyramid (`< 0.06 ms` total budget).
- **Slice 2 (`#1261` S3 — Top-3 Perceptual VRS Levers):** Per-cluster `ENVM` `MIPMAPLODBIAS`/AF ramp, `P4 REFL` dark/fast flat-cubemap fallback, `#216` GEAA contrast/velocity skip, and `GLOW` scene-max-luma gate.
- **Slice 3 (`#1261` S4 — 2× Non-Recursive FIR TAA + GEAA Handoff):** `0 B` triple-buffer `BB[(n-1)%3]` `50/50` blend with 4-condition zero-ghosting gate + automatic GEAA disable on TAA tiles.
- **Slice 4 (`#1261` S5 — Anchor-Frame `Z = 0.0` Early-Z Reprojection):** Still/slow-pan `Raw_Anchor` bilinear quad + `Z = 0.0` Early-Z mask + 1-tile dynamic/parallax guard band + rolling preempt-pass tile refresh & auto-unpin to 3-deep triple buffering under load.
- **Slice 5 (`#1261` S6 — Remaining Catalog & Governor Integration):** Model 5-rung LOD bias (`0xA26B0`), dark-tile shadow caster skip (`0x5B4A0`), and unified tile-aware governor weighting in `src/gov.c`.
