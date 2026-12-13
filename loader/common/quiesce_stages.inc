/* SPDX-License-Identifier: GPL-2.0-only
 * Stages 1 to 9 of the device quiesce, as a fragment included inside each program's jump function (probe0's do_jump, probe1's jump): IRQL and interrupts,
 * PICs, NV2A interrupts, USB, NIC, AC97, IDE and bus masters, GPU engines, then the identity map of the staging region's 4 MB (page-directory entry
 * pde_idx, through the self map). It is a fragment and not a function because probe0's two files are byte-identical to the ones the owner ran, and a
 * function boundary changes the compiler's code layout. The caller has in scope: usb0, usb1, nic, ac (mapped register windows or 0), bm (IDE bus-master
 * base), pde_idx, and the hooks of quiesce.h. Stage 10, the jump itself, is the program's own. Derived in part from OXOS (GPL-2.0): loader/NOTICE.md. */
    /* 1 */ stage_begin(1);
    k_raise_irql(31);
    __asm__ volatile("cli" ::: "memory");
    stage_end(1);
    /* 2 */ stage_begin(2);
    outb(0x21, 0xFF);
    outb(0xA1, 0xFF);
    stage_end(2);
    /* 3 */ stage_begin(3);
    *(volatile u32 *)0xFD000140 = 0; /* NV2A interrupts off */
    stage_end(3);
    /* 4 */ stage_begin(4);
    if (usb0) ohci_stop((volatile u32 *)usb0);
    if (usb1) ohci_stop((volatile u32 *)usb1);
    stage_end(4);
    /* 5 */ stage_begin(5);
    if (nic) {
        volatile u32 *n = (volatile u32 *)nic;
        n[0x84 / 4] = 0; /* transmitter off */
        n[0x94 / 4] = 0; /* receiver off */
        for (u32 i = 0; i < 100000 && (n[0x98 / 4] & 1); i++)
            udelay(1);
        n[0x144 / 4] = 0x14; /* TxRxControl: reset */
        (void)n[0x144 / 4];
        udelay(10);
        n[0x144 / 4] = 0x04;
        n[0x104 / 4] = 0;
        n[0x100 / 4] = 0;
        n[0x188 / 4] = 0;
        n[0x004 / 4] = 0;     /* interrupt mask */
        n[0x000 / 4] = 0x1FF; /* acknowledge */
    }
    stage_end(5);
    /* 6 */ stage_begin(6);
    if (ac) {
        ((volatile u8 *)ac)[0x11B] = 0; /* PCM out DMA stopped; the codec's reset line is never touched */
        ((volatile u8 *)ac)[0x17B] = 0; /* S/PDIF out */
    }
    stage_end(6);
    /* 7 */ stage_begin(7);
    if (!ide_idle(bm, 2000)) /* idle again, now that interrupts are off: a transfer may have started since the first check */
        stop(6, "IDE BUSY WITH INTERRUPTS OFF");
    outb(bm, 0); /* IDE bus master command: stop */
    {
        static const u8 devs[] = {2, 3, 4, 5, 6, 9}; /* USB0, USB1, NIC, APU, AC97, IDE: bus mastering off. Not 00:00.1/.2, not the codec. */
        for (u32 i = 0; i < sizeof devs; i++)
            pci_w16(devs[i], 4, (u16)(pci_r32(devs[i], 4) & ~4u));
    }
    stage_end(7);
    /* 8 */ stage_begin(8);
    {
        volatile u32 *pmc = (volatile u32 *)0xFD000200; /* GPU engines: PFIFO and PGRAPH off, then on again */
        u32 en = *pmc;
        *pmc = en & ~0x1100u;
        *pmc = en;
    }
    stage_end(8);
    /* 9 */ stage_begin(9);
    if (pde_ptr()[pde_idx] != 0) /* empty when chosen; checked again right before the write */
        stop(8, "PAGE ENTRY NOT EMPTY");
    pde_ptr()[pde_idx] = (pde_idx << 22) | 0xE3; /* identity map the staging region: 4 MB page, present, writable, accessed, dirty */
    __asm__ volatile("movl %%cr3,%%eax; movl %%eax,%%cr3; wbinvd" ::: "eax", "memory");
    stage_end(9);
