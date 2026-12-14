/* sv_scan.h - the rules of the save scanner (#857 = #772 S2; D-arch-252, D-arch-256..258). Included by sv_scan.c (the console) and compiled on the PC by
 * tools/h7/sv_scan_test.go, which runs THIS file on tables (folder names, SaveMeta.xbx texts, folder listings, duplicate pairs, summaries). So it is pure: no kernel
 * call, no global, no include; u8 / u16 / u32 come from the includer, and nothing here allocates.
 *
 * What the scanner reads (all read-only): for each partition P in 1, 2, 6..14 the folder \Device\Harddisk0\Partition<P>\UDATA\4D530004 (Halo's U:) and
 * \TDATA\4D530004 (T:). A Halo save in it is a folder with a 12 hex digit name (the hash of the save name, 0x13D41) holding
 *   SaveMeta.xbx   the save's name ("Name=<text>", UTF-16, 0x1417C writes it, 0x13FA2 reads it)
 *   blam.sav       a profile, exactly 512 bytes: the first 0x30 bytes, then their 20 byte signature          (0x30A10 checks it)
 *   blam.lst       a game type, exactly 512 bytes: the first 0x68 bytes, then their 20 byte signature        (0x2F9F0 checks it)
 *   savegame.bin   the profile's campaign save, 0x380000 bytes from the day the profile is made (0x313D0)
 * A folder with a hex name that lacks SaveMeta.xbx, or has no 512 byte blam file, or whose signature does not match, is DAMAGED: counted, never listed as a save.
 * One folder seen under two drives (a Cerbios redirect, P3) is listed once: same name, same sizes, same times = DUP.
 *
 * The result block (what xbx reads: tools/xbx/cmd_saves.go decodes exactly this layout; _Static_asserts pin the sizes). All fields little endian. */
#ifndef SV_SCAN_H
#define SV_SCAN_H

#define SVS_MAGIC       0x4E435353u               /* "SSCN" */
#define SVS_VER         1u
#define SVS_NPART       11u                       /* partitions 1, 2, 6..14 */
#define SVS_NREC        160u                      /* save folders kept in all (more are counted in nover, not kept) */
#define SVS_NAMELEN     12u
#define SVS_LABEL       20u                       /* 19 characters of the save's name and a NUL */
#define SVS_MAIN_SIZE   512u                      /* blam.sav / blam.lst */
#define SVS_PROF_SIGN   0x30u                     /* bytes the profile's signature covers; the signature follows */
#define SVS_GT_SIGN     0x68u                     /* the same for a game type */
#define SVS_SIG_LEN     20u
#define SVS_BIN_SIZE    0x380000u                 /* savegame.bin */
#define SVS_TDATA_NONE  0xFFFFu                   /* tdata count: no TDATA folder */

/* state of the whole scan (svs_hdr.state) */
enum { SVS_S_IDLE = 0, SVS_S_RUN = 1, SVS_S_DONE = 2, SVS_S_REFUSED = 3 /* menu block tail under 16 KB */ };
/* state of one partition (svs_drv.state) */
enum { SVS_D_NEW = 0, SVS_D_NONE = 1 /* no UDATA\4D530004 (status says why) */, SVS_D_LISTED = 2, SVS_D_DONE = 3 };
/* record flags (svs_rec.flags) */
#define SVF_META       0x01u                     /* SaveMeta.xbx is there */
#define SVF_MAIN       0x02u                     /* a 512 byte blam.sav or blam.lst is there */
#define SVF_SIG        0x04u                     /* its signature matched */
#define SVF_BIN        0x08u                     /* savegame.bin is there with its full size */
#define SVF_BINDATA    0x10u                     /* and its first 16 bytes are not all zero (a campaign save was written; [L], P3 tells) */
#define SVF_DUP        0x20u                     /* the same folder was seen earlier on another drive */
#define SVF_UNCHK      0x40u                     /* not verifiable on this kernel: the title's signature key is null or all zero (a no-keys kernel, D-arch-314) or the game's signature routine gave no handle. Listed, counted apart (nunv), neither valid nor damaged */
#define SVF_DONE       0x80u                     /* the files were read */
enum { SVS_K_NONE = 0, SVS_K_PROFILE = 1, SVS_K_GAMETYPE = 2 };

struct svs_rec {                                  /* 64 bytes */
    u8 drv, flags, kind, pad;
    char name[SVS_NAMELEN];                       /* not NUL terminated */
    u32 flo, fhi;                                /* the folder's LastWriteTime (100 ns since 1601) */
    u32 mlo, mhi;                                /* the blam file's LastWriteTime */
    u32 szmeta, szmain, szbin;                   /* sizes (EndOfFile low) of SaveMeta.xbx, the blam file, savegame.bin (0 = not there) */
    char label[SVS_LABEL];                        /* the name from SaveMeta.xbx, ASCII, NUL terminated ("" if none) */
};
struct svs_drv {                                  /* 40 bytes */
    u8 letter, part, state, pad;
    u32 status;                                  /* NTSTATUS of the open of UDATA\4D530004 (0 = opened) */
    u16 nfold;                                   /* 12 hex digit folders seen */
    u16 nprof, ngt;                              /* valid profiles / game types (duplicates of an earlier drive not counted) */
    u16 ndmg;                                    /* damaged folders (not duplicates) */
    u16 ncamp;                                   /* valid profiles whose savegame.bin has data */
    u16 ndup;                                    /* folders already listed under an earlier drive */
    u16 tdata;                                   /* entries in TDATA\4D530004, SVS_TDATA_NONE if there is no such folder */
    u16 other;                                   /* UDATA entries that are not save folders (NICKNAME.XBN ...) */
    u32 newlo, newhi;                            /* the newest blam file time among its valid, not duplicate saves (0 = none; the PC says whether the clock is plausible) */
    u16 first, nrec;                             /* its records: rec[first .. first + nrec) */
    u16 nunv;                                    /* files complete but not verifiable on this kernel (SVF_UNCHK), duplicates not counted */
    u16 spare;
};
struct svs_hdr {                                  /* 64 bytes */
    u32 magic, ver;
    u32 state;                                   /* SVS_S_* */
    u32 gen;                                     /* the menu block generation the scan runs in (g_ui_gen) */
    u32 drive;                                   /* the partition being scanned, index into drv[] */
    u32 cur;                                     /* the record being read */
    u32 nrec;                                    /* records kept */
    u32 nover;                                   /* save folders beyond SVS_NREC (counted, not kept) */
    u32 ticks, steps;                            /* menu frames that did work, steps done */
    u32 us_max;                                  /* the longest slice in microseconds */
    u32 us_total;                                /* all slices */
    u32 free_tail;                               /* free bytes of the menu block at the start (refused below 16 KB) */
    u32 scans;                                   /* scans completed since boot */
    u32 spare[2];
};
_Static_assert(sizeof(struct svs_rec) == 64u, "svs_rec is 64 bytes: tools/xbx/cmd_saves.go decodes it");
_Static_assert(sizeof(struct svs_drv) == 40u, "svs_drv is 40 bytes: tools/xbx/cmd_saves.go decodes it");
_Static_assert(sizeof(struct svs_hdr) == 64u, "svs_hdr is 64 bytes: tools/xbx/cmd_saves.go decodes it");

/* partition number of drive index i (0..10) and its drive letter. E: is 1, C: is 2, then F: G: H: ... N: are 6 .. 14 (X, Y, Z are the caches 3 to 5, skipped; 0 is the raw disk). */
static u32 svs_part(u32 i) { return i == 0u ? 1u : i == 1u ? 2u : i + 4u; }
static u32 svs_letter(u32 part) { return part == 1u ? 'E' : part == 2u ? 'C' : part >= 6u && part <= 14u ? 'F' + (part - 6u) : 0u; }

static u32 svs_lc(u32 c) { return (c >= 'A' && c <= 'Z') ? c + 32u : c; }
static u32 svs_ieq(const char *a, u32 an, const char *b)   /* the name a (an chars) equals the NUL terminated b, case-insensitive (FATX) */
{
    u32 i;
    for (i = 0; i < an; i++) if (!b[i] || svs_lc((u8)a[i]) != svs_lc((u8)b[i])) return 0;
    return !b[an];
}

/* a save folder name: exactly 12 hex digits */
static u32 svs_hex12(const char *s, u32 n)
{
    u32 i, c;
    if (n != SVS_NAMELEN) return 0;
    for (i = 0; i < n; i++) {
        c = (u8)s[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'))) return 0;
    }
    return 1;
}

/* the folder's own listing entry: name, size and time of one file of a save folder, folded into the record */
static void svs_entry(struct svs_rec *r, const char *nm, u32 nl, u32 size, u32 tlo, u32 thi)
{
    if (svs_ieq(nm, nl, "SaveMeta.xbx")) { r->flags |= SVF_META; r->szmeta = size; }
    else if (svs_ieq(nm, nl, "blam.sav") && r->kind != SVS_K_GAMETYPE) { r->kind = SVS_K_PROFILE; r->szmain = size; r->mlo = tlo; r->mhi = thi; }
    else if (svs_ieq(nm, nl, "blam.lst") && r->kind != SVS_K_PROFILE) { r->kind = SVS_K_GAMETYPE; r->szmain = size; r->mlo = tlo; r->mhi = thi; }
    else if (svs_ieq(nm, nl, "savegame.bin")) r->szbin = size;
}
/* the listing is done: which flags the sizes give */
static void svs_sized(struct svs_rec *r)
{
    if (r->kind != SVS_K_NONE && r->szmain == SVS_MAIN_SIZE) r->flags |= SVF_MAIN;
    if (r->kind == SVS_K_PROFILE && r->szbin == SVS_BIN_SIZE) r->flags |= SVF_BIN;
}

/* the bytes the signature covers for this record's kind, 0 if the record has no blam file */
static u32 svs_signed(const struct svs_rec *r) { return r->kind == SVS_K_PROFILE ? SVS_PROF_SIGN : r->kind == SVS_K_GAMETYPE ? SVS_GT_SIGN : 0u; }
/* the 512 bytes d (a blam file) against the 20 byte digest g computed over svs_signed bytes: 1 = the stored signature is g */
static u32 svs_sig_ok(const struct svs_rec *r, const u8 *d, const u8 *g)
{
    u32 i, at = svs_signed(r);
    if (!at) return 0;
    for (i = 0; i < SVS_SIG_LEN; i++) if (d[at + i] != g[i]) return 0;
    return 1;
}
/* the first 16 bytes of savegame.bin hold anything but zero */
static u32 svs_any(const u8 *d, u32 n) { u32 i; for (i = 0; i < n; i++) if (d[i]) return 1; return 0; }

/* the save's name out of SaveMeta.xbx (d, n bytes): UTF-16 text with or without the byte order mark FF FE, or plain 8 bit text; the line "Name=<text>" (the key
 * case-insensitive), up to the end of the line. Characters above 0x7E or below 0x20 become '?'. o gets at most cap - 1 characters and a NUL; the count.
 * Not found: o is "" and 0. */
static u32 svs_label(const u8 *d, u32 n, char *o, u32 cap)
{
    static const char key[] = "name=";
    u32 w = 1u, i = 0, k, c, m = 0;
    o[0] = 0;
    if (!cap) return 0;
    if (n >= 2u && d[0] == 0xFFu && d[1] == 0xFEu) { w = 2u; i = 2u; }
    else if (n >= 2u && d[1] == 0 && d[0] != 0) w = 2u;                       /* UTF-16 without the mark */
    for (; i + w <= n; i += w) {
        if (i + 5u * w > n) break;
        for (k = 0; k < 5u; k++) {
            c = d[i + k * w] | (w == 2u ? (u32)d[i + k * w + 1u] << 8 : 0u);
            if (svs_lc(c) != (u32)(u8)key[k]) break;
        }
        if (k < 5u) { if (w == 1u) while (i < n && d[i] != '\n') i++; continue; }
        for (i += 5u * w; i + w <= n; i += w) {
            c = d[i] | (w == 2u ? (u32)d[i + 1u] << 8 : 0u);
            if (c == '\r' || c == '\n' || c == 0u) break;
            if (m + 1u < cap) o[m++] = (c >= 0x20u && c <= 0x7Eu) ? (char)c : '?';
        }
        o[m] = 0;
        return m;
    }
    return 0;
}

/* a and b are the same folder: the same name, sizes and times (the case of the name does not count) */
static u32 svs_same(const struct svs_rec *a, const struct svs_rec *b)
{
    u32 i;
    for (i = 0; i < SVS_NAMELEN; i++) if (svs_lc((u8)a->name[i]) != svs_lc((u8)b->name[i])) return 0;
    return a->kind == b->kind && a->szmeta == b->szmeta && a->szmain == b->szmain && a->szbin == b->szbin &&
           a->flo == b->flo && a->fhi == b->fhi && a->mlo == b->mlo && a->mhi == b->mhi;
}
/* every record that repeats an EARLIER one (lower index = lower drive order) gets SVF_DUP; the count */
static u32 svs_dedup(struct svs_rec *r, u32 n)
{
    u32 i, j, d = 0;
    for (i = 1; i < n; i++) {
        for (j = 0; j < i; j++)
            if (r[j].drv != r[i].drv && !(r[j].flags & SVF_DUP) && svs_same(&r[j], &r[i])) { r[i].flags |= SVF_DUP; d++; break; }
    }
    return d;
}
/* a save folder that is a save: its files are there and its signature matched */
static u32 svs_valid(const struct svs_rec *r)
{
    return (r->flags & SVF_META) && (r->flags & SVF_MAIN) && (r->flags & SVF_SIG);
}
/* its files are there but the signature could not be judged on this kernel (no key): neither valid nor damaged */
static u32 svs_unv(const struct svs_rec *r)
{
    return (r->flags & SVF_META) && (r->flags & SVF_MAIN) && !(r->flags & SVF_SIG) && (r->flags & SVF_UNCHK);
}
/* the 16 key bytes k (4 dwords, read in place and only OR-ed: never copied or stored) can sign: not null, not all zero. A no-keys kernel exports zero (D-arch-314). */
static u32 svs_key_usable(const volatile u32 *k)
{
    if (!k) return 0;
    return (k[0] | k[1] | k[2] | k[3]) != 0;
}
/* the summaries of drive index di out of its records (after svs_dedup): counts and the newest blam time */
static void svs_sum(struct svs_drv *d, const struct svs_rec *r)
{
    u32 i;
    d->nprof = d->ngt = d->ndmg = d->ncamp = d->ndup = d->nunv = 0; d->newlo = d->newhi = 0;
    for (i = 0; i < d->nrec; i++) {
        const struct svs_rec *x = &r[d->first + i];
        if (x->flags & SVF_DUP) { d->ndup++; continue; }
        if (svs_unv(x)) { d->nunv++; continue; }
        if (!svs_valid(x)) { d->ndmg++; continue; }
        if (x->kind == SVS_K_PROFILE) { d->nprof++; if ((x->flags & SVF_BIN) && (x->flags & SVF_BINDATA)) d->ncamp++; } else d->ngt++;
        if (x->mhi > d->newhi || (x->mhi == d->newhi && x->mlo > d->newlo)) { d->newhi = x->mhi; d->newlo = x->mlo; }
    }
}
/* Whether a time is a real date (the console clock without a battery restarts at 2001-01-01) is the PC's to say: tools/xbx/cmd_saves.go svsPlausible, 2002-01-01 .. 2100-01-01. */
#endif
