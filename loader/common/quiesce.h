/* SPDX-License-Identifier: GPL-2.0-only
 * The device quiesce shared by probe0 and probe1 (#776, #780): the ten stages of probe 0 that were proven on the owner's 1.6 under Cerbios, moved here
 * unchanged so both programs run the same text. Included once by each program's main.c, which defines the three hooks declared below
 * (stop, stage_begin, stage_end) and the PDE write for its own staging region. Derived in part from OXOS (GPL-2.0, v0.6.9): see loader/NOTICE.md. */
#ifndef LOADER_QUIESCE_H
#define LOADER_QUIESCE_H

#include "common.h"

#define SELF_MAP 0xC0300000u

static void __attribute__((noreturn)) stop(u32 after_stage, const char *why); /* after stage 1 nothing can return to the host kernel: say why, wait for power off */
static void stage_begin(u32 n);
static void stage_end(u32 n);

static volatile u32 *pde_ptr(void) { return (volatile u32 *)SELF_MAP; }

/* The IDE bus-master I/O base (PCI 00:09.0 register 0x20): 0 unless it is an I/O base in the range the MCPX uses (0xFF00-0xFFF0, 16-byte aligned). */
static u16 ide_bm_base(void) {
    u32 bar4 = pci_r32(9, 0x20);
    u32 base = bar4 & 0xFFFC;
    if (!(bar4 & 1) || (bar4 >> 16) != 0 || base < 0xFF00 || base > 0xFFF0 || (base & 0xF))
        return 0;
    return (u16)base;
}

static u32 mapio(u32 phys, u32 dev, u32 bar_off) {
    if ((pci_r32(dev, bar_off) & ~0xFFFu) != phys || !(pci_r32(dev, 4) & 2))
        return 0; /* not where we expect, or memory decode off: leave it alone */
    return k_mapio(phys, 0x1000);
}

/* The disk is idle: not busy, no data request, bus master not active. Waits up to ms milliseconds. */
static int ide_idle(u16 bm, u32 ms) {
    for (u32 i = 0; i <= ms; i++) {
        u8 st = inb(0x3F6);
        u8 b = inb((u16)(bm + 2));
        if (!(st & 0x88) && !(b & 1))
            return 1;
        pm_wait_ms(1);
    }
    return 0;
}

static void ohci_stop(volatile u32 *r) {
    r[0x14 / 4] = 0xC000007F; /* HcInterruptDisable: all */
    r[0x04 / 4] = 0;          /* HcControl: USB reset state, every list off */
    r[0x08 / 4] = 1;          /* HcCommandStatus: host controller reset */
    for (u32 i = 0; i < 100 && (r[0x08 / 4] & 1); i++)
        udelay(1);
    r[0x04 / 4] = 0;          /* back to the reset state the reset leaves suspend in */
}

/* Stages 1 to 9 of the quiesce are the fragment quiesce_stages.inc, included inside each program's jump function. */

#endif
