# memory

## Purpose

Own every buffer the mod owns or adds: offscreen surfaces, GPU-visible buffers, CPU caches and arenas, the fb pool and diagnostic buffers, as the mod's own memory arena in front of the kernel. Target closed-module contract, universal allocation routing, lifetime-scoped arena tags, and OOM precedence live in [backbone.md](backbone.md) (§3.2, §4.1–§4.3, §5) rather than duplicated here.
Reserve and safely reuse backing memory for mod surfaces (`arena_switch`) and hand per-window grants to passes (MEM v0, `mm_batch_get`).
Keep frame-buffer storage available across video mode changes (`fb_pool_init`).
Enforce the **two-bucket RAM rule (`#1151`)**: `118 MB` release + `10 MB` dev/playtest-only (`D-arch-237`), with **zero uncounted memory** (including `oxos/kernel/pages`). The stock-memory simulation (mem64's 64 MB wall) and the allocation ledger were removed with the flight recorder (#736, D-arch-238; #690 had parked mem64): `dv_mem` and `dv_img` below are the accounting that stays.
Count exactly what the dev and playtest builds add over a release build (`dv_mem`, `dv_img`; #466, D-arch-151).

## Owns

`src/fb_pool.c`, `src/gpu_arena.c`, `src/dev/dv_mem.c`, `src/asm/51_fb_pool.asm` (aliases and stubs only) and their blocks/headers (`ar_s`, `ar_h`, the MEM v0 header sets).
Arena targets use globals 0x2E35BC..0x2E35EC; allocation uses the stock contiguous-memory path at 0x184C00 (`ar_rt`, arena file header).
Frame-buffer allocation sites 0x188B45/0x188C37/0x188D0F use the reserved pool (`fb_pool_alloc`, patch table). The pool is C (`src/fb_pool.c`, #397): `fb_pool_alloc` / `fb_pool_free` are stdcall and the patch table calls them directly (D-arch-121); the asm callers (`aa1x_alloc`, `resolve_alloc`, `hybrid_alloc`, `shot_gpu_copy`, the culler's `occ_collect`) reach them through `equ` aliases in `src/asm/51_fb_pool.asm` until they are ported; `gpu_surf.c` calls them as plain C.

Files: `src/mem_contract.h`, `src/fb_pool.c`, `src/asm/51_fb_pool.asm`, `src/gpu_arena.c`, `src/dev/dv_mem.c`. (`src/kern.c` and `src/kio.h` moved to L0 [boot](boot.md) in `#477` Phase B1 per [backbone.md](backbone.md) §3.1.)

## Does NOT own

The GPU module supplies low-level surface/header helpers; passes decide what to render.
Scheduling chooses order/path when storage blocks a request; governor decides performance-affecting quality reductions. Memory fit policy does not silently become either policy.
SEAM keeps its own budgeted arena and streaming cache (`se_budget`, `src/seam_model_cache.c`) until it becomes a manager cache client.

## Entry points and who calls them

`res_halo_apply` calls `arena_switch` during GPU-idle mode changes; `arena_on` requests the path, `arena_act` records the active result.
`ar_place` validates slot ranges and overlapping lifetimes; `ar_hdr` overlays a compatible header.
MEM v0: `mm_window` (from `gm_wb`, 40_gpu_timing.asm) counts windows and their kind; `mm_q_live` reports whether the quarter holds a live mirror; `mm_batch_get` / `mm_put` grant and return the per-window shadow atlas (client: `src/shd_batch.c`); `mm_frame` (Present, TELEM) runs the I1..I4 checks.
`kernel_init` invokes `fb_pool_init` (C, `src/fb_pool.c`).

## Budgets

Release map-linked C symbol bytes: 2,466 B across 15 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

The fb pool in C (#397, D-arch-118), cave used vs main 2e9ddb95 (h7 build): release +64 B, playtest +64 B, telem +64 B, study +64 B, ptagent +64 B. The asm part shrank by 496 B (release, playtest, ptagent), 624 B (telem) and 608 B (study) and the C module grew by 512 B (release, playtest, ptagent) and 640 B (telem, study): `fb_pool.c` and `gpu_res.c` are `Os` (their six functions are 462 B in release; the data moved from the asm is the rest). `OCC_OFF*` were lowered by the shrink rounded down to 64 B, so the 64 B step is the rounding. Per-frame GPU work: none; per-frame CPU: `sync_screen_alias` is the same loads and stores as C, called after every Present as before; `fb_pool_alloc` / `fb_pool_free` run only at a mode switch.
S2 backing saves 98,304 B at a given quarter size (`AR_STOCK_RT`, `arena_st`). No per-frame allocation is needed (`arena_switch`).
Budget today is the 128 MB console; the later version targets 64 MB; 1080i may reach the 128 MB limit first.
Known mod allocations at 720p release, SEAM at its 6 MiB cap: about 55.9 MB (53.3 MiB), of which the fb pool is 44,564,480 B (42.5 MiB, sized for 1080i triple); stock fixed blocks are about 51.3 MiB (provisional). Kernel / XDK headroom is unmeasured. At 64 MB the fb pool cannot exist at its current size: it is the first item to shrink.
Per-frame GPU work: arena window ripple regeneration is required when aliases overwrite it; a measured time budget is not documented.

## Rules

- #770 (OXOS, `src/kern.c`, `g_oxos` = export 445): `kern_boot` (was asm `patch_mem_limit_signature`) widens the stock 64 MB constant on stock and Cerbios kernels and does nothing on OXOS (two constants there; the ceiling must change in OXOS, #771); `install_cold_boot_handler` is skipped on OXOS. On OXOS `fb_pool_init` asks for the pool at or above 64 MB only, then makes texture_cache_init's four allocations as a probe and frees them; a refusal stops with OXOS's bug-check screen: 0x72000001 pool (P1 size, P2 base, P3 physical), 0x72000002 game block (P1 which of 1..4, P2 size, P3 lowest, P4 highest). Dev-only code with fixed kernel addresses (`disk_sim.c`) refuses on OXOS or an unrecognised kernel (`dk_c.err` 0xB0000).

- D-arch-9: memory is its own module between the allocator and the passes; passes request storage at pass begin with elastic parameters and get it for their proven lifetime. [no check yet]
- D-arch-9 (addendum 3): every client has a PROVEN start (first write) and end (last read), by disassembly or console measurement; "held to the end of a phase" is not accepted. [no check yet]
- D-arch-10: scope is every buffer the mod controls or adds; later it may take over stock allocations and make them elastic (for example page deduplication). [no check yet]
- D-arch-11: the manager is elastic: it may shuffle, defragment or resize contiguous GPU blocks inside its own region; moves use report slots, header rewrite, tile re-set and a full inventory of stock holders; disk backing is bespoke per buffer type, never a generic swap file. [no check yet]
- D-arch-12: a request carries lifetime, min / preferred / max with the granted size returned, kind, contents-on-move, owner module and shrink priority; owners hold handles, not addresses; safe-to-free and safe-to-move use GPU report slots read later, never a CPU wait on the GPU; dev builds poison the per-frame area and report leaks at lifetime end. [no check yet]
- D-geaa-11: take over the offscreen passes with a memory-managed atlas: no memory increase, 16-bit where the owner accepts it by eye, shadows 128 -> 64x64 -> drop the smallest, dynamic mirror / cloak sizes down to stock 320x240, own-format headers ordered by timing, cloak last. [no check yet]
- D-geaa-12: mirror / cloak target at 16-bit corrected + dithered with constant alpha zero; ripple and sun stay 32-bit; mirror and cloak share one slot as stock; 1080i uses the 720p sizes; no fixed shadow reservation. [no check yet]
- D-proc-52: memory rules are gate checks with baselines that can only shrink. [check: h7 alloc-dev, stack; alloc-mgr is S10 of #734]
- D-arch-16: every allocation the mod adds or has taken over goes through the contract manager; no module exemptions; the alloc baseline only shrinks to zero; when the manager reduces a grant within its elastic bounds, the owner learns it before its next use (handle granted/gen read at the owner's safe point; reclaim by want + ack after the last GPU read). [check: h7 alloc-dev; shrink path: #54]
- D-proc-69: after the memory manager slice (#32) and its gate checks (#44) land, the module is frozen until the 64 MB version; the freeze applies after #54 (D-arch-16) lands. [no check yet]
- D-arch-136 (#435 comments, Q2): dev and playtest builds are not under the allocation restrictions; their allocations go on a dev-only baseline. Quote: "dev only doesn't have these restrictions, same for play test". Since #466 that baseline is the `dv_*` family (below): no baseline rows for src/dev or src/playtest, the gate fails any other allocator there. [check: h7 alloc-dev]
- D-arch-151: memory usage excludes anything dev or playtest build only; the dev tier shows the total including it. Quote: "memory usage should exclude anything dev or playtest build only, that can be an additional line on the 4th debug/dev tier of stats showing total memory usage inclusive of debug/playtest additional memory usage." [check: emu_mem64 (dv_mem = the ledger's dev class), h7 alloc-dev]
- Register every new buffer in the inventory below in the same change. [no check yet]
- D-arch-123 (owner 12-05, #55): a ported allocation row in the gate's memory-use baseline may change its file name in the same PR; moving the allocation onto the memory manager stays #54's job.
- D-arch-133 (owner 12-06, #435; the first bullet of the original filing was retracted as a duplicate of D-arch-16): new mod buffers go through the manager now; the V3 / 64 MB version moves all allocation into the manager, stock included. Quote: "going forward everything was supposed to go into the memory manager and then eventually for the V3 version would need to move all memory allocation there when aiming for 64mb". This strengthens D-arch-10's "may take over stock allocations" to "must" for V3. [no check yet]
- D-arch-134 (owner 12-06, #435): each cache has a benefit meter, the CPU time it saves, measured. The governor uses it as a CPU-for-memory lever and the lever negotiates its memory with the manager: the governor decides quality and performance, the manager decides fit. Each cache is a manager client with an elastic size range that includes off, the range measured on hardware at several sizes and off. [no check yet]
- D-arch-135 (owner 12-07, #435, Q1): static image arrays and every other allocation move onto the manager now, not in V3. Each allocation gets a hardware study (real numbers at several sizes, and skipped where possible) that decides whether it takes an elastic range or is skipped; if it needs an exact size it stays a fixed allocation and reports only that single size to the manager. Quote: "each allocation needs a study to see if it can have an elastic range or can be entirely skipped if needed, tested on hardware for real numbers at different sizes, but if course if it needs an exact size then should just be a fixed allocation, reporting only that single size to the memory manager". [no check yet]
- D-arch-141 (owner 12-07, #435, Q9): the memory manager always wins contention, since an out-of-memory condition takes the game down. Quote: "an OOM situation means the game goes down so it should always win". The arbitration design was left open and is closed by D-arch-160 to D-arch-162 below. [no check yet]
- D-arch-142 (owner 12-07, #435, Q10): all remaining free memory goes to the memory manager's arena allocator, not a fixed floor and cap. Quote: "All remaining free space should go to the memory manager arena allocator". [no check yet]
- D-arch-160 (owner 12-07, #233, closes Q6 / D-arch-141): no negotiating module. The governor owns growing and shrinking (performance needs, or free slack to raise quality) and requests a contract change; the memory manager grants or vetoes when it cannot meet the request. PM note, holes the skeleton design must close: memory-initiated pressure (stock or map-load growth) needs a way to ask the governor to shrink, with reserved minimums so a denial never breaks function; when a granted change takes effect and who waits for the GPU before freeing; what a denial returns so the governor does not retry every frame.
- D-arch-161 (owner 12-07, #477, refines D-arch-160): there is no separate veto path; a denial is the standard response to an ordinary memory contract request. The contract interface covers modification requests (grow / shrink of an existing contract), not only initial allocations. The governor knows each elastic memory stage as a knob it dials for performance and requests contract changes on the owning module's behalf; on approval it records the knob change and sends the adjustment to the owning module, on denial it gets the standard denied response. Stock allocations stay outside the system until they are migrated in (#228).
- D-arch-162 (owner 12-07, #477, closes D-arch-161's open point): superseded in detail by [backbone.md](backbone.md) §4.1–§4.3 (serial `profiling → governor → memory → scheduler → owner` chain, lifetime-scoped arena tags, and `memory` OOM precedence). One allocator: mod code never calls a kernel allocation function or any other allocator, every allocation goes through the manager, and stacks are handled manually as part of the arena. The design borrows from solved problems in existing kernel allocators where they fit 64 MB; there is no paging except owner-controlled disk-backed caches. (PM note: today's direct kernel calls are TRANSITIONAL(#54) until the request API exists.) [no check yet]
- D-arch-163 (owner 12-07, #477, refines D-arch-162): debug code (dev, playtest, telemetry) may allocate outside the manager, since it runs only on 128 MB consoles and gets a 10 MB margin: every 128 MB release feature must fit in 118 MB, so the manager's 128 MB budget is 118 MB for release features and debug allocations (for example the `dv_*` family) fit in the 10 MB above it. Debug allocations are compiled out of release. (PM note: a memory-counter check for the margin belongs with #467.) [no check yet] SUPERSEDED by D-arch-225 (owner 12-09, #706): no fixed reserve; dev and playtest allocations may use RAM up to the point of OOM (the hardware is the limit), and release code, which goes through the memory manager, takes all of a release build's memory. The partition is in code: dev/playtest allocations stay outside the manager (the dv_* family, compiled out of release); everything that ships goes through the manager.
- D-arch-225 (owner 12-09, #706): see D-arch-163 above. Measured at 1080i (#706): release peak 109.3-111.7 MiB in combat, 111.2 MiB on a normal level load, 114.2-115.2 MiB on dev fast loads (c20 -> c40); dev allocations about 6 MiB. The dev counter dv_avail_min (src/dev/dv_mem.c) is the kernel free-page low-water mark, the OOM-distance meter for dev builds. [no check yet]

## Design

`src/mem_contract.h` (#477 Phase B3a) is the standalone, header-only universal contract surface from [backbone.md](backbone.md) §3.2: `mem_lifetime_t` (perm/map/frame/dev), `mem_class_t` (CPU/GPU-contig/GPU-tiled/arena), `mem_status_t` (granted/degraded/blocked/refused), `mem_oom_policy_t`, and the pinned-layout `mem_req_t` (elastic `{min, target, max}` or static `min == target == max`), `mem_handle_t`, and `mem_stats_t`, plus fail-closed `mem_req_valid()`. It has no Halo/`occ.c` dependencies, is not yet wired into release code (0 B release/playtest/dev), and is host-tested by `tools/hosttest/mem_contract_test.go`. Wiring clients onto it is later Phase B3/C2 work; the current implementation below is unchanged.

Current implementation is the S2 arena, default off (`arena_on=0`), plus MEM v0 for the shadow batch. One 16-KiB-aligned contiguous block spans a video-mode lifetime; slot offsets are page aligned. Content aliases only when phase masks do not overlap (`AR_ALIGN`, `ar_place`). Header objects survive while backing contents have phase-specific validity (`ar_h`, `ar_s`). Every reader must see a write in the same valid lifetime; aliased arena reuse (e.g., quarter-res span shared between shadows and mirror/camo) requires a completed barrier / non-overlapping `scheduler` slot assignment before reuse (`#6` / `task-355`). **Live-loop seam (`task-353`):** `gov_plan_sync()` reads real `mem_stats_t` (`refused_count`/`degraded_count` delta, `avail <= capacity_bytes >> 3`) plus live shadow-batch pressure via `gov_mem_report()` instead of hardcoded `0`.

| S2 slot | Bytes / representation | Live phases |
|---|---|---|
| Q | align64(W/2 × 4) × H/2; linear A8R8G8B8 quarter | mirror, shadow on mirror frames, transparents |
| R6 | 87,040; 128..16 mip-chain A8R8G8B8 | transparents/water |
| R2 / R3 | 32,768 each; R5G6B5 128×128 | shadows |
| R4 / R5 | 16,384 each; A8R8G8B8 64×64 | post; R4 also HUD |

These rows come from `AR_R6_BYTES`, `ar_rt` and the layout in `src/gpu_arena.c`. R2/R3 and R4/R5 overlay R6 backing by phase. The total is page(Q)+90,112 B versus stock page(Q)+188,416 B, saving 98,304 B. On every window begin, active arena mode resets the stock ripple-generated flag at 0x2E350D so a later window regenerates content that aliases have overwritten (`gm_wb`, `arena_act`). A phase mask is a correctness precondition, not measured proof of an exact last reader.
MEM v0 grants one R5G6B5 shadow atlas per window at SHD (128 × 256..2048; 32 KB per 128 × 128 map) with a generation counter, and takes back what it gave after the walk (`mm_batch_get`, `mm_put`). On a mirror frame the batch takes what is left beside the live quarter (`mm_q_live` reads 0x2FC6C4). TELEM builds check invariants I1..I4 every frame, including a leak check (`mm_frame`). It is the first manager client, not the full request interface.
Required next interface: passes request elastic storage at first write and release after proven last read; the answer is granted / degraded / blocked-by / refused with a handle, granted size and generation (stale handles refused and counted). The scheduler may reorder blocked passes; governor owns reductions that change frame cost; memory-only reductions are the manager's fit policy. Whole-block free / resize of render-target arenas stays at a real mode switch (GPU idle), not at a dynamic-resolution step.
Safe-to-free / safe-to-move pattern: after the last GPU use the scheduler inserts a visibility report in a free slot; the manager polls it in a later frame and frees or moves only when it has come back, otherwise it tries next frame. The only slot registry is the comment block in `src/asm/40_gpu_timing.asm`; a manager block of free slots is not allocated yet (slots 0x000..0x3FF are lens flares, >= 0x1000 overwrites dev+0x4CC: never). The GPU runs up to two presents ahead.
Approved target formats are corrected+dithered 16-bit mirror/cloak with constant alpha zero, ripple/sun 32-bit. Mirror/cloak share a slot as stock; the default lower size is 320×240 pending appearance evidence, shadows have no fixed reservation. Cloak copies the scene-so-far and therefore remains last. These are binding design constraints, not the current S2 formats.
(#736: the dev wall `m64_*`, mem64 and the allocation ledger `m64_lg` (#141, D-arch-35) were FLIGHTREC-only and are removed with the flight recorder; the dev-region accounting is `dv_mem` / `dv_img` below. Their history is in git before #736.)

Dev and playtest memory (`src/dev/dv_mem.c`, TELEM and PLAYTEST only, 0 release bytes; #466, slice B of #443): `dv_pool_alloc(n)`, `dv_contig_alloc(n, lo, hi, align, prot)`, `dv_contig_free(va, n)` and `dv_page_alloc(phys)` are the only way dev or playtest code takes memory from the kernel, and they keep two numbers:
- `dv_mem`: live bytes of dev memory as the kernel rounds them (a pool block of a page or more and every contiguous block whole pages, a smaller pool block to 16 bytes) and the two crash pages. Updated atomically on every allocation and free.
- `dv_img`: the dev image's extra bytes over the release image, `CAVE_SIZE - CAVE_SIZE_REL`, stored once at boot by `10_core_hooks.asm`. TELEM and PLAYTEST: dev cave over the release cave.
- `dv_refused`: allocations refused by the cap (#746, slice S2b of #734). The dev region is `DV_CAP` bytes, the build's `-DDV_CAP` from `src/recipe/memory.tsv` `dev_region_bytes` (10 MB, D-arch-237; playtest and dev only, a build without it stops with `#error`), and the static dev image `dv_img` counts inside it (D-proc-232 Q4). An allocation that would take `dv_mem` past `DV_CAP - dv_img` returns 0 / NULL without a kernel call and counts here; release has no `dv_*`, so no cap code. This is a limit, not a reserved block: nothing is carved out of the kernel at boot. The check `alloc-dev` (h7, `tools/h7/data/allocators.tsv`) fails any dev-only allocation outside `dv_*`: `dv_kmem` in `dv_mem.c` is the one region-setup function that names a kernel allocator. (Note: `dv_page_alloc` was removed from `entries.toml` and does not exist in the tree; references below are historical.)
- Every dev allocation calls the stock import slots directly and is booked here (#736: the flight recorder's tracking layer `fr_pool_alloc` / `fr_contig_alloc`, its 256-entry allocation table and the GUARD canaries are removed; so is `tests/emu_mem64.py`, which compared the two ledgers).
- Every dev allocator, by route: `dv_pool_alloc` (the `EXALLOC` macro of telem.c): the telem buffers `tl_tx` (send ring; the report buffer `tl_rep` and the upload buffer `tl_up.buf` were removed in #634 S9), `tl_playb` / `tl_recb`, `tl_rx`, `tl_ring` (266 KB); the profiler `prof_buf` (prof.c); `psub_buf`, `s291_buf`, `dkb_buf` (disk_sim.c); playtest `g_pt_buf` and `g_pt_cbuf` (`64_playtest.asm` `pt_boot`); the culler test recorder pool `occ_rec` (384 KB, DEV stats level only) is not booked in `dv_mem` (its asm sites are frozen): `src/pf_ov.c` adds it to the dev term while `occ_rec` is set, so the top FREE of the stats page (total - (used_all - dev)) leaves it out (#467; D-arch-150/151; profiling.md). `dv_contig_alloc`: burst ring blocks (`bu_arm`, freed per file with `dv_contig_free`), the hybrid culler `hyb_va` / `hyb_bva` (occ_hyb.c), the empty pass targets `gpass_va` (gpu_pass.c). `dv_page_alloc`: the KBC crash page (`tl_kbc_arm`) and the playtest record page (`pc_page_arm`).
- Not counted, on purpose: buffers that stock code allocates inside a call we make (XNet socket buffers in `ws_socket`, design risk 1 of #443: measure it once on hardware; a non-zero result becomes a named constant at socket open).

Buffer inventory (720p, release unless T = dev only; sizes in bytes):

| buffer (site) | owner client | size | lifetime |
|---|---|---|---|
| fb pool (`fb_pool_init`) | memory | 44,564,480 | boot, never freed |
| D3D frame buffers 3 colour + depth (from the pool) | gpu | 4 × 3,686,400 | per mode |
| MSAA resolve, hybrid 480w temp, aa1x, screenshot temp (`fb_pool_alloc`) | gpu | 3,686,400 each | per mode / transient |
| quarter + stock RT 2..6 (arena off) / arena S2 block (arena on) | gpu / memory | 1,110,016 / 1,011,712 | per mode |
| shadow atlas (MEM v0 `mm_batch_get`) | shadows | 32,768 per 128 × 128 map | per window |
| SEAM LUT `se_mlut`, line ring `se_crb`, results `seam_res` | geaa | 32,768 + 49,152 + 32,768 | permanent |
| SEAM state `g` | geaa | >= 1,089,536 | permanent |
| SEAM pool / arena (`se_budget`) | geaa | <= 6,291,456 (12,582,912 TELEM; 2,097,152 on 64 MB) | load + LRU |
| push-buffer cache pool (53_cpu_levers.asm), below 64 MB | governor | 1,048,576 | per map |
| interpolation pools + `ip_seen` | frame | 689,552 + 16,384 | once |
| `fc_w` (fctx.c; +12 B TELEM counters) | frame | 128 | permanent static |
| culler `occ_zb`, `occ_log`, `pbc_t`/`pbj_c`, decal cache | culler | 73,728 + 393,216 + 245,760 + 64,512 | once |
| menu scratch, fsx page, contrast `sc_va`/`sc_cb`/`sc_hva` | tooling / geaa | 196,608 + 4,096 + 36,864 | boot / per mode |
| T: gpass, hybrid culler, burst blocks, profiler, crash page | dev | 147,456; 278,528; <= 12 MiB; 512 KB ring (prof_buf); 4,096 | dev only |

Image bytes are not allocations but cost cave bytes: `rng[1024]` in occ_cull.c (28,672 B) and `vc_s[512][8]` in occ_draw.c (16,384 B) are the largest. Sizes are from the cited source; several lifetimes (end of use) are inferred from the allocation site only.

## Open questions

Exact first-write/last-read evidence for every future client and the survey of stock dynamic allocations remain incomplete; coarse phase masks do not discharge that requirement.
Elastic requests, handles, mirror/cloak ladders, generic rounds and a 64 MB acceptance run are not implemented. Used bytes per scene are not measured (a 64 MB run needs a new simulation: mem64 was removed in #736).
fb pool right-sizing (about 28 MiB unused at 720p, provisional) blocks the 64 MB version. Lending part of the stock texture cache, how many report slots the manager needs, and the modules.json remap of the fb pool, arena and SEAM allocators are open.
