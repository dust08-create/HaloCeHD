package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #867 (S3 of #772, the staged save import). src/sv_imp.h is the console's own state machine; this test compiles THAT header with the PC's C compiler behind an
// in-memory disk and runs it for real: the import, the swap at the next start, and a power cut after every write, flush, create, rename and delete of both (the
// cut variants: the call is lost; a torn write keeps half its bytes; everything not flushed is lost). After every cut the disk is checked: a save is the old one
// or the new one, never a mix and never gone, the live folder is untouched until the swap, the source is never written, and the next start finishes the job.
// Nothing is re-implemented in Go: the driver prints OK or the first failures, and the counters prove the loops ran.

const svImpDriver = `
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <stdint.h>
#include <stdarg.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
typedef unsigned long long u64;
#define SVI_SPARE 100000u
/* the primitives sv_imp.h calls, defined below over the in-memory disk */
static u32 svi_mkdir(u32 loc, const char *nm);
static u32 svi_open(u32 loc, const char *nm, const char *leaf, u32 mode, void **h);
static u32 svi_rd(void *h, void *p, u32 n);
static u32 svi_wr(void *h, const void *p, u32 n);
static u32 svi_flush(void *h);
static u32 svi_fsize(void *h, u32 *out);
static void svi_close(void *h);
static u32 svi_stat(u32 loc, const char *nm, const char *leaf);
static u32 svi_move(u32 l1, const char *n1, u32 l2, const char *n2);
static u32 svi_del(u32 loc, const char *nm, const char *leaf);
static u32 svi_first(u32 loc, const char *nm, char *out);
static u32 svi_nlive(void);
static u32 svi_free(void);
#include "sv_imp.h"

/* ---------------------------------------------------------------- the disk */
#define MAXN 600
struct node { char name[48]; int parent, isdir, used; u32 size, dsize, cap; u8 *data; };
static struct node N[MAXN];
static int nn;
static u32 cap_bytes, lie;                 /* 0 = unlimited; lie is added to the free space the machine is told (a disk that fills up after the check) */
static int mut_n, cut_at = -1, cutflag, torn, lose, flip_at = -1, wr_n, rev;
static int srcmut, livemut;
static char lie_name[48];            /* a delete of this name says "gone" and leaves it (fx_rm does that for 0xC0000033/34/3A) */
static int g_nick_src, g_nick_live;  /* the source holds NICKNAME.XBN; LIVE holds one */
static u64 origNick, srcNick;
static u32 muts_at_loc[4];
static int fails, checks, cutruns;
static void fail(const char *f, ...)
{
    va_list a; va_start(a, f);
    if (fails++ < 12) { vprintf(f, a); printf("\n"); }
    va_end(a);
}
#define CHECK(c, ...) do { checks++; if (!(c)) fail(__VA_ARGS__); } while (0)

static int lc(int c) { return c >= 'A' && c <= 'Z' ? c + 32 : c; }
static int ieq(const char *a, const char *b) { for (; *a && *b; a++, b++) if (lc((u8)*a) != lc((u8)*b)) return 0; return !*a && !*b; }
static int find(int parent, const char *nm) { int i; for (i = 0; i < nn; i++) if (N[i].used && N[i].parent == parent && i != parent && ieq(N[i].name, nm)) return i; return -1; }
static int addnode(int parent, const char *nm, int isdir)
{
    int i;
    for (i = 0; i < nn; i++) if (!N[i].used) break;
    if (i == nn) { if (nn == MAXN) { printf("disk full of nodes\n"); exit(2); } nn++; }
    memset(&N[i], 0, sizeof N[i]);
    strncpy(N[i].name, nm, 47); N[i].parent = parent; N[i].isdir = isdir; N[i].used = 1;
    return i;
}
static void dropnode(int i) { free(N[i].data); memset(&N[i], 0, sizeof N[i]); }
static void disk_reset(void)
{
    int i;
    for (i = 0; i < nn; i++) free(N[i].data);
    memset(N, 0, sizeof N); nn = 0;
    N[0].used = 1; N[0].isdir = 1; N[0].parent = -1; nn = 1;
    addnode(0, "SRC", 1);          /* 1 */
    addnode(0, "saves", 1);        /* 2 */
    addnode(2, "UDATA", 1);        /* 3 */
    lie_name[0] = 0; cap_bytes = 0; lie = 0; mut_n = 0; cut_at = -1; cutflag = 0; torn = lose = 0; flip_at = -1; wr_n = 0; srcmut = livemut = 0;
    memset(muts_at_loc, 0, sizeof muts_at_loc);
}
static void snap_take(struct node *o, int *n) { int i; memcpy(o, N, sizeof N); for (i = 0; i < nn; i++) if (N[i].data) { o[i].data = malloc(N[i].cap ? N[i].cap : 1); memcpy(o[i].data, N[i].data, N[i].size); } *n = nn; }
static void snap_put(const struct node *o, int n)
{
    int i;
    for (i = 0; i < nn; i++) free(N[i].data);
    memcpy(N, o, sizeof N); nn = n;
    for (i = 0; i < nn; i++) if (o[i].data) { N[i].data = malloc(o[i].cap ? o[i].cap : 1); memcpy(N[i].data, o[i].data, o[i].size); }
}
static void snap_free(struct node *o, int n) { int i; for (i = 0; i < n; i++) free(o[i].data); }

static int locnode(u32 loc)
{
    switch (loc) {
    case SVI_L_SRC: return 1;
    case SVI_L_LIVE: return find(2, "UDATA");
    case SVI_L_IN: return find(2, "in");
    default: return find(2, "old");
    }
}
static int resolve(u32 loc, const char *nm, const char *leaf)
{
    int n = locnode(loc);
    if (n < 0) return -1;
    if (nm) { n = find(n, nm); if (n < 0) return -1; }
    if (leaf) { if (!N[n].isdir) return -1; n = find(n, leaf); }
    return n;
}
static void do_cut(void)
{
    int i;
    cutflag = 1;
    if (lose) for (i = 0; i < nn; i++) if (N[i].used && !N[i].isdir) N[i].size = N[i].dsize;
}
/* a call that changes the disk: 1 = it happens, 0 = the power is gone (before it) */
static int mutok(u32 loc)
{
    if (cutflag) return 0;
    if (mut_n == cut_at) { do_cut(); return 0; }
    mut_n++; muts_at_loc[loc]++;
    if (loc == SVI_L_SRC) srcmut = 1;
    if (loc == SVI_L_LIVE) livemut = 1;
    return 1;
}
static u32 used_bytes(void) { int i; u32 s = 0; for (i = 0; i < nn; i++) if (N[i].used && !N[i].isdir) s += N[i].size; return s; }

struct hnd { int node; u32 pos, loc; int w; };
static struct hnd H[256]; static int nh;
static struct hnd *hof(void *h) { return &H[(uintptr_t)h - 1]; }

static u32 svi_mkdir(u32 loc, const char *nm)
{
    int p, n;
    if (cutflag) return 1;
    if (!nm) {
        n = locnode(loc);
        if (n >= 0) return N[n].isdir ? 0 : 1;
        if (!mutok(loc)) return 1;
        addnode(2, loc == SVI_L_IN ? "in" : "old", 1);
        return 0;
    }
    p = locnode(loc);
    if (p < 0) return 1;
    n = find(p, nm);
    if (n >= 0) return N[n].isdir ? 0 : 1;
    if (!mutok(loc)) return 1;
    addnode(p, nm, 1);
    return 0;
}
static u32 svi_open(u32 loc, const char *nm, const char *leaf, u32 mode, void **h)
{
    int p, n;
    if (cutflag) return 1;
    if (mode == SVI_M_RD) { n = resolve(loc, nm, leaf); if (n < 0 || N[n].isdir) return 1; }
    else {
        p = nm ? resolve(loc, nm, 0) : locnode(loc);
        if (p < 0 || !N[p].isdir) return 1;
        n = find(p, leaf);
        if (!mutok(loc)) return 1;
        if (n < 0) n = addnode(p, leaf, 0); else { N[n].size = N[n].dsize = 0; }
    }
    H[nh].node = n; H[nh].pos = 0; H[nh].loc = loc; H[nh].w = mode == SVI_M_NEW; *h = (void *)(uintptr_t)(nh + 1); nh++;
    if (nh >= 255) nh = 0;
    return 0;
}
static u32 svi_rd(void *h, void *p, u32 n)
{
    struct hnd *x = hof(h); struct node *f = &N[x->node];
    if (cutflag) return 0;
    if (x->pos >= f->size) return 0;
    if (n > f->size - x->pos) n = f->size - x->pos;
    memcpy(p, f->data + x->pos, n); x->pos += n;
    return n;
}
static void grow(struct node *f, u32 need) { if (need > f->cap) { f->cap = need + 4096; f->data = realloc(f->data, f->cap); } }
static u32 svi_wr(void *h, const void *p, u32 n)
{
    struct hnd *x = hof(h); struct node *f = &N[x->node]; u32 w = n;
    if (cutflag) return 0;
    if (cap_bytes && used_bytes() + n > cap_bytes) return 0;            /* the disk is full: a real error, not a power cut */
    if (mut_n == cut_at && torn) { w = n / 2; grow(f, x->pos + w); memcpy(f->data + x->pos, p, w); if (x->pos + w > f->size) f->size = x->pos + w; do_cut(); return 0; }
    if (!mutok(x->loc)) return 0;
    grow(f, x->pos + n);
    memcpy(f->data + x->pos, p, n);
    if (wr_n++ == flip_at) f->data[x->pos] ^= 0x10;
    x->pos += n; if (x->pos > f->size) f->size = x->pos;
    return 1;
}
static u32 svi_flush(void *h)
{
    struct node *f = &N[hof(h)->node];
    if (!mutok(hof(h)->loc)) return 0;
    f->dsize = f->size;
    return 1;
}
static u32 svi_fsize(void *h, u32 *out)
{
    if (cutflag || !h || !out) return 0;
    *out = N[hof(h)->node].size;
    return 1;
}
static void svi_close(void *h) { (void)h; }
static u32 svi_stat(u32 loc, const char *nm, const char *leaf)
{
    int n;
    if (cutflag) return SVI_T_ERR;
    n = resolve(loc, nm, leaf);
    return n < 0 ? SVI_T_NONE : N[n].isdir ? SVI_T_DIR : SVI_T_FILE;
}
static u32 svi_move(u32 l1, const char *n1, u32 l2, const char *n2)
{
    int s = resolve(l1, n1, 0), d = locnode(l2);
    if (cutflag || s < 0 || d < 0 || find(d, n2) >= 0) return 1;
    if (!mutok(l2)) return 1;
    if (l1 == SVI_L_SRC) srcmut = 1;
    N[s].parent = d; strncpy(N[s].name, n2, 47);
    return 0;
}
static u32 svi_del(u32 loc, const char *nm, const char *leaf)
{
    int n, i;
    if (cutflag) return 1;
    n = resolve(loc, nm, leaf);
    if (n < 0) return 0;
    if (lie_name[0] && ieq(N[n].name, lie_name)) return 0;
    for (i = 0; i < nn; i++) if (N[i].used && N[i].parent == n && i != n) return 1;     /* not empty */
    if (!mutok(loc)) return 1;
    dropnode(n);
    return 0;
}
static u32 svi_first(u32 loc, const char *nm, char *out)
{
    int p = nm ? resolve(loc, nm, 0) : locnode(loc), i, pick = -1;
    if (cutflag) return SVI_T_ERR;
    if (p < 0) return SVI_T_NONE;
    for (i = 0; i < nn; i++) if (N[i].used && N[i].parent == p && i != p) { pick = i; if (!rev) break; }
    if (pick < 0) return SVI_T_NONE;
    strcpy(out, N[pick].name);
    return N[pick].isdir ? SVI_T_DIR : SVI_T_FILE;
}
static u32 svi_nlive(void)
{
    int p = locnode(SVI_L_LIVE), i; u32 c = 0;
    if (cutflag) return 0xFFFFFFFFu;
    for (i = 0; i < nn; i++) if (N[i].used && N[i].parent == p && i != p && N[i].isdir && svs_hex12(N[i].name, (u32)strlen(N[i].name))) c++;
    return c;
}
static u32 svi_free(void)
{
    if (cutflag) return 0xFFFFFFFFu;
    if (!cap_bytes) return 0xFFFFFFFEu;
    return used_bytes() >= cap_bytes ? lie : cap_bytes - used_bytes() + lie;
}

/* ---------------------------------------------------------------- content and signatures */
static u32 seedof(const char *nm, const char *leaf, u32 gen) { u32 h = gen * 2654435761u; for (; *nm; nm++) h = h * 31u + (u32)lc((u8)*nm); for (; *leaf; leaf++) h = h * 31u + (u32)lc((u8)*leaf); return h | 1u; }
static void fillbuf(u8 *p, u32 n, u32 s) { u32 i; for (i = 0; i < n; i++) { s = s * 1664525u + 1013904223u; p[i] = (u8)(s >> 24); } }
static void putfile(int dir, const char *leaf, u32 n, u32 seed)
{
    int f = addnode(dir, leaf, 0);
    N[f].data = malloc(n ? n : 1); N[f].cap = n; N[f].size = N[f].dsize = n; fillbuf(N[f].data, n, seed);
}
/* one save folder with the files its record names, content from gen (1 = what a source holds, 2 = what LIVE held before) */
static void putsave(int parent, const struct svs_rec *r, u32 gen)
{
    char nm[13]; int d; u32 f;
    svi_nm(r, nm);
    d = addnode(parent, nm, 1);
    for (f = 0; f < 3; f++) if (svi_fsz(r, f)) putfile(d, svi_leaf(r, f), svi_fsz(r, f), seedof(nm, svi_leaf(r, f), gen));
}
static u64 fnv(u64 h, const u8 *p, u32 n) { u32 i; for (i = 0; i < n; i++) { h ^= p[i]; h *= 1099511628211ull; } return h; }
/* a folder's signature: its files (names and bytes), in any order; 0 = not there */
static u64 foldsig(int d)
{
    int i; u64 s = 1469598103934665603ull;
    if (d < 0) return 0;
    for (i = 0; i < nn; i++) if (N[i].used && N[i].parent == d && i != d) {
        u64 h = 1469598103934665603ull;
        char l[48]; u32 k;
        for (k = 0; N[i].name[k]; k++) l[k] = (char)lc((u8)N[i].name[k]);
        l[k] = 0;
        h = fnv(h, (const u8 *)l, k);
        if (N[i].isdir) h ^= 0xD1D1D1D1ull; else h = fnv(h, N[i].data, N[i].size);
        s += h * 0x9E3779B97F4A7C15ull;
    }
    return s | 1ull;
}
static u64 sig_of(u32 loc, const char *nm) { int n = resolve(loc, nm, 0); return n < 0 ? 0 : foldsig(n); }
/* a whole tree's signature (every name, size and byte below d) */
static u64 treesig(int d)
{
    int i; u64 s = 7;
    for (i = 0; i < nn; i++) if (N[i].used && N[i].parent == d && i != d) {
        char l[48]; u32 k; u64 h = 1469598103934665603ull;
        for (k = 0; N[i].name[k]; k++) l[k] = (char)lc((u8)N[i].name[k]);
        h = fnv(h, (const u8 *)l, k);
        h = N[i].isdir ? h * 31ull + treesig(i) : fnv(h, N[i].data, N[i].size);
        s += h * 0x9E3779B97F4A7C15ull;
    }
    return s;
}

/* ---------------------------------------------------------------- the scenario */
#define NSAVE 12
static struct svs_rec R[SVS_NREC];
static u32 nrec;
static u64 origsig[SVS_NREC], srcsig[SVS_NREC];   /* per record: what LIVE held (0 = nothing) and what the source holds */
static int sel_live[SVS_NREC];

static u64 nick_sig(u32 loc) { int n = resolve(loc, "NICKNAME.XBN", 0); return n < 0 ? 0 : fnv(1469598103934665603ull, N[n].data, N[n].size) | 1ull; }
static u64 nick_want(void) { return g_nick_src && !g_nick_live ? srcNick : origNick; }
static void mkrec(struct svs_rec *r, u32 i, u32 kind, u32 meta, u32 main_, u32 bin)
{
    char t[16];
    memset(r, 0, sizeof *r);
    sprintf(t, "%012x", 0xA0000000u + i * 0x11111u); memcpy(r->name, t, 12);
    r->kind = (u8)kind; r->szmeta = meta; r->szmain = main_; r->szbin = bin; r->flags = SVF_META | SVF_MAIN | SVF_DONE; r->drv = 'F';
    if (bin) r->flags |= SVF_BIN;
}
/* the disk: the source holds nsrc saves (profile with a campaign file, game type, profile without; sizes cross the 4096 byte chunk), LIVE holds those of
 * records where have[i], gen 2, and nother saves of its own */
static void build(u32 nsrc, const int *have, u32 nother)
{
    u32 i;
    disk_reset(); nrec = nsrc;
    for (i = 0; i < nsrc; i++) {
        u32 k = i % 3u;
        if (k == 0) mkrec(&R[i], i, SVS_K_PROFILE, 80u + i, 512, 9000u + 977u * i);
        else if (k == 1) mkrec(&R[i], i, SVS_K_GAMETYPE, 64, 512, 0);
        else mkrec(&R[i], i, SVS_K_PROFILE, 100, 512, 0);
        putsave(1, &R[i], 1);
        if (have && have[i]) putsave(3, &R[i], 2);
    }
    if (g_nick_src) putfile(1, "NICKNAME.XBN", 300, 77);
    if (g_nick_live) putfile(3, "NICKNAME.XBN", 200, 99);
    for (i = 0; i < nother; i++) { struct svs_rec o; mkrec(&o, 5000u + i, SVS_K_PROFILE, 70, 512, 3000u); putsave(3, &o, 2); }
    origNick = nick_sig(SVI_L_LIVE); srcNick = nick_sig(SVI_L_SRC);
    for (i = 0; i < nsrc; i++) { char nm[13]; svi_nm(&R[i], nm); srcsig[i] = sig_of(SVI_L_SRC, nm); origsig[i] = sig_of(SVI_L_LIVE, nm); }
}

static u8 bufa[8192], bufb[8192], mbuf[SVI_MARK_MAX];
static struct svi_ctx C;
static u32 chunk = 4096;

static void ctx_init(u32 first, u32 n)
{
    memset(&C, 0, sizeof C);
    C.rec = R; C.nsel = svi_pick(R, first, n, C.sel, SVI_MAXSEL);
    C.a = bufa; C.b = bufb; C.chunk = chunk;
}
/* run the import to its end or to the cut */
static void run_import(void)
{
    u32 g = 0;
    svi_begin(&C);
    while (!cutflag && C.state != SVI_S_DONE && C.state != SVI_S_FAIL && g++ < 200000u) svi_step(&C);
    if (g >= 200000u) fail("the import never ended (state %u)", C.state);
}
static u32 run_boot(void) { return svi_boot(mbuf); }

/* the folder of record i in a loc: its signature */
static u64 live_sig(u32 i) { char nm[13]; svi_nm(&R[i], nm); return sig_of(SVI_L_LIVE, nm); }
static u64 old_sig(u32 i) { char nm[13]; svi_nm(&R[i], nm); return sig_of(SVI_L_OLD, nm); }
static u64 in_sig(u32 i) { char nm[13]; svi_nm(&R[i], nm); return sig_of(SVI_L_IN, nm); }

/* the marker on the disk is complete */
static int committed(void)
{
    int n = resolve(SVI_L_IN, 0, SVI_MARK_LEAF);
    return n >= 0 && !N[n].isdir && svi_mark_ok(N[n].data, N[n].size) != 0;
}
/* a state the power may have left: no save is a mix, and none is lost. i over the selected records. */
static void check_between(const char *when, u64 livetree_before_nonsel)
{
    u32 j; u64 ns = nick_sig(SVI_L_LIVE);
    CHECK(ns == origNick || ns == nick_want(), "%s: NICKNAME.XBN is neither the old nor the new one", when);
    (void)livetree_before_nonsel;
    for (j = 0; j < C.nsel; j++) {
        u32 i = C.sel[j]; u64 l = live_sig(i), o = old_sig(i), n = in_sig(i);
        int ok = l == srcsig[i] || l == origsig[i] || (l == 0 && origsig[i] != 0 && o == origsig[i]);
        CHECK(ok, "%s: save %u is neither the old nor the new one (live %llx old %llx new %llx)", when, i, l, origsig[i], srcsig[i]);
        if (origsig[i] && committed()) CHECK(l == origsig[i] || o == origsig[i], "%s: the old save %u is gone before commit finished (live %llx old-folder %llx want %llx)", when, i, l, o, origsig[i]);
        if (l == 0 && origsig[i] == 0) CHECK(n == srcsig[i] || !committed(), "%s: new save %u neither live nor staged", when, i);
        if (l == 0 && origsig[i]) CHECK(n == srcsig[i], "%s: save %u was moved out but the new one is not staged (%llx)", when, i, n);
        if (n) CHECK(n == srcsig[i] || !committed(), "%s: a committed staged save %u is damaged", when, i);
    }
}
static void check_sources(const char *when) { CHECK(!srcmut, "%s: the source was written", when); }

/* after the swap: every selected save is the new one, old is purged, nothing is staged, no marker */
static void check_final(const char *when)
{
    u32 j;
    CHECK(nick_sig(SVI_L_LIVE) == nick_want(), "%s: NICKNAME.XBN is %llx, want %llx", when, nick_sig(SVI_L_LIVE), nick_want());
    for (j = 0; j < C.nsel; j++) {
        u32 i = C.sel[j];
        CHECK(live_sig(i) == srcsig[i], "%s: save %u is not the new one (%llx want %llx)", when, i, live_sig(i), srcsig[i]);
        CHECK(old_sig(i) == 0, "%s: old folder of save %u still holds %llx", when, i, old_sig(i));
    }
    CHECK(resolve(SVI_L_IN, 0, 0) < 0, "%s: the staging folder is still there", when);
    CHECK(resolve(SVI_L_OLD, 0, 0) < 0, "%s: the old folder is still there", when);
}

/* other saves of LIVE never change: their tree signature before and after */
static u64 others_sig(void)
{
    int p = locnode(SVI_L_LIVE), i; u64 s = 5;
    for (i = 0; i < nn; i++) if (N[i].used && N[i].parent == p && i != p) {
        u32 j; int mine = ieq(N[i].name, "NICKNAME.XBN");
        for (j = 0; j < C.nsel; j++) if (ieq(N[i].name, R[C.sel[j]].name) ) mine = 1;
        if (!mine) s += treesig(i) * 31ull + 1;
    }
    return s;
}

/* ---------------------------------------------------------------- the runs */
/* an import to the end with no cut: how many calls change the disk. Returns the final state. */
static u32 clean_run(u32 first, u32 n, const int *have, u32 nother, u32 *muts)
{
    build(first + n, have, nother);
    ctx_init(first, n);
    run_import();
    *muts = (u32)mut_n;
    return C.state;
}

static void scenario_cuts(const char *name, u32 nsrc, const int *have, u32 nother)
{
    struct node *P = malloc(sizeof N);
    u32 M, Mb, k, kb; int np, v;
    u64 oth;
    if (clean_run(0, nsrc, have, nother, &M) != SVI_S_DONE) { fail("%s: the clean import ended in state %u err %u", name, C.state, C.err); return; }
    CHECK(!livemut, "%s: the import wrote into the live folder before the swap", name);
    CHECK(!srcmut, "%s: the import wrote to the source", name);
    CHECK(committed(), "%s: no complete marker after DONE", name);
    snap_take(P, &np); lose = 1; do_cut(); cutflag = 0; lose = 0;       /* the power goes right after DONE: everything not flushed is lost */
    CHECK(committed(), "%s: DONE was reported with the marker not on disk", name);
    for (k = 0; k < C.nsel; k++) { char nm[13]; int f; u32 q; svi_nm(&R[C.sel[k]], nm); for (q = 0; q < 3; q++) if (svi_fsz(&R[C.sel[k]], q)) { f = resolve(SVI_L_IN, nm, svi_leaf(&R[C.sel[k]], q)); CHECK(f >= 0 && N[f].dsize == svi_fsz(&R[C.sel[k]], q), "%s: DONE with a staged file not on disk", name); } }
    snap_put(P, np); snap_free(P, np);
    CHECK(run_boot() == SVI_B_DONE, "%s: the swap did not finish", name);
    check_final(name); check_sources(name);
    CHECK(run_boot() == SVI_B_NONE, "%s: a second start did something", name);
    for (v = 0; v < 4; v++) {                               /* variants: torn write, unflushed data lost */
        for (k = 0; k <= M; k++) {
            build(nsrc, have, nother); ctx_init(0, nsrc); oth = others_sig();
            torn = v & 1; lose = v >> 1; cut_at = (int)k; livemut = 0;
            run_import();
            cutruns++;
            CHECK(!livemut, "%s cut %u: live folder written by the import", name, k);
            cutflag = 0; cut_at = -1; torn = 0; lose = 0;       /* the console starts again */
            check_between(name, oth);
            { u32 j; for (j = 0; j < C.nsel; j++) CHECK(live_sig(C.sel[j]) == origsig[C.sel[j]], "%s cut %u: the import changed live save %u", name, k, C.sel[j]); }
            CHECK(others_sig() == oth, "%s cut %u: another save changed", name, k);
            {   int pre = committed();
                snap_take(P, &np);
                /* the swap with a cut before each of its calls: first count them */
                mut_n = 0; run_boot(); Mb = (u32)mut_n; snap_put(P, np);
                for (kb = 0; kb <= Mb; kb++) {
                    mut_n = 0; cut_at = (int)kb; cutflag = 0;
                    run_boot();
                    cutruns++;
                    cutflag = 0; cut_at = -1;
                    check_between(name, oth);
                    CHECK(others_sig() == oth, "%s cut %u/%u: another save changed", name, k, kb);
                    CHECK(run_boot() != SVI_B_STUCK, "%s cut %u/%u: the next start is stuck", name, k, kb);
                    if (pre) check_final(name);
                    else {
                        u32 j;
                        for (j = 0; j < C.nsel; j++) CHECK(live_sig(C.sel[j]) == origsig[C.sel[j]], "%s cut %u/%u: an import that never committed changed save %u", name, k, kb, C.sel[j]);
                        CHECK(resolve(SVI_L_IN, 0, 0) < 0, "%s cut %u/%u: stale staging after the start", name, k, kb);
                        CHECK(nick_sig(SVI_L_LIVE) == origNick, "%s cut %u/%u: NICKNAME.XBN changed without a commit", name, k, kb);
                    }
                    CHECK(run_boot() == SVI_B_NONE, "%s cut %u/%u: not idempotent", name, k, kb);
                    CHECK(others_sig() == oth, "%s cut %u/%u: another save changed at the end", name, k, kb);
                    snap_put(P, np);
                }
                snap_free(P, np);
            }
        }
    }
    free(P);
}

/* a refused or failed import: live as it was (always), staging gone, the source untouched; same = the whole disk is unchanged */
static void expect_fail(const char *what, u32 err, int same, u64 before_all)
{
    u32 j; (void)j;
    CHECK(C.state == SVI_S_FAIL, "%s: state %u, want FAIL", what, C.state);
    CHECK(C.err == err, "%s: error %u, want %u", what, C.err, err);
    CHECK(!livemut, "%s: the live folder was written", what);
    CHECK(!srcmut, "%s: the source was written", what);
    CHECK(resolve(SVI_L_IN, 0, SVI_MARK_LEAF) < 0, "%s: a marker is there", what);
    CHECK(resolve(SVI_L_IN, 0, 0) < 0, "%s: staging left behind", what);
    if (same) CHECK(treesig(0) == before_all, "%s: the disk changed", what);
    CHECK(run_boot() == SVI_B_NONE, "%s: the next start found work", what);
}

static void picks(void)
{
    struct svs_rec r[6]; u8 sel[8]; u32 n;
    memset(r, 0, sizeof r);
    mkrec(&r[0], 0, SVS_K_PROFILE, 80, 512, 100);
    mkrec(&r[1], 1, SVS_K_GAMETYPE, 80, 512, 0);
    mkrec(&r[2], 2, SVS_K_PROFILE, 80, 512, 0); r[2].flags |= SVF_DUP;
    mkrec(&r[3], 3, SVS_K_PROFILE, 80, 512, 0); r[3].flags &= (u8)~SVF_META;      /* damaged */
    mkrec(&r[4], 4, SVS_K_PROFILE, 80, 511, 0); r[4].flags &= (u8)~SVF_MAIN;      /* damaged */
    mkrec(&r[5], 5, SVS_K_NONE, 80, 512, 0);
    n = svi_pick(r, 0, 6, sel, 8);
    CHECK(n == 2 && sel[0] == 0 && sel[1] == 1, "pick: %u saves (%u %u), want 0 and 1", n, sel[0], sel[1]);
    n = svi_pick(r, 1, 5, sel, 8);
    CHECK(n == 1 && sel[0] == 1, "pick from 1: %u", n);
    n = svi_pick(r, 0, 6, sel, 1);
    CHECK(n == 1, "pick cap: %u", n);
}

static void marker_rules(void)
{
    u8 m[SVI_MARK_MAX]; u32 n, i;
    build(3, 0, 0); ctx_init(0, 3);
    n = svi_mark_build(&C, m);
    CHECK(n == 16u + 36u, "marker size %u", n);
    CHECK(svi_mark_ok(m, n) == 3, "a good marker is refused");
    for (i = 0; i < n; i++) { u8 s = m[i]; m[i] ^= 1; CHECK(svi_mark_ok(m, n) == 0, "a marker with byte %u changed is accepted", i); m[i] = s; }
    for (i = 0; i < n; i++) CHECK(svi_mark_ok(m, i) == 0, "a marker cut to %u bytes is accepted", i);
    CHECK(svi_mark_ok(m, n + 1u) == 0, "a marker with a trailing byte is accepted");
    {   u8 z[16]; memset(z, 0, sizeof z); CHECK(svi_mark_ok(z, 16) == 0, "zeros are a marker"); }
}

static void failures(void)
{
    int have[NSAVE] = { 1, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0 };
    u32 M, k, i, nw, total; u64 all;
    /* flip one bit of every write in turn: the read-back must catch it, whatever it hit (a data chunk, a small file, the marker) */
    clean_run(0, 5, have, 2, &M);
    nw = (u32)wr_n;
    for (k = 0; k < nw; k++) {
        build(5, have, 2); ctx_init(0, 5); flip_at = (int)k; wr_n = 0; livemut = 0;
        run_import();
        expect_fail("bit flip", SVI_E_VERIFY, 0, 0);
        for (i = 0; i < C.nsel; i++) CHECK(live_sig(C.sel[i]) == origsig[C.sel[i]], "bit flip %u: live save %u changed", k, C.sel[i]);
        cutruns++;
    }
    CHECK(nw > 10, "only %u writes seen", nw);
    /* the source changes between the copy and the read-back */
    build(5, have, 2); ctx_init(0, 5);
    svi_begin(&C);
    for (k = 0; k < 100000u && C.state != SVI_S_DONE && C.state != SVI_S_FAIL; k++) {
        if (C.state == SVI_S_VERIFY && !C.hs && !C.hd && !C.vpass && C.ent == 0 && C.file == 0) { char nm[13]; int f; svi_nm(&R[0], nm); f = resolve(SVI_L_SRC, nm, svi_leaf(&R[0], 1)); N[f].data[5] ^= 0x40; }
        svi_step(&C);
    }
    expect_fail("source changed", SVI_E_VERIFY, 0, 0);
    /* a source file that is gone */
    build(5, have, 2); ctx_init(0, 5); { char nm[13]; svi_nm(&R[3], nm); dropnode(resolve(SVI_L_SRC, nm, svi_leaf(&R[3], 2))); }
    run_import(); expect_fail("source file gone", SVI_E_READ, 0, 0);
    /* a source file shorter than the scanner saw */
    build(5, have, 2); ctx_init(0, 5); { char nm[13]; int f; svi_nm(&R[3], nm); f = resolve(SVI_L_SRC, nm, svi_leaf(&R[3], 2)); N[f].size -= 7; }
    run_import(); expect_fail("source short", SVI_E_READ, 0, 0);
    /* the disk is too full for the files plus the spare: nothing at all changes, not even old */
    build(5, have, 2); ctx_init(0, 5);
    addnode(2, "old", 1); { struct svs_rec x; mkrec(&x, 99, SVS_K_PROFILE, 60, 512, 1000); putsave(find(2, "old"), &x, 2); }
    all = treesig(0); cap_bytes = used_bytes() + 50000u;      /* the spare alone is 100000 */
    livemut = 0; run_import(); expect_fail("no space", SVI_E_SPACE, 1, all);
    /* the edge: free = files + spare is enough, one byte less is not */
    build(5, have, 2); ctx_init(0, 5); run_import(); CHECK(C.state == SVI_S_DONE, "setup"); total = C.total;
    build(5, have, 2); ctx_init(0, 5); cap_bytes = used_bytes() + total + SVI_SPARE;
    run_import(); CHECK(C.state == SVI_S_DONE, "free = need: state %u err %u", C.state, C.err);
    build(5, have, 2); ctx_init(0, 5); cap_bytes = used_bytes() + total + SVI_SPARE - 1u; all = treesig(0);
    run_import(); expect_fail("free = need - 1", SVI_E_SPACE, 1, all);
    /* the disk fills up after the check: the copy fails, staging is removed, live is untouched */
    build(5, have, 2); ctx_init(0, 5);
    cap_bytes = used_bytes() + 20000u; lie = 1000000u; livemut = 0;
    run_import(); expect_fail("disk fills", SVI_E_WRITE, 0, 0);
    for (i = 0; i < C.nsel; i++) CHECK(live_sig(C.sel[i]) == origsig[C.sel[i]], "disk fills: live save %u changed", C.sel[i]);
    /* a marker from an import that is waiting: no second import over it, nothing changes */
    build(5, have, 2); ctx_init(0, 5); run_import(); CHECK(C.state == SVI_S_DONE, "setup");
    all = treesig(0); ctx_init(0, 5); livemut = 0; run_import();
    CHECK(C.state == SVI_S_FAIL && C.err == SVI_E_BUSY, "busy: state %u err %u", C.state, C.err);
    CHECK(treesig(0) == all, "busy: the disk changed");
    CHECK(committed(), "busy: the waiting marker was damaged");
    CHECK(run_boot() == SVI_B_DONE, "busy: the waiting import did not swap"); check_final("busy");
    /* nothing selected */
    build(5, have, 2); ctx_init(0, 0); all = treesig(0); run_import(); CHECK(C.state == SVI_S_FAIL && C.err == SVI_E_PLAN && treesig(0) == all, "empty plan");
    /* buffers under 2 KB */
    build(5, have, 2); ctx_init(0, 5); C.chunk = 1024; all = treesig(0); run_import(); CHECK(C.state == SVI_S_FAIL && C.err == SVI_E_MEM && treesig(0) == all, "small buffer");
    /* the 99 limit: live has 97 saves of its own, 5 new ones come: 102, refused; 2 replacing + 3 new... */
    { int none[NSAVE] = { 0 };
      build(5, none, 98); ctx_init(0, 5); all = treesig(0); run_import(); expect_fail("99 limit", SVI_E_MANY, 1, all);
      build(5, none, 94); ctx_init(0, 5); run_import(); CHECK(C.state == SVI_S_DONE, "99 exactly: state %u err %u", C.state, C.err);
      CHECK(run_boot() == SVI_B_DONE && svi_nlive() == 99, "99 exactly: %u saves", svi_nlive());
      build(5, none, 95); ctx_init(0, 5); all = treesig(0); run_import(); expect_fail("100", SVI_E_MANY, 1, all);
      { int all5[NSAVE] = { 1, 1, 1, 1, 1 };            /* five replace five: the count does not grow */
        build(5, all5, 94); ctx_init(0, 5); run_import(); CHECK(C.state == SVI_S_DONE, "replace at 99: state %u err %u", C.state, C.err); }
      build(5, none, 0); ctx_init(0, 5); C.nsel = 100; all = treesig(0); run_import(); CHECK(C.state == SVI_S_FAIL && C.err == SVI_E_MANY && treesig(0) == all, "100 selected"); }
}

/* two imports in a row (including re-importing the same profile): old is purged after each swap */
static void twice(void)
{
    int have[NSAVE] = { 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0 };
    u64 s0a; u32 i;
    build(6, have, 1);
    ctx_init(0, 3); run_import(); CHECK(C.state == SVI_S_DONE, "first import"); CHECK(run_boot() == SVI_B_DONE, "first swap");
    CHECK(old_sig(0) == 0 && old_sig(1) == 0 && old_sig(2) == 0, "first swap: old was not purged");
    CHECK(resolve(SVI_L_OLD, 0, 0) < 0, "first swap: old folder still there");
    /* the source of 3..5 and a second selection that overlaps the first (2 again) */
    s0a = live_sig(0);
    ctx_init(2, 4); run_import(); CHECK(C.state == SVI_S_DONE, "second import: %u %u", C.state, C.err); CHECK(run_boot() == SVI_B_DONE, "second swap");
    CHECK(old_sig(0) == 0 && old_sig(1) == 0 && old_sig(2) == 0, "second swap: old was not purged");
    CHECK(resolve(SVI_L_OLD, 0, 0) < 0, "second swap: old folder still there");
    for (i = 2; i < 6; i++) CHECK(live_sig(i) == srcsig[i], "second import: save %u", i);
    CHECK(live_sig(0) == s0a, "a save of the first import changed in the second");
    /* re-importing the exact same profile a second time succeeds cleanly */
    ctx_init(0, 1); run_import(); CHECK(C.state == SVI_S_DONE, "re-import same profile: %u %u", C.state, C.err);
    CHECK(run_boot() == SVI_B_DONE, "re-import same profile swap");
    CHECK(live_sig(0) == srcsig[0] && old_sig(0) == 0 && resolve(SVI_L_OLD, 0, 0) < 0, "re-import same profile final state");
}

/* an import that never committed, leftovers in IN and OLD */
static void stale(void)
{
    int have[NSAVE] = { 1, 0, 0, 0 };
    u32 i;
    build(4, have, 1); ctx_init(0, 4);
    { int in = addnode(2, "in", 1); int d = addnode(in, "0000deadbeef", 1); putfile(d, "blam.sav", 512, 7); putfile(in, "junk.bin", 100, 9); }
    CHECK(run_boot() == SVI_B_DISCARD, "stale in: not discarded"); CHECK(resolve(SVI_L_IN, 0, 0) < 0, "stale in: still there");
    { int in = addnode(2, "in", 1); int d = addnode(in, "0000deadbeef", 1); putfile(d, "blam.sav", 512, 7); }
    run_import(); CHECK(C.state == SVI_S_DONE, "import over a stale in: %u %u", C.state, C.err);
    CHECK(run_boot() == SVI_B_DONE, "swap"); check_final("stale");
    CHECK(sig_of(SVI_L_OLD, "0000deadbeef") == 0, "a stale save reached old");
    CHECK(sig_of(SVI_L_LIVE, "0000deadbeef") == 0, "a stale save reached live");
    /* an old that holds an earlier import's saves is emptied by the next one */
    build(4, have, 1); { int old = addnode(2, "old", 1); int d = addnode(old, "0000cafecafe", 1); putfile(d, "blam.sav", 512, 3); }
    ctx_init(0, 4); run_import(); CHECK(C.state == SVI_S_DONE, "import with an old: %u", C.state);
    CHECK(sig_of(SVI_L_OLD, "0000cafecafe") == 0, "an older backup was not emptied");
    for (i = 0; i < 4; i++) CHECK(live_sig(i) == origsig[i], "live changed before the swap");
    /* a stale old left behind with no marker is purged on boot */
    build(4, have, 1); { int old = addnode(2, "old", 1); int d = addnode(old, "0000cafecafe", 1); putfile(d, "blam.sav", 512, 3); }
    CHECK(run_boot() == SVI_B_NONE, "stale old boot: not NONE");
    CHECK(resolve(SVI_L_OLD, 0, 0) < 0, "stale old boot: not purged");
}

/* a swap that cannot move: marker kept, live untouched, then it works once the way is clear */
static void stuck(void)
{
    int have[NSAVE] = { 1, 1, 0, 0 };
    char nm[13]; u32 r;
    build(3, have, 0); ctx_init(0, 3); run_import(); CHECK(C.state == SVI_S_DONE, "setup %u", C.state);
    svi_nm(&R[1], nm);
    { int old = find(2, "old"); int d = addnode(old, nm, 1); putfile(d, "blam.sav", 512, 5); }       /* something in the way */
    r = run_boot();
    CHECK(r == SVI_B_STUCK, "a blocked move: %u", r);
    CHECK(committed(), "the marker must stay");
    CHECK(live_sig(0) == srcsig[0], "the save before the blocked one was not swapped");
    CHECK(live_sig(1) == origsig[1], "the blocked save was replaced");
    dropnode(resolve(SVI_L_OLD, nm, "blam.sav")); dropnode(resolve(SVI_L_OLD, nm, 0));
    CHECK(run_boot() == SVI_B_DONE, "the swap after the way was cleared"); check_final("stuck");
}

/* an entry in IN that a delete says is gone but stays: the start must not hang */
static void stubborn(void)
{
    int have[NSAVE] = { 1, 0, 0, 0 };
    int in; u32 r;
    build(2, have, 1); ctx_init(0, 2);
    in = addnode(2, "in", 1); putfile(in, "stubborn.bin", 50, 3); putfile(in, "other.bin", 50, 4);
    snprintf(lie_name, sizeof lie_name, "stubborn.bin");
    r = run_boot();
    CHECK(r == SVI_B_STUCK, "a stubborn entry: the start returned %u, want STUCK", r);
    CHECK(live_sig(0) == origsig[0], "a stubborn entry: live changed");
    lie_name[0] = 0;
    CHECK(run_boot() == SVI_B_DISCARD, "the next start after the entry could be removed");
}

int main(int argc, char **argv)
{
    int have1[NSAVE] = { 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0 };
    int have2[NSAVE] = { 0 };
    int pass;
    (void)argc; (void)argv;
    for (pass = 0; pass < 2; pass++) {
        rev = pass;
        picks(); marker_rules();
        scenario_cuts("replace one, add two, keep one", 3, have1, 1);
        scenario_cuts("one new save", 1, have2, 0);
        g_nick_src = 1; g_nick_live = 0; scenario_cuts("with NICKNAME.XBN, none here", 3, have1, 1);
        g_nick_src = 1; g_nick_live = 1; scenario_cuts("with NICKNAME.XBN, one here", 2, have1, 1);
        g_nick_src = 0; g_nick_live = 1; scenario_cuts("only here a NICKNAME.XBN", 2, have1, 1);
        g_nick_src = g_nick_live = 0;
        scenario_cuts("four saves, three replaced", 4, (const int[NSAVE]){ 1, 1, 0, 1 }, 2);
        failures(); twice(); stale(); stuck(); stubborn();
    }
    printf("%s checks=%d cutruns=%d fails=%d\n", fails ? "FAIL" : "OK", checks, cutruns, fails);
    return fails ? 1 : 0;
}
`

func buildSvImpDriver(t *testing.T) string {
	t.Helper()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "drv.c")
	if err := os.WriteFile(c, []byte(svImpDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-O1", "-Wno-unused-function", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		out, err := cmd.CombinedOutput()
		if err == nil {
			return exe
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	t.Fatalf("no host C compiler built src/sv_imp.h with the test driver (set H7_HOST_CC to one that has the C library headers):\n%s", tried.String())
	return ""
}

func TestSaveImportEveryCutPoint(t *testing.T) {
	exe := buildSvImpDriver(t)
	out, err := exec.Command(exe).CombinedOutput()
	s := strings.TrimSpace(string(out))
	if err != nil {
		t.Fatalf("the import driver failed: %v\n%s", err, s)
	}
	last := s[strings.LastIndex(s, "\n")+1:]
	var checks, cuts, fails int
	if _, e := fmt.Sscanf(last, "OK checks=%d cutruns=%d fails=%d", &checks, &cuts, &fails); e != nil || fails != 0 {
		t.Fatalf("the import driver said: %s", s)
	}
	// the loops really ran: every cut point of the import and of the swap, for four variants, in two directory orders
	if cuts < 3000 || checks < 20000 {
		t.Errorf("only %d cut runs and %d checks: the cut loops did not run", cuts, checks)
	}
	t.Logf("%d checks, %d power cuts", checks, cuts)
}

// Regression test for OXOS dispatch.cpp:817 (STATUS_NOT_SAME_DEVICE on cross-parent directory renames):
// compiles and runs the real src/sv_imp.c primitives + sv_imp.h over an in-memory FATX-like store that
// rejects ANY cross-parent directory rename with 0xC00000D4, proving full import + replace + swap + cleanup
// perform only same-parent atomic renames inside saves\UDATA.
const sviSameParentDriver = `
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;

struct fake_fxe { u32 attr; uint64_t mtime; u32 size; u32 nlen; char name[48]; };
#define FXE_ATTR(e)  (((const struct fake_fxe *)(e))->attr)
#define FXE_TIME(e)  (((const struct fake_fxe *)(e))->mtime)
#define FXE_SIZE(e)  (((const struct fake_fxe *)(e))->size)
#define FXE_NLEN(e)  (((const struct fake_fxe *)(e))->nlen)
#define FXE_NAME(e)  (((const struct fake_fxe *)(e))->name)

static char fx_dm_dir[128] = "\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\TDATA";
static u32 fx_last;
static u32 str_cat(char *dst, u32 k, const char *s) { while (*s) dst[k++] = *s++; dst[k] = 0; return k; }
static u32 sv_add(char *dst, u32 cap, u32 k, const char *s) {
    while (*s) { if (k + 1u >= cap) return 0u; dst[k++] = *s++; }
    dst[k] = 0; return k;
}
static u32 fx_crc(const u8 *p, u32 n) {
    u32 c = 0xFFFFFFFFu, i, k;
    for (i = 0; i < n; i++) { c ^= p[i]; for (k = 0; k < 8u; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); }
    return ~c;
}

#define MAX_NODES 64
struct node { int used, isdir; char path[192]; u8 data[2048]; u32 len; };
static struct node N[MAX_NODES];
static int cross_parent_renames;

static int find_node(const char *p) {
    for (int i = 0; i < MAX_NODES; i++) if (N[i].used && !strcmp(N[i].path, p)) return i;
    return -1;
}
static int add_node(const char *p, int isdir, const void *data, u32 len) {
    int idx = find_node(p);
    if (idx < 0) { for (int i = 0; i < MAX_NODES; i++) if (!N[i].used) { idx = i; break; } }
    if (idx < 0) return -1;
    N[idx].used = 1; N[idx].isdir = isdir;
    strncpy(N[idx].path, p, sizeof(N[idx].path) - 1); N[idx].path[sizeof(N[idx].path) - 1] = 0;
    N[idx].len = len;
    if (data && len) memcpy(N[idx].data, data, len);
    return idx;
}

struct fhandle { int idx; u32 pos; };
static s32 fx_open(const char *p, u32 pn, void **h, u32 acc, u32 disp, u32 opt, u32 attr) {
    char path[192]; (void)acc; (void)opt; (void)attr;
    if (pn >= sizeof path) return (s32)0xC0000033u;
    memcpy(path, p, pn); path[pn] = 0;
    int idx = find_node(path);
    if (disp == 3 /* FILE_OPEN_IF, dir */) {
        if (idx < 0) idx = add_node(path, 1, 0, 0);
        if (idx < 0 || !N[idx].isdir) { fx_last = 0xC0000034u; return (s32)0xC0000034u; }
    } else if (disp == 5 /* FILE_OVERWRITE_IF, file */) {
        idx = add_node(path, 0, 0, 0);
        if (idx < 0) { fx_last = 0xC0000034u; return (s32)0xC0000034u; }
    } else {
        if (idx < 0) { fx_last = 0xC0000034u; return (s32)0xC0000034u; }
        if (acc == 0x00100080u && N[idx].isdir) { fx_last = 0xC00000BAu; return (s32)0xC00000BAu; }
    }
    struct fhandle *fh = (struct fhandle *)calloc(1, sizeof *fh);
    fh->idx = idx; fh->pos = 0;
    *h = fh; fx_last = 0;
    return 0;
}
static u32 fx_rd(void *h, void *buf, u32 n) {
    struct fhandle *fh = (struct fhandle *)h;
    struct node *nd = &N[fh->idx];
    if (fh->pos >= nd->len) return 0u;
    u32 got = nd->len - fh->pos; if (got > n) got = n;
    memcpy(buf, nd->data + fh->pos, got);
    fh->pos += got;
    return got;
}
static u32 fx_io(void *h, u32 wr, void *buf, u32 n, u32 off) {
    struct fhandle *fh = (struct fhandle *)h; (void)wr; (void)off;
    struct node *nd = &N[fh->idx];
    if (fh->pos + n > sizeof(nd->data)) return 0u;
    memcpy(nd->data + fh->pos, buf, n);
    fh->pos += n;
    if (fh->pos > nd->len) nd->len = fh->pos;
    return 1u;
}
static u32 fx_flush(void *h) { (void)h; return 1u; }
static u32 fx_fsize(void *h, u32 *out) { struct fhandle *fh = (struct fhandle *)h; if (!fh || !out) return 0u; *out = N[fh->idx].len; return 1u; }
static void fx_close(void *h) { free(h); }
static s32 fx_rename(void *h, const char *p, u32 n, u32 replace) {
    struct fhandle *fh = (struct fhandle *)h; (void)replace;
    struct node *nd = &N[fh->idx];
    char dst[192];
    if (n >= sizeof dst) return -1;
    memcpy(dst, p, n); dst[n] = 0;
    /* OXOS dispatch.cpp:817: reject cross-parent directory rename with STATUS_NOT_SAME_DEVICE */
    const char *s1 = strrchr(nd->path, '\\'), *s2 = strrchr(dst, '\\');
    size_t p1 = s1 ? (size_t)(s1 - nd->path) : 0, p2 = s2 ? (size_t)(s2 - dst) : 0;
    if (nd->isdir && (p1 != p2 || memcmp(nd->path, dst, p1) != 0)) {
        cross_parent_renames++;
        return (s32)0xC00000D4u;
    }
    if (find_node(dst) >= 0) return (s32)0xC0000035u;
    char oldp[192]; strcpy(oldp, nd->path);
    size_t oldlen = strlen(oldp);
    strcpy(nd->path, dst);
    if (nd->isdir) {
        for (int i = 0; i < MAX_NODES; i++) {
            if (N[i].used && i != fh->idx && !strncmp(N[i].path, oldp, oldlen) && N[i].path[oldlen] == '\\') {
                char tmp[192];
                snprintf(tmp, sizeof tmp, "%s%s", dst, N[i].path + oldlen);
                strcpy(N[i].path, tmp);
            }
        }
    }
    return 0;
}
static u32 fx_rm(const char *p, u32 n, u32 isdir) {
    char path[192]; (void)isdir;
    if (n >= sizeof path) return 1u;
    memcpy(path, p, n); path[n] = 0;
    int idx = find_node(path);
    if (idx < 0) return 0u;
    N[idx].used = 0;
    return 0u;
}
static u32 fx_avail(void *h, unsigned long long *av) { (void)h; *av = 0x20000000ull; return 1u; }
static u32 fx_each(const char *p, u32 pn, u32 (*cb)(const u8 *, void *), void *ctx, u32 max) {
    char dir[192]; u32 cnt = 0;
    if (pn >= sizeof dir) return 0xFFFFFFFFu;
    memcpy(dir, p, pn); dir[pn] = 0;
    int didx = find_node(dir);
    if (didx < 0 || !N[didx].isdir) { fx_last = 0xC0000034u; return 0xFFFFFFFFu; }
    size_t dlen = strlen(dir);
    for (int i = 0; i < MAX_NODES && cnt < max; i++) {
        if (!N[i].used || strncmp(N[i].path, dir, dlen) != 0 || N[i].path[dlen] != '\\') continue;
        const char *child = N[i].path + dlen + 1;
        if (strchr(child, '\\')) continue;
        struct fake_fxe e; memset(&e, 0, sizeof e);
        e.attr = N[i].isdir ? 0x10u : 0x20u; e.size = N[i].len; e.nlen = (u32)strlen(child);
        memcpy(e.name, child, e.nlen);
        cnt++;
        if (cb((const u8 *)&e, ctx)) break;
    }
    fx_last = 0;
    return cnt;
}

#define SAVES_FOLDER
#define SVI_HOST_TEST
#include "sv_imp.c"

int main(void) {
    static u8 chunk_a[4096], chunk_b[4096], markbuf[SVI_MARK_MAX];
    static struct svs_rec recs[1];
    static struct svi_ctx ctx;
    u8 new_blam[512], old_blam[512];
    memset(new_blam, 0xAA, sizeof new_blam);
    memset(old_blam, 0x55, sizeof old_blam);
    const char *meta = "Name=dust0B\r\n";
    const char *nick = "PLAYER";

    /* Set up saves root + test starter HaloCEHD profile seeding on empty LIVE */
    svi_rn = (u32)(strstr(fx_dm_dir, "\\TDATA") - fx_dm_dir);
    add_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA", 1, 0, 0);
    svi_seed_profile(markbuf);
    if (svi_nlive() != 1u) { fprintf(stderr, "seed nlive=%u\n", svi_nlive()); return 11; }
    {
        int sm = find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\192CECEA36AE\\SaveMeta.xbx");
        int bs = find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\192CECEA36AE\\blam.sav");
        struct svs_rec sr;
        if (sm < 0 || bs < 0 || N[bs].len != 512u) { fprintf(stderr, "seed files sm=%d bs=%d len=%u\n", sm, bs, bs >= 0 ? N[bs].len : 0u); return 12; }
        memset(&sr, 0, sizeof sr);
        svs_entry(&sr, "SaveMeta.xbx", 12, N[sm].len, 0, 0);
        svs_entry(&sr, "blam.sav", 8, N[bs].len, 0, 0);
        svs_sized(&sr);
        svs_label(N[sm].data, N[sm].len, sr.label, SVS_LABEL);
        if (!svs_valid(&sr) || sr.kind != SVS_K_PROFILE || strcmp(sr.label, "HaloCEHD") != 0) {
            fprintf(stderr, "seed invalid kind=%u flags=%u label='%s'\n", sr.kind, sr.flags, sr.label);
            return 13;
        }
        if (N[bs].data[0x18] != 0xFFu || N[bs].data[0x19] != 0xFFu || N[bs].data[0x2A] != 3u) {
            fprintf(stderr, "seed blam defaults wrong\n");
            return 14;
        }
    }
    /* Reset LIVE to have 1 existing save (17801B271AC3) and verify svi_seed_profile is a no-op */
    memset(N, 0, sizeof N);
    add_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA", 1, 0, 0);
    add_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\17801B271AC3", 1, 0, 0);
    add_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\17801B271AC3\\blam.sav", 0, old_blam, 512);
    svi_seed_profile(markbuf);
    if (find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\192CECEA36AE") >= 0) {
        fprintf(stderr, "seed created HaloCEHD when LIVE already had a save!\n");
        return 15;
    }

    /* Source save on Partition 1 (E:) */
    svi_srcpart = 1u;
    add_node("\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004\\17801B271AC3\\SaveMeta.xbx", 0, meta, (u32)strlen(meta));
    add_node("\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004\\17801B271AC3\\blam.sav", 0, new_blam, 512);
    add_node("\\Device\\Harddisk0\\Partition1\\UDATA\\4D530004\\NICKNAME.XBN", 0, nick, (u32)strlen(nick));

    memset(recs, 0, sizeof recs);
    memcpy(recs[0].name, "17801B271AC3", 12);
    recs[0].kind = SVS_K_PROFILE; recs[0].flags = SVF_META | SVF_MAIN | SVF_DONE;
    recs[0].szmeta = (u32)strlen(meta); recs[0].szmain = 512;

    memset(&ctx, 0, sizeof ctx);
    ctx.rec = recs; ctx.sel[0] = 0; ctx.nsel = 1; ctx.a = chunk_a; ctx.b = chunk_b; ctx.chunk = 4096;
    svi_begin(&ctx);
    for (int g = 0; g < 200 && ctx.state != SVI_S_DONE && ctx.state != SVI_S_FAIL; g++) svi_step(&ctx);
    if (ctx.state != SVI_S_DONE) { fprintf(stderr, "import1 state=%u err=%u\n", ctx.state, ctx.err); return 1; }

    /* Relaunch swap: must succeed with SVI_B_DONE and 0 cross-parent directory renames */
    u32 bres = svi_boot(markbuf);
    if (bres != SVI_B_DONE) { fprintf(stderr, "boot1 bres=%u cross=%d\n", bres, cross_parent_renames); return 2; }
    if (cross_parent_renames != 0) { fprintf(stderr, "cross_parent_renames=%d\n", cross_parent_renames); return 3; }

    /* Verify LIVE has new_blam, _old_ is purged after SVI_B_DONE, NICKNAME.XBN moved, and svi_nlive == 1 */
    int live_i = find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\17801B271AC3\\blam.sav");
    int old_i  = find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\_old_17801B271AC3\\blam.sav");
    int old_d  = find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\_old_17801B271AC3");
    int nick_i = find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\NICKNAME.XBN");
    if (live_i < 0 || N[live_i].data[0] != 0xAA) { fprintf(stderr, "live missing/wrong\n"); return 4; }
    if (old_i >= 0 || old_d >= 0) { fprintf(stderr, "old not purged after boot1 (old_i=%d old_d=%d)\n", old_i, old_d); return 5; }
    if (nick_i < 0) { fprintf(stderr, "nickname missing\n"); return 6; }
    if (svi_nlive() != 1u) { fprintf(stderr, "nlive=%u\n", svi_nlive()); return 7; }

    /* Second boot with nothing pending must return SVI_B_NONE */
    if (svi_boot(markbuf) != SVI_B_NONE) { fprintf(stderr, "boot2 not NONE\n"); return 8; }

    /* Stale _old_ left from a previous interrupted run must be purged on boot with no marker */
    add_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\_old_17801B271AC3", 1, 0, 0);
    add_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\_old_17801B271AC3\\blam.sav", 0, old_blam, 512);
    if (svi_boot(markbuf) != SVI_B_NONE) { fprintf(stderr, "boot stale old not NONE\n"); return 16; }
    if (find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\_old_17801B271AC3") >= 0) {
        fprintf(stderr, "stale _old_ not purged on boot\n");
        return 17;
    }

    /* Re-importing the same profile a second time must succeed cleanly and purge _old_ again */
    memset(&ctx, 0, sizeof ctx);
    ctx.rec = recs; ctx.sel[0] = 0; ctx.nsel = 1; ctx.a = chunk_a; ctx.b = chunk_b; ctx.chunk = 4096;
    svi_begin(&ctx);
    for (int g = 0; g < 200 && ctx.state != SVI_S_DONE && ctx.state != SVI_S_FAIL; g++) svi_step(&ctx);
    if (ctx.state != SVI_S_DONE) { fprintf(stderr, "import2 state=%u err=%u\n", ctx.state, ctx.err); return 9; }
    if (svi_boot(markbuf) != SVI_B_DONE || cross_parent_renames != 0) { fprintf(stderr, "boot3 failed\n"); return 10; }
    if (find_node("\\Device\\Harddisk0\\Partition6\\Games\\Halo\\saves\\UDATA\\_old_17801B271AC3") >= 0) {
        fprintf(stderr, "old not purged after boot3\n");
        return 18;
    }
    puts("OK");
    return 0;
}
`

func TestSaveImportSameParentRename(t *testing.T) {
	t.Parallel()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "drv.c")
	if err := os.WriteFile(c, []byte(sviSameParentDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	var built bool
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-Wno-enum-compare", "-O1", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		if out, err := cmd.CombinedOutput(); err == nil {
			built = true
			break
		} else {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
		}
	}
	if !built {
		t.Fatalf("no host C compiler built src/sv_imp.c same-parent test:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil || strings.TrimSpace(string(out)) != "OK" {
		t.Fatalf("sv_imp.c same-parent rename test failed: %v\n%s", err, out)
	}
}
