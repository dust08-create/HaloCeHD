# memory

## Purpose

Reserve and safely reuse backing memory for mod surfaces (`arena_switch`).
Keep frame-buffer storage available across video mode changes (`fb_pool_init`).
Simulate stock-memory pressure in development builds (`m64_boot`).

## Owns

`src/gpu_arena.c`, `src/dev/mem64.c`, `src/asm/51_fb_pool.asm` and their blocks/headers (`ar_s`, `ar_h`, `m64_chunk`).
Arena targets use globals 0x2E35BC..0x2E35EC; allocation uses the stock contiguous-memory path at 0x184C00 (`ar_rt`, arena file header).
Frame-buffer allocation sites 0x188B45/0x188C37/0x188D0F use the reserved pool (`fb_pool_alloc`, patch table).

Files: `src/asm/51_fb_pool.asm`, `src/gpu_arena.c`, `src/dev/mem64.c`.

## Does NOT own

The GPU module supplies low-level surface/header helpers; passes decide what to render.
Scheduling chooses order/path when storage blocks a request; governor decides performance-affecting quality reductions. Memory fit policy does not silently become either policy.

## Entry points and who calls them

`res_halo_apply` calls `arena_switch` during GPU-idle mode changes; `arena_on` requests the path, `arena_act` records the active result.
`ar_place` validates slot ranges and overlapping lifetimes; `ar_hdr` overlays a compatible header.
`kernel_init` invokes `fb_pool_init`; FLIGHTREC builds invoke `m64_boot` before pool/game allocation (`src/asm/10_core_hooks.asm`, `src/asm/51_fb_pool.asm`).

## Budgets

Release map-linked C symbol bytes: 2,466 B across 15 sized symbols; see the attribution method in [ARCHITECTURE](../ARCHITECTURE.md#size-evidence). This is an attributable subset, not a total module allocation; assembly, inlining and unassigned data are accounted separately. Full module release total: not documented.

S2 backing saves 98,304 B at a given quarter size (`AR_STOCK_RT`, `arena_st`). No per-frame allocation is needed (`arena_switch`). `mem64.c` contributes zero release symbols because it is FLIGHTREC-only.
Per-frame GPU work: arena window ripple regeneration is required when aliases overwrite it; a measured time budget is not documented.

## Rules

- Own all mod buffers through elastic pass requests with proven lifetimes and explicit scheduler/governor interfaces. [no check yet]
- Take over offscreen passes with a memory-neutral atlas, per-effect formats, dynamic mirror/cloak sizes and shared storage with cloak last. [no check yet]
- Use corrected, dithered 16-bit mirror/cloak with constant alpha zero and 32-bit ripple/sun; preserve stock sun size and provisionally squeeze shadows on mirror frames. [no check yet]

## Design

Current implementation is the S2 arena, default off (`arena_on=0`). One 16-KiB-aligned contiguous block spans a video-mode lifetime; slot offsets are page aligned. Content aliases only when phase masks do not overlap (`AR_ALIGN`, `ar_place`). Header objects survive while backing contents have phase-specific validity (`ar_h`, `ar_s`). Every reader must see a write in the same valid lifetime.

| S2 slot | Bytes / representation | Live phases |
|---|---|---|
| Q | align64(W/2 × 4) × H/2; linear A8R8G8B8 quarter | mirror, shadow on mirror frames, transparents |
| R6 | 87,040; 128..16 mip-chain A8R8G8B8 | transparents/water |
| R2 / R3 | 32,768 each; R5G6B5 128×128 | shadows |
| R4 / R5 | 16,384 each; A8R8G8B8 64×64 | post; R4 also HUD |

These rows come from `AR_R6_BYTES`, `ar_rt` and the layout in `src/gpu_arena.c`. R2/R3 and R4/R5 overlay R6 backing by phase. The total is page(Q)+90,112 B versus stock page(Q)+188,416 B, saving 98,304 B. On every window begin, active arena mode resets the stock ripple-generated flag at 0x2E350D so a later window regenerates content that aliases have overwritten (`gm_wb`, `arena_act`). A phase mask is a correctness precondition, not measured proof of an exact last reader.
Required next interface: passes request elastic storage at first write and release after proven last read; report granted/degraded/blocked-by/refused. The manager covers offscreen surfaces and other mod buffers, with no memory increase and eventual 64 MB operation. The scheduler may reorder blocked passes; governor owns resolution/quality cost trade-offs. A generic rounds mechanism should reuse atlas memory before dropping shadows. These requests and a separate scheduler are not implemented here (`ar_place`, `arena_switch` are the current interface).
Approved target formats are corrected+dithered 16-bit mirror/cloak with constant alpha zero, ripple/sun 32-bit. Mirror/cloak share a slot as stock; the default lower size is 320×240 pending appearance evidence, 1080i follows 720p sizes, shadows have no fixed reservation. Cloak copies the scene-so-far and therefore remains last. These are binding design constraints, not the current S2 formats.
The dev wall accounts physical pages, separating dev-only memory from the simulated mod workload (`m64_st`, `m64_dev_bytes`, `m64_mod_bytes`). It is FLIGHTREC-only, so it is not a release allocator (`src/dev/mem64.c`, `src/occ.c`).

## Open questions

Exact first-write/last-read evidence for every future client and the survey of stock dynamic allocations remain incomplete; coarse phase masks do not discharge that requirement.
Elastic requests, mirror/cloak ladders, generic rounds and a 64 MB acceptance run are not documented as implemented in this tree.
