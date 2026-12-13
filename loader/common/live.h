/* SPDX-License-Identifier: GPL-2.0-only
 * The staging block's search and the live-range list (#780, #827): what the loader must keep the staging block away from, read from the running machine,
 * and where a block may come from. One copy for probe1 and the game's cave (src/dev/swap.c). Needs the kernel calls k_alloc, k_phys and k_valid
 * (common.h; the cave answers them through its export table). Integer only. Licence: loader/NOTICE.md. */
#ifndef LOADER_LIVE_H
#define LOADER_LIVE_H

#include "check.h"

/* A list of physical ranges kept in caller memory (probe1 and the cave: the staging block at ST_LIVE, LIVE_MAX entries). n counts past max when the list
 * overflowed (it is max + 1 then, and stays), so the caller refuses instead of checking against a short list. */
struct live { struct lrange *r; u32 n, max; };

/* Adds [lo, hi] (inclusive). A range that overlaps or touches one already in the list grows it (and the ranges it now touches are folded in), so the
 * 750 pages of the game, which lie in a few physical runs, make a few entries and not 750. */
void live_add(struct live *L, u32 lo, u32 hi);
/* The physical pages behind a virtual range, those that are mapped. */
void live_virtual(struct live *L, u32 va, u32 bytes);

/* What live_gather reads the machine from: the loader / game reads these from the CPU (cr3, GDTR, IDTR, esp) and its own image. */
struct live_in {
    u32 cr3, selfmap;               /* selfmap: the page directory is mapped at SELF_MAP (quiesce.h): page tables can be listed */
    const volatile u32 *pde;        /* the page directory through that map */
    u32 gdt_base, gdt_lim, idt_base, idt_lim;
    u32 fb_lo, fb_bytes;            /* the screen buffer (0 bytes: none) */
    u32 img_va, img_bytes;          /* the running image (the loader's, or the game's from 0x10000) */
    u32 sp;                         /* the stack pointer: the pages around it */
};
/* The page directory in CR3 and every page table it points to, the GDT, the IDT, the screen buffer, the image and the pages around the stack. */
void live_gather(struct live *L, const struct live_in *in);

/* The whole layout check of a staging block (#780, CONTRACT section 5), one copy: it lies in the window, outside what the kernel keeps, outside the three
 * copy targets (the kernel image at K_PHYS for image_len bytes, page 2, the page directory at 0xF000), outside everything live, and the screen buffer
 * (fb_bytes at fb_lo) is neither a copy target nor the block. *which is the index in the list that was hit (the forbidden, target or live list). */
enum { LAY_OK = 0, LAY_FULL = 1, LAY_WINDOW = 2, LAY_FORBID = 3, LAY_TARGET = 4, LAY_LIVE = 5, LAY_FB_TARGET = 6, LAY_FB_STAGE = 7 };
int stage_layout(u32 stage_phys, u32 stage_bytes, u32 image_len, u32 fb_lo, u32 fb_bytes, const struct live *L, u32 *which);

/* One allocation for the staging block inside one empty 4 MB region of RAM 16 MB to 60 MB (STAGE_REGION_FIRST..LAST: the region's page-directory entry
 * is 0, and the block lies in it, page aligned, not holding CR3's page). Returns the virtual address and sets *phys and *region, or returns 0 and sets *why
 * to the reason text. Needs pde (the self map) and k_alloc. */
u32 stage_alloc(u32 bytes, u32 cr3, const volatile u32 *pde, u32 *phys, u32 *region, const char **why);

#endif
