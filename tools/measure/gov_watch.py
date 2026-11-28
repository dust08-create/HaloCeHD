#!/usr/bin/env python3
"""gov_watch.py builds/<tag>.syms [n] [interval_s] : print the governor's view every interval: CPU / GPU window means,
bottleneck, state, discrete levers (the culler is not one since gov12 M0), lossy CPU levers (ip, particles, tick detail, AI perception) + their next-step estimates, the
significance threshold and the counters (declined / held / probes / kept). Run from mod/."""
import sys, os, time, re, struct
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # B4: libs (prof_run, ...) stay in tools/
import prof_run as PR
syms = sys.argv[1]; n = int(sys.argv[2]) if len(sys.argv) > 2 else 8; dt = float(sys.argv[3]) if len(sys.argv) > 3 else 5
A = {}
for l in open(syms):
    m = re.match(r'OCC_(\w+)\s+equ\s+0x([0-9a-f]+)', l)
    if m: A[m.group(1)] = int(m.group(2), 16)
ST = {0: 'under/ok', 1: 'kept', 2: 'reverted', 3: 'shed', 4: 'over, nothing worth it', 5: 'restore', 6: 'chain', 7: 'cpu work back',
      8: 'visible back (CPU-bound)', 9: 'res down', 10: 'res up', 11: 'res up undone', 12: 'cpu shed + res down',
      13: 'lossy cpu shed', 14: 'lossy cpu back', 15: 'lossy cpu undone', 16: 'lossy back held'}
p0 = PR.r32(A['telem_presents']); t0 = time.time()
for k in range(n):
    time.sleep(dt)
    lv = struct.unpack('<8I', PR.peek(A['gov_lv'], 32)); cl = struct.unpack('<4I', PR.peek(A['gov_cl_lv'], 16))
    lv = 'occ %d ltri %d rad %d dec %d res %d odt %d geaa %d' % (lv[0], lv[1], lv[2], lv[4], lv[5], lv[6], lv[7])   # (slot 0 GL_OCC: reserved since gov12 M0, always 0 - HW step 6 checks it; 3 GL_SPEC: task 009; 7 GL_SEAM = the GEAA lever since task 078c)
    est = struct.unpack('<4I', PR.peek(A['gov_cl_est'], 16))
    v = {x: PR.r32(A[x]) for x in ('gov_last_cpu', 'gov_last_gpu', 'gov_last_target', 'gov_last_state', 'gov_last_bn', 'gov_declined',
                                   'gov_sig_last', 'gov_probes', 'gov_kept', 'gov_cs_held', 'telem_presents')}
    t1 = time.time(); fps = (v['telem_presents'] - p0) / (t1 - t0); p0, t0 = v['telem_presents'], t1
    print('%5.1f fps  cpu %5.1f gpu %5.1f ms  %s  %-24s lv %s  lossy %s est %s us  sig %d  declined %d held %d probes %d kept %d' % (
        fps, v['gov_last_cpu'] / 1000, v['gov_last_gpu'] / 1000, 'GPU' if v['gov_last_bn'] == 2 else 'CPU', ST.get(v['gov_last_state'], v['gov_last_state']),
        lv, cl, est, v['gov_sig_last'], v['gov_declined'], v['gov_cs_held'], v['gov_probes'], v['gov_kept']), flush=True)
