/* SPDX-License-Identifier: GPL-2.0-only
 * The staging block's search and the live-range list (#780, #827); see live.h. */
#include "live.h"

void live_add(struct live *L, u32 lo, u32 hi) {
    if (L->n > L->max)
        return; /* already overflowed: the caller refuses */
    for (u32 i = 0; i < L->n;) { /* every range this one overlaps or touches goes into it; the union is then added once */
        struct lrange *r = &L->r[i];
        if ((lo <= r->hi || lo - r->hi == 1) && (r->lo <= hi || r->lo - hi == 1)) {
            if (r->lo < lo) lo = r->lo;
            if (r->hi > hi) hi = r->hi;
            *r = L->r[--L->n]; /* the last one fills its place; look at it next */
            continue;
        }
        i++;
    }
    if (L->n == L->max) {
        L->n = L->max + 1; /* no room for another run */
        return;
    }
    L->r[L->n].lo = lo;
    L->r[L->n].hi = hi;
    L->n++;
}

void live_virtual(struct live *L, u32 va, u32 bytes) {
    for (u32 p = va & ~0xFFFu; p < va + bytes; p += 0x1000) {
        if (!k_valid(p))
            continue;
        u32 ph = k_phys(p) & ~0xFFFu;
        live_add(L, ph, ph + 0xFFF);
    }
}

void live_gather(struct live *L, const struct live_in *in) {
    L->n = 0;
    live_add(L, in->cr3 & ~0xFFFu, (in->cr3 & ~0xFFFu) + 0xFFF);
    for (u32 i = 0; i < 1024 && in->selfmap; i++) {
        u32 e = in->pde[i];
        if ((e & 1) && !(e & 0x80))
            live_add(L, e & ~0xFFFu, (e & ~0xFFFu) + 0xFFF);
    }
    live_virtual(L, in->gdt_base, in->gdt_lim + 1);
    live_virtual(L, in->idt_base, in->idt_lim + 1);
    if (in->fb_bytes)
        live_add(L, in->fb_lo, in->fb_lo + in->fb_bytes - 1);
    live_virtual(L, in->img_va, in->img_bytes);
    live_virtual(L, in->sp - 0x10000, 0x12000);
}

u32 stage_alloc(u32 bytes, u32 cr3, const volatile u32 *pde, u32 *phys, u32 *region, const char **why) {
    for (u32 r = STAGE_REGION_FIRST; r <= STAGE_REGION_LAST; r++) {
        if (pde[r] != 0)
            continue;
        u32 lo = r << 22;
        u32 va = k_alloc(bytes, lo, lo + 0x3FFFFF, 0x1000, 0x4);
        if (!va)
            continue;
        u32 ph = k_phys(va);
        u32 cr3pg = cr3 & ~0xFFFu;
        if (ph < lo || ph + bytes - 1 > lo + 0x3FFFFF || (ph & 0xFFF) || (cr3pg >= ph && cr3pg < ph + bytes)) {
            *why = "BAD BLOCK";
            return 0;
        }
        *phys = ph;
        *region = r;
        *why = 0;
        return va;
    }
    *why = "NO FREE REGION";
    return 0;
}

int stage_layout(u32 stage_phys, u32 stage_bytes, u32 image_len, u32 fb_lo, u32 fb_bytes, const struct live *L, u32 *which) {
    struct lrange target[3] = {{K_PHYS, K_PHYS + image_len - 1}, {PAGE2_PHYS, PAGE2_PHYS + PAGE2_LEN - 1}, {PD_PHYS, PD_PHYS + PD_LEN - 1}};
    struct lrange stage = {stage_phys, stage_phys + stage_bytes - 1}, fb = {fb_lo, fb_lo + fb_bytes - 1};
    *which = 0;
    if (L->n > L->max)
        return LAY_FULL;
    struct lay l = {stage, {STAGE_WIN_LO, STAGE_WIN_HI}, kernel_forbid, 4, target, 3, L->r, L->n};
    int lc = layout_check(&l, which);
    if (lc == LC_WINDOW) return LAY_WINDOW;
    if (lc == LC_FORBID) return LAY_FORBID;
    if (lc == LC_TARGET) return LAY_TARGET;
    if (lc == LC_LIVE) return LAY_LIVE;
    if (range_hit(fb.lo, fb.hi, target, 3) >= 0) return LAY_FB_TARGET;
    if (range_hit(stage.lo, stage.hi, &fb, 1) >= 0) return LAY_FB_STAGE;
    return LAY_OK;
}
