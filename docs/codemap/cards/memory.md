# memory

Reserve and safely reuse backing memory for mod surfaces (`arena_switch`). Keep frame-buffer storage available across video mode changes (`fb_pool_init`); Simulate stock-memory pressure in development builds (`m64_boot`).

State: default-on in release · FB pool; arena_on=0 (S2 off). verification not recorded.
Release cave: <span title="3021 bytes">2.95 KB</span> (includes alignment).

## Routines

- `fb_pool_alloc` — fb_pool_alloc: allocates aligned surface backing from the reserved pool and uses the kernel allocator when the pool cannot serve the request (src/asm/51_fb_pool.asm:50)
- `fb_pool_free` — fb_pool_free: releases surface backing, distinguishing pool-backed blocks from blocks obtained directly from the kernel (src/asm/51_fb_pool.asm:94)
- `arena_switch` — arena_switch applies the optional S2 offscreen layout during GPU-idle res_halo_apply (src/gpu_arena.c:226)
- `fb_pool_init` — fb_pool_init reserves contiguous framebuffer backing from kernel_init before stock D3D creation (src/asm/51_fb_pool.asm:18)
- `sync_screen_alias` — sync_screen_alias: points the game’s screen texture at the frame it will draw or resolve this frame, keeping screen effects attached to the correct buffer (src/asm/51_fb_pool.asm:146)
- `loading_override_present` — loading_override_present: tracks loading frames after presentation and requests the gameplay display mode once loading frames stop (src/asm/51_fb_pool.asm:209)
- `loading_override_tick` — loading_override_tick: requests the loading-screen display mode when loading starts so the enlarged gameplay buffers do not consume loading memory (src/asm/51_fb_pool.asm:181)
- `gsurf_mode_switch_free` — gsurf_mode_switch_free: releases the mod’s mode-dependent frame surfaces while the NV2A is idle for a display change (src/asm/51_fb_pool.asm:85)
- `ar_give` — ar_give: recreates ordinary offscreen storage when the optional shared arena is turned off (src/gpu_arena.c:164)
- `ar_hdr` — ar_hdr: copies a frame description and points it at a validated area of shared storage (src/gpu_arena.c:98)
- `ar_place` — ar_place: checks whether a proposed frame-storage region fits the arena and avoids overlap with another region that is live at the same time (src/gpu_arena.c:81)
- `ar_globals` — ar_globals: redirects stock offscreen-frame pointers to the arena’s replacement descriptions (src/gpu_arena.c:125)
- `ar_hb` — ar_hb: finds the first stored frame header for one stock offscreen target (src/gpu_arena.c:79)
- `ar_page` — ar_page: rounds a storage size up to the required allocation boundary while preparing memory reservations (src/gpu_arena.c:78)
- 33 more supporting routines; request `--card memory --routine NAME` for a contract.

## Hooks

| Stock site / function | Our entry | Stock work at this boundary |
|---|---|---|
| 0x00188971 / 0x001888F0 CDevice_FreeFrameBuffers | `fb_pool_free` | ECX=dev |
| 0x00188B45 / 0x001889F0 CDevice_InitializeFrameBuffers | `fb_pool_alloc` | ECX=dev, pp |
| 0x00188C37 / 0x001889F0 CDevice_InitializeFrameBuffers | `fb_pool_alloc` | ECX=dev, pp |
| 0x00188D0F / 0x001889F0 CDevice_InitializeFrameBuffers | `fb_pool_alloc` | ECX=dev, pp |

## Neighbours

Calls: build (2), crash (2), culler (6), dev (4), gpu (3).
Called by: build (3), culler (1), dev (15), frame (2), gpu (9).

## Buffers and lifetime

- `framebuffer pool reservation (colour / depth / resolve)`: <span title="44564480 bytes">42.5 MB</span>; allocated at boot
- `m64_chunk`: <span title="4096 bytes">4 KB</span>; static in the cave
- `m64_st`: <span title="128 bytes">128 B</span>; static in the cave
- `ar_lay`: <span title="60 bytes">60 B</span>; static in the cave
- `ar_lrel`: <span title="60 bytes">60 B</span>; static in the cave
- `m64_orig`: <span title="16 bytes">16 B</span>; static in the cave
- `slot`: <span title="16 bytes">16 B</span>; static in the cave
- `ar_hslot`: <span title="15 bytes">15 B</span>; static in the cave
- `g_fbpool_base`: <span title="4 bytes">4 B</span>; static in the cave
- `g_fbpool_bump`: <span title="4 bytes">4 B</span>; static in the cave
- `g_fbpool_end`: <span title="4 bytes">4 B</span>; static in the cave
- `g_fbpool_kernel`: <span title="4 bytes">4 B</span>; static in the cave
More: [Full resource inventory](../../../docs/codemap/RESOURCES.md).

## Knobs (source defaults)

- `arena_on=0 (C zero initialization)` (src/gpu_arena.c:68)
- `m64_fbkb=0 (C zero initialization)` (src/dev/mem64.c:43)
- `m64_kb=65536u` (src/dev/mem64.c:43)
- `m64_probe=600u` (src/dev/mem64.c:43)

## Rules and check status

- Own all mod buffers through elastic pass requests with proven lifetimes and explicit scheduler/governor interfaces. [no check yet]
- Take over offscreen passes with a memory-neutral atlas, per-effect formats, dynamic mirror/cloak sizes and shared storage with cloak last. [no check yet]
- Use corrected, dithered 16-bit mirror/cloak with constant alpha zero and 32-bit ripple/sun; preserve stock sun size and provisionally squeeze shadows on mirror frames. [no check yet]

## Mechanical flags

- 8 buffers with unknown size
- 3 rules with no check

## Technique

```text
  Kernel contiguous memory below 0x07FFAFFF
  Boot framebuffer pool · 44,564,480 B
  D3D FB / depth / resolve bump allocations; reset when all freed
  Optional mode arena: page(Q) + 90,112 B
  Q + RT 2..6 headers over slots; phase masks reject overlap
```

Facts are conservative static candidates; unknown means unresolved.
