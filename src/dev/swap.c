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

#define LOADER_COMMON_H                  /* the loader's common.h is not read: what the shared sources take from it is below */
#include "../../loader/probe1/layout.h"
#include "../../loader/probe1/imports.h"
#define SW_IMPORT_ENUM(n, o) n,
enum { IMPORT_LIST(SW_IMPORT_ENUM) K_COUNT };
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

#define SW_SC __attribute__((stdcall))
u32 k_alloc(u32 bytes, u32 lowest, u32 highest, u32 align, u32 prot) { return ((u32(SW_SC *)(u32, u32, u32, u32, u32))kthunk[K_MMALLOC])(bytes, lowest, highest, align, prot); }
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
#pragma GCC pop_options
