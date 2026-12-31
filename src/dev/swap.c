/* SPDX-License-Identifier: MIT
 * swap.c - #827 (#806 S4c, D-arch-296), #841 (S4d), #895 (S5c), #889 (S5e): the game's own switch to our kernel. Every flavour, inside the boot-only section H7BOOT (#included by
 * src/dev/boot_sec.c; 0 bytes in the resident cave, the section is freed after the boot).
 *
 * MIT, clean room (#895): nothing under loader/ (GPL-2.0-only, the standalone probe1) is compiled into the .xbe any more. This file and swap_core.c, swap_hw.c were written from the behaviour in
 * docs/modules/loader.md, the hand-over record's format, FIPS 180-4 and the PC tests, not from the loader's sources (what was read of loader/ is listed in the headers of swap_core.c and swap_hw.c; the font table of swap_hw.c is open, see there).
 * What is where: swap_core.c = SHA-256, the kernel file's checks, the live ranges, the layout checks, the stage block (parameters, GDT, trampoline copy, record version 5), the read-only file
 * reads (xbe, host partitions); swap_hw.c = the polled SMC and LEDs, PCI, the PM timer, the screen, the device quiesce, the trampoline (assembly in a global asm block, position independent);
 * this file = the kernel calls' table (swap_bind: the cave has no import table, so the table is filled from the kernel's export table), the checks in probe order (kswap_check), the refusal
 * screen, the jump, and S4d's wiring (ks_front, ks_idcheck, ksw_run).
 *
 * Integer only (no MMX / SSE: one-shot work at boot, no FPU state to save; the SHA-256 is a serial chain of 32-bit rotates and adds, and a packed form would not shorten it; the copies are
 * done by the trampoline's own rep movsb, with paging off): size matters more than speed here. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#include "../kio.h"
/* the kernel's entry points by number, in the order of the table kthunk (the ordinals of xboxkrnl are sw_ord's) */
enum { K_RAISEIRQL, K_SMB_READ, K_TOFIRMWARE, K_MMALLOC, K_MMPHYS, K_MMVALID, K_MMSTATS, K_MMMAPIO, K_MMUNMAPIO, K_KVERSION, K_IMAGENAME, K_AVOPT, K_AVSET,
       K_NTCREATE, K_NTREAD, K_NTCLOSE, K_NTIOCTL, K_SYSTIME, K_COUNT };
static const u16 sw_ord[K_COUNT] = { 160, 45, 49, 166, 173, 174, 181, 177, 183, 324, 326, 2, 3, 190, 219, 187, 196, 154 };
u32 kthunk[K_COUNT + 1];                 /* the kernel's entry points, filled by swap_bind */
#define SW_SC __attribute__((stdcall))
/* (#841) the staging block and the screen buffer. #889 S5e: from the boot section (BOOT_SEC: every flavour) the kernel's MmAllocateContiguousMemoryEx itself (kthunk, swap_bind), so release and
 * playtest link no dev memory (dv_mem.c); nothing is given back, and nothing needs to be: after k_alloc the run either swaps or refuses to the dashboard (ksw_run never returns to the game).
 * Elsewhere (the PC tests' builds) the cave's dev memory as before (dv_mem, the cap). */
#ifdef BOOT_SEC
u32 k_alloc(u32 bytes, u32 lowest, u32 highest, u32 align, u32 prot) { return ((u32(SW_SC *)(u32, u32, u32, u32, u32))kthunk[K_MMALLOC])(bytes, lowest, highest, align, prot); }
#else
u32 k_alloc(u32 bytes, u32 lowest, u32 highest, u32 align, u32 prot) { return dv_contig_alloc(bytes, lowest, highest, align, prot); }
#endif
u32 k_phys(u32 va) { return ((u32(SW_SC *)(u32))kthunk[K_MMPHYS])(va); }
u32 k_valid(u32 va) { return ((u32(SW_SC *)(u32))kthunk[K_MMVALID])(va) & 0xFF; }
#undef SW_SC
#include "swap_core.c"
#include "swap_hw.c"


/* The kernel's entry points: in H7BOOT (BOOT_SEC), read directly from the XBE's extended kernel import thunk table
 * h7_kthunk[] (resolved by Stock, Cerbios, StellarOS, and OXOS — including Stellar 0xC10Dxxxx hooks, with zero
 * 0x80010000 export-table walks). In PC tests (!BOOT_SEC), read from the fake kernel's export table. */
#ifdef BOOT_SEC
static const u8 sw_idx[K_COUNT] = {
    91,  /* 160 KfRaiseIrql */
    134, /*  45 HalReadSMBusValue (extra) */
    48,  /*  49 HalReturnToFirmware */
    66,  /* 166 MmAllocateContiguousMemoryEx */
    99,  /* 173 MmGetPhysicalAddress */
    136, /* 174 MmIsAddressValid (extra) */
    29,  /* 181 MmQueryStatistics */
    137, /* 177 MmMapIoSpace (extra) */
    138, /* 183 MmUnmapIoSpace (extra) */
    139, /* 324 XboxKrnlVersion (extra) */
    140, /* 326 XeImageFileName (extra) */
    104, /*   2 AvSendTVEncoderOption */
    105, /*   3 AvSetDisplayMode */
    53,  /* 190 NtCreateFile */
    52,  /* 219 NtReadFile */
    11,  /* 187 NtClose */
    65,  /* 196 NtDeviceIoControlFile */
    135  /* 154 KeSystemTime (extra) */
};
#endif
void swap_bind(void)
{
    u32 i;
#ifdef BOOT_SEC
    for (i = 0; i < K_COUNT; i++) kthunk[i] = h7_kthunk[sw_idx[i]];
#else
    for (i = 0; i < K_COUNT; i++) kthunk[i] = (u32)kx_export(sw_ord[i]);
#endif
}

/* The pinned kernel (src/recipe/kernel.tsv, -D by the build): size and SHA-256 as bytes. 0 when the build carries no pin. */
static u32 swap_pin(struct kexpect *e)
{
#ifdef KS_SIZE
    static const u32 want[8] = { KS_H0, KS_H1, KS_H2, KS_H3, KS_H4, KS_H5, KS_H6, KS_H7 };
    u32 i;
    e->size = KS_SIZE;
    for (i = 0; i < 32u; i++) e->sha[i] = (u8)(want[i >> 2] >> (24u - 8u * (i & 3u)));
    return 1;
#else
    (void)e;
    return 0;
#endif
}

/* What swap_prepare needs. The staging block (stage_alloc, ST_IMAGE + the file's pages + STAGE_SLACK bytes) already holds the kernel file at ST_IMAGE (read_file_at: the
 * section H7KRNL of the running xbe); the kernel takes no key block (#834: the key argument is 0); env describes the running machine (CR3, the page directory through its self map, GDT, IDT, the screen
 * buffer, the image from 0x10000, the stack pointer: the loader reads them from the CPU, S4d does the same). */
struct swap_in {
    u32 stage_va, stage_phys, stage_bytes;
    u32 image_len;                       /* bytes at ST_IMAGE */
    struct live_in env;
    u32 fill_jump, fill_bad, fill_pg;    /* screen fills in the frame buffer's pixel format */
    const char *game; u32 game_len;      /* the game's path for the record */
    const struct host_part *parts;       /* the host's partitions (PARTS_COUNT entries) */
    u32 time_lo, time_hi;                /* the host kernel's KeSystemTime */
};
/* swap_prepare's result: 0, or 1 / 2 / 3 the kernel file's size / SHA-256 / header (KF_*), 4 no pin in this build, 16 + LAY_* a layout refusal (*which: the list's index),
 * 32 + STAGE_* stage_build's refusal. On 0 the stage block is ready for the quiesce and the trampoline (the call at ph + TR_CODE); nothing was started. */
#define SW_NOPIN 4u
u32 swap_prepare(const struct swap_in *in, u32 *which)
{
    struct kexpect ex; struct kinfo ki; struct live live; struct stage_args sa; u8 *P = (u8 *)in->stage_va; u32 rc;
    if (!swap_pin(&ex)) return SW_NOPIN;
    rc = (u32)kfile_check(P + ST_IMAGE, in->image_len, &ex, &ki);
    if (rc) return rc;
    live.r = (struct lrange *)(P + ST_LIVE); live.max = LIVE_MAX;
    live_gather(&live, &in->env);
    rc = (u32)stage_layout(in->stage_phys, in->stage_bytes, ki.image_len, in->env.fb_lo, in->env.fb_bytes, &live, which);
    if (rc) return 16u + rc;
    sa = (struct stage_args){ P, in->stage_phys, ki.entry, ki.image_len, 0, in->env.fb_lo, in->env.fb_bytes / 4u, in->fill_jump, in->fill_bad, in->fill_pg,
                              in->game, in->game_len, in->parts, in->time_lo, in->time_hi, ex.sha };
    rc = (u32)stage_build(&sa);
    return rc ? 32u + rc : 0;
}

/* ======================= #841 S4d (D-arch-311..313): the game switches to our kernel from the cave =======================
 * Where: boot_main (boot_sec.c: release and playtest directly; dev through kread.c's ks_boot), called by ks_first, the first statement of fx_ini_load (after the kernel exports resolve; before the ini read, SV_BOOT and ud_boot, so nothing is written on
 * the host kernel before the quiesce, #891; dev_boot only stores pointers). The swap is on unless the marker file D:\kswap.skip exists beside the xbe (playtest and dev only: a release build never looks, #889 S5e, D-arch-316; D-arch-303, D-arch-318; the ini key kswap= and the dry mode are gone, D-arch-324). The order is probe1's, with this file's sources: the host's partitions (read only), a staging block (stage_alloc), the section H7KRNL of the
 * RUNNING xbe read once straight into it (read_file_at: FILE_OPEN, read access, one open), SHA-256 against the pin, the live-range list (adjacent pages merged), stage_build (hand-over
 * record version 5, the key argument 0), the device quiesce and the trampoline. A refusal draws 'KSWAP REFUSED: <reason>' and 'NOTHING STARTED, NOTHING WRITTEN', waits 20 s and goes to the
 * host's dashboard; nothing was written (D-arch-311); no tray guard (D-arch-312: an agent puts the marker file); the swap costs +3-5 s once per cold start (D-arch-313).
 * ks_state (peek): 9 = our kernel with the pinned SHA runs (ks_id 1): nothing done and S1's re-read skipped; (10 retired, D-arch-325); 11 = refused (ks_why
 * the KR_ code). The pure parts (ks_front, kswap_check, ksw_text) are run by the tests on the x86 interpreter; the rest touches the machine (ksw_run, ksw_jump). */
#define KS_HDR       0x10000u          /* the image header: where the loader maps it (the section table pointer is a VA inside it) */
#ifdef BOOT_SEC
extern u32 ks_state, ks_why, ks_id, ks_idw;   /* #900: the results stay in the cave (src/dev/bootsec.c) when this file runs from the boot section, which is freed after the boot */
#else
u32 ks_state, ks_why;
u32 ks_id, ks_idw;
#endif

/* the section row named H7KRNL: 1 = found (*raw and *rsz set) */
static u32 ks_find(u32 *raw, u32 *rsz)
{
    const u8 *hd = (const u8 *)KS_HDR; u32 n = *(const u32 *)(hd + 0x11C), tab = *(const u32 *)(hd + 0x120), hs = *(const u32 *)(hd + 0x108), i, k;
    static const char nm[7] = "H7KRNL";
    if (n == 0 || n > 64u || hs < 0x200u || hs > 0x4000u || tab < KS_HDR || tab + 0x38u * n > KS_HDR + hs) return 0;
    for (i = 0; i < n; i++) {
        const u32 *s = (const u32 *)(tab + 0x38u * i); const char *c = (const char *)s[5];
        if ((u32)c < KS_HDR || (u32)c + 7u > KS_HDR + hs) continue;
        for (k = 0; k < 7u && c[k] == nm[k]; k++) ;
        if (k < 7u) continue;
        *raw = s[3]; *rsz = s[4];
        return 1;
    }
    return 0;
}
/* #817 (S2, D-arch-296): the kernel id. The fork's record version 5 carries the SHA-256 of the kernel file the loader copied; the kernel keeps it across quick restarts and
 * exports it as data, ordinal 447 oxos_kernel_id: 48 bytes = Magic 'OXKI', Size 48, Version 1, Flags (bit 0: the SHA is a loader's), Sha[32] (the digest's bytes in order).
 * The check reads that block (kx_has first: a stock, Cerbios or older OXOS table ends before 447) and compares the 32 bytes with the pin.
 * PC (xbx peek ks_id, ks_idw): 1 = match; 2 = the kernel names a SHA and it differs from the pin; 3 = no export 447 (stock, Cerbios, a flashed older OXOS); 4 = 447 exists and
 * names no SHA (no hand-over, or an older loader); 5 = its block is not what this reads (magic, size or version); 8 = the build carries no pin. ks_idw = the first four bytes
 * of the kernel's SHA as a big-endian word (compare KS_H0), 0 when none. Run once (second call returns at once). */
void ks_idcheck(void)
{
    if (ks_id) return;
#ifdef KS_SIZE
    struct kexpect ex;
    const u8 *b; u32 i;
    swap_pin(&ex);
#ifdef BOOT_SEC
    {
        const u8 *kb = (const u8 *)0x80010000u;
        u32 nt, ed, base_ord, nf, fn_rva, idx, rva;
        /* #976: StellarOS strips (or unmaps) the kernel PE header at 0x80010000. Always probe via MmIsAddressValid
         * (k_valid, imported from h7_kthunk[]) before every read; an unmapped or stripped header (empty export
         * directory / count 0) immediately classifies as host kernel (ks_id = 3 -> KA_GO swap to OXOS). */
        if (!kthunk[K_MMVALID] || !k_valid(0x80010000u)) { ks_id = 3; return; }
        nt = *(const u32 *)(kb + 0x3Cu);
        if (nt < 0x40u || nt > 0x1000u || !k_valid(0x80010000u + nt + 0x7Cu)) { ks_id = 3; return; }
        if (*(const u32 *)(kb + nt) != 0x4550u) { ks_id = 3; return; }
        ed = *(const u32 *)(kb + nt + 0x78u);
        if (!ed || ed >= 0x200000u || !k_valid(0x80010000u + ed + 0x10u) || !k_valid(0x80010000u + ed + 0x20u)) { ks_id = 3; return; }
        base_ord = *(const u32 *)(kb + ed + 0x10u);
        nf = *(const u32 *)(kb + ed + 0x14u);
        fn_rva = *(const u32 *)(kb + ed + 0x1Cu);
        if (!nf || !fn_rva || fn_rva >= 0x200000u || 447u < base_ord) { ks_id = 3; return; }
        idx = 447u - base_ord;
        if (idx >= nf || !k_valid(0x80010000u + fn_rva + 4u * idx) || !k_valid(0x80010000u + fn_rva + 4u * idx + 3u)) { ks_id = 3; return; }
        rva = *(const u32 *)(kb + fn_rva + 4u * idx);
        if (!rva || rva >= 0x200000u || !k_valid(0x80010000u + rva) || !k_valid(0x80010000u + rva + 47u)) { ks_id = 3; return; }
        b = kb + rva;
    }
#else
    if (!kx_has(447u)) { ks_id = 3; return; }
    b = (const u8 *)kx_export(447u);
#endif
    if (*(const u32 *)b != 0x494B584Fu || *(const u32 *)(b + 4) != 48u || *(const u32 *)(b + 8) != 1u) { ks_id = 5; return; }
    if (!(*(const u32 *)(b + 12) & 1u)) { ks_id = 4; return; }
    ks_idw = (u32)b[16] << 24 | (u32)b[17] << 16 | (u32)b[18] << 8 | b[19];
    for (i = 0; i < 32u && b[16u + i] == ex.sha[i]; i++) ;
    ks_id = i == 32u ? 1u : 2u;
#else
    ks_id = 8;
#endif
}

/* What ks_boot does first: the kernel that runs decides. Our kernel with the pinned SHA: nothing (S1's re-read is skipped too). With no marker, EVERY other kernel goes (D-arch-325, D-arch-321): stock, Cerbios, any other or older OXOS (ks_id 2..5), and a build with no pin (ks_id 8: ksw_run
 * refuses with KR_NOPIN; a player never stays on the host kernel, D-arch-316). With the marker: the S1 read as before. mode: 1 swap (no marker file), 0 off (the marker D:\kswap.skip exists). */
enum { KA_NONE = 0, KA_NOOP = 1, KA_GO = 3 };
u32 ks_front(u32 mode)
{
    ks_idcheck();
    if (ks_id == 1u) { ks_state = 9; return KA_NOOP; }
    if (!mode) return KA_NONE;
    return KA_GO;
}

/* The refusal reasons. 1..4, 17..23 and 33..37 are swap_prepare's own results (it returns 0, 1 / 2 / 3 the file's size / SHA-256 / header, 4 no pin, 16 + LAY_*, 32 + STAGE_*). */
enum {
    KR_OK = 0, KR_SIZE = 1, KR_HASH = 2, KR_HEADER = 3, KR_NOPIN = 4,
    KR_FULL = 17, KR_WINDOW = 18, KR_FORBID = 19, KR_TARGET = 20, KR_LIVE = 21, KR_FB_TARGET = 22, KR_FB_STAGE = 23,
    KR_TRAMP_BIG = 33, KR_TRAMP_COPY = 34, KR_BAD_GAME = 35, KR_NO_PARTS = 36, KR_NO_SHA = 37,
    KR_RAM = 64, KR_PATH, KR_SELFMAP, KR_PSE, KR_NOREGION, KR_BADBLOCK, KR_NOSEC, KR_SECSMALL, KR_READ, KR_SHORT, KR_NOFB, KR_IDE_BASE, KR_IDE_BUSY, KR_CHANGED
};

/* The machine as the checks see it. The run fills it from the CPU, the screen and the kernel; a test fills it by hand. In: up to sec_size / time_hi. Out: the rest. */
struct ksw {
    u32 ram_pages, cr3, cr4, selfmap;
    const volatile u32 *pde;                  /* the page directory through its self map */
    u32 gdt_base, gdt_lim, idt_base, idt_lim, fb_lo, fb_bytes, img_va, img_bytes, sp;
    u32 fill_jump, fill_bad, fill_pg;
    const char *game; u32 game_len;           /* this xbe's own path (XeImageFileName): the game the kernel starts */
    u32 sec_raw, sec_size;                    /* the section H7KRNL's raw offset and size (0 size: none) */
    u32 time_lo, time_hi;                     /* the host kernel's KeSystemTime */
    u32 stage_va, stage_phys, stage_bytes, stage_region, arg;
    struct host_part parts[PARTS_COUNT];
    const char *rec; u32 rec_len;             /* the game's path as the record carries it ("root;rest", ks_recpath, #893); rec_len 0: game itself */
};

/* #893: the record's game path in the launch's own form "root;rest", so the kernel makes root the D: of the game (a dev build started from h720dev\xbx\ keeps the game root as D:
 * and its saves folder). img: this xbe's path, root: the target of the D: link (rn characters, no trailing backslash). When img is root\rest (case-insensitive, a backslash
 * after root, a rest, no ';' anywhere) the result is img with that backslash turned into ';' (same length) written to out (cap with the NUL) and its length is returned;
 * else 0: the caller keeps img, whose own folder is D: as before. */
static u32 ks_recpath(char *out, u32 cap, const char *root, u32 rn, const char *img, u32 in)
{
    u32 i;
    if (!rn || in <= rn + 1u || in + 1u > cap || img[rn] != '\\') return 0;
    for (i = 0; i < rn; i++) {
        char a = img[i], b = root[i];
        if (a >= 'A' && a <= 'Z') a += 32;
        if (b >= 'A' && b <= 'Z') b += 32;
        if (a != b) return 0;
    }
    for (i = 0; i < in; i++) if (img[i] == ';') return 0;
    for (i = 0; i < in; i++) out[i] = img[i];
    out[rn] = ';'; out[in] = 0;
    return in;
}

/* Every check up to the staged block, probe1's order (cheap ones first). 0 = all passed and the block is ready for the quiesce; else a KR_ code (K->arg: its number). */
u32 kswap_check(struct ksw *K)
{
    static const char hd[] = "\\device\\harddisk0\\";
    struct kexpect ex; struct swap_in in; const char *why = 0; u32 rc, got = 0, which = 0, i;
    K->arg = 0;
    if (!swap_pin(&ex)) return KR_NOPIN;
    if (K->ram_pages < 16384u) { K->arg = K->ram_pages / 256u; return KR_RAM; }
    for (i = 0; i < sizeof hd - 1; i++)
        if (i >= K->game_len || (K->game[i] >= 'A' && K->game[i] <= 'Z' ? K->game[i] + 32 : K->game[i]) != hd[i]) return KR_PATH;
    if (!K->sec_size) return KR_NOSEC;
    if (K->sec_size < ex.size) return KR_SECSMALL;
    if (!K->selfmap) return KR_SELFMAP;
    if (!(K->cr4 & 0x10u)) return KR_PSE;
    parts_query(K->parts);                    /* the host still runs: its answer for each partition goes into the record (read access only, no handle stays open) */
    K->stage_bytes = ST_IMAGE + ((ex.size + 0xFFFu) & ~0xFFFu) + STAGE_SLACK;
    K->stage_va = stage_alloc(K->stage_bytes, K->cr3, K->pde, &K->stage_phys, &K->stage_region, &why);
    if (!K->stage_va) return why && why[0] == 'B' ? KR_BADBLOCK : KR_NOREGION;
    rc = read_file_at(K->game, K->game_len, K->sec_raw, (u8 *)K->stage_va + ST_IMAGE, ex.size, &got); /* the one read of the kernel */
    if (rc) { K->arg = rc; return KR_READ; }
    if (got != ex.size) return KR_SHORT;
    in = (struct swap_in){ K->stage_va, K->stage_phys, K->stage_bytes, ex.size,
                           { K->cr3, K->selfmap, K->pde, K->gdt_base, K->gdt_lim, K->idt_base, K->idt_lim, K->fb_lo, K->fb_bytes, K->img_va, K->img_bytes, K->sp },
                           K->fill_jump, K->fill_bad, K->fill_pg, K->rec_len ? K->rec : K->game, K->rec_len ? K->rec_len : K->game_len, K->parts, K->time_lo, K->time_hi };
    rc = swap_prepare(&in, &which);
    K->arg = which;
    return rc;
}
static const char *ksw_why(u32 c)
{
    switch (c) {
    case KR_SIZE: return "KERNEL SIZE DIFFERS FROM THE PIN";
    case KR_HASH: return "SHA-256 OF THE SECTION DIFFERS FROM THE PIN";
    case KR_HEADER: return "SECTION IS NOT A KERNEL IMAGE AT 80010000";
    case KR_NOPIN: return "THIS BUILD CARRIES NO KERNEL PIN";
    case KR_FULL: return "TOO MANY LIVE RANGES TO CHECK";
    case KR_WINDOW: return "STAGING BLOCK OUTSIDE ITS WINDOW";
    case KR_FORBID: return "STAGING BLOCK IN A RANGE THE KERNEL KEEPS #";
    case KR_TARGET: return "STAGING BLOCK ON A COPY TARGET #";
    case KR_LIVE: return "STAGING BLOCK ON A LIVE RANGE #";
    case KR_FB_TARGET: return "SCREEN BUFFER ON A COPY TARGET";
    case KR_FB_STAGE: return "STAGING BLOCK ON THE SCREEN BUFFER";
    case KR_TRAMP_BIG: return "TRAMPOLINE TOO BIG";
    case KR_TRAMP_COPY: return "TRAMPOLINE COPY DIFFERS";
    case KR_BAD_GAME: return "GAME PATH CANNOT GO INTO THE RECORD";
    case KR_NO_PARTS: return "NO PARTITION TABLE FOR THE RECORD";
    case KR_NO_SHA: return "NO KERNEL ID FOR THE RECORD";
    case KR_PATH: return "NOT STARTED FROM THE FIRST HARD DISK";
    case KR_SELFMAP: return "NO SELF MAP";
    case KR_PSE: return "CR4 PSE OFF";
    case KR_NOREGION: return "NO FREE REGION FOR THE STAGING BLOCK";
    case KR_BADBLOCK: return "BAD STAGING BLOCK";
    case KR_NOSEC: return "NO SECTION H7KRNL IN THIS XBE";
    case KR_SECSMALL: return "SECTION H7KRNL SMALLER THAN THE PIN";
    case KR_READ: return "CANNOT READ THE XBE, STATUS ";
    case KR_SHORT: return "READ OF THE SECTION CAME BACK SHORT";
    case KR_NOFB: return "NO FRAME BUFFER";
    case KR_IDE_BASE: return "IDE BUS MASTER BASE UNEXPECTED";
    case KR_IDE_BUSY: return "IDE NOT IDLE";
    case KR_CHANGED: return "STAGED KERNEL CHANGED AFTER STAGING";
    }
    return "UNKNOWN REASON";
}
/* The first line of the refusal screen, in the text line buffer (ln, ln_n): 'KSWAP REFUSED: <reason>'. */
void ksw_text(u32 code, u32 arg)
{
    ln_n = 0;
    s_("KSWAP REFUSED: ");
    if (code == KR_RAM) { s_("RAM IS "); d_(arg); s_(" MB, NEED 64"); }
    else {
        s_(ksw_why(code));
        if (code == KR_FORBID || code == KR_TARGET || code == KR_LIVE) d_(arg);
        if (code == KR_READ) h_(arg, 8);
    }
    ln[ln_n] = 0;
}

/* ---- the part that touches the machine (the tests do not run it) ---- */
#define KC_RED    0xFF4040
#define KC_YELLOW 0xFFE040
#define KC_GREY   0xA0A0A0
/* After the first stage nothing can safely return to the host kernel: say why, show the refusal pattern, and wait for power off. */
static void __attribute__((noreturn)) ksw_stop(u32 after_stage, const char *why)
{
    gfx_clear_rows(0, gfx_rows());
    ln_n = 0;
    s_("STOPPED AFTER STAGE "); d_(after_stage); s_(": "); s_(why);
    ln[ln_n] = 0;
    gfx_text(0, 1, ln, KC_RED);
    led_raw(LED_REFUSED);
    for (;;) __asm__ volatile("hlt");
}
/* The line in ln on row `row` and the rows after it, cut at the screen's width; the next free row. */
static u32 ksw_put(u32 row, u32 rgb)
{
    char t[81]; u32 w = gfx_cols(), i, k;
    if (!w || w > 80u) w = 80u;
    for (i = 0; i < ln_n; i += w, row++) {
        for (k = 0; k < w && i + k < ln_n; k++) t[k] = ln[i + k];
        t[k] = 0;
        gfx_clear_rows(row, 1);
        gfx_text(0, row, t, rgb);
    }
    ln_n = 0;
    return row;
}
/* A refusal before any device was stopped: the reason is the only thing on the screen, the LED shows OGOG, and after 20 seconds the way back is the host's own dashboard. Nothing was written. */
static void __attribute__((noreturn)) ksw_refuse(u32 code, u32 arg)
{
    u32 r;
    ks_state = 11; ks_why = code;
    gfx_clear_rows(0, gfx_rows());
    ksw_text(code, arg);
    r = ksw_put(1, KC_RED);
    s_("NOTHING STARTED, NOTHING WRITTEN"); r = ksw_put(r, KC_YELLOW);
    s_("DASHBOARD IN 20 S"); ksw_put(r, KC_GREY);
    led_raw(LED_REFUSED);
#ifdef TELEM
    pm_wait_ms(3000);   /* #1499: keep dev refusal well below 12 s WD_HB_LOAD_MS */
#else
    pm_wait_ms(20000);
#endif
    k_to_dashboard();
}

/* The jump: the last checks that need the hardware, the register windows, the quiesce stages (swap_hw.c's hw_*, each shown on the LED), the trampoline. The block is staged (kswap_check). */
static void __attribute__((noreturn)) ksw_jump(struct ksw *K)
{
    struct kexpect ex; struct kinfo ki;
    volatile u32 *pde = (volatile u32 *)pde_ptr();
    u32 region = K->stage_region, ph = K->stage_phys, usb0, usb1, nic, ac, n;
    u16 bm;
    swap_pin(&ex);
    if (!K->fb_bytes) ksw_refuse(KR_NOFB, 0);
    bm = ide_bm_base();
    if (!bm) ksw_refuse(KR_IDE_BASE, 0);
    if (!ide_idle(bm, 2000)) ksw_refuse(KR_IDE_BUSY, 0);
    /* the kernel file again, now that everything is staged: what will be copied must be what the build was made from */
    if (kfile_check((u8 *)K->stage_va + ST_IMAGE, ex.size, &ex, &ki) != KF_OK) ksw_refuse(KR_CHANGED, 0);
    /* map the register windows we will write (before interrupts go off: the kernel's mapper needs them) */
    usb0 = sw_mapio(MMIO_USB0, 0x1000u); usb1 = sw_mapio(MMIO_USB1, 0x1000u); nic = sw_mapio(MMIO_NIC, 0x1000u); ac = sw_mapio(MMIO_AC97, 0x1000u);
    /* #1499: stamp Cerbios-safe CMOS 0x61 = 'S' (0x53) before hw_irq_off() so any post-cli swap hang is forensically tagged */
    kio_out8(0x70u, 0x61u); kio_out8(0x71u, 0x53u);
    led_stage(1); hw_irq_off();                          /* 1 raise IRQL, interrupts off */
    led_stage(2); hw_pic_mask();                         /* 2 both PICs masked */
    led_stage(3); hw_nv_irq_off();                       /* 3 NV2A interrupts off */
    led_stage(4); hw_usb_stop(usb0); hw_usb_stop(usb1);  /* 4 both USB hosts stopped */
    led_stage(5); hw_nic_stop(nic);                      /* 5 the network chip stopped */
    led_stage(6); hw_audio_stop(ac);                     /* 6 AC'97 and S/PDIF DMA stopped */
    led_stage(7);                                        /* 7 IDE bus master stopped, bus mastering off */
    if (!ide_idle(bm, 250)) { kio_out8(0xCF9u, 0x0Eu); for (;;) __asm__ volatile("hlt"); } /* cli-bounded: SMBus-free cold reset */
    hw_ide_stop(bm); pci_masters_off();
    led_stage(8); hw_gpu_cycle();                        /* 8 GPU engines off and on */
    led_stage(9);                                        /* 9 the block's 4 MB region identity mapped, caches written back */
    if (pde[region]) ksw_stop(9, "STAGING REGION NO LONGER EMPTY");
    pde[region] = region << 22 | 0xE3u;
    __asm__ volatile("movl %%cr3, %0; movl %0, %%cr3" : "=r"(n) :: "memory");
    hw_flush();
    led_stage(10);                                       /* 10 the trampoline */
    ((void (*)(u32))(ph + TR_CODE))(ph);
    for (;;) __asm__ volatile("hlt");
}

/* #893: the target of the \??\D: link (the launch's D:, the game folder), trailing backslashes cut, into b (cap bytes); its length, 0 if it cannot be read (the query of rl.c rl_read_root and
 * sv.c sv_qlink, which are not in every build that carries the swap). */
static u32 ks_dlink(char *b, u32 cap)
{
    struct { u16 len, max; char *buf; } ln, tg;
    struct { void *root; void *name; u32 attr; } oa;
    static char nm[] = "\\??\\D:";
    void *h = 0; s32 r; u32 n;
    ln.len = 6; ln.max = 7; ln.buf = nm; oa.root = 0; oa.name = &ln; oa.attr = 0x40u;
#ifdef BOOT_SEC
    if (!h7_kthunk[50u] || !h7_kthunk[49u]) return 0;
    if (((s32 (SW_SC *)(void **, void *))h7_kthunk[50u])(&h, &oa) < 0 || !h) return 0;     /* NtOpenSymbolicLinkObject (203) */
    tg.len = 0; tg.max = (u16)(cap - 1u); tg.buf = b;
    r = ((s32 (SW_SC *)(void *, void *, u32 *))h7_kthunk[49u])(h, &tg, 0);                 /* NtQuerySymbolicLinkObject (215) */
    ((s32 (SW_SC *)(void *))kthunk[K_NTCLOSE])(h);                                        /* NtClose (187) */
#else
    if (((s32 (SW_SC *)(void **, void *))kx_export(203))(&h, &oa) < 0 || !h) return 0;     /* NtOpenSymbolicLinkObject */
    tg.len = 0; tg.max = (u16)(cap - 1u); tg.buf = b;
    r = ((s32 (SW_SC *)(void *, void *, u32 *))kx_export(215))(h, &tg, 0);                 /* NtQuerySymbolicLinkObject */
    ((s32 (SW_SC *)(void *))kx_export(187))(h);                                           /* NtClose */
#endif
    if (r < 0 || tg.len >= cap) return 0;
    for (n = tg.len; n && b[n - 1u] == '\\'; n--) ;
    b[n] = 0;
    return n;
}

/* The run: the host kernel still runs, the cave is inside the game's entry. Does not return (the swap starts our kernel; a refusal ends at the dashboard). */
void __attribute__((noreturn)) ksw_run(void)
{
    static struct ksw K;                      /* (static: it is bss, and the frame stays small) */
    u32 raw = 0, rsz = 0, code, screen;
    struct fx_astr *img = (struct fx_astr *)kthunk[K_IMAGENAME]; /* XeImageFileName (326): this xbe's own path */
    u32 d[2];
    volatile u32 *kt = (volatile u32 *)kthunk[K_SYSTIME];
    led_raw(LED_ALIVE);
    __asm__ volatile("movl %%cr3,%0" : "=r"(K.cr3));
    __asm__ volatile("movl %%cr4,%0" : "=r"(K.cr4));
    __asm__ volatile("sgdt %0" : "=m"(*(u8(*)[6])d));
    K.gdt_lim = (u16)d[0]; K.gdt_base = (d[0] >> 16) | (d[1] << 16);
    __asm__ volatile("sidt %0" : "=m"(*(u8(*)[6])d));
    K.idt_lim = (u16)d[0]; K.idt_base = (d[0] >> 16) | (d[1] << 16);
    K.pde = pde_ptr();
    K.selfmap = k_valid(SELF_MAP) && (k_phys(SELF_MAP) & ~0xFFFu) == (K.cr3 & ~0xFFFu);
    K.ram_pages = k_ram_pages();
    screen = (u32)gfx_init();
    if (screen != GFX_OK) {                   /* no picture: the LED says why, for a minute, nothing risky runs, then the way back */
        led_raw(screen == GFX_NOMODE ? LED_NOMODE : LED_NOSCREEN);
        pm_wait_ms(60000);
        k_to_dashboard();
    }
    led_raw(LED_PICTURE);
    K.fb_lo = gfx_fb_phys(); K.fb_bytes = gfx_fb_dwords() * 4u;
    K.fill_jump = gfx_fill_word(0x000000); K.fill_bad = gfx_fill_word(0xE00000); K.fill_pg = gfx_fill_word(0x0000E0);
    K.img_va = KS_HDR; K.img_bytes = *(const u32 *)(KS_HDR + 0x10Cu);   /* the image: from its header to SizeOfImage */
    __asm__ volatile("movl %%esp,%0" : "=r"(K.sp));
    if (img && img->buf && img->len) {
        static char dlink[272], rec[272];
        K.game = (const char *)img->buf; K.game_len = img->len;
        K.rec_len = K.game_len < sizeof rec ? ks_recpath(rec, sizeof rec, dlink, ks_dlink(dlink, sizeof dlink), K.game, K.game_len) : 0;
        K.rec = rec;
    }
    if (ks_find(&raw, &rsz)) { K.sec_raw = raw; K.sec_size = rsz; }
    for (screen = 0; kt && screen < 1000u; screen++) {   /* the host's clock, three words (Low, High1, High2): the two high words agree when the read is whole */
        u32 hi = kt[1], lo = kt[0];
        if (hi == kt[2]) { K.time_lo = lo; K.time_hi = hi; break; }
    }
    code = kswap_check(&K);
    if (code) ksw_refuse(code, K.arg);
    ksw_jump(&K);
}
#undef KC_RED
#undef KC_YELLOW
#undef KC_GREY
#pragma GCC pop_options
