# Halo720 Backbone v2 & Feature Roadmap (Owner-Locked 2026-12-27)

Authoritative, compaction-proof specification of the locked execution order and architecture ratified by the owner on `2026-12-27` after `#1189` (Field-Rendered `1080i`, `1f7d9e307`) merged into `main`.

## Locked Execution Sequence

| Order | Step | Canonical Issues | Scope & Exit Criteria |
| :---: | :--- | :--- | :--- |
| **0** | **Governance & Enforcement (Zero-XBE)** | `#1153`, `#1378`, `#1383` | Persist `docs/CONTRACT_CARD.md` + this roadmap; harden `tools/h7` (`bb-memory` Optimality Ladder, fake-`mem_need` ban, raw-allocator ban, static `.bss` guard, `waive \S+` regex, `playtest-ok` console merge gate, `PUSH_HDR(0x032C)` stencil check); land `#1383` `tools/xbx` ratchet trims. Zero Xbox playtest needed. |
| **1** | **Profiler Live Intra-Frame Cursor** | `#1390` | Small surgical extension to `src/pf.c` / `src/pf_contract.h`: `pf_intra_snap()` exposing exact Frame `N` elapsed CPU µs, exact `N-1` per-pass CPU/GPU breakdown, and `N+1` CPU submit-lead (`gpu_n1_end - cpu_submit + queue_n1_preempt`). |
| **2** | **OXOS C Memory Manager v2 + Full-RAM Migration** | `#1380` *(folds `#1379`; links `#1295`/`#1312`, `#228`, `#800`, `#1292`, `#1306`)* | Reusable OXOS Ring-0 C module (`oxos/kernel/modules/mm_v2/`, zero syscall trap, reusable across future Xbox titles) + thin Halo contract bridge (`src/memory.c`). O(1) TLSF + `< 64 MiB` contiguous DMA buddy/compactor + `4–16 KiB` reserve greedy inflator + Linux-style synchronous direct reclaim + `Z_LRU` disk slab + pluggable `mm_page_backend_ops_t` (`#1295`/`#1312` `WKdm-P3` zram/zswap + KSM idle dedup). Account for **100% of physical RAM (`0 B` unaccounted)** — kernel, GPU/NV2A, audio, Halo fixed/stack (`#800`), mod — then painstakingly migrate every mod and stock Halo allocation (`#228`, `#800`, `#1292`, `#1306`) through the **3-Stage Sign-Off Funnel**. |
| **3** | **Governor v2 Clean-Sheet Dual-Horizon Controller** | `#1387` | Replace ~1,980 lines of ad-hoc state machines in `src/gov.c` while preserving **100% of calibrated `lr_tab[]` CPU/GPU knobs, step curves, and owner `(v, g)` visual/gameplay impact weights**. Dual-horizon: (a) 3-frame rolling median inter-frame Asymmetric-Deadband PI + anti-windup + marginal-utility knob picker; (b) 5-checkpoint exact-`N-1`/elapsed-`N` intra-frame remaining-budget trimmer (`POST_TICK`, `POST_CULL`, `POST_OBJ`, `POST_BSP1`, `POST_LGT`); (c) `N+1` CPU deadline tracking; (d) dynamic Memory v2 priority tug-of-war (`keep_score`); (e) Stock 733 MHz 60 FPS CPU knobs. |
| **4** | **Heterogeneous Compute Culler v2 (Tier 3 Max Culled)** | `#1376` *(folds `#1232`)* | Delete legacy CPU rasterization (`occ_raster.c`/`occ_draw.c`/`H_LATE`). Build directly on Memory v2 + Governor v2: `gpu_preempt` Queue `N+1` async double-rate Z-only NV2A pass (`256x128` 7-level Hi-Z) + `16–32`-tri spatial micro-chunks + precomputed cluster PVS bitset + conservative inscribed inner box occluders (`0x88B91` solid-leaf voxel erosion `>= 0.05 wu`, 4-wide PIII SSE1 early-out) + `Z:\<map>.occ` disk cache + Memory v2 floor/deflate ladder (`PVS -> Z: spill -> micro-chunk merge -> 256x128->128x64->64x32` floor) + `hiz_skin_ext_fn` hook for `#218`. |
| **5** | **`1080i`/`720p` Dynamic Resolution + Menu/Bink Polish** | `#1190`, `#1386` | Build `#1190` directly on Memory v2 (`Prio 254` last-ditch FB shrink with contiguous compaction) + Governor v2 PI controller, native-res HUD/cloak/scope/reflect, raw Kelvin oversized-triangle stretch (`0.00 ms` native bypass). Fold `#1386`: `ui.map` TB clamp (`SET_FLIP_WRITE=2`), **`1080i 30 FPS` Bink intro video stutter fix** (`0x18F800+0x230C = 1u` while `g_loading_seen || bink_active`), and XPP `0x1D655A` NULL-EP guard. |

## Memory Optimality Ladder & Three-Stage Sign-Off Funnel
Every new or modified allocation in `tools/h7/data/mem_contracts.tsv` MUST justify its rung on the ladder (most flexible → most restrictive) and clear all 3 stages before merge:

1. **`Z_LRU`** (`0` RAM floor under pressure; spills warm data to `Z:` or recomputes)
2. **`ELASTIC`** (`STEPPED` / `CONTINUOUS`; inflates greedily to `<= 16 KiB` idle reserve, synchronously deflates to minimal floor; real live `mem_need()`, real `grow()`/`shrink()`)
3. **`RELOCATABLE_CPU`** (movable pages enabling `< 64 MiB` contiguous DMA compaction)
4. **`TLSF`** (O(1) small/medium short-lived allocations, `< 6.25%` internal frag)
5. **`PINNED_DMA` / `FIXED`** (strictly hardware-pinned regions with written justification)

**Sign-Off Stages:**
1. **Stage 1 — Adversarial Independent Review** (tries to push the allocation up the ladder; `file:line` proof of real `mem_need`/`shrink`/`Z_LRU` + non-stub hosttest).
2. **Stage 2 — PM / Hardware Review** (`h7 bb-memory` PASS, real production-code hosttest, live Xbox dynamic inflate/deflate telemetry).
3. **Stage 3 — Owner Plain-English Allocation Card (`mem-contract-ok <id>`):** What it stores, class + `floor -> ceiling`, why it cannot sit one rung more elastic, exact reclaim & Governor interaction.
