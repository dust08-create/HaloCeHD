# stock

## Purpose

Describe the exact retail layouts and addresses the migrated code needs (`stock_ptr_t`).
Expose calling conventions through narrow accessors (`stk_*`).
Keep unsafe integer-to-pointer operations at the retail boundary.

## Owns

`src/stock/stock.h`: shadow/camera/BSP/device layouts, offsets and stock-call declarations with static assertions.
Camera 0x2FC6C8, window bounds 0x2FC6F4, frustum vertices 0x2FC7FC, frame counter 0x1F8C70 and device [0x192390] (`stk_cam`, `stk_frame`, `stk_dev`).
D3D's AA-copy protocol addresses (`STK_D3D_AACOPY_SETUP` / `_SAVE` / `_RESTORE`, `STK_D3D_AA_QUAD`, `STK_D3D_FLUSH_STATE`, `STK_D3D_STARTPUSH`), Halo's screen target 0x2E35A4 (`STK_SCREEN_BB`) and the two InitFB tile-skip branches the 1080I patch NOPs (`STK_INITFB_COLOR_TILE` / `_DEPTH_TILE`), used by `src/gpu_resolve.c` (#403, each in `re/names.tsv`).
The render camera copy 0x2FEB90 (window rect +0x2C = 0x2FEBBC, title-safe rect +0x34 = 0x2FEBC4: `STK_RENDER_CAMERA`) and the local player count pointer 0x2FAD20 (`STK_LOCAL_PLAYERS`), used by `src/gpu_hybrid.c` (#408, each in `re/names.tsv`).
The associated shadow assembly thunks are owned by shadows in the module map, while implementing this layer’s ABI contract.

Files: `src/stock/stock.h`.

## Does NOT own

No feature policy, general allocator or writable copy of D3D state.
The one-table stock/patch generator is a required direction, not a tool present here.

## Entry points and who calls them

HAL and shadows call `stk_*` accessors and stock-call wrappers.
`STOCK_MODEL` substitutes prototypes for hosted/model fixtures; production uses the retail addresses (`src/stock/stock.h`, `tests/cbmc/scis_harness.c`).

## Budgets



Header-only release object: zero separate bytes; inline accessors are charged to callers (`gate/crates/build`, cmod.rs). Per-frame GPU work: no independently owned pass.

## Rules

- Keep retail addresses, layouts and unsafe pointer conversions at the stock boundary with relied-upon sizes and offsets asserted. [no check yet]

## Design

Stock handles/addresses use wrapper types and every relied-upon layout is size/offset asserted. Packed values use explicit shifts/masks rather than compiler bitfields (`stock_ptr_t`, `_Static_assert`, `stk_rd16`, `stk_rd32`). The current header is a hand-maintained shadow/scissor subset; generated full-stock coverage and the shared patch source are not implemented (`gate rules`, gate/crates/ctx/src/rules.rs, `src/asm/11_patch_table.asm`).

Legacy shared game helpers remain in `src/game_helpers.h`: `STOCK_MEMMOVE` use the retail cdecl helper at 0x194D0, with no float or mutable global state. They are ordinary game-thread helpers, excluded from DPC, bugcheck and crash paths (the header contract and `STOCK_MEMMOVE` in `src/asm/00_header.asm`).

## Open questions

Generating stock layouts, addresses, thunks and patches from one source table remains open.
Trust/evidence changes to retail names/types belong in the RE ledgers (`re/names.tsv`, `re/types.h`).
