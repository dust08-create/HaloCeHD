/* psub.c - #268 (#260 slice 2b): MEASURE-ONLY half-step test for the 60 Hz player sub-tick, the C port of the #264 asm (git tag
 * evidence/264-psub-asm). TELEM builds only (telem / study / ptagent): #included by telem.c; release and playtest have none of it.
 * Nothing is patched until the PC pokes psub_cmd = 1; psub_cmd = 2 puts every byte back (psub_state 0). No new asm: the call-site stubs are
 * naked C functions, the patches are written at run time like the agent's code poke (interrupts off, CR0.WP cleared, store, restore), each only after
 * its stock bytes were read and matched, and read back.
 *
 * Modes (psub_on): 0 the stock call, timed; 1 the PLAYER's biped (obj +0x1C8 != -1) runs half step A then B back to back with the same
 * input; 2 as 1 with J' = J - g/4 applied to the vertical velocity of the launch tick (flag +0x424 bit 0 rises and vz > 0.02; bit 0 means AIRBORNE, not jump pending, so a ramp, stair-step or elevator launch can fire it too: one -0.00089 per launch, #276 measures that): per-tick Euler rises
 * J/2 less than the arc, half steps J/4 less, so the split rose J/4 higher (apex +2.6 %, #264). The first try, J' on the ctx +0x38 offset in A, had no
 * effect on hardware (12-02, #268 a: mode 2 = mode 1 to 5 digits): that offset is not what carries the jump. psub_nj / psub_jv count and show it; psub_nc counts compensations. 3 (#280) the stock whole-tick call with only the mode 2 vz correction. Every other biped (AI) is always the stock call.
 * #280: the b30_battle hangs (276-d, 276-e, 276-g on t268epta; mode 2; tick 151 = the tick after the scripted jump at tick 150) were in D3D's NV2A DPC (stack of the 276-d record:
 * EIP 0x18A7AE in 0x18A7A0 q_d3d_service_pfifo under 0x18A930, irql 2) with PFIFO INTR = 0x10 (RUNOUT), which 0x18A7A0 never acknowledges: the DPC livelocks. What raises
 * RUNOUT is unknown, and mode 2 is not cleared: 3 hangs in the first 3 mode 2 runs, then 0 of 9 mode 2 runs later (280-a splitj, 280-c, 280-d, plus 6 in 280-f), 1 clean mode 3 run (280-a stockj), and 6 clean stock control runs in 280-f; a loose bound, the early-session factor is still open.
 * Patches (VA, stock bytes -> new), 12 in all (D-arch-18: addresses only, nothing is assembled):
 *   CALL 0x4B9D0 @0x4CBA4 in 0x4C980  -> psub_call  (stdcall(handle, out[2]), ESI = the object)   psub_call_c times / splits it
 *   CALL 0x49600 @0x4C4AB (only caller) -> psub_phys (stdcall(ctx)): in a half step ctx velocity in (+0x2C..+0x34), control displacement
 *     (+0x3C..+0x44), speed cap (+0x4C), jump / step offset (+0x38, A only) are x1/2, the accel cap (+0x50) x1/4; velocity out
 *     (+0xB8..+0xC0) and landing speed (+0xC4) x2 again, so everything after it in 0x4B9D0 sees per-tick units. Positions stay.
 *   once per tick (skipped in B): CALL 0x4B330 @0x4C6F5 psub_cnt1 (EDX = handle), 0x4B720 @0x4C8C2 psub_cnt2 (EAX, ECX), 0x40880 @0x4BF72 psub_anim.
 *   operands of the per-tick constants read in 0x49600 -> psub_k_* variables: stick 1/128 @0x49C8F 0x49C9C 0x49CB5, gravity 0x1FB648 @0x49CF4,
 *   step 0.0533 0x1F1050 @0x4A117, -1/30 0x1F1034 @0x4A1DE, +1/30 0x1F0AAC @0x4A1EB. Stock bits unless a pair runs (stick /2, g /4, others /2).
 *   Tag +0x4CC (crouch ramp per tick) is halved for the pair and restored bit-exact. Obj byte +0x42B is restored after B unless B set it to 0x3C.
 * The constant-operand VAs (0x49C8F 0x49C9C 0x49CB5 0x49CF4 0x4A117 0x4A1DE 0x4A1EB) are instruction + 2: the operand dword of the load whose
 * ledger row (re/names.tsv, psub_site_*) is at the instruction start. Call sites: the rel32 is at call + 1 (0x4CBA4 is psub_site_move_call).
 * Measurement: RDTSC around the whole call: psub_hist[class][cycles >> 10] (1024 buckets = 1.43 ms at 733 MHz, the last one counts the rest:
 * p99 is read, not clamped), class 0 player stock, 1 player A+B, 2 other bipeds; psub_cnt / psub_sum; the trace = the first PS_TRN player
 * calls since the clear, 32 B {tick, x, y, z, call cycles, class, vz, flags +0x424}, never wraps (psub_tn counts what it holds).
 * PC: poke psub_cmd (1 arm, 2 disarm; polled once per Present in telem_net_tick), psub_on, psub_lim (count only calls in the first N game
 * ticks after the clear, 0 = no limit), psub_clr = 1 (zeroes the counters, histogram and trace at the next call, so psub_tn = 0 at the
 * first sample); peek psub_state (0 off, 1 armed, 0xE000000n a patch n did not match, nothing written, 0xF000000n read-back failed),
 * psub_buf, then psub_buf + 0 (hist 12288 B) / + 12288 (trace 32768 B), psub_cnt / psub_sum / psub_tn. Block from the extended pool. */
#define PS_TRN   1024u
#define PS_HB    1024u                     /* histogram buckets per class (cycles >> 10) */
#define PS_GTIME 0x2F8CA0u                 /* game time globals pointer: +0xC = the tick */
#define PS_TAGS  0x39CE24u                 /* tag array pointer: 32 B per tag, data pointer at +0x14 */

typedef void (__attribute__((stdcall)) *ps_move_t)(u32 handle, u16 *out);
#define PS_STOCK ((ps_move_t)0x4B9D0u)

u8  psub_on, psub_phase;                   /* mode; 0 whole tick / 1 half step A / 2 half step B */
u32 psub_cmd, psub_state, psub_clr, psub_lim, psub_tn, psub_t0g, psub_narm, psub_nj, psub_jv, psub_nc;
u32 psub_cnt[3];
unsigned long long psub_sum[3];
u32 *psub_buf;                             /* -> hist [3][PS_HB] u32, then trace [PS_TRN][8] u32 */
u32 psub_k_stick = 0x3C000000u;            /* stock bits of 0x1F0D04 (1/128) */
u32 psub_k_g     = 0x3B69A5C8u;            /* 0x1FB648 */
u32 psub_k_step  = 0x3D5A740Eu;            /* 0x1F1050 */
u32 psub_k_fneg  = 0xBD088889u;            /* 0x1F1034 */
u32 psub_k_fpos  = 0x3D088889u;            /* 0x1F0AAC (this one site only) */
u32 psub_t_phys = 0x49600u, psub_t_cnt1 = 0x4B330u, psub_t_cnt2 = 0x4B720u, psub_t_anim = 0x40880u;   /* the stock callees the stubs jump to */

#define ps_tsc rdtsc32                        /* helpers.h */

/* ---- call-site stubs (naked: basic asm only; callers' registers and stack as the stock call) ---- */
__attribute__((naked)) void psub_call(void)               /* CALL 0x4B9D0: stdcall(handle, out), ESI = the object -> psub_call_c(handle, out, obj) */
{
    __asm__("pushl %esi\n\t"
            "pushl 12(%esp)\n\t"
            "pushl 12(%esp)\n\t"
            "call psub_call_c\n\t"
            "addl $12, %esp\n\t"
            "ret $8");
}
__attribute__((naked)) void psub_phys(void)               /* CALL 0x49600: stdcall(ctx) */
{
    __asm__("cmpb $0, psub_phase\n\t"
            "jne 1f\n\t"
            "jmp *psub_t_phys\n"
            "1:\n\t"
            "pushl 4(%esp)\n\t"
            "call psub_phys_c\n\t"
            "addl $4, %esp\n\t"
            "ret $4");
}
__attribute__((naked)) void psub_cnt1(void)               /* CALL 0x4B330: EDX = handle, stdcall(arg); not in half step B */
{
    __asm__("cmpb $2, psub_phase\n\t"
            "jne 1f\n\t"
            "ret $4\n"
            "1:\n\t"
            "jmp *psub_t_cnt1");
}
__attribute__((naked)) void psub_cnt2(void)               /* CALL 0x4B720: EAX = other handle, ECX = handle, stdcall(arg) */
{
    __asm__("cmpb $1, psub_phase\n\t"
            "ja 1f\n\t"
            "jmp *psub_t_cnt2\n"
            "1:\n\t"
            "ret $4");
}
__attribute__((naked)) void psub_anim(void)               /* CALL 0x40880: stdcall(handle, 0), vector in ECX / EBX / EDI */
{
    __asm__("cmpb $2, psub_phase\n\t"
            "jne 1f\n\t"
            "ret $8\n"
            "1:\n\t"
            "jmp *psub_t_anim");
}

/* after a measured call: histogram, counters and (players) one trace record */
static void ps_done(u32 cls, u32 cyc, u32 obj)
{
    u32 gt = *(volatile u32 *)(*(volatile u32 *)PS_GTIME + 0xCu), b;
    if (psub_lim && gt - psub_t0g >= psub_lim) return;
    psub_cnt[cls]++; psub_sum[cls] += cyc;
    if (!psub_buf) return;
    b = cyc >> 10; if (b > PS_HB - 1u) b = PS_HB - 1u;
    psub_buf[cls * PS_HB + b]++;
    if (cls != 2u && psub_tn < PS_TRN) {
        u32 *r = psub_buf + 3u * PS_HB + psub_tn * 8u;
        r[0] = gt; r[1] = *(volatile u32 *)(obj + 0xCu); r[2] = *(volatile u32 *)(obj + 0x10u); r[3] = *(volatile u32 *)(obj + 0x14u);
        r[4] = cyc; r[5] = cls; r[6] = *(volatile u32 *)(obj + 0x20u); r[7] = *(volatile u32 *)(obj + 0x424u);
        psub_tn++;
    }
}
static void ps_zero(void)
{
    u32 i;
    psub_clr = 0; psub_tn = 0;
    for (i = 0; i < 3; i++) { psub_cnt[i] = 0; psub_sum[i] = 0; }
    if (psub_buf) for (i = 0; i < 3u * PS_HB + PS_TRN * 8u; i++) psub_buf[i] = 0;
    psub_t0g = *(volatile u32 *)(*(volatile u32 *)PS_GTIME + 0xCu);
}

/* the mode 2 / 3 correction: on the take-off tick (flag +0x424 bit 0 rose, vz rising) J' = J - g/4 */
static void ps_takeoff(u32 obj, u32 fl0)
{
    union { u32 u; float f; } g4; volatile float *vz = (volatile float *)(obj + 0x20u);
    if ((fl0 & 1u) || !(*(volatile u32 *)(obj + 0x424u) & 1u)) return;
    g4.u = 0x3A69A5C8u;
    if (*vz > 0.02f) { *vz -= g4.f; psub_nc++; }
}

/* psub_call's body: the whole biped update of one object */
__attribute__((used, noinline)) void psub_call_c(u32 h, u16 *out, u32 obj)
{
    u32 t0, cls;
    if (psub_clr) ps_zero();
    if (*(volatile u32 *)(obj + 0x1C8u) == 0xFFFFFFFFu) cls = 2;
    else if (!psub_on) cls = 0;
    else if (psub_on == 3) {                               /* #280: the stock whole-tick call plus the mode 2 correction (is the b30_battle hang the split or the vz change?) */
        u32 fl0 = *(volatile u32 *)(obj + 0x424u);
        t0 = ps_tsc();
        PS_STOCK(h, out);
        ps_takeoff(obj, fl0);
        ps_done(1, ps_tsc() - t0, obj);
        return;
    }
    else {
        u32 tag = *(volatile u32 *)(*(volatile u32 *)PS_TAGS + ((u32)*(volatile u16 *)obj << 5) + 0x14u);
        u32 sv4cc = *(volatile u32 *)(tag + 0x4CCu);
        u16 o0 = out[0];
        u8 s42b;
        u32 fl0 = *(volatile u32 *)(obj + 0x424u);
        t0 = ps_tsc();
        *(volatile float *)(tag + 0x4CCu) = *(volatile float *)(tag + 0x4CCu) * 0.5f;
        psub_k_stick = 0x3B800000u; psub_k_g = 0x3A69A5C8u; psub_k_step = 0x3CDA740Eu; psub_k_fneg = 0xBC888889u; psub_k_fpos = 0x3C888889u;
        psub_phase = 1;
        PS_STOCK(h, out);
        psub_phase = 2;                                    /* B: the same out[2] as A started with, the once-per-tick counters stay at A's value */
        s42b = *(volatile u8 *)(obj + 0x42Bu);
        out[0] = o0;
        PS_STOCK(h, out);
        if (*(volatile u8 *)(obj + 0x42Bu) != 0x3Cu) *(volatile u8 *)(obj + 0x42Bu) = s42b;
        psub_phase = 0;
        if (psub_on == 2) ps_takeoff(obj, fl0);
        *(volatile u32 *)(tag + 0x4CCu) = sv4cc;           /* bit-exact stock again */
        psub_k_stick = 0x3C000000u; psub_k_g = 0x3B69A5C8u; psub_k_step = 0x3D5A740Eu; psub_k_fneg = 0xBD088889u; psub_k_fpos = 0x3D088889u;
        ps_done(1, ps_tsc() - t0, obj);
        return;
    }
    t0 = ps_tsc();
    PS_STOCK(h, out);
    ps_done(cls, ps_tsc() - t0, obj);
}

/* psub_phys's body while a half step runs: ctx = 0x49600's argument */
__attribute__((used, noinline)) void psub_phys_c(u32 c)
{
    volatile float *f = (volatile float *)c;
    f[0x2C / 4] *= 0.5f; f[0x30 / 4] *= 0.5f; f[0x34 / 4] *= 0.5f;
    f[0x3C / 4] *= 0.5f; f[0x40 / 4] *= 0.5f; f[0x44 / 4] *= 0.5f;
    f[0x4C / 4] *= 0.5f; f[0x50 / 4] *= 0.25f;
    if (psub_phase == 2) *(volatile u32 *)(c + 0x38u) = 0;              /* the jump / step offset only in A */
    else {
        if (f[0x38 / 4] != 0.0f) { psub_nj++; psub_jv = *(volatile u32 *)(c + 0x38u); }   /* debug: what the offset is in A */
        f[0x38 / 4] *= 0.5f;
    }
    ((void (__attribute__((stdcall)) *)(u32))0x49600u)(c);
    f[0xB8 / 4] *= 2.0f; f[0xBC / 4] *= 2.0f; f[0xC0 / 4] *= 2.0f; f[0xC4 / 4] *= 2.0f;
}

/* ---- arm / disarm: run-time patches of the game's code (the game thread, from telem_net_tick) ---- */
struct ps_patch { u32 va, stock, mod; };
#define PS_NP 12
static u32 ps_patches(struct ps_patch *p)
{
    static const u32 call_va[5] = { 0x4CBA4u, 0x4C4ABu, 0x4C6F5u, 0x4C8C2u, 0x4BF72u };
    static const u32 call_to[5] = { 0x4B9D0u, 0x49600u, 0x4B330u, 0x4B720u, 0x40880u };
    const u32 stub[5] = { (u32)psub_call, (u32)psub_phys, (u32)psub_cnt1, (u32)psub_cnt2, (u32)psub_anim };
    static const u32 op_va[7] = { 0x49C8Fu, 0x49C9Cu, 0x49CB5u, 0x49CF4u, 0x4A117u, 0x4A1DEu, 0x4A1EBu };
    static const u32 op_old[7] = { 0x1F0D04u, 0x1F0D04u, 0x1F0D04u, 0x1FB648u, 0x1F1050u, 0x1F1034u, 0x1F0AACu };
    const u32 op_new[7] = { (u32)&psub_k_stick, (u32)&psub_k_stick, (u32)&psub_k_stick, (u32)&psub_k_g, (u32)&psub_k_step, (u32)&psub_k_fneg, (u32)&psub_k_fpos };
    u32 i;
    for (i = 0; i < 5; i++) { p[i].va = call_va[i] + 1u; p[i].stock = call_to[i] - (call_va[i] + 5u); p[i].mod = stub[i] - (call_va[i] + 5u); }
    for (i = 0; i < 7; i++) { p[5 + i].va = op_va[i]; p[5 + i].stock = op_old[i]; p[5 + i].mod = op_new[i]; }
    return PS_NP;
}
static void ps_store(const struct ps_patch *p, u32 to_mod)
{
    u32 i, cr0, fl;
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < PS_NP; i++) *(volatile u32 *)p[i].va = to_mod ? p[i].mod : p[i].stock;
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
}
static void psub_service(void)
{
    struct ps_patch p[PS_NP];
    u32 cmd = psub_cmd, i, want, other;
    psub_cmd = 0;
    if (cmd != 1 && cmd != 2) return;
    ps_patches(p);
    if (cmd == 2 && psub_state > 1) {                                    /* a half-written arm (0xF...) or an old refusal: restore every site that holds our bytes */
        struct ps_patch q[PS_NP];
        for (i = 0; i < PS_NP; i++) { q[i] = p[i]; if (*(volatile u32 *)p[i].va != p[i].mod) q[i].mod = q[i].stock = *(volatile u32 *)p[i].va; }
        ps_store(q, 0);
        for (i = 0; i < PS_NP; i++) if (*(volatile u32 *)p[i].va != p[i].stock) { psub_state = 0xF0000000u | (i + 1u); return; }
        psub_state = 0; return;
    }
    if ((cmd == 1) == (psub_state == 1)) return;                         /* already there */
    if (psub_state > 1) psub_state = 0;                                  /* an old refusal: try again */
    want = cmd == 1; other = !want;
    for (i = 0; i < PS_NP; i++) {                                        /* all stock (or all ours) bytes must be there before one is written */
        if (!tl_readable(p[i].va, 4) || *(volatile u32 *)p[i].va != (other ? p[i].mod : p[i].stock)) { psub_state = 0xE0000000u | (i + 1u); return; }
    }
    if (want) {
        if (*(volatile u32 *)0x1F0D04u != psub_k_stick || *(volatile u32 *)0x1FB648u != psub_k_g || *(volatile u32 *)0x1F1050u != psub_k_step ||
            *(volatile u32 *)0x1F1034u != psub_k_fneg || *(volatile u32 *)0x1F0AACu != psub_k_fpos) { psub_state = 0xE0000000u | 0xFFu; return; }
        if (!psub_buf) {
            psub_buf = EXALLOC((3u * PS_HB + PS_TRN * 8u) * 4u);
            if (!psub_buf) { psub_state = 0xE0000000u | 0xFEu; return; }
            ps_zero();
        }
        psub_phase = 0;
    }
    ps_store(p, want);
    for (i = 0; i < PS_NP; i++) if (*(volatile u32 *)p[i].va != (want ? p[i].mod : p[i].stock)) { psub_state = 0xF0000000u | (i + 1u); return; }
    psub_state = want; if (want) psub_narm++;
}
#include "scall.c"                      /* #286: poke-driven switch_bsp / device position call (sc_cmd), serviced next to psub_cmd in telem_net_tick */
