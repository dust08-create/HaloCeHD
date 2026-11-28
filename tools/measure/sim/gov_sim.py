#!/usr/bin/env python3
"""gov_sim.py - replay a telemetry capture's frames through src/gov.c (compiled natively by this script) under
different controller policies and machine models, and tabulate how close each gets to the frame-rate target.

  python3 tools/measure/sim/gov_sim.py mod/telemetry/telem_X.bin [--F 0.6,0.75,0.9] [--cpu 1,1.87]

Model (per frame, from the capture at 720p, levers 0): GPU(p) = gpu * (1 - F + F p) (F = pixel-bound share, unknown
-> swept), the culler is not a lever any more (gov12 M0: it always runs, level 0, saves nothing; --occ-g and the "occ"
output are kept for the interface), CPU x cpu scale (1.87 =
stock 733 MHz, measured ground truth), frame = max(CPU, GPU) rounded up to 60 Hz refreshes, >= the 30 FPS target."""
import os, sys, subprocess, argparse, json, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(HERE, '..', '..'))
import telem_parse
ap = argparse.ArgumentParser(); ap.add_argument('capture'); ap.add_argument('--F', default='0.6,0.8,0.95'); ap.add_argument('--cpu', default='1,1.87')
ap.add_argument('--occ-g', type=float, default=1.0); ap.add_argument('--aim', default='86'); ap.add_argument('--head', default='12'); ap.add_argument('--minH', type=int, default=360)
a = ap.parse_args()
exe = os.path.join(tempfile.gettempdir(), 'gov_sim_bin')
subprocess.check_call(['gcc', '-O2', '-o', exe, os.path.join(HERE, 'gov_sim.c'), '-lm'])
F = [f for f in telem_parse.parse(a.capture)['frames'] if f['active'] and f['gpu_us']]
trace = ''.join('%d %d %d\n' % (f['cpu_us'], f['gpu_us'], f['culler_us']) for f in F)
POL = [('gov7 (no res)', 0, 0, 0, 0)] + [('model aim %s' % x, 1, 1, x, 12) for x in a.aim.split(',')] + [('history head %s' % x, 2, 1, 86, x) for x in a.head.split(',')]
print('%d frames from %s' % (len(F), a.capture))
print('%-6s %-5s %-17s | %7s %6s %6s %5s %6s %6s %5s' % ('cpu x', 'F', 'policy', '@30fps', 'fps', 'H', 'occ', 'cpu', 'gpu', 'chg'))
for cs in [float(x) for x in a.cpu.split(',')]:
    for fv in [float(x) for x in a.F.split(',')]:
        for name, pol, res, aim, head in POL:
            r = json.loads(subprocess.run([exe, str(pol), '1', str(fv), str(a.occ_g), str(cs), str(res), str(a.minH), '1', str(aim), str(head)], input=trace, capture_output=True, text=True).stdout)
            print('%-6.2f %-5.2f %-17s | %6.1f%% %6.2f %6.0f %5.2f %6.1f %6.1f %5d' % (cs, fv, name, 100 * r['at_target'], r['fps'], r['mean_h'], r['occ'], r['cpu'], r['gpu'], r['res_changes']))
