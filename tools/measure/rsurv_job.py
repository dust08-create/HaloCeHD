#!/usr/bin/env python3
"""rsurv_job.py BUILD [--paths 1,2,3,4] [--xbe NAME] [--win-mb N] [--win-kb N] [--wait-presents N] [--tag NAME]   - #611 (#609 D1, P1): the RAM survival map.
For each PATH the job pokes the probe (src/dev/rsurv.c, a TELEM build BUILD) and waits for the console to come back:
  1 quick reboot (telem_kexec) into this xbe, or into D:\\NAME with --xbe (a small image shortens the loader's footprint; it must be a TELEM build with rsurv.c to compare)
  2 the warm SMC reset (smc_reset_polled)      3 a 0xCF9 reset      4 a quick reboot after MmPersistContiguousMemory over all RAM except the window --win-mb (base, MB) / --win-kb (size, KB)
The probe hashes every 4 KB page before the reset (D:\\rsurv_tab.bin), the next boot hashes again and writes D:\\rsurv_res.bin; the job pulls it to telemetry/rsurv/ and prints the survival ranges
(docs/modules/dump.md). Path 4 is the only risky one: the probe flushes a stage word to the table BEFORE every persist call, so after a hang and the owner's power cycle,
`rsurv_job.py --recover` pulls D:\\rsurv_tab.bin and prints how far it got. Never run the console jobs from an agent: the PM runs this (about 25 min of console time for paths 1-3, +5 min for path 4).
  python tools\\measure\\rsurv_job.py t611t --paths 1,2,3        job line: {"owner":"pm","script":"tools/measure/rsurv_job.py","args":["t611t","--paths","1,2,3"]}
Exit 0 = every path gave a result; 1 = a path gave none; 3 = the console did not come back (latch set, as crash_test_job)."""
import argparse, os, re, struct, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PATHS = {1: 'quick reboot (telem_kexec)', 2: 'SMC reset (smc_reset_polled)', 3: '0xCF9 reset', 4: 'quick reboot after MmPersistContiguousMemory'}
STATES = {0: 'changed', 1: 'same', 2: 'zeroed', 3: 'zero-same'}       # 2 bits per page: bit 0 = unchanged, bit 1 = the page is all zero now
HDR = 512
RMAGIC, TMAGIC = 0x31525352, 0x31565352


# ---------------------------------------------------------------------------------------------- pure decoding (tests/host/test_rsurv_611.py)
def parse_result(data):
    """D:\\rsurv_res.bin -> dict: header fields, markers, states (one 0..3 per page)"""
    if len(data) < HDR: raise ValueError('result too short: %d B' % len(data))
    h = struct.unpack('<128I', data[:HDR])
    if h[0] != RMAGIC: raise ValueError('bad result magic %#x' % h[0])
    n = h[3]
    need = HDR + ((n + 15) // 16) * 4
    if len(data) < need: raise ValueError('result has %d B, %d pages need %d' % (len(data), n, need))
    words = struct.unpack('<%dI' % ((n + 15) // 16), data[HDR:need])
    states = [(words[i >> 4] >> ((i & 15) * 2)) & 3 for i in range(n)]
    marks = [dict(phys=h[32 + 5 * i], pages=h[33 + 5 * i], intact=h[34 + 5 * i], zero=h[35 + 5 * i], other=h[36 + 5 * i]) for i in range(min(h[19], 16))]
    return dict(path=h[2], pages=n, seq=h[4], tick_pre=h[5], tick_now=h[6], when=h[7], img_pre=(h[8], h[9]), img_now=(h[10], h[11]), avail_pre=h[12], avail_now=h[13],
                counts=list(h[14:18]), unmapped=h[18], cyc_pre=h[20] | h[21] << 32, cyc_now=h[22] | h[23] << 32, win_mb=h[24], win_kb=h[25], stage=h[26],
                markers=marks, states=states)


def runs(states, classes=None):
    """run-length list [(state, first_page, pages)]; classes maps a state to its merged class (default: each state alone)"""
    out = []
    for i, s in enumerate(states):
        c = classes[s] if classes else s
        if out and out[-1][0] == c: out[-1][2] += 1
        else: out.append([c, i, 1])
    return [tuple(r) for r in out]


def _mb(pages): return pages * 4096 / 1048576.0


def report(r, min_pages=16, mhz=733.0):
    """the text the PM files on the ticket"""
    n = r['pages']; c = r['counts']; st = r['states']; L = []
    L.append('PATH %d (%s) seq %d: %d pages (%.0f MB), compared at %s, %d ms after the table' % (
        r['path'], PATHS.get(r['path'], '?'), r['seq'], n, _mb(n), 'the ini load (early)' if r['when'] == 1 else 'the first Present (late)', (r['tick_now'] - r['tick_pre']) & 0xFFFFFFFF))
    for k in range(4): L.append('  %-9s %6d pages %7.1f MB  %5.1f %%' % (STATES[k], c[k], _mb(c[k]), 100.0 * c[k] / n if n else 0))
    info = c[0] + c[1] + c[2]                                       # pages that were non-zero before or are non-zero now: a zero page that stays zero proves nothing
    L.append('  survived (same, non-zero) = %.1f %% of the %d pages that carried data before or after; unmapped chunks: %d pages' % (100.0 * c[1] / info if info else 0, info, r['unmapped']))
    ib, isz = r['img_pre']; nb, nsz = r['img_now']
    L.append('  image before: base %#x size %#x; after: base %#x size %#x; available pages %d -> %d' % (ib, isz, nb, nsz, r['avail_pre'], r['avail_now']))
    if isz:                                                          # the loader's own footprint vs the kernel's: what a smaller next image would NOT have touched
        lo, hi = ib >> 12, (ib + isz + 0xFFF) >> 12
        inside = [0] * 4; outside = [0] * 4
        for i, s in enumerate(st): (inside if lo <= i < hi else outside)[s] += 1
        L.append('  changed inside the image extent [%#x, %#x): %d pages (%.1f MB); changed OUTSIDE it (kernel / loader / game): %d pages (%.1f MB), of %d outside'
                 % (ib, ib + isz, inside[0] + inside[2], _mb(inside[0] + inside[2]), outside[0] + outside[2], _mb(outside[0] + outside[2]), n - (hi - lo)))
    if r['path'] == 4: L.append('  persist window: %d MB + %d KB; stage reached %#x (1 table written, 0x100|n persisting 4 MB chunk n, 0x200 all persisted)' % (r['win_mb'], r['win_kb'], r['stage']))
    cls = {0: 'X', 1: 'S', 2: 'X', 3: 'S'}                           # X = lost (changed), S = kept
    big = [x for x in runs(st, cls) if x[2] >= min_pages]
    small = sum(1 for x in runs(st, cls) if x[2] < min_pages)
    L.append('  ranges (X lost, S kept; runs of >= %d pages = %d KB; %d shorter runs not listed):' % (min_pages, min_pages * 4, small))
    for s, a, k in big: L.append('    %s %#010x-%#010x %7.2f MB' % (s, a << 12, (a + k) << 12, _mb(k)))
    if r['markers']:
        L.append('  markers (pattern keyed to the physical address: intact = survived; zero = zeroed; other = overwritten):')
        for m in r['markers']: L.append('    %#010x %2d pages: intact %d, zero %d, other %d' % (m['phys'], m['pages'], m['intact'], m['zero'], m['other']))
    else: L.append('  markers: none could be reserved')
    for nm, cy in (('before', r['cyc_pre']), ('after', r['cyc_now'])):
        if cy: L.append('  hash pass %s: %.1f Mcycles = %.0f MB/s at %.0f MHz' % (nm, cy / 1e6, n * 4096 / 1048576.0 / (cy / (mhz * 1e6)), mhz))
    return '\n'.join(L)


def table_stage(data):
    """--recover: D:\\rsurv_tab.bin header -> (path, pages, window_mb, window_kb, stage) or None when the table is spent / absent"""
    if len(data) < 64: return None
    h = struct.unpack('<16I', data[:64])
    if h[0] != TMAGIC: return None
    return dict(path=h[2], pages=h[3], seq=h[4], stage=h[7], win_mb=h[14], win_kb=h[15])


# ---------------------------------------------------------------------------------------------- the job
def _u32(v): return struct.pack('<I', v).hex()


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--paths', default='1,2,3'); ap.add_argument('--xbe', default='')
    ap.add_argument('--win-mb', type=int, default=64); ap.add_argument('--win-kb', type=int, default=16384)
    ap.add_argument('--wait-presents', type=int, default=700); ap.add_argument('--tag', default=''); ap.add_argument('--recover', action='store_true')
    a = ap.parse_args(argv)
    paths = [int(x) for x in a.paths.split(',') if x]
    if not a.recover and (not a.build or not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', a.build) or not paths or any(p not in PATHS for p in paths)): sys.exit(__doc__)
    if a.xbe and not re.fullmatch(r'[A-Za-z0-9_.-]{1,22}', a.xbe): sys.exit('bad --xbe name')
    import hw, crash_test_job as C
    tag = a.tag or time.strftime('%m%d_%H%M')
    outdir = 'mod/telemetry/rsurv'
    def pull(name, local):
        rel = '%s/%s' % (outdir, local); _, here = hw._local(rel); os.makedirs(os.path.dirname(here), exist_ok=True)
        hw.get(name, local=rel, overwrite=True)
        with open(here, 'rb') as f: return f.read()
    def presents(): return struct.unpack('<I', bytes.fromhex(hw.peek('telem_presents', 4)['hex']))[0]
    def wait_presents(n, limit=240):
        t0 = time.time()
        while time.time() - t0 < limit:
            try:
                if presents() >= n: return True
            except Exception as e: print('presents:', str(e)[:100], flush=True)
            time.sleep(5)
        return False
    tok = hw.acquire('pm', task='rsurv', ttl=2400); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    hw.OWNER, hw.TOKEN = 'pm', t
    if a.recover:
        d = pull('rsurv_tab.bin', 'recover_%s_tab.bin' % tag); print('TABLE', table_stage(d), flush=True)
        try: hw.release('pm', t)
        except Exception as e: print('release failed', e, flush=True)
        return 0
    print('ensure_build', hw.ensure_build(a.build), flush=True)
    bad = 0
    for p in paths:
        if not wait_presents(a.wait_presents): print('RESULT path %d: the build never reached Present %d' % (p, a.wait_presents), flush=True); bad += 1; continue
        seq = int(time.time()) & 0x7FFFFFFF
        hw.poke('rs_seq', _u32(seq))
        hw.poke('rs_xbe', (a.xbe.encode() if p in (1, 4) else b'').ljust(24, b'\0').hex())
        if p == 4: hw.poke('rs_w_mb', _u32(a.win_mb)); hw.poke('rs_w_kb', _u32(a.win_kb))
        print('path %d (%s): poke rs_req' % (p, PATHS[p]), flush=True)
        hw.poke('rs_req', _u32(p), verify=False)
        time.sleep(2)
        res = C.wait_back(C.ping_held)
        for e in res['errors'][-3:]: print('poll', e, flush=True)
        if not res['back']:
            code = C.hang(res)
            if p == 4: print('path 4 hung: after the owner power cycle and console-up, run rsurv_job.py --recover to read how far the persist loop got', flush=True)
            try: hw.release('pm', t)
            except Exception as e: print('release failed', e, flush=True)
            return code
        print('back as %s after %.0f s' % (res['back'], res['seconds']), flush=True)
        try:
            print('rs_s', hw.peek('rs_s', 68)['hex'], flush=True)
            r = parse_result(pull('rsurv_res.bin', '%s_p%d.bin' % (tag, p)))
            if r['seq'] != seq: print('WARN: result seq %d is not this run (%d)' % (r['seq'], seq), flush=True)
            print(report(r), flush=True)
        except Exception as e:
            print('RESULT path %d: no result (%s: %s)' % (p, type(e).__name__, str(e)[:160]), flush=True); bad += 1
    rc = C.clean_after_return(t)
    return rc or (1 if bad else 0)


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
