# Halo720 Backbone Contract Card (#1360 / #1153 / #1378 / #1380 / #1387)

## 1. Memory Manager v2 — Zero-Waste Full-RAM Contracts & Optimality Ladder
1. **Single Allocator Enforcement:** Never call raw `ExAllocatePool*`, `MmAllocateContiguousMemory*`, `MmAllocateSystemMemory`, `malloc`, `calloc`, or `realloc` outside `src/memory.c` / `oxos/kernel/modules/mm_v2/` (`#pragma GCC poison` + `h7 bb-memory` ELF/static-`.bss` ban). Never call `mem_resize()` or `mem_hwm_tick()` outside the memory manager.
2. **100% Full-RAM Physical Accounting Ledger (`0 B` Unaccounted):** Every byte of physical RAM (128 MB / 64 MB) — including OXOS kernel, page tables, NV2A scanout FBs & pushbuffer, AC97/DSound audio, stock Halo `.text`/`.data`/heap/tag-cache/512 KB stack (`#800`), and all mod buffers — has an explicit row in `tools/h7/data/mem_contracts.tsv`.
3. **Optimality Ladder (Most Flexible -> Most Restrictive; justify moving DOWN):**
   - `Z_LRU`: disk-backed / recomputable cache (`0` RAM floor under pressure; `MEM_FLAG_BACK_Z_LRU`, `disk_max_b > 0`, real `mem_disk_store`/`fetch`).
   - `ELASTIC` (`STEPPED` / `CONTINUOUS`): inflates greedily to use spare pages (`<= 16 KiB` idle reserve), synchronously deflates to minimal hard floor in `< 50 us` on direct reclaim; must prove real live `mem_need()` (**never `mem_need(granted_bytes)`**, `#1378`), real `grow()`, and real `shrink()`.
   - `RELOCATABLE_CPU`: movable CPU pages so OXOS contiguous compactor slides them out of `< 64 MiB` NV2A DMA's way; persistent prefix tables live at offset `0..fixed_hdr_bytes` (`mem_copy_reloc()`).
   - `TLSF`: O(1) small/medium bounded-lifetime objects (`< 6.25%` internal fragmentation).
   - `PINNED_DMA` / `FIXED`: strictly restricted to hardware-pinned surfaces (active scanout FB, pushbuffer, fixed DMA audio, Halo gameplay state) with explicit written hardware justification; DynRes FB shrink sits at `Prio 254` (last-ditch), pinned hardware at `Prio 255`.
4. **Three-Stage Sign-Off Funnel (Mandatory for EVERY new/modified `mem_contracts.tsv` row):**
   - **Stage 1 — Adversarial Audit:** Independent reviewer tries to falsify the rung (can it move up to `Z_LRU`/`ELASTIC`/`RELOCATABLE_CPU`? smaller floor? real `mem_need`/`shrink`?) and verifies `file:line` + non-stub hosttest.
   - **Stage 2 — PM / Hardware Review:** `h7 bb-memory` PASS, real production-code hosttest (`grow -> direct reclaim shrink -> Z: spill/reload`), live Xbox dynamic inflate/deflate proof.
   - **Stage 3 — Owner Plain-English Allocation Card (`mem-contract-ok <id>`):** What it stores, class + `floor -> ceiling`, why it cannot sit one rung more elastic, exact reclaim/governor behavior.
5. **Pluggable Page-Backend Extension ABI (`mm_page_backend_ops_t`):** `oxos_mm_v2` keeps core TLSF/buddy/reclaim isolated from optional plugins: `#1295` `zram`/`zswap` (using merged `#1312` `WKdm-P3` MMX/SSE1 4 KB codec) and KSM same-page/zero-page idle compaction.

## 2. Profiler & Governor v2 — Dual-Horizon Control + Memory Priority Tug-of-War
6. **Single-Writer Profiler (`src/pf.c`, `#1390`):** Keep profiler simple and single-writer (`PQ_*`). Expose zero-overhead live intra-frame cursor (`pf_intra_snap()`: exact Frame `N` elapsed CPU µs, exact `N-1` per-pass CPU/GPU breakdown, and `N+1` CPU submit-lead vs NV2A finish deadline).
7. **Dual-Horizon Governor v2 (`src/gov.c`, `#1387`):** Single quality authority (never branch on `pf_mean[]` or `mem_pressure_active()` outside `src/gov.c`):
   - **Inter-frame:** 3-frame rolling median `(cpu, gpu, n_plus_1_lead)` -> Asymmetric-Deadband PI + Anti-Windup + Marginal-Utility knob picker preserving 100% of calibrated `lr_tab[]` levers and owner `(v, g)` visual/gameplay weights.
   - **Intra-frame:** Exact Frame `N` elapsed µs + exact `N-1` per-pass tail at 5 checkpoints (`POST_TICK`, `POST_CULL`, `POST_OBJ`, `POST_BSP1`, `POST_LGT`), trimming downstream passes on that exact frame before VSync or `N+1` CPU deadline misses.
   - **Memory Tug-of-War:** Feed live bottleneck weights to `oxos_mm_v2->set_gov_weights()` so `keep_score = (visual_impact << 8) + (bn_weight_q8 * perf_us_per_mb) + (miss_boost << 6)` protects perf-saving caches (e.g. Culler v2) over cosmetic buffers when frame-time bound.

## 3. Hardware, Safety & Gate Invariants
8. **Pentium III / i686 & Coverage:** Zero SSE2, zero 64-bit div (`__udivdi3`), zero unverified XBE addresses (`re.exe` first + record in `re/names.tsv`), zero mod stencil writes (`no-stencil`), zero raw GPU shadow bypasses (`gpu-shadow`), `>= 95.0%` `--cov-branch-elf` clean.
9. **Mandatory Owner Playtest Gate:** Never `h7 merge` any PR touching `src/` or `oxos/` without live Xbox playtest and explicit owner `playtest-ok` (`tools/`/`docs/` zero-XBE PRs do not require playtest).
