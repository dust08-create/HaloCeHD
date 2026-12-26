# Halo720 Memory & Governor Contract Card (#1360)

1. **Zero Ad-Hoc Memory Loops:** Never call `mem_resize()` or `mem_hwm_tick()` outside `src/memory.c`. Use `mem_bind_client()`, `mem_need()`, and optional `mem_miss()`.
2. **Compile-Time Guard:** Every client MUST declare `MEM_CLIENT_CHECK(...)` with 4B-aligned `fixed_hdr_bytes` and non-zero `pf_stage` (`PQ_*`) for all `STEPPED`/`CONTINUOUS` handles.
3. **Fixed Prefix Preservation:** Place persistent per-object/mask tables at offset `0..fixed_hdr_bytes`; `mem_copy_reloc()` preserves them verbatim across elastic resizes.
4. **Centralized Decay:** `mem_frame_tick()` owns 15/30-frame rolling-max decay and pressure reclaim for all bound clients, invoking `on_rebind(base, granted, ctx)` automatically.
5. **Lifecycle Safety:** `mem_arena_sweep()` (frame) and `mem_map_end()` (map) invoke `on_rebind(NULL, 0, ctx)` and release handles automatically; callers only call `mem_release()` on mode turn-off.
6. **Feedback-Driven Priority:** Report cache rebuilds/disk fetches via `mem_miss(h)` so `gov_mem_arbiter_tick()` boosts `eff_prio` instead of shrinking bottleneck caches.
7. **Single Governor Authority:** Never branch on `pf_mean[]` or `mem_pressure_active()` to switch quality outside `src/gov.c`.
8. **Z: Disk Backing:** Only `MEM_FLAG_BACK_Z_LRU` clients may page to `Z:` via `mem_disk_store()` / `mem_disk_fetch()` within `disk_max_bytes`.
9. **Hardware Proof First:** Every new client requires a row in `tools/h7/data/mem_contracts.tsv` backed by real Xbox measurements and owner `mem-contract-ok`.
10. **PIII / i686 & Branch Coverage:** Zero SSE2, zero 64-bit div (`__udivdi3`), zero unverified XBE addresses, `100%` `--cov-branch-elf` clean.
