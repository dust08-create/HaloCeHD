/* devdir.c - the dev root D:\h720dev (#700, D-proc-216 / D-proc-218; TELEM builds, #included by occ.c before telem.c).
 *
 * Every file a dev build writes on the console's disk that is not owned by another module lives under D:\h720dev\<folder>, each folder
 * with a cap and an oldest-first rotation, so nothing can build up in the game root or run away on the drive:
 *   scenes\NAME.bin   telem.c tl_scene_do (xbx scene save): never trimmed here (a scene is a named fixture: xbx rotates them, and it
 *                     knows which ones the scene tables list); a new one is refused at DD_HARD_SCENES entries or under the floor
 *   telem\telemNNNN.bin  asm telem_file_tick (a capture nobody heard): the oldest go beyond DD_CAP_TELEM
 *   rec\recNNNN.inp   telem.c tl_rec_save (the input recorder): the oldest go beyond DD_CAP_REC
 *   burst\NNNN\       burst.c (the AA frame burst): the oldest folders go beyond DD_CAP_BURST
 *   boot\             xbx deploy (halo_hd.ini.old)             xbx\   xbx put's agent scratch (xbx rotates it and wipes it at seat release)
 * Not here, by design: D:\screenshots (release path, shotfs.c), D:\bugs (shotfs.c), D:\crashes (dw_boot.c), D:\core (Halo's one core slot), Z:\
 * (fz_*), and the fixed-name files a build opens before any folder logic exists (h720boot.flg, halo_hd.ini, debug.log, crash.log, h720ini.bad).
 * tools/xbx/devroot.go has the same folders and caps; TestDevCapsMatchConsole fails when the numbers differ.
 *
 * Every write goes through dd_room first: it makes D:\h720dev\<sub>, rotates the oldest entries out beyond the cap, and keeps DD_FLOOR
 * (64 MiB, as shotfs.c SS_FLOOR and xw.c XW_FLOOR) free on the volume by dropping the oldest entries of that folder. Game thread, PASSIVE,
 * synchronous, nothing per frame. Deleting an entry that is a folder deletes the files in it first (a burst folder: at most 97). */
#define DD_ROOT        "\\??\\D:\\h720dev"
#define DD_FLOOR       0x04000000u
#define DD_CAP_SCENES  32u                 /* xbx rotates at this many (unlisted scenes first) */
#define DD_HARD_SCENES 48u                 /* the console's own stop: a save beyond it is refused (status 9) */
#define DD_CAP_TELEM   20u
#define DD_CAP_REC     20u
#define DD_CAP_BURST   6u
#define DD_CAP_BOOT    4u
#define DD_CAP_XBX     64u
#define DD_MIB_XBX     256u                /* the byte cap of xbx/ (xbx's) */
#define DD_TAB         48u
struct dd_ent { unsigned long long t; u8 dir, gone; char name[30]; };
static struct dd_ent dd_tab[DD_TAB];
static u32 dd_tn, dd_total;
static char dd_kid[64][16];
static u32 dd_kn;
static char dd_p[96], dd_q[128], dd_r[160];

static u32 dd_collect(const u8 *e, void *ctx)
{
    u32 nl = FXE_NLEN(e), i; struct dd_ent *t; (void)ctx;
    dd_total++;
    if (dd_tn >= DD_TAB || nl >= 30u) return 0;                    /* a longer name is not one of ours */
    t = &dd_tab[dd_tn++];
    t->t = FXE_TIME(e); t->dir = (FXE_ATTR(e) & 0x10u) != 0; t->gone = 0;
    for (i = 0; i < nl; i++) t->name[i] = FXE_NAME(e)[i];
    t->name[nl] = 0;
    return 0;
}
static u32 dd_kidcb(const u8 *e, void *ctx)
{
    u32 nl = FXE_NLEN(e), i; (void)ctx;
    if (dd_kn >= 64u || nl >= 16u) return 0;
    for (i = 0; i < nl; i++) dd_kid[dd_kn][i] = FXE_NAME(e)[i];
    dd_kid[dd_kn++][nl] = 0;
    return 0;
}
static u32 dd_dirp(const char *sub)                                /* dd_p = D:\h720dev[\sub] */
{
    u32 k = str_cat(dd_p, 0, DD_ROOT);
    if (sub) { dd_p[k++] = '\\'; k = str_cat(dd_p, k, sub); }
    return k;
}
static u32 dd_mk(const char *sub)                                  /* D:\h720dev and D:\h720dev\<sub> exist: 1 */
{
    void *h; u32 k = dd_dirp(0);
    if (fx_open(dd_p, k, &h, 0x00100001u, 3 /* FILE_OPEN_IF */, 0x21, 0x10) < 0) return 0;
    fx_close(h);
    if (sub) {
        k = dd_dirp(sub);
        if (fx_open(dd_p, k, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 0;
        fx_close(h);
    }
    return 1;
}
/* the entry t of the folder dd_p goes: a folder's files first, listed and deleted again until the folder is empty (bounded: a burst folder
 * holds up to 97 files, 64 are listed per round). 1 = the entry is gone (the delete of the entry itself succeeded), 0 = it is not */
static u32 dd_del(u32 dl, const struct dd_ent *t)
{
    u32 ql = str_cat(dd_q, 0, dd_p), i, round;
    dd_q[ql++] = '\\'; ql = str_cat(dd_q, ql, t->name);
    if (t->dir) {
        for (round = 0; round < 8u; round++) {
            dd_kn = 0;
            if (fx_each(dd_q, ql, dd_kidcb, 0, 64u) == 0xFFFFFFFFu || !dd_kn) break;
            for (i = 0; i < dd_kn; i++) {
                u32 rl = str_cat(dd_r, 0, dd_q);
                dd_r[rl++] = '\\'; rl = str_cat(dd_r, rl, dd_kid[i]);
                fx_rm(dd_r, rl, 0);
            }
        }
    }
    (void)dl;
    return fx_rm(dd_q, ql, t->dir) == 0;
}
/* the folder dd_p (length dl): delete the oldest entries (write time, then list order) until at most keep remain; the number left
 * (keep 0xFFFFFFFF only counts). dd_total counts every entry, the table holds the first DD_TAB: a longer folder is trimmed batch by batch
 * (8 rounds, the oldest of each batch). An entry that could not be deleted still counts. */
static u32 dd_trim(u32 dl, u32 keep)
{
    u32 left = 0, i, o, round, del;
    for (round = 0; round < 8u; round++) {
        dd_tn = 0; dd_total = 0;
        if (fx_each(dd_p, dl, dd_collect, 0, 512u) == 0xFFFFFFFFu) return 0;
        left = dd_total;
        if (keep == 0xFFFFFFFFu || left <= keep) return left;
        for (del = 0; left > keep; ) {
            for (o = DD_TAB, i = 0; i < dd_tn; i++) if (!dd_tab[i].gone && (o == DD_TAB || dd_tab[i].t < dd_tab[o].t)) o = i;
            if (o == DD_TAB) break;
            dd_tab[o].gone = 1;
            if (dd_del(dl, &dd_tab[o])) { left--; del++; }
        }
        if (!del) break;
    }
    return left;
}
static u32 dd_avail(unsigned long long *av)                        /* free bytes of the volume: 1, or 0 when it cannot be asked */
{
    void *h; u32 k = dd_dirp(0), r;
    if (fx_open(dd_p, k, &h, 0x00100001u, 1 /* FILE_OPEN */, 0x21, 0x10) < 0) return 0;
    r = fx_avail(h, av); fx_close(h);
    return r;
}
/* a new entry of `need` bytes may be written into D:\h720dev\<sub>: 0, else a status (5 the folder cannot be made, 9 full, 10 under the floor).
 * keep != 0: the oldest entries go until at most keep - 1 remain, then one by one while the volume has less than DD_FLOOR + need free.
 * keep == 0: nothing is deleted (scenes): refused at `hard` entries (0 = no such stop) or under the floor. */
u32 dd_room(const char *sub, u32 keep, u32 hard, u32 need)
{
    u32 dl, i, n; unsigned long long av;
    if (!dd_mk(sub)) return 5;
    dl = dd_dirp(sub);
    if (keep) dd_trim(dl, keep - 1u);
    else if (hard) {
        dd_tn = dd_total = 0;
        n = fx_each(dd_p, dl, dd_collect, 0, 512u);
        if (n != 0xFFFFFFFFu && n >= hard) return 9;
    }
    for (i = 0; i < 16u; i++) {
        if (!dd_avail(&av) || av >= (unsigned long long)DD_FLOOR + need) return 0;     /* free space unknown: go on, the write fails by itself */
        if (!keep) return 10;
        dl = dd_dirp(sub);
        n = dd_trim(dl, 0xFFFFFFFFu);
        if (!n) return 10;
        dd_trim(dl, n - 1u);
    }
    return 10;
}
/* asm telem_file_tick, before it creates telemNNNN.bin (a full ring: 256 batches of 1040 B): 1 = go on */
u32 dd_telem_prep(void) { return dd_room("telem", DD_CAP_TELEM, 0, 0x44000u) == 0; }
