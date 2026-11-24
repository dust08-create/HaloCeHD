/* Retail NTSC 1.0 helpers; mirror the equates in asm/00_header.asm, like the D3D calls.
 * Only use from ordinary game-thread paths, never DPC / bugcheck / crash handlers.
 * FUN_000194d0: stack dst/src/bytes, EAX = dst, caller pops arguments; preserves
 * EBX/ESI/EDI/EBP, no x87/MMX/SSE or mutable global state. See docs/modules/stock.md. */
#ifndef GAME_HELPERS_H
#define GAME_HELPERS_H
#define STOCK_MEMMOVE ((void *(__attribute__((cdecl)) *)(void *, const void *, u32))0x0194D0)
#endif
