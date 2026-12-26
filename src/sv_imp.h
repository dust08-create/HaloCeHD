/* sv_imp.h - the staged save import (#867 = #772 S3; D-arch-252, 257, 258, 316, 317). Included by sv_imp.c (the console) and compiled on the PC by
 * tools/h7/sv_imp_test.go, which runs THIS file over an in-memory disk that loses power after every write, rename and delete. So it is pure: it makes no kernel
 * call and holds no global; every touch of a disk goes through the svi_* primitives the includer defines BEFORE including this file (listed below), u8 / u32 come
 * from the includer, and sv_scan.h (the record layout) is included here.
 *
 * Four folders, all inside <game folder>\saves (D-arch-317: nothing is ever written anywhere else; the source is only read, never changed):
 *   SRC   \Device\Harddisk0\Partition<P>\UDATA\4D530004      the saves the scanner found (read only)
 *   LIVE  saves\UDATA                                          U: (what Halo opens)
 *   IN    saves\in                                             the staged copy; IN\ready is the marker
 *   OLD   saves\old                                            the saves the last swap replaced
 * A save is a folder named by the hash of its name (12 hex digits, 0x13D41): the same name is the same save. Its files: SaveMeta.xbx, blam.sav or blam.lst,
 * and for a profile savegame.bin. The sizes come from the scanner's record, so a source that changed since the scan fails the read-back.
 *
 * THE IMPORT (steps, one bounded piece of work each; the console runs them in slices of at most 10 ms per menu frame):
 *   START   nothing is written: refuse when the marker is there (BUSY), nothing is selected, more than 99 saves would be here afterwards (MANY), or the volume
 *           does not hold the new files plus 64 MiB (SPACE). LIVE is never written by the import, only by the swap.
 *   CLEAN   make OLD, empty OLD, empty IN (an earlier import that never got its marker), make IN.
 *   COPY    for each save, each file: IN\<name>\<file> is created and filled chunk by chunk from SRC, flushed, closed.
 *   VERIFY  every file of IN is read back and compared byte for byte with a fresh read of SRC (and must end where the record says it does).
 *   MARK    IN\ready is written LAST (magic, count, the names, a CRC32), flushed, read back and compared. That write is the commit: before it nothing is waiting.
 *   Any failure: the marker is deleted FIRST, then IN is emptied and removed (UNDO). A full disk, a bad read-back or a read error therefore leaves LIVE as it was.
 *
 * THE SWAP (svi_boot, at the start of the game before Halo opens a save; boot has no time limit and runs every step in one go):
 *   no marker, no IN                      nothing.
 *   no marker, IN there                   an import that never committed: IN is emptied and removed.
 *   marker that is not complete (torn)    the marker is deleted FIRST, then IN as above.
 *   marker complete                       for each name in it: IN\<name> there? then LIVE\<name> (if any) is moved to OLD\<name>, IN\<name> is moved to LIVE\<name>;
 *                                         IN\<name> not there = moved at an earlier start, skipped. After all: marker deleted, IN removed, OLD purged.
 * Every move renames a whole folder, so a save is the old one or the new one, never a mix. A power cut between two moves leaves a marker, and the next start
 * continues where it stopped (a folder moves once: the steps look at where it is now). A move that fails leaves the marker and Halo starts with what is in LIVE.
 *
 * Primitives the includer defines (static; 0 / NULL name = the folder itself / no leaf; the path is <loc>[\<nm>][\<leaf>]):
 *   u32 svi_mkdir(u32 loc, const char *nm)                        make the folder or find it there. 0 = ok
 *   u32 svi_open(u32 loc, const char *nm, const char *leaf, u32 mode, void **h)   SVI_M_RD: an existing file; SVI_M_NEW: create, or empty an existing one. 0 = ok
 *   u32 svi_rd(void *h, void *p, u32 n)                           bytes read (short at the end, 0 on an error)
 *   u32 svi_wr(void *h, const void *p, u32 n)                     1 = all n written
 *   u32 svi_flush(void *h)                                        1 = on disk
 *   void svi_close(void *h)
 *   u32 svi_stat(u32 loc, const char *nm, const char *leaf)       SVI_T_NONE (not there) / FILE / DIR / ERR (any other status)
 *   u32 svi_move(u32 l1, const char *n1, u32 l2, const char *n2)  rename the folder l1\n1 to l2\n2, which must not exist. 0 = ok
 *   u32 svi_del(u32 loc, const char *nm, const char *leaf)        delete the file (leaf) or the empty folder (leaf NULL). 0 = gone or never there
 *   u32 svi_first(u32 loc, const char *nm, char *out)             the first entry of the folder (out: its name, <= 47 chars): NONE (empty or the folder is not there) / FILE / DIR / ERR
 *   u32 svi_nlive(void)                                           the save folders (12 hex digits) in LIVE, 0xFFFFFFFF if it cannot be listed
 *   u32 svi_free(void)                                            free bytes of the volume, saturated at 0xFFFFFFFE; 0xFFFFFFFF if it cannot be asked */
#ifndef SV_IMP_H
#define SV_IMP_H
#include "sv_scan.h"
#ifdef SVI_EXT_CRC
#define svi_fsize(h, out) fx_fsize(h, out)
#endif

#define SVI_MAXSEL      160u                      /* = SVS_NREC: more than SVI_MAXLIVE is refused anyway */
#define SVI_MAXLIVE     99u                       /* Halo's limit of saves in U: ([L]: P1 confirms whether game types count too) */
#ifndef SVI_SPARE
#define SVI_SPARE       0x4000000u                /* 64 MiB stay free (the mod's usual floor, #772 section 3) */
#endif
#define SVI_MINCHUNK    2048u                     /* a smaller buffer is refused (E_MEM) */
#define SVI_MARK_MAGIC  0x4D493748u               /* "H7IM" */
#define SVI_MARK_MAX    (12u + 12u * SVI_MAXLIVE + 4u)
#define SVI_MARK_LEAF   "ready"
#define SVI_NICK        "NICKNAME.XBN"           /* the system link name: copied when LIVE has none (design section 7); at most one chunk long */
#define SVI_DISCARD_MAX 4096u                     /* steps of emptying IN before a start gives up (a delete that says "gone" for an entry that stays would loop for ever) */

enum { SVI_L_SRC = 0, SVI_L_LIVE = 1, SVI_L_IN = 2, SVI_L_OLD = 3 };
enum { SVI_M_RD = 0, SVI_M_NEW = 1 };
enum { SVI_T_NONE = 0, SVI_T_FILE = 1, SVI_T_DIR = 2, SVI_T_ERR = 3 };
/* the import state (svi_ctx.state) */
enum { SVI_S_IDLE = 0, SVI_S_CLEAN = 1, SVI_S_COPY = 2, SVI_S_VERIFY = 3, SVI_S_MARK = 4, SVI_S_DONE = 5, SVI_S_FAIL = 6, SVI_S_UNDO = 7, SVI_S_NCOPY = 8, SVI_S_NVERIFY = 9 };
/* why it stopped (svi_ctx.err) */
enum { SVI_E_NONE = 0, SVI_E_BUSY = 1 /* a marker is there: restart first */, SVI_E_PLAN = 2 /* nothing selected */, SVI_E_MANY = 3 /* more than 99 saves would be here */,
       SVI_E_SPACE = 4, SVI_E_MEM = 5 /* buffers under 2 KB */, SVI_E_READ = 6, SVI_E_WRITE = 7, SVI_E_VERIFY = 8, SVI_E_DISK = 9 /* a folder call failed */,
       SVI_E_ABORT = 10 /* the menu block was rebuilt under the import (sv_imp.c) */, SVI_E_SCAN = 11 /* no finished scan of that drive (sv_imp.c) */ };
/* what svi_boot did */
enum { SVI_B_NONE = 0, SVI_B_DONE = 1, SVI_B_DISCARD = 2, SVI_B_STUCK = 3 };

struct svi_ctx {
    u32 state, err;
    u32 nsel;                                    /* saves selected */
    const struct svs_rec *rec;                   /* the scanner's records; sel[] indexes them */
    u32 ent, file;                               /* the file being worked on: save index into sel[], file 0 SaveMeta.xbx, 1 blam.*, 2 savegame.bin */
    u32 made;                                    /* saves whose IN folder was made (ent + 1 of the last) */
    u32 size, done;                              /* of the current file */
    u32 phase;                                   /* CLEAN and UNDO sub-step */
    void *hs, *hd;                               /* source / destination of the open file, 0 = none */
    u8 *a, *b;                                   /* the two buffers, chunk bytes each */
    u32 chunk;
    u32 steps, bytes;                            /* done so far (bytes = copied) */
    u32 nick;                                    /* NICKNAME.XBN is staged too (the source has it, LIVE has not) */
    u32 nrep;                                    /* of the selected, saves LIVE already has (they are replaced) */
    u32 total;                                   /* bytes to copy */
    u32 vh_src[2];                               /* #1330: CRC32 + FNV-1a of source file during verify pass 0 */
    u32 vh_dst[2];                               /* #1330: CRC32 + FNV-1a of staged copy during verify pass 1 */
    u8  vpass;                                   /* #1330: 0 = hashing SRC (hs), 1 = hashing IN (hd) */
    u8  sel[SVI_MAXSEL];
};

static const char *svi_leaf(const struct svs_rec *r, u32 f)
{
    return f == 0u ? "SaveMeta.xbx" : f == 1u ? (r->kind == SVS_K_PROFILE ? "blam.sav" : "blam.lst") : "savegame.bin";
}
static u32 svi_fsz(const struct svs_rec *r, u32 f)
{
    return f == 0u ? r->szmeta : f == 1u ? r->szmain : (r->kind == SVS_K_PROFILE ? r->szbin : 0u);
}
static void svi_nm(const struct svs_rec *r, char *o) { u32 i; for (i = 0; i < SVS_NAMELEN; i++) o[i] = r->name[i]; o[SVS_NAMELEN] = 0; }
static u32 svi_cmp(const u8 *a, const u8 *b, u32 n) { u32 i; for (i = 0; i < n; i++) if (a[i] != b[i]) return 1; return 0; }
static void svi_put(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }
static u32 svi_get(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
#ifndef SVI_EXT_CRC                                /* sv_imp.c has fsx.c's fx_crc, the same CRC-32 (one copy: the gate refuses two identical functions) */
static u32 svi_crc(const u8 *p, u32 n)
{
    u32 c = 0xFFFFFFFFu, i, k;
    for (i = 0; i < n; i++) { c ^= p[i]; for (k = 0; k < 8u; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); }
    return ~c;
}
#endif

/* the saves of one drive to import: its valid records (SaveMeta.xbx read, a 512 byte blam file) that are not duplicates of an earlier drive; their indices into sel.
 * first / n: the drive's records. The count. */
static u32 svi_pick(const struct svs_rec *r, u32 first, u32 n, u8 *sel, u32 cap)
{
    u32 i, k = 0;
    for (i = 0; i < n && k < cap; i++) {
        const struct svs_rec *x = &r[first + i];
        if ((x->flags & SVF_DUP) || !svs_valid(x) || x->kind == SVS_K_NONE) continue;
        sel[k++] = (u8)(first + i);
    }
    return k;
}

/* ---- emptying a folder (the import's own OLD and IN only), one unit of work per call: 1 = more to do, 0 = empty (or not there), 2 = could not */
static u32 svi_empty_step(u32 loc)
{
    char nm[48], sub[48]; u32 t;
    t = svi_first(loc, 0, nm);
    if (t == SVI_T_NONE) return 0u;
    if (t == SVI_T_FILE) return svi_del(loc, 0, nm) ? 2u : 1u;
    if (t != SVI_T_DIR) return 2u;
    t = svi_first(loc, nm, sub);
    if (t == SVI_T_NONE) return svi_del(loc, nm, 0) ? 2u : 1u;                /* an empty save folder */
    if (t != SVI_T_FILE) return 2u;                                            /* a folder in a save folder, or an error: not ours to delete */
    return svi_del(loc, nm, sub) ? 2u : 1u;
}

/* ---- the marker */
static u32 svi_mark_build(const struct svi_ctx *c, u8 *o)
{
    u32 i, n = 12u;
    svi_put(o, SVI_MARK_MAGIC); svi_put(o + 4, c->nick ? 2u : 1u); svi_put(o + 8, c->nsel);
    for (i = 0; i < c->nsel; i++) { u32 k; for (k = 0; k < SVS_NAMELEN; k++) o[n + k] = (u8)c->rec[c->sel[i]].name[k]; n += SVS_NAMELEN; }
    svi_put(o + n, svi_crc(o, n));
    return n + 4u;
}
/* a complete marker of n bytes: the number of names, else 0 */
static u32 svi_mark_ok(const u8 *b, u32 n)
{
    u32 c, i;
    if (n < 16u || svi_get(b) != SVI_MARK_MAGIC || (svi_get(b + 4) != 1u && svi_get(b + 4) != 2u)) return 0u;
    c = svi_get(b + 8);
    if (!c || c > SVI_MAXLIVE || n != 16u + 12u * c) return 0u;
    if (svi_get(b + 12u + 12u * c) != svi_crc(b, 12u + 12u * c)) return 0u;
    for (i = 0; i < c; i++) if (!svs_hex12((const char *)b + 12u + 12u * i, SVS_NAMELEN)) return 0u;
    return c;
}

/* ---- the import */
/* the first file at or after the current position that has a size; 0 = no more */
static u32 svi_seek(struct svi_ctx *c)
{
    while (c->ent < c->nsel) {
        const struct svs_rec *r = &c->rec[c->sel[c->ent]];
        for (; c->file < 3u; c->file++) if (svi_fsz(r, c->file)) return 1u;
        c->ent++; c->file = 0;
    }
    return 0u;
}
static void svi_close_files(struct svi_ctx *c)
{
    if (c->hd) svi_close(c->hd);
    if (c->hs) svi_close(c->hs);
    c->hd = c->hs = 0;
}

/* nothing written: the checks. The error, or 0 and c->nrep / c->total set */
static u32 svi_start(struct svi_ctx *c)
{
    u32 i, live, free_, t; char nm[13];
    if (!c->nsel) return SVI_E_PLAN;
    if (c->nsel > SVI_MAXLIVE) return SVI_E_MANY;
    if (c->chunk < SVI_MINCHUNK) return SVI_E_MEM;
    t = svi_stat(SVI_L_IN, 0, SVI_MARK_LEAF);
    if (t == SVI_T_ERR) return SVI_E_DISK;
    if (t != SVI_T_NONE) return SVI_E_BUSY;
    live = svi_nlive();
    if (live == 0xFFFFFFFFu) return SVI_E_DISK;
    c->nrep = 0; c->total = 0;
    t = svi_stat(SVI_L_SRC, SVI_NICK, 0);
    if (t == SVI_T_ERR) return SVI_E_DISK;
    c->nick = t == SVI_T_FILE;
    if (c->nick) { t = svi_stat(SVI_L_LIVE, SVI_NICK, 0); if (t == SVI_T_ERR) return SVI_E_DISK; c->nick = t == SVI_T_NONE; }
    for (i = 0; i < c->nsel; i++) {
        const struct svs_rec *r = &c->rec[c->sel[i]]; u32 f;
        svi_nm(r, nm);
        t = svi_stat(SVI_L_LIVE, nm, 0);
        if (t == SVI_T_DIR) c->nrep++; else if (t != SVI_T_NONE) return SVI_E_DISK;
        for (f = 0; f < 3u; f++) c->total += svi_fsz(r, f);
    }
    if (live + c->nsel - c->nrep > SVI_MAXLIVE) return SVI_E_MANY;
    free_ = svi_free();
    if (free_ == 0xFFFFFFFFu) return SVI_E_DISK;
    if (c->total + SVI_SPARE < c->total || c->total + SVI_SPARE > free_) return SVI_E_SPACE;
    return 0u;
}

/* c is filled in (rec, sel, nsel, a, b, chunk, the handles 0, the rest 0): the checks, then the first step is CLEAN; or FAIL with the error and nothing touched */
static void svi_begin(struct svi_ctx *c)
{
    u32 e = svi_start(c);
    c->steps = c->bytes = c->ent = c->file = c->made = c->phase = c->size = c->done = 0;
    c->vpass = 0;
    if (e) { c->err = e; c->state = SVI_S_FAIL; return; }
    c->err = 0; c->state = SVI_S_CLEAN;
}

static u32 svi_clean_step(struct svi_ctx *c)
{
    u32 r;
    switch (c->phase) {
    case 0: if (svi_mkdir(SVI_L_OLD, 0)) return SVI_E_DISK; c->phase = 1; return 0u;
    case 1: r = svi_empty_step(SVI_L_OLD); if (r == 2u) return SVI_E_DISK; if (!r) c->phase = 2; return 0u;
    case 2: r = svi_empty_step(SVI_L_IN); if (r == 2u) return SVI_E_DISK; if (!r) c->phase = 3; return 0u;
    default: if (svi_mkdir(SVI_L_IN, 0)) return SVI_E_DISK; c->phase = 0; c->state = SVI_S_COPY; return 0u;
    }
}

/* open the current file's pair (svi_seek found it): SRC to read, IN with mode (SVI_M_NEW: COPY, which makes the save's IN folder first; SVI_M_RD: VERIFY) */
static u32 svi_open_pair(struct svi_ctx *c, u32 mode)
{
    const struct svs_rec *r = &c->rec[c->sel[c->ent]]; char nm[13];
    svi_nm(r, nm);
    if (mode == SVI_M_NEW && c->made != c->ent + 1u) { if (svi_mkdir(SVI_L_IN, nm)) return SVI_E_DISK; c->made = c->ent + 1u; }
    if (svi_open(SVI_L_SRC, nm, svi_leaf(r, c->file), SVI_M_RD, &c->hs)) { c->hs = 0; return SVI_E_READ; }
    if (svi_open(SVI_L_IN, nm, svi_leaf(r, c->file), mode, &c->hd)) { c->hd = 0; return mode == SVI_M_NEW ? SVI_E_WRITE : SVI_E_VERIFY; }
    c->size = svi_fsz(r, c->file); c->done = 0;
    return 0u;
}

static u32 svi_copy_step(struct svi_ctx *c)
{
    u32 n;
    if (!c->hs) {
        if (!svi_seek(c)) { c->ent = c->file = 0; c->state = c->nick ? SVI_S_NCOPY : SVI_S_VERIFY; return 0u; }
        return svi_open_pair(c, SVI_M_NEW);
    }
    n = c->size - c->done;
    if (n > c->chunk) n = c->chunk;
    if (n) {
        if (svi_rd(c->hs, c->a, n) != n) return SVI_E_READ;
        if (!svi_wr(c->hd, c->a, n)) return SVI_E_WRITE;
        c->done += n; c->bytes += n;
        return 0u;
    }
    if (!svi_flush(c->hd)) return SVI_E_WRITE;
    svi_close_files(c);
    c->file++;
    return 0u;
}

/* #1330: streaming CRC32 + FNV-1a dual hash so verify never holds two cross-partition handles open simultaneously */
static void svi_hash_step(u32 h[2], const u8 *p, u32 n)
{
    u32 c = h[0], f = h[1], i, k;
    for (i = 0; i < n; i++) {
        u32 b = p[i];
        c ^= b;
        for (k = 0; k < 8u; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
        f = (f ^ b) * 0x01000193u;
    }
    h[0] = c; h[1] = f;
}

static u32 svi_verify_step(struct svi_ctx *c)
{
    u32 n, sz = 0;
    const struct svs_rec *r;
    char nm[13];
    if (!c->hs && !c->hd) {
        if (!c->vpass) {
            if (!svi_seek(c)) { c->state = c->nick ? SVI_S_NVERIFY : SVI_S_MARK; return 0u; }
            r = &c->rec[c->sel[c->ent]]; svi_nm(r, nm);
            if (svi_open(SVI_L_SRC, nm, svi_leaf(r, c->file), SVI_M_RD, &c->hs)) { c->hs = 0; return SVI_E_READ; }
            c->size = svi_fsz(r, c->file); c->done = 0;
            if (!svi_fsize(c->hs, &sz) || sz != c->size) return SVI_E_VERIFY;
            c->vh_src[0] = 0xFFFFFFFFu; c->vh_src[1] = 0x811C9DC5u;
            return 0u;
        }
        r = &c->rec[c->sel[c->ent]]; svi_nm(r, nm);
        if (svi_open(SVI_L_IN, nm, svi_leaf(r, c->file), SVI_M_RD, &c->hd)) { c->hd = 0; return SVI_E_VERIFY; }
        if (!svi_fsize(c->hd, &sz) || sz != c->size) return SVI_E_VERIFY;
        c->done = 0;
        c->vh_dst[0] = 0xFFFFFFFFu; c->vh_dst[1] = 0x811C9DC5u;
        return 0u;
    }
    n = c->size - c->done;
    if (n > c->chunk) n = c->chunk;
    if (!c->vpass) {
        if (n) {
            if (svi_rd(c->hs, c->a, n) != n) return SVI_E_READ;
            svi_hash_step(c->vh_src, c->a, n);
            c->done += n;
            return 0u;
        }
        svi_close(c->hs); c->hs = 0; c->vpass = 1u; c->done = 0;
        return 0u;
    }
    if (n) {
        if (svi_rd(c->hd, c->a, n) != n) return SVI_E_VERIFY;
        svi_hash_step(c->vh_dst, c->a, n);
        c->done += n;
        return 0u;
    }
    svi_close(c->hd); c->hd = 0; c->vpass = 0u;
    if (c->vh_dst[0] != c->vh_src[0] || c->vh_dst[1] != c->vh_src[1]) return SVI_E_VERIFY;
    c->file++;
    return 0u;
}

/* NICKNAME.XBN: a small file, in one step. verify 0: copy it (read once, write, flush); 1: read both again and compare */
static u32 svi_nick_step(struct svi_ctx *c, u32 verify)
{
    void *h = 0; u32 n;
    if (svi_open(SVI_L_SRC, 0, SVI_NICK, SVI_M_RD, &h)) return SVI_E_READ;
    c->hs = h;
    n = svi_rd(h, c->a, c->chunk);
    svi_close(h); c->hs = 0;
    if (!n || n >= c->chunk) return SVI_E_READ;
    if (!verify) {
        if (svi_open(SVI_L_IN, 0, SVI_NICK, SVI_M_NEW, &h)) return SVI_E_WRITE;
        c->hd = h;
        if (!svi_wr(h, c->a, n) || !svi_flush(h)) return SVI_E_WRITE;
        svi_close(h); c->hd = 0;
        c->state = SVI_S_VERIFY;
        return 0u;
    }
    if (svi_open(SVI_L_IN, 0, SVI_NICK, SVI_M_RD, &h)) return SVI_E_VERIFY;
    c->hd = h;
    if (svi_rd(h, c->b, c->chunk) != n || svi_cmp(c->a, c->b, n)) return SVI_E_VERIFY;
    svi_close(h); c->hd = 0;
    c->state = SVI_S_MARK;
    return 0u;
}

static u32 svi_mark_step(struct svi_ctx *c)
{
    u32 n = svi_mark_build(c, c->a);
    void *h = 0;
    if (svi_open(SVI_L_IN, 0, SVI_MARK_LEAF, SVI_M_NEW, &h)) return SVI_E_WRITE;
    c->hd = h;
    if (!svi_wr(h, c->a, n) || !svi_flush(h)) return SVI_E_WRITE;
    svi_close(h); c->hd = 0;
    if (svi_open(SVI_L_IN, 0, SVI_MARK_LEAF, SVI_M_RD, &h)) return SVI_E_VERIFY;
    c->hs = h;
    { u32 sz = 0;
      if (!svi_fsize(h, &sz) || sz != n || svi_rd(h, c->b, n) != n || svi_cmp(c->a, c->b, n)) return SVI_E_VERIFY; }
    svi_close(h); c->hs = 0;
    return 0u;
}

/* the cleanup after a failure: the marker first, then IN */
static void svi_undo_step(struct svi_ctx *c)
{
    u32 r;
    if (!c->phase) { svi_del(SVI_L_IN, 0, SVI_MARK_LEAF); c->phase = 1; return; }
    r = svi_empty_step(SVI_L_IN);
    if (r == 1u) return;
    if (!r) svi_del(SVI_L_IN, 0, 0);
    c->state = SVI_S_FAIL;
}

/* one step of the import. The state ends as DONE (the marker is on disk: restart to swap) or FAIL (err says why; IN is gone, LIVE untouched). */
static void svi_step(struct svi_ctx *c)
{
    u32 e = 0;
    c->steps++;
    switch (c->state) {
    case SVI_S_CLEAN: e = svi_clean_step(c); break;
    case SVI_S_COPY: e = svi_copy_step(c); break;
    case SVI_S_VERIFY: e = svi_verify_step(c); break;
    case SVI_S_NCOPY: e = svi_nick_step(c, 0u); break;
    case SVI_S_NVERIFY: e = svi_nick_step(c, 1u); break;
    case SVI_S_MARK: e = svi_mark_step(c); if (!e) c->state = SVI_S_DONE; break;
    case SVI_S_UNDO: svi_undo_step(c); return;
    default: return;
    }
    if (e) { c->err = e; svi_close_files(c); c->state = SVI_S_UNDO; c->phase = 0; }
}

/* ---- the swap at the start of the game */
static u32 svi_discard(u32 loc)                                            /* 0 = loc is gone, 1 = it is not (an entry that cannot be removed: the start goes on without) */
{
    u32 r, k = 0;
    do r = svi_empty_step(loc); while (r == 1u && ++k < SVI_DISCARD_MAX);
    if (r) return 1u;
    return svi_del(loc, 0, 0) ? 1u : 0u;
}
/* one save: 0 = done (or moved earlier), 1 = a move failed */
static u32 svi_swap(const char *nm)
{
    u32 s = svi_stat(SVI_L_IN, nm, 0), l;
    if (s == SVI_T_NONE) return 0u;
    if (s != SVI_T_DIR) return 1u;
    l = svi_stat(SVI_L_LIVE, nm, 0);
    if (l == SVI_T_DIR) {
        if (svi_mkdir(SVI_L_OLD, 0)) return 1u;
        if (svi_stat(SVI_L_OLD, nm, 0) != SVI_T_NONE) return 1u;               /* never over something in OLD */
        if (svi_move(SVI_L_LIVE, nm, SVI_L_OLD, nm)) return 1u;
    } else if (l != SVI_T_NONE) return 1u;
    return svi_move(SVI_L_IN, nm, SVI_L_LIVE, nm) ? 1u : 0u;
}
/* buf: SVI_MARK_MAX bytes. What it did (SVI_B_*). */
static u32 svi_boot(u8 *buf)
{
    u32 t, n, i, got; void *h = 0; char nm[13];
    t = svi_stat(SVI_L_IN, 0, SVI_MARK_LEAF);
    if (t == SVI_T_NONE) {
        svi_discard(SVI_L_OLD);                                                /* purge any OLD left by an interrupted run */
        if (svi_stat(SVI_L_IN, 0, 0) != SVI_T_DIR) return SVI_B_NONE;
        return svi_discard(SVI_L_IN) ? SVI_B_STUCK : SVI_B_DISCARD;           /* no marker: that import never committed */
    }
    if (t != SVI_T_FILE) return SVI_B_STUCK;
    if (svi_open(SVI_L_IN, 0, SVI_MARK_LEAF, SVI_M_RD, &h)) return SVI_B_STUCK;
    got = svi_rd(h, buf, SVI_MARK_MAX);
    svi_close(h);
    n = svi_mark_ok(buf, got);
    if (!n) {                                                                  /* a marker cut in the middle of its write (even empty: created, its bytes not on disk) or unreadable: the import never committed, and only the staged copy is lost */
        if (svi_del(SVI_L_IN, 0, SVI_MARK_LEAF)) return SVI_B_STUCK;
        return svi_discard(SVI_L_IN) ? SVI_B_STUCK : SVI_B_DISCARD;
    }
    for (i = 0; i < n; i++) {
        u32 k;
        for (k = 0; k < SVS_NAMELEN; k++) nm[k] = (char)buf[12u + 12u * i + k];
        nm[SVS_NAMELEN] = 0;
        if (svi_swap(nm)) return SVI_B_STUCK;
    }
    if (svi_get(buf + 4) == 2u && svi_stat(SVI_L_IN, SVI_NICK, 0) == SVI_T_FILE) {      /* the system link name: only when LIVE has none (now) */
        t = svi_stat(SVI_L_LIVE, SVI_NICK, 0);
        if (t == SVI_T_NONE) { if (svi_move(SVI_L_IN, SVI_NICK, SVI_L_LIVE, SVI_NICK)) return SVI_B_STUCK; }
        else if (t != SVI_T_FILE || svi_del(SVI_L_IN, 0, SVI_NICK)) return SVI_B_STUCK;
    }
    if (svi_del(SVI_L_IN, 0, SVI_MARK_LEAF)) return SVI_B_STUCK;
    svi_del(SVI_L_IN, 0, 0);                                                   /* empty now; a failure leaves an empty folder the next import removes */
    svi_discard(SVI_L_OLD);                                                    /* purge OLD now that every save is in LIVE (prevents duplicate profile cards) */
    return SVI_B_DONE;
}
#endif
