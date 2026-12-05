#!/usr/bin/env python3
"""Task 106a: frame-time attribution (src/pf.c, ex fa.c; #327) + the lever registry (src/gov.c lr_*).
 1 layout: the coarse set in every flavour, the fine set only in TELEM builds, every stock call site re-pointed at its stub
 2 thunks are transparent: the callee gets the caller's EAX..EBP, EFLAGS and stack arguments (stdcall + cdecl), the caller gets the
   callee's EAX / ECX / EDX / EFLAGS, the stack is balanced; a bucket is booked net of the waits inside it (g_wait_all)
 3 the real stock game tick 0x109760 (callees stubbed with known costs): nested buckets, TICK = its sites + the inline rest
 4 one emulated frame through gov_tick: the measured buckets + REST = the frame CPU the governor gets, each bucket = its cost
 5 GPU idle by cause from the busy model: busy + starve + pace = span, the limiter split, the worst marker; busy unchanged
 6 the lever registry table + a real governor shed (CL_IP) fills its measured-gain slot
Deterministic: the emulator's virtual TSC (instructions x VT_CPI) + injected costs (E.vt_base). usage: emu_fa.py build.xbe build.map"""
import sys, os, struct, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0])
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
import pf_ids
PQ_TICK = 4                                          # the id of TICK (pf.c PFI_TICK): the legacy fa_* arrays were pf_us / pf_mean / pf_max from here (S5b #350 deleted the aliases)
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
from capstone import Cs, CS_ARCH_X86, CS_MODE_32
md = Cs(CS_ARCH_X86, CS_MODE_32)
fails = []
def check(name, ok, info=''):
    print('  %-96s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'OCC_fa_s_tick' not in S:
    check('frame attribution present (OCC_fa_s_tick)', False); print('FAILED'); sys.exit(1)
E.call(S['apply_static_patches'])
check('static patches: no mismatches', E.r32(S['static_patch_mismatches']) == 0, E.r32(S['static_patch_mismatches']))
TEL = 'tl_ipout' in S; DEV = 'dev_boot' in S; STUDY = 'tt_tab' in S
TPU = 1000
E.w32(S['OCC_gov_tsc_us'], TPU); E.w32(S['OCC_gov_tsc_us'], TPU)
E.w32(S['OCC_pf_wait'], S['g_wait_all'])
NS, NB = E.r32(S['OCC_pf_nsite']), E.r32(S['OCC_pf_nbk'])
COARSE = ['tick', 'ai', 'obj', 'fxf', 'seam']
FINE = ['c87', 'ofl', 'tmr', 'plyb', 'fxt', 'pctl', 'fp', 'eng', 'hs', 'olst', 'plya', 'hud', 'otyp', 'snd', 'netg', 'netf', 'dir', 'obsv']
IDX = {n: i for i, n in enumerate(COARSE + (FINE if TEL else []))}
CULL, IP, GOV, LCLIP, REST = NS, NS + 1, NS + 2, NS + 3, NS + 4
TOTH = NS + 7

print('== 1 layout (%s)' % ('telem' if TEL else 'dev (no TELEM)' if DEV else 'release'))
check('coarse stubs present in every flavour', all('OCC_fa_s_' + n in S for n in COARSE))
if TEL: check('TELEM: the fine stubs and their buckets (23 sites, 31 buckets)', all('OCC_fa_s_' + n in S for n in FINE) and (NS, NB) == (23, 31), (NS, NB))
else: check('no TELEM: ONLY the coarse set (5 sites, 10 buckets; no fine stub)', not any('OCC_fa_s_' + n in S for n in FINE) and (NS, NB) == (5, 10), (NS, NB))
check('the ATTR stats line only in the dev flavours that build the old page (release: none; ptagent: none, S5c)', ('OCC_pf_stats_line' in S) == (DEV and 'OCC_ov_old' in S))
def site(a): b = E.mem(a, 5); return b[0] == 0xE8 and (a + 5 + struct.unpack('<i', b[1:])[0]) & 0xffffffff
SITES = [(0x109793, 'ai'), (0x1097E9, 'obj'), (0xFAB5D, 'fxf')]
if TEL:
    SITES += [(0x10976B, 'c87'), (0x109773, 'ofl'), (0x109778, 'tmr'), (0x109798, 'plyb'), (0x1097BF, 'fxt'), (0x1097CA, 'pctl'), (0x1097CF, 'fp'),
              (0x1097DA, 'eng'), (0x1097DF, 'hs'), (0x1097E4, 'olst'), (0x1097EE, 'plya'), (0x1097F3, 'hud'), (0xBC8E5, 'snd'), (0xBCB43, 'snd'), (0xFAADF, 'netg'),
              (0xBD867, 'netf'), (0xBD90F, 'dir'), (0xBD92D, 'obsv')] + ([] if STUDY else [(0x8FBE6, 'otyp')])
bad = [hex(a) for a, n in SITES if site(a) != S['OCC_fa_s_' + n]]
check('every stock CALL site -> its stub (%d sites)' % len(SITES), not bad, bad)
j = [i for i in md.disasm(E.mem(S['ip_tick_wrap'], 0x80), S['ip_tick_wrap']) if i.mnemonic == 'jmp']
check('ip_tick_wrap ends in jmp fa_s_tick (TICK excludes the interpolation snapshot)', j and int(j[0].op_str, 16) == S['OCC_fa_s_tick'])
cave = E.mem(0x3B5000, 0x60000)
def calls_to(t): return [0x3B5000 + m.start() for m in re.finditer(b'\xe8', cave) if m.start() + 5 <= len(cave) and (0x3B5000 + m.start() + 5 + struct.unpack('<i', cave[m.start() + 1:m.start() + 5])[0]) & 0xffffffff == t]
cs, cp = calls_to(S['OCC_fa_s_seam']), [a for a in calls_to(S['OCC_seam_post']) if a < S['OCC_fa_s_tick'] - 0x200 or a > S['OCC_fa_s_tick'] + 0x400]
check('gm_post calls seam_post through fa_s_seam (one call; no direct asm call left)', len(cs) == 1 and not cp, (len(cs), [hex(a) for a in cp]))

print('== 2 thunk transparency + net-of-wait booking')
SCR = 0x80F00000
PQ_TICK = 4                                          # src/pf_q.h: the id of TICK in every flavour; the thunk sites and the buckets follow in the legacy order
def cyc(i): return E.r32(S['OCC_pf_cyc'] + 4 * (PQ_TICK + i))   # (pf_cyc[q]: this frame's cycles of the site, cleared by the frame close)
seen = {}
def mkstub(nargs_read, cost, wait, regs_out):
    def f(a):
        mu = E.mu; sp = mu.reg_read(UC_X86_REG_ESP)
        seen['args'] = struct.unpack('<%dI' % nargs_read, mu.mem_read(sp + 4, 4 * nargs_read))
        seen['regs'] = [mu.reg_read(r) for r in (UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_EBX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP)]
        seen['fl'] = mu.reg_read(UC_X86_REG_EFLAGS)
        E.vt_base += cost; E.w32(S['g_wait_all'], E.r32(S['g_wait_all']) + wait)
        mu.reg_write(UC_X86_REG_ECX, regs_out[1]); mu.reg_write(UC_X86_REG_EDX, regs_out[2]); mu.reg_write(UC_X86_REG_EFLAGS, regs_out[3])
        return regs_out[0]
    return f
FLM = 0x8D5                                          # CF PF AF ZF SF OF
REGS_IN = [0x11110001, 0x22220002, 0x33330003, 0x44440004, 0x55550005, 0x66660006, 0x77770007]
OUT = (0xAAAA0001, 0xCCCC0002, 0xDDDD0003, 0x2 | 0x1 | 0x80)
for nm, tgt, nargs, conv in (('ai', 0x14A162, 2, 'stdcall'), ('obj', 0x900E0, 0, 'cdecl'), ('seam', S['OCC_seam_post'], 0, 'cdecl')):
    E.stubs[tgt] = (nm, nargs, mkstub(2, 1000000, 300000, OUT))
    for r, v in zip((UC_X86_REG_EBX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP), REGS_IN[3:]): E.mu.reg_write(r, v)
    E.mu.reg_write(UC_X86_REG_EFLAGS, 0x2 | 0x8C5)
    c0 = cyc(IDX[nm]); w0 = E.r32(S['g_wait_all'])
    E.call(S['OCC_fa_s_' + nm], args=(0xA1A1A1A1, 0xB2B2B2B2), eax=REGS_IN[0], ecx=REGS_IN[1], edx=REGS_IN[2])
    got = [E.mu.reg_read(r) for r in (UC_X86_REG_EAX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_EBX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP)]
    fl = E.mu.reg_read(UC_X86_REG_EFLAGS); sp = E.mu.reg_read(UC_X86_REG_ESP); d = cyc(IDX[nm]) - c0
    check('%s (%s): callee sees the caller\'s 7 registers, EFLAGS and both stack arguments' % (nm, conv),
          seen['regs'] == REGS_IN and seen['fl'] & FLM == 0x8C5 and seen['args'] == (0xA1A1A1A1, 0xB2B2B2B2))
    check('%s: caller gets EAX / ECX / EDX / EFLAGS of the callee, EBX ESI EDI EBP kept, stack balanced' % nm,
          got[:3] == list(OUT[:3]) and got[3:] == REGS_IN[3:] and fl & FLM == OUT[3] & FLM and sp == 0x50F000 - (0 if conv == 'stdcall' else 8), (hex(sp), hex(fl)))
    check('%s: booked = cost - the wait inside (700000 cyc) + the thunk floor (< 200 cyc)' % nm, 0 <= d - 700000 < 200, d)
    del E.stubs[tgt]
# a wait larger than the elapsed time books 0 (clamped), and the counter wraps (unsigned deltas)
E.w32(S['OCC_pf_cyc'] + 4 * (PQ_TICK + IDX['ai']), 0xFFFFFF00)
E.stubs[0x14A162] = ('ai', 0, mkstub(0, 1000, 5000000, OUT)); c0 = cyc(IDX['ai']); E.call(S['OCC_fa_s_ai'])
check('a wait larger than the call books nothing (clamp)', cyc(IDX['ai']) == c0)
E.stubs[0x14A162] = ('ai', 0, mkstub(0, 4000, 0, OUT)); E.call(S['OCC_fa_s_ai'])
check('the cumulative counter wraps (unsigned)', 4000 <= (cyc(IDX['ai']) - c0) & 0xffffffff < 4200)

print('== 3 the stock game tick 0x109760 through fa_s_tick (callees stubbed with known costs)')
E.w32(0x2DE9B8, SCR); E.w32(0x27629C, SCR + 0x40); E.mu.mem_write(SCR, bytes(0x80))
TC = {0x1AD88: 1000, 0x108A10: 2000, 0x108810: 3000, 0x14A162: 400000, 0xF73F0: 50000, 0x1138B0: 60000, 0xF7C40: 7000, 0xD8BC0: 8000,
      0x107CB0: 9000, 0xE7140: 30000, 0x119460: 11000, 0x900E0: 900000, 0xF5BF0: 13000, 0xE2A00: 14000, 0x10CDA0: 15000}
def coststub(c): return lambda a: (setattr(E, 'vt_base', E.vt_base + c), 0)[1]
for a, c in TC.items(): E.stubs[a] = ('t%x' % a, 1 if a == 0x1138B0 else 0, coststub(c))   # (0x1138B0: stdcall dt; the rest take no stack args or are cdecl)
before = [cyc(i) for i in range(NS)]
E.call(S['OCC_fa_s_tick'])
dl = [cyc(i) - b for i, b in zip(range(NS), before)]
tick, inline = dl[IDX['tick']], dl[IDX['tick']] - sum(TC.values())
check('TICK = every callee + the inline code + the nested thunks\' floor (< 2500 cyc)', 0 <= inline < 2500, (tick, inline))
check('AI / OBJ (nested inside TICK) = their callee cost (+ < 200)', 0 <= dl[IDX['ai']] - 400000 < 200 and 0 <= dl[IDX['obj']] - 900000 < 200, (dl[IDX['ai']], dl[IDX['obj']]))
if TEL:
    fine = {'c87': 0x1AD88, 'ofl': 0x108A10, 'tmr': 0x108810, 'plyb': 0xF73F0, 'fxt': 0x1138B0, 'pctl': 0xF7C40, 'fp': 0xD8BC0, 'eng': 0x107CB0,
            'hs': 0xE7140, 'olst': 0x119460, 'plya': 0xF5BF0, 'hud': 0xE2A00}
    off = {n: dl[IDX[n]] - TC[a] for n, a in fine.items()}
    check('TELEM: every fine tick bucket = its callee (+ < 200)', all(0 <= v < 200 for v in off.values()), off)
    sfine = sum(dl[IDX[n]] for n in fine) + dl[IDX['ai']] + dl[IDX['obj']]
    check('TELEM: the tick\'s sites sum to TICK minus the tail 0x10CDA0 and inline code (< 2500 cyc)', 0 <= tick - sfine - 15000 < 2500, tick - sfine)

print('== 4 one frame through gov_tick: buckets vs the frame CPU the governor gets')
E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); E.w32(S['g_loading_override'], 0); E.mu.mem_write(S['g_gov_en'], b'\1')
if 'g_ovl_fr' in S: E.w32(S['g_ovl_fr'], 0)
E.mu.mem_write(S['g_occ_on'], b'\0')
FXC, SEC, IPC, REN, WT = 120000, 2500000, 300000, 6000000, 4000000
E.stubs[0x108FD0] = ('fxf', 0, coststub(FXC)); E.stubs[S['OCC_seam_post']] = ('seam_post', 0, coststub(SEC))
def frame():
    E.call(S['OCC_fa_s_tick']); E.call(S['OCC_fa_s_fxf']); E.call(S['OCC_fa_s_seam'], args=(1280, 720, 0, 0))
    E.w32(S['OCC_gov_cyc_ip'], (E.r32(S['OCC_gov_cyc_ip']) + IPC) & 0xffffffff); E.vt_base += IPC
    E.vt_base += REN                                  # Halo's render submission (REST)
    E.vt_base += WT; E.w32(S['g_wait_all'], (E.r32(S['g_wait_all']) + WT) & 0xffffffff)   # a GPU wait: not CPU
    E.call(S['gov_tick'])
E.call(S['gov_tick'])                                # (the first call only stamps the frame start)
frame(); frame()
L = [E.r32((S['OCC_pf_us'] + 4 * PQ_TICK) + 4 * i) for i in range(NB)]
cpu = E.r32(S['OCC_gov_pf_cpu'])
tops = [IDX['tick'], IDX['fxf'], IDX['seam'], CULL, IP, GOV] + ([IDX[n] for n in ('snd', 'netg', 'netf', 'dir', 'obsv')] if TEL else [])
tick_us = sum(TC.values()) // TPU
print('  cpu %d us; TICK %d AI %d OBJ %d FXF %d SEAM %d IP %d GOV %d REST %d' % (cpu, L[0], L[1], L[2], L[3], L[4], L[IP], L[GOV], L[REST]))
check('the top-level buckets + REST = the governor\'s frame CPU exactly', sum(L[i] for i in tops) + L[REST] == cpu, (sum(L[i] for i in tops), L[REST], cpu))
check('each bucket = its injected cost (us, +3 us floor): TICK AI OBJ FXF SEAM IP',
      all(0 <= L[i] - v <= 3 for i, v in ((0, tick_us), (1, 400), (2, 900), (3, FXC // TPU), (4, SEC // TPU), (IP, IPC // TPU))), L[:5] + [L[IP]])
check('REST = the un-hooked render CPU (6000 us) + the frame\'s other code (< 60 us); the GPU wait is in no bucket', 0 <= L[REST] - REN // TPU < 60, L[REST])
check('the measured buckets cover the frame CPU within 1% (frame CPU = their sum + the known render cost)', abs(cpu - (sum(L[i] for i in tops) + REN // TPU)) * 100 <= cpu, cpu)
check('GOV (the governor itself) booked for the frame after it ran (> 0, < 1 ms)', 0 < L[GOV] < 1000, L[GOV])
if TEL: check('TELEM: TOTH = TICK minus its sites (the tail 0x10CDA0 + inline: 15-17 us)', 15 <= L[TOTH] <= 17, L[TOTH])

print('== 5 GPU idle by cause (gov_gpu_busy walk)')
def busy(lm):
    for k in range(26):
        E.w32(S['OCC_gov_gm_c'] + 4 * k, 1000 * k); E.w32(S['OCC_gov_gm_g'] + 4 * k, 1000 * k + 500 if k else 0)
    E.w32(S['OCC_gov_lm_ok'], 1 if lm else 0); E.w32(S['OCC_gov_lm_c'], 12500); E.w32(S['OCC_gov_lm_g'], 12500)
    E.w32(S['OCC_gov_pp_us'], 0); E.w32(S['OCC_gov_ovl_us'], 0)
    E.call(S['OCC_gov_gpu_busy'])
    return [E.r32(S['OCC_gov_' + n]) for n in ('gpu_busy_last', 'gi_starve', 'gi_pace', 'gi_span', 'gi_wk')]
b, st, pa, sp, wk = busy(True)
print('  limiter stamp: busy %d starve %d pace %d span %d worst marker %d' % (b, st, pa, sp, wk))
check('busy unchanged (25 phases x 500 us) and busy + starve + pace = span', b == 12500 and b + st + pa == sp == 25500)
check('gaps before the limiter stamp = STARVE (1000 + 11 x 500), after it = PACE (13 x 500); worst marker 1', st == 6500 and pa == 6500 and wk == 1)
b, st, pa, sp, wk = busy(False)
check('without a limiter stamp every gap is STARVE', b == 12500 and pa == 0 and st == 13000 and b + st == sp)
seq0 = E.r32(S['OCC_gov_gi_seq']); busy(True)
check('each busy walk is one sample (gov_gi_seq)', E.r32(S['OCC_gov_gi_seq']) == seq0 + 1)
E.call(S['OCC_gov_reset'])                           # (a clean window: section 4's first frame carried sections 2-3's calls)
w0 = E.r32(S['OCC_pf_win'])
for k in range(50): busy(True); frame()                # (> one 0.5 s window of ~14.4 ms frames)
gim = [E.r32((S['OCC_pf_mean'] + 4 * pf_ids.qid(S, 'GPU_STARVE')) + 4 * i) for i in range(3)]; fr = E.r32((S['OCC_pf_mean'] + 4 * 2))
check('a governor window published the buckets and the idle split (starve 6500, pace 6500, flip = frame - span)',
      E.r32(S['OCC_pf_win']) > w0 and gim[:2] == [6500, 6500] and abs(gim[2] - max(0, fr - 25500)) <= 200 and E.r32(S['OCC_pf_gi_wk']) == 1, (gim, fr))
mean = [E.r32((S['OCC_pf_mean'] + 4 * PQ_TICK) + 4 * i) for i in range(NB)]; mx = [E.r32((S['OCC_pf_max'] + 4 * PQ_TICK) + 4 * i) for i in range(NB)]
print('  window n %d mean %s max %s' % (E.r32(S['OCC_pf_n']), mean[:5], mx[:5]))
check('window means = the per-frame buckets (AI 400 / OBJ 900 / SEAM 2500 us)', 400 <= mean[1] <= 403 and 900 <= mean[2] <= 903 and 2500 <= mean[4] <= 2503, mean[:5])
for a in list(TC) + [0x108FD0, S['OCC_seam_post']]: E.stubs.pop(a, None)

print('== 6 lever registry + a measured-gain slot from a real governor shed')
N = E.r32(S['OCC_lr_ntab'])
tab = [struct.unpack('<6B2xI', E.mem(S['OCC_lr_tab'] + 12 * i, 12)) for i in range(N)]   # fam idx cost adds vis q (the lever's quantity id) ph
FA_B = lambda i: PQ_TICK + i                         # the quantity id of the bucket i (pf_q.h order = the legacy bucket order)
LR = dict(zip(('LTRI', 'RAD', 'DEC', 'RES', 'ODT', 'GEAA', 'IP', 'PTL', 'TL', 'AI', 'SPATH', 'OPATH'), range(12)))
check('12 levers: every live gl[] lever (1 2 4 5 6 7), the 4 lossy CPU levers, the 2 path choices', N == 12 and
      [t[1] for t in tab[:6]] == [1, 2, 4, 5, 6, 7] and [t[1] for t in tab[6:10]] == [0, 1, 2, 3] and [t[0] for t in tab] == [0] * 6 + [1] * 4 + [2] * 2)
check('quantities (lr_tab q; #327): AI -> AI, tick detail -> OBJ, particles -> FXF, interpolation -> IP, GEAA + S-HYB -> SEAM, culler path -> CULL, light clip -> LCLIP',
      tab[LR['AI']][5] == FA_B(1) and tab[LR['TL']][5] == FA_B(2) and tab[LR['PTL']][5] == FA_B(3) and tab[LR['IP']][5] == FA_B(IP) and
      tab[LR['GEAA']][5] == tab[LR['SPATH']][5] == FA_B(4) and tab[LR['OPATH']][5] == FA_B(CULL) and tab[LR['LTRI']][5] == FA_B(LCLIP) and all(tab[LR[n]][5] == 0 for n in ('RAD', 'DEC', 'RES', 'ODT')))   # (no own CPU meter: PQ_NONE, never REST)
check('GPU phases: radius LIT+SPL, decals DC1+DC2, object detail OBJ, GEAA GLOW (POST), particles FXP; resolution every phase',
      tab[LR['RAD']][6] == (1 << 6 | 1 << 10) and tab[LR['DEC']][6] == (1 << 7 | 1 << 9) and tab[LR['ODT']][6] == 1 << 3 and tab[LR['GEAA']][6] == 1 << 22
      and tab[LR['PTL']][6] == 1 << 17 and tab[LR['RES']][6] == 0x1FFFFFF)
check('cost / visual classes: path choices and the light clip have no visual cost; resolution + interpolation are visible (2)',
      all(tab[LR[n]][4] == 0 for n in ('LTRI', 'SPATH', 'OPATH')) and tab[LR['RES']][4] == 2 and tab[LR['IP']][4] == 2 and tab[LR['GEAA']][2] & 4)
E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
E.w32(S['g_res_cur'], 2); E.call(S['OCC_gov_reset'])
for i in range(12): E.mu.mem_write(S['OCC_lr_gain'] + 16 * i, bytes(16))
IPMS, PTMS = 2.0, 6.0
KEEP = [1.0, 0.75, 0.5, 1 / 3, 0.25]
for k in range(int(12 * 30)):                        # CPU-bound 36 ms (2 ms interpolation + 6 ms particles at full rate) at FRAME RATE 30, GPU 15 ms
    pl = E.r32(S['OCC_gov_cl_lv'] + 4); pt = PTMS * KEEP[pl]
    cpu_ms = 28.0 + IPMS + pt; fr_ms = cpu_ms + 0.5
    E.w32(S['OCC_gov_cyc_ip'], (E.r32(S['OCC_gov_cyc_ip']) + int(IPMS * 1000 * TPU)) & 0xffffffff)
    E.w32(S['OCC_gov_cyc_ptl'], (E.r32(S['OCC_gov_cyc_ptl']) + int(pt * 1000 * TPU)) & 0xffffffff)
    E.w32(S['OCC_pf_cyc'] + 4 * (PQ_TICK + 3), (E.r32(S['OCC_pf_cyc'] + 4 * (PQ_TICK + 3)) + int(pt * 1000 * TPU)) & 0xffffffff)   # (the FXF bucket: the particle update's site)
    E.w32(S['g_wait_all'], (E.r32(S['g_wait_all']) + int(0.5 * 1000 * TPU)) & 0xffffffff); E.w32(S['g_gpu_fr_us'], 15000)
    E.call(S['gov_step'], eax=int(fr_ms * 1000 * TPU))
g = struct.unpack('<6h2H', E.mem(S['OCC_lr_gain'] + 16 * LR['PTL'], 16))
gi = struct.unpack('<6h2H', E.mem(S['OCC_lr_gain'] + 16 * LR['IP'], 16))
print('  CL_IP level %d, CL_PTL level %d; lr_gain[PTL] v %s ema %s n %d; lr_gain[IP] n %d; starts %d judged %d' % (E.r32(S['OCC_gov_cl_lv']), E.r32(S['OCC_gov_cl_lv'] + 4),
      g[:3], g[3:6], g[6], gi[6], E.r32(S['OCC_lr_nstart']), E.r32(S['OCC_lr_njudge'])))
check('the governor shed particles (CL_PTL) and its slot measured the relief on its own bucket FXF (0.5..1.5 ms a step); 106e: interpolation '
      '(2 ms metered) never shed, its slot never started', E.r32(S['OCC_gov_cl_lv']) == 0 and gi[6] == 0 and E.r32(S['OCC_gov_cl_lv'] + 4) >= 1 and g[6] >= 1
      and 400 <= g[2] <= 1600 and 400 <= g[0] <= 1600, (g, gi))
print('== 7 hw.py frame attribution decodes this build (the readout the PM / owner use)')
import importlib, json
hw = importlib.import_module('hw')
def rd(sym, n):
    a = S.get(sym, S.get('OCC_' + sym))
    if a is None: raise hw.HwError(sym)
    return struct.unpack('<%dI' % n, E.mem(a, 4 * n))
J = hw.fa_decode(rd); mean = [E.r32((S['OCC_pf_mean'] + 4 * PQ_TICK) + 4 * i) for i in range(NB)]
check('decodes: bucket layout matches, window frames > 0, AI / GEAA means as measured, sum check = cpu',
      J['buckets']['ai']['mean_us'] == mean[1] and J['buckets']['geaa']['mean_us'] == mean[4] and J['window']['frames'] > 0 and
      abs(J['window']['check_sum_us'] - J['window']['cpu_us']) <= len(J['buckets']), J['window'])
check('decodes the registry: 12 levers, particles measured on its own bucket; 106e: interpolation listed, not in the walk',
      len(J['levers']) == 12 and J['levers'][7]['lever'] == 'particles' and J['levers'][7]['buckets'] == ['fx_frame'] and J['levers'][7]['measured']['last']['buckets_us'] == g[2]
      and J['levers'][6]['lever'] == 'interpolation' and J['levers'][6]['buckets'] == ['interp'] and J['levers'][6]['in_walk'] is False and J['levers'][7]['in_walk'] is True)
check('decodes the lever GPU phases (hw.py levers[].gpu_phases = the lr_tab ph word of section 6; a swallowed key breaks it)', J['levers'][LR['RES']].get('gpu_phases') == ['all'] and J['levers'][LR['RAD']].get('gpu_phases') == ['LGT', 'SPL'] and J['levers'][LR['ODT']].get('gpu_phases') == ['OBJ'], [l.get('gpu_phases') for l in J['levers']])
IPJ = J.get('interpolation')
check('106e: the interpolation cost per frame is in the readout (the IP bucket, ~2 ms, never shed)', IPJ is not None and 1950 <= IPJ['mean_us'] <= 2050
      and IPJ['governor'].startswith('never shed'), IPJ)
G_ = J['governor']
check('task 106b: decodes the governor: the last judged step = particles, a gain on its own bucket (verdict kept), the order table (106e: 11 rows, '
      'rank 0 first, no interpolation, GEAA before the radius) and the best reachable limit', G_ is not None and G_['last_judged']['lever'] == 'particles'
      and G_['last_judged']['verdict'] == 'gain (kept)' and len(G_['order']) == 11 and G_['order'][0]['rank'] == 0
      and 'interpolation' not in [o['lever'] for o in G_['order']]
      and [o['lever'] for o in G_['order']].index('geaa_budget') < [o['lever'] for o in G_['order']].index('light_radius') and (not TEL or 'why' in G_), G_ and G_['last_judged'])
check('the owner\'s groups are present (AI, objects, effects, mod: GEAA ...)' + (' incl. sound / scripts / networking (telem)' if TEL else ''),
      all(g in J['groups_us'] for g in ('AI', 'effects / particles', 'mod: GEAA', 'render + other')) and (not TEL or all(g in J['groups_us'] for g in ('sound', 'scripts (hs)', 'networking'))))
json.dumps(J)

print('== 8 task 152: stock-CPU emulation slows OUR regions too (g_slow_pm 1910, g_slow_mode bit 2 region points)')
if not TEL:
    check('no TELEM: no region point, no slw_fn, the thunks have no call (release / playtest untouched)',
          'slow_rpt' not in S and 'OCC_slw_fn' not in S and not [i for i in md.disasm(E.mem(S['OCC_fa_s_tick'] - 0x200, 0x200), S['OCC_fa_s_tick'] - 0x200)
                                                               if i.mnemonic == 'call' and i.op_str.startswith('dword ptr')])
else:
    PM = 1910; F = PM / 1000.0
    D_, W_ = S['OCC_dev_total'], S['g_wait_all']
    E.call(S['dev_boot'])
    E.mu.mem_write(S['g_tl_pmc_ok'], b'\0')
    bw = [i for i in md.disasm(E.mem(S['telem_boot'], 0x300), S['telem_boot']) if i.mnemonic == 'mov' and '0x%x' % S['OCC_slw_fn'] in i.op_str]
    check('telem_boot wires slw_fn -> slow_rpt (C region points); default = a plain ret until then', bw and bw[0].op_str.endswith('0x%x' % S['slow_rpt'])
          and E.mem(E.r32(S['OCC_slw_fn']), 1) == b'\xc3')
    check('boot default g_slow_mode = 5 (markers + region points)', E.r32(S['g_slow_mode']) == 5)
    def rpt_calls(fn, n=0x600):
        a = S[fn]; nxt = min((v for k, v in S.items() if k.startswith('OCC_') and v > a), default=a + n)
        return sum(1 for i in md.disasm(E.mem(a, min(n, nxt - a)), a) if i.mnemonic == 'call' and i.op_str == 'dword ptr [0x%x]' % S['OCC_slw_fn'])
    rc = {f: rpt_calls('OCC_' + f) for f in ('occ_draw', 'se_tsc') if 'OCC_' + f in S}
    check('the culler meter (occ_draw: cyc_r / cyc_t) and SEAM\'s clock read through the region clock (call [slw_fn])', rc.get('occ_draw', 0) >= 2 and rc.get('se_tsc') == 1, rc)
    E.w32(S['OCC_slw_fn'], S['slow_rpt'])
    def vt(): return E.vt_base + E.vt_cpi * E.vt_n
    def arm(pm=PM, mode=5):
        E.w32(S['g_slow_pm'], pm); E.w32(S['g_slow_mode'], mode)
        E.w32(S['g_tl_bp'], vt() & 0xffffffff); E.w32(S['g_tl_bpw'], E.r32(W_)); E.w32(S['g_tl_pbusy'], 0)
    def rd(a): return E.r32(a)
    def dlt(a, b): return (E.r32(a) - b) & 0xffffffff
    N = 400000
    # A: an asm meter (RT_RDTSC): the particle update wrapper, N cycles of work + 100000 before it (outside the region)
    def ptl_cost(c, w=0):
        def f(a): E.vt_base += c; E.w32(W_, E.r32(W_) + w); return 0
        return f
    def ptl_run(cost, pre=100000, wait=0):
        E.stubs[0x10E7A0] = ('particles_update', 1, ptl_cost(cost, wait))
        c0, b0, d0 = rd(S['OCC_gov_cyc_ptl']), rd(S['g_tl_burn']), rd(D_)
        E.vt_base += pre; E.call(S['ptl_upd_wrap'], args=(0x3D088889,))
        return dlt(S['OCC_gov_cyc_ptl'], c0), dlt(S['g_tl_burn'], b0), dlt(D_, d0)
    arm(); m, b, d = ptl_run(N)
    print('  asm meter: N %d -> metered %d (x%.3f), burnt %d, dev (the points\' own cost) %d' % (N, m, m / N, b, d))
    check('asm meter (particles, RT_RDTSC): a region of N cycles meters ~1.91 N (+ < 600 cyc of point tail)', 0 <= m - F * N < 600, m)
    check('the burn covers the region AND the 100000 cycles before it (outside the meter): 0.91 x (N + 100000)', abs(b - 0.91 * (N + 100000)) < 600, b)
    d_on = d
    arm(); m, b, d = ptl_run(N, wait=150000)
    check('a wait inside the region is not burnt: metered = 1.91 x (N - wait) + wait', 0 <= m - (F * (N - 150000) + 150000) < 600, m)
    arm(mode=1); m, b, d1 = ptl_run(N)
    check('old model (g_slow_mode 1): the meter reads native N (the pre-152 behaviour, kept for A/B)', 0 <= m - N < 300 and b == 0, (m, b))
    arm(pm=1000); m, b, d = ptl_run(N)
    check('slow-down off: native N, no burn, no point cost (dev delta = the hook\'s own recorder scope, as in mode 1)', 0 <= m - N < 300 and b == 0 and d == d1, (m, b, d, d1))
    check('the 2 region points\' own cost is booked as dev CPU (task 103 ledger, excluded from busy), small: 0 < dev < 1500 cyc', 0 < d_on - d < 1500, d_on - d)
    E.stubs.pop(0x10E7A0, None)
    # B: a C region clock (SEAM se_tsc = rt_tsc)
    arm(); t0 = E.call(S['OCC_se_tsc']) or E.mu.reg_read(UC_X86_REG_EAX); E.vt_base += N
    E.call(S['OCC_se_tsc']); t1 = E.mu.reg_read(UC_X86_REG_EAX)
    check('C region clock (SEAM se_tsc -> rt_tsc): N cycles between two reads -> ~1.91 N', 0 <= ((t1 - t0) & 0xffffffff) - F * N < 600, (t1 - t0) & 0xffffffff)
    # C: a dev scope costs N: no burn inside it, none for it afterwards
    SC = 0x80F20000
    arm(); b0, d0, t0 = rd(S['g_tl_burn']), rd(D_), vt()
    E.call(S['OCC_dev_begin'], args=(SC,)); dep = rd(S['OCC_dev_depth']); E.vt_base += N
    E.call(S['slow_rpt']); b_in = dlt(S['g_tl_burn'], b0)
    E.call(S['OCC_dev_end'], args=(SC,)); E.call(S['slow_rpt'])
    b1, dd, wall = dlt(S['g_tl_burn'], b0), dlt(D_, d0), vt() - t0
    print('  dev scope: N %d -> wall %d, dev %d, burn %d (inside %d), depth inside %d' % (N, wall, dd, b1, b_in, dep))
    check('dev region costs N (task 103): no region point inside a dev scope (depth 1), the next point burns ~0 for it',
          dep == 1 and b_in == 0 and b1 < 200 and N <= dd < N + 1500 and wall < N + 3000 and rd(S['OCC_dev_depth']) == 0, (dep, b_in, b1, dd, wall))
    # D: nested attribution regions (fa thunks): the real stock tick with costed callees
    for a, c in TC.items(): E.stubs[a] = ('t%x' % a, 1 if a == 0x1138B0 else 0, coststub(c))
    arm(); before = [cyc(i) for i in range(NS)]; d0 = rd(D_)
    E.call(S['OCC_fa_s_tick'])
    dl = [cyc(i) - b for i, b in zip(range(NS), before)]; dd = dlt(D_, d0)
    tk = dl[IDX['tick']]; tsum = sum(TC.values())
    print('  tick: native callees %d -> TICK %d (x%.3f), AI %d (x%.3f), OBJ %d, %d points cost %d dev cyc' % (tsum, tk, tk / tsum, dl[IDX['ai']], dl[IDX['ai']] / 400000.0,
          dl[IDX['obj']], 2 * (len(TC) - 1), dd))
    check('fa thunks: nested buckets each ~1.91 x their work (AI 400000, OBJ 900000; + < 600 cyc)', 0 <= dl[IDX['ai']] - F * 400000 < 600
          and 0 <= dl[IDX['obj']] - F * 900000 < 600, (dl[IDX['ai']], dl[IDX['obj']]))
    check('TICK = 1.91 x (its callees + inline) (inline x 1.91 + point tails < 7000 cyc)', 0 <= tk - F * tsum < 7000, tk - F * tsum)
    off = {n: dl[IDX[n]] - F * TC[a] for n, a in fine.items()}
    check('TELEM fine buckets: each ~1.91 x its callee', all(0 <= v < 600 for v in off.values()), off)
    # E: the governor sees the slowed frame: buckets + REST = cpu_us, each ~1.91 x its work; the GPU wait and dev are not scaled
    REN2 = 2000000
    def frame152():
        E.call(S['OCC_fa_s_tick']); E.call(S['OCC_fa_s_fxf']); E.call(S['OCC_fa_s_seam'], args=(1280, 720, 0, 0))
        E.vt_base += REN2; E.call(S['telem_burn'])           # Halo's render (REST) burnt at the limiter point
        E.vt_base += WT; E.w32(W_, (E.r32(W_) + WT) & 0xffffffff)
        E.call(S['gov_tick'])
    E.stubs[0x108FD0] = ('fxf', 0, coststub(FXC)); E.stubs[S['OCC_seam_post']] = ('seam_post', 0, coststub(SEC))
    arm(); frame152(); frame152()
    L = [E.r32((S['OCC_pf_us'] + 4 * PQ_TICK) + 4 * i) for i in range(NB)]; cpu = E.r32(S['OCC_gov_pf_cpu'])
    work = (tsum + FXC + SEC + REN2) // TPU
    print('  governor: work %d us native -> cpu %d us (x%.3f); TICK %d FXF %d SEAM %d REST %d GOV %d' % (work, cpu, cpu / work, L[0], L[3], L[4], L[REST], L[GOV]))
    check('the buckets + REST = the governor\'s frame CPU exactly (slowed)', sum(L[i] for i in tops) + L[REST] == cpu, (sum(L[i] for i in tops), L[REST], cpu))
    check('governor buckets read stock time: TICK / FXF / SEAM ~1.91 x their work (+ 10 us)',
          all(-1 <= L[i] - F * v <= 10 for i, v in ((0, tsum // TPU), (3, FXC // TPU), (4, SEC // TPU))), L[:5])
    check('frame CPU ~1.91 x the work (REST incl. the governor\'s own code: + 1%); the 4 ms GPU wait not scaled', abs(cpu - F * work) <= 0.01 * F * work + 60, (cpu, F * work))
    for a in list(TC) + [0x108FD0, S['OCC_seam_post']]: E.stubs.pop(a, None)
    E.w32(S['g_slow_pm'], 1000); E.w32(S['g_slow_mode'], 5)

print('== 9 #339 S2: the culler CPU is ONE value (pf_us[PQ_CULL] = its spans + the sampled obj_rect0 leaf scaled by its exact count); gov_meter[0] is no longer a second copy')
from pf_ids import qid
qc, qr = qid(S, 'CULL'), qid(S, 'CULL_RECT')
for a, c in TC.items(): E.stubs[a] = ('t%x' % a, 1 if a == 0x1138B0 else 0, coststub(c))     # (the stock tick's callees and the hooks, as section 4: frame() runs them)
E.stubs[0x108FD0] = ('fxf', 0, coststub(FXC)); E.stubs[S['OCC_seam_post']] = ('seam_post', 0, coststub(SEC))
check('the registry order the asm and hw.py rely on: CULL follows the thunk sites, CULL_RECT is a row after it', qc == PQ_TICK + NS and qr > qc, (qc, qr))
def pfa(sym, q): return S['OCC_' + sym] + 4 * q
CC, RC, NC = 3000000, 240001, 20                    # span cycles, the timed leaf's cycles, the leaf's exact call count (calls 0, 8, 16 were timed: 3; 240001 * 20 does not divide by 3)
rect = RC * NC // 3                                  # the leaf scaled to all its calls (the 64-bit product / timed calls, floored)
E.w32(pfa('pf_cyc', qc), CC); E.w32(pfa('pf_cyc', qr), RC); E.w32(pfa('pf_cnt', qr), NC)
E.w32(S['OCC_gov_meter'], 0)
frame()
want = (CC + rect) // TPU
check('pf_us[CULL] = (spans %d + the leaf %d scaled by 20 calls / 3 timed = %d) cycles / %d per us = %d us' % (CC, RC, rect, TPU, want), E.r32(pfa('pf_us', qc)) == want, E.r32(pfa('pf_us', qc)))
check('pf_us[CULL_RECT] = the scaled leaf alone (%d us); the cycles and the call count are cleared by the frame close' % (rect // TPU),
      E.r32(pfa('pf_us', qr)) == rect // TPU and E.r32(pfa('pf_cyc', qc)) == 0 and E.r32(pfa('pf_cyc', qr)) == 0 and E.r32(pfa('pf_cnt', qr)) == 0)
Lc = [E.r32((S['OCC_pf_us'] + 4 * PQ_TICK) + 4 * i) for i in range(NB)]
check('the readers see the same bytes: pf_us[TICK + CULL] = pf_us[CULL]; the asm pf_cull_us (stats MTR) is its address; gov_meter[0] was not written (0)',
      Lc[CULL] == want and S.get('OCC_pf_cull_us') == pfa('pf_us', qc) and E.r32(S['OCC_gov_meter']) == 0, (Lc[CULL], hex(S.get('OCC_pf_cull_us', 0))))
cpu = E.r32(S['OCC_gov_pf_cpu'])
check('the culler is a top-level bucket: buckets (CULL included) + REST = the governor frame CPU', sum(Lc[i] for i in tops) + Lc[REST] == cpu, (sum(Lc[i] for i in tops), Lc[REST], cpu))
E.call(S['OCC_gov_reset'])
for k in range(50): E.w32(pfa('pf_cyc', qc), 2000000); frame()      # (> one 0.5 s window of ~14 ms frames: the governor OPATH lever reads pf_mean[CULL])
check('the governor window mean of CULL = the per-frame value (2000 us; the lever OPATH reads pf_mean[PQ_CULL])', E.r32(pfa('pf_mean', qc)) == 2000, E.r32(pfa('pf_mean', qc)))
for a in list(TC) + [0x108FD0, S['OCC_seam_post']]: E.stubs.pop(a, None)

print('== 10 #341 S3: GEAA CPU is ONE value: pf_us[SEAM] = the hook (thunk, net of waits) + the record path REC (the REAL seam_rec_part leaf, 1 call in 8); REST no longer holds REC')
qs, qk = qid(S, 'SEAM'), qid(S, 'GEAA_CTR')
qrec = qid(S, 'GEAA_REC')
check('REC and the contrast poll are release rows (an id in every flavour), SEAM is the 5th thunk id', qrec > 0 and qk > 0 and qs == PQ_TICK + 4, (qs, qrec, qk))
E.mu.mem_write(S['OCC_g_seam_on'], b'\1'); E.w32(S['OCC_se_srcmask'], 15)
if 'OCC_seam_src' in S: E.w32(S['OCC_seam_src'], 15)
RC, NREC, WTR = 40000, 20, 25000                      # stubbed sem_record cost (cycles), calls in the frame, the wait booked inside call 8
nrec = [0]
def srec(a):                                          # (sem_record's WORK is the stub; the timed path around it, the leaf in seam_rec_part, is the real code)
    E.vt_base += RC
    if nrec[0] == 8: E.vt_base += WTR; E.w32(S['g_wait_all'], E.r32(S['g_wait_all']) + WTR)
    nrec[0] += 1
    return 0
E.stubs[S['OCC_sem_record']] = ('sem_record', 0, srec)
for a, c in TC.items(): E.stubs[a] = ('t%x' % a, 1 if a == 0x1138B0 else 0, coststub(c))
E.stubs[0x108FD0] = ('fxf', 0, coststub(FXC)); E.stubs[S['OCC_seam_post']] = ('seam_post', 0, coststub(SEC))
def frame341(n, ctr=0):
    """the real frame order: the render-time records (seam_rec_part), the tick, the effects, the SEAM thunk, the interpolation, then gov_tick (pf_frame first, then the dev publishers)"""
    nrec[0] = 0
    for k in range(n): E.call(S['OCC_seam_rec_part'], args=(SCR + 0x100, SCR + 0x200, SCR + 0x300))
    if ctr: E.w32(pfa('pf_cyc', qk), ctr); E.vt_base += ctr                    # (the contrast poll's cycles, booked as its leaf does, and really spent)
    E.call(S['OCC_fa_s_tick']); E.call(S['OCC_fa_s_fxf']); E.call(S['OCC_fa_s_seam'], args=(1280, 720, 0, 0))
    pre = (E.r32(pfa('pf_cyc', qrec)), E.r32(pfa('pf_cnt', qrec)), E.r32(pfa('pf_cyc', qs)))
    E.w32(S['OCC_gov_cyc_ip'], (E.r32(S['OCC_gov_cyc_ip']) + IPC) & 0xffffffff); E.vt_base += IPC
    E.vt_base += REN
    E.vt_base += WT; E.w32(S['g_wait_all'], (E.r32(S['g_wait_all']) + WT) & 0xffffffff)
    E.call(S['gov_tick'])
    return pre
E.call(S['gov_tick']); frame341(NREC)                  # (a warm-up frame)
CTR = 90000
E.w32(S['OCC_seam_cpu_us'], 0); E.w32(S['OCC_seam_cpu_n'], 0); E.w32(S['OCC_pf_seam_ovl'], 1)   # (the hook ran with an overlay up: seam.c sets pf_seam_ovl at its tail)
leaf, ncall, hook = frame341(NREC, CTR)
timed = (NREC + 7) // 8
check('the real seam_rec_part counted every call (%d) and timed 1 in 8 (%d timed: calls 0, 8, 16); the wait inside call 8 is NOT in its cycles (net: leaf = %d x %d + floor)' % (NREC, timed, timed, RC),
      ncall == NREC and timed * RC <= leaf < timed * RC + 3 * 400, (ncall, leaf))
rec = leaf * NREC // timed + CTR                       # the leaf scaled by its exact count + the exact contrast poll
Lr = [E.r32((S['OCC_pf_us'] + 4 * PQ_TICK) + 4 * i) for i in range(NB)]
cpu = E.r32(S['OCC_gov_pf_cpu'])
check('pf_us[SEAM] = (the hook %d + REC %d) cycles / %d per us = %d us: one value' % (hook, rec, TPU, (hook + rec) // TPU), E.r32(pfa('pf_us', qs)) == (hook + rec) // TPU, (E.r32(pfa('pf_us', qs)), hook, rec))
check('pf_us[GEAA_REC] = REC alone (%d us); the cycles and counts of REC and the contrast poll are cleared by the frame close' % (rec // TPU),
      E.r32(pfa('pf_us', qrec)) == rec // TPU and all(E.r32(pfa(a, q)) == 0 for a, q in (('pf_cyc', qrec), ('pf_cnt', qrec), ('pf_cyc', qk), ('pf_cnt', qk), ('pf_cyc', qs))))
check('the reader pf_us[geaa] is the same value, and the lever meters read it (lr_tab q of GEAA and S-HYB = SEAM)', Lr[IDX['seam']] == E.r32(pfa('pf_us', qs)) and
      all(struct.unpack('<6B2xI', E.mem(S['OCC_lr_tab'] + 12 * i, 12))[5] == qs for i in (5, 10)))
check('REC is out of REST: the buckets (SEAM incl. REC) + REST = the frame CPU, and REST is the render cost only (%d us + < 60), not + REC' % (REN // TPU),
      sum(Lr[i] for i in tops) + Lr[REST] == cpu and 0 <= Lr[REST] - REN // TPU < 60, (sum(Lr[i] for i in tops), Lr[REST], cpu))
check('the stats readout (seam_cpu_us / n, the sums 61_stats averages) = the frame close\'s pf_us[SEAM], booked once, pf_seam_ovl cleared; no hook-side clock',
      E.r32(S['OCC_seam_cpu_us']) == E.r32(pfa('pf_us', qs)) and E.r32(S['OCC_seam_cpu_n']) == 1 and E.r32(S['OCC_pf_seam_ovl']) == 0, (E.r32(S['OCC_seam_cpu_us']), E.r32(S['OCC_seam_cpu_n'])))
frame341(NREC, CTR)
check('a frame whose hook did not set pf_seam_ovl books no readout sample (n stays 1)', E.r32(S['OCC_seam_cpu_n']) == 1)
frame341(0)
check('no records in a frame: REC is 0 and SEAM is the hook alone (no stale value from the frame before)', E.r32(pfa('pf_us', qrec)) == 0 and abs(E.r32(pfa('pf_us', qs)) - SEC // TPU) <= 3, (E.r32(pfa('pf_us', qrec)), E.r32(pfa('pf_us', qs))))
E.call(S['OCC_gov_reset'])
for k in range(50): frame341(NREC, CTR)
mean = E.r32(pfa('pf_mean', qs))
check('the governor window mean of SEAM includes REC (the GEAA / S-HYB lever meters read pf_mean[SEAM]): %d us' % mean, abs(mean - (SEC + rec) // TPU) <= 12, mean)
for a in list(TC) + [0x108FD0, S['OCC_seam_post'], S['OCC_sem_record']]: E.stubs.pop(a, None)

print('== 11 #351 S5c: the stats page rows END TO END (the hooks book cycles / events, gov_tick closes the frame, the governor window publishes the mean); the sample rows by window delta')
qp, qt, qo, qv, qfl = [qid(S, n) for n in ('PACE_WAIT', 'TEAR', 'OVL_CPU', 'VBL_WAIT', 'FLARE_WAIT')]
qb, qsp, qpe, qog = [qid(S, n) for n in ('GPU_BUSY', 'GPU_SPAN', 'GPU_PERIOD', 'OVL_GPU')]
check('the sample rows are the LAST rows above the marker (the per-frame window loop stops below GPU_BUSY: no sum, maximum or jitter for them)', qb > max(qp, qt, qo, qv, qfl) and qog > qpe > qsp > qb, (qb, qog))
for a, c in TC.items(): E.stubs[a] = ('t%x' % a, 1 if a == 0x1138B0 else 0, coststub(c))
E.stubs[0x108FD0] = ('fxf', 0, coststub(FXC)); E.stubs[S['OCC_seam_post']] = ('seam_post', 0, coststub(SEC))
E.call(S['OCC_gov_reset'])
PACE, OVLC, TEARS, VBL, FLR = 4000000, 600000, 3, 1500000, 90000
SPAN, PER, OVG, PH3, CP25 = 8000, 16000, 500, 2000, 300
def sample():                                         # (what 49_gpu_markers.asm gpu_frame adds per read-back sample)
    for sym, q, v in (('pf_ps', qsp, SPAN), ('pf_ps', qpe, PER), ('pf_ps', qog, OVG), ('pf_pn', qb, 1), ('pf_pn', qpe, 1), ('pf_pn', qog, 1)): E.w32(pfa(sym, q), E.r32(pfa(sym, q)) + v)
    E.w32(S['OCC_pf_gph_us'] + 4 * 3, E.r32(S['OCC_pf_gph_us'] + 4 * 3) + PH3); E.w32(S['OCC_pf_gph_cpu'] + 4 * 25, E.r32(S['OCC_pf_gph_cpu'] + 4 * 25) + CP25)
ps0 = E.r32(pfa('pf_ps', qp)), E.r32(pfa('pf_ps', qo)), E.r32(pfa('pf_ps', qt))
for k in range(60):
    E.w32(pfa('pf_cyc', qp), PACE); E.w32(pfa('pf_cyc', qo), OVLC); E.w32(pfa('pf_cnt', qt), TEARS); E.w32(pfa('pf_ps', qv), E.r32(pfa('pf_ps', qv)) + VBL); E.w32(pfa('pf_ps', qfl), E.r32(pfa('pf_ps', qfl)) + FLR)   # (the asm hooks add these two straight into the period sums)
    sample(); frame()
check('pf_us[PACE_WAIT / OVL_CPU / TEAR / VBL_WAIT / FLARE_WAIT] = the booked cycles / %d per us (TEAR: the events) after one frame through gov_tick' % TPU,
      [E.r32(pfa('pf_us', q)) for q in (qp, qo, qt, qv, qfl)] == [PACE // TPU, OVLC // TPU, TEARS, VBL // TPU, FLR // TPU], [E.r32(pfa('pf_us', q)) for q in (qp, qo, qt, qv, qfl)])
check('the booked cycles / events are cleared by the frame close (the hooks start from 0 each frame; VBL_WAIT and FLARE_WAIT are period sums the close follows by their change)', all(E.r32(pfa(a, q)) == 0 for a, q in (('pf_cyc', qp), ('pf_cyc', qo), ('pf_cnt', qt))))
d = (E.r32(pfa('pf_ps', qp)) - ps0[0]) & 0xffffffff, (E.r32(pfa('pf_ps', qo)) - ps0[1]) & 0xffffffff, E.r32(pfa('pf_ps', qt)) - ps0[2]
check('the old page period sums still add the raw amount per frame (60 frames): PACE_WAIT %d, OVL_CPU %d cycles, TEAR %d' % (60 * PACE, 60 * OVLC, 60 * TEARS), d == ((60 * PACE) & 0xffffffff, 60 * OVLC, 60 * TEARS), d)
means = [E.r32(pfa('pf_mean', q)) for q in (qp, qo, qt, qv, qfl)]
check('the governor window mean (what the new page shows) = the per-frame value: PACE %d OVL_CPU %d TEAR %d VBL %d FLARE %d us' % (PACE // TPU, OVLC // TPU, TEARS, VBL // TPU, FLR // TPU),
      means == [PACE // TPU, OVLC // TPU, TEARS, VBL // TPU, FLR // TPU], means)
sm = [E.r32(pfa('pf_mean', q)) for q in (qsp, qpe, qog)]
check('the sample rows: window mean = the delta of the sums / the delta of the samples: SPAN %d PERIOD %d OVL_GPU %d us' % (SPAN, PER, OVG), sm == [SPAN, PER, OVG], sm)
check('the phase columns: pf_wph_us[3] = %d, pf_wph_cpu[UPSC] = %d, the window samples pf_gnw > 0' % (PH3, CP25),
      E.r32(S['OCC_pf_wph_us'] + 12) == PH3 and E.r32(S['OCC_pf_wph_cpu'] + 100) == CP25 and E.r32(S['OCC_pf_gnw']) > 0, (E.r32(S['OCC_pf_wph_us'] + 12), E.r32(S['OCC_pf_wph_cpu'] + 100), E.r32(S['OCC_pf_gnw'])))
for k in range(60): E.w32(pfa('pf_cyc', qp), PACE); frame()                  # (a window without a read-back sample: no sample, no mean; per-frame rows go on)
check('a window with NO sample: pf_gnw = 0 and the sample means are 0 (the page prints "-"), the per-frame mean goes on', E.r32(S['OCC_pf_gnw']) == 0 and E.r32(pfa('pf_mean', qsp)) == 0 and E.r32(pfa('pf_mean', qp)) == PACE // TPU)
for a in list(TC) + [0x108FD0, S['OCC_seam_post']]: E.stubs.pop(a, None)

print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
sys.exit(1 if fails else 0)
