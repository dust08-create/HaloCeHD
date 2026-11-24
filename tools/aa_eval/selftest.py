#!/usr/bin/env python3
"""selftest.py - proves the harness plumbing on the task 022 HW captures (docs/hw/img/022/) + the synthetic scene.

  python3 tools/aa_eval/selftest.py [--out telemetry/aa_eval/selftest]      (~1 min; exit 1 on any FAIL)

1. rc: encode(TFAA 1X symbolic) == the words built from tfaa.c's macros.
2. screen: the simulated TFAA 1X on the HW no-AA capture vs the HW TFAA 1X capture (b30 / gpu2 720), outside the HUD.
3. score on REAL captures with a STAND-IN reference (no 4X SS capture exists yet): the b30 1080I no-AA capture,
   area-downsampled to 720 and ECC-aligned (2.25 samples / px, another load and tick, ~0.5 px registration): plumbing
   only, the numbers mean nothing. Entries: HW TFAA 1X, simulated TFAA 1X, the masked demo, canaries; noise floor from
   a synthetic repeat (the 022 noise region x 22..1094, y 218..373 perturbed).
4. crawl zero point on real captures: integer-pixel pseudo-steps (crops moved by 1 px) -> every mode's crawl ~ 0.
5. synthetic scene with a true SS: static and motion canary checks must be VALID (ideal first, blurs below TFAA 1X and
   no-AA, TFAA 1X below no-AA); the whole-image FLIP blur trap is shown (reported).
6. rank over the synthetic + stand-in results with a fake cost table (DQ / remeasure / ok paths)."""
import argparse, json, os, shutil, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import common as C, rc, screen, score, crawl, rank, synth
import cv2

IMG = os.path.join(ROOT, 'docs', 'hw', 'img', '022')
FAILS = []


def check(name, ok, info=''):
    print('%s %s %s' % ('PASS' if ok else 'FAIL', name, info)); ok or FAILS.append(name); return ok


def standin_ref(noaa_720, hi):
    d = cv2.resize(hi, (noaa_720.shape[1], noaa_720.shape[0]), interpolation=cv2.INTER_AREA)
    H = C.estimate_warp(d, noaa_720, mode='affine')
    return C.warp(d, H), H


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument('--out', default=os.path.join(ROOT, 'telemetry', 'aa_eval', 'selftest'))
    a = ap.parse_args(argv); os.makedirs(a.out, exist_ok=True); summary = {}
    # 1
    check('rc: encode(TFAA1X_PS) == tfaa.c macro words', rc.encode(rc.TFAA1X_PS) == rc.tfaa1x_words_from_macros())
    # 2
    for sc in ('b30', 'gpu2'):
        n, t = C.load(os.path.join(IMG, sc + '_720_noaa.png')), C.load(os.path.join(IMG, sc + '_720_tfaa.png'))
        o, rep = screen.run(screen.TFAA1X, n)
        d = np.abs(o - t).max(2) * 255; keep = ~C.dilate(C.hud_mask(n.shape), 2)
        frac = float((d[keep] <= 2.0).mean()); bad = int((d[keep] > 2.0).sum())
        summary['screen_vs_hw_' + sc] = {'within_2_levels': frac, 'px_over_2': bad, 'hw_changed': int((np.abs(t - n).max(2) > 0).sum()),
                                         'sim_changed': int(((np.abs(o - n).max(2) > 0) & keep).sum()), 'est_ms': rep['est_ms_b30_720']}
        check('screen: simulated TFAA 1X == HW TFAA 1X within 2 levels outside the HUD (%s)' % sc, frac > 0.999, summary['screen_vs_hw_' + sc])
    # 3
    n = C.load(os.path.join(IMG, 'b30_720_noaa.png')); t = C.load(os.path.join(IMG, 'b30_720_tfaa.png'))
    ref, H = standin_ref(n, C.load(os.path.join(IMG, 'b30_1080_noaa.png')))
    rep_n = n.copy(); rep_n[218:374, 22:1095] = np.clip(rep_n[218:374, 22:1095] + 3.0 / 255 * np.sign(np.sin(np.arange(1073) / 7.0))[None, :, None], 0, 1)
    sim1x, _ = screen.run(screen.TFAA1X, n); demo, _ = screen.run(json.load(open(os.path.join(HERE, 'examples', 'masked_demo.json'))), n)
    r3, (valid, E, B) = score.score(ref, n, {'tfaa1x': (t, []), 'sim_tfaa1x': (sim1x, []), 'masked_demo': (demo, [])},
                                   noaa_rep=[rep_n], with_canaries=True)
    r3['scene'] = 'b30_standin'; C.dump(r3, os.path.join(a.out, 'static_b30_standin.json'))
    score.crops(os.path.join(a.out, 'crops_b30'), ref, n, {'tfaa1x': t, 'masked_demo': demo}, E)
    summary['static_b30_standin'] = {k: round(r3['entries'][k]['static'], 4) for k in r3['order']}
    summary['static_b30_standin_noise'] = r3['noise_floor']
    check('score: runs on real captures (stand-in ref), noise mask removes the perturbed region',
          r3['pixels']['valid'] < n.shape[0] * n.shape[1] - 156 * 1073 and r3['noise_floor'].get('noaa_repeat') is not None, r3['pixels'])
    # 4
    d4 = os.path.join(a.out, 'seq_int'); shutil.rmtree(d4, True); os.makedirs(d4)
    for k in range(4):
        for nm, im in (('noaa', n), ('ss4', ref), ('tfaa1x', t)):
            C.save(os.path.join(d4, 'step%02d_%s.png' % (k, nm)), im[100:600, 100 + k:1100 + k])
    r4, _ = crawl.evaluate(crawl.load_dir(d4), hud='none')
    summary['crawl_integer_steps'] = {m: round(v['crawl'], 5) for m, v in r4['entries'].items()}
    check('crawl: integer-pixel steps of real captures -> crawl ~ 0 for every mode', max(v['crawl'] for v in r4['entries'].values()) < 0.005,
          summary['crawl_integer_steps'])
    # 5
    sn, sr = synth.frame(0.3, 0.1); st, _ = screen.run(screen.TFAA1X, sn)
    sd, _ = screen.run(json.load(open(os.path.join(HERE, 'examples', 'masked_demo.json'))), sn)
    r5, _ = score.score(sr, sn, {'tfaa1x': (st, []), 'masked_demo': (sd, [])}, hud='none', with_canaries=True)
    r5['scene'] = 'synth'; C.dump(r5, os.path.join(a.out, 'static_synth.json'))
    summary['static_synth'] = {k: round(r5['entries'][k]['static'], 4) for k in r5['order']}
    summary['whole_image_flip_synth'] = {k: round(r5['entries'][k]['diag_flip_whole'], 5) for k in r5['order']}
    check('score: synthetic canaries valid (static)', r5['canary_check']['valid'], r5['canary_check'])
    wf = summary['whole_image_flip_synth']
    print('     whole-image FLIP alone (the rules\' original metric): blur3 %.5f vs TFAA 1X %.5f -> %s' % (
          wf['canary_blur3'], wf['tfaa1x'], 'the blur WINS: the trap is real' if wf['canary_blur3'] < wf['tfaa1x'] else 'no trap in this scene'))
    d5 = os.path.join(a.out, 'seq_synth'); shutil.rmtree(d5, True); os.makedirs(d5)
    for k in range(8):
        sn, sr = synth.frame(0.37 * k, 0.11 * k)
        for nm, im in (('noaa', sn), ('ss4', sr), ('tfaa1x', screen.run(screen.TFAA1X, sn)[0]),
                       ('masked_demo', screen.run(json.load(open(os.path.join(HERE, 'examples', 'masked_demo.json'))), sn)[0])):
            C.save(os.path.join(d5, 'step%02d_%s.png' % (k, nm)), im)
    r6, fr6 = crawl.evaluate(crawl.load_dir(d5), hud='none', canaries=True)
    r6['scene'] = 'synth'; C.dump(r6, os.path.join(a.out, 'motion_synth.json'))
    crawl.gif(os.path.join(a.out, 'gif_synth'), fr6, ['ss4', 'noaa', 'tfaa1x', 'masked_demo'])
    summary['motion_synth'] = {k: round(r6['entries'][k]['motion'], 4) for k in r6['order']}
    check('crawl: synthetic canaries valid (motion)', r6['canary_check']['valid'], r6['canary_check'])
    # 6
    cost = {'tfaa1x': {'paused_ms': [5.8, 6.1], 'battle_ms': [5.9]}, 'masked_demo': {'paused_ms': [4.6], 'battle_ms': [4.7]}}
    r7 = rank.rank([r5], [r6], cost, heldout=set())
    summary['rank_synth'] = {'order': r7['order'], 'margin': round(r7['margin'], 4), 'budget': {k: v.get('budget') for k, v in r7['entries'].items() if 'budget' in v}}
    check('rank: runs, canary_ideal first, tfaa1x budget flagged remeasure (5.95 ms median)', r7['order'][0] == 'canary_ideal' and r7['entries']['tfaa1x']['budget'].startswith('remeasure'), summary['rank_synth'])
    bad = dict(r5); bad['canary_check'] = {'valid': False}
    check('rank: refuses to rank when a canary check failed', not rank.rank([bad], [r6], cost)['metric_valid'])
    C.dump(summary, os.path.join(a.out, 'summary.json'))
    print('summary:', json.dumps(summary, indent=1))
    print('ALL OK' if not FAILS else 'FAILURES: %s' % FAILS)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
