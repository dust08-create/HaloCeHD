/* dw_input.c - the controller input log and the dev replay (#659 design, S13 #682). TELEM and PLAYTEST builds only (D-arch-176: release carries none, 0 bytes).
 * #included by occ.c after dw_snap.c (it reads the file layer and the slot helpers of S12). Hooks, all on the game thread:
 *   dwi_pad(state, port)   the XInputGetState hook (telem_input in TELEM builds, asm dw_xin in PLAYTEST-only builds): port 0, once per read, AFTER the PC input layer, so the pad the log
 *                          holds is the pad the game saw. In replay it OVERWRITES the pad (and the frame dt) with the recorded ones.
 *   dwi_ticks(want)        asm dw_tk_hook inside game_time_update (0xFAAA6): the ticks the frame will run. Logged; in replay the LOGGED count is returned.
 *   dwi_frame()            once per governed frame (dw_frame, before dw_snap_tick): ends the frame's log record, the trail, the next-boot bundle writer, the poke commands.
 *   dwi_mark(seq)          dw_snap_cs: the rolling snapshot's RAM copy was taken: a new log segment starts (seq = the slot generation the snapshot will get).
 *
 * WHY (probe of step 1, posted on #682): a pad log alone does not replay. Three more things differ from run to run and are logged / restored: the tick count of every frame (game_time_update
 * derives it from wall time), the two RNG seeds (0x2E3648 gameplay, 0x2E364C effects: in the xbe data, outside the 0x345000 saved bytes) and the frame dt (0x2E3680, wall time: it feeds look / aim and
 * AI timing). With them a quiet scene replays bit-exact (447 of 447 frames, position and gameplay RNG); an AI-heavy scene still drifts (docs/modules/crash.md). Halo serves core_save and core_load at the
 * top of the main loop pass, BEFORE throttle and input: a segment starts at the first pad read after the copy, and a replay at the first pad read after a core_load was served (hg_coreld moved).
 *
 * The log lives in the arena (DWI_OFF_LOG, 48 KB, inside the 60 KB the sealed record reserved: it uses about 2 KB), so a crash and the quick reboot / SMC reset keep it. One stream, two markers
 * (the two snapshot generations): a segment is self-contained (the pad and dt bases are zero at its start), a snapshot older than two generations is compacted away (memmove).
 * Frame record (one per Present): byte 0 = low nibble T (0..13 ticks, 14 = a byte with the count follows, 15 = no tick pass), bit 4 pad changed (u16 mask, then the changed fields), bit 5 dt changed (u32).
 * Pad fields (mask bit: bytes): 0: buttons (0-1)   1..8: analog 0..7 (byte 2..9)   9..12: thumbs (10-11, 12-13, 14-15, 16-17). Trail: every 30 ticks one {tick, seed0, position hash, 0} (16 B).
 * Next boot, after the crash report: D:\crashes\<id>\input.bin (header DWI_B_*, the segment of the newest snapshot that still has its slot, the trail) and snap.bin (that slot's file, copied a chunk per
 * frame; the PC strips the 4 KB header page: the rest is a scene file). Replay (dev): the PC puts the bundle's input.bin as D:\replay.dwb and the payload as a scene; poke dwi_cmd 5 (load + arm), load the
 * scene: the replay starts at the first pad read after the core_load and ends at the last logged frame ("the crash frame"), comparing the trail on the way.
 *
 * Control (xbx poke, game thread): dwi_cmd: 2 replay the arena segment of snapshot seq dwi_arg (0 = the newest), armed until the next core_load   3 stop (a replay / armed replay ends, the log is reset)
 *   5 load D:\replay.dwb and arm it   dwi_opt: bit 0 restore the two seeds, bit 1 replay the frame dt (default 3)
 * Results dwi_r[]: 0 mode (DWI_M_*)  1 frames logged (newest segment)  2 replay frames done  3 log bytes used  4 markers  5 / 6 marker seqs  7 first trail mismatch (frame, 0xFFFFFFFF none)
 *   8 trail checks  9 trail mismatches  10 replay start tick  11 log overflows  12 expected end tick  13 end tick reached  14 end seed0 equal (1 yes, 0 no)  15 end position hash equal
 * dwi_b[]: the bundle writer: 0 state (DWI_BS_*)  1 error  2 chunks copied  3 snap bytes  4 ms  5 marker seq  6 slot  7 input.bin bytes
 * SIMD: none. A frame record is a handful of byte stores (an xsave and a state switch cost more than the record); the one bulk move (the compaction memmove, once per snapshot) is a rep movsb.
 *   MMX / SSE do not apply: the code is cold (one record per frame) and the bulk copies are kernel file I/O from a buffer. */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("no-tree-vectorize")
extern u32 hg_coreld;
#define DWI_M_IDLE 0u
#define DWI_M_ARMP 3u                                      /* a replay is armed: it starts at the first pad read after the next core_load */
#define DWI_M_PLAY 4u
#define DWI_M_DONE 5u                                      /* the replay consumed the last logged frame */
#define DWI_NONE   0xFFFFFFFFu
#define DWI_BS_IDLE 0u
#define DWI_BS_CHECK 1u                                    /* waiting for the first frames of the boot */
#define DWI_BS_INPUT 2u                                    /* input.bin written, snap.bin copying */
#define DWI_BS_DONE 3u
#define DWI_BS_NONE 4u                                     /* nothing owed */
#define DWI_BS_FAIL 5u
#define DWI_L(i)   (((volatile u32 *)(dw_base + DWI_OFF_LOG))[i])
#define DWI_STREAM ((u8 *)(dw_base + DWI_OFF_LOG + DWI_L_STREAM))
#define DWI_SCAP   (DWI_LOG_SIZE - DWI_L_STREAM)
/* log header words */
#define DWI_W_MAGIC 0u
#define DWI_W_VER   1u
#define DWI_W_BOOT  2u                                     /* DW_C_BOOTSEQ of the boot that owns the stream */
#define DWI_W_FLAGS 3u                                     /* bit 0 overflow: frames were lost at the end of the newest segment */
#define DWI_W_USED  4u
#define DWI_W_NMARK 5u
#define DWI_W_NTR   6u
#define DWI_W_REP   7u                                     /* DW_C_REPORTED already dealt with (bundled or given up) */
#define DWI_W_LTICK 8u                                     /* the last logged frame's state: tick, seed0, position hash */
#define DWI_W_LS0   9u
#define DWI_W_LPH   10u
#define DWI_W_MARK  16u                                    /* marker k at word 16 + 16 k: seq tick off s0 s1 trail_idx (flags | difficulty << 16) end_ph, map[32] */
_Static_assert(DWI_OFF_LOG + DWI_LOG_SIZE <= DW_OFF_FSTACK, "input log overlaps the fire stack");
_Static_assert(DW_OFF_RECORD + DW_REC_HDR + sizeof(struct dw_rec) <= DWI_OFF_LOG, "the sealed record overlaps the input log");
_Static_assert(DWI_L_STREAM <= DWI_LOG_SIZE && DWI_L_TRAIL + DWI_TRAIL_N * 16u <= DWI_L_STREAM && DWI_W_MARK + 2u * 16u <= DWI_L_TRAIL / 4u, "input log header, markers and trail overlap");
#define DWI_MW      16u
u32 dwi_cmd, dwi_opt = 3u, dwi_arg, dwi_r[16], dwi_b[8];
static u32 dwi_mode, dwi_rec, dwi_ld0, dwi_pres, dwi_pos;
/* the frame's capture */
static u8 dwi_cpad[18], dwi_rpad[18];
static u32 dwi_cdt, dwi_rdt, dwi_cticks = DWI_NONE, dwi_chas, dwi_cdt_set, dwi_nexttr, dwi_nfr;
/* replay source and state */
static const u8 *dwi_sp, *dwi_se;
static const u32 *dwi_str;                                 /* trail entries of the source */
static u32 dwi_ntrs, dwi_ti, dwi_ss0, dwi_ss1, dwi_send_tick, dwi_send_s0, dwi_send_ph;
static u8 dwi_ppad[18];
static u32 dwi_pdt, dwi_pticks = DWI_NONE, dwi_pfr;
static u8 *dwi_fb;                                         /* the dev copy of D:\replay.dwb / the bundle writer's bounce buffer */
static const u8 dwi_fo[13] = { 0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16 };
static const u8 dwi_fl[13] = { 2, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2 };

static u32 dwi_tick(void) { const u8 *g = *(const u8 *const *)0x2F8CA0; return g ? *(const u32 *)(g + 0xCu) : 0u; }
static u32 dwi_unit(void)                                  /* the player 0 unit object (0 = none): the chain pt_player0 walks, every pointer range-checked */
{
    u32 P = *(const u32 *)0x2FAD20u, A = *(const u32 *)0x2FAD28u, T = *(const u32 *)0x2FC6ACu, h, pl, u, b;
#define DWI_OK(p) ((p) >= 0x10000u && ((p) < 0x08000000u || ((p) >= 0x80000000u && (p) < 0x88000000u)))   /* the game's heap is the identity map of RAM (0x80000000 + physical) */
    if (!DWI_OK(P) || !DWI_OK(A) || !DWI_OK(T)) return 0;
    h = *(const u32 *)(P + 4u);
    if (h == 0xFFFFFFFFu) return 0;
    b = *(const u32 *)(A + 0x34u); if (!DWI_OK(b)) return 0;
    pl = b + (h & 0xFFFFu) * 0xD4u; if (!DWI_OK(pl) || *(const u16 *)pl != (u16)(h >> 16)) return 0;
    u = *(const u32 *)(pl + 0x34u); if (u == 0xFFFFFFFFu) return 0;
    b = *(const u32 *)(T + 0x34u); if (!DWI_OK(b)) return 0;
    b = *(const u32 *)(b + (u & 0xFFFFu) * 0xCu + 8u);
    return DWI_OK(b) ? b : 0u;
}
static u32 dwi_poshash(void)                               /* the state word the trail compares: the player's position bits (the unit's own timestamp-like fields are not simulation state) */
{
    u32 o = dwi_unit(), h = 0x1234567u, k;
    if (!o) return 0xDEADDEADu;
    for (k = 0; k < 3u; k++) { h = ((h << 5) | (h >> 27)) ^ *(const u32 *)(o + 0xCu + 4u * k); h *= 0x9E3779B1u; }
    return h;
}
static void dwi_mv(u8 *d, const u8 *s, u32 n)              /* memmove, forward only (d <= s) */
{
    __asm__ volatile("cld; rep movsb" : "+D"(d), "+S"(s), "+c"(n) :: "memory", "cc");
}

/* ---- #705 dev probes (TELEM / PLAYTEST only, owner D-arch-222: ONE bounded probe) ----
 * 1. The cost of the hooks: rdtsc cycles per call of dwi_pad / dwi_dt / dwi_ticks / dwi_frame, split idle (no log recording) and recording. dwi_cy[hook][state] = {sum cycles, calls, max cycles}.
 * 2. The RNG write log: dwi_cmd 6 installs a debug-register write watchpoint (DR0 = the gameplay seed 0x2E3648, 4 B) and an IDT[1] gate (asm dwi_dbg). The game's LCG is INLINED at 72 sites,
 *    so a call-site hook is out; the CPU traps after every store to the seed instead, and the handler logs the EIP after the store (the site). From the next log segment (dwi_mark) the record
 *    mode keeps one u32 per hit and the frame starts; at the replay start the compare mode checks every hit against the record in place (no second buffer) and keeps the first 8 mismatches in dwi_rp_r.
 *    dwi_cmd 7 removes it. dwi_rp_r: 0 installed, 1 record hits, 2 record frames, 3 record overflow, 4 replay hits, 5 replay frames, 6 mismatches, 7 DR7 readback, 8 gate old, 9 buffer VA,
 *    10 frame table overflow, 16.. 8 x {frame, k (hit index in the frame), expected EIP (0 = none left, 0xFFFFFFF0 = the frame's hit count differs: k = hits in the replay frame, word 4 = the recorded count), got EIP, seed now, tick}. */
u32 dwi_cy[4][2][3], dwi_rp_r[64];
#define DWI_RP_CAP 0x40000u
#define DWI_RP_FR  2048u
static u32 *dwi_rp_buf, dwi_rp_st[DWI_RP_FR + 1u], dwi_rp_mode, dwi_rp_n, dwi_rp_f, dwi_rp_c, dwi_rp_nf, dwi_rp_gate, dwi_rp_old;
static u32 dwi_tick(void);
u32 dwi_rp_stk[8][12];                                     /* the 12 stack words at the interrupted ESP of each recorded mismatch (the return addresses name the caller of the site) */
static void dwi_rp_miss(u32 k, u32 ex, u32 got, const u32 *sp)
{
    u32 i = dwi_rp_r[6]++;
    if (i < 8u) {
        u32 *e = &dwi_rp_r[16u + i * 6u], j;
        e[0] = dwi_rp_f; e[1] = k; e[2] = ex; e[3] = got; e[4] = *(const u32 *)0x2E3648u; e[5] = dwi_tick();
        for (j = 0; j < 12u; j++) dwi_rp_stk[i][j] = sp ? sp[j] : 0u;
    }
}
void __attribute__((used)) dwi_rp_hit(u32 eip, const u32 *sp)   /* from asm dwi_dbg, interrupts off, on the stack of whatever wrote the seed (sp = its ESP) */
{
    if (dwi_rp_mode == 1u) {
        dwi_rp_r[1]++;
        if (dwi_rp_n < DWI_RP_CAP) dwi_rp_buf[dwi_rp_n++] = eip; else dwi_rp_r[3]++;
    } else if (dwi_rp_mode == 2u) {
        u32 c = dwi_rp_c, end = dwi_rp_st[dwi_rp_f + 1u];
        dwi_rp_r[4]++;
        if (c < end) { if (dwi_rp_buf[c] != eip) dwi_rp_miss(c - dwi_rp_st[dwi_rp_f], dwi_rp_buf[c], eip, sp); }
        else dwi_rp_miss(c - dwi_rp_st[dwi_rp_f], 0u, eip, sp);
        dwi_rp_c = c + 1u;
    }
}
__asm__(".text\n.globl dwi_dbg\ndwi_dbg:\n"
        "    pushl %eax\n    movl %dr6, %eax\n    testb $1, %al\n    jz 9f\n"
        "    xorl %eax, %eax\n    movl %eax, %dr6\n"
        "    pushl %ecx\n    pushl %edx\n    movl 12(%esp), %eax\n    leal 24(%esp), %edx\n    pushl %edx\n    pushl %eax\n    cld\n    call dwi_rp_hit\n    addl $8, %esp\n"
        "    popl %edx\n    popl %ecx\n    popl %eax\n    iret\n"
        "9:  popl %eax\n    jmp *dwi_rp_old\n");
extern u8 dwi_dbg[];
static u8 *dwi_rp_idt1(void) { struct { u16 lim; u32 base; } __attribute__((packed)) r; __asm__ volatile("sidt %0" : "=m"(r)); return r.base ? (u8 *)r.base + 8u : 0; }
static void dwi_rp_set(u8 *e, u32 h)
{
    u32 fl;
    __asm__ volatile("pushfl\n\tpopl %0\n\tcli" : "=r"(fl) :: "memory");
    *(u16 *)e = (u16)h; *(u16 *)(e + 6) = (u16)(h >> 16);
    __asm__ volatile("pushl %0\n\tpopfl" :: "r"(fl) : "memory", "cc");
}
static void dwi_rp_dr7(u32 v) { __asm__ volatile("movl %0, %%dr0\n\tmovl %1, %%dr7" :: "r"(0x2E3648u), "r"(v) : "memory"); }
static u32 dwi_rp_install(void)                            /* 0 = ok */
{
    u8 *e; u32 old;
    if (dwi_rp_gate) return 0;
    if (!dwi_rp_buf) { u32 a = dv_contig_alloc(DWI_RP_CAP * 4u, 0, 0x7FFFFFFFu, 0x1000, 4); if (!a) return 1; dwi_rp_buf = (u32 *)a; dwi_rp_r[9] = a; }
    if (!(e = dwi_rp_idt1())) return 2;
    old = (u32)*(const u16 *)e | ((u32)*(const u16 *)(e + 6) << 16);
    if (old < 0x80010000u || old >= 0x80200000u || (*(const u32 *)(e + 4) & 0x9F00u) != 0x8E00u) return 3;   /* not the kernel's present 32-bit interrupt gate */
    dwi_rp_old = old; dwi_rp_r[8] = old; dwi_rp_mode = 0;
    dwi_rp_set(e, (u32)dwi_dbg);
    dwi_rp_gate = 1;
    dwi_rp_dr7(0xD0001u);                                   /* L0, RW0 = write, LEN0 = 4 bytes */
    { u32 v; __asm__ volatile("movl %%dr7, %0" : "=r"(v)); dwi_rp_r[7] = v; }
    dwi_rp_r[0] = 1u;
    return 0;
}
static void dwi_rp_remove(void)
{
    u8 *e = dwi_rp_idt1();
    dwi_rp_dr7(0); dwi_rp_mode = 0;
    if (dwi_rp_gate && e) dwi_rp_set(e, dwi_rp_old);
    dwi_rp_gate = 0; dwi_rp_r[0] = 0;
}
static void dwi_rp_frame(void)                             /* end of a governed frame, record or replay */
{
    if (dwi_rp_mode == 1u) {
        if (dwi_rp_f < DWI_RP_FR) { dwi_rp_f++; dwi_rp_st[dwi_rp_f] = dwi_rp_n; } else dwi_rp_r[10]++;
        dwi_rp_nf = dwi_rp_f; dwi_rp_r[2] = dwi_rp_f;
    } else if (dwi_rp_mode == 2u) {
        u32 end = dwi_rp_st[dwi_rp_f + 1u];
        if (dwi_rp_c != end) dwi_rp_miss(dwi_rp_c - dwi_rp_st[dwi_rp_f], 0xFFFFFFF0u, end - dwi_rp_st[dwi_rp_f], 0);
        dwi_rp_c = end; dwi_rp_f++; dwi_rp_r[5] = dwi_rp_f;
        if (dwi_rp_f >= dwi_rp_nf) dwi_rp_mode = 3u;
    }
}
static void dwi_rp_segment(void) { if (dwi_rp_gate) { dwi_rp_n = 0; dwi_rp_f = 0; dwi_rp_nf = 0; dwi_rp_st[0] = 0; dwi_rp_r[1] = dwi_rp_r[3] = dwi_rp_r[10] = 0; dwi_rp_mode = 1u; } }
static void dwi_rp_play(void) { u32 i; for (i = 16u; i < 64u; i++) dwi_rp_r[i] = 0; if (dwi_rp_gate && dwi_rp_nf) { dwi_rp_c = dwi_rp_st[0]; dwi_rp_f = 0; dwi_rp_r[4] = dwi_rp_r[5] = dwi_rp_r[6] = 0; dwi_rp_mode = 2u; } else dwi_rp_mode = 0; }
static inline void dwi_acc(u32 h, u32 s, u32 cy)
{
    u32 *a = dwi_cy[h][s]; a[0] += cy; a[1]++; if (cy > a[2]) a[2] = cy;
}

/* ---- the log in the arena ---- */
static u32 dwi_owed(void)                                  /* a crash this log belongs to has a report and no bundle yet */
{
    const u32 *w = (const u32 *)dw_base;
    if (!dw_base || DWI_L(DWI_W_MAGIC) != DWI_L_MAGIC) return 0;
    return DWI_L(DWI_W_REP) != w[DW_C_REPORTED / 4u] && w[DW_C_RESULT / 4u] == DW_RR_OK && w[DW_C_FIRE_BOOT / 4u] == DWI_L(DWI_W_BOOT) && DWI_L(DWI_W_NMARK);
}
static void dwi_log_reset(void)
{
    u32 i; const u32 *w = (const u32 *)dw_base;
    for (i = 0; i < DWI_L_TRAIL / 4u; i++) DWI_L(i) = 0;
    DWI_L(DWI_W_MAGIC) = DWI_L_MAGIC; DWI_L(DWI_W_VER) = 1u; DWI_L(DWI_W_BOOT) = w[DW_C_BOOTSEQ / 4u]; DWI_L(DWI_W_REP) = w[DW_C_REPORTED / 4u];
    dwi_rec = 0;
}
static void dwi_drop0(void)                                /* the older snapshot generation goes: its bytes and trail entries are compacted away */
{
    volatile u32 *m0 = &DWI_L(DWI_W_MARK), *m1 = &DWI_L(DWI_W_MARK + DWI_MW);
    u32 off = m1[2], tr = m1[5], i, used = DWI_L(DWI_W_USED), nt = DWI_L(DWI_W_NTR);
    u32 *t = (u32 *)(dw_base + DWI_OFF_LOG + DWI_L_TRAIL);
    dwi_mv(DWI_STREAM, DWI_STREAM + off, used - off);
    for (i = 0; i < (nt - tr) * 4u; i++) t[i] = t[tr * 4u + i];
    for (i = 0; i < DWI_MW; i++) m0[i] = m1[i];
    m0[2] = 0; m0[5] = 0;
    DWI_L(DWI_W_USED) = used - off; DWI_L(DWI_W_NTR) = nt - tr; DWI_L(DWI_W_NMARK) = 1u;
}
/* dwi_mark(seq): dw_snap_cs (the snapshot copy was taken in Halo's main loop, before this pass's input). seq is the generation the snapshot WILL get (sn_seq + 1): if that snapshot then fails
 * before its slot is opened, the next mark repeats the number. Harmless: dwi_bundle takes the newest marker whose slot is complete, and a marker without a finished slot never ships. */
void dwi_mark(u32 seq)
{
    volatile u32 *m; u32 k; const u8 *dm;
    if (!dw_base || dwi_mode == DWI_M_ARMP || dwi_mode == DWI_M_PLAY) return;
    if (DWI_L(DWI_W_MAGIC) != DWI_L_MAGIC || DWI_L(DWI_W_BOOT) != ((const u32 *)dw_base)[DW_C_BOOTSEQ / 4u]) {
        if (dwi_owed()) return;                            /* the crash boot's log still has to be bundled: nothing is recorded until that is done */
        dwi_log_reset();
    }
    if (dwi_owed() || dwi_b[0] == DWI_BS_INPUT) return;
    if (DWI_L(DWI_W_NMARK) >= 2u) dwi_drop0();
    m = &DWI_L(DWI_W_MARK + DWI_MW * DWI_L(DWI_W_NMARK));
    for (k = 0; k < DWI_MW; k++) m[k] = 0;
    m[0] = seq; m[1] = dwi_tick(); m[2] = DWI_L(DWI_W_USED); m[3] = *(const u32 *)0x2E3648u; m[4] = *(const u32 *)0x2E364Cu; m[5] = DWI_L(DWI_W_NTR);
    { u32 g = *(const u32 *)0x27629Cu; m[6] = (DWI_OK(g) ? (u32)*(const u16 *)(g + 0xEu) : 0xFFFFu) << 16; }   /* bits 16.. difficulty, bit 0 overflow */
    m[7] = DWI_L(DWI_W_LPH);                              /* the position hash of the last frame before this mark (= the end state of the segment before it) */
    dm = (const u8 *)0x2DE9E4u; for (k = 0; k < 31u; k++) ((volatile u8 *)(m + 8))[k] = dm[k];
    DWI_L(DWI_W_NMARK)++; DWI_L(DWI_W_FLAGS) &= ~3u;
    for (k = 0; k < 18u; k++) dwi_rpad[k] = 0;
    dwi_rdt = 0; dwi_nexttr = 0; dwi_chas = 0; dwi_cdt_set = 0; dwi_cticks = DWI_NONE; dwi_nfr = 0;
    dwi_rec = 1;
    dwi_rp_segment();
}

/* ---- the recorder: one record per Present ---- */
static void dwi_rec_frame(u32 tick, u32 s0, u32 ph)
{
    u8 rec[40]; u32 n = 1, hdr, t = dwi_cticks, used, k, mask = 0, nt;
    volatile u32 *L = &DWI_L(0);
    hdr = t == DWI_NONE ? 15u : t < 14u ? t : 14u;
    if (hdr == 14u) rec[n++] = (u8)(t > 255u ? 255u : t);
    if (dwi_chas) {
        for (k = 0; k < 13u; k++) { u32 o = dwi_fo[k], l = dwi_fl[k], d = 0, j; for (j = 0; j < l; j++) if (dwi_cpad[o + j] != dwi_rpad[o + j]) d = 1; if (d) mask |= 1u << k; }
        if (mask) {
            hdr |= 0x10u; rec[n++] = (u8)mask; rec[n++] = (u8)(mask >> 8);
            for (k = 0; k < 13u; k++) if (mask & (1u << k)) { u32 j; for (j = 0; j < dwi_fl[k]; j++) { rec[n++] = dwi_cpad[dwi_fo[k] + j]; dwi_rpad[dwi_fo[k] + j] = dwi_cpad[dwi_fo[k] + j]; } }
        }
    }
    if (dwi_cdt_set && dwi_cdt != dwi_rdt) { hdr |= 0x20u; for (k = 0; k < 4u; k++) rec[n++] = (u8)(dwi_cdt >> (8u * k)); dwi_rdt = dwi_cdt; }
    rec[0] = (u8)hdr;
    used = L[DWI_W_USED];
    if (used + n > DWI_SCAP) {                             /* full: the newest segment ends here, flagged (the bundle says the crash frame is not the last frame) */
        u32 i; L[DWI_W_FLAGS] |= 1u; dwi_r[11]++; dwi_rec = 0;
        for (i = 0; i < L[DWI_W_NMARK]; i++) L[DWI_W_MARK + DWI_MW * i + 6u] |= 1u;
        return;
    }
    for (k = 0; k < n; k++) DWI_STREAM[used + k] = rec[k];
    L[DWI_W_USED] = used + n;
    L[DWI_W_LTICK] = tick; L[DWI_W_LS0] = s0; L[DWI_W_LPH] = ph;
    dwi_nfr++;
    if (tick >= dwi_nexttr) {
        nt = L[DWI_W_NTR];
        if (nt < DWI_TRAIL_N) {
            volatile u32 *e = &L[DWI_L_TRAIL / 4u + nt * 4u];
            e[0] = tick; e[1] = s0; e[2] = ph; e[3] = 0; L[DWI_W_NTR] = nt + 1u;
        } else L[DWI_W_FLAGS] |= 2u;                       /* the shared trail is full (256 entries, both generations): the newest segment's tail has no checks; flagged in the bundle (bit 1) */
        dwi_nexttr = tick + 30u;
    }
}
/* ---- the decoder (replay) ---- */
static u32 dwi_dec(void)                                   /* the next frame record into the replay state; 0 = the segment ended (or is truncated) */
{
    const u8 *p = dwi_sp; u32 h, k;
    if (p >= dwi_se) return 0;
    h = *p++;
    if ((h & 15u) == 15u) dwi_pticks = DWI_NONE;
    else if ((h & 15u) == 14u) { if (p >= dwi_se) return 0; dwi_pticks = *p++; }
    else dwi_pticks = h & 15u;
    if (h & 0x10u) {
        u32 mask;
        if (p + 2 > dwi_se) return 0;
        mask = p[0] | (u32)p[1] << 8; p += 2;
        for (k = 0; k < 13u; k++) if (mask & (1u << k)) { u32 j; if (p + dwi_fl[k] > dwi_se) return 0; for (j = 0; j < dwi_fl[k]; j++) dwi_ppad[dwi_fo[k] + j] = *p++; }
    }
    if (h & 0x20u) { if (p + 4 > dwi_se) return 0; dwi_pdt = p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; p += 4; }
    dwi_sp = p;
    return 1;
}
static void dwi_play_start(void)
{
    u32 k;
    for (k = 0; k < 18u; k++) dwi_ppad[k] = 0;
    dwi_pdt = 0; dwi_pticks = DWI_NONE; dwi_pfr = 0; dwi_ti = 0;
    dwi_r[2] = 0; dwi_r[7] = DWI_NONE; dwi_r[8] = dwi_r[9] = 0; dwi_r[10] = dwi_tick(); dwi_r[13] = 0; dwi_r[14] = dwi_r[15] = 2u;
    if (dwi_opt & 1u) { *(volatile u32 *)0x2E3648u = dwi_ss0; *(volatile u32 *)0x2E364Cu = dwi_ss1; }
    dwi_mode = DWI_M_PLAY; dwi_r[0] = dwi_mode;
    dwi_rp_play();
    if (!dwi_dec()) { dwi_mode = DWI_M_DONE; dwi_r[0] = dwi_mode; }
}
static void dwi_dt_(void)
{
    if (dwi_mode == DWI_M_PLAY) { if ((dwi_opt & 2u) && dwi_pdt) *(volatile u32 *)0x2E3680u = dwi_pdt; return; }
    if (dwi_rec && !dwi_cdt_set) { dwi_cdt = *(const u32 *)0x2E3680u; dwi_cdt_set = 1; }
}
void dwi_dt(void)                                          /* asm dw_thr_hook: right after the frame throttle measured the frame dt */
{
    u32 s = dwi_rec != 0, t = rdtsc32();
    dwi_dt_();
    dwi_acc(1u, s, rdtsc32() - t);
}
static u32 dwi_ticks_(u32 want)
{
    if (dwi_mode == DWI_M_PLAY && dwi_pticks != DWI_NONE) return dwi_pticks;
    if (dwi_rec && dwi_mode != DWI_M_PLAY) dwi_cticks = (s32)want <= 0 ? 0u : want > 255u ? 255u : want;   /* stock tests the count with a signed jle: a negative one runs no tick; the record holds 0..255 */
    return want;
}
u32 dwi_ticks(u32 want)                                    /* asm dw_tk_hook */
{
    u32 s = dwi_rec != 0, t = rdtsc32(), r = dwi_ticks_(want);
    dwi_acc(2u, s, rdtsc32() - t);
    return r;
}
static void dwi_pad_(u8 *st, u32 port)
{
    u32 k;
    if (port) return;
    if (dwi_mode == DWI_M_ARMP) {
        if (hg_coreld == dwi_ld0) return;                  /* the load has not been served yet */
        dwi_play_start();
    }
    if (dwi_mode == DWI_M_PLAY) {
        for (k = 0; k < 18u; k++) st[4u + k] = dwi_ppad[k];
        (*(u32 *)st)++;                                    /* the packet number: 'changed' */
        return;
    }
    if (!dwi_rec) return;
    for (k = 0; k < 18u; k++) dwi_cpad[k] = st[4u + k];     /* the last read of the frame wins */
    dwi_chas = 1;
}

void dwi_pad(u8 *st, u32 port)
{
    u32 s = dwi_rec != 0, t = rdtsc32();
    dwi_pad_(st, port);
    if (!port) dwi_acc(0u, s, rdtsc32() - t);
}

/* ---- the next-boot bundle (D:\crashes\<id>\input.bin + snap.bin) ---- */
static void *dwi_bsrc, *dwi_bdst;
static u32 dwi_boff, dwi_bt0, dwi_bslot, dwi_blay;
static char dwi_bid[16];
static void dwi_bfail(u32 e)
{
    if (dwi_bsrc) { fx_close(dwi_bsrc); dwi_bsrc = 0; }
    if (dwi_bdst) { fx_unlink(dwi_bdst); fx_close(dwi_bdst); dwi_bdst = 0; }
    dwi_b[1] = e; dwi_b[0] = DWI_BS_FAIL; DWI_L(DWI_W_REP) = ((const u32 *)dw_base)[DW_C_REPORTED / 4u];   /* never retried */
}
static u32 dwi_bwrite(const char *name, const u8 *p, u32 n)     /* temp + rename in the crash folder: 1 = ok */
{
    void *h; u32 k, ok;
    k = dw_path(dw_pa, dwi_bid, "input.tmp");
    if (fx_open(dw_pa, k, &h, 0x40110000u, 5, 0x60, 0x80) < 0) return 0;
    if (!fx_io(h, 1, (void *)p, n, 0) || !fx_flush(h)) { fx_unlink(h); fx_close(h); return 0; }
    k = dw_path(dw_pb, dwi_bid, name);
    ok = fx_rename(h, dw_pb, k, 0) >= 0;
    if (!ok) fx_unlink(h);
    fx_close(h);
    return ok;
}
static void dwi_bundle(void)
{
    const u32 *w = (const u32 *)dw_base; u32 *pg, k, i, ns, nt, ml, sl;
    u32 at[2]; volatile u32 *m; u8 *o;
    if (dwi_b[0] == DWI_BS_IDLE) {
        if (dwi_pres < 300u) return;                       /* not in the boot's busy part */
        if (!dwi_owed()) { dwi_b[0] = DWI_BS_NONE; return; }
        dwi_b[0] = DWI_BS_CHECK;
    }
    if (dwi_b[0] == DWI_BS_CHECK) {
        void *h; unsigned long long av; u32 sq[2] = { 0, 0 }, sv[2] = { 0, 0 };
        dwi_bt0 = *(volatile u32 *)kx_export(156);
        if (!dwi_fb) { u32 a = (u32)dv_pool_alloc(0x10000u + 4096u); if (!a) { dwi_bfail(1); return; } dwi_fb = (u8 *)((a + 4095u) & ~4095u); }
        for (k = 0; k < 16u; k++) dwi_bid[k] = ((const char *)(w + DW_C_LASTID / 4u))[k];
        dwi_bid[15] = 0;
        if (!dwi_bid[0]) { dwi_bfail(2); return; }
        if (!fz_init() || (fz_state & (FZ_OFF | FZ_FULL))) { dwi_bfail(3); return; }     /* Z: usable (the S12 admission rule) */
        pg = (u32 *)dwi_fb;
        for (sl = 0; sl < 2u; sl++) {                      /* the two slot files' headers: which generation is complete */
            k = sn_path(sl);
            if (fx_open(sn_pb, k, &h, 0x80100000u, 1, 0x60, 0x80) < 0) continue;
            sq[sl] = sn_rdhdr(h, pg);                      /* 0 not finished, 1 a v1 file (header first), 2 v2 (payload first, header page last) */
            if (sq[sl]) sv[sl] = pg[3];
            fx_close(h);
        }
        nt = DWI_L(DWI_W_NMARK); ml = 0xFFFFFFFFu;
        for (i = 0; i < nt; i++) {                         /* the newest marker whose slot is complete */
            u32 seq = DWI_L(DWI_W_MARK + DWI_MW * i);
            for (sl = 0; sl < 2u; sl++) if (sq[sl] && sv[sl] == seq) { ml = i; dwi_bslot = sl; dwi_blay = sq[sl]; }
        }
        if (ml == 0xFFFFFFFFu) { dwi_bfail(4); return; }
        dwi_b[5] = DWI_L(DWI_W_MARK + DWI_MW * ml); dwi_b[6] = dwi_bslot;
        if (fx_open("\\??\\D:\\", 7u, &h, 0x00100001u, 1, 0x21, 0x10) < 0) { dwi_bfail(5); return; }
        k = fx_avail(h, &av); fx_close(h);
        if (!k || av < ((unsigned long long)DW_FLOOR_MB << 20) + SN_FILE + 0x20000u) { dwi_bfail(6); return; }
        /* input.bin: header, the segment, the trail entries of the segment */
        m = &DWI_L(DWI_W_MARK + DWI_MW * ml);
        {   u32 off = m[2], end = DWI_L(DWI_W_USED), tr = m[5], ntr = DWI_L(DWI_W_NTR);
            u32 *hd = (u32 *)dwi_fb; const u32 *tl = (const u32 *)(dw_base + DWI_OFF_LOG + DWI_L_TRAIL);
            u32 fl = (m[6] | DWI_L(DWI_W_FLAGS)) & 3u, et = DWI_L(DWI_W_LTICK), es = DWI_L(DWI_W_LS0), ep = DWI_L(DWI_W_LPH);
            if (ml + 1u < DWI_L(DWI_W_NMARK)) {            /* an older generation (the crash came during the newer snapshot's drip): the segment ends at the next marker, because the stream past it  */
                volatile u32 *nm = &DWI_L(DWI_W_MARK + DWI_MW * (ml + 1u));   /* is coded against that marker's reset pad / dt base and seeds, which this replay does not restore; flagged truncated, end state = the marker's */
                end = nm[2]; ntr = nm[5]; fl = (fl | 1u) & 3u; et = nm[1]; es = nm[3]; ep = nm[7];
            }
            ns = end - off; nt = ntr - tr;
            for (k = 0; k < DWI_B_HDR / 4u; k++) hd[k] = 0;
            hd[0] = DWI_B_MAGIC; hd[1] = 1u; hd[2] = fl; hd[3] = m[0]; hd[4] = m[1]; hd[5] = m[3]; hd[6] = m[4];
            hd[7] = et; hd[8] = es; hd[9] = ep; hd[10] = ns; hd[11] = nt; hd[13] = w[DW_C_FIRE_BOOT / 4u]; hd[14] = m[6] >> 16;
            o = dwi_fb + DWI_B_HDR;
            for (k = 0; k < ns; k++) o[k] = DWI_STREAM[off + k];
            hd[12] = fx_crc(o, ns);
            for (k = 0; k < nt * 4u; k++) ((u32 *)(o + ns))[k] = tl[tr * 4u + k];
            for (k = 0; k < 8u; k++) ((u32 *)(dwi_fb + 0x58))[k] = ((const volatile u32 *)(m + 8))[k];   /* the map name (32 bytes at 0x58 .. 0x78) */
            ns = DWI_B_HDR + ns + nt * 16u;
        }
        dwi_b[7] = ns;
        hg_hold++;
        i = dwi_bwrite("input.bin", dwi_fb, ns);
        hg_hold--;
        if (!i) { dwi_bfail(7); return; }
        /* snap.bin: open source and destination */
        hg_hold++;
        k = sn_path(dwi_bslot);
        if (fx_open(sn_pb, k, &dwi_bsrc, 0x80100000u, 1, 0x60, 0x80) < 0) { hg_hold--; dwi_bfail(8); return; }
        k = dw_path(dw_pa, dwi_bid, "snap.tmp");
        if (fx_open(dw_pa, k, &dwi_bdst, 0x40110000u, 5, 0x60, 0x80) < 0) { hg_hold--; dwi_bdst = 0; dwi_bfail(9); return; }
        hg_hold--;
        dwi_boff = 0; dwi_b[2] = 0; dwi_b[3] = 0; dwi_b[0] = DWI_BS_INPUT;
        return;
    }
    if (dwi_b[0] == DWI_BS_INPUT) {
        u32 n = SN_FILE - dwi_boff; if (n > 0x10000u) n = 0x10000u;
        hg_hold++;
        at[0] = dwi_boff; at[1] = 0;
        if (!fx_io(dwi_bsrc, 0, dwi_fb, n, at)) { hg_hold--; dwi_bfail(10); return; }
        if (dwi_blay == 2u && dwi_boff + n == SN_FILE) {   /* S17 C: the header page of a v2 file is the last 4 KB: the copy gets the crash link (this crash's id and fire count), its second hash redone */
            u32 *hp = (u32 *)(dwi_fb + (n - SN_HDR));
            for (k = 0; k < 4u; k++) hp[SN_V2_CID + k] = ((const u32 *)(w + DW_C_LASTID / 4u))[k];
            ((u8 *)(hp + SN_V2_CID))[15] = 0;
            hp[SN_V2_FIRES] = w[DW_C_FIRES / 4u]; hp[SN_V2_HASH] = sn_h2(hp);
        }
        if (!fx_io(dwi_bdst, 1, dwi_fb, n, at)) { hg_hold--; dwi_bfail(11); return; }
        dwi_boff += n; dwi_b[2]++; dwi_b[3] = dwi_boff;
        if (dwi_boff >= SN_FILE) {
            k = dw_path(dw_pb, dwi_bid, "snap.bin");
            if (!fx_flush(dwi_bdst)) { hg_hold--; dwi_bfail(12); return; }
            if (fx_rename(dwi_bdst, dw_pb, k, 0) < 0) { hg_hold--; dwi_bfail(13); return; }
            fx_close(dwi_bdst); dwi_bdst = 0; fx_close(dwi_bsrc); dwi_bsrc = 0;
            DWI_L(DWI_W_REP) = w[DW_C_REPORTED / 4u];
            dwi_b[4] = *(volatile u32 *)kx_export(156) - dwi_bt0; dwi_b[0] = DWI_BS_DONE;
        }
        hg_hold--;
    }
}
/* ---- D:\replay.dwb -> the replay source ---- */
static u32 dwi_load(void)                                  /* 0 = armed, else an error code (dwi_r[15] of the call is not touched) */
{
    void *h = 0; u32 sz, at[2] = { 0, 0 }; const u32 *hd; static const char p[] = "\\??\\D:\\replay.dwb";
    if (!dwi_fb) { u32 a = (u32)dv_pool_alloc(0x10000u + 4096u); if (!a) return 1; dwi_fb = (u8 *)((a + 4095u) & ~4095u); }
    if (fx_open(p, sizeof p - 1u, &h, 0x80100000u, 1, 0x60, 0x80) < 0) return 2;
    sz = sn_fsize(h);
    if (sz < DWI_B_HDR || sz > 0x10000u || !fx_io(h, 0, dwi_fb, sz, at)) { fx_close(h); return 3; }
    fx_close(h);
    hd = (const u32 *)dwi_fb;
    if (hd[0] != DWI_B_MAGIC || hd[1] != 1u || hd[10] > sz || hd[11] > DWI_TRAIL_N || DWI_B_HDR + hd[10] + hd[11] * 16u != sz || hd[12] != fx_crc(dwi_fb + DWI_B_HDR, hd[10])) return 4;
    dwi_sp = dwi_fb + DWI_B_HDR; dwi_se = dwi_sp + hd[10]; dwi_str = (const u32 *)(dwi_se); dwi_ntrs = hd[11];
    dwi_ss0 = hd[5]; dwi_ss1 = hd[6]; dwi_send_tick = hd[7]; dwi_send_s0 = hd[8]; dwi_send_ph = hd[9];
    dwi_r[12] = hd[7];
    return 0;
}
static u32 dwi_arm_arena(void)
{
    u32 i, mi = 0xFFFFFFFFu, nm; volatile u32 *m;
    if (!dw_base || DWI_L(DWI_W_MAGIC) != DWI_L_MAGIC) return 1;
    nm = DWI_L(DWI_W_NMARK);
    for (i = 0; i < nm; i++) if (!dwi_arg || DWI_L(DWI_W_MARK + DWI_MW * i) == dwi_arg) mi = i;      /* the newest when dwi_arg is 0 */
    if (mi == 0xFFFFFFFFu) return 2;
    m = &DWI_L(DWI_W_MARK + DWI_MW * mi);
    {   u32 end = DWI_L(DWI_W_USED), ntr = DWI_L(DWI_W_NTR), et = DWI_L(DWI_W_LTICK), es = DWI_L(DWI_W_LS0), ep = DWI_L(DWI_W_LPH);
        if (mi + 1u < nm) { volatile u32 *nx = &DWI_L(DWI_W_MARK + DWI_MW * (mi + 1u)); end = nx[2]; ntr = nx[5]; et = nx[1]; es = nx[3]; ep = nx[7]; }   /* an older generation ends at the next marker */
        dwi_sp = DWI_STREAM + m[2]; dwi_se = DWI_STREAM + end;
        dwi_str = (const u32 *)(dw_base + DWI_OFF_LOG + DWI_L_TRAIL + m[5] * 16u); dwi_ntrs = ntr - m[5];
        dwi_send_tick = et; dwi_send_s0 = es; dwi_send_ph = ep;
    }
    dwi_ss0 = m[3]; dwi_ss1 = m[4];
    dwi_r[12] = dwi_send_tick;
    return 0;
}
static void dwi_stop(void)
{
    if (dwi_mode == DWI_M_ARMP || dwi_mode == DWI_M_PLAY || dwi_mode == DWI_M_DONE) { if (dw_base) dwi_log_reset(); }   /* the game jumped: the old log cannot continue */
    dwi_mode = DWI_M_IDLE; dwi_r[0] = 0;
}
static void dwi_frame_(void)
{
    u32 tick, s0, ph;
    dwi_pres++;
    if (dwi_cmd) {
        u32 c = dwi_cmd; dwi_cmd = 0;
        if (c == 3u) dwi_stop();
        else if (c == 6u) dwi_rp_r[11] = dwi_rp_install();       /* #705 probe: 0 = installed, else 1 no buffer, 2 no IDT, 3 gate not the kernel's */
        else if (c == 7u) dwi_rp_remove();
        else if (c == 2u || c == 5u) {
            u32 e;
            if (dwi_rp_mode == 1u) dwi_rp_mode = 3u;               /* the record is frozen: the replay compares against it */
            if (dwi_mode == DWI_M_PLAY) dwi_mode = DWI_M_IDLE;
            if (c == 2u) e = dwi_arm_arena(); else { hg_hold++; e = dwi_load(); hg_hold--; }
            dwi_r[15] = e ? 0xE000u + e : 2u;
            if (!e) { dwi_ld0 = hg_coreld; dwi_mode = DWI_M_ARMP; dwi_rec = 0; dwi_r[0] = dwi_mode; }
            else dwi_r[0] = 0xEEu;
        }
    }
    if (dw_base && dwi_b[0] <= DWI_BS_INPUT && dwi_mode != DWI_M_PLAY && dwi_mode != DWI_M_ARMP) dwi_bundle();
    if (!dw_base) return;
    dwi_r[3] = DWI_L(DWI_W_USED); dwi_r[4] = DWI_L(DWI_W_NMARK);
    dwi_r[5] = DWI_L(DWI_W_NMARK) > 0u ? DWI_L(DWI_W_MARK) : 0u; dwi_r[6] = DWI_L(DWI_W_NMARK) > 1u ? DWI_L(DWI_W_MARK + DWI_MW) : 0u;
    if (dwi_mode == DWI_M_PLAY) {
        tick = dwi_tick(); s0 = *(const u32 *)0x2E3648u; ph = dwi_poshash();
        while (dwi_ti < dwi_ntrs && dwi_str[dwi_ti * 4u] <= tick) {             /* the logged trail entries up to this frame's tick */
            const u32 *e = dwi_str + dwi_ti * 4u;
            if (e[0] == tick) {
                dwi_r[8]++;
                if (e[1] != s0 || e[2] != ph) { dwi_r[9]++; if (dwi_r[7] == DWI_NONE) dwi_r[7] = dwi_pfr; }
            } else { dwi_r[8]++; dwi_r[9]++; if (dwi_r[7] == DWI_NONE) dwi_r[7] = dwi_pfr; }   /* the tick was skipped: the schedule differs */
            dwi_ti++;
        }
        dwi_pfr++; dwi_r[2] = dwi_pfr; dwi_r[13] = tick;
        dwi_rp_frame();
        if (!dwi_dec()) {                                                       /* this was the last logged frame: the crash frame */
            dwi_r[14] = (s0 == dwi_send_s0); dwi_r[15] = (ph == dwi_send_ph) && tick == dwi_send_tick;
            dwi_mode = DWI_M_DONE; dwi_r[0] = dwi_mode;
        }
        return;
    }
    if (!dwi_rec) return;
    tick = dwi_tick(); s0 = *(const u32 *)0x2E3648u; ph = dwi_poshash();
    dwi_rec_frame(tick, s0, ph);
    dwi_chas = 0; dwi_cdt_set = 0; dwi_cticks = DWI_NONE; dwi_r[1] = dwi_nfr;
    dwi_rp_frame();
}
void dwi_frame(void)
{
    u32 s = dwi_rec != 0, t;
    t = rdtsc32();
    dwi_frame_();
    dwi_acc(3u, s, rdtsc32() - t);
}
#pragma GCC pop_options
#endif
