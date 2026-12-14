/* ui_inject.c - the ui module's MOD OPTIONS tag injection (#412, slice U2 of #55; #included by occ.c after ui_opts.c).
 * Ported from 20_menu.asm (mod_menu_boot_init, mod_ui_inject, build_page and their helpers). After every map load the hook calls ui_inject:
 * on ui.map (983 tags) it clones the Advanced Controls definitions into the MOD OPTIONS pages, appends the new tag entries to a COPY of the
 * tag array in scratch memory, patches the profile edit list (a 6th item) and re-points the tag-array global. Tag memory is written with
 * CR0.WP off and interrupts off (the asm's cli stays until the hook's popfd). The allocation ORDER, sizes and every written byte are those of
 * the asm: the injected tags are byte-identical to main's (checked in the emulator on a synthetic ui.map: tag array, scratch, patched templates, status).
 *
 * Layouts (ui.map, retail NTSC 1.0): tag entry 32 B {class, parent, parent2, id, name, data, 0, 0}; header +0xC = tag count; widget definition
 * (DEF) 0x3EC B: +0x24 bounds (t,l,b,r s16), +0x48 gdi reflexive (36 B entries, fn16 at 0), +0x54 events reflexive (72 B: flags, type16 at +4,
 * fn16 at +6, dependency at +8 with the id at +0xC), +0xEC string dependency, +0x12E string index, +0x1A4 ext-desc dependency, +0x3E0 children
 * reflexive (80 B: dependency at 0 with the id at +0xC, v at +0x36). ustr: {count, ptr, 0, refs[count]} of 20 B refs {bytes, 0, 0, ptr, 0}.
 * Integer-only (no SSE / MMX). SIMD: rejected (an MMX copy saves at most 0.2 ms per map load and needs EMMS and FPU state save). */
#include "stock/stock.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define UI_TAGS         983u            /* tags of ui.map (UI_TAG_COUNT) */
#define UI_SCRATCH      0x30000u        /* the scratch block (UI_SCRATCH_SIZE) */
#define UI_SALT         0xF000u         /* TAG_SALT */
#define UI_DEF          0x3ECu          /* DEF_SIZE */
#define UI_CHILD        80u             /* CHILD_SIZE */
#define UI_EVENT        72u             /* EVENT_SIZE */
#define UI_ROW_Y0       73u
#define UI_ROW_DY       27u
#define UI_TI_ITEM      0x1CCu          /* TI_COLOR_ITEM: the DeLa entry template */
#define UI_TI_LIST      0x190u          /* TI_EDIT_LIST */
#define UI_TI_USTR      0x19Au          /* TI_EDIT_OPTS: the ustr entry template */
#define UI_BLUELINE     0xE35601E0u     /* BLUELINE_TAG_ID */
#define UI_SPIN_L       (-35)
#define UI_SPIN_R       85

/* new-tag numbering (deterministic, assigned in this order) */
#define K_ITEM          0u
#define K_LISTS         1u                                  /* ustr per list */
#define K_SPINS         (K_LISTS + UI_LIST_COUNT)           /* spinner def per list */
#define K_PAGES         (K_SPINS + UI_LIST_COUNT)
enum { PK_SCREEN, PK_MENU, PK_HEADER, PK_HELP_DEF, PK_USTR_MAIN, PK_USTR_HELP, PK_ROWS, PK_LABELS = PK_ROWS + UI_PAGE_MAXR,
       PAGE_K = PK_LABELS + UI_PAGE_MAXR };
#define K_XUSTR         (K_PAGES + UI_PAGE_COUNT * PAGE_K)  /* EXIT GAME (#802): the confirm text ustr, its text box, the box, the modal */
#define K_XTEXT         (K_XUSTR + 1u)
#define K_XBOX          (K_XUSTR + 2u)
#define K_XMODAL        (K_XUSTR + 3u)
#define K_TOTAL         (K_XUSTR + 4u)
_Static_assert(K_TOTAL == 137, "K_TOTAL (20_menu.asm): the new-tag count");
_Static_assert(UI_PAGE_MAXR == 6 && UI_LIST_COUNT == 12 && UI_PAGE_COUNT == 6, "the page / list counts the numbering above is built from");

/* the state: the scratch block and its bump pointer, the template data pointers, the data pointer and kind of every new tag, the menu tag
 * per page (the asm dispatch), the first help string per page row (6 per page) and the edit list's tag id */
u32 g_ui_scratch, g_ui_bump;                 /* base of the UI_SCRATCH block (alloc at boot), bump pointer */
#ifdef SAVES_FOLDER
extern u32 svs_ptr;                          /* sv_scan.c */
u32 g_ui_gen;                              /* counts ui_build runs: the unused tail of the block is only free until the next one (sv_scan.c keeps its work block there; #857) */
#endif
u32 g_ui_inject_status;                      /* 0 never, 1 ok, 2+ = fail reason (debug) */
static u32 g_tmpl_data[18];                  /* data ptrs of the templates (mod_tmpl_check order: 13 incl. the scenario, then the 5 EXIT GAME ones, #802) */
#define TX_MODAL 13u                         /* the EXIT GAME templates' indexes in g_tmpl_data */
#define TX_BOX   14u
#define TX_TEXT  15u
#define TX_OPTS  16u
#define TX_ITEM  17u
#define UI_EVT_TABLE 0x209030u               /* ui_event_function_table (re/names.tsv), 102 ptrs */
#define UI_EVT_DEMOS 87u                     /* its slot 87 = 0xCA020: sets the "launch the demos" flag (the main loop calls q_launch_demos 0xD6050) */
#define UI_EVT_HIDE  86u                     /* slot 86 = 0xCBDE0: the row's init event (hid the row without XDemos); ours composes CLOSE GAME */
static u8 g_cg_done;                         /* the row bitmap is composed (cleared by every ui_build: a map load re-reads the pixels) */
static const u16 s_exit_q[] UI_A2 = u"Are you sure you wish\r\nto exit the game? The\r\nconsole will restart.";
u32 GC_FAST ui_exit_yes(u32 w, u32 dummy_edx, u32 arg);   /* ui_menu.c */
static u32 g_new_data[K_TOTAL] UI_A4;        /* data ptr per new tag k */
static u8 g_new_isustr[K_TOTAL];             /* 1 = a ustr tag (the entry template differs) */
u32 g_page_menu_tag[UI_PAGE_COUNT];          /* menu tag id per page (init / save / help dispatch) */
u16 g_help_base[UI_PAGE_COUNT * UI_PAGE_MAXR] UI_A2;   /* first help string per page row */
u32 g_edit_list_tag;
static u32 mod_newtags;                      /* the copy of the tag array (983 + K_TOTAL entries) */
_Static_assert(sizeof(g_new_data) == 548, "g_new_data: 4 B per new tag");
_Static_assert(sizeof(g_help_base) == 72 && sizeof(g_page_menu_tag) == 24, "help_base 36 words, page_menu_tag 6");

typedef u32 __attribute__((may_alias)) ui_w32;
typedef u16 __attribute__((may_alias)) ui_w16;
#define W32(p, o)   (*(ui_w32 *)((u8 *)(p) + (o)))
#define W16(p, o)   (*(ui_w16 *)((u8 *)(p) + (o)))

/* rep movsb / stosb: the asm's copies (the module memcpy is a byte loop) */
static inline void ui_cp(u32 d, u32 s, u32 n) { __asm__ volatile("rep movsb" : "+D"(d), "+S"(s), "+c"(n) :: "memory"); }
static inline void ui_zero(u32 d, u32 n) { __asm__ volatile("rep stosb" : "+D"(d), "+c"(n) : "a"(0) : "memory"); }

static u32 ui_tagid(u32 k) { return ((UI_SALT + k) << 16) | (UI_TAGS + k); }   /* salt and index both step by 1 */

static u32 ui_salloc(u32 n)                  /* zeroed, 4-aligned; 0 on overflow */
{
    u32 p = g_ui_bump, e = (p + n + 3u) & ~3u;
    if (e > g_ui_scratch + UI_SCRATCH) return 0;
    g_ui_bump = e;
    ui_zero(p, n);
    return p;
}
static u32 ui_clone(u32 s, u32 n) { u32 p = ui_salloc(n); if (p) ui_cp(p, s, n); return p; }

static u32 ui_wbytes(const u16 *s) { u32 n = 2; while (*s++) n += 2; return n; }   /* bytes incl. the terminator */

/* a ustr tag from n UTF-16 pointers, every ref copied from the template ref */
static u32 ui_ustr(const u32 *s, u32 n, u32 ref)
{
    u32 p = ui_salloc(n * 20u + 12u), e, i;
    if (!p) return 0;
    W32(p, 0) = n;
    W32(p, 4) = p + 12u;
    for (i = 0; i < n; i++) {
        e = p + 12u + i * 20u;
        ui_cp(e, ref, 20u);
        W32(e, 12) = s[i];
        W32(e, 0) = ui_wbytes((const u16 *)s[i]);
        W32(e, 8) = 0;
    }
    return p;
}

/* a child ref copied from the template, its dependency id set, and its v offset when dy != -1 */
static void ui_child(u32 src, u32 dst, u32 id, s32 dy)
{
    ui_cp(dst, src, UI_CHILD);
    W32(dst, 0x0C) = id;
    if (dy != -1) W16(dst, 0x36) = (u16)dy;
}

static u32 ui_row_label(u32 v) { return (v & 0x8000u) ? (u32)mod_pages[v & 0xFFu].title : (u32)mod_options[v].label; }

/* one page: main ustr, help ustr + help box, labels + rows, header, menu, screen (inside ui_inject, WP off). 0 = out of scratch */
static u32 ui_page(u32 pg)
{
    const struct ui_page *page = &mod_pages[pg];
    u32 pk = K_PAGES + pg * PAGE_K, n = page->rows_n, i, j, t, d, e, row, kids, *s, *hp;
    u32 tref = W32(g_tmpl_data[8], 4);                       /* the profile edit options' first string ref (the ustr template) */
    g_page_menu_tag[pg] = ui_tagid(pk + PK_MENU);
    /* ---- main ustr [title, row labels...] */
    if (!(s = (u32 *)ui_salloc((1u + UI_PAGE_MAXR) * 4u))) return 0;
    s[0] = (u32)page->title;
    for (i = 0; i < n; i++) s[1 + i] = ui_row_label(page->row[i]);
    if (!(d = ui_ustr(s, n + 1u, tref))) return 0;
    g_new_data[pk + PK_USTR_MAIN] = d;
    g_new_isustr[pk + PK_USTR_MAIN] = 1;
    /* ---- help strings: option rows -> per-value help, link rows -> 1 string */
    if (!(hp = s = (u32 *)ui_salloc(64u * 4u))) return 0;
    for (i = t = 0; i < n; i++) {
        u32 v = page->row[i];
        g_help_base[pg * UI_PAGE_MAXR + i] = (u16)t;
        if (v & 0x8000u) { *s++ = (u32)mod_pages[v & 0xFFu].link_help; t++; }
        else {
            const struct ui_opt *o = &mod_options[v];
            u32 cnt = mod_lists[o->list][0];
            if (v == O_DISK) cnt = UD_HELP_N;                      /* DISK SPEED: one string per value, then one per state (diskmode.h) */
            for (j = 0; j < cnt; j++) *s++ = (u32)o->help[j];
            t += cnt;
        }
    }
    if (!(d = ui_ustr(hp, t, tref))) return 0;
    g_new_data[pk + PK_USTR_HELP] = d;
    g_new_isustr[pk + PK_USTR_HELP] = 1;
    /* help text box: clone advanced_controls_help -> this page's help ustr */
    if (!(d = ui_clone(g_tmpl_data[11], UI_DEF))) return 0;
    W32(d, 0xEC + 0x0C) = ui_tagid(pk + PK_USTR_HELP);
    W16(d, 0x12E) = 0;
    g_new_data[pk + PK_HELP_DEF] = d;
    /* ---- per row: label + row */
    for (i = 0; i < n; i++) {
        u32 v = page->row[i];
        if (!(d = ui_clone(g_tmpl_data[4], UI_DEF))) return 0;     /* label (clone label tmpl) -> main ustr, string idx row + 1 */
        W32(d, 0xEC + 0x0C) = ui_tagid(pk + PK_USTR_MAIN);
        W16(d, 0x12E) = (u16)(i + 1u);
        g_new_data[pk + PK_LABELS + i] = d;
        if (!(row = ui_clone(g_tmpl_data[3], UI_DEF))) return 0;   /* row (clone row tmpl) */
        g_new_data[pk + PK_ROWS + i] = row;
        t = W32(g_tmpl_data[3], 0x3E0 + 4);                        /* template row children */
        if (!(v & 0x8000u)) {                                      /* option row: children [label, spinner(list)] */
            if (!(kids = ui_salloc(2u * UI_CHILD))) return 0;
            W32(row, 0x3E0) = 2;
            W32(row, 0x3E0 + 4) = kids;
            ui_child(t, kids, ui_tagid(pk + PK_LABELS + i), -1);
            ui_child(t + UI_CHILD, kids + UI_CHILD, ui_tagid(mod_options[v].list + K_SPINS), -1);
        } else {                                                   /* link row: children [label]; events = color item's (A -> open screen) */
            if (!(kids = ui_salloc(UI_CHILD))) return 0;
            W32(row, 0x3E0) = 1;
            W32(row, 0x3E0 + 4) = kids;
            ui_child(t, kids, ui_tagid(pk + PK_LABELS + i), -1);
            e = g_tmpl_data[0];                                    /* color item def: its events */
            j = W32(e, 0x54);
            W32(row, 0x54) = j;
            if (!(e = ui_clone(W32(e, 0x54 + 4), j * UI_EVENT))) return 0;
            W32(row, 0x54 + 4) = e;
            t = ui_tagid(K_PAGES + (v & 0xFFu) * PAGE_K + PK_SCREEN);
            for (; j; j--, e += UI_EVENT) W32(e, 8 + 0x0C) = t;    /* widget tag dep -> target screen */
        }
    }
    /* ---- header (label clone, string 0) */
    if (!(d = ui_clone(g_tmpl_data[4], UI_DEF))) return 0;
    W32(d, 0xEC + 0x0C) = ui_tagid(pk + PK_USTR_MAIN);
    W16(d, 0x12E) = 0;
    W32(d, 0x24) = (40u << 16) | 22u;                              /* top = 22 left = 40 */
    W32(d, 0x28) = (500u << 16) | 46u;                             /* bottom = 46 right = 500 */
    g_new_data[pk + PK_HEADER] = d;
    /* ---- menu (clone adv menu): events fn69 -> 3, fn71 -> 4, gdi 17 -> 2, rows */
    if (!(d = ui_clone(g_tmpl_data[2], UI_DEF))) return 0;
    g_new_data[pk + PK_MENU] = d;
    W32(d, 0x1A4 + 0x0C) = ui_tagid(pk + PK_HELP_DEF);            /* ext-desc widget -> this page's help box */
    j = W32(d, 0x54);
    if (!(e = ui_clone(W32(d, 0x54 + 4), j * UI_EVENT))) return 0;
    W32(d, 0x54 + 4) = e;
    for (; j; j--, e += UI_EVENT) {
        if (W16(e, 6) == 69) W16(e, 6) = 3;
        if (W16(e, 6) == 71) {
            W16(e, 6) = 4;
            /* root page has no accept: the engine dispatches buttons parent first (0xD0E00), so the menu's A / START save events ate A
             * before the focused link row could open its page. Disable them (type -> unused); with no handler the menu (flags 9) passes
             * A to the focused row. */
            if (pg == 0) W16(e, 4) = 0x7FFF;
        }
    }
    j = W32(d, 0x48);                                              /* gdi refl (36 B entries, fn16 at 0) */
    if (j) {
        if (!(e = ui_clone(W32(d, 0x48 + 4), j * 36u))) return 0;
        W32(d, 0x48 + 4) = e;
        for (; j; j--, e += 36u) if (W16(e, 0) == 17) W16(e, 0) = 2;   /* our help-line dispatcher */
    }
    if (!(kids = ui_salloc(n * UI_CHILD))) return 0;
    W32(d, 0x3E0) = n;
    W32(d, 0x3E0 + 4) = kids;
    t = W32(g_tmpl_data[2], 0x3E0 + 4);                            /* template menu child 0 */
    for (i = 0; i < n; i++) ui_child(t, kids + i * UI_CHILD, ui_tagid(pk + PK_ROWS + i), (s32)(UI_ROW_Y0 + i * UI_ROW_DY));
    /* ---- screen (clone adv screen): children [menu, header, button key] */
    if (!(d = ui_clone(g_tmpl_data[1], UI_DEF))) return 0;
    g_new_data[pk + PK_SCREEN] = d;
    if (!(kids = ui_clone(W32(d, 0x3E0 + 4), 3u * UI_CHILD))) return 0;
    W32(d, 0x3E0 + 4) = kids;
    W32(kids, 0x0C) = ui_tagid(pk + PK_MENU);
    W32(kids, UI_CHILD + 0x0C) = ui_tagid(pk + PK_HEADER);
    return 1;
}

/* CLOSE GAME (#802, D-arch-328): the main menu row's 2-frame bitmap (tag 912, 256x64 DXT3) is rebuilt from the stock row lettering, no game bytes
 * in the repo. RECIPE: {source, first column, columns} in the stock frames, laid left to right from column 27 (centre ~128, the other rows);
 * source 0 = tag 912 GAME DEMOS, 1 = tag 277 CAMPAIGN, 2 = tag 382 MULTIPLAYER; the same columns in frame 0 (blue) and frame 1 (white + glow).
 *   C 277:46..68 | gap 912:144..145 | L 382:80..92 | gap | O 912:189..209 | gap | S 912:210..228 | gap | E 912:146..161 |
 *   word gap 912:113..125 | GAME 912:31..112 | right glow 912:113..119
 * (the gap columns are the stock D|E gap: they carry the glow between letters in frame 1). Done once per ui build, in place in the texture cache
 * slot of tag 912 (the engine's own pixels, resident once the row is shown), band by band so the sources are read before they are overwritten. */
static const u8 s_cg[12][3] = { {1,46,23}, {0,144,2}, {2,80,13}, {0,144,2}, {0,189,21}, {0,144,2}, {0,210,19}, {0,144,2}, {0,146,16},
                                {0,113,13}, {0,31,82}, {0,113,7} };
static const u16 s_cg_tag[3] = { 912, 277, 382 };

static u32 ui_e565(u32 c)                    /* RGB565 -> 0xRRGGBB */
{
    u32 r = (c >> 11) & 31u, g = (c >> 5) & 63u, b = c & 31u;
    return (((r << 3) | (r >> 2)) << 16) | (((g << 2) | (g >> 4)) << 8) | (b << 3) | (b >> 2);
}
static u32 ui_pal(u32 e0, u32 e1, u32 k)     /* DXT colour k of the block palette (always the 4 colour mode in DXT3) */
{
    u32 r = 0, s, a, b;
    if (k < 2u) return k ? e1 : e0;
    for (s = 0; s < 24u; s += 8) {
        a = (e0 >> s) & 255u;
        b = (e1 >> s) & 255u;
        r |= (((k == 2u ? 2u * a + b : a + 2u * b) / 3u) << s);
    }
    return r;
}
static u32 ui_getpx(const u8 *f, u32 x, u32 y)   /* 0xAARRGGBB of one pixel of a DXT3 frame */
{
    const u8 *b = f + (((y >> 2) << 6) + (x >> 2)) * 16u;
    u32 i = ((y & 3u) << 2) | (x & 3u);
    return (((b[i >> 1] >> ((i & 1u) << 2)) & 15u) * 17u) << 24 | ui_pal(ui_e565(W16(b, 8)), ui_e565(W16(b, 10)), (W32(b, 12) >> (i << 1)) & 3u);
}
static u32 ui_q565(u32 c) { return ((c >> 8) & 0xF800u) | ((c >> 5) & 0x07E0u) | ((c >> 3) & 0x1Fu); }
static void ui_enc(const u32 *p, u8 *o)          /* 16 pixels -> one DXT3 block: alpha exact, colours = the lightest and darkest seen, nearest index */
{
    u32 i, k, any = 0, hi = 0, lo = 0, hl = 0, ll = ~0u, l, aw0 = 0, aw1 = 0, ix = 0, e0, e1, best, d, c, s, t;
    for (i = 0; i < 16u; i++) any |= p[i] >> 24;
    for (i = 0; i < 16u; i++) {
        if (any && !(p[i] >> 24)) continue;
        l = ((p[i] >> 16) & 255u) * 3u + ((p[i] >> 8) & 255u) * 6u + (p[i] & 255u);
        if (l >= hl) { hl = l; hi = p[i]; }
        if (l < ll) { ll = l; lo = p[i]; }
    }
    W16(o, 8) = (u16)ui_q565(hi);
    W16(o, 10) = (u16)ui_q565(lo);
    e0 = ui_e565(ui_q565(hi));
    e1 = ui_e565(ui_q565(lo));
    for (i = 0; i < 16u; i++) {
        if (i < 8u) aw0 |= (p[i] >> 28) << (i * 4u); else aw1 |= (p[i] >> 28) << ((i - 8u) * 4u);
        for (best = 0, d = ~0u, k = 0; k < 4u; k++) {
            c = ui_pal(e0, e1, k);
            for (t = 0, s = 0; s < 24u; s += 8) { l = ((p[i] >> s) & 255u) - ((c >> s) & 255u); t += l * l; }
            if (t < d) { d = t; best = k; }
        }
        ix |= best << (i * 2u);
    }
    W32(o, 0) = aw0;
    W32(o, 4) = aw1;
    W32(o, 12) = ix;
}

/* the row's init event (slot 86, fn(ECX = widget, 1 stack arg) -> AL, ret 4, as ui_exit_yes): load the 3 source bitmaps through the engine's texture
 * cache (0x325C0, EAX = bitmap, stdcall(1, 1): as q_set_texture 0x80250 does, waits until resident), then compose both frames */
u32 GC_FAST ui_row_init(u32 w, u32 dummy_edx, u32 arg)
{
    u8 *src[2][3];
    u32 band[4][208];                        /* destination columns 24..231 (the lettering spans 27..228); the other blocks are empty */
    u32 t, f, by, bx, k, x, j, dx, e;
    (void)w; (void)dummy_edx; (void)arg;
    if (g_ui_inject_status != 1 && g_ui_inject_status != 6) return 1;
    if (g_cg_done) return 1;
    for (t = 0; t < 3u; t++)
        for (f = 0; f < 2u; f++) {
            u32 bm = W32(W32(W32(STK_TAG_ARRAY, 0) + s_cg_tag[t] * 32u, 0x14), 0x64) + f * 48u;
            e = bm;
            __asm__ volatile("push $1\n\tpush $1\n\tcall *%1" : "+a"(e) : "r"(0x325C0u) : "ecx", "edx", "memory", "cc");
            src[f][t] = (u8 *)W32(bm, 0x2C);
        }
    for (f = 0; f < 2u; f++)
        for (by = 0; by < 16u; by++) {
            ui_zero((u32)band, sizeof band);
            for (dx = 3, k = 0; k < 12u; k++)
                for (x = 0; x < s_cg[k][2]; x++, dx++)
                    for (j = 0; j < 4u; j++) band[j][dx] = ui_getpx(src[f][s_cg[k][0]], s_cg[k][1] + x, by * 4u + j);
            for (bx = 0; bx < 64u; bx++) {
                u32 p[16], i;
                for (i = 0; i < 16u; i++) { u32 c = bx * 4u + (i & 3u) - 24u; p[i] = c < 208u ? band[i >> 2][c] : 0; }
                ui_enc(p, src[f][0] + ((by << 6) + bx) * 16u);
            }
        }
    g_cg_done = 1;
    return 1;
}

/* CR0.WP off + cli (crash_rel.c pattern); the hook's popfd restores IF */
static inline u32 ui_wp_off(void)
{
    u32 c, t;
    __asm__ volatile("cli\n\tmovl %%cr0, %0\n\tmovl %0, %1\n\tandl $0xFFFEFFFF, %1\n\tmovl %1, %%cr0" : "=&r"(c), "=&r"(t) :: "memory");
    return c;
}
static inline void ui_wp_on(u32 c) { __asm__ volatile("movl %0, %%cr0" :: "r"(c) : "memory"); }

/* The write phase. 0 = out of scratch (the caller restores CR0 and leaves the tag array as it was). */
static u32 ui_build(u32 orig)
{
    u32 i, d, b, e, n, src, nt, t;
    u32 tref = W32(g_tmpl_data[8], 4);
    g_ui_bump = g_ui_scratch;
#ifdef SAVES_FOLDER
    g_ui_gen++;
    svs_ptr = 0;                             /* the scanner's block (sv_scan.c) is overwritten from here: xbx must not read it as a result */
#endif
    g_ui_inject_status = 5;
    /* ---- new tag array */
    if (!(nt = ui_salloc((UI_TAGS + K_TOTAL) * 32u))) return 0;
    mod_newtags = nt;
    ui_cp(nt, orig, UI_TAGS * 32u);
    /* ---- ustr per value list */
    for (i = 0; i < UI_LIST_COUNT; i++) {
        const u32 *l = mod_lists[i];
        if (!(d = ui_ustr(l + 1, l[0], tref))) return 0;
        g_new_data[K_LISTS + i] = d;
        g_new_isustr[K_LISTS + i] = 1;
    }
    /* ---- spinner def per list (clone template spinner -> list ustr); widen symmetrically around the template's centre (25): text stays
     * centred between the arrows (hdr bitmap = left arrow, ftr = right arrow) */
    for (i = 0; i < UI_LIST_COUNT; i++) {
        if (!(d = ui_clone(g_tmpl_data[5], UI_DEF))) return 0;
        W32(d, 0xEC + 0x0C) = ui_tagid(K_LISTS + i);               /* ustr dep -> this list */
        W16(d, 0x12E) = 0;
        W16(d, 0x24 + 2) = (u16)UI_SPIN_L;
        W16(d, 0x24 + 6) = UI_SPIN_R;
        W16(d, 0x174 + 2) = (u16)(UI_SPIN_L - 8);
        W16(d, 0x174 + 6) = (u16)(UI_SPIN_L - 2);
        W16(d, 0x17C + 2) = UI_SPIN_R;
        W16(d, 0x17C + 6) = UI_SPIN_R + 6;
        g_new_data[K_SPINS + i] = d;
    }
    /* ---- pages */
    for (i = 0; i < UI_PAGE_COUNT; i++) if (!ui_page(i)) return 0;
    /* ---- item (clone color item): string 5, bounds = save's, events -> screen */
    if (!(b = ui_clone(g_tmpl_data[0], UI_DEF))) return 0;
    g_new_data[K_ITEM] = b;
    W16(b, 0x12E) = 5;
    src = g_tmpl_data[7];                                          /* save item def (still original) */
    W32(b, 0x24) = W32(src, 0x24);
    W32(b, 0x28) = W32(src, 0x28);
    n = W32(b, 0x54);
    if (!(e = ui_clone(W32(b, 0x54 + 4), n * UI_EVENT))) return 0;
    W32(b, 0x54 + 4) = e;
    for (; n; n--, e += UI_EVENT) W32(e, 8 + 0x0C) = ui_tagid(K_PAGES + PK_SCREEN);   /* -> root page screen */
    /* ---- EXIT GAME confirm (#802): clones of the delete-profile confirm (modal -> box -> text box -> our ustr); YES (A, START: event fn 76) runs fn 87 */
    d = (u32)s_exit_q;
    if (!(d = ui_ustr(&d, 1u, tref))) return 0;
    g_new_data[K_XUSTR] = d;
    g_new_isustr[K_XUSTR] = 1;
    if (!(d = ui_clone(g_tmpl_data[TX_TEXT], UI_DEF))) return 0;
    W32(d, 0xEC + 0x0C) = ui_tagid(K_XUSTR);
    W16(d, 0x12E) = 0;
    g_new_data[K_XTEXT] = d;
    if (!(d = ui_clone(g_tmpl_data[TX_BOX], UI_DEF))) return 0;       /* children [text box, buttons, header]: the first is ours */
    if (!(e = ui_clone(W32(d, 0x3E0 + 4), 3u * UI_CHILD))) return 0;
    W32(d, 0x3E0 + 4) = e;
    W32(e, 0x0C) = ui_tagid(K_XTEXT);
    g_new_data[K_XBOX] = d;
    if (!(d = ui_clone(g_tmpl_data[TX_MODAL], UI_DEF))) return 0;     /* child [box]; events: A / START fn 76 -> 87, B / BACK fn 78 stay (cancel) */
    if (!(e = ui_clone(W32(d, 0x3E0 + 4), UI_CHILD))) return 0;
    W32(d, 0x3E0 + 4) = e;
    W32(e, 0x0C) = ui_tagid(K_XBOX);
    n = W32(d, 0x54);
    if (!(e = ui_clone(W32(d, 0x54 + 4), n * UI_EVENT))) return 0;
    W32(d, 0x54 + 4) = e;
    for (; n; n--, e += UI_EVENT) if (W16(e, 6) == 76) W16(e, 6) = UI_EVT_DEMOS;
    g_new_data[K_XMODAL] = d;
    /* ---- append tag entries */
    for (i = 0; i < K_TOTAL; i++) {
        d = nt + (UI_TAGS + i) * 32u;
        ui_cp(d, orig + (g_new_isustr[i] ? UI_TI_USTR : UI_TI_ITEM) * 32u, 32u);
        W32(d, 0x0C) = ui_tagid(i);
        W32(d, 0x10) = (u32)n_newtag;
        W32(d, 0x14) = g_new_data[i];
    }
    /* ---- patch existing ui.map tags: profile_edit_options: 6 strings [0..4, MOD OPTIONS] */
    b = g_tmpl_data[8];
    if (!(d = ui_salloc(6u * 20u))) return 0;
    ui_cp(d, W32(b, 4), 5u * 20u);                                 /* refs 0..4 */
    ui_cp(d + 100u, d + 80u, 20u);                                 /* ref 5 = copy of 4 */
    W32(d, 100 + 12) = (u32)s_item;
    W32(d, 100) = 24;                                              /* 'MOD OPTIONS' + 0 = 12 chars */
    W32(d, 100 + 8) = 0;
    W32(b, 0) = 6;
    W32(b, 4) = d;
    /* profile_edit_descriptions: [0, 1, 2, 3, MOD, 4] */
    b = g_tmpl_data[9];
    if (!(d = ui_salloc(6u * 20u))) return 0;
    src = W32(b, 4);
    ui_cp(d, src, 4u * 20u);                                       /* 0..3 */
    ui_cp(d + 80u, src + 80u, 20u);                                /* 4 = copy of old 4 (patched below) */
    ui_cp(d + 100u, src + 80u, 20u);                               /* 5 = old 4 (save) */
    W32(d, 80 + 12) = (u32)s_item_desc;
    W32(d, 80) = ui_wbytes(s_item_desc);
    W32(d, 80 + 8) = 0;
    W32(b, 0) = 6;
    W32(b, 4) = d;
    /* profile_edit_select_list: children [0, 1, 2, 3, MOD, save], gdi 15 -> 2 */
    g_edit_list_tag = W32(orig + UI_TI_LIST * 32u, 0x0C);          /* gdi 2 dispatch (edit list vs mod menus) */
    b = g_tmpl_data[6];
    if (!(d = ui_salloc(6u * UI_CHILD))) return 0;
    src = W32(b, 0x3E0 + 4);
    ui_cp(d, src, 4u * UI_CHILD);
    ui_cp(d + 4u * UI_CHILD, src + 3u * UI_CHILD, UI_CHILD);       /* template = color ref */
    ui_cp(d + 5u * UI_CHILD, src + 4u * UI_CHILD, UI_CHILD);       /* save ref */
    W32(d, 4 * UI_CHILD + 0x0C) = ui_tagid(K_ITEM);
    W32(b, 0x3E0) = 6;
    W32(b, 0x3E0 + 4) = d;
    t = W32(b, 0x48 + 4);                                          /* gdi array */
    if (W32(b, 0x48)) W16(t, 0) = 2;
    /* save item: move down one row (33 px) */
    b = g_tmpl_data[7];
    W16(b, 0x24) += 33;
    W16(b, 0x28) += 33;
    /* separator line (profile_edit_screen child 7 'blueline', v = 220): down 33 */
    b = g_tmpl_data[10];
    if (W32(b, 0x3E0) >= 8) {
        t = W32(b, 0x3E0 + 4) + 7u * UI_CHILD;
        if (W32(t, 0x0C) == UI_BLUELINE) W16(t, 0x36) += 33;
    }
    /* ---- GAME DEMOS -> EXIT GAME (#802, D-arch-284): the row's text (ref 4 of main_menu_options, 22 B in place), the row always shown (its init
     * event, fn 86, hid it without the XDemos folder: no longer run) and A / START open our confirm modal instead of the demos wait screen
     * (flags 0x88 -> 0x08: open the dependency, no fn). Slot 87 of the event table, only the demos row ran it, becomes the YES action. */
    b = g_tmpl_data[TX_ITEM];                                      /* the row keeps its bitmap (tag 912, the stock 2-frame swap on focus): CLOSE GAME, */
    e = W32(b, 0x54 + 4);                                          /* composed in place by ui_row_init (event 0, fn 86, now ours) */
    for (i = 1; i < 3u; i++) {
        W32(e, i * UI_EVENT) = 8;
        W32(e, i * UI_EVENT + 8 + 0x0C) = ui_tagid(K_XMODAL);
    }
    g_cg_done = 0;
    if (W32(UI_EVT_TABLE, UI_EVT_DEMOS * 4u) == 0x000CA020u) W32(UI_EVT_TABLE, UI_EVT_DEMOS * 4u) = (u32)ui_exit_yes;
    if (W32(UI_EVT_TABLE, UI_EVT_HIDE * 4u) == 0x000CBDE0u) W32(UI_EVT_TABLE, UI_EVT_HIDE * 4u) = (u32)ui_row_init;
    /* ---- go live: new tag array + count */
    W32(STK_TAG_ARRAY, 0) = nt;
    W32(W32(STK_TAG_HEADER, 0), 0x0C) = UI_TAGS + K_TOTAL;
    g_ui_inject_status = 1;
    return 1;
}

/* Runs after every map load (the hook in 20_menu.asm: pushad / pushfd around the call); acts on ui.map only. */
void ui_inject(void)
{
    u32 hdr, cnt, orig, i, c;
    g_ui_inject_status = 2;
    if (!g_ui_scratch) return;
    hdr = W32(STK_TAG_HEADER, 0);
    if (!hdr) return;
    g_ui_inject_status = 3;
    cnt = W32(hdr, 0x0C);
    if (ud_wait && cnt != UI_TAGS && cnt != UI_TAGS + K_TOTAL) ud_loaded();   /* #786: a level loaded since the faster disk mode was applied */
    if (cnt == UI_TAGS + K_TOTAL) {                 /* tag data still carries our edits (map not re-read) but the engine reset the tag array global */
        if (!mod_newtags) return;
        W32(STK_TAG_ARRAY, 0) = mod_newtags;
        g_ui_inject_status = 6;
        return;
    }
    if (cnt != UI_TAGS) return;                     /* not ui.map (or unexpected build) */
    orig = W32(STK_TAG_ARRAY, 0);
    g_ui_inject_status = 4;                         /* verify templates + scenario name, collect data ptrs */
    for (i = 0; mod_tmpl_check[i].index != 0xFFFFFFFFu; i++) {
        u32 e = orig + mod_tmpl_check[i].index * 32u;
        const char *a = (const char *)W32(e, 0x10), *b = mod_tmpl_check[i].name;
        if (b) {                                    /* a template with no name is reached through a named one (the EXIT GAME box and text box, #802) */
            while (*a == *b && *a) { a++; b++; }
            if (*a != *b) return;
        }
        g_tmpl_data[i] = W32(e, 0x14);
    }
    c = ui_wp_off();                                /* writes to tag memory follow */
    ui_build(orig);
    ui_wp_on(c);
}

/* Boot (kernel_init, after the kernel exports resolve): the scratch block for the injection. Keep clear of Halo's fixed tag region (phys
 * 0x3A6000-0x19A6000). */
void ui_boot(void)
{
    g_ui_scratch = MEM_KALLOC(UI_SCRATCH, 0x01A00000u, 0x03FFFFFFu, 0x1000u, 4u);
}

#pragma GCC pop_options
