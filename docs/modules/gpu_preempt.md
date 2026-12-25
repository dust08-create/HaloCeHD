# GPU Preemption (`gpu_preempt`)

Reusable NV2A mid-frame software GPU preemption / interrupt scheduler (`src/gpu_preempt.h`, `src/gpu_preempt.c`, `#1171`).

## Purpose
Allows any latency-sensitive GPU pass (occlusion depth raster, async visibility queries, future GPU skinning / transform prep, governor probes) to inject work directly ahead of NV2A's live `PFIFO_DMA_GET` pointer inside an in-flight frame — eliminating full-frame tail latency and CPU↔GPU stalls without touching D3D8 state shadows.

## Design
- **128 bit-packed slots (`GP_MAX_SLOTS = 128`, `32 B` each = `4,096 B`)** + **8-entry rotating frame/window-deduplicated surface/viewport/view-matrix snapshot table (`1,024 B`)** + **`GP_MAX_ACTIVE = 4` active body regions (`48 B`)** = **`5,168 B` (~5.1 KB) total BSS** (0 L1 contracts; holds 2 full in-flight frames `N-1` + `N` at ~56 slots/frame plus planar-reflection/split-screen windows simultaneously).
- **Automatic draw-call-paced slotting (`gp_draw_tick`):** Post-draw hooks on `D3DDevice_DrawIndexedVertices` (`0x1842D0` / `div_hook`) and `D3DDevice_DrawVertices` (`0x184230` / `dv_hook`) gate on a single 16-bit `gp_gate` check (`active==1 && in_preempt==0`) across all 3D windows (main, planar mirrors, split-screen) and self-adapt draw/byte stride to `~56` slots/frame with zero manual per-phase code.
- **Zero-cost idle slots:** `gp_arm(tag)` emits a single 4-byte `NEW_JUMP(va + 4)` dword into the pushbuffer and captures Halo's live NV097 state from D3D8 shadows (~0.5 µs CPU, 0 µs GPU when unused).
- **Atomic build-first nearest-ahead injection:** Consumers call `gp_claim` / `gp_claim_ps(min_frame, margin, want_ps, &sid)` (supporting `N-1` + `N` under `inflight=2` triple buffering), build their raw NV097 WC body (multiple passes can chain inside one body to amortize the single epilogue), append `gp_emit_epilogue(p, sid)` (exact NV097 surface/viewport/render-state/`0x1E70`/VS/stream-0 restore + return `NEW_JUMP`), and atomically flip the ring slot with `gp_commit(sid, bva, bend, confirm_min)`.
- **Hardware invariants:** `GS_LIN_A8R8G8B8 = 0x12`, `GS_LIN_D24S8 = 0x2E`, `NV097_SET_SHADER_STAGE_PROGRAM = 0x1E70` (never `0x1E60` `SET_COMBINER_CONTROL`), `NEW_JUMP` 1-dword encoding `((phys & 0x0FFFFFFC) | 1)`.

## Verification
- Host unit test: `tools/hosttest/gpu_preempt_test.go` (bit-pack round-trip + struct size / BSS budget assertions).
- Live Xbox verification: zero crashes, zero race losses, clean visual capture under scripted motion (`#1171`).
