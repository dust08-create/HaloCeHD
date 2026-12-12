/* diskmode.h - the rules of the DISK SPEED setting (#786, D-arch-271 / D-arch-279). Included by diskmode.c (the console) and compiled on the PC by
 * tools/h7/diskmode_test.go, which runs THIS file against a modelled drive. So it is pure: no kernel call, no global, no include; u8 and u32 come from the includer.
 * The drive and the disk are behind struct ud_io (the console's three calls: IDENTIFY, SET FEATURES, read the sample); everything that decides is here.
 *
 * Mode numbers: a list index i is UDMA 2 + i (0..3 = UDMA 2..5). UDMA 2 is the default every start begins at (our kernel sends it, D-arch-271).
 * What is offered (IDENTIFY): word 88 low byte = the supported UDMA modes (bit m = mode m), high byte = the selected one. Word 93 (cable) is a hint:
 * bits 15:14 = 01 make it valid, bit 13 = 1 an 80-wire cable; unknown (0, a SATA bridge) does not hide a mode, a clear 40-wire does.
 * Raising a mode is tested: the same sample is read at UDMA 2 and at the new mode and the two are compared; an error or a difference goes back to UDMA 2. */
#ifndef DISKMODE_H
#define DISKMODE_H

#define UD_MODES      4u                /* list entries: UDMA 2, 3, 4, 5 */
#define UD_HELP_N     8u                /* the row's help strings: one per value, then one per state below */
/* what the row says besides the value (the "fell" state is sticky until the next change) */
enum { UD_ST_OK = 0, UD_ST_UNAVAIL = 1, UD_ST_LOCK = 2, UD_ST_FELL_TEST = 3, UD_ST_FELL_START = 4 };
/* ud_run: UD_R_OK the mode is in use; UD_R_NOTEST no sample could be read at UDMA 2 and the mode was not raised; UD_R_FELL the test failed and the drive is
 * back at UDMA 2 (or, when the drive does not confirm even that, asked to be: nothing more can be done from here) */
enum { UD_R_OK = 0, UD_R_NOTEST = 1, UD_R_FELL = 2 };
enum { UD_W_NONE = 0, UD_W_SET = 1, UD_W_MODE = 2, UD_W_READ = 3, UD_W_DIFF = 4 };

/* the selected UDMA mode of IDENTIFY word 88 (high byte, the highest bit), -1 = none */
static int ud_selected(u32 w88)
{
    int m;
    for (m = 7; m >= 0; m--)
        if (w88 & (0x100u << m)) return m;
    return -1;
}

/* the list index of a selected mode: UDMA 0 and 1 (or none) show as UDMA 2, a mode past 5 as UDMA 5 */
static u32 ud_index(int sel)
{
    return sel < 3 ? 0u : sel > 5 ? UD_MODES - 1u : (u32)sel - 2u;
}

/* the offered list indexes, bit i = index i: index 0 always; a higher one when word 88 lists it, unless word 93 says 40-wire */
static u32 ud_offer(u32 w88, u32 w93)
{
    u32 m = 1u, i;
    if ((w93 & 0xC000u) == 0x4000u && !(w93 & 0x2000u)) return m;
    for (i = 1; i < UD_MODES; i++)
        if (w88 & (1u << (2u + i))) m |= 1u << i;
    return m;
}

/* the spinner: cur is where the player left it, prev what the row showed last (the list has 4 entries and wraps, so a step of one down is cur = prev - 1 mod 4;
 * anything else, the first look (prev 0xFF) included, counts as up), offer the allowed indexes (the caller always allows the mode in use). The next allowed
 * entry in the direction the player turned. */
static u32 ud_pick(u32 cur, u32 prev, u32 offer)
{
    u32 n, step = ((cur - prev) & 3u) == 3u ? UD_MODES - 1u : 1u;
    cur &= UD_MODES - 1u;
    for (n = UD_MODES; n; n--, cur = (cur + step) & (UD_MODES - 1u))
        if (offer >> cur & 1u) return cur;
    return 0;
}

/* the help string of the row: the value's own, or the state's when there is one to tell */
static u32 ud_help(u32 value, u32 state) { return state ? 3u + state : value; }

/* ---- the sample hash: FNV-1a over the sample's dwords. One changed dword always changes it (xor with an odd multiplier is a bijection per step); two or more
 * changes cancel with a chance of 2^-32 ---- */
#define UD_H0 0x811C9DC5u
static u32 ud_hash(u32 a, const u8 *p, u32 n)
{
    u32 i;
    for (i = 0; i + 4u <= n; i += 4u)
        a = (a ^ ((u32)p[i] | (u32)p[i + 1u] << 8 | (u32)p[i + 2u] << 16 | (u32)p[i + 3u] << 24)) * 0x01000193u;
    return a;
}

/* ---- the drive, as the logic sees it ---- */
struct ud_io {
    u32 (*ident)(void *c);                      /* IDENTIFY again: 1 = read, the answers below are fresh */
    int (*sel)(void *c);                        /* the selected mode of the last IDENTIFY (ud_selected of word 88) */
    u32 (*set)(void *c, u32 idx);               /* SET FEATURES, transfer mode UDMA 2 + idx: 1 = the drive took it (no error status) */
    u32 (*read)(void *c, u32 *h);               /* read the sample and hash it into *h (set to UD_H0 first; ud_hash); 1 = read whole and not all zero */
};
struct ud_res { u8 code, why; };

/* Put the drive on list index to (from = the index in use now). Raising: UDMA 2 first when it is not there, a baseline read at UDMA 2, the new mode, the drive
 * must say it is selected, the same sample again, the two hashes must be equal. Any failure goes back to UDMA 2. Lowering to 0 is not tested. */
static struct ud_res ud_run(const struct ud_io *io, void *c, u32 from, u32 to)
{
    struct ud_res r;
    u32 a = UD_H0, b = UD_H0;
    r.code = UD_R_OK; r.why = UD_W_NONE;
    if (to == from || to >= UD_MODES) return r;
    if (!to) r.why = UD_W_SET;                                  /* lowering: untested, UDMA 2 must be confirmed */
    else if (from && !io->set(c, 0)) r.why = UD_W_SET;
    else if (!io->read(c, &a)) {
        if (!from) { r.code = UD_R_NOTEST; return r; }
        r.why = UD_W_READ;
    } else if (!io->set(c, to)) r.why = UD_W_SET;
    else if (!io->ident(c) || io->sel(c) != (int)(2u + to)) r.why = UD_W_MODE;
    else if (!io->read(c, &b)) r.why = UD_W_READ;
    else if (a != b) r.why = UD_W_DIFF;
    if (!r.why) return r;
    r.code = UD_R_FELL;                                         /* any failure: UDMA 2 (a lowering is its own request: only the confirmation is checked) */
    if (io->set(c, 0) && io->ident(c) && io->sel(c) == 2 && !to) { r.code = UD_R_OK; r.why = UD_W_NONE; }
    return r;
}

/* ---- what a start and a menu change do to the saved setting (saved = ini disk_speed, try = ini disk_try) ----
 * try is 1 from the save that follows a raised mode until the first level loaded at that mode (diskmode.c ud_loaded): a start that finds it still 1 did not
 * get that far, and goes back to UDMA 2. The mark is written with the menu's own save and cleared by one write at the first level load: a start with the mode
 * proven writes nothing. */
#define UD_NONE       0xFFu             /* ud_plan.apply: nothing to put on the drive */
struct ud_plan { u8 apply, saved, try, fell, dirty; };      /* apply = the list index to put on the drive (0 = lower to UDMA 2) or UD_NONE */

static void ud_plan_start(struct ud_plan *p, u32 saved, u32 try, u32 ours, u32 ok, u32 offer)
{
    p->apply = UD_NONE; p->saved = (u8)saved; p->try = (u8)try; p->fell = UD_ST_OK; p->dirty = 0;
    if (!ok || !ours) return;                                   /* nothing is read, nothing is changed: the setting belongs to the kernel that runs */
    if (saved >= UD_MODES) saved = 0;
    if (!saved) { if (try) { p->try = 0; p->dirty = 1; } return; }
    if (try) { p->saved = 0; p->try = 0; p->fell = UD_ST_FELL_START; p->dirty = 1; return; }
    if (!(offer >> saved & 1u)) { p->fell = UD_ST_UNAVAIL; return; }   /* this drive does not list it: the ini keeps the choice, the drive stays at UDMA 2 */
    p->apply = (u8)saved;
}

static void ud_plan_menu(struct ud_plan *p, u32 choice, u32 saved, u32 try, u32 inuse, u32 ours, u32 ok, u32 offer)
{
    p->apply = UD_NONE; p->saved = (u8)saved; p->try = (u8)try; p->fell = UD_ST_OK; p->dirty = 0;
    if (!ok || !ours) return;                                   /* the row is locked there; a save changes nothing */
    if (choice >= UD_MODES || choice == inuse) return;
    if (!(offer >> choice & 1u)) return;
    p->apply = (u8)choice;
}

/* the result of ud_run applied to the plan; menu = 1 for a menu change, 0 for the start's apply */
static void ud_settle(struct ud_plan *p, struct ud_res r, u32 want, u32 menu)
{
    if (r.code == UD_R_OK) {
        if (menu) { p->saved = (u8)want; p->try = want ? 1u : 0u; p->dirty = 1; }
        return;
    }
    if (r.code == UD_R_NOTEST) { p->fell = UD_ST_UNAVAIL; return; }
    p->saved = 0; p->try = 0; p->fell = UD_ST_FELL_TEST; p->dirty = 1;
}

#endif
