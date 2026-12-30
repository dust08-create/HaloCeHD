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
#include "memory.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define UI_TAGS         983u            /* tags of ui.map (UI_TAG_COUNT) */
#define UI_SCRATCH      0x40000u        /* the scratch block (256 KB: injected tags + >=16 KB tail for sv_scan/sv_imp) */
#define UI_HELP_POOL    32768u          /* stock-zlib 1.1.3 bump pool: hufts (~11.5 KB) + 4 KB window (wbits -12) + states (>16 KB) */
#define UI_HELP_ALIGN   ((UI_HELP_LEN + 3u) & ~3u)                    /* inflated help text at the very top of scratch (pool lies below it and dies on inflateEnd) */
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
_Static_assert(K_TOTAL == 195, "K_TOTAL: the new-tag count");
_Static_assert(UI_PAGE_MAXR == 7 && UI_LIST_COUNT == 15 && UI_PAGE_COUNT == 8, "the page / list counts the numbering above is built from");

/* the state: the scratch block and its bump pointer, the template data pointers, the data pointer and kind of every new tag, the menu tag
 * per page (the asm dispatch), the first help string per page row (6 per page) and the edit list's tag id */
u32 g_ui_scratch, g_ui_bump;                 /* base of the UI_SCRATCH block (alloc at boot), bump pointer */
#ifdef SAVES_FOLDER
extern u32 svs_ptr;                          /* sv_scan.c */
u32 g_ui_gen;                              /* counts ui_build runs: the unused tail of the block is only free until the next one (sv_scan.c keeps its work block there; #857) */
#endif
u32 g_ui_inject_status;                      /* 0 never, 1 ok, 2+ = fail reason (debug) */
static u32 g_tmpl_data[17];                  /* data ptrs of the templates (mod_tmpl_check order: 13 incl. the scenario, then the 4 LEAVE GAME ones, #802/#897) */
#define TX_MODAL 13u                         /* the LEAVE GAME templates' indexes in g_tmpl_data */
#define TX_BOX   14u
#define TX_TEXT  15u
#define TX_ITEM  16u
#define UI_EVT_TABLE 0x209030u               /* ui_event_function_table (re/names.tsv), 102 ptrs */
#define UI_EVT_DEMOS 87u                     /* its slot 87 = 0xCA020: sets the "launch the demos" flag (the main loop calls q_launch_demos 0xD6050) */
static const char s_exit_q[] __attribute__((aligned(2))) = "Are you sure you wish\r\nto leave the game? The\r\nconsole will restart.";
u32 GC_FAST ui_exit_yes(u32 w, u32 dummy_edx, u32 arg);   /* ui_menu.c */
static u32 g_new_data[K_TOTAL] UI_A4;        /* data ptr per new tag k */
static u8 g_new_isustr[K_TOTAL];             /* 1 = a ustr tag (the entry template differs) */
u32 g_page_menu_tag[UI_PAGE_COUNT];          /* menu tag id per page (init / save / help dispatch) */
u16 g_help_base[UI_PAGE_COUNT * UI_PAGE_MAXR] UI_A2;   /* first help string per page row */
u32 g_edit_list_tag;
static u32 mod_newtags;                      /* the copy of the tag array (983 + K_TOTAL entries) */
static u16 *g_sv_status_buf;                 /* mutable UTF-16 status buffer (128 wchars in g_ui_scratch) */
static u32 g_sv_help_refs;                   /* writable address of O_SVIMP_DRV's 2 ping-pong ustr refs in g_ui_scratch */
static struct sv_ui_state { u32 gen, last_key; u8 drv, prev, touched, ping; } *g_sv_ui;
_Static_assert(sizeof(g_new_data) == 780, "g_new_data: 4 B per new tag");
_Static_assert(sizeof(g_help_base) == 112 && sizeof(g_page_menu_tag) == 32, "help_base 56 words, page_menu_tag 8");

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
    if (e > g_ui_scratch + UI_SCRATCH - UI_HELP_ALIGN) return 0;     /* top UI_HELP_ALIGN holds inflated help during ui_build; zlib pool is already dead */
    g_ui_bump = e;
    ui_zero(p, n);
    return p;
}
static u32 ui_clone(u32 s, u32 n) { u32 p = ui_salloc(n); if (p) ui_cp(p, s, n); return p; }


/* ---- help text inflate (#55 pay-for): ui_opts.c packs the 68 help strings as one raw-DEFLATE blob (ui_help_z); inflate it once per
 * ui_build with Halo's statically linked zlib 1.1.3, the same register ABI src/dev/ui_bake.c proves at boot (re/names.tsv rows
 * 0x00173A40 inflateInit2_ / 0x00173610 inflate / 0x00173A00 inflateEnd, 56 B z_stream, fastcall zalloc/zfree). The output and the
 * zalloc pool live in the UI_HELP_RESERVE at the top of g_ui_scratch, so every bump allocation below keeps its old address and the
 * reserve is dead tail again once the build returns (sv_scan/sv_imp reuse it). Help tables hold u16 offsets into g_help. A failed
 * inflate fails the build (status 5) before any tag is written. Integer-only, once per ui.map load. SIMD: rejected (cold path). */
static const char *g_help;                  /* inflated help blob, valid during ui_build */
struct ui_zstream {
    const u8 *next_in; u32 avail_in, total_in;
    u8 *next_out; u32 avail_out, total_out;
    const char *msg; void *state;
    void *(__attribute__((fastcall)) *zalloc)(void *, u32, u32);
    void (__attribute__((fastcall)) *zfree)(void *, void *);
    void *opaque; s32 data_type; u32 adler, reserved;
};
_Static_assert(sizeof(struct ui_zstream) == 56, "zlib 1.1.3 z_stream is 56 bytes (ui_bake.c)");
struct ui_zpool { u8 *p, *end; };
static void *__attribute__((fastcall)) ui_zalloc(void *opaque, u32 items, u32 size)
{
    struct ui_zpool *pool = (struct ui_zpool *)opaque;
    u32 n = (items * size + 7u) & ~7u, i;
    u8 *p = pool->p;
    if (!items || (size && items > 0xFFFFFFF0u / size) || p + n > pool->end || p + n < p) return 0;
    pool->p = p + n;
    for (i = 0; i < n; i++) p[i] = 0;
    return p;
}
static void __attribute__((fastcall)) ui_zfree(void *opaque, void *ptr) { (void)opaque; (void)ptr; }   /* bump pool: reset per build */
static s32 ui_zinit(struct ui_zstream *strm, s32 wbits, const char *ver)
{
    u32 eax_v = (u32)ver, ecx_v = (u32)wbits, esi_v = (u32)strm;
    __asm__ volatile("pushl $56\n\tmovl $0x00173A40, %%edx\n\tcall *%%edx"
                     : "+a"(eax_v), "+c"(ecx_v), "+S"(esi_v) :: "edx", "memory", "cc");
    return (s32)eax_v;
}
static s32 ui_zinflate(struct ui_zstream *strm)
{
    u32 eax_v = (u32)strm, edx_v = 0;       /* flush = Z_NO_FLUSH */
    __asm__ volatile("movl $0x00173610, %%ecx\n\tcall *%%ecx"
                     : "+a"(eax_v), "+d"(edx_v) :: "ecx", "memory", "cc");
    return (s32)eax_v;
}
static s32 ui_zend(struct ui_zstream *strm)
{
    u32 eax_v = (u32)strm;
    __asm__ volatile("movl $0x00173A00, %%ecx\n\tcall *%%ecx"
                     : "+a"(eax_v) :: "ecx", "edx", "memory", "cc");
    return (s32)eax_v;
}
static u32 ui_help_inflate(void)
{
    static const char ver[] = "1.1.3";
    struct ui_zpool pool;
    struct ui_zstream s;
    u8 *out = (u8 *)(g_ui_scratch + UI_SCRATCH - UI_HELP_ALIGN), *b = (u8 *)&s;
    u32 i, ok;
    pool.p = out - UI_HELP_POOL;
    pool.end = out;
    for (i = 0; i < sizeof s; i++) b[i] = 0;
    s.zalloc = ui_zalloc; s.zfree = ui_zfree; s.opaque = &pool;
    s.next_in = ui_help_z; s.avail_in = sizeof ui_help_z;
    s.next_out = out; s.avail_out = UI_HELP_LEN;
    if (ui_zinit(&s, -12, ver)) return 0;
    ok = ui_zinflate(&s) == 1 && s.total_out == UI_HELP_LEN && !s.avail_out && !s.avail_in;   /* 1 = Z_STREAM_END */
    if (ui_zend(&s)) ok = 0;
    if (ok) g_help = (const char *)out;
    return ok;
}

static u32 ui_wbytes(const u16 *s) { u32 n = 2; while (*s++) n += 2; return n; }   /* bytes incl. the terminator */

/* point the 20 B string ref e at a: {bytes incl. the terminator, 0, ptr} at +0 / +8 / +12 (the rest stays the template's) */
static void ui_ref(u32 e, u32 a, u32 nb) { W32(e, 0) = nb; W32(e, 8) = 0; W32(e, 12) = a; }

/* widen an ASCII string into g_ui_scratch as UTF-16LE (NUL terminated) and point the string ref e at it; 0 on overflow (e untouched) */
static u32 ui_widen(const char *a, u32 e)
{
    u32 n = 0, p; u16 *w;
    while (a[n]) n++;
    n = (n + 1u) * 2u;
    if (!(p = ui_salloc(n))) return 0;
    w = (u16 *)p;
    while (*a) *w++ = (u16)(u8)*a++;
    *w = 0;
    ui_ref(e, p, n);
    return p;
}

/* new tag k: a ustr from n string pointers (ASCII, widened into g_ui_scratch; g_sv_status_buf is already UTF-16LE), refs copied from the profile
 * edit options' first string ref (the ustr template). Its data pointer, 0 on overflow (then nothing is recorded for k). */
static u32 ui_ustr(const u32 *s, u32 n, u32 k)
{
    u32 p = ui_salloc(n * 20u + 12u), e, i, ref = W32(g_tmpl_data[8], 4);
    if (!p) return 0;
    W32(p, 0) = n;
    W32(p, 4) = p + 12u;
    for (i = 0; i < n; i++) {
        e = p + 12u + i * 20u;
        ui_cp(e, ref, 20u);
        if (s[i] == (u32)g_sv_status_buf) ui_ref(e, s[i], ui_wbytes((const u16 *)s[i]));
        else if (!ui_widen((const char *)s[i], e)) return 0;
    }
    g_new_data[k] = p;
    g_new_isustr[k] = 1;
    return p;
}

/* new tag k: a clone of the text template tmpl showing string idx of new ustr tag u. 0 on overflow */
static u32 ui_text(u32 k, u32 tmpl, u32 u, u32 idx)
{
    u32 d = ui_clone(tmpl, UI_DEF);
    if (!d) return 0;
    W32(d, 0xEC + 0x0C) = ui_tagid(u);
    W16(d, 0x12E) = (u16)idx;
    g_new_data[k] = d;
    return d;
}

/* a child ref copied from the template, its dependency id set, and its v offset when dy != -1 */
static void ui_child(u32 src, u32 dst, u32 id, s32 dy)
{
    ui_cp(dst, src, UI_CHILD);
    W32(dst, 0x0C) = id;
    if (dy != -1) W16(dst, 0x36) = (u16)dy;
}

static __attribute__((noinline)) u32 ui_row_label(u32 v) { return (v & 0x8000u) ? (u32)mod_pages[v & 0xFFu].title : (v & 0x4000u) ? (u32)mod_acts[v & 0xFFu].label : (u32)mod_options[v].label; }

/* one page: main ustr, help ustr + help box, labels + rows, header, menu, screen (inside ui_inject, WP off). 0 = out of scratch */
static u32 ui_page(u32 pg)
{
    const struct ui_page *page = &mod_pages[pg];
    u32 pk = K_PAGES + pg * PAGE_K, n = page->rows_n, i, j, t, d, e, row, kids, *s, *hp;
    g_page_menu_tag[pg] = ui_tagid(pk + PK_MENU);
    /* ---- main ustr [title, row labels...] */
    if (!(s = (u32 *)ui_salloc((1u + UI_PAGE_MAXR) * 4u))) return 0;
    s[0] = (u32)page->title;
    for (i = 0; i < n; i++) s[1 + i] = ui_row_label(page->row[i]);
    if (!ui_ustr(s, n + 1u, pk + PK_USTR_MAIN)) return 0;
    /* ---- help strings: option rows -> per-value help, link / action rows -> 1 string */
    if (!(hp = s = (u32 *)ui_salloc(64u * 4u))) return 0;
    for (i = t = 0; i < n; i++) {
        u32 v = page->row[i];
        g_help_base[pg * UI_PAGE_MAXR + i] = (u16)t;
        if (v & 0x8000u) { *s++ = (u32)(g_help + mod_pages[v & 0xFFu].link_help); t++; }
        else if (v & 0x4000u) { *s++ = (u32)(g_help + mod_acts[v & 0xFFu].help); t++; }
        else {
            const struct ui_opt *o = &mod_options[v];
            u32 cnt = mod_lists[o->list][0];
            if (v == O_DISK) cnt = UD_HELP_N;                      /* DISK SPEED: one string per value, then one per state (diskmode.h) */
            else if (v == O_SVIMP_DRV) cnt = 2u;                   /* SAVE IMPORT: two ping-pong refs pointing at mutable g_sv_status_buf */
            for (j = 0; j < cnt; j++) *s++ = v == O_SVIMP_DRV ? (u32)g_sv_status_buf : (u32)(g_help + o->help[j]);
            t += cnt;
        }
    }
    if (!(d = ui_ustr(hp, t, pk + PK_USTR_HELP))) return 0;
    if (pg == 5u) g_sv_help_refs = d + 12u + g_help_base[pg * UI_PAGE_MAXR] * 20u;
    /* help text box: clone advanced_controls_help -> this page's help ustr */
    if (!ui_text(pk + PK_HELP_DEF, g_tmpl_data[11], pk + PK_USTR_HELP, 0)) return 0;
    /* ---- per row: label + row */
    for (i = 0; i < n; i++) {
        u32 v = page->row[i];
        if (!ui_text(pk + PK_LABELS + i, g_tmpl_data[4], pk + PK_USTR_MAIN, i + 1u)) return 0;   /* label (clone label tmpl) -> main ustr, string idx row + 1 */
        if (!(row = ui_clone(g_tmpl_data[3], UI_DEF))) return 0;   /* row (clone row tmpl) */
        g_new_data[pk + PK_ROWS + i] = row;
        t = W32(g_tmpl_data[3], 0x3E0 + 4);                        /* template row children */
        if (!(v & 0xC000u)) {                                      /* option row: children [label, spinner(list)] */
            if (!(kids = ui_salloc(2u * UI_CHILD))) return 0;
            W32(row, 0x3E0) = 2;
            W32(row, 0x3E0 + 4) = kids;
            ui_child(t, kids, ui_tagid(pk + PK_LABELS + i), -1);
            ui_child(t + UI_CHILD, kids + UI_CHILD, ui_tagid(mod_options[v].list + K_SPINS), -1);
        } else {                                                   /* link or action row: children [label] only (no spinner) */
            if (!(kids = ui_salloc(UI_CHILD))) return 0;
            W32(row, 0x3E0) = 1;
            W32(row, 0x3E0 + 4) = kids;
            ui_child(t, kids, ui_tagid(pk + PK_LABELS + i), -1);
            if ((v & 0x8000u) || v == UI_ACT(A_SV_RESTART)) {
                e = g_tmpl_data[0];                                /* color item def: its A / START events */
                j = W32(e, 0x54);
                W32(row, 0x54) = j;
                if (!(e = ui_clone(W32(e, 0x54 + 4), j * UI_EVENT))) return 0;
                W32(row, 0x54 + 4) = e;
                if (v & 0x8000u) {
                    t = ui_tagid(K_PAGES + (v & 0xFFu) * PAGE_K + PK_SCREEN);
                    for (; j; j--, e += UI_EVENT) W32(e, 8 + 0x0C) = t;    /* widget tag dep -> target screen */
                } else {
                    for (; j; j--, e += UI_EVENT) {                /* direct restart button: run ui_exit_yes (slot 87), no tag open */
                        W32(e, 0) = 0x80u;
                        W16(e, 6) = UI_EVT_DEMOS;
                        W32(e, 8 + 0x0C) = 0xFFFFFFFFu;
                    }
                }
            }
        }
    }
    /* ---- header (label clone, string 0) */
    if (!(d = ui_text(pk + PK_HEADER, g_tmpl_data[4], pk + PK_USTR_MAIN, 0))) return 0;
    W32(d, 0x24) = (40u << 16) | 22u;                              /* top = 22 left = 40 */
    W32(d, 0x28) = (500u << 16) | 46u;                             /* bottom = 46 right = 500 */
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
            /* root and save-import pages have link rows: the engine dispatches buttons parent first (0xD0E00), so the menu's A / START save
             * events would eat A before the focused link row could open its page. Disable them (type -> unused); with no handler the menu
             * (flags 9) passes A to the focused row, and O_SVIMP_DRV updates g_sv_ui->drv live in ui_help. */
            if (pg == 0 || pg == 5) W16(e, 4) = 0x7FFF;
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

/* CR0.WP off + cli (crash_rel.c pattern); ui_wp_on restores both CR0 and EFLAGS.IF before any post-build cleanup */
static inline u32 ui_wp_off(u32 *fl_out)
{
    u32 c, t, f;
    __asm__ volatile("pushfl\n\tpopl %2\n\tcli\n\tmovl %%cr0, %0\n\tmovl %0, %1\n\tandl $0xFFFEFFFF, %1\n\tmovl %1, %%cr0"
                     : "=&r"(c), "=&r"(t), "=&r"(f) :: "memory");
    *fl_out = f;
    return c;
}
static inline void ui_wp_on(u32 c, u32 fl)
{
    __asm__ volatile("movl %0, %%cr0\n\tpushl %1\n\tpopfl" :: "r"(c), "r"(fl) : "memory", "cc");
}

/* The write phase. 0 = out of scratch (the caller restores CR0 and leaves the tag array as it was). */
static u32 ui_build(u32 orig)
{
    u32 i, d, b, e, n, src, nt, t;
    g_ui_bump = g_ui_scratch;
#ifdef SAVES_FOLDER
    g_ui_gen++;
    svs_ptr = 0;                             /* the scanner's block (sv_scan.c) is overwritten from here: xbx must not read it as a result */
#endif
    g_ui_inject_status = 5;
    if (!ui_help_inflate()) return 0;       /* no help text: leave the tag array as it was (status 5, like out of scratch) */
    if (!(g_sv_status_buf = (u16 *)ui_salloc(128u * 2u))) return 0;
    for (i = 0; g_help[H_SV_INIT + i] && i < 127u; i++) g_sv_status_buf[i] = (u16)(u8)g_help[H_SV_INIT + i];
    g_sv_status_buf[i] = 0;
    if (!(g_sv_ui = (struct sv_ui_state *)ui_salloc(sizeof *g_sv_ui))) return 0;
    g_sv_ui->prev = 0xFFu;
    g_sv_ui->last_key = 0xFFFFFFFFu;
    /* ---- new tag array */
    if (!(nt = ui_salloc((UI_TAGS + K_TOTAL) * 32u))) return 0;
    mod_newtags = nt;
    ui_cp(nt, orig, UI_TAGS * 32u);
    /* ---- ustr per value list */
    for (i = 0; i < UI_LIST_COUNT; i++) {
        const u32 *l = mod_lists[i];
        if (!ui_ustr(l + 1, l[0], K_LISTS + i)) return 0;
    }
    /* ---- spinner def per list (clone template spinner -> list ustr); widen symmetrically around the template's centre (25): text stays
     * centred between the arrows (hdr bitmap = left arrow, ftr = right arrow) */
    for (i = 0; i < UI_LIST_COUNT; i++) {
        if (!(d = ui_text(K_SPINS + i, g_tmpl_data[5], K_LISTS + i, 0))) return 0;   /* ustr dep -> this list */
        W16(d, 0x24 + 2) = (u16)UI_SPIN_L;
        W16(d, 0x24 + 6) = UI_SPIN_R;
        W16(d, 0x174 + 2) = (u16)(UI_SPIN_L - 8);
        W16(d, 0x174 + 6) = (u16)(UI_SPIN_L - 2);
        W16(d, 0x17C + 2) = UI_SPIN_R;
        W16(d, 0x17C + 6) = UI_SPIN_R + 6;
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
    if (!ui_ustr(&d, 1u, K_XUSTR)) return 0;
    if (!ui_text(K_XTEXT, g_tmpl_data[TX_TEXT], K_XUSTR, 0)) return 0;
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
    if (!ui_widen(s_item, d + 100u)) return 0;
    W32(b, 0) = 6;
    W32(b, 4) = d;
    /* profile_edit_descriptions: [0, 1, 2, 3, MOD, 4] */
    b = g_tmpl_data[9];
    if (!(d = ui_salloc(6u * 20u))) return 0;
    src = W32(b, 4);
    ui_cp(d, src, 4u * 20u);                                       /* 0..3 */
    ui_cp(d + 80u, src + 80u, 20u);                                /* 4 = copy of old 4 (patched below) */
    ui_cp(d + 100u, src + 80u, 20u);                               /* 5 = old 4 (save) */
    if (!ui_widen(s_item_desc, d + 80u)) return 0;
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
    /* ---- GAME DEMOS -> LEAVE GAME (#802/#897, D-arch-284): H7BOOT bakes "LEAVE GAME" into Z:\cache002.map's menu_game_demos bitmap,
     * so the row keeps its stock bitmap natively; keep the row always shown (clear init event flag 0x80) and point A / START at our confirm modal.
     * Slot 87 of the event table, only the demos row ran it, becomes the YES action. */
    b = g_tmpl_data[TX_ITEM];
    e = W32(b, 0x54 + 4);
    W32(e, 0) &= ~0x80u;
    for (i = 1; i < 3u; i++) {
        W32(e, i * UI_EVENT) = 8;
        W32(e, i * UI_EVENT + 8 + 0x0C) = ui_tagid(K_XMODAL);
    }
    if (W32(UI_EVT_TABLE, UI_EVT_DEMOS * 4u) == 0x000CA020u) W32(UI_EVT_TABLE, UI_EVT_DEMOS * 4u) = (u32)ui_exit_yes;
    /* ---- go live: new tag array + count */
    W32(STK_TAG_ARRAY, 0) = nt;
    W32(W32(STK_TAG_HEADER, 0), 0x0C) = UI_TAGS + K_TOTAL;
    g_ui_inject_status = 1;
    return 1;
}

/* Runs after every map load (the hook in 20_menu.asm: pushad / pushfd around the call); acts on ui.map only.
 * #1380 Wave A: g_ui_scratch is lifecycle-gated CONTINUOUS (0 -> 256 KB) via src/memory.c (0 B at boot and during all gameplay). */
#define MEM_OWN_UI_SCRATCH 0x4101u
static mem_handle_t g_ui_scratch_h;
static const mem_contract_t k_ui_scratch_c = {
    .req = {
        .owner_id     = MEM_OWN_UI_SCRATCH,
        .align        = 0x1000u,
        .min_bytes    = 0u,
        .target_bytes = UI_SCRATCH,
        .max_bytes    = UI_SCRATCH,
        .flags        = 90u,
        .lifetime     = (uint8_t)MEM_LIFE_PERM,
        .mem_class    = (uint8_t)MEM_CLASS_CPU,
        .oom_policy   = (uint8_t)MEM_OOM_REFUSE,
        .reserved     = 0u,
    },
    .step_bytes = 0u,
    .profile    = (uint8_t)MEM_PROFILE_CONTINUOUS,
    .zone       = (uint8_t)MEM_ZONE_GENERAL,
    .reserved   = 0u,
};
MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_PERM, 0u, UI_SCRATCH, UI_SCRATCH, 0u, 90u);

static void ui_scratch_release(void)
{
    if (g_ui_scratch_h.id) mem_release(&g_ui_scratch_h);
    g_ui_scratch = 0u;
    g_ui_bump = 0u;
    mod_newtags = 0u;
    g_sv_status_buf = 0;
    g_sv_help_refs = 0u;
    g_sv_ui = 0;
#ifdef SAVES_FOLDER
    svs_ptr = 0u;
#endif
}

static u32 ui_scratch_acquire(void)
{
    if (g_ui_scratch_h.id) {
        if (mem_pending_shrink(&g_ui_scratch_h)) {
            ui_scratch_release();
        } else if (mem_ensure(&g_ui_scratch_h, UI_SCRATCH) == (u32)MEM_ST_GRANTED &&
                   g_ui_scratch_h.granted_bytes >= UI_SCRATCH && g_ui_scratch_h.base_addr) {
            g_ui_scratch = g_ui_scratch_h.base_addr;
            return g_ui_scratch;
        } else {
            ui_scratch_release();
        }
    }
    if (mem_acquire(&k_ui_scratch_c, &g_ui_scratch_h) != (u32)MEM_ST_GRANTED || !g_ui_scratch_h.base_addr) {
        g_ui_scratch = 0u;
        return 0u;
    }
    g_ui_scratch = g_ui_scratch_h.base_addr;
    return g_ui_scratch;
}

void ui_inject(void)
{
    u32 hdr, cnt, orig, i, c, fl;
    g_ui_inject_status = 2;
    hdr = W32(STK_TAG_HEADER, 0);
    if (!hdr) return;
    g_ui_inject_status = 3;
    cnt = W32(hdr, 0x0C);
    if (cnt != UI_TAGS && cnt != UI_TAGS + K_TOTAL) {
        if (ud_wait) ud_loaded();                   /* #786: a level loaded since the faster disk mode was applied */
        ui_scratch_release();                       /* #1380 Wave A: 0 B resident during all gameplay maps */
        return;
    }
    if (cnt == UI_TAGS + K_TOTAL) {                 /* tag data still carries our edits (map not re-read) but the engine reset the tag array global */
        if (!mod_newtags || !g_ui_scratch) return;
        W32(STK_TAG_ARRAY, 0) = mod_newtags;
        g_ui_inject_status = 6;
        return;
    }
    if (!ui_scratch_acquire()) {                    /* lazy acquire on ui.map load (PASSIVE_LEVEL, interrupts enabled) */
        g_ui_inject_status = 2;
        return;
    }
    orig = W32(STK_TAG_ARRAY, 0);
    g_ui_inject_status = 4;                         /* verify templates + scenario name, collect data ptrs */
    for (i = 0; mod_tmpl_check[i].index != 0xFFFFFFFFu; i++) {
        u32 e = orig + mod_tmpl_check[i].index * 32u;
        const char *a = (const char *)W32(e, 0x10), *b = mod_tmpl_check[i].name;
        if (b) {                                    /* a template with no name is reached through a named one (the EXIT GAME box and text box, #802) */
            while (*a == *b && *a) { a++; b++; }
            if (*a != *b) { ui_scratch_release(); return; }
        }
        g_tmpl_data[i] = W32(e, 0x14);
    }
    c = ui_wp_off(&fl);                             /* writes to tag memory follow */
    ui_build(orig);
    ui_wp_on(c, fl);
    if (g_ui_inject_status != 1u) ui_scratch_release();
}

/* Boot (kernel_init): defer allocation until ui.map loads (0 B boot & gameplay floor, #1380 Wave A). */
void ui_boot(void)
{
    ui_scratch_release();
}

#pragma GCC pop_options
