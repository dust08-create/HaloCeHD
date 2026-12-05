# memory

Own every buffer the mod owns or adds: offscreen surfaces, GPU-visible buffers, CPU caches and arenas, the fb pool and diagnostic buffers, as the mod&#x27;s own memory arena in front of the kernel. Reserve and safely reuse backing memory for mod surfaces (`arena_switch`) and hand per-window grants to passes (MEM v0, `mm_batch_get`); Keep frame-buffer storage available across video mode changes (`fb_pool_init`); Simulate stock-memory pressure in development builds (`m64_boot`).

State: default-on in release · FB pool; arena_on=0 (S2 off). verification not recorded.
Release cave: <span title="8321 bytes">8.13 KB</span> (includes alignment).

## Routines

- `fb_pool_alloc` — fb_pool_alloc: allocates aligned surface backing from the reserved pool and uses the kernel allocator when the pool cannot serve the request (src/asm/51_fb_pool.asm:50)
- `fb_pool_free` — fb_pool_free: releases surface backing, distinguishing pool-backed blocks from blocks obtained directly from the kernel (src/asm/51_fb_pool.asm:94)
- `mm_tex` — mm_tex: returns the texture header of one slot (128 map or 64 quadrant) in a batch grant (src/gpu_arena.c:355)
- `ar_hb` — ar_hb: finds the first stored frame header for one stock offscreen target (src/gpu_arena.c:79)
- `arena_switch` — arena_switch applies the optional S2 offscreen layout during GPU-idle res_halo_apply (src/gpu_arena.c:241)
- `mm_batch_get` — mm_batch_get: grants one shadow atlas per window from the largest free arena span and places every kept shadow in a slot and round (src/gpu_arena.c:478)
- `mm_vp` — mm_vp: the slot&#x27;s viewport in the draw header (x, y, w, h) (src/gpu_arena.c:349)
- `fb_pool_init` — fb_pool_init reserves contiguous framebuffer backing from kernel_init before stock D3D creation (src/asm/51_fb_pool.asm:18)
- `mm_batch_ok` — mm_batch_ok: would a batch request be granted now (arena on, one 128 block free)? The client asks BEFORE its probe walk, so a refusal costs no second gate run (src/gpu_arena.c:473)
- `sync_screen_alias` — sync_screen_alias: points the game’s screen texture at the frame it will draw or resolve this frame, keeping screen effects attached to the correct buffer (src/asm/51_fb_pool.asm:146)
- `loading_override_present` — loading_override_present: tracks loading frames after presentation and requests the gameplay display mode once loading frames stop (src/asm/51_fb_pool.asm:209)
- `loading_override_tick` — loading_override_tick: requests the loading-screen display mode when loading starts so the enlarged gameplay buffers do not consume loading memory (src/asm/51_fb_pool.asm:181)
- `mm_put` — mm_put: returns a batch grant at the end of the shadow walk (src/gpu_arena.c:534)
- `mm_q_live` — mm_q_live: reports whether the quarter target holds a live mirror image at this window&#x27;s shadow pass, read from Halo&#x27;s own window data (src/gpu_arena.c:312)
- 71 more supporting routines; request `--card memory --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00188971 / 0x001888F0 CDevice_FreeFrameBuffers | `fb_pool_free` | ECX=dev |
| 0x00188B45 / 0x001889F0 CDevice_InitializeFrameBuffers | `fb_pool_alloc` | ECX=dev, pp |
| 0x00188C37 / 0x001889F0 CDevice_InitializeFrameBuffers | `fb_pool_alloc` | ECX=dev, pp |
| 0x00188D0F / 0x001889F0 CDevice_InitializeFrameBuffers | `fb_pool_alloc` | ECX=dev, pp |

## Neighbours

Calls: build (2), crash (3), culler (7), dev (4), gpu (3).
Called by: build (3), culler (1), dev (15), frame (3), gpu (10), shadows (10).

## Buffers and lifetime

- `framebuffer pool reservation (colour / depth / resolve)`: <span title="44564480 bytes">42.5 MB</span>; allocated at boot
- `m64_tb_sz`: <span title="8192 bytes">8 KB</span>; static in the cave
- `m64_tb_va`: <span title="8192 bytes">8 KB</span>; static in the cave
- `m64_chunk`: <span title="4096 bytes">4 KB</span>; static in the cave
- `m64_vr_base`: <span title="768 bytes">768 B</span>; static in the cave
- `m64_vr_com`: <span title="768 bytes">768 B</span>; static in the cave
- `m64_vr_size`: <span title="768 bytes">768 B</span>; static in the cave
- `mm_ix`: <span title="512 bytes">512 B</span>; static in the cave
- `m64_lg`: <span title="160 bytes">160 B</span>; static in the cave
- `m64_st`: <span title="128 bytes">128 B</span>; static in the cave
- `mm_st`: <span title="124 bytes">124 B</span>; static in the cave
- `ar_lay`: <span title="60 bytes">60 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `arena_on=0 (C zero initialization)` (src/gpu_arena.c:68)
- `m64_fbkb=0 (C zero initialization)` (src/dev/mem64.c:51)
- `m64_kb=65536u` (src/dev/mem64.c:51)
- `m64_probe=600u` (src/dev/mem64.c:51)

## Rules and check status

- D-arch-9: memory is its own module between the allocator and the passes; passes request storage at pass begin with elastic parameters and get it for their proven lifetime. [no check yet]
- D-arch-9 (addendum 3): every client has a PROVEN start (first write) and end (last read), by disassembly or console measurement; &quot;held to the end of a phase&quot; is not accepted. [no check yet]
- D-arch-10: scope is every buffer the mod controls or adds; later it may take over stock allocations and make them elastic (for example page deduplication). [no check yet]
More: [All module rules](../../../docs/modules/memory.md).

## Mechanical flags

- mm_pack: 30 lines, 21 branches (threshold 120 lines / 20 branches)
- 11 buffers with unknown size
- 9 rules with no check

## Technique

```text
  Kernel contiguous memory below 0x07FFAFFF
  Boot framebuffer pool · 44,564,480 B
  D3D FB / depth / resolve bump allocations; reset when all freed
  Optional mode arena: page(Q) + 90,112 B
  Q + RT 2..6 headers over slots; phase masks reject overlap
```

Facts are conservative static candidates; unknown means unresolved.
