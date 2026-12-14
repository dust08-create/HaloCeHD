/* swap.c - #827 (#806 S4c, D-arch-296): the loader's swap code, as ONE copy shared with probe1. TELEM + DETCTR builds only (#included by occ.c after kread.c; 0 bytes in
 * release, playtest and a normal dev build). Nothing here is called from the game yet (S4d calls it); the code is carried and host-tested.
 *
 * What is shared, by #include of the loader's own sources (loader/common/check.c, live.c; loader/probe1/stage.c, kfile.c; the trampoline as the bytes of
 * loader/probe1/tramp_blob.h, made from tramp.asm by `xbepack tramp-blob` and checked against it by a test): the SHA-256, the kernel-file and layout checks,
 * the live-range list (physically adjacent pages merged, the list kept in the staging block at ST_LIVE), the staging-block allocation window, stage_build (the
 * trampoline's parameters, its GDT and code, the hand-over record version 5 with the kernel's SHA-256) and the read-only file read (FILE_OPEN, read access).
 * What is the cave's own: the kernel calls. probe1 gets its kernel calls from the xbe's import thunk table (kthunk); the cave has no import table of its own, so
 * swap_bind fills the same table from the kernel's export table (kx_export), one ordinal per entry of probe1's list (loader/probe1/imports.h), and the three
 * memory calls of common.h (k_alloc, k_phys, k_valid) go through it. The quiesce (devices off) and the jump are S4d's.
 *
 * Integer only (no MMX / SSE: one-shot work at boot, no FPU state to save; the SHA-256 is a serial chain of 32-bit rotates and adds, and a packed form would not
 * shorten it; the copies are done by the trampoline's own rep movsb, with paging off): size matters more than speed here.
 * Names: the loader's `struct range` is `struct lrange` and its rd32 / rol / ror have other names, because this is one translation unit with the game's own. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#include "../../loader/probe1/layout.h"  /* (first: common.h skips its own `#include "layout.h"` and "imports.h" when these two were read, #841) */
#include "../../loader/probe1/imports.h"
#define LOADER_HW_CAVE                   /* loader/common/hw.c and gfx.c: the cave has its own thunk table, memory calls and memcpy, and no use for probe0's accessors */
#include "../../loader/common/common.h"  /* u8..u32, the port access, K_COUNT (the thunk table's size), the kernel-call and screen declarations */
#define SW_IMPORT_ORD(n, o) (u16)(o),
static const u16 sw_ord[] = { IMPORT_LIST(SW_IMPORT_ORD) };
u32 kthunk[K_COUNT + 1];                 /* the kernel's entry points (probe1: the xbe's thunk table), filled by swap_bind */
u32 k_alloc(u32 bytes, u32 lowest, u32 highest, u32 align, u32 prot);
u32 k_phys(u32 va);
u32 k_valid(u32 va);
#define tramp_start swap_tramp           /* stage.c: the trampoline's bytes are data here */
#define tramp_end   (swap_tramp + sizeof swap_tramp)
#include "../../loader/probe1/tramp_blob.h"
#include "../../loader/common/check.c"
#include "../../loader/common/live.c"
#include "../../loader/probe1/stage.c"
#include "../../loader/probe1/kfile.c"
/* #841 (S4d): what the swap needs from the machine itself, the same sources probe1 is built from: the polled SMC, PCI and PM timer (hw.c), the screen (gfx.c; the font packed to one byte
 * a row, bit 7 = the glyph exists), one text line at a time (text.h), the host's partitions (parts.c) and the device quiesce (quiesce.h, stages in quiesce_stages.inc). */
#include "../../loader/common/hw.c"
#define G7(a, b, c, d, e, f, g) { SW_P5(a), SW_P5(b), SW_P5(c), SW_P5(d), SW_P5(e), SW_P5(f), SW_P5(g) }
#define SW_P5(s) (0x80 | ((s)[0] == '#') << 4 | ((s)[1] == '#') << 3 | ((s)[2] == '#') << 2 | ((s)[3] == '#') << 1 | ((s)[4] == '#'))
#define FONT_ROWP const u8 *
#define FONT_LIT(g, j, i) ((g[j] >> (4 - (i))) & 1)
#define FONT_T const u8
#include "../../loader/common/gfx.c"
#include "../../loader/common/text.h"
#include "../../loader/probe1/parts.c"

#define SW_SC __attribute__((stdcall))
u32 k_alloc(u32 bytes, u32 lowest, u32 highest, u32 align, u32 prot) { return dv_contig_alloc(bytes, lowest, highest, align, prot); } /* (#841) the cave's dev memory (dv_mem, the cap), not a kernel allocator of its own: the staging block and the screen buffer */
u32 k_phys(u32 va) { return ((u32(SW_SC *)(u32))kthunk[K_MMPHYS])(va); }
u32 k_valid(u32 va) { return ((u32(SW_SC *)(u32))kthunk[K_MMVALID])(va) & 0xFF; }

/* The kernel's entry points from its export table (the data imports, XeImageFileName and the like, become their addresses, as the xbe loader does for probe1). */
void swap_bind(void)
{
    u32 i;
    for (i = 0; i < K_COUNT; i++) kthunk[i] = (u32)kx_export(sw_ord[i]);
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
 * Where: ks_boot (kread.c), called by ks_first, the first statement of fx_ini_load (after the kernel exports resolve; before the ini read, SV_BOOT and ud_boot, so nothing is written on
 * the host kernel before the quiesce, #891; dev_boot only stores pointers). The swap is on unless the marker file D:\kswap.skip exists beside the xbe (D-arch-303, D-arch-318; the ini key kswap= and the dry mode are gone, D-arch-324). The order is probe1's, with this file's sources: the host's partitions (read only), a staging block (stage_alloc), the section H7KRNL of the
 * RUNNING xbe read once straight into it (read_file_at: FILE_OPEN, read access, one open), SHA-256 against the pin, the live-range list (adjacent pages merged), stage_build (hand-over
 * record version 5, the key argument 0), the device quiesce and the trampoline. A refusal draws 'KSWAP REFUSED: <reason>' and 'NOTHING STARTED, NOTHING WRITTEN', waits 20 s and goes to the
 * host's dashboard; nothing was written (D-arch-311); no tray guard (D-arch-312: an agent puts the marker file); the swap costs +3-5 s once per cold start (D-arch-313).
 * ks_state (peek): 9 = our kernel with the pinned SHA runs (ks_id 1): nothing done and S1's re-read skipped; (10 retired, D-arch-325); 11 = refused (ks_why
 * the KR_ code). The pure parts (ks_front, kswap_check, ksw_text) are run by the tests on the x86 interpreter; the rest touches the machine (ksw_run, ksw_jump). */
#define KS_HDR       0x10000u          /* the image header: where the loader maps it (the section table pointer is a VA inside it) */
u32 ks_state, ks_why;
u32 ks_id, ks_idw;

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
    if (!kx_has(447u)) { ks_id = 3; return; }
    b = (const u8 *)kx_export(447u);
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
    if (K->ram_pages < 32768u) { K->arg = K->ram_pages / 256u; return KR_RAM; }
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
    if (code == KR_RAM) { s_("RAM IS "); d_(arg); s_(" MB, NEED 128"); }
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
#define stop ksw_stop
static void __attribute__((noreturn)) ksw_stop(u32 after_stage, const char *why);
#include "../../loader/common/quiesce.h"
static void stage_begin(u32 n) { led_stage(n); }
static void stage_end(u32 n) { (void)n; }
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
    pm_wait_ms(20000);
    k_to_dashboard();
}

/* The jump (probe1's jump()): the last checks that need the hardware, the register windows, the quiesce, the trampoline. The block is staged (kswap_check). */
static void __attribute__((noreturn)) ksw_jump(struct ksw *K)
{
    struct kexpect ex; struct kinfo ki;
    u32 pde_idx = K->stage_region, ph = K->stage_phys, usb0, usb1, nic, ac;
    u16 bm;
    swap_pin(&ex);
    if (!K->fb_bytes) ksw_refuse(KR_NOFB, 0);
    bm = ide_bm_base();
    if (!bm) ksw_refuse(KR_IDE_BASE, 0);
    if (!ide_idle(bm, 5000)) ksw_refuse(KR_IDE_BUSY, 0);
    /* the kernel file again, now that everything is staged: what will be copied must be what the build was made from */
    if (kfile_check((u8 *)K->stage_va + ST_IMAGE, ex.size, &ex, &ki) != KF_OK) ksw_refuse(KR_CHANGED, 0);
    /* map the register windows we will write (before interrupts go off: the kernel's mapper needs them) */
    usb0 = mapio(MMIO_USB0, 2, 0x10); usb1 = mapio(MMIO_USB1, 3, 0x10); nic = mapio(MMIO_NIC, 4, 0x10); ac = mapio(MMIO_AC97, 6, 0x10);
#include "../../loader/common/quiesce_stages.inc" /* stages 1 to 9, shared with probe0 and probe1 */
    /* 10 */ stage_begin(10);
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
    if (((s32 (SW_SC *)(void **, void *))kx_export(203))(&h, &oa) < 0 || !h) return 0;     /* NtOpenSymbolicLinkObject */
    tg.len = 0; tg.max = (u16)(cap - 1u); tg.buf = b;
    r = ((s32 (SW_SC *)(void *, void *, u32 *))kx_export(215))(h, &tg, 0);                 /* NtQuerySymbolicLinkObject */
    ((s32 (SW_SC *)(void *))kx_export(187))(h);                                           /* NtClose */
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
    struct fx_astr *img = (struct fx_astr *)kx_export(326); /* XeImageFileName: this xbe's own path */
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
#undef stop
#undef KC_RED
#undef KC_YELLOW
#undef KC_GREY
#pragma GCC pop_options
