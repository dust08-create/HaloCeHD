/* xq.c - #631 (parent #624 S6): the xl frame queue, pad injection, framebuffer grab, scene / map load. #included by xl.c (after xw.c, inside its general-regs-only region),
 * TELEM builds only: the release image has none of it (the attract patch is a run-time store from here, never in the image).
 *
 * Every input and every grab is a queue entry, so a script line and a live command are one thing. Op 14 (queue) puts up to 16 entries into a 64-slot table from the receive DPC
 * (a slot is written whole, then `used` is set last; the game thread clears it after it applied the entry: one producer, one consumer, no lock). The game thread
 * runs xq_tick once per Present (xl_tick): every entry whose frame <= telem_presents is applied, oldest sequence first, at most one heavy one (shot / scene / map) per Present.
 * Wire entry (op 14: u16 count, u16 0, then entries): {u32 frame, u32 id, u8 kind, u8 fl, u16 a, u32 b, u16 dlen, d[dlen]} (18 + dlen bytes, dlen <= 104).
 *   frame: the Present counter the entry applies at (status / qstat carry it); fl bit 0 = relative: frame = telem_presents now + frame. id: the client's own number, echoed in the
 *   results; an id already waiting in the queue is not queued twice (a resend the reply cache lost). Reply: {status, queued, presents, depth}; status 0x50 = table full, nothing queued.
 * Kinds:
 *   1 PAD     a = port (0..3), d = 18 B XINPUT_GAMEPAD (buttons u16, 8 analog u8, 4 thumbs s16), b = hold: low 16 = Presents, high 16 = min controller reads (default 1); the pad stays
 *             until both are met, 0 Presents = until the next PAD of the port. fl bit 1 = also set the port's fake-pad mask bit (no real pad); fl bit 2 = release the port now.
 *   2 SHOT    a = 0 half (640x360 at 720p), 1 quarter (320x180), 2 full; b = the client's tag. The grab (xq_grab) is kept in a buffer the PC fetches with op 16.
 *   3 SCENE   a = 'L' / 'S', d = name[33] (NUL ended, [A-Za-z0-9_-]{1,32}) + map[64] (levels\a10\a10, empty = none; loaded first when it is not the current map; attract off), b = difficulty (0..3, else unchanged)
 *   4 MAP     d = map[64], b = difficulty: Halo's map_name (a reload too), attract off, the result comes when the level ticks
 *   5 POKE    b = address, d = the bytes (same refusals as op 4: 1 read-only, 2 unreadable, 3 empty, 4 our own pages)
 *   6 ATTRACT a = 1 off (the 75000 ms compare of q_bink_video_update 0x174656 patched), 0 stock
 *   7 FLUSH   drops every other entry still waiting, ends the pad holds and stops waiting for a scene / map job; a load Halo was already asked for (telem_map_go / map_name) is NOT cancelled
 *   (SCENE needs dlen >= 97 and a = 'L' / 'S', MAP dlen >= 1 and a non-empty name; the rest of d is zeroed and the texts end in NUL. A SHOT waits while a scene / map job runs or precache is set; a due entry
 *   that waits holds every later one back, so the client's order is kept. A map request that has not taken effect after 20 s reports MAPTO; it is never asked twice (D-proc-152: a load requested while the attract video plays is lost, so the PC makes sure the main menu is up first: one pad press ends the video).)
 *   ATTRACT also patches the 73500 ms compare at 0x174635 (the title music, q_stop_title_music) beside the 75000 ms one at 0x174656; every scene / map job start switches both off.
 *   PAD fl bit 3 with bit 2: the release also clears the port's fake-pad mask bit. The mask otherwise stays set by design (the 120 s watchdog, PC cmd 13 or a reboot clears it; a real pad still wins).
 * Results (op 15 qstat, cursor = the last serial seen): {serial, id, status, value, frame applied}; a scene / map result comes when it is done (value = ms).
 * Op 16 gblk {u32 grab id, u32 first block, u16 count}: the console sends blocks of XW_BS bytes as op 17 datagrams {u32 id, u32 block, u32 tx shortfalls} + data, stateless (the PC asks
 * again for what it lacks, at most 96 frames in flight: the transmit pool is 128). A new grab ends the old one's blocks (status 0x51).
 * Grab pixels: R, G, B bytes, rows top down. The GPU does the downscale: one AA-copy quad (D3D's own copy protocol, as hy_upscale pass 1) from the front buffer into a linear
 * surface at 1/2 size, bilinear at the texel boundary = an exact 2x2 box; the quarter size takes the half image and a 2x2 box on the CPU. */
#define XQ_NR        32u                  /* results kept */
#define XQ_E_FULL    0x50u
#define XQ_E_NOGRAB  0x51u
#define XQ_E_TXSHORT 0x52u
#define XQ_R_BB      0x60u                /* entry results: no front buffer / unusable size, no memory, bad name, map timeout, core request not consumed, not in game, bad port or pad, attract bytes differ */
#define XQ_R_MEM     0x61u
#define XQ_R_NAME    0x62u
#define XQ_R_MAPTO   0x63u
#define XQ_R_CORETO  0x64u
#define XQ_R_NOTGAME 0x65u
#define XQ_R_BIG     0x69u                /* the front buffer is larger than 1280 x 720 */
#define XQ_R_PORT    0x67u
#define XQ_R_ATT     0x68u
#define XQ_R_FLUSHED 0x70u
enum { XQ_PAD = 1, XQ_SHOT, XQ_SCENE, XQ_MAP, XQ_POKE, XQ_ATTRACT, XQ_FLUSH };
#define XQ_ATT_VA    0x174658u            /* the imm32 of `cmp esi, 0x124F8` at 0x174656 (re/names.tsv q_bink_video_update_attract) */

struct xq_r { volatile u32 serial; u32 id, st, val, frame; };
struct xq_g { u32 id, state, w, h, mode, bytes, frame, tag, gpu_us, cpu_us, tot_us, pad; };
XLD static struct xq_r xq_res[XQ_NR];
XLD static struct xq_g xq_g;
XLD static u8 *xq_gbuf; XLD static u32 xq_gcap;
XLD volatile u32 xq_in, xq_out, xq_seq, xq_rn;            /* queued (DPC) / taken (game thread) / sequence / results written */
XLD u32 xq_stat[10];                                      /* queued, refused full, duplicate id, applied, pads, shots, scenes, maps, pokes, flushes */
XLD static u32 xq_cntidle, xq_cntbusy, xq_busymax; XLD static xl_u64 xq_cycidle, xq_cycbusy;
XLD static struct xq_e xq_act; XLD static u32 xq_acton, xq_ph, xq_t0, xq_ts, xq_tk0, xq_oldeq;   /* the scene / map in progress */
XLD static struct { u32 until, n0, minr, on; } xq_hold[4];
XLD static u32 xq_attr;                                   /* 0 stock, 1 patched, 2 refused (the bytes were not what the RE says) */
XLD static const volatile u32 *xq_tickp;
XLD static u32 xq_surf[6];
XLD static char xq_lname[16]; XLD static volatile u32 xq_lreq; XLD u32 xq_lstat;      /* op 18 launch */

static u32 xl_guard(u32 a, u32 l);
XLF static u32 xq_ms(void) { if (!xq_tickp) xq_tickp = (const volatile u32 *)kx_export(156); return *xq_tickp; }   /* KeTickCount: the TSC wraps in 3 s */

XLF static void xq_result(u32 id, u32 st, u32 val)
{
    u32 s = xq_rn + 1u; struct xq_r *r = &xq_res[(s - 1u) & (XQ_NR - 1u)];
    r->serial = 0; __asm__ volatile("" ::: "memory");
    r->id = id; r->st = st; r->val = val; r->frame = telem_presents;
    __asm__ volatile("" ::: "memory"); r->serial = s; xq_rn = s;                      /* (the DPC reads serial first: the fields are complete when it matches) */
}
XLF static void xq_time(u32 cyc, u32 ran)
{
    if (ran) { xq_cntbusy++; xq_cycbusy += cyc; if (cyc > xq_busymax) xq_busymax = cyc; }
    else { xq_cntidle++; xq_cycidle += cyc; }
}
XLF static u32 xq_status(u8 *r)
{
    u32 i = 0, k;
    *(u32 *)(r + i) = xq_in; i += 4; *(u32 *)(r + i) = xq_out; i += 4;
    *(u32 *)(r + i) = xq_acton | (xq_ph << 8); i += 4; *(u32 *)(r + i) = xq_attr; i += 4;
    *(u32 *)(r + i) = xq_rn; i += 4; *(u32 *)(r + i) = xq_g.id | (xq_g.state << 24); i += 4;
    for (k = 0; k < 10u; k++, i += 4u) *(u32 *)(r + i) = xq_stat[k];
    *(u32 *)(r + i) = xq_cntidle; i += 4; *(u32 *)(r + i) = (u32)xq_cycidle; i += 4; *(u32 *)(r + i) = (u32)(xq_cycidle >> 32); i += 4;
    *(u32 *)(r + i) = xq_cntbusy; i += 4; *(u32 *)(r + i) = (u32)xq_cycbusy; i += 4; *(u32 *)(r + i) = (u32)(xq_cycbusy >> 32); i += 4;
    *(u32 *)(r + i) = xq_busymax; i += 4;
    *(u32 *)(r + i) = xq_lstat | (xq_lreq << 8); i += 4;                              /* launch: 0 none, 1 requested and the page is set, 0x54 file missing, 0x55 no page; bit 8 = waiting for the game thread */
    return i;
}

/* a code store through CR0.WP (as cpoke): the bytes are read back */
XLF static u32 xq_cwrite(u32 a, const u8 *d, u32 l)                                  /* 0 = the bytes read back as written (#631 review L7) */
{
    u32 i, cr0, fl, bad = 0; volatile u8 *p = (volatile u8 *)a;
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < l; i++) p[i] = d[i];
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    for (i = 0; i < l; i++) if (p[i] != d[i]) bad = 1;
    return bad;
}
/* attract off: the 75000 ms idle compare at 0x174656 gets imm32 0xFFFFFFFF (an unsigned jae that cannot be reached); the bytes are checked first, stock or ours */
/* one compare site: `cmp esi, imm32` (81 FE) at va - 2; 0 = checked (stock or ours) and set; the 73500 ms compare at 0x174635 only gates the title music (q_stop_title_music 0xCF450 at/after
 * 73.5 s, q_start below it), no video: it is patched too so an idle menu keeps its music as a fresh one has it */
XLF static u32 xq_att_site(u32 va, u32 stockimm, u32 off, u32 wr)
{
    const volatile u8 *p = (const volatile u8 *)(va - 2u); u32 cur;
    if (!xl_readable(va - 2u, 6u) || p[0] != 0x81 || p[1] != 0xFE) return XQ_R_ATT;
    cur = *(const volatile u32 *)(va);
    if (cur != stockimm && cur != 0xFFFFFFFFu) return XQ_R_ATT;
    if (wr && off != (cur == 0xFFFFFFFFu)) { u32 nv = off ? 0xFFFFFFFFu : stockimm; if (xq_cwrite(va, (const u8 *)&nv, 4)) return XQ_R_ATT; }
    return 0;
}
XLF static u32 xq_attract(u32 off)
{
    if (xq_att_site(XQ_ATT_VA, 0x124F8u, off, 0) || xq_att_site(0x174637u, 0x11F1Cu, off, 0)) { xq_attr = 2; return XQ_R_ATT; }   /* both sites are checked before either is written: no half-patched state */
    if (xq_att_site(XQ_ATT_VA, 0x124F8u, off, 1) || xq_att_site(0x174637u, 0x11F1Cu, off, 1)) { xq_attr = 2; return XQ_R_ATT; }
    xq_attr = off ? 1u : 0u;
    return 0;
}

/* ---- pads */
XLF static u32 xq_pad(const struct xq_e *e)
{
    u32 port = e->a & 0xFFu, n; struct tl_vp_inj *j;
    if (port > 3u) return XQ_R_PORT;
    j = &telem_vp.inj[port];
    if (e->fl & 4u) { j->n = 0; xq_hold[port].on = 0; if (e->fl & 8u) telem_vp.mask &= (u8)~(1u << port); return 0; }   /* release; fl bit 3 also clears the port's fake-pad mask bit (a script's end) */
    if (e->dlen < 18u) return XQ_R_PORT;
    tl_copy(j->pad, e->d, 18);
    if (e->fl & 2u) telem_vp.mask |= (u8)(1u << port);
    tl_vp_age = 0;                                                                   /* the PC is here: the 120 s watchdog starts again */
    j->n = 0x7FFFu;                                                                  /* held until we release it (below) or the next pad of this port */
    n = e->b & 0xFFFFu;
    xq_hold[port].on = n ? 1u : 0u; xq_hold[port].until = telem_presents + n; xq_hold[port].n0 = 0x7FFFu; xq_hold[port].minr = (e->b >> 16) ? (e->b >> 16) : 1u;
    return 0;
}
XLF static void xq_holds(void)
{
    u32 p, now = telem_presents;
    for (p = 0; p < 4u; p++) {
        struct tl_vp_inj *j = &telem_vp.inj[p]; u32 late;
        if (!xq_hold[p].on) continue;
        late = now - xq_hold[p].until;
        if ((s32)late < 0) continue;
        if (xq_hold[p].n0 - j->n >= xq_hold[p].minr || j->n == 0 || late >= 120u) { j->n = 0; xq_hold[p].on = 0; }   /* the Presents are up and the game has read it enough (or 120 Presents passed: a stalled game) */
    }
}

/* ---- pokes */
XLF static u32 xq_poke(const struct xq_e *e)
{
    u32 a = e->b, l = e->dlen;
    if (!l) return 3;
    if (tl_ro(a, l)) return 1;
    if (xl_guard(a, l)) return 4;
    if (!xl_readable(a, l)) return 2;
    xl_cpy((void *)a, e->d, l);
    return 0;
}

/* ---- the grab */
typedef s32 (GC_STD *xq_getbb_t)(s32, u32, u32 *);
XLF static void xq_idle(void)                                                        /* kick off, then wait for the GPU's GET to reach our PUT (60_debug_tools.asm gpu_idle), at most 1 s */
{
    u32 c = GC_DEV, t0 = xq_ms();
    __asm__ volatile("pushal; call *%1; popal" : "+c"(c) : "r"(0x188180u) : "memory", "cc");
    for (;;) {
        u32 put = *(volatile u32 *)GC_DEV, hw = GC_D(0x2304), get = *(volatile u32 *)(hw + 0x44u);
        if (!((put ^ get) & 0x0FFFFFFFu)) break;
        if (xq_ms() - t0 > 1000u) break;
        __asm__ volatile("pushal; call *%0; popal" :: "r"(0x187F50u) : "memory", "cc");
    }
}
XLF static u32 xq_grab(u32 mode, u32 tag, u32 id)
{
    u32 t0 = rdtsc32(), t1, t2, sf = 0, sz, w, h, div, ow, oh, pitch, need, va, i, x, y, fw, fh, bytes, q, e; const u32 *sh; s32 rect[4];
    xq_g.state = 0;                                                                  /* the old grab's blocks end here */
    xq_idle();
    if (((xq_getbb_t)0x181520)(-1, 0, &sf) < 0 || !sf) return XQ_R_BB;
    sh = (const u32 *)sf; sz = sh[4];
    w = (sz & 0xFFFu) + 1u; h = ((sz >> 12) & 0xFFFu) + 1u;
    if (!sz || w < 64u || h < 64u || (w & 3u) || (h & 3u)) { GC_RELEASE(sf); return XQ_R_BB; }
    if (w > 1280u || h > 720u) { GC_RELEASE(sf); return XQ_R_BIG; }                  /* 1080i (1920 x 1088) is refused: the buffer below is sized once for 1280 x 720 (#631 review L6, L9) */
    div = mode == 2u ? 1u : 2u;
    ow = w / div; oh = h / div;
    fw = mode == 1u ? ow / 2u : ow; fh = mode == 1u ? oh / 2u : oh;                  /* the final picture */
    bytes = fw * fh * 3u;
    if (!xq_gbuf) {                                                                  /* the CPU buffer: full size, once; it is never reallocated */
        xq_gbuf = EXALLOC(1280u * 720u * 3u);
        if (!xq_gbuf) { GC_RELEASE(sf); return XQ_R_MEM; }
        xq_gcap = 1280u * 720u * 3u;
    }
    pitch = (ow * 4u + 63u) & ~63u; need = (pitch * oh + 0xFFFu) & ~0xFFFu;
    va = fb_pool_alloc(need, 0, 0x07FFAFFFu, 0x4000u, 0x404u);                       /* as shot_gpu_copy: the frame-buffer pool first, the kernel next; freed below */
    if (!va) { GC_RELEASE(sf); return XQ_R_MEM; }
    for (i = 0; i < 6u; i++) xq_surf[i] = sh[i];
    xq_surf[0] = (sh[0] & 0xFFFF0000u) | 0x100u; xq_surf[1] = va & 0x0FFFFFFFu; xq_surf[2] = 0; xq_surf[5] = 0;
    xq_surf[4] = ((pitch / 64u - 1u) << 24) | ((oh - 1u) << 12) | (ow - 1u);
    rect[0] = rect[1] = 0; rect[2] = (s32)ow; rect[3] = (s32)oh;
    gown_begin(GOR_SHOT);                                                            /* one gpu_own.c region: D3D's AA-copy protocol (src = the front buffer as a texture, dst = our linear surface) */
    gpu_vs_keep(&g_vsk);
    RS_STATE_SAVE(g_resolve_state);
    RS_AACOPY_SETUP(g_resolve_state, xq_surf, sf, RS_FILTER);
    q = RS_STARTPUSH(GC_DEV);
    e = RS_AA_QUAD(q, div, div, div == 1u ? 0 : rect);                               /* sample factor 2: the quad's texcoords cover 2x the destination, so each pixel is the mean of a 2x2 block */
    GC_D(STK_DEV_PUT) = e;
    RS_STATE_RESTORE(g_resolve_state);
    gpu_vs_fix(&g_vsk);
    gown_end(GOR_SHOT, GO_COPY | GO_KEEPRT);
    xq_idle();                                                                       /* the copy is done before the CPU reads it */
    t1 = rdtsc32();
    {
        u8 *o = xq_gbuf; const u8 *s = (const u8 *)va;
        if (mode == 1u) {                                                            /* quarter: a 2x2 box of the half image */
            for (y = 0; y < fh; y++) {
                const u32 *r0 = (const u32 *)(s + (y * 2u) * pitch), *r1 = (const u32 *)(s + (y * 2u + 1u) * pitch);
                for (x = 0; x < fw; x++, o += 3) {
                    u32 a = r0[2 * x], b = r0[2 * x + 1], c = r1[2 * x], d = r1[2 * x + 1];
                    o[0] = (u8)((((a >> 16) & 255u) + ((b >> 16) & 255u) + ((c >> 16) & 255u) + ((d >> 16) & 255u) + 2u) >> 2);
                    o[1] = (u8)((((a >> 8) & 255u) + ((b >> 8) & 255u) + ((c >> 8) & 255u) + ((d >> 8) & 255u) + 2u) >> 2);
                    o[2] = (u8)(((a & 255u) + (b & 255u) + (c & 255u) + (d & 255u) + 2u) >> 2);
                }
            }
        } else {
            for (y = 0; y < fh; y++) {
                const u32 *r0 = (const u32 *)(s + y * pitch);
                for (x = 0; x < fw; x++, o += 3) { u32 a = r0[x]; o[0] = (u8)(a >> 16); o[1] = (u8)(a >> 8); o[2] = (u8)a; }
            }
        }
    }
    fb_pool_free(va);
    GC_RELEASE(sf);
    t2 = rdtsc32();
    xq_g.w = fw; xq_g.h = fh; xq_g.mode = mode; xq_g.bytes = bytes; xq_g.frame = telem_presents; xq_g.tag = tag;
    xq_g.gpu_us = (t1 - t0) / pf_k(); xq_g.cpu_us = (t2 - t1) / pf_k(); xq_g.tot_us = (t2 - t0) / pf_k();   /* the TSC wraps in 3 s: a grab is far shorter */
    xq_g.id++; xq_g.state = 1;
    (void)id;
    return 0;
}

/* ---- scene / map (a job over several Presents) */
XLF static u32 xq_map_eq(const char *want)           /* the cell 0x2DE9E4 holds the SHORT name ("b30"): compared with the last part of levels\b30\b30 (hardware 12-09) */
{
    const char *cur = (const char *)0x2DE9E4; u32 i;
    for (i = 0; i < 63u && want[i]; i++) if (want[i] == '\\') { want += i + 1u; i = (u32)-1; }
    for (i = 0; i < 40u; i++) {
        char a = cur[i], b = want[i];
        if (a >= 'A' && a <= 'Z') a = (char)(a + 32);
        if (b >= 'A' && b <= 'Z') b = (char)(b + 32);
        if (a != b) return 0;
        if (!a) return 1;
    }
    return 1;
}
XLF static u32 xq_map_ready(const char *want)
{
    u32 i, k = 0, ui;
    if (!xq_map_eq(want)) return 0;
    for (i = 0; i < 63u && want[i]; i++) if (want[i] == '\\') k = i + 1u;
    ui = want[k] == 'u' && want[k + 1u] == 'i' && !want[k + 2u];
    if (!ui && *(volatile u16 *)0x2DEA24 == 2u) return 0;                            /* map type 2 = the ui map */
    if (*(volatile u8 *)0x2E2CE0) return 0;                                          /* precache */
    if (!ui && tl_ticks() < 5u) return 0;
    return 1;
}
XLF static u32 xq_name_ok(const u8 *d)
{
    u32 i;
    for (i = 0; i < 33u && d[i]; i++) {
        u8 c = d[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) return 0;
    }
    return i && i < 33u;
}
XLF static void xq_done(u32 st, u32 val)
{
    xq_result(xq_act.id, st, val);
    xq_acton = 0; xq_ph = 0;
}
XLF static u32 xq_job_step(void)
{
    struct xq_e *e = &xq_act; u32 ms = xq_ms(), el = ms - xq_ts, st, val, via; const char *map = 0; char nm[34];
    if (e->kind == XQ_MAP) map = (const char *)e->d;
    else if (e->a == 'L' && e->d[33]) map = (const char *)e->d + 33;
    if (xq_ph == 0) {
        if (e->kind == XQ_SCENE && !xq_name_ok(e->d)) { xq_done(XQ_R_NAME, 0); return 1; }
        xq_attract(1);                                                               /* every scene / map job starts with the attract timers off, a same-map scene load too */
        if (e->b < 4u && map) *(volatile u16 *)0x2076FCu = (u16)e->b;                /* the new game's difficulty (as the old xbox_agent c_load_map did, archived in #634 S9) */
        if (map && map[0] && (e->kind == XQ_MAP || !xq_map_eq(map))) {
            u32 i;
            for (i = 0; i < 63u && map[i]; i++) telem_map_req[i] = map[i];
            telem_map_req[i] = 0; telem_map_go = 1;
            xq_oldeq = xq_map_eq(map); xq_tk0 = tl_ticks(); xq_t0 = ms; xq_ph = 1;
            return 1;
        }
        xq_ph = 3;
    }
    if (xq_ph == 1) {                                                                /* asked: the load itself runs in Halo's main loop (no Presents meanwhile) */
        if (telem_map_go) return 0;                                                  /* the asm has not taken the request yet */
        if (xq_oldeq ? tl_ticks() < xq_tk0 : xq_map_eq(map)) { xq_ph = 2; xq_t0 = ms; }
        else if (ms - xq_t0 > 20000u) { xq_done(XQ_R_MAPTO, 0); return 1; }
        else return 0;
    }
    if (xq_ph == 2) {                                                                /* the level is named: ready when it ticks */
        if (xq_map_ready(map)) xq_ph = 3;
        else if (ms - xq_t0 > 150000u) { xq_done(XQ_R_MAPTO, 0); return 1; }
        else return 0;
    }
    if (xq_ph == 3) {
        if (e->kind == XQ_MAP) { xq_done(0, el); return 1; }
        if (*(volatile u16 *)0x2DEA24 == 2u) { xq_done(XQ_R_NOTGAME, 0); return 1; }
        if (e->a == 'L') {
            u32 i; for (i = 0; i < 33u; i++) nm[i] = (char)e->d[i]; nm[33] = 0;
            st = tl_scene_do('L', nm, &val, &via, 0);                                /* scene -> the core slot (3.4 MB, a stalled frame), then Halo's core_load */
            if (st) { xq_done(st, val); return 1; }
            *(volatile u8 *)0x2E36B6 = 1; xq_t0 = ms; xq_ph = 4; return 1;
        }
        if (*(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6) { xq_done(2, 0); return 1; }
        *(volatile u8 *)0x2E36B5 = 1; xq_t0 = ms; xq_ph = 5; return 1;              /* 'S': Halo's core_save first, then the slot is copied to the scene file */
    }
    if (xq_ph == 4) {
        if (!*(volatile u8 *)0x2E36B6) { xq_done(0, el); return 1; }
        if (ms - xq_t0 > 15000u) { *(volatile u8 *)0x2E36B6 = 0; xq_done(XQ_R_CORETO, 0); return 1; }
        return 0;
    }
    if (xq_ph == 5) {
        if (*(volatile u8 *)0x2E36B5) {
            if (ms - xq_t0 > 15000u) { *(volatile u8 *)0x2E36B5 = 0; xq_done(XQ_R_CORETO, 0); return 1; }
            return 0;
        }
        { u32 i; for (i = 0; i < 33u; i++) nm[i] = (char)e->d[i]; nm[33] = 0; }
        st = tl_scene_do('S', nm, &val, &via, 0);
        xq_done(st, st ? val : el);
        return 1;
    }
    return 0;
}

/* ---- launch (op 18): the DPC checks the name and sets a flag; the game thread (tl_launch_prep allocates a page) builds the LaunchDataPage, and the asm's telem_file_tick (after this
 * Present's telem_net_tick) does hg_planned + the quick reboot. The status 0x54 / 0x55 of a refused launch is in the status tail (xq_lstat). */
#define XQ_E_NAME 0x53u
XLF static u32 xq_op_launch(const u8 *q, u32 n, u8 *r)
{
    static const char *const okn[3] = { "test.xbe", "dev.xbe", "good.xbe" };
    char c[16]; u32 i, k, hit = 0;
    for (i = 0; i < n && i < 15u && q[i]; i++) c[i] = (q[i] >= 'A' && q[i] <= 'Z') ? (char)(q[i] + 32) : (char)q[i];
    c[i] = 0;
    for (k = 0; k < 3u; k++) { u32 j = 0; while (c[j] && c[j] == okn[k][j]) j++; if (!c[j] && !okn[k][j] && j) hit = 1; }
    if (!hit) return *(u32 *)r = XQ_E_NAME, 4u;
    if (!xq_lreq) { for (k = 0; k <= i; k++) xq_lname[k] = c[k]; xq_lstat = 0; __asm__ volatile("" ::: "memory"); xq_lreq = 1; }   /* the name is complete before the flag */
    return *(u32 *)r = 0, 4u;
}
XLF static void xq_launch_now(void)
{
    char p[32], nm[16]; u32 k = 0, i; void *h;
    for (i = 0; i < 16u; i++) nm[i] = xq_lname[i];                                   /* the name is taken before the flag is cleared (a second op 18 cannot tear it) */
    __asm__ volatile("" ::: "memory");
    xq_lreq = 0;
    for (i = 0; "\\??\\D:\\"[i]; i++) p[k++] = "\\??\\D:\\"[i];
    for (i = 0; nm[i] && i < 15u; i++) p[k++] = nm[i];
    p[k] = 0;
    if (fx_open(p, k, &h, 0x80100000u, 1, 0x60, 0x80) < 0) { xq_lstat = 0x54; return; }   /* not there: no reboot into nothing */
    fx_close(h);
    tl_launch_prep(nm);
    xq_lstat = telem_launch_req ? 1u : 0x55u;
}

/* ---- the game thread, once per Present: 1 when something ran (the busy / idle split of the cost) */
XLF static u32 xq_tick(void)
{
    struct xq_e *q = xl_m->q; u32 i, ran = 0, heavy = 0, now = telem_presents;
    if (xq_lreq) { xq_launch_now(); ran = 1; }
    xq_holds();
    if (xq_acton && xq_job_step()) { ran = 1; heavy = 1; }                           /* a job step (a load, a copy) is the Present's heavy work (review M2) */
    if (xq_in == xq_out) return ran;
    for (;;) {
        struct xq_e *b = 0; u32 bar = 0, hasbar = 0, pre = *(volatile u8 *)0x2E2CE0;
        for (i = 0; i < XQ_N; i++) {                                                 /* a due entry that has to wait is a barrier: nothing queued after it runs first (client order, review L5) */
            struct xq_e *e = &q[i]; u32 wait;
            if (!e->used || (s32)(now - e->frame) < 0) continue;
            wait = (e->kind == XQ_SCENE || e->kind == XQ_MAP) ? (xq_acton || heavy) : e->kind == XQ_SHOT ? (xq_acton || pre || heavy) : 0u;   /* one scene / map at a time; no shot during a load or precache */
            if (wait && (!hasbar || (s32)(e->seq - bar) < 0)) { bar = e->seq; hasbar = 1; }
        }
        for (i = 0; i < XQ_N; i++) {
            struct xq_e *e = &q[i];
            if (!e->used || (s32)(now - e->frame) < 0) continue;
            if (hasbar && (s32)(e->seq - bar) >= 0 && e->kind != XQ_FLUSH && !(e->kind == XQ_PAD && (e->fl & 4u))) continue;   /* a flush and a pad release are never held by the barrier */
            if (!b || (s32)(e->seq - b->seq) < 0) b = e;
        }
        if (!b) break;
        ran = 1;
        switch (b->kind) {
        case XQ_PAD: xq_result(b->id, xq_pad(b), 0); xq_stat[4]++; break;
        case XQ_SHOT: { u32 st = xq_grab(b->a, b->b, b->id); xq_result(b->id, st, xq_g.id); xq_stat[5]++; heavy = 1; break; }
        case XQ_POKE: xq_result(b->id, xq_poke(b), 0); xq_stat[8]++; break;
        case XQ_ATTRACT: xq_result(b->id, xq_attract(b->a), 0); break;
        case XQ_SCENE: case XQ_MAP:
            xl_cpy(&xq_act, b, sizeof *b); xq_acton = b->kind; xq_ph = 0; xq_ts = xq_ms(); xq_stat[b->kind == XQ_MAP ? 7 : 6]++; heavy = 1;
            xq_job_step();
            break;
        case XQ_FLUSH:
            for (i = 0; i < XQ_N; i++) if (&q[i] != b && q[i].used) { xq_result(q[i].id, XQ_R_FLUSHED, 0); q[i].used = 0; xq_out++; }
            if (xq_acton) { xq_result(xq_act.id, XQ_R_FLUSHED, 0); xq_acton = 0; xq_ph = 0; }
            for (i = 0; i < 4u; i++) if (xq_hold[i].on) { telem_vp.inj[i].n = 0; xq_hold[i].on = 0; }
            xq_result(b->id, 0, 0); xq_stat[9]++;
            break;
        default: xq_result(b->id, XL_E_BAD, 0); break;
        }
        xq_stat[3]++;
        b->used = 0; xq_out++;
    }
    return ran;
}

/* ---- the receive DPC */
XLF static u32 xq_op_queue(const u8 *q, u32 n, u8 *r)
{
    u32 cnt, k, o = 4, freeq = 0, i, queued = 0; struct xq_e *s = xl_m->q;
    if (n < 4u) return *(u32 *)r = XL_E_BAD, 4u;
    cnt = *(const u16 *)q;
    if (!cnt || cnt > 16u) return *(u32 *)r = XL_E_BAD, 4u;
    for (k = 0; k < cnt; k++) {                                                      /* the whole request must parse before one entry is stored */
        u32 dl, kind;
        if (o + 18u > n) return *(u32 *)r = XL_E_BAD, 4u;
        kind = q[o + 8]; dl = *(const u16 *)(q + o + 16);
        if (!kind || kind > XQ_FLUSH || dl > XQ_D || o + 18u + dl > n) return *(u32 *)r = XL_E_BAD, 4u;
        if (kind == XQ_SCENE && (dl < 97u || ((*(const u16 *)(q + o + 10)) != 'L' && (*(const u16 *)(q + o + 10)) != 'S'))) return *(u32 *)r = XL_E_BAD, 4u;   /* name[33] + map[64] whole (review M1) */
        if (kind == XQ_MAP && (dl < 1u || !q[o + 18])) return *(u32 *)r = XL_E_BAD, 4u;   /* an empty map name is refused */
        if (kind == XQ_PAD && (dl < 18u) && !(q[o + 9] & 4u)) return *(u32 *)r = XL_E_BAD, 4u;
        if (kind != XQ_FLUSH) freeq = 1;                                            /* (reused below: 1 = a request with a non-flush entry) */
        o += 18u + dl;
    }
    { u32 res = freeq; freeq = 0; for (i = 0; i < XQ_N; i++) if (!s[i].used) freeq++; if (res && freeq) freeq--; }   /* the last slot is kept for a flush, so a full queue can always be cleared */
    if (freeq < cnt) { xq_stat[1]++; *(u32 *)r = XQ_E_FULL; *(u32 *)(r + 4) = 0; *(u32 *)(r + 8) = telem_presents; *(u32 *)(r + 12) = xq_in - xq_out; return 16u; }
    for (k = 0, o = 4; k < cnt; k++) {
        u32 frame = *(const u32 *)(q + o), id = *(const u32 *)(q + o + 4), dl = *(const u16 *)(q + o + 16), dup = 0; struct xq_e *e = 0;
        if (id) for (i = 0; i < XQ_N; i++) if (s[i].used && s[i].id == id) dup = 1;
        if (dup) { xq_stat[2]++; o += 18u + dl; continue; }
        for (i = 0; i < XQ_N; i++) if (!s[i].used) { e = &s[i]; break; }
        e->frame = (q[o + 9] & 1u) ? telem_presents + frame : frame;
        e->id = id; e->seq = ++xq_seq; e->kind = q[o + 8]; e->fl = q[o + 9]; e->a = *(const u16 *)(q + o + 10); e->b = *(const u32 *)(q + o + 12); e->dlen = (u8)dl;
        { u32 z; for (z = 0; z < XQ_D; z++) e->d[z] = 0; }                           /* nothing of an older entry is left behind dlen */
        xl_cpy(e->d, q + o + 18, dl);
        if (e->kind == XQ_SCENE) { e->d[32] = 0; e->d[96] = 0; } else if (e->kind == XQ_MAP) e->d[63] = 0;   /* the name and the map text end in a NUL */
        o += 18u + dl;
        __asm__ volatile("" ::: "memory");
        e->used = 1; xq_in++; xq_stat[0]++; queued++;
    }
    *(u32 *)r = 0; *(u32 *)(r + 4) = queued; *(u32 *)(r + 8) = telem_presents; *(u32 *)(r + 12) = xq_in - xq_out;
    return 16u;
}
/* qstat: payload {u32 cursor}; reply {0, presents, depth, act kind | phase << 8, attract, last result serial, then the grab: id, state, w, h, mode, bytes, frame, tag, us in the GPU part, us in the CPU part, us total,
 * then u32 n and n results {serial, id, status, value, frame}} */
XLF static u32 xq_op_qstat(const u8 *q, u32 n, u8 *r)
{
    u32 cur = n >= 4u ? *(const u32 *)q : 0u, rn = xq_rn, s, o = 0, k = 0;
    *(u32 *)(r + 0) = 0; *(u32 *)(r + 4) = telem_presents; *(u32 *)(r + 8) = xq_in - xq_out; *(u32 *)(r + 12) = xq_acton | (xq_ph << 8);
    *(u32 *)(r + 16) = xq_attr; *(u32 *)(r + 20) = rn;
    *(u32 *)(r + 24) = xq_g.id; *(u32 *)(r + 28) = xq_g.state; *(u32 *)(r + 32) = xq_g.w; *(u32 *)(r + 36) = xq_g.h; *(u32 *)(r + 40) = xq_g.mode;
    *(u32 *)(r + 44) = xq_g.bytes; *(u32 *)(r + 48) = xq_g.frame; *(u32 *)(r + 52) = xq_g.tag; *(u32 *)(r + 56) = xq_g.gpu_us; *(u32 *)(r + 60) = xq_g.cpu_us; *(u32 *)(r + 64) = xq_g.tot_us;
    s = cur + 1u; if (rn - cur > XQ_NR) s = rn - XQ_NR + 1u;
    for (; s <= rn && k < 24u; s++) {
        const struct xq_r *x = &xq_res[(s - 1u) & (XQ_NR - 1u)];
        if (x->serial != s) continue;
        *(u32 *)(r + 72 + o) = x->serial; *(u32 *)(r + 76 + o) = x->id; *(u32 *)(r + 80 + o) = x->st; *(u32 *)(r + 84 + o) = x->val; *(u32 *)(r + 88 + o) = x->frame;
        o += 20u; k++;
    }
    *(u32 *)(r + 68) = k;
    return 72u + o;
}
XLF static u32 xq_op_gblk(const u8 *q, u32 n, u8 *r, u32 session, u32 seq)
{
    u32 id, first, cnt, k, b, len, short_ = 0, sent = 0; u8 hb[28];
    if (n < 12u) return *(u32 *)r = XL_E_BAD, 4u;
    id = *(const u32 *)q; first = *(const u32 *)(q + 4); cnt = *(const u16 *)(q + 8);
    if (xq_g.state != 1u || xq_g.id != id || !xq_gbuf) { *(u32 *)r = XQ_E_NOGRAB; *(u32 *)(r + 4) = xq_g.id; return 8u; }
    if (cnt > 64u) cnt = 64u;
    *(u32 *)hb = XL_MAGIC; hb[4] = (u8)XL_VER; hb[5] = 17; *(u16 *)(hb + 6) = (u16)XL_F_REPLY; *(u32 *)(hb + 8) = session; *(u32 *)(hb + 12) = seq;
    *(u32 *)(hb + 16) = id;
    for (k = 0; k < cnt; k++) {
        b = first + k;
        if (b * XW_BS >= xq_g.bytes) break;
        len = xq_g.bytes - b * XW_BS; if (len > XW_BS) len = XW_BS;
        *(u32 *)(hb + 20) = b; *(u32 *)(hb + 24) = xl_cnt[5];
        if (xl_frame(xl_pc_mac, hb, 28, 0x0800u, xl_pc_ip, xl_pc_port, 0, xq_gbuf + b * XW_BS, len)) { short_ = 1; break; }
        sent++;
    }
    if (!short_) return 0;
    *(u32 *)r = XQ_E_TXSHORT; *(u32 *)(r + 4) = id; *(u32 *)(r + 8) = sent; *(u32 *)(r + 12) = xl_cnt[5];
    return 16u;
}
