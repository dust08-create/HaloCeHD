# GPU Preemption (`gpu_preempt`)

Reusable NV2A mid-frame software GPU preemption / interrupt scheduler (`src/gpu_preempt.h`, `src/gpu_preempt.c`, `#1171`).

## Purpose
Allows any latency-sensitive GPU pass (occlusion depth raster, async visibility queries, future GPU skinning / transform prep, governor probes) to inject work directly ahead of NV2A's live `PFIFO_DMA_GET` pointer inside an in-flight frame — eliminating full-frame tail latency and CPU↔GPU stalls without touching D3D8 state shadows.

## Design
- **64 bit-packed slots (`GP_MAX_SLOTS = 64`, `32 B` each = `2,048 B`)** + **2-entry frame-deduplicated surface/viewport/view-matrix snapshot table (`256 B`)** + **`GP_MAX_ACTIVE = 4` active body regions (`48 B`)** = **`2,352 B` total BSS** (`<= 4 KB` `bb-memory` static cap, 0 L1 contracts).
- **Zero-cost idle slots:** `gp_arm(tag)` emits a single 4-byte `NEW_JUMP(va + 4)` dword into the pushbuffer and captures Halo's live NV097 state from D3D8 shadows (~0.5 µs CPU, 0 µs GPU when unused).
- **Atomic build-first injection:** Consumers call `gp_claim(min_frame, margin, &sid)`, build their raw NV097 WC body (multiple passes can chain inside one body to amortize the single epilogue), append `gp_emit_epilogue(p, sid)` (exact NV097 surface/viewport/render-state/`0x1E70`/VS/stream-0 restore + return `NEW_JUMP`), and atomically flip the ring slot with `gp_commit(sid, bva, bend, confirm_min)`.
- **Hardware invariants:** `GS_LIN_A8R8G8B8 = 0x12`, `GS_LIN_D24S8 = 0x2E`, `NV097_SET_SHADER_STAGE_PROGRAM = 0x1E70` (never `0x1E60` `SET_COMBINER_CONTROL`), `NEW_JUMP` 1-dword encoding `((phys & 0x0FFFFFFC) | 1)`.

## Verification
- Host unit test: `tools/hosttest/gpu_preempt_test.go` (bit-pack round-trip + struct size / BSS budget assertions).
- Live Xbox verification: zero crashes, zero race losses, clean visual capture under scripted motion (`#1171`).
