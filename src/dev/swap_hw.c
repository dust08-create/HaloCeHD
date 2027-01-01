/* SPDX-License-Identifier: MIT
 * swap_hw.c - #895 (S5c of #806): the machine side of the switch to our kernel, as the game's own MIT code (#included by swap.c after swap_core.c; every flavour, inside the boot-only section H7BOOT, #889 S5e).
 *
 * Clean room. Written from the behaviour in docs/modules/loader.md (what each quiesce stage does and in which order, the picture, the LED signs, the refusal path), the Xbox hardware
 * facts in the SDK documents and the device classes' own register definitions (OHCI, the nForce MAC and AC'97 blocks, the NV2A's PMC), and the PC tests' demands of the trampoline
 * (probe1_test.go checkHandsOver). What was read of loader/ and OXOS, exactly: the numbers of loader/probe1/layout.h and the import ordinals (see swap_core.c); the font
 * table (sw_font) comes from loader/common/font5x7.h, which is licensed MIT OR GPL-2.0-only by owner decision D-arch-334 (33 of the 41 glyphs match it; the rest are drawn here). No other loader/ code and no OXOS code was read otherwise, and nothing of loader/ is included.
 *
 * What is here: the polled SMC (LED signs), the PM timer, PCI configuration of the bus masters, the screen (a text mode of our own: 5x7 glyphs drawn by this file at 2x), the device quiesce
 * (the stages swap.c's ksw_jump runs one by one), and the trampoline (position independent assembly in a global asm block, copied into the stage block by stage_build). */

/* ---- the kernel's calls the machine side needs ---- */
static void sw_irql_high(void) { ((void (__attribute__((fastcall)) *)(u32))kthunk[K_RAISEIRQL])(31u); }       /* KfRaiseIrql(HIGH_LEVEL), the new level in ECX */
static void __attribute__((noreturn)) k_to_dashboard(void) { ((void (SW_SC *)(u32))kthunk[K_TOFIRMWARE])(2u); for (;;) __asm__ volatile("hlt"); }   /* HalReturnToFirmware(quick reboot) */
static u32 sw_mapio(u32 phys, u32 bytes) { return ((u32 (SW_SC *)(u32, u32, u32))kthunk[K_MMMAPIO])(phys, bytes, 0x204u); }   /* PAGE_READWRITE | PAGE_NOCACHE */
static u32 k_ram_pages(void)
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (SW_SC *)(u32 *))kthunk[K_MMSTATS])(mm) < 0) return 0;
    return mm[1];                        /* the total physical pages */
}
#define SELF_MAP 0xC0300000u             /* the page directory through its own entry 0x300 */
static const volatile u32 *pde_ptr(void) { return (const volatile u32 *)SELF_MAP; }

/* ---- the PM timer (3.375 MHz, 24 or 32 bits wide: every difference is masked to 24) ---- */
static u32 pm_now(void) { return kio_in32(0x8008u) & 0xFFFFFFu; }
static void pm_wait_ticks(u32 t) { u32 a = pm_now(); while (((pm_now() - a) & 0xFFFFFFu) < t) ; }
static void pm_wait_ms(u32 ms) { while (ms) { u32 c = ms > 1000u ? 1000u : ms; pm_wait_ticks(c * 3375u); ms -= c; } }

/* ---- the SMC by polling the SMBus host (0xC000: status, +2 control, +4 address, +6 data, +8 command), as kern.c's reset does; the LED signs ---- */
static void smc_w(u32 reg, u32 val)
{
    u32 n, t;
    for (t = 0; t < 20u; t++) {           /* up to 20 tries; one is done when the status shows no error bit (0x24) */
        for (n = 0x20000; n; n--) if (!(kio_in16(0xC000u) & 0x0800u)) break;      /* a transfer of the kernel's still running: wait for the host to go idle */
        kio_out16(0xC000u, 0xFFFFu);
        kio_out8(0xC004u, 0x20); kio_out8(0xC008u, (u8)reg); kio_out8(0xC006u, (u8)val); kio_out8(0xC002u, 0x1A);
        for (n = 0x100000; n; n--) if (kio_in8(0xC000u) & 0x36u) break;
        if (!(kio_in8(0xC000u) & 0x24u)) break;
    }
}
/* the LED: register 7 = 1 (ours), register 8 = a pattern, bit i green and bit 4+i red for the i-th quarter (O orange, R red, G green) */
static void led_raw(u32 v) { smc_w(7u, 1u); smc_w(8u, v); }
#define LED_ALIVE    0x01u               /* G...: the file runs */
#define LED_PICTURE  0x03u               /* GG..: the screen is set */
#define LED_NOSCREEN 0x50u               /* R.R.: no frame buffer */
#define LED_NOMODE   0x71u               /* ORR.: no safe mode word */
#define LED_REFUSED  0x5Fu               /* OGOG: refused before anything stopped, or stopped after a stage */
static void led_stage(u32 n)
{
    static const u8 p[11] = { 0, 0x11, 0x33, 0x77, 0xFF, 0x10, 0x30, 0x70, 0xFA, 0xF5, 0x05 };   /* 1 O... 2 OO.. 3 OOO. 4 OOOO 5 R... 6 RR.. 7 RRR. 8 RORO 9 OROR 10 G.G. */
    led_raw(p[n]);
}

/* ---- PCI configuration, bus 0 function 0 ---- */
static u32 pci_r32(u32 dev, u32 off) { kio_out32(0xCF8u, 0x80000000u | dev << 11 | off); return kio_in32(0xCFCu); }
static void pci_w16(u32 dev, u32 off, u32 v) { kio_out32(0xCF8u, 0x80000000u | dev << 11 | (off & ~3u)); kio_out16(0xCFCu + (off & 2u), (u16)v); }
static const u8 sw_masters[6] = { 2, 3, 4, 5, 6, 9 };      /* USB 0 and 1, the network, the audio processor and AC'97, IDE */
static void pci_masters_off(void)
{
    u32 i, c;
    for (i = 0; i < 6u; i++) {
        c = pci_r32(sw_masters[i], 4u);
        if ((c & 0xFFFFu) != 0xFFFFu) pci_w16(sw_masters[i], 4u, c & 0xFFFFu & ~4u);   /* the command word only: the status bits next to it are write-one-to-clear */
    }
}
/* the IDE bus master's I/O base (device 9, BAR 4); 0 when it is not an I/O base in 0xFF00 to 0xFFF0 */
static u16 ide_bm_base(void)
{
    u32 v = pci_r32(9u, 0x20u), b = v & 0xFFF0u;
    return (v & 1u) && b >= 0xFF00u && b <= 0xFFF0u ? (u16)b : 0;
}
/* primary IDE channel idle (ATA alt-status BSY|DRQ clear and bus-master status active bit 0 clear) */
static u32 ide_idle(u32 bm, u32 ms)
{
    u32 t = pm_now(), lim = ms * 3375u;
    do {
        if (!(kio_in8(0x3F6u) & 0x88u) && !(kio_in8(bm + 2u) & 1u)) return 1;
    } while (((pm_now() - t) & 0xFFFFFFu) < lim);
    return 0;
}

/* ---- text: one line at a time ---- */
char ln[96];
u32 ln_n;
static void s_(const char *s) { while (*s && ln_n < 90u) ln[ln_n++] = *s++; }
static void d_(u32 v)
{
    char t[10]; u32 n = 0;
    do { t[n++] = (char)('0' + v % 10u); v /= 10u; } while (v);
    while (n && ln_n < 90u) ln[ln_n++] = t[--n];
}
static void h_(u32 v, u32 digits)
{
    while (digits-- && ln_n < 90u) ln[ln_n++] = "0123456789ABCDEF"[(v >> (4u * digits)) & 15u];
}

/* ---- the screen: a frame buffer of our own, 32 bits a pixel, the glyphs of a 5x7 face drawn here (rows of 5 bits; A-Z, 0-9 and a few signs) at 2x ---- */
static const u8 sw_font[41][7] = {
    { 0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11 }, { 0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E }, { 0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E }, { 0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E },
    { 0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F }, { 0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10 }, { 0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F }, { 0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11 },
    { 0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E }, { 0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C }, { 0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11 }, { 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F },
    { 0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11 }, { 0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11 }, { 0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E }, { 0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10 },
    { 0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D }, { 0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11 }, { 0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E }, { 0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04 },
    { 0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E }, { 0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04 }, { 0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0A }, { 0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11 },
    { 0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04 }, { 0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F },                                                           /* A-Z */
    { 0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E }, { 0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E }, { 0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F }, { 0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E },
    { 0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02 }, { 0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E }, { 0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E }, { 0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08 },
    { 0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E }, { 0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C },                                                           /* 0-9 */
    { 0, 0, 0, 0, 0, 0, 0 }, { 0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x0C, 0x00 }, { 0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00 }, { 0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C }, { 0x0A, 0x0A, 0x1F, 0x0A, 0x1F, 0x0A, 0x0A } };   /* space : - . # */
static u32 fb_va, fb_ph, fb_w, fb_h, fb_s;       /* the buffer, its size in pixels, the glyph scale */
#define GFX_OK 0u
#define GFX_NOSCREEN 1u
#define GFX_NOMODE 2u
#define NV_REGS 0xFD000000u
static u32 gfx_mode(u32 *w, u32 *h)
{
    u32 res = 0, hd = *(volatile u32 *)(NV_REGS + 0x680820u) & 0xFFFu, vd = *(volatile u32 *)(NV_REGS + 0x680800u) & 0xFFFu, mode, st, pack = 0;
    typedef s32 (SW_SC *avopt_t)(u32, u32, u32, u32 *);
    avopt_t avopt = (avopt_t)kthunk[K_AVOPT];
    /* the kernel's own mode word (it changes nothing), and the width and height the display registers say are on: a real picture is one of a size we can draw in */
    if (avopt(NV_REGS, 0x0Du, 0, &res) >= 0) mode = res; else mode = 0;
    if (mode && hd >= 319u && hd <= 1279u && vd >= 239u && vd <= 719u) { *w = hd + 1u; *h = vd + 1u; return mode; }
    /* no usable picture: the AV pack is read from the SMC (register 4); only the component (HDTV) pack gets a word that is known (640x480 progressive), after a full change is asked for */
    {
        u32 v = 0;
        if (((s32 (SW_SC *)(u32, u32, u32, u32 *))kthunk[K_SMB_READ])(0x21u, 4u, 0, &v) >= 0) pack = v & 0xFFu;
    }
    if (pack != 1u) return 0;
    st = (u32)avopt(NV_REGS, 0x0Cu, 0, &res);
    (void)st;
    *w = 640u; *h = 480u;
    return 0x88070701u;
}
u32 gfx_init(void)
{
    u32 w = 0, h = 0, mode, res = 0;
    mode = gfx_mode(&w, &h);
    if (!mode) return GFX_NOMODE;
    fb_va = k_alloc(w * h * 4u, 0, GS_HIGHEST, 0x1000u, 0x404u);
    if (!fb_va) return GFX_NOSCREEN;
    fb_ph = k_phys(fb_va); fb_w = w; fb_h = h; fb_s = w >= 640u ? 2u : 1u;
    for (res = 0; res < w * h; res++) ((volatile u32 *)fb_va)[res] = 0;
    if (((s32 (SW_SC *)(u32, u32, u32, u32, u32, u32))kthunk[K_AVSET])(NV_REGS, 0, mode, 0x1Eu, w * 4u, fb_va) < 0) return GFX_NOMODE;
    ((s32 (SW_SC *)(u32, u32, u32, u32 *))kthunk[K_AVOPT])(NV_REGS, 9u, 0, &res);   /* the picture on (the kernel leaves it blanked after a launch) */
    return GFX_OK;
}
static u32 gfx_fb_phys(void) { return fb_ph; }
static u32 gfx_fb_dwords(void) { return fb_w * fb_h; }
static u32 gfx_fill_word(u32 rgb) { return rgb & 0xFFFFFFu; }          /* the buffer is X8R8G8B8 */
static u32 gfx_cols(void) { return fb_w / (6u * fb_s); }
static u32 gfx_rows(void) { return fb_h / (8u * fb_s); }
static void gfx_clear_rows(u32 row, u32 n)
{
    volatile u32 *p = (volatile u32 *)fb_va + row * 8u * fb_s * fb_w, *e = (volatile u32 *)fb_va + (row + n) * 8u * fb_s * fb_w;
    if (e > (volatile u32 *)fb_va + fb_w * fb_h) e = (volatile u32 *)fb_va + fb_w * fb_h;
    while (p < e) *p++ = 0;
}
static void gfx_text(u32 col, u32 row, const char *s, u32 rgb)
{
    u32 x0 = col * 6u * fb_s, y0 = row * 8u * fb_s, k, r, c, i, j;
    for (k = 0; s[k]; k++, x0 += 6u * fb_s) {
        char ch = s[k]; u32 g;
        if (ch >= 'a' && ch <= 'z') ch = (char)(ch - 32);
        g = ch >= 'A' && ch <= 'Z' ? (u32)(ch - 'A') : ch >= '0' && ch <= '9' ? 26u + (u32)(ch - '0') : ch == ':' ? 37u : ch == '-' ? 38u : ch == '.' || ch == ',' ? 39u : ch == '#' ? 40u : 36u;
        for (r = 0; r < 7u; r++)
            for (c = 0; c < 5u; c++)
                if ((sw_font[g][r] >> (4u - c)) & 1u)
                    for (i = 0; i < fb_s; i++)
                        for (j = 0; j < fb_s; j++)
                            if (x0 + c * fb_s + j < fb_w && y0 + r * fb_s + i < fb_h) ((volatile u32 *)fb_va)[(y0 + r * fb_s + i) * fb_w + x0 + c * fb_s + j] = rgb;
    }
}

/* ---- the device quiesce: what each stage of ksw_jump does (docs/modules/loader.md, Quiesce stages). Registers are the devices' own: all writes stop a device or mask its interrupt. ---- */
#define MMIO_USB0 0xFED00000u            /* the two OHCI hosts, the network block, AC'97 */
#define MMIO_USB1 0xFED08000u
#define MMIO_NIC  0xFEF00000u
#define MMIO_AC97 0xFEC00000u
static void hw_irq_off(void) { sw_irql_high(); __asm__ volatile("cli" ::: "memory"); }
static void hw_pic_mask(void) { kio_out8(0x21u, 0xFF); kio_out8(0xA1u, 0xFF); }
static void hw_nv_irq_off(void)
{
    static const u32 en[5] = { 0x000140u, 0x002140u, 0x009140u, 0x400140u, 0x600140u };   /* PMC, PFIFO, PTIMER, PGRAPH, PCRTC: interrupt enable */
    u32 i;
    for (i = 0; i < 5u; i++) *(volatile u32 *)(NV_REGS + en[i]) = 0;
}
static void hw_usb_stop(u32 va)           /* OHCI: no interrupts, controller reset (HCR), then the reset state (no list, no frame DMA) */
{
    volatile u32 *r = (volatile u32 *)va;
    u32 t0 = pm_now();
    r[0x14 / 4] = 0xC0000000u;            /* HcInterruptDisable: master and everything */
    r[0x08 / 4] = 1u;                     /* HcCommandStatus.HCR */
    while (r[0x08 / 4] & 1u) {            /* cli-bounded: 250 ms PM-timer deadline -> 0xCF9 cold reset */
        if (((pm_now() - t0) & 0xFFFFFFu) >= 250u * 3375u) {
            kio_out8(0xCF9u, 0x0Eu); for (;;) __asm__ volatile("hlt");
        }
        pm_wait_ticks(4u);
    }
    r[0x04 / 4] = 0;                      /* HcControl: USBRESET, lists off */
}
static void hw_nic_stop(u32 va)           /* the MAC: interrupt mask off, transmitter and receiver off */
{
    volatile u32 *r = (volatile u32 *)va;
    r[0x04 / 4] = 0; r[0x84 / 4] = 0; r[0x94 / 4] = 0;
}
static void hw_audio_stop(u32 va)         /* AC'97's bus master: the PCM in, PCM out, mic and S/PDIF out control registers: run bit off, then a register reset */
{
    static const u16 cr[4] = { 0x10B, 0x11B, 0x12B, 0x17B };
    volatile u8 *r = (volatile u8 *)va;
    u32 i;
    for (i = 0; i < 4u; i++) r[cr[i]] = 0;
    for (i = 0; i < 4u; i++) r[cr[i]] = 2;
}
static void hw_ide_stop(u32 bm) { kio_out8(bm, 0); }
static void hw_gpu_cycle(void)            /* the command fetch and the drawing engine off and on again: idle, nothing queued (the display engines are left on) */
{
    volatile u32 *en = (volatile u32 *)(NV_REGS + 0x200u);
    u32 v = *en;
    *en = v & ~0x1100u;
    pm_wait_ticks(340u);
    *en = v;
    pm_wait_ticks(340u);
}
static void hw_flush(void) { __asm__ volatile("wbinvd" ::: "memory"); }

/* ---- the trampoline: entered by a near call with the stage block's physical address on the stack, running from the block with paging switched off. Position independent: relative jumps
 * and calls only, every datum through EBX (the block) or a fixed physical address. In order: its own GDT and flat segments, paging off, the copy list, the bss, the checksum of the first
 * copy, page 2 zero, the 2BL's page directory at 0xF000, the signs, CR4 / CR3 / CR0, the call into the kernel (the record, a 0 key argument, 'OXOS'). A failed check: result 3, the failure colour and LED,
 * the hold, the SMC power cycle (register 2 = 0x40), halt; paging that stays on: the blue screen and LED, halt. Offsets are swap_core.c's PB_*. ---- */
__asm__(
    ".pushsection .text\n"
    ".intel_syntax noprefix\n"
    ".p2align 4\n"
    ".globl swap_tramp_start\n"
    "swap_tramp_start:\n"
    "    mov ebx, [esp+4]\n"
    "    cld\n"
    "    lgdt [ebx+0x98]\n"
    "    call .Lt_here\n"
    ".Lt_here:\n"
    "    pop eax\n"
    "    lea eax, [eax + (.Lt_cs - .Lt_here)]\n"
    "    push 0x08\n"
    "    push eax\n"
    "    retf\n"
    ".Lt_cs:\n"
    "    mov ax, 0x10\n"
    "    mov ds, ax\n    mov es, ax\n    mov ss, ax\n    mov fs, ax\n    mov gs, ax\n"
    "    lea esp, [ebx+0x1000]\n"
    "    mov eax, cr0\n"                                  /* paging off */
    "    and eax, 0x7FFFFFFF\n"
    "    mov cr0, eax\n"
    "    xor eax, eax\n"
    "    mov cr3, eax\n"
    "    mov eax, cr0\n"
    "    test eax, eax\n"
    "    js .Lt_pg\n"
    "    wbinvd\n"
    "    mov ecx, [ebx+0x10]\n"                           /* the copy list */
    "    lea ebp, [ebx+0x14]\n"
    ".Lt_cp:\n"
    "    test ecx, ecx\n"
    "    jz .Lt_cpd\n"
    "    mov esi, [ebp]\n    mov edi, [ebp+4]\n    push ecx\n    mov ecx, [ebp+8]\n    rep movsb\n    pop ecx\n"
    "    add ebp, 12\n    dec ecx\n    jmp .Lt_cp\n"
    ".Lt_cpd:\n"
    "    mov edi, [ebx+0x44]\n    mov ecx, [ebx+0x48]\n    xor eax, eax\n    rep stosb\n"   /* the bss */
    "    wbinvd\n"
    "    mov esi, [ebx+0x18]\n    mov ecx, [ebx+0x1C]\n    xor edx, edx\n"                   /* the checksum of the kernel's copy */
    ".Lt_sm:\n"
    "    test ecx, ecx\n    jz .Lt_sd\n"
    "    rol edx, 1\n    movzx eax, byte ptr [esi]\n    add edx, eax\n    inc esi\n    dec ecx\n    jmp .Lt_sm\n"
    ".Lt_sd:\n"
    "    cmp edx, [ebx+0x4C]\n    jne .Lt_bad\n"
    "    mov esi, 0x2000\n    mov ecx, 0x400\n"                                              /* page 2 is zero */
    ".Lt_z:\n"
    "    cmp dword ptr [esi], 0\n    jne .Lt_bad\n    add esi, 4\n    dec ecx\n    jnz .Lt_z\n"
    "    mov edi, 0xF000\n    mov ecx, 0x400\n    xor eax, eax\n    rep stosd\n"             /* the page directory: 256 MB identity and at 0x80000000, itself at 0xC0300000 (entry 0x300), the NV2A, flash */
    "    xor ecx, ecx\n"
    ".Lt_pd:\n"
    "    mov eax, ecx\n    shl eax, 22\n    or eax, 0xE3\n    mov [0xF000+ecx*4], eax\n    mov [0xF800+ecx*4], eax\n    inc ecx\n    cmp ecx, 0x40\n    jb .Lt_pd\n"
    "    mov dword ptr [0xFC00], 0xF063\n"
    "    mov dword ptr [0xFFD0], 0xFD0000FB\n    mov dword ptr [0xFFD4], 0xFD4000FB\n    mov dword ptr [0xFFD8], 0xFD8000FB\n    mov dword ptr [0xFFDC], 0xFDC000FB\n"
    "    mov dword ptr [0xFFFC], 0xFFC000E3\n"
    "    mov eax, [ebx+0x58]\n    call .Lt_fill\n"                                          /* the sign: the screen colour and the LED */
    "    mov al, [ebx+0x6C]\n    call .Lt_led\n"
    "    mov eax, [ebx+0x70]\n    call .Lt_wait\n"
    "    mov dword ptr [ebx+0x68], 2\n"
    "    wbinvd\n"
    "    mov eax, 0x610\n    mov cr4, eax\n"                                                  /* CR4, CR3, CR0 as the 2BL leaves them */
    "    mov eax, 0xF000\n    mov cr3, eax\n"
    "    clts\n    fninit\n"
    "    mov eax, 0x80010031\n    mov cr0, eax\n"
    "    push dword ptr [ebx+0x0C]\n    push dword ptr [ebx+0x08]\n    push 0x534F584F\n"
    "    call dword ptr [ebx+0x04]\n"
    ".Lt_halt:\n    hlt\n    jmp .Lt_halt\n"
    ".Lt_bad:\n"                                                                                /* a check failed: the failure sign, the hold, the SMC power cycle */
    "    mov dword ptr [ebx+0x68], 3\n"
    "    mov eax, [ebx+0x5C]\n    call .Lt_fill\n"
    "    mov al, [ebx+0x6D]\n    call .Lt_led\n"
    "    mov eax, [ebx+0x64]\n    call .Lt_wait\n"
    "    mov cx, 0x4002\n    call .Lt_smc\n"
    ".Lt_stop:\n    hlt\n    jmp .Lt_stop\n"
    ".Lt_pg:\n"                                                                                 /* paging still on after the switch off: the blue sign, nothing more */
    "    mov dword ptr [ebx+0x68], 4\n"
    "    mov eax, [ebx+0x60]\n    call .Lt_fill\n"
    "    mov al, [ebx+0x6E]\n    call .Lt_led\n"
    "    jmp .Lt_stop\n"
    ".Lt_fill:\n"                                                                               /* eax = the colour word: the whole screen */
    "    mov edi, [ebx+0x50]\n    mov ecx, [ebx+0x54]\n    rep stosd\n    ret\n"
    ".Lt_wait:\n"                                                                               /* eax = PM ticks (3.375 MHz, 24-bit differences) */
    "    mov esi, eax\n    mov dx, 0x8008\n    in eax, dx\n    and eax, 0xFFFFFF\n    mov edi, eax\n    mov ebp, 0x4000000\n"       /* at most 64 M reads: a PM timer that does not run ends the wait anyway */
    ".Lt_w1:\n"
    "    in eax, dx\n    and eax, 0xFFFFFF\n    sub eax, edi\n    and eax, 0xFFFFFF\n    cmp eax, esi\n    jae .Lt_w2\n    dec ebp\n    jnz .Lt_w1\n.Lt_w2:\n    ret\n"
    ".Lt_led:\n"                                                                                /* al = the pattern: register 7 = 1, register 8 = al */
    "    push eax\n    mov cx, 0x0107\n    call .Lt_smc\n    pop eax\n    mov ch, al\n    mov cl, 8\n    call .Lt_smc\n    ret\n"
    ".Lt_smc:\n"                                                                                /* cl = register, ch = value: one polled SMC write */
    "    movzx edi, cx\n    mov esi, 20\n"                                                   /* up to 20 tries */
    ".Lt_r:\n"
    "    mov cx, di\n    mov dx, 0xC000\n    mov eax, 0x20000\n"
    ".Lt_s1:\n"
    "    push eax\n    in ax, dx\n    test ax, 0x800\n    pop eax\n    jz .Lt_s2\n    dec eax\n    jnz .Lt_s1\n"
    ".Lt_s2:\n"
    "    mov ax, 0xFFFF\n    out dx, ax\n"
    "    mov dx, 0xC004\n    mov al, 0x20\n    out dx, al\n"
    "    mov dx, 0xC008\n    mov al, cl\n    out dx, al\n"
    "    mov dx, 0xC006\n    mov al, ch\n    out dx, al\n"
    "    mov dx, 0xC002\n    mov al, 0x1A\n    out dx, al\n"
    "    mov dx, 0xC000\n    mov ecx, 0x100000\n"
    ".Lt_s3:\n"
    "    in al, dx\n    test al, 0x36\n    jnz .Lt_s4\n    dec ecx\n    jnz .Lt_s3\n"
    ".Lt_s4:\n    test al, 0x24\n    jz .Lt_ok\n    dec esi\n    jnz .Lt_r\n.Lt_ok:\n    ret\n"
    ".globl swap_tramp_end\n"
    "swap_tramp_end:\n"
    ".att_syntax prefix\n"
    ".popsection\n");
