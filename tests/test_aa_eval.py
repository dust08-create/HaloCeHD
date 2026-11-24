#!/usr/bin/env python3
"""test_aa_eval.py - the AA competition harness (tools/aa_eval, docs/modules/tooling.md). Plain unittest, no console,
no unicorn, ~15 s.   python3 tests/test_aa_eval.py
Needs numpy, opencv, scikit-image, Pillow; flip_evaluator optional (without it the SSIM fallback is what is tested)."""
import glob, json, math, os, random, struct, sys, unittest
import numpy as np
# Generated HTML path in a temporary evaluator fixture.
REFCHECK_FIXTURES = {'results/html/beach.html'}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'aa_eval'))
import common as C, rc, screen, score, crawl, rank, synth, costest

IMG = os.path.join(ROOT, 'docs', 'hw', 'img', '022')


def tf_ref(img, x, y):
    """the intended TFAA 1X formula (r3 4.2), as tests/emu_gpu.py tf_ref"""
    H_, W_ = img.shape[:2]; g = lambda xx, yy: img[min(max(yy, 0), H_ - 1), min(max(xx, 0), W_ - 1)]
    L = lambda p: (77 * p[0] + 150 * p[1] + 28 * p[2]) / 255.0
    c, n, s, e, w = g(x, y), g(x, y - 1), g(x, y + 1), g(x + 1, y), g(x - 1, y)
    wgt = min(1.0, 4 * ((L(e) - L(w)) ** 2 + (L(s) - L(n)) ** 2))
    return wgt, c + wgt * (c / 2 + (n + s + e + w) / 8 - c)


class Encoder(unittest.TestCase):
    def test_tfaa1x_words(self):
        self.assertEqual(rc.encode(rc.TFAA1X_PS), rc.tfaa1x_words_from_macros())

    def test_bad_specs_refused(self):
        bad = [{'combiners': []}, {'combiners': [{'rgb': {'a': 'q7'}}]}, {'combiners': [{'alpha': {'a': 'r0', 'ab_op': 'dot', 'ab': 'r0'}}]},
               {'combiners': [{'rgb': {'a': 't0'}}], 'final': {'a': 't0|expn'}}, {'combiners': [{'rgb': {'a': 't0'}}], 'texmodes': ['bumpenvmap']}]
        for b in bad:
            with self.assertRaises(rc.SpecError): rc.encode(b)

    def test_mux_and_blue_to_alpha(self):
        spec = {'combiners': [{'rgb': {'a': 't0', 'b': 'one', 'c': 't1', 'd': 'one', 'sum': 'r1', 'mux': True}},
                              {'rgb': {'a': 't0', 'b': 'c0', 'ab': 'r1', 'ab_op': 'dot', 'ab_blue_to_alpha': True}, 'c0': '0x00FFFFFF'}],
                'final': {'a': 'zero', 'b': 'zero', 'c': 'zero', 'd': 'r1', 'g': 'r1.a'}}
        w = rc.encode(spec)
        t0 = np.array([[0.1, 0.2, 0.3, 0.9], [0.1, 0.2, 0.3, 0.2]], np.float32); t1 = np.full((2, 4), 0.7, np.float32)
        z = np.zeros((2, 4), np.float32)
        rgb, a = rc.evaluate(w, [t0, t1, z, z])
        np.testing.assert_allclose(a, [0.6, 0.6], atol=1e-5)                 # dot(t0, 1) = 0.6 -> blue to alpha
        np.testing.assert_allclose(rgb[:, 0], [0.6, 0.6], atol=1e-5)          # stage 2 overwrote r1.rgb with the dot


class Simulator(unittest.TestCase):
    def test_tfaa1x_formula(self):
        rnd = random.Random(22)
        img = np.array([[[min(1.0, max(0.0, (0.5 + 0.4 * math.sin(0.7 * x + 0.3 * y) if (x * 7 + y * 3) % 11 > 4 else 0.1) + 0.05 * rnd.random()))] * 3
                         for x in range(20)] for y in range(16)], np.float32)
        img = np.round(img * 255) / 255
        out, _ = screen.run(screen.TFAA1X, img)
        bad = 0
        for y in range(16):
            for x in range(20):
                wgt, want = tf_ref(img, x, y)
                if abs(wgt * 255 - 16) < 1.5: continue
                want = want if round(wgt * 255) > 16 else img[y, x]
                bad += np.abs(out[y, x] - want).max() > 3.0 / 255
        self.assertEqual(bad, 0)

    def test_flat_bit_exact(self):
        flat = np.full((8, 8, 3), 0.4, np.float32)
        out, rep = screen.run(screen.TFAA1X, flat)
        self.assertTrue(np.array_equal(out, flat)); self.assertEqual(rep['passes'][0]['written_frac'], 0.0)

    @unittest.skipUnless(os.path.exists(os.path.join(IMG, 'gpu2_720_tfaa.png')), 'task 022 captures missing')
    def test_matches_hw_capture(self):
        n, t = C.load(os.path.join(IMG, 'gpu2_720_noaa.png')), C.load(os.path.join(IMG, 'gpu2_720_tfaa.png'))
        o, _ = screen.run(screen.TFAA1X, n)
        keep = ~C.dilate(C.hud_mask(n.shape), 2)
        self.assertGreater(float((np.abs(o - t).max(2)[keep] * 255 <= 2.0).mean()), 0.999)

    def test_masked_demo_zcull(self):
        spec = json.load(open(os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'masked_demo.json')))
        n, _ = synth.frame(0.3, 0.1)
        out, rep = screen.run(spec, n)
        p2 = rep['passes'][1]
        self.assertIsNotNone(p2['pf']); self.assertLess(p2['pf'], 0.5); self.assertLess(rep['est_ms_b30_720'], screen.run(screen.TFAA1X, n)[1]['est_ms_b30_720'])

    def test_depth_view_channel_order(self):
        # D24S8 through A8R8G8B8 (the AA evaluation design 3): A = depth[23:16], R = depth[15:8], G = depth[7:0], B = stencil
        d = np.array([[0x123456 / float(0xFFFFFF)]]); v = screen.depth_argb(d, np.array([[0x9A]]))[0, 0] * 255
        np.testing.assert_allclose(np.round(v), [0x34, 0x56, 0x9A, 0x12])

    def test_depth_refused_without_capture(self):
        spec = {'passes': [{'name': 'd', 'stages': [{'source': 'depth'}], 'ps': rc.TFAA1X_PS}]}
        with self.assertRaises(rc.SpecError): screen.run(spec, np.zeros((8, 8, 3), np.float32))


class Metrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.n, cls.r = synth.frame(0.3, 0.1)
        cls.t, _ = screen.run(screen.TFAA1X, cls.n)

    def test_static_canaries(self):
        r, _ = score.score(self.r, self.n, {'tfaa1x': (self.t, [])}, hud='none', with_canaries=True)
        self.assertTrue(r['canary_check']['valid'], r['canary_check'])
        self.assertAlmostEqual(r['entries']['canary_noaa']['static'], 1.0, places=6)

    def test_motion_canaries(self):
        steps = {}
        for k in range(5):
            n, ref = synth.frame(0.37 * k, 0.11 * k)
            steps[k] = {'noaa': [n], 'ss4': [ref], 'tfaa1x': [screen.run(screen.TFAA1X, n)[0]]}
        r, _ = crawl.evaluate(steps, hud='none', canaries=True)
        self.assertTrue(r['canary_check']['valid'], r['canary_check'])
        for p in r['pairs']: self.assertAlmostEqual(p['shift_px'][0], -0.37, delta=0.03)

    def test_ss_phase_alignment(self):
        # a reference a quarter pixel up-left of the no-AA grid (the console's 4X SS) is moved back before scoring
        ref_off = C.align_ref(self.r, (-0.25, -0.25))           # ref_off(x) = ref(x + 0.25): like the HW capture
        np.testing.assert_allclose(C.measure_shift(ref_off, self.n), C.SS_PHASE, atol=0.05)
        r0, _ = score.score(self.r, self.n, {'tfaa1x': (self.t, [])}, hud='none', with_canaries=True)
        r1, _ = score.score(ref_off, self.n, {'tfaa1x': (self.t, [])}, hud='none', with_canaries=True, ref_shift=C.SS_PHASE)
        self.assertTrue(r1['canary_check']['valid'], r1['canary_check'])
        self.assertLess(max(abs(v) for v in r1['ref_phase']['residual_px']), 0.05)
        self.assertAlmostEqual(r1['entries']['tfaa1x']['static'], r0['entries']['tfaa1x']['static'], delta=0.05)

    def test_camera_warp_ignores_screen_locked_overlay(self):
        # a textured world that pans by the predicted step + a large screen-locked overlay (the first-person weapon) that
        # sways by its own 1.2 px: the whole-frame ECC follows the overlay, camera_warp the world (docs/modules/tooling.md r0.2)
        rs = np.random.RandomState(7)
        world = C.gauss(np.repeat(rs.rand(400, 700, 1).astype(np.float32), 3, 2), 3.0) * 4 - 1.5
        gun = C.gauss(np.repeat(rs.rand(400, 700, 1).astype(np.float32), 3, 2), 3.0) * 6 - 2.5
        def frame(dx, gdx):
            w = C.warp(world, np.array([[1, 0, dx], [0, 1, 0.2 * dx], [0, 0, 1.0]]))[:360, :640]
            g = C.warp(gun, np.array([[1, 0, gdx], [0, 1, -gdx], [0, 0, 1.0]]))[:360, :640]
            m = np.zeros((360, 640), bool); m[150:, 250:] = True; m[200:, 100:] = True   # ~55% of the frame
            return np.where(m[..., None], np.clip(g, 0, 1), w).astype(np.float32)
        f0, f1 = frame(0.0, 0.0), frame(0.4, -1.2)                # f1(x) = f0(x + 0.4, ...) in the world part
        pred = np.array([[1, 0, -0.35], [0, 1, -0.1], [0, 0, 1.0]])  # a slightly-off yaw / pitch prediction
        H, info = C.camera_warp(f1, f0, pred=pred, tiles=(8, 5))
        self.assertIsNotNone(H, info)
        np.testing.assert_allclose(C.shift_at(H, 320, 180), [-0.4, -0.08], atol=0.06)
        Hw = C.estimate_warp(f1, f0)
        self.assertGreater(np.abs(C.shift_at(Hw, 320, 180) - [-0.4, -0.08]).max(), 0.15)   # the r0 fit is pulled off

    def test_camera_warp_rejects_without_consensus(self):
        rs = np.random.RandomState(3)
        a = C.gauss(np.repeat(rs.rand(360, 640, 1).astype(np.float32), 3, 2), 1.5)
        b = C.gauss(np.repeat(rs.rand(360, 640, 1).astype(np.float32), 3, 2), 1.5)     # unrelated frames
        H, info = C.camera_warp(b, a, pred=np.eye(3))
        self.assertIsNone(H); self.assertIn('reject', info)

    def test_rank_combined_blur_gate(self):
        st = {'scene': 's', 'canary_check': {'valid': True}, 'noise_floor': {},
              'entries': {'canary_noaa': {'static': 1.0}, 'tfaa1x': {'static': 0.9}, 'canary_ideal': {'static': 0.2},
                          'canary_blur3': {'static': 1.3}, 'canary_gauss1': {'static': 1.3}}}
        mo = {'scene': 's', 'canary_check': {'valid': True},
              'entries': {'noaa': {'motion': 1.0, 'noise_rms': 0, 'crawl': 1}, 'tfaa1x': {'motion': 0.9}, 'canary_ideal': {'motion': 0.4},
                          'canary_blur3': {'motion': 0.6}, 'canary_gauss1': {'motion': 0.6}}}
        self.assertFalse(rank.rank([st], [mo], {})['metric_valid'])          # S(blur) 0.95 < S(no-AA) 1.0: refused
        st['entries']['canary_blur3']['static'] = st['entries']['canary_gauss1']['static'] = 2.0
        self.assertTrue(rank.rank([st], [mo], {})['metric_valid'])           # S(blur) 1.3

    def test_rank_refuses_invalid(self):
        r, _ = score.score(self.r, self.n, {'tfaa1x': (self.t, [])}, hud='none', with_canaries=True)
        r['scene'] = 's'; r['canary_check'] = {'valid': False}
        self.assertFalse(rank.rank([r], [], {})['metric_valid'])


class SeamMask(unittest.TestCase):
    """task 031: score.py --mask / crawl.py --mask-mode (SEAM's own pixels from its debug-mask capture) and the stage-1 capture gate"""
    @classmethod
    def setUpClass(cls):
        cls.n, cls.r = synth.frame(0.3, 0.1)
        cls.t, _ = screen.run(screen.TFAA1X, cls.n)

    def _seam_and_mask(self, n, r, frac=1.0):
        E = C.edge_band(n, r)
        M = E.copy(); M[:, int(M.shape[1] * frac):] = False                 # SEAM owns these pixels (the BSP part of the edge band)
        seam = n.copy(); seam[M] = r[M]                                      # exact there, no-AA elsewhere
        mask = n.copy(); mask[M] = np.array(C.SEAM_MAGENTA, np.float32)
        return seam, mask, M

    def test_seam_mask_helper(self):
        n = self.n.copy(); n[5, 5] = np.array(C.SEAM_MAGENTA, np.float32)
        mk = n.copy(); mk[10, 10] = np.array([0.95, 0.05, 0.97], np.float32)
        m = C.seam_mask(mk, n)
        self.assertTrue(m[10, 10]); self.assertFalse(m[5, 5]); self.assertEqual(int(m.sum()), 1)   # a magenta scene pixel is not SEAM's

    def test_score_masked_edge(self):
        seam, mask, M = self._seam_and_mask(self.n, self.r, 0.6)
        r, (valid, E, B) = score.score(self.r, self.n, {'tfaa1x': (self.t, []), 'seam': (seam, [])}, hud='none', mask_img=mask)
        e = r['entries']
        self.assertEqual(r['mask']['px'], int(M.sum()))
        self.assertLess(e['seam']['edge_mask'], 0.25); self.assertGreater(e['seam']['edge_unmask'], 0.9)   # exact on its pixels (FLIP's spatial filter blurs the border)
        self.assertLess(e['seam']['edge_mask'], e['tfaa1x']['edge_mask'] - 0.03)
        self.assertLess(e['seam']['b_change'], 0.01)                      # (FLIP's filter reaches a pixel into B)
        import seam_eval as SE
        sc = lambda nm: dict(r, scene=nm)
        self.assertEqual(SE.capture([sc('b30_battle'), sc('int1')])['verdict'], 'BETWEEN')        # (no motion file: not a full pass)
        bad = json.loads(json.dumps(r)); bad['entries']['seam']['edge_mask'] = bad['entries']['tfaa1x']['edge_mask']
        self.assertEqual(SE.capture([sc('b30_battle'), dict(bad, scene='int1')])['verdict'], 'KILL')
        self.assertEqual(SE.capture([sc('b30_battle'), sc('b30_ledge')])['verdict'], 'INVALID')   # (review F9: a b30 AND an int1 score)

    def test_score_dir_with_mask(self):
        import tempfile, shutil
        d = tempfile.mkdtemp()
        try:
            seam, mask, M = self._seam_and_mask(self.n, self.r)
            for nm, im in (('ss4', self.r), ('noaa', self.n), ('noaa_r1', self.n), ('tfaa1x', self.t), ('seam', seam), ('seam_mask', mask)): C.save(os.path.join(d, nm + '.png'), im)
            r = score.main(['--dir', d, '--hud', 'none', '--ref-shift', 'none'])
            self.assertNotIn('seam_mask', r['entries']); self.assertIn('edge_mask', r['entries']['seam'])
            self.assertEqual(r['mask']['noise_margin'], 0.0); self.assertGreater(r['mask']['px'], 0)
        finally: shutil.rmtree(d, ignore_errors=True)

    def test_crawl_mask_mode(self):
        steps = {}
        for k in range(4):
            n, ref = synth.frame(0.37 * k, 0.11 * k)
            seam, mask, _ = self._seam_and_mask(n, ref)
            steps[k] = {'noaa': [n], 'ss4': [ref], 'tfaa1x': [screen.run(screen.TFAA1X, n)[0]], 'seam': [seam], 'seam_mask': [mask]}
        r, _ = crawl.evaluate(steps, hud='none', mask_mode='seam_mask')
        self.assertNotIn('seam_mask', r['entries']); self.assertGreater(r['mask_px'], 0)
        self.assertAlmostEqual(r['entries']['noaa']['crawl_rel_mask'], 1.0)
        self.assertLess(r['entries']['seam']['crawl_rel_mask'], r['entries']['tfaa1x']['crawl_rel_mask'])


class MissedEdges113(unittest.TestCase):
    def scene(self):
        n = np.zeros((72, 96, 3), np.float32); n[:, 24:64] = 1
        r = C.gauss(n, 0.7)
        mask = n.copy(); mask[:, 23:25] = C.SEAM_MAGENTA
        full = mask.copy(); full[:, 63:65] = C.SEAM_MAGENTA
        return n, r, mask, full

    def test_exact_unlined_edge_pixels_regions_boxes_and_overlay(self):
        n, r, mask, _ = self.scene()
        core = C.edge_band(n, r, r=0)
        expected = np.zeros((72, 96), bool); expected[:, 62:66] = True
        metric, missed = C.missed_edges(core, C.seam_mask(mask, n), origin=(100, 200))
        np.testing.assert_array_equal(missed, expected)
        self.assertEqual((metric['ref_px'], metric['missed_px'], metric['missed_frac']), (576, 288, 0.5))
        self.assertEqual(metric['clusters'], [{'bbox': [162, 200, 4, 72], 'px': 288}])
        self.assertEqual(sum(x['missed_px'] for x in metric['regions'].values()), 288)
        self.assertEqual(sum(x['ref_px'] for x in metric['regions'].values()), 576)
        overlay = C.missed_overlay(n, missed)
        np.testing.assert_array_equal(overlay[~missed], n[~missed])
        self.assertTrue((overlay[missed] == (1, 0, 0)).all())

    def test_tolerance_invalid_pixels_empty_reference_and_scene_magenta(self):
        core = np.zeros((12, 12), bool); core[4, 4] = core[8, 8] = True
        lines = np.zeros_like(core); lines[3, 3] = lines[8, 10] = True
        metric, missed = C.missed_edges(core, lines)
        self.assertEqual(metric['missed_px'], 1); self.assertTrue(missed[8, 8])
        self.assertIsNone(C.missed_edges(core & False, lines)[0]['missed_frac'])
        n, r, mask, full = self.scene()
        n[0, 0] = C.SEAM_MAGENTA; mask[0, 0] = C.SEAM_MAGENTA
        self.assertFalse(C.seam_mask(mask, n)[0, 0])
        # Repeated-frame noise removes the bottom half from the reference set.
        rep = n.copy(); rep[36:] = 0.5
        out, _ = score.score(r, n, {'partial': (n, [])}, noaa_rep=[rep], hud='none', line_masks={'partial': mask})
        self.assertEqual(out['entries']['partial']['missed_edges']['missed_frac'], 0.5)
        self.assertLess(out['entries']['partial']['missed_edges']['ref_px'], 576)

    def test_static_per_config_masks_and_canary_fail_closed(self):
        import seam_sweep as SW
        n, r, partial, full = self.scene()
        cands = {k: (n, []) for k in ('ref_full', 'canary_missed', 'partial')}
        out, _ = score.score(r, n, cands, hud='none', line_masks={'ref_full': full, 'canary_missed': n, 'partial': partial})
        self.assertEqual([out['entries'][k]['missed_edges']['missed_px'] for k in cands], [0, 576, 288])
        out['canary_check'] = {'valid': True}
        SW.missed_gate(out, list(cands))
        self.assertTrue(out['canary_check']['valid'])
        out['entries']['canary_missed']['missed_edges'] = out['entries']['ref_full']['missed_edges']
        SW.missed_gate(out, list(cands))
        self.assertFalse(out['canary_check']['valid'])
        out['entries'].pop('canary_missed')
        self.assertFalse(C.missed_canary(out['entries'])['valid'])

    def test_full_screen_crop_boxes_and_overlay_coordinates(self):
        import seam_sweep as SW, sweep_console as SC, tempfile
        n, r, partial, full = self.scene()
        with tempfile.TemporaryDirectory(prefix='missed113_crop_') as d:
            fc = SC.FakeConsole(d); fc.W, fc.H = 96, 72
            def burst(name, frame):
                path = fc._write_burst(name, [frame], [{'tick': 100}])
                meta = SW.jload(os.path.join(path, 'burst.json'))
                meta['frames'][0].update(x=300, y=200)
                SW.jsave(os.path.join(path, 'burst.json'), meta)
            # SS is a full screen capture; no-AA/GEAA/masks are screen crops.
            ss = np.zeros((720, 1280, 3), np.float32); ss[:, 324:364] = 1
            C.save(os.path.join(d, 'ss4.png'), C.gauss(ss, 0.7))
            burst('noaa', n)
            for cid, mask in (('ref_full', full), ('canary_missed', n), ('partial', partial)):
                burst(cid, n); burst(cid + '/line_mask', mask)
            out = SW.score_static(d, ['ref_full', 'canary_missed', 'partial'], fake=True, missed_edges=True)
            me = out['entries']['partial']['missed_edges']
            self.assertGreater(me['missed_px'], 0)
            self.assertTrue(out['missed_edge_check']['valid'])
            self.assertTrue(all(c['bbox'][0] >= 300 and c['bbox'][1] >= 200 for c in me['clusters']))
            overlay = C.load(os.path.join(d, '_missed/partial.png'))
            self.assertEqual(overlay.shape, n.shape)
            self.assertTrue((overlay[:, 62:66, 0] == 1).all())
            self.assertTrue((overlay[:, 62:66, 1:] == 0).all())

    def test_static_cli_discovers_candidate_specific_masks(self):
        import tempfile, contextlib, io
        n, r, partial, full = self.scene()
        with tempfile.TemporaryDirectory(prefix='missed113_cli_') as d:
            for name, frame in (('ss4', r), ('noaa', n), ('partial', n), ('partial_mask', partial),
                                ('ref_full', n), ('ref_full_mask', full)):
                C.save(os.path.join(d, name + '.png'), frame)
            with contextlib.redirect_stdout(io.StringIO()):
                out = score.main(['--dir', d, '--ref-shift', 'none', '--hud', 'none'])
            self.assertEqual(out['entries']['partial']['missed_edges']['missed_px'], 288)
            self.assertEqual(out['entries']['ref_full']['missed_edges']['missed_px'], 0)
            self.assertNotIn('partial_mask', out['entries'])

    def test_crawl_counts_each_steps_unlined_reference_set(self):
        steps = {}; expected = 0; total = 0
        for k in range(5):
            n, r = synth.frame(sx=k * 0.37, sy=k * 0.12, tex_f=0.3)
            core = C.edge_band(n, r, r=0)
            full = n.copy(); full[core] = C.SEAM_MAGENTA
            partial = full.copy(); partial[:, 200:] = n[:, 200:]
            lines = C.seam_mask(partial, n)
            expected += int((core & ~C.dilate(lines, 1)).sum()); total += int(core.sum())
            steps[k] = {'noaa': [n], 'ss4': [r], 'ref_full': [r], 'partial': [n], 'canary_missed': [n],
                        'ref_full_mask': [full], 'partial_mask': [partial], 'canary_missed_mask': [n]}
        out, _ = crawl.evaluate(steps, hud='none')
        me = out['entries']['partial']['missed_edges']
        self.assertEqual((me['ref_px'], me['missed_px']), (total, expected))
        self.assertEqual(me['frames'], 5)
        self.assertEqual(len(me['steps']), 5)
        self.assertTrue(all('step' in c for c in me['clusters']))
        self.assertTrue(C.missed_canary(out['entries'])['valid'])
        self.assertNotIn('partial_mask', out['entries'])
        # Candidate repeat flicker must never shrink the coverage denominator.
        rep = steps[0]['partial'][0].copy(); rep[:, 100:140] = 0.5
        steps[0]['partial'].append(rep)
        noisy, _ = crawl.evaluate(steps, hud='none')
        self.assertEqual(noisy['entries']['partial']['missed_edges']['ref_px'], total)

    def test_lean_end_to_end_report_and_invalid_missing_mask(self):
        import seam_sweep as SW, sweep_console as SC, tempfile, contextlib, io
        with tempfile.TemporaryDirectory(prefix='missed113_') as d:
            m = SW.load_matrix(os.path.join(ROOT, 'tools/aa_eval/examples/seam_sweep_lean.json'))
            # Exercise crawl too, without live takes: reference/mask capture, scoring, report and validity.
            m['measure'].update(crawl=True, live=False)
            m['factors'] = {}; m['scene_overrides']['crawl'] = {'steps': 3, 'look': [9300, -9300, 1]}
            cfgs, _ = SW.plan(m)
            SW.jsave(os.path.join(d, 'matrix.json'), m); SW.jsave(os.path.join(d, 'configs.json'), cfgs)
            runner = SW.Runner(m, d, SC.FakeConsole(d)); runner.st['fake'] = True
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(runner.run()[0], 0)
                scores = SW.score_dir(d)
                SW.report(d)
            for stage in ('static', 'crawl'):
                result = scores['scenes']['beach'][stage]
                self.assertTrue(result['missed_edge_check']['valid'], result['missed_edge_check'])
                self.assertTrue(result['canary_check']['valid'], result['canary_check'])
            with open(os.path.join(d, 'results/html/beach.html')) as f: page = f.read()
            self.assertIn('Static missed edges (red)', page); self.assertIn('Crawl missed edges (red)', page)
            self.assertIn('Top clusters', page)
            self.assertTrue(glob.glob(os.path.join(d, 'results/html/beach/*ref_full.png')))
            with open(os.path.join(d, 'results/results.csv')) as f: self.assertIn('static_missed_frac', f.readline())
            sd = os.path.join(d, 'beach', scores['scenes']['beach']['static']['epoch'], 'static')
            __import__('shutil').rmtree(os.path.join(sd, 'ref_full', 'line_mask'))
            with contextlib.redirect_stdout(io.StringIO()): scores = SW.score_dir(d)
            diag = SW.diagnose(d, scores)['beach']['static']
            self.assertFalse(diag['valid']); self.assertIn('missed_edges false', str(diag['reasons']))


class HwcapSeam(unittest.TestCase):
    """hwcap.py after task 041: only the baseline and SEAM (s1) plans are left; SEAM is the AA menu entry, not a poke"""
    def setUp(self):
        import tempfile
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        import hw, hwcap
        self.hw, self.hc = hw, hwcap
        self.tmp = tempfile.mkdtemp(); self.p0 = hw.proj; hw.proj = lambda: self.tmp
        self.s0 = hwcap.SESSION

    def tearDown(self):
        import shutil
        self.hw.proj = self.p0; self.hc.use_session(self.s0); shutil.rmtree(self.tmp, ignore_errors=True)

    def test_s1_keys_do_not_collide_with_a_populated_r0_state(self):
        hc = self.hc
        hc.use_session('aa-r0')
        for sc in ('b30_battle', 'sniper'):
            keys = [k for p in ('static:' + sc, 'motion:' + sc) for k, _, _ in hc.expand(p)]
            hc.Ssave(dict(hc.S(), done=hc.S().get('done', []) + keys, p0=dict(rx=2500, ry=-1000, frames=2), orig=dict(set_res_sp=1)))
            for k in keys: hc.log_capture(dict(key=k, ok=True))
        r0 = hc.done_keys()
        hc.use_session(hc.pick_session(['run', 's1static:b30_battle', 's1motion:sniper'], None))
        self.assertEqual(hc.SESSION, 'aa-s1')
        hc.seed_session()
        self.assertEqual((hc.S().get('p0'), hc.S().get('orig'), hc.S().get('done')), (dict(rx=2500, ry=-1000, frames=2), dict(set_res_sp=1), None))
        keys = [k for p in ('s1static:b30_battle', 's1static:sniper', 's1motion:b30_battle', 's1motion:sniper') for k, _, _ in hc.expand(p)]
        self.assertTrue(keys and r0 & set(keys), 'sanity: the r0 state does contain colliding names')
        self.assertFalse(hc.done_keys() & set(keys))
        self.assertIn('setup', keys)
        self.assertEqual(hc.pick_session(['run', 'static:x'], None), 'aa-r0'); self.assertEqual(hc.pick_session(['status'], None), 'aa-r0')
        with self.assertRaises(SystemExit): hc.pick_session(['run', 'static:x', 's1static:x'], None)

    def test_s1_modes_and_plans(self):
        """seam / seam_mask = the AA menu entry (set_msaa_sp 9, applied), seam_mask adds seam_dbg 1; the static set carries noaa x2, seam, seam_mask,
        msaa2x, ss4 (+ repeats), every motion step noaa, seam, seam_mask, ss4, noaa_r1; no TFAA, no round-1/2 modes are left"""
        hc = self.hc
        self.assertEqual((hc.SEAM_ON['seam'], hc.SEAM_ON['seam_mask'], hc.MODES['seam'], hc.MODES['seam_mask']), ((1, 0), (1, 1), 9, 9))
        self.assertEqual(sorted(hc.MODES), ['msaa2x', 'noaa', 'seam', 'seam_mask', 'ss4'])
        keys = [k for k, _, _ in hc.expand('s1static:int1')]
        self.assertEqual([k.split('|')[2] for k in keys if '|static|' in k], ['noaa', 'noaa_r1', 'seam', 'seam_mask', 'msaa2x', 'ss4', 'noaa_r2', 'ss4_r1', 'seam_r1'])
        mk = [k for k, _, _ in hc.expand('s1motion:b30_battle')]
        for k in (0, 5, hc.K_STEPS):
            self.assertEqual([x.split('|')[2] for x in mk if x.startswith('b30_battle|step%02d|' % k)], ['noaa', 'seam', 'seam_mask', 'ss4', 'noaa_r1'], k)
        its = hc.expand('s1motion:b30_battle')
        self.assertTrue(all(g <= 150 for _, g, _ in its))                     # every guard fits one hw.py chunk
        e = hc.estimate(['s1motion:b30_battle'])
        self.assertTrue(all(200 < v < 700 for k, v in e['per_step_s'].items()), e)

    def test_switch_uses_the_menu_path_and_the_override_stays_off(self):
        """no poke of g_seam_on: set_msaa_sp 9 + apply; the telem override g_seam_force is cleared"""
        hc, hw = self.hc, self.hw
        pokes = []; applied = [0]
        cur = dict(set_msaa_sp=0, g_res_msidx=0, g_seam_force=1, g_seam_on=1, seam_dbg=0)
        saves = (hc.read_settings, hc.have, hw.poke, hc.u32, hc.pong, hc.sleep, hc.S, hc.Ssave)
        def poke(sym, hx):
            pokes.append((sym, hx))
            if sym == 'OCC_telem_apply_req': applied[0] = 1
        hc.read_settings = lambda: dict(cur); hc.have = lambda s: True; hw.poke = poke
        hc.u32 = lambda s: applied[0]; hc.pong = lambda: {'presents': 1}; hc.sleep = lambda s: None
        hc.S = lambda: {}; hc.Ssave = lambda s: None
        try:
            self.assertTrue(hc.switch('seam_mask'))
        finally: hc.read_settings, hc.have, hw.poke, hc.u32, hc.pong, hc.sleep, hc.S, hc.Ssave = saves
        names = [p[0] for p in pokes]
        self.assertNotIn('g_seam_on', names)
        self.assertIn(('set_msaa_sp', '09'), pokes); self.assertIn(('seam_dbg', '01000000'), pokes); self.assertIn(('g_seam_force', '00'), pokes)


class BurstScoring(unittest.TestCase):
    """burstscore / score layouts (the hwcap capture driver and its plans were deleted with the post-AA designs, task 041)"""

    def test_burstscore_pan_noaa_vs_blur(self):
        """burstscore: a synthetic panning burst; a blurred copy has lower crawl than the aliased no-AA run, the ghosting copy a higher ghost"""
        import tempfile, shutil, cv2
        d = tempfile.mkdtemp()
        try:
            n, _ = synth.frame(0.3, 0.1)
            base = (np.clip(n, 0, 1) if isinstance(n, np.ndarray) else n)
            h, w = 288, 512
            big = cv2.resize(base.astype(np.float32), (base.shape[1], base.shape[0]))
            def mk(name, fn):
                p = os.path.join(d, name); os.makedirs(p)
                fr = []
                for i in range(6):
                    M = np.float32([[1, 0, -0.4 * i - 30], [0, 1, -20]])
                    im = cv2.warpAffine(big, M, (w, h), flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_REPLICATE)
                    im = fn(im)
                    bgra = np.dstack([im[..., 2], im[..., 1], im[..., 0], np.ones((h, w), np.float32)])
                    (np.clip(bgra, 0, 1) * 255 + 0.5).astype(np.uint8).tofile(os.path.join(p, 'h%02d.raw' % i))
                    fr.append(dict(i=i, hook='h%02d.raw' % i, yaw=-0.0004 * i, pitch=0.0))
                json.dump(dict(w=w, h=h, pitch=w * 4, frames=fr), open(os.path.join(p, 'burst.json'), 'w'))
            mk('pan_slow_off_1', lambda im: im)
            mk('pan_slow_blur_1', lambda im: cv2.GaussianBlur(im, (0, 0), 1.0))
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(C.__file__))))
            import burstscore as B
            out = B.main([d])
            e = out['pan_slow']
            self.assertAlmostEqual(e['off']['crawl_rel'], 1.0); self.assertAlmostEqual(e['off']['burst_motion'], 1.0)
            self.assertLess(e['blur']['crawl_rel'], 1.0)
        finally: shutil.rmtree(d, ignore_errors=True)

    # ---- task 034: the burst ghost metric (paired mover band) and the weapon mask
    @staticmethod
    def _pan_world(mode, n=12, pan=0.45, alpha=0.7, weapon=False):
        """a synthetic pan (sub-pixel steps over a hard-edged world) with one mover; 'noaa' = point sampled, 'ss' = a correct temporal / supersampled
        design (crawl-free, no trail), 'trail' = the mover leaves an exponential trail (alpha) behind it. weapon: a screen-locked textured patch."""
        import cv2
        H, W, S = 288, 512, 4
        r = np.random.RandomState(3); big = np.full((H * S, (W + 40) * S), 0.35, np.float32)
        for _ in range(140):
            x, y = r.randint(0, (W + 40) * S), r.randint(0, H * S); a, b = r.randint(20, 140) * S // 2, r.randint(10, 70) * S // 2
            cv2.fillConvexPoly(big, np.array([[x, y], [x + a, y + r.randint(-b, b)], [x + a // 2, y + b]], np.int32), float(r.choice([0.25, 0.3, 0.4, 0.5, 0.55])))
        for _ in range(300):
            x, y = r.randint(0, (W + 40) * S), r.randint(0, H * S); cv2.line(big, (x, y), (x + r.randint(-80, 80), y + r.randint(-40, 40)), float(r.choice([0.25, 0.5])), S // 2)
        wp = (np.random.RandomState(9).rand(60, 90) > 0.5).astype(np.float32) * 0.6 + 0.2
        out, T = [], None
        for i in range(n):
            ox = int(round(i * pan * S)); img = big[:, ox:ox + W * S].copy(); mx = 150 + 3 * i
            cv2.rectangle(img, (mx * S, 120 * S), ((mx + 40) * S, 150 * S), 0.95, -1)
            o = img[S // 2::S, S // 2::S].copy() if mode == 'noaa' else cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
            if mode == 'trail':
                cov = np.zeros((H, W), np.float32); cv2.rectangle(cov, (mx, 120), (mx + 40, 150), 1, -1)
                cov = cv2.GaussianBlur(cov, (0, 0), 0.6); T = cov if T is None else np.maximum(cov, alpha * T)
                o = o * (1 - T) + 0.95 * T
            if weapon: o[200:260, 380:470] = wp
            out.append(np.dstack([o] * 3).astype(np.float32))
        return out

    @classmethod
    def _taa(cls, a, knee, pan=0.5):
        """temporal design on the pure pan: out = cur + (1 - a) w (hist - cur), history = the previous output shifted by the exact pan (registered);
        knee: w = 0 where history differs by > 0.15 (the movers: a correct design), without: movers trail"""
        import cv2
        fr = cls._pan_world('noaa', pan=pan); out = []; prev = None
        for f in fr:
            if prev is None: o = f
            else:
                h, wd = f.shape[:2]; xx, yy = np.meshgrid(np.arange(wd, dtype=np.float32) + pan, np.arange(h, dtype=np.float32))
                hist = cv2.remap(prev, xx, yy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                wgt = np.full(f.shape[:2] + (1,), 1 - a, np.float32)
                if knee: wgt = wgt * (np.abs(hist - f).max(-1, keepdims=True) < 0.15)
                o = f + wgt * (hist - f)
            out.append(o.astype(np.float32)); prev = o
        return out

    def test_ghost_paired_trail_vs_correct_temporal(self):
        """task 034: a temporal design that leaves a trail behind the mover must trip ghost > 1.2; the same design with its knee (history rejected on movers)
        on the same pure pan must not, nor a supersampled / blurred design, and no-AA is 1.0. The pre-r0.5 statistic (ghost_own, ring of the design's own
        |R| > 0.15 mask) reads every crawl-removing design as ghosting here (the mask shrinks onto the true movers while the mean energy rises) and the
        residual-based ghost_res is blind to a smooth trail."""
        import burstscore as B, cv2
        ref = self._pan_world('noaa', pan=0.5); base = B.run_metrics(ref, 0.0, ref=ref)
        self.assertAlmostEqual(base['ghost'], 1.0)
        res = {k: B.run_metrics(v, 0.0, ref=ref) for k, v in dict(
            ss=self._pan_world('ss', pan=0.5), blur=[cv2.GaussianBlur(f, (0, 0), 1.0) for f in ref], knee=self._taa(0.3, True), knee5=self._taa(0.5, True),
            trail=self._taa(0.3, False), trail5=self._taa(0.5, False), foot=self._pan_world('trail', pan=0.5)).items()}
        for k in ('ss', 'blur', 'knee', 'knee5'): self.assertLess(res[k]['ghost'], 1.2, k)                  # correct designs on a pure pan: no ghosting
        for k in ('trail', 'trail5', 'foot'): self.assertGreater(res[k]['ghost'], 1.2, k)                    # real trails: DQ
        self.assertGreater(res['trail5']['ghost'], 5 * res['knee5']['ghost'])
        self.assertGreater(res['knee']['ghost_own'] / base['ghost_own'], 1.2)                                # the confound the fix removes: a clean design read as ghosting
        self.assertGreater(res['ss']['ghost_own'] / base['ghost_own'], 1.2)

    @classmethod
    def _ghosted(cls, ref, off, amp, length=40):
        """the no-AA pan with a ghost rectangle (the mover's colour, blended at amp) `off` px behind the mover's trailing edge"""
        import cv2
        out = []
        for i, f in enumerate(ref):
            mx = 150 + 3 * i; g = f.copy(); x1 = mx - off; x0 = x1 - length
            lay = np.zeros(f.shape[:2], np.float32); cv2.rectangle(lay, (x0, 120), (x1, 150), amp, -1)
            out.append((f * (1 - lay[..., None]) + 0.95 * lay[..., None]).astype(np.float32))
        return out

    def test_ghost_detached_trail_cannot_hide(self):
        """task 034 fix r1 (review F1/F3): a ghost detached from the mover by 20 / 30 px used to land in the control region and LOWER the ratio (0.63 / 0.15)
        so a trailing design ranked better than no-AA. Now: every such trail is DQ, and the ratio never falls below the no-AA 1.0. A faint trail
        (amp 0.1) is still caught (the paired statistic reads it well above 1.2)."""
        import burstscore as B
        ref = self._pan_world('noaa', pan=0.5)
        for off in (0, 10, 20, 30):
            g = B.run_metrics(self._ghosted(ref, off, 0.5), 0.0, ref=ref)['ghost']
            self.assertGreater(g, 1.2, 'offset %d' % off); self.assertGreater(g, 1.0)
        for amp in (0.1, 0.2):
            g = B.run_metrics(self._ghosted(ref, 5, amp), 0.0, ref=ref)['ghost']; self.assertGreater(g, 1.2, 'amp %s' % amp)
        g = B.run_metrics(self._ghosted(ref, 25, 0.1), 0.0, ref=ref)['ghost']; self.assertGreater(g, 1.0)    # faint AND detached: never below no-AA

    def test_console_ghost_gate_needs_a_mover_take(self):
        """task 034 fix r1 (review F2): console takes cannot gate smooth trails; a design with only pan / walk / strafe takes is NOT GATED, a firefight
        take is required, and ghost_res > 1.2 there fails"""
        import burstscore as B
        mk = lambda g, n=100: dict(ghost_rel=g, n_ring=n)
        self.assertTrue(B.console_ghost_gate({'pan_slow': mk(1.0), 'walk': mk(1.0)}).startswith('NOT GATED'))
        self.assertTrue(B.console_ghost_gate({'fire': mk(1.0, 0)}).startswith('NOT GATED'))
        self.assertTrue(B.console_ghost_gate({'pan_slow': mk(1.0), 'fire': mk(1.5)}).startswith('FAIL'))
        self.assertEqual(B.console_ghost_gate({'fire': mk(1.0)}), 'DIAG-ONLY-OK')

    def test_burstscore_weapon_mask(self):
        """task 034: a screen-locked weapon patch is misregistered by the world warp (crawl artefact): with the mask the crawl of a design that only
        changes the weapon equals the no-weapon crawl, without it it does not; the share is reported separately"""
        import burstscore as B, cv2
        j = dict(frames=[dict(x=384, y=216, rw=1280)])
        m = B.weapon_mask(j, 288, 512); self.assertEqual(m.shape, (288, 512)); self.assertTrue(m[300 - 216 + 100, 800 - 384]); self.assertFalse(m[10, 10])
        nw = self._pan_world('noaa'); ww = self._pan_world('noaa', weapon=True)
        wmask = np.zeros((288, 512), bool); wmask[195:265, 375:475] = True
        a = B.run_metrics(nw, 0.0, weapon=wmask); b = B.run_metrics(ww, 0.0, weapon=wmask); c = B.run_metrics(ww, 0.0)
        self.assertAlmostEqual(a['crawl'], b['crawl'], delta=0.08 * a['crawl'])
        self.assertGreater(c['crawl'], 1.1 * b['crawl'])
        self.assertGreater(b['weapon_energy_share'], 0.2)
        k = B.run_metrics(ww, 0.0, weapon_report=wmask)                    # --weapon keep still reports the weapon
        self.assertIsNotNone(k['crawl_weapon']); self.assertGreater(k['weapon_energy_share'], 0.2)

    def test_r1_session_layout_scored_and_ranked(self):
        """aa-r1 static2/: noaa, noaa_r1, noaa_r3, five stand-ins, tfaa1x, ss4, ss4_r1 -> score --dir; a set without its own ss4 is refused;
        two sets of one scene count once in rank.py"""
        import tempfile, shutil
        n, ref_ = synth.frame(0.3, 0.1); tf, _ = screen.run(screen.TFAA1X, n); d = tempfile.mkdtemp()
        try:
            for tag, im in [('noaa', n), ('noaa_r1', n), ('noaa_r3', n), ('ss4', ref_), ('ss4_r1', ref_), ('tfaa1x', tf), ('penny', tf), ('keel', tf),
                            ('kerf', tf), ('keel9', tf), ('kerf132', tf)]:
                C.save(os.path.join(d, tag + '.png'), im)
            ref, rr, noaa, nr, cands, used = score.load_set(d)
            self.assertEqual((len(rr), len(nr), sorted(cands)), (1, 2, ['keel', 'keel9', 'kerf', 'kerf132', 'penny', 'tfaa1x']))
            self.assertEqual(len(used), 11)
            os.remove(os.path.join(d, 'ss4.png'))
            with self.assertRaises(SystemExit): score.load_set(d)             # first r1static layout: no SS reference of its own
            C.save(os.path.join(d, 'ss4.png'), ref_)
            out = os.path.join(d, 's.json'); r = score.main(['--dir', d, '--scene', 'gpu2', '--canaries', '--ref-shift', 'none', '--hud', 'none', '--out', out])
            self.assertTrue({'penny', 'keel9', 'kerf132', 'tfaa1x'} <= set(r['entries'])); self.assertEqual(r['scene'], 'gpu2')
            self.assertIsNotNone(r['noise_floor'].get('noaa_repeat'))
        finally: shutil.rmtree(d, ignore_errors=True)
        a = {'scene': 'gpu2', 'set': 'static', 'canary_check': {'valid': True}, 'entries': {'penny': {'static': 0.5}, 'noaa': {'static': 1.0}}}
        b = {'scene': 'gpu2', 'set': 'static2', 'canary_check': {'valid': True}, 'entries': {'penny': {'static': 0.9}, 'noaa': {'static': 1.0}}}
        rk = rank.rank([a, b], [], {})
        self.assertEqual((rk['superseded_sets']['static'], rk['entries']['penny']['static']), (['static'], 0.9))      # the later set wins, counted once


class CostModel(unittest.TestCase):
    """costest.py: the measured cost model of docs/modules/tooling.md"""
    R1 = os.path.join(ROOT, 'tests', 'data', 'aa-comp', 'r1')

    def spec(self, d): return json.load(open(os.path.join(self.R1, d, 'submission.json')))

    def test_fit_against_every_measured_r1_pass(self):
        rows = costest.fitcheck()
        self.assertEqual(len(rows), 17)
        errs = [e for _, _, _, _, e in rows]
        self.assertLess(math.sqrt(sum(e * e for e in errs) / len(errs)), 0.04)
        for d, n, meas, model, e in rows:
            self.assertLess(abs(e), 0.07, (d, n)); self.assertLess(abs(e) / meas, 0.035, (d, n))
        tot = {}
        for d, _, meas, model, _ in rows: tot.setdefault(d, [0, 0]); tot[d][0] += meas; tot[d][1] += model
        for d, (m, e) in tot.items(): self.assertLess(abs(e - m), 0.1, d)       # chain totals within 0.1 ms

    def test_pass_shapes(self):
        sc = costest.scales(self.spec('penny')); p = {q['name']: costest.shape_of(q, sc) for q in self.spec('penny')['passes']}
        self.assertEqual((p['p0a_detect_ring']['s_t'], p['p0a_detect_ring']['Vd'], p['p0a_detect_ring']['zc']), (0.25, 1.0, False))
        self.assertEqual((p['p1_ztransfer']['R'], p['p1_ztransfer']['Vc']), (1, 0.0625))
        self.assertTrue(p['p2_blend']['zc'])
        sc = costest.scales(self.spec('keel')); k = {q['name']: costest.shape_of(q, sc) for q in self.spec('keel')['passes']}
        self.assertEqual((k['p1_detect']['own'], k['p3_temporal']['nf'], k['p2_along_edge']['nf']), (1, 2, 0))
        st = {'name': 's', 'target': 'scene', 'stages': [{'source': 'scene'}], 'stencil': {'func': 'equal', 'ref': 0, 'mask': 1}}
        self.assertIn('no cull saving', costest.shape_of(st, {'scene': 1.0})['notes'][0])
        self.assertAlmostEqual(costest.estimate(costest.tfaa1x_spec())['paused_ms'], 6.03, delta=0.1)
        lo, hi = costest.estimate(self.spec('kerf'), f=0.02), costest.estimate(self.spec('kerf'), f=0.04)
        self.assertLess(lo['paused_ms'], hi['paused_ms'])
        self.assertGreater(costest.estimate(self.spec('kerf'), f=0.03, shape='thin')['paused_ms'],
                           costest.estimate(self.spec('kerf'), f=0.03, shape='block')['paused_ms'])

    def test_vertex_passes_unmodelled(self):
        """a strip / line / vertex-buffer pass gets no number; the total is marked incomplete"""
        spec = self.spec('kerf')
        spec['passes'].insert(0, {'name': 'seam_strips', 'target': 'scene', 'draw': 'strips', 'stages': [], 'z': None})
        spec['passes'].append({'name': 'silh', 'target': 'scene', 'vertex_buffer': 'cpu', 'stages': []})
        est = costest.estimate(spec)
        rows = {r['name']: r for r in est['passes']}
        self.assertIsNone(rows['seam_strips']['ms']); self.assertIsNone(rows['silh']['ms'])
        self.assertEqual((est['unmodelled'], est['complete']), (['seam_strips', 'silh'], False))
        self.assertIn('unmodelled', est['verdict']); self.assertIn('UNMODELLED', costest.report(est))
        self.assertAlmostEqual(est['paused_ms'], costest.estimate(self.spec('kerf'))['paused_ms'], places=3)
        self.assertTrue(costest.estimate(self.spec('kerf'))['complete'])
        n, _ = synth.frame(0.3, 0.1)
        self.assertEqual(costest.zmasks_from_frame(spec, n), {})             # no mask measured after a vertex pass

    def test_cli_on_a_frame(self):
        """--in measures the Z masks with screen.py; with the mask pass removed the Z-culled passes cost the floor (B1)"""
        import tempfile, shutil, io, contextlib
        n, _ = synth.frame(0.3, 0.1); d = tempfile.mkdtemp()
        try:
            img = os.path.join(d, 'noaa.png'); C.save(img, n)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                est = costest.main([os.path.join(self.R1, 'kerf', 'submission.json'), '--in', img])
            self.assertIn('paused', out.getvalue())
            zc = [r for r in est['passes'] if r['zc']]
            self.assertEqual(len(zc), 2); self.assertTrue(all(r['pz_from'] == 'frame' and r['pz'] > 0 for r in zc))
            spec = self.spec('kerf'); spec['passes'] = spec['passes'][1:]
            e2 = costest.estimate(spec, costest.zmasks_from_frame(spec, n))
            self.assertTrue(all(abs(r['ms'] - costest.Z0) < 1e-6 for r in e2['passes']))
        finally: shutil.rmtree(d, ignore_errors=True)


class G0Register(unittest.TestCase):
    """tools/aa_eval/g0_register.py (flint G0): synthetic bursts in the console's file format (burst.json + hNN.raw + gNN.raw)"""
    W, H, CX0, CY0, CW, CH = 1280, 720, 384, 216, 512, 288
    QK = 0.02 * 65535

    @classmethod
    def setUpClass(cls):
        import cv2
        sys.path.insert(0, os.path.join(ROOT, 'tools', 'aa_eval'))
        import g0_register as G
        cls.G = G
        rng = np.random.RandomState(5)
        t = np.zeros((2048, 2048), np.float32)
        for _ in range(1500):
            x, y = rng.randint(0, 2000, 2); w_, h_ = rng.randint(6, 90, 2)
            cv2.rectangle(t, (int(x), int(y)), (int(x + w_), int(y + h_)), float(rng.uniform(0.1, 1.0)), -1)
        cls.tex = cv2.GaussianBlur(t, (0, 0), 0.7)

    def frames(self, d, cams, mode, occ_val, valid=1):
        """cams = [(position, yaw)]; mode 'plane' (a wall 5 units ahead; strafe) or 'sky' (directions; turn)"""
        import cv2
        G = self.G; os.makedirs(d); fx = fy = 800.0; cx, cy = self.W / 2, self.H / 2; fr = []
        xx, yy = np.meshgrid(np.arange(self.CX0, self.CX0 + self.CW) + .5, np.arange(self.CY0, self.CY0 + self.CH) + .5)
        for i, (P, yaw) in enumerate(cams):
            Fv = np.array([math.sin(yaw), math.cos(yaw), 0.0]); Uv = np.array([0.0, 0.0, 1.0]); Rv = np.cross(Fv, Uv)
            tx, ty = ((xx - cx) / fx)[..., None], (-(yy - cy) / fy)[..., None]
            dv = Rv * tx + Uv * ty + Fv
            if mode == 'plane':
                s_ = (5.0 - P[1]) / dv[..., 1]; pw = np.array(P) + s_[..., None] * dv
                u, v = pw[..., 0] * 160.0 + 1000, -pw[..., 2] * 160.0 + 1000
            else:
                u = np.arctan2(dv[..., 0], dv[..., 1]) * 800.0 + 1000; v = -np.arcsin(dv[..., 2] / np.linalg.norm(dv, axis=-1)) * 800.0 + 1000
            im = cv2.remap(self.tex, u.astype(np.float32), v.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
            bgra = np.dstack([im, im, im, np.ones_like(im)])
            (np.clip(bgra, 0, 1) * 255 + 0.5).astype(np.uint8).tofile(os.path.join(d, 'h%02d.raw' % i))
            fv = [np.array(P) + 100 * (Fv + t_ * Rv + u_ * Uv) for t_, u_ in ((-0.8, 0.45), (0.8, 0.45), (0.8, -0.45), (-0.8, -0.45))]
            hd = [0x31443047, 40, 256, 144, 500 + i, 7, 3 + i, valid, *struct.unpack('<3I', struct.pack('<3f', *P)), *struct.unpack('<3I', struct.pack('<3f', *Fv)),
                  *struct.unpack('<3I', struct.pack('<3f', *Uv)), *struct.unpack('<15I', struct.pack('<15f', *np.concatenate([np.array(P)] + fv))),
                  *struct.unpack('<4I', struct.pack('<4f', -0.8, 0.45, 256 / 1.6, 144 / 0.9)), struct.unpack('<I', struct.pack('<f', self.QK))[0], self.W, self.H, 0]
            occ = np.full((144, 256), occ_val, '<u2')
            open(os.path.join(d, 'g%02d.raw' % i), 'wb').write(struct.pack('<40I', *hd) + occ.tobytes())
            fr.append(dict(i=i, present=500 + i, hook='h%02d.raw' % i, g0='g%02d.raw' % i, x=self.CX0, y=self.CY0, rw=self.W, rh=self.H, yaw=yaw, pitch=0.0))
        json.dump(dict(w=self.CW, h=self.CH, pitch=self.CW * 4, stride=1, frames=fr), open(os.path.join(d, 'burst.json'), 'w'))

    def test_header_roundtrip_and_camera(self):
        import tempfile, shutil
        d = tempfile.mkdtemp()
        try:
            self.frames(os.path.join(d, 'strafe_noaa_1'), [((0.02 * i, 0.0, 0.0), 0.0) for i in range(2)], 'plane', int(self.QK / 5.0))
            g = self.G.read_g0(os.path.join(d, 'strafe_noaa_1', 'g01.raw'))
            self.assertEqual((g['W'], g['H'], g['valid'], g['win'], g['frame']), (1280, 720, 1, 7, 4))
            self.assertAlmostEqual(g['pos'][0], 0.02, 6); self.assertAlmostEqual(g['qk'], self.QK, 2)
            c = self.G.camera(g)
            self.assertAlmostEqual(c['fx'], 800, 2); self.assertAlmostEqual(c['fy'], 800, 2); self.assertAlmostEqual(c['cx'], 640, 2); self.assertAlmostEqual(c['cy'], 360, 2)
            self.assertEqual(g['occ'].shape, (144, 256))
            open(os.path.join(d, 'bad.raw'), 'wb').write(b'x' * 100)
            with self.assertRaises(ValueError): self.G.read_g0(os.path.join(d, 'bad.raw'))
        finally: shutil.rmtree(d, ignore_errors=True)

    def test_vertex_grid_shape_and_depth(self):
        """33 x 19 vertices; a strafe of 0.02 at depth 5 moves the history by fx * 0.02 / 5 = +3.2 px; the grid sees it, rotation-only does not"""
        import tempfile, shutil
        d = tempfile.mkdtemp()
        try:
            self.frames(os.path.join(d, 'a'), [((0.0, 0.0, 0.0), 0.0), ((0.02, 0.0, 0.0), 0.0)], 'plane', int(self.QK / 5.0))
            ga, gb = [self.G.read_g0(os.path.join(d, 'a', 'g%02d.raw' % i)) for i in (0, 1)]
            pc, cc = self.G.camera(ga), self.G.camera(gb)
            stq, nfin = self.G.vertex_stq(pc, cc, gb['occ'], gb['qk'], 1280, 720)
            self.assertEqual(stq.shape, (19, 33, 3)); self.assertEqual(nfin, 627)
            u = stq[:, :, 0] / stq[:, :, 2]; x = np.arange(33) * 40.0 + .5
            self.assertAlmostEqual(float((u - x[None, :]).mean()), 3.2, delta=0.02)
            stq0, n0 = self.G.vertex_stq(pc, cc, gb['occ'], gb['qk'], 1280, 720, rot=True)
            self.assertEqual(n0, 0); self.assertTrue(np.allclose(stq0[:, :, 0] / stq0[:, :, 2], x[None, :], atol=1e-3))
        finally: shutil.rmtree(d, ignore_errors=True)

    def test_strafe_grid_beats_rotation_only_and_a_turn_is_equal(self):
        import tempfile, shutil
        d = tempfile.mkdtemp()
        try:
            self.frames(os.path.join(d, 'strafe_noaa_1'), [((0.02 * i, 0.0, 0.0), 0.0) for i in range(4)], 'plane', int(self.QK / 5.0))
            self.frames(os.path.join(d, 'pan_slow_noaa_1'), [((0.0, 0.0, 0.0), 0.0015 * i) for i in range(4)], 'sky', int(self.QK / 5.0))
            m = self.G.burst_metrics(os.path.join(d, 'strafe_noaa_1'))
            self.assertEqual(m['pairs'], 3); self.assertLess(m['ratio'], 0.3, m); self.assertGreater(m['mean_shift_px'], 2.5)
            self.assertEqual(self.G.verdict('strafe', [m['ratio']] * 3)['verdict'], 'go')
            p = self.G.burst_metrics(os.path.join(d, 'pan_slow_noaa_1'))
            self.assertEqual(p['pairs'], 3); self.assertAlmostEqual(p['ratio'], 1.0, delta=0.02, msg=p)       # no translation: the grid IS the rotation homography
            self.assertEqual(self.G.verdict('pan_slow', [p['ratio']] * 3)['verdict'], 'go')
            self.assertEqual(self.G.verdict('walk', [0.8, 0.9, 0.7])['verdict'], 'KILL')
            self.assertEqual(self.G.verdict('walk', [0.8, 0.5, 0.7])['verdict'], 'go')
            self.assertEqual(self.G.verdict('strafe', [0.65, 0.5, 0.7])['verdict'], 'KILL')
            out = self.G.main([d, '--out', os.path.join(d, 'g0.json')])
            self.assertEqual(out['strafe']['verdict'], 'go'); self.assertEqual(out['pan_slow']['verdict'], 'go')
            self.assertTrue(os.path.exists(os.path.join(d, 'g0.json')))
        finally: shutil.rmtree(d, ignore_errors=True)

    def test_invalid_camera_and_gaps_are_skipped(self):
        import tempfile, shutil
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, 'walk_noaa_1')
            self.frames(p, [((0.02 * i, 0.0, 0.0), 0.0) for i in range(3)], 'plane', int(self.QK / 5.0), valid=0)
            m = self.G.burst_metrics(p)
            self.assertEqual((m['pairs'], m['ratio']), (0, None))
            j = json.load(open(os.path.join(p, 'burst.json'))); del j['frames'][1]['g0']; json.dump(j, open(os.path.join(p, 'burst.json'), 'w'))
            with self.assertRaises(ValueError): self.G.burst_metrics(p)
        finally: shutil.rmtree(d, ignore_errors=True)


class SeamSweep(unittest.TestCase):
    """task 073: the live temporal-artifact metric (canaries on synthetic pans), cost / counter statistics, the matrix, and a dry run of the
    whole sweep driver against the fake console, including a BUG-040 lock and the resume"""
    @classmethod
    def setUpClass(cls):
        import temporal as T
        cls.T = T
        K, v = 14, 0.37
        fr = [synth.frame(sx=k * v, sy=0.11 * k, tex_f=0.3) for k in range(K)]       # (tex_f 0.3: a mipmapped-looking texture, no texture crawl)
        cls.meta = [{'tick': 100 + k} for k in range(K)]
        cls.S = [r for _, r in fr]; cls.N = [n for n, _ in fr]                      # SEAM full ~ the supersampled frame; SEAM off = no-AA
        cls.ref = T.run_metrics(cls.S, cls.meta, live_crawl=False)

    def ex(self, seq):
        m = self.T.run_metrics(seq, self.meta, live_crawl=False)
        return self.T.paired_excess([m], [self.ref], 'pop')[0], self.T.paired_excess([m], [self.ref], 'ghost')[0], m

    def test_temporal_canaries(self):
        T, S, N = self.T, self.S, self.N
        d1 = list(S); d1[7] = N[7]                                                  # every line dropped for 1 frame
        d2 = list(S); d2[7] = N[7]; d2[8] = N[8]                                    # ... for 2 frames
        sp = T.quiet_spot(S[7]); self.assertIsNotNone(sp)
        g1 = list(S); g1[7] = T.add_line(S[7], *sp, amp=0.15)                       # an extra line off any edge, 1 frame
        gf = list(S); gf[7] = T.add_line(S[7], *sp, amp=0.06)                       # ... faint
        g2 = list(S); g2[7] = T.add_line(S[7], *sp, amp=0.15); g2[8] = T.add_line(S[8], *sp, amp=0.15)
        pe = [T.add_line(f, *sp, amp=0.15) for f in S]                              # the same line in EVERY frame: static, not temporal
        r = {nm: self.ex(q) for nm, q in (('self', S), ('drop1', d1), ('drop2', d2), ('ghost1', g1), ('faint', gf), ('ghost2', g2), ('persist', pe),
                                           ('blur', [C.blur3(f) for f in S]), ('off', N))}
        self.assertEqual(r['self'][:2], (0.0, 0.0))
        self.assertGreater(r['drop1'][0], 40.0, r['drop1'][:2]); self.assertGreater(r['drop2'][0], 10.0, r['drop2'][:2])
        for k in ('ghost1', 'faint', 'ghost2'): self.assertGreater(r[k][1], 1.0, (k, r[k][:2]))
        self.assertGreater(r['ghost1'][1], 2 * r['faint'][1])
        self.assertLess(r['persist'][1], 0.2, r['persist'][:2])                     # a persistent extra line is score.py's B region, not a pop
        self.assertLess(r['persist'][0], 1.0)
        self.assertEqual(r['blur'][2]['ghost_lum'], 0.0); self.assertLess(r['blur'][0], 1.0)   # a stable blur does not pop
        self.assertLess(r['off'][0] + r['off'][1], 0.1 * r['drop1'][0], (r['off'][:2], r['drop1'][:2]))   # SEAM off (aliased, stable): far below a drop
                                                                                    # (what is left: the 0.6-px pole's own temporal aliasing)
        self.assertTrue(any(e['kind'] == 'ghost' for e in r['ghost1'][2]['events']))
        ev = [e for e in r['ghost1'][2]['events'] if e['kind'] == 'ghost'][0]
        self.assertEqual(ev['frame'], 7)

    def test_paired_excess_fallback_unpaired(self):
        T = self.T
        a = {'series': [{'tick': 1, 'pop': 5.0}, {'tick': 2, 'pop': 1.0}]}; b = {'series': [{'tick': 9, 'pop': 2.0}, {'tick': 8, 'pop': 2.0}]}
        ex, paired = T.paired_excess([a], [b]); self.assertFalse(paired); self.assertAlmostEqual(ex, 1.5)
        c = {'series': [{'tick': 1, 'pop': 1.0}, {'tick': 2, 'pop': 3.0}]}
        ex, paired = T.paired_excess([a], [c]); self.assertTrue(paired); self.assertAlmostEqual(ex, 2.0)   # (4 + max(0, -2)) / 2

    def test_cost_ring_and_counters(self):
        T = self.T
        ring = list(range(512))
        self.assertEqual(T.ring_entries(ring, 250, 260, 0), [250, 251, 252, 253, 254, 255, 0, 1, 2, 3])      # (wraps: newest 10 of the CPU half)
        self.assertEqual(T.ring_entries(ring, 0, 1000, 256)[:2], [256 + (1000 - 256) % 256, 256 + (1001 - 256) % 256])
        c = T.cost_stats([1000] * 19 + [5000], [500] * 20)
        self.assertEqual(c['cpu_us']['max'], 5000); self.assertAlmostEqual(c['cpu_stock_us']['mean'], 1.91 * 1200, 0)
        self.assertEqual(c['gpu_us']['p95'], 500.0); self.assertGreater(c['total_stock_us']['max'], 1.91 * 5000)
        a = {'st': {'runs': 0, 'lines_sum': 0, 'sk_wait': 0}, 'rigid': {'rec': 0, 'shed': 0, 'evict': 0, 'swait': 0}, 'skin': {'rec': 0}, 'cst': {'rec': 0, 'flip': 0, 'pen': 0, 'evc': 0}, 'dropc': 3}
        b = {'st': {'runs': 300, 'lines_sum': 600000, 'sk_wait': 2}, 'rigid': {'rec': 2400, 'shed': 60, 'evict': 5, 'swait': 1}, 'skin': {'rec': 600},
             'cst': {'rec': 3000, 'flip': 30, 'pen': 300, 'evc': 0}, 'dropc': 40}
        r = T.counter_rates(a, b, 10.0)
        self.assertEqual(r['lines_per_frame'], 2000.0); self.assertEqual(r['records_per_frame'], 10.0)
        self.assertAlmostEqual(r['shed_per_object_s'], 60 * 30.0 / 3000); self.assertAlmostEqual(r['pen_changes_per_object_s'], 30 * 30.0 / 3000)
        self.assertEqual(r['forced_drops'], 37); self.assertEqual(r['skips'], {'sk_wait': 2})
        self.assertNotIn('budget', r)
        a['sbs'] = {'frames': 100, 'obj': 1000, 'och': 2, 'oshedsum': 50, 'ointsum': 10, 'bintsum': 0, 'bsilsum': 0, 'eligsum': 300, 'beligsum': 0, 'latef': 0, 'floor': 0,
                    'shedf': 10, 'up': 1, 'dn': 0, 'cyf': 0, 'cyo': 0, 'cyb': 0, 'lv': 0, 'lvmax': 0, 'tgt': 33333}   # task 078 r1
        b['sbs'] = {'frames': 400, 'obj': 4000, 'och': 8, 'oshedsum': 650, 'ointsum': 160, 'bintsum': 3000, 'bsilsum': 600, 'eligsum': 1800, 'beligsum': 6000, 'latef': 60,
                    'floor': 3, 'shedf': 160, 'up': 4, 'dn': 1, 'cyf': 733 * 300, 'cyo': 733 * 600, 'cyb': 0, 'lv': 26, 'lvmax': 28, 'tgt': 33333}
        r = T.counter_rates(a, b, 10.0)['budget']
        self.assertEqual((r['level_end'], r['level_max'], r['target_us'], r['shed_per_frame'], r['eligible_objects_per_frame'], r['eligible_bsp_lines_per_frame'],
                          r['below_target_frac'], r['floor_hit_frac'], r['raises'], r['restores'], r['logic_us_per_frame']),
                         (26, 28, 33333, {'object': 2.0, 'object_interior': 0.5, 'bsp_interior': 10.0, 'bsp_silhouette': 2.0}, 5.0, 20.0, 0.2, 0.01, 3, 1, 3.0))
        self.assertAlmostEqual(r['changes_per_object_s'], 6 * 30.0 / 3000)

    def test_knobs_paths_matrix(self):
        import seam_sweep as SW, sweep_console as SC
        self.assertEqual(SC.encode_knob('seam.lodl', 1.5, ('lodl',)), ('seam_lodl', struct.pack('<f', 1.5).hex()))
        self.assertEqual(SC.encode_knob('seam.drop', SW.CANARY_DROP), ('seam_drop', struct.pack('<I', 0xF108).hex()))
        self.assertEqual(SC.encode_knob('poke.g_seam_force', '0x01'), ('g_seam_force', '01'))
        with self.assertRaises(ValueError): SC.encode_knob('lodl', 1)
        rec = SC.hrec([{'ticks': 3}, {'ticks': 2, 'rx': 9000, 'lx': -20000}])
        self.assertEqual(len(rec), 64 + 5 * 24); self.assertEqual(struct.unpack_from('<4I', rec), (0x43455248, 1, 5, 24))
        self.assertEqual(struct.unpack_from('<IH2x8x4h', rec, 64 + 4 * 24), (4, 0, -20000, 0, 9000, 0))
        sc = os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'seam_sweep_scenes.json')
        m = {'name': 't', 'scenes': ['beach'], 'scenes_file': sc, 'base': {'seam.lodl': 0, 'seam.loda': 0}, 'mode': 'grid',
             'factors': {'seam.lodl': [1, 2], 'seam.loda': [16, 32, 64]}, 'configs': [{'name': 'dup', 'knobs': {'seam.lodl': 1, 'seam.loda': 16}}]}
        g = SW.expand(m)
        self.assertEqual([c['id'] for c in g[:3]], ['ref_full', 'ref_off', 'canary_drop']); self.assertEqual(len(g), 3 + 6)   # (the duplicate merged)
        self.assertEqual(g[1]['knobs']['seam.src'], 0); self.assertEqual(g[0]['knobs'], {'seam.lodl': 0, 'seam.loda': 0, 'seam.src': 15, 'seam.drop': 0})
        self.assertEqual(len(SW.expand(dict(m, mode='ofat'))), 3 + 5 + 1)        # (one factor at a time + the explicit pair)
        with self.assertRaises(SystemExit): SW.expand(dict(m, factors={'seam.mbud': [1]}))                     # no default in base
        f = os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'seam_sweep_matrix.json')
        mm = SW.load_matrix(f); e = SW.estimate(mm)
        self.assertGreater(e['hours'], 2); self.assertGreater(e['console_commands'], 1000); self.assertGreaterEqual(e['launches'], 2)
        fc = SC.FakeConsole('/tmp')                                                 # an optional base knob the build lacks is skipped, a plain one refuses
        self.assertEqual(fc.set_knobs({'?seam.nosuch': 1, 'seam.lodl': 2.0}), []); self.assertEqual(fc.set_knobs({'seam.nosuch': 1}), ['seam_nosuch'])

    def test_dry_run_lock_resume_report(self):
        import seam_sweep as SW, shutil, tempfile, io, contextlib
        d = tempfile.mkdtemp(prefix='sweep073_')
        try:
            mf = os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'seam_sweep_calib.json')
            with contextlib.redirect_stdout(io.StringIO()):
                rc1 = SW.main(['run', mf, '--fake', '--out', d, '--fake-lock-after', '5'])
            st = json.load(open(os.path.join(d, 'state.json')))
            self.assertEqual(rc1, 3); self.assertEqual(len(st['locks']), 1)
            lk = st['locks'][0]; self.assertEqual(lk['kind'], 'take'); self.assertIn('cmds_this_invocation', lk); self.assertTrue(lk['recent_items'])
            self.assertNotIn(lk['key'], st['done'])
            with contextlib.redirect_stdout(io.StringIO()):
                rc2 = SW.main(['run', mf, '--fake', '--out', d])
            st = json.load(open(os.path.join(d, 'state.json')))
            self.assertEqual(rc2, 0); self.assertNotIn(lk['key'], st['done'])        # the locked take: recorded, skipped
            self.assertEqual(st['epoch']['beach'], 2)                                   # (the resume reloaded the scene)
            self.assertTrue(all(v.get('cmds') is not None for v in st['done'].values()))
            with contextlib.redirect_stdout(io.StringIO()):
                SW.main(['score', d]); SW.main(['report', d])
            rk = json.load(open(os.path.join(d, 'results', 'ranking.json')))
            v = rk['validity']['beach']
            self.assertTrue(v['static'] and v['crawl'] and v['live'] and v['combined'], v)
            self.assertEqual(rk['best'], 'ref_full')
            rows = rk['rows']; lod = [i for i in rows if rows[i]['name'].startswith('lodl')][0]; c2 = [i for i in rows if rows[i]['name'].startswith('canary: 2')][0]
            sc = lambda i, k: rows[i]['scenes']['beach'].get(k)
            self.assertGreater(sc(lod, 'static'), sc('ref_full', 'static')); self.assertLess(sc(lod, 'static'), 1.0)
            self.assertAlmostEqual(sc('ref_off', 'static'), 1.0, 2)
            self.assertAlmostEqual(sc('canary_drop', 'temporal'), 1.0, 6)
            self.assertGreater(sc(c2, 'temporal'), 0.15); self.assertLess(sc(lod, 'temporal'), 0.1); self.assertLess(sc('ref_off', 'temporal'), 0.1)
            self.assertLess(rows['ref_off']['cpu_stock_p95'], rows['ref_full']['cpu_stock_p95'])
            self.assertTrue(os.path.exists(os.path.join(d, 'results', 'index.html'))); self.assertTrue(os.path.exists(os.path.join(d, 'results', 'html', 'beach.html')))
            with open(os.path.join(d, 'results', 'index.html')) as f:
                html = f.read()
            self.assertIn('Live ref_full take-to-take noise', html)
            self.assertIn('Costs use only takes with CHECK off', html)
            with open(os.path.join(d, 'results', 'results.csv')) as f: self.assertGreaterEqual(len(f.read().splitlines()), 6)
            # a start while the console is still latched: exit 3, nothing recorded
            import sweep_console as SCN
            r = SW.Runner(SW.load_matrix(mf), d, SCN.FakeConsole(d)); r.con.latched = lambda: True
            n0 = len(r.st['locks']); code, _ = r.run(); self.assertEqual(code, 3); self.assertEqual(len(r.st['locks']), n0)
        finally: shutil.rmtree(d, ignore_errors=True)

    def test_hwconsole_live_take_is_low_traffic(self):
        """HwConsole.live_run over a stubbed hw.py: the command sequence, no polling (bounded reads), files fetched by known size"""
        import sweep_console as SC, tempfile, shutil
        sys.path.insert(0, os.path.join(ROOT, 'tools')); import hw
        d = tempfile.mkdtemp(prefix='hwc073_'); calls = []; saved = {}
        tick = [5000]
        def stub(name, fn):
            saved[name] = getattr(hw, name); setattr(hw, name, fn)
        try:
            os.makedirs(os.path.join(d, 'agent'))
            stub('AG', os.path.join(d, 'agent')); stub('latched', lambda: None)
            stub('_vpad', lambda p=0: calls.append('vpad'))
            stub('burst_arm', lambda k, crop, stride, src: calls.append('arm'))
            stub('burst_trigger', lambda wait=True: calls.append('trigger'))
            stub('_burst_st', lambda: (calls.append('st'), {'state_name': 'done', 'dir': 7})[1])
            stub('burst_rm', lambda n: calls.append('rm'))
            stub('pause', lambda: calls.append('pause')); stub('resume', lambda: calls.append('resume'))
            stub('_speed_addr', lambda: 0x2F8CB0)                                        # task 099: resume = ONE game_speed write, no verify
            stub('poke', lambda a, hx, verify=True: calls.append('speed %s %s %s' % (hex(a), hx, verify)))
            def u32(a):
                calls.append('peek'); tick[0] += 40; return 0x1000 if a == hw.GAME_TIME else tick[0]
            stub('_u32', u32)
            def get(name, local, overwrite=False):
                calls.append('get_json'); p_ = os.path.join(d, *local.split('/')); os.makedirs(os.path.dirname(p_), exist_ok=True)
                json.dump({'w': 16, 'h': 8, 'pitch': 64, 'frames': [{'hook': 'h%02d.raw' % i} for i in range(3)]}, open(p_, 'w'))
                return {}
            stub('get', get)
            def agent(cmd, wait=30, **a):
                calls.append(cmd)
                if cmd == 'get':
                    with open(os.path.join(d, *a['local'].split('/')), 'wb') as f_: f_.write(bytes(16 * 8 * 4))
                    return {'bytes': 16 * 8 * 4}
                return {'play_on': True}
            stub('agent', agent)
            import hwcap
            saved_sess = hwcap.SESSION; saved['_agent1'] = hw._agent1                    # (HwConsole wraps it: restored below)
            con = SC.HwConsole('t073', 'sw'); con.gap = 0.0
            orig_sleep = SC.time.sleep; SC.time.sleep = lambda s_: None
            try: folder, info = con.live_run('sw/take', 'sw_x.inp', 340, 60, 3, '448x256')
            finally: SC.time.sleep = orig_sleep; hwcap.use_session(saved_sess)
            self.assertEqual([c for c in calls if c != 'peek'], ['vpad', 'arm', 'play', 'speed 0x2f8cb0 0000803f False', 'trigger', 'st', 'pause', 'get_json', 'get', 'get', 'get', 'rm'])
            self.assertLessEqual(calls.count('peek'), 4)                                # (game-time pointer once, then 3 tick reads: no polling)
            self.assertEqual(sorted(os.listdir(folder)), ['burst.json', 'h00.raw', 'h01.raw', 'h02.raw'])
            self.assertIn('sent_at', info); self.assertNotIn('trigger_est', info)
        finally:
            for k, v in saved.items(): setattr(hw, k, v)
            shutil.rmtree(d, ignore_errors=True)


class SeamSweepValidity(unittest.TestCase):
    """task 088: why a stage is invalid, resumed runs (epoch change, locked refs, missing reference), --redo / revalidate (fake console)"""
    MF = os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'seam_sweep_calib.json')

    def sw(self, *a):
        import seam_sweep as SW, io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc = SW.main(list(a))
        return rc, buf.getvalue()

    def setUp(self):
        import tempfile
        self.d = tempfile.mkdtemp(prefix='sweep088_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.d, ignore_errors=True))

    def st(self): return json.load(open(os.path.join(self.d, 'state.json')))
    def put(self, st): json.dump(st, open(os.path.join(self.d, 'state.json'), 'w'))
    def dg(self):
        import seam_sweep as SW
        return SW.diagnose(self.d, SW.score_dir(self.d)) if self.sw('score', self.d) else None

    def test_resumed_run_epoch_change_is_valid_and_paired_within_epoch(self):
        import seam_sweep as SW
        self.assertEqual(self.sw('run', self.MF, '--fake', '--out', self.d, '--fake-lock-after', '5')[0], 3)
        self.assertEqual(self.sw('run', self.MF, '--fake', '--out', self.d)[0], 0)             # the resume reloads the scene: epoch 2
        takes = [json.load(open(f)) for f in glob.glob(os.path.join(self.d, 'beach', 'live', '*', 'take.json'))]
        self.assertEqual({t['epoch'] for t in takes}, {1, 2})                                  # takes of both epochs are on disk
        self.sw('score', self.d); rc, txt = self.sw('revalidate', self.d)
        self.assertEqual(rc, 0, txt)
        sc = json.load(open(os.path.join(self.d, 'results', 'scores.json')))
        det = sc['scenes']['beach']['live']['check']['detail']
        self.assertEqual(set(det['ref_full_epochs']), {'1', '2'}); self.assertEqual(det['cross_epoch_pairs'], [])
        self.assertIn('VALID', txt); self.assertNotIn('INVALID', txt)

    def test_locked_refs_item_is_retried_not_skipped(self):
        """11-12 calib2: static|refs was recorded as a LOCK and skipped for good: every static item was then silently blocked, the run said
        'all items done' and static stayed invalid"""
        self.assertEqual(self.sw('run', self.MF, '--fake', '--out', self.d)[0], 0)
        st = self.st()
        for k in [k for k in st['done'] if k.startswith('beach|static|')]: st['done'].pop(k)
        st['locks'].append({'key': 'beach|static|refs', 'scene': 'beach', 'cfg': None, 'kind': 'static_refs', 'error': 'hang', 't': 'x'})
        self.put(st)
        shutil_rm = __import__('shutil').rmtree
        for e in glob.glob(os.path.join(self.d, 'beach', 'e*', 'static')): shutil_rm(e)
        rc, _ = self.sw('run', self.MF, '--fake', '--out', self.d)
        self.assertEqual(rc, 0); st = self.st()
        self.assertTrue(all(st['done'][k]['ok'] for k in st['done'] if k.startswith('beach|static|')))
        self.assertIn('beach|static|refs', st['done'])
        self.assertEqual(self.sw('revalidate', self.d)[0], 0)

    def test_blocked_block_is_not_all_done(self):
        """the refs item cannot run (too many locks in the scene): exit 5 INCOMPLETE naming it, never exit 0"""
        mf = json.load(open(self.MF)); mf['limits'] = dict(mf.get('limits') or {}, max_locks_per_scene=1); f = os.path.join(self.d, 'm.json')
        json.dump(mf, open(f, 'w'))
        self.assertEqual(self.sw('run', f, '--fake', '--out', self.d + '/o', '--budget', '0')[0], 0)
        o = self.d + '/o'; st = json.load(open(o + '/state.json'))
        for k in [k for k in st['done'] if k.startswith('beach|crawl|')]: st['done'].pop(k)
        st['locks'] = [{'key': 'beach|live|r0|00|ref_full', 'scene': 'beach', 'kind': 'take', 't': 'x'}]
        json.dump(st, open(o + '/state.json', 'w'))
        rc, out = self.sw('run', f, '--fake', '--out', o)
        self.assertEqual(rc, 5, out); self.assertIn('INCOMPLETE', out); self.assertIn('crawl', out)
        self.assertEqual(json.load(open(o + '/state.json'))['last_exit']['code'], 5)

    def test_missing_reference_says_why_and_redo_fixes_it(self):
        self.assertEqual(self.sw('run', self.MF, '--fake', '--out', self.d)[0], 0)
        for f in glob.glob(os.path.join(self.d, 'beach', 'e*', 'static', 'ss4.png')): os.remove(f)      # the SS reference is gone (a lost / stale epoch)
        rc, txt = self.sw('revalidate', self.d)
        self.assertEqual(rc, 6); self.assertIn('beach static: INVALID', txt); self.assertIn('no static result', txt)
        self.assertIn('beach crawl: VALID', txt); self.assertIn('beach live: VALID', txt)
        self.assertIn("--redo 'beach|static|*'", txt)                                           # all items were "done": the whole block is named
        rr = json.load(open(os.path.join(self.d, 'results', 'revalidate.json')))['beach']['static']
        self.assertFalse(rr['valid']); self.assertEqual(len(rr['rerun']), rr['items'])
        rc, out = self.sw('run', self.MF, '--fake', '--out', self.d, '--redo', 'beach|static|*')
        self.assertEqual(rc, 0, out); self.assertIn('REDO: %d items' % rr['items'], out)
        self.assertEqual(self.sw('revalidate', self.d)[0], 0)

    def test_epoch_mismatched_reference_is_never_scored(self):
        """configs of epoch e2 with the references of e1 only: that epoch dir has no complete set; the stage is invalid with the reason"""
        self.assertEqual(self.sw('run', self.MF, '--fake', '--out', self.d)[0], 0)
        ep = sorted(glob.glob(os.path.join(self.d, 'beach', 'e*', 'static')))
        self.assertTrue(ep); e1 = ep[0]; e2 = os.path.join(os.path.dirname(os.path.dirname(e1)), 'e9', 'static'); os.makedirs(e2)
        for n in os.listdir(e1):
            if n not in ('ss4.png', 'noaa_shot.png', 'noaa'): __import__('shutil').copytree(os.path.join(e1, n), os.path.join(e2, n))
        __import__('shutil').rmtree(e1)                                                          # only the "later epoch" is left, without its references
        rc, txt = self.sw('revalidate', self.d)
        self.assertEqual(rc, 6); self.assertIn('beach static: INVALID', txt); self.assertIn("epoch dirs with static: ['e9']", txt)

    def test_live_failed_take_is_retried_in_a_later_invocation(self):
        self.assertEqual(self.sw('run', self.MF, '--fake', '--out', self.d)[0], 0)
        st = self.st(); k = 'beach|live|r0|00|ref_full'
        st['done'][k] = {'ok': False, 'error': 'path file missing on D:', 'epoch': 1}; self.put(st)
        rc, txt = self.sw('revalidate', self.d)
        self.assertIn('19 / 20 items ok', txt)                                                   # (still valid: 6 ref_full takes remain)
        self.assertEqual(self.sw('run', self.MF, '--fake', '--out', self.d)[0], 0)              # given-up items get their tries again
        self.assertTrue(self.st()['done'][k]['ok'])

    def test_window_filter_and_epoch_pairing(self):
        """frames outside the path window are not scored; a take pairs with its own epoch's ref_full takes"""
        import seam_sweep as SW
        def run(cfg, ep, tick0, pop):
            ser = [{'tick': tick0 + i, 'pop': pop, 'ghost': pop / 2} for i in range(10)]
            return {'take': {'cfg': cfg, 'epoch': ep, 'window': [20, 100]}, 'series': ser, 'events': [], 'crawl_live': None, 'flick_live': None}
        tk = {}
        for i, (ep, pop) in enumerate([(1, 1.0), (1, 1.2), (1, 1.1), (2, 9.0), (2, 9.2), (2, 9.1)]): tk['ref%d' % i] = run('ref_full', ep, 30, pop)
        tk['can1'] = run('canary_drop', 1, 30, 31.0); tk['can2'] = run('canary_drop', 2, 30, 39.0); tk['out'] = run('c1', 1, 0, 50.0)   # out: ticks 0-9, window 20+
        r = SW.live_summary(tk, [])
        self.assertEqual(r['dropped_out_of_window'], {'out': 'c1'})
        self.assertAlmostEqual(r['entries']['canary_drop']['pop_excess'], 30.0 - 0.0 + 0.0, delta=3.0)       # ~30 over each epoch's own reference (not ~8 / ~38)
        self.assertEqual(r['check']['detail']['cross_epoch_pairs'], [])
        self.assertTrue(r['check']['ref_repeats'])

    def test_live_core_restored_and_settled_before_every_take(self):
        """Real fake-console captures: one save per epoch, including retries and load-budget relaunches."""
        import seam_sweep as SW, sweep_console as SC
        from unittest.mock import patch
        events = []; starts = []; rings = []
        class Console(SC.FakeConsole):
            fail_settle = True
            def save_scene(c, name):
                events.append(('save', name)); return super().save_scene(name)
            def load_scene(c, name, sc):
                events.append(('load', name)); return super().load_scene(name, sc)
            def wait_scene_loaded(c, want_map, frames=60, tries=3):
                events.append(('settle', want_map))
                if c.fail_settle:
                    c.fail_settle = False; raise SC.Fail('load not settled')
                return super().wait_scene_loaded(want_map, frames, tries)
            def relaunch(c, tag, wait=150):
                events.append(('relaunch', tag)); return super().relaunch(tag, wait)
            def live_run(c, *a, **kw):
                events.append(('record', c.takes)); starts.append(c.player())
                return super().live_run(*a, **kw)
            def cost_ring(c):
                rings.append(c.takes); return super().cost_ring()
        m = SW.load_matrix(self.MF); con = Console(self.d); runner = SW.Runner(m, self.d, con)
        runner.do_goto('beach', {})
        p = {'cfg': 'ref_full', 'rep': 0, '_key': 'beach|live|r0|00|ref_full'}
        # A failed settle must not record; retry still uses the very same core.
        with self.assertRaisesRegex(SC.Fail, 'load not settled'): runner.do_take('beach', p)
        self.assertEqual(con.takes, 0)
        with patch.object(SW.time, 'sleep'):
            first = runner.do_take('beach', p)
            second = runner.do_take('beach', dict(p, _key='beach|live|r1|00|ref_full'))
            runner.byid['ref_off']['knobs']['poke.gown_chk'] = '01000000'
            checked = runner.do_take('beach', dict(p, cfg='ref_off', _key='beach|live|r1|01|ref_off'))
        self.assertEqual(len([e for e in events if e[0] == 'save']), 1)
        self.assertEqual(len({e[1] for e in events if e[0] == 'load'}), 1)
        self.assertEqual(len([e for e in events if e[0] == 'load']), 4)
        self.assertTrue(any(e[0] == 'relaunch' for e in events))
        self.assertEqual(starts, [starts[0]] * 3)
        order = [e[0] for e in events if e[0] in ('load', 'settle', 'record')]
        self.assertEqual(order, ['load', 'settle'] + ['load', 'settle', 'record'] * 3)
        for name in ('burst.json', 'h00.raw', 'h10.raw'):
            with open(os.path.join(first['dir'], name), 'rb') as a, open(os.path.join(second['dir'], name), 'rb') as b:
                self.assertEqual(a.read(), b.read())
        self.assertEqual(rings, [1, 2])
        take = SW.jload(os.path.join(checked['dir'], 'take.json'))
        self.assertIn('CHECK on', take['cost_skip_reason']); self.assertNotIn('cpu_us', take); self.assertNotIn('gpu_us', take)
        self.assertEqual(take['load_settle']['required_frames'], 60)
        # A new scene epoch gets its own snapshot, without changing the paused stages.
        runner.do_goto('beach', {})
        runner.do_take('beach', dict(p, _key='beach|live|r2|00|ref_full'))
        self.assertEqual(len({e[1] for e in events if e[0] == 'save'}), 2)

    def test_hw_live_load_pauses_before_core_copy(self):
        import sweep_console as SC
        from unittest.mock import Mock, patch
        con = object.__new__(SC.HwConsole)
        hw = Mock(); con.hw = hw; con._call = lambda fn, *a, **kw: fn(*a, **kw)
        hw._scenes.return_value = {'private_core': {'map': 'b30', 'difficulty': 1, 'pos': [1, 2, 3]}}
        hw.DIFFS = ['easy', 'normal', 'heroic', 'legendary']
        hw.state.return_value = {'screen': 'title', 'map': 'ui'}
        hw.scene_load.return_value = {'verified': True}; hw.player.return_value = {'pos': [1, 2, 3]}
        import hw as real_hw
        hw.scene_prepare.side_effect = real_hw.scene_prepare
        with patch.object(SC.time, 'sleep'), patch.multiple(real_hw, _scenes=hw._scenes, state=hw.state,
                to_game=hw.to_game, pause=hw.pause, scene_load=hw.scene_load):
            info, loads = con.load_scene('private_core', {'map': 'b30'})
        self.assertEqual(loads, 2); self.assertEqual(info['map'], 'b30')
        calls = [c[0] for c in hw.mock_calls]
        self.assertLess(calls.index('to_game'), calls.index('pause'))
        self.assertLess(calls.index('pause'), calls.index('scene_load'))
        hw.scene_load.assert_called_once_with('private_core', expect=[1, 2, 3], tol=0.05, deathless=True)

    def test_hw_live_settle_needs_fresh_map_and_frames(self):
        import sweep_console as SC
        from unittest.mock import Mock, patch
        con = object.__new__(SC.HwConsole); con.hw = Mock()
        con._call = lambda fn, *a, **kw: fn(*a, **kw)
        def pong(presents, map_='b30', age=0):
            return {'pong': {'map': map_, 'presents': presents}, 'pong_age_s': age}
        with patch.object(SC.time, 'sleep') as sleep:
            # A wrong-map baseline must not contribute any of the 60 settle frames.
            con.hw.status.side_effect = [pong(100, 'ui'), pong(500), pong(540), pong(560)]
            self.assertEqual(con.wait_scene_loaded('b30')['frames'], 60)
            self.assertEqual(sleep.call_count, 3)
            for replies in ([pong(100), pong(159), pong(159), pong(159)],
                            [pong(100)] + [pong(200, age=10)] * 3,
                            [pong(100)] + [pong(200, 'ui')] * 3):
                con.hw.status.side_effect = replies
                with self.assertRaisesRegex(SC.Fail, 'did not settle'): con.wait_scene_loaded('b30')
            # A counter reset/relaunch also needs a new baseline.
            con.hw.status.side_effect = [pong(500), pong(10), pong(50), pong(70)]
            self.assertEqual(con.wait_scene_loaded('b30')['frames'], 60)

    def test_live_noise_invalid_uses_existing_revalidate(self):
        import seam_sweep as SW
        from unittest.mock import patch
        def take(cfg, pop, epoch=1):
            return {'take': {'cfg': cfg, 'epoch': epoch},
                    'series': [{'tick': i, 'pop': pop, 'ghost': 0} for i in range(10)]}
        m = SW.load_matrix(self.MF); cfgs, items = SW.plan(m)
        SW.jsave(os.path.join(self.d, 'matrix.json'), m)
        self.put({'done': {k: {'ok': True, 'epoch': 1} for k, *_ in items}})
        takes = {'a': take('ref_full', 0), 'b': take('ref_full', 0), 'c': take('ref_full', 80), 'can': take('canary_drop', 66)}
        live = SW.live_summary(takes, cfgs)
        self.assertFalse(live['check']['valid'])
        self.assertGreater(live['check']['detail']['noise_to_canary'], 1)
        scores = {'scenes': {'beach': {'live': live}}, 'configs': cfgs}
        with patch.object(SW, 'score_dir', return_value=scores): rc, txt = self.sw('revalidate', self.d)
        self.assertEqual(rc, 6); self.assertIn('beach live: INVALID', txt)
        self.assertIn('noise floor', txt); self.assertIn('--redo', txt)
        why = SW.jload(os.path.join(self.d, 'results', 'revalidate.json'))['beach']['live']
        self.assertTrue(why['rerun']); self.assertEqual(why['redo'], 'beach|live|*')
        for r in takes.values():
            if r['take']['cfg'] == 'ref_full':
                for f in r['series']: f['pop'] = 0
        self.assertTrue(SW.live_summary(takes, cfgs)['check']['valid'])
        # Three unrelated singleton epochs are not a measured zero noise floor.
        for ep, nm in enumerate(('a', 'b', 'c'), 1): takes[nm]['take']['epoch'] = ep
        self.assertFalse(SW.live_summary(takes, cfgs)['check']['ref_repeats'])

    def test_live_cost_summary_excludes_check_on_and_unknown(self):
        import seam_sweep as SW
        def take(before, after, cpu):
            return {'take': {'cfg': 'ref_full', 'epoch': 1, 'cpu_us': [cpu], 'gpu_us': [cpu],
                             'counters_before': before, 'counters_after': after},
                    'series': [{'tick': i, 'pop': 0, 'ghost': 0} for i in range(10)]}
        off = {'gown_chk': 0}; on = {'gown_chk': 1}
        takes = {'off': take(off, off, 10), 'on': take(on, on, 9000), 'enabled': take(off, on, 9000),
                 'disabled': take(on, off, 9000), 'legacy': take({}, {}, 9000)}
        r = SW.live_summary(takes, [])
        cost = r['entries']['ref_full']
        self.assertEqual((cost['cost_takes'], cost['cost_skipped']), (1, 4))
        self.assertEqual(cost['cost']['cpu_us']['mean'], 10)
        self.assertEqual(cost['cost']['gpu_us']['max'], 10)
        self.assertEqual(set(r['cost_skipped']), {'on', 'enabled', 'disabled', 'legacy'})
        self.assertIn('CHECK state unknown', r['cost_skipped']['legacy'])
        del takes['off']
        self.assertIsNone(SW.live_summary(takes, [])['entries']['ref_full']['cost'])

    def test_hwconsole_burst_fetch_clears_stale_frames(self):
        import sweep_console as SC, shutil
        con = object.__new__(SC.HwConsole); calls = []
        class HW:
            GET_KBS = 100.0; MOUNT_S_PER_MB = 0.0
            @staticmethod
            def get(name, local, overwrite=False):
                os.makedirs(os.path.dirname(os.path.join(root, *local.split('/'))), exist_ok=True)
                json.dump({'w': 4, 'h': 2, 'frames': [{'hook': 'h00.raw'}]}, open(os.path.join(root, *local.split('/')), 'w')); return {}
            @staticmethod
            def agent(cmd, wait, io_s=0, name=None, local=None):
                open(os.path.join(root, *local.split('/')), 'wb').write(b'\x07' * 32); return {'bytes': 32}
            @staticmethod
            def burst_rm(n): calls.append(n)
        import tempfile
        root = tempfile.mkdtemp(prefix='hwc088_'); self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        con.hw = HW; con.abs_path = lambda rel: os.path.join(root, *rel.split('/')); con._call = lambda fn, *a, **k: fn(*a, **k)
        os.makedirs(os.path.join(root, 'sw', 'take')); open(os.path.join(root, 'sw', 'take', 'h00.raw'), 'wb').write(b'\x01' * 32)   # an earlier attempt's frame, right size
        open(os.path.join(root, 'sw', 'take', 'h09.raw'), 'wb').write(b'\x01' * 32)
        con._burst_fetch_rm({'dir': 3}, 'sw/take')
        self.assertEqual(open(os.path.join(root, 'sw', 'take', 'h00.raw'), 'rb').read(), b'\x07' * 32)
        self.assertFalse(os.path.exists(os.path.join(root, 'sw', 'take', 'h09.raw')))


class Seam068Colour(unittest.TestCase):
    def test_gps_iso_luminant(s):
        """task 068 round 9: CHEAP's combiner (CTR_GPS) reads an iso-luminant colour step as contrast (luma range 0), and a flat area as 0"""
        import numpy as np, sys as _s
        _s.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
        import seam_gen
        w = rc.encode(seam_gen.CTR_GPS)
        a = np.array([[0.30, 0.20, 0.40, 1.0]], np.float32)
        L = np.array([77, 150, 28]) / 255.0
        d = np.array([0.08, -0.08 * 77 / 150, 0.0, 0.0], np.float32)          # (R up, G down: luma unchanged)
        b = a + d
        s.assertAlmostEqual(float(a[0, :3] @ L), float(b[0, :3] @ L), places=5)
        rgb, al = rc.evaluate(w, [a, b, a, b], quant=True)                       # (TL = a, TR = b: the top / bottom pairs differ)
        v = max(rgb.max(), al.max()) * 255
        c = (v * 255 / 48.0) ** 0.5
        s.assertGreater(c, 5.0)
        rgb, al = rc.evaluate(w, [a, a, a, a], quant=True)
        s.assertEqual(float(max(rgb.max(), al.max())), 0.0)



class SweepValidity099(unittest.TestCase):
    """task 099: why calib3_b85 (HW, 11-14) was INVALID, reproduced from its own facts (tests/fixtures/calib3_b85p_facts.json) and in sim:
    the bursts held no SEAM (console: seam_post skipped under a burst), the sticks sat in Halo's dead zone (the camera never moved), the
    trigger landed ~90-145 ticks late (verified resume), the appearance metric's floor is the scene's own crawl. Plus the fixes."""
    FX = os.path.join(ROOT, 'tests', 'fixtures', 'calib3_b85p_facts.json')
    MF = os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'seam_sweep_calib.json')

    def setUp(self):
        import tempfile
        self.d = tempfile.mkdtemp(prefix='sweep099_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.d, ignore_errors=True))

    def sw(self, *a):
        import seam_sweep as SW, io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc_ = SW.main(list(a))
        return rc_, buf.getvalue()

    def hw_takes(self):
        """the calib3 live takes as score_takes would hand them over (take_facts runs on a written burst.json)"""
        import seam_sweep as SW
        fx = json.load(open(self.FX)); out = {}
        for nm, t in fx['takes'].items():
            d = os.path.join(self.d, 'live', nm); os.makedirs(d)
            json.dump({'frames': t['burst']}, open(os.path.join(d, 'burst.json'), 'w'))
            r = {'series': t['series'], 'take': t['take']}; r.update(SW.take_facts(d, t['take'])); out[nm] = r
        return fx, out

    def test_hw_calib3_live_names_its_root_causes(self):
        import seam_sweep as SW
        fx, takes = self.hw_takes()
        live = SW.live_summary(takes, [], fx['matrix_path'])
        chk = live['check']; why = ' '.join(chk['why'])
        self.assertFalse(chk['valid'])
        self.assertFalse(chk['seam_in_burst'])                     # sk_busy +22 per 20-frame burst: SEAM skipped every burst frame
        self.assertGreaterEqual(chk['detail']['seam_skipped_frac_median'], 1.0)
        self.assertFalse(chk['camera_moved'])                      # rx 9000 = the dead zone: yaw 5.08451 in every frame of every take
        self.assertEqual(chk['detail']['view_span_rad_max'], 0.0)
        self.assertIn('pre-099', why); self.assertIn('dead zone', why)
        # the trigger (path tick 60) landed 87-145 ticks late: every burst starts past tick 140 of a [20, 170) window
        starts = [r['burst_ticks'][0] for r in takes.values()]
        self.assertTrue(all(140 <= t0 <= 210 for t0 in starts), starts)
        self.assertGreaterEqual(len(chk['detail']['dropped_out_of_window']), 7)
        # the old trigger estimate was taken after the burst's own ~4 s wait (345-393): not the trigger tick
        self.assertTrue(all(r['take']['info']['trigger_est'] > 300 for r in takes.values()))
        # a corrected capture (SEAM in the bursts, the view turning) clears both self-checks
        for r in takes.values(): r['seam_skipped'] = 0; r['view_span'] = 0.01
        chk2 = SW.live_summary(takes, [], fx['matrix_path'])['check']
        self.assertTrue(chk2['seam_in_burst']); self.assertTrue(chk2['camera_moved'])

    def test_hw_calib3_crawl_camera_never_moved(self):
        import seam_sweep as SW
        fx = json.load(open(self.FX))
        cm = SW.camera_motion({'pairs': fx['crawl']['pairs']}, fx['crawl']['steps'])
        self.assertFalse(cm['ok']); self.assertEqual(cm['pair_shift_px'], [0.0, 0.0]); self.assertEqual(set(cm['step_dyawpitch_rad']), {0.0})
        self.assertTrue(SW.camera_motion({'pairs': [{'shift_px': [0.43, -0.21]}]}, [])['ok'])
        # crawl.py never computes a pipeline check (only score_static does): the old message printed 'pipeline_check None' for every crawl
        res = {'canary_check': {'ideal_first': False, 'enough_pairs': True, 'enough_edge': True, 'valid': False}}
        SW.gate(res, {'ref_full_vs_ref_off_px': 0, 'frames': 3, 'ok': False}, cm)
        self.assertEqual((res['canary_check']['seam_visible'], res['canary_check']['camera_moved'], res['canary_check']['valid']), (False, False, False))

    def test_seam_visible_gate(self):
        import seam_sweep as SW
        a = synth.frame(1.3, 0.4, 320, 180)[0]; b = a.copy()
        self.assertFalse(SW.seam_visible({'ref_full': a, 'ref_off': b})['ok'])     # calib3: ref_full == ref_off, 0 px
        b2 = a.copy(); b2[60:62, 20:200] = 0.0
        sv = SW.seam_visible({'ref_full': b2, 'ref_off': a}); self.assertTrue(sv['ok']); self.assertGreaterEqual(sv['ref_full_vs_ref_off_px'], 300)
        self.assertIsNone(SW.seam_visible({'ref_full': a}))
        res = {'canary_check': {'ideal_first': True, 'valid': True}}; SW.gate(res, SW.seam_visible({'ref_full': a, 'ref_off': b}))
        self.assertFalse(res['canary_check']['valid'])

    def test_dead_zone_sticks_refused_and_shipped_paths_clear_it(self):
        import seam_sweep as SW, sweep_console as SC
        S = json.load(open(os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'seam_sweep_scenes.json')))
        for nm, pth in S['paths'].items(): self.assertEqual(SC.dead_sticks(pth['segments']), [], nm)
        lk = S['defaults']['crawl']['look']; self.assertEqual(SC.dead_sticks([{'rx': lk[0], 'ry': lk[1]}]), [])
        old = json.loads(json.dumps(S)); old['defaults']['crawl']['look'] = [4000, -1600, 2]
        old['paths']['turn_strafe']['segments'][1]['rx'] = 9000; old['paths']['turn_strafe']['segments'][2]['rx'] = -9000
        sf = os.path.join(self.d, 'scenes_old.json'); json.dump(old, open(sf, 'w'))
        m = json.load(open(self.MF)); m['scenes_file'] = sf; mf = os.path.join(self.d, 'm.json'); json.dump(m, open(mf, 'w'))
        with self.assertRaises(SystemExit) as e: SW.load_matrix(mf)
        msg = str(e.exception)
        for want in ('dead zone', 'crawl.look rx 4000', 'crawl.look ry -1600', 'rx 9000', 'rx -9000'): self.assertIn(want, msg)
        SW.load_matrix(os.path.join(ROOT, 'tools', 'aa_eval', 'examples', 'seam_sweep_calib4_099.json'))
        self.assertEqual(SC.FakeConsole.stick(9000), 0.0); self.assertEqual(SC.FakeConsole.stick(-4000), 0.0)
        self.assertAlmostEqual(SC.FakeConsole.stick(10200), 1200 / 1100.0)

    def runner(self, con=None, **meas):
        import seam_sweep as SW, sweep_console as SC
        m = SW.load_matrix(self.MF); m['measure'].update(meas)
        con = con or SC.FakeConsole(self.d)
        return SW.Runner(m, self.d, con), m, con

    def test_crawl_step_that_does_not_move_fails(self):
        import seam_sweep as SW, sweep_console as SC
        r, m, con = self.runner()
        r.do_goto('beach', {})
        m['_scenes']['defaults']['crawl']['look'] = [4000, -1600, 2]         # (load_matrix refuses it; a hand-edited run would still hit this)
        with self.assertRaisesRegex(SC.Fail, 'did not move the camera'): r.do_crawl_move('beach', {'step': 1})
        m['_scenes']['defaults']['crawl']['look'] = [9300, -9300, 1]
        y = r.do_crawl_move('beach', {'step': 1})
        self.assertNotEqual(y['yaw'], r.st['scene_info']['beach']['player']['yaw'])

    def test_burst_without_seam_makes_static_invalid(self):
        """the calib3 console (seam_post skipped under a burst) in sim: static's ref_full / ref_off stills identical -> INVALID; fixed -> visible"""
        import seam_sweep as SW, sweep_console as SC
        from unittest.mock import patch
        for skips in (True, False):
            sub = os.path.join(self.d, 'skips%d' % skips); os.makedirs(sub)
            con = SC.FakeConsole(sub); con.burst_skips_seam = skips
            m = SW.load_matrix(self.MF); r = SW.Runner(m, sub, con)
            with patch.object(SW.time, 'sleep'):
                r.do_goto('beach', {}); r.do_static_refs('beach', {})
                for cid in ('ref_full', 'ref_off', 'canary_drop'): r.do_static('beach', {'cfg': cid})
            res = SW.score_static(os.path.join(sub, 'beach', 'e1', 'static'), ['ref_full', 'ref_off', 'canary_drop'], fake=True)
            self.assertEqual(res['seam_visible']['ok'], not skips)
            if skips:
                self.assertFalse(res['canary_check']['valid']); self.assertEqual(res['seam_visible']['ref_full_vs_ref_off_px'], 0)
                self.assertGreater(con.counters()['st']['sk_busy'], 0)

    def test_trigger_lead_learned_from_the_late_burst(self):
        """HW calib3: the burst came ~90+ ticks after the send. The first take of a run learns the latency, the next ones send early."""
        import seam_sweep as SW, sweep_console as SC
        from unittest.mock import patch
        con = SC.FakeConsole(self.d); con.trigger_latency = 40
        r, m, _ = self.runner(con)
        win = SW.scene_cfg(m, 'beach')['path_def']['window']
        with patch.object(SW.time, 'sleep'):
            r.do_goto('beach', {})
            got = [r.do_take('beach', {'cfg': 'ref_full', 'rep': i, '_key': 'beach|live|r%d|00|ref_full' % i}) for i in range(3)]
        b0 = [g['burst_ticks'][0] for g in got]
        self.assertGreaterEqual(b0[0], 100); self.assertEqual(got[0]["lead"], 0.0)
        self.assertGreaterEqual(got[1]["lead"], 39)
        for t0, t1 in [g['burst_ticks'] for g in got[1:]]:
            self.assertTrue(win[0] <= t0 and t1 < win[1], (t0, t1, win))
            self.assertLessEqual(abs(t0 - 60), 3)

    def test_hw_live_run_fast_resume_and_real_burst_ticks(self):
        import sweep_console as SC
        from unittest.mock import Mock, patch
        con = object.__new__(SC.HwConsole); hw = Mock(); con.hw = hw
        con._call = lambda fn, *a, **kw: fn(*a, **kw)
        hw._speed_addr.return_value = 0x2F8CB0
        hw.agent.return_value = {'play_on': 1}
        ticks = iter([1000, 1012, 1345]); con.tick = lambda: next(ticks)
        con._trigger = Mock(return_value={'dir': 7})
        def fetch(st, rel):
            d = os.path.join(self.d, 'b'); os.makedirs(d, exist_ok=True)
            json.dump({'frames': [{'tick': 1000 + 60 + i} for i in range(20)]}, open(os.path.join(d, 'burst.json'), 'w')); return d
        con._burst_fetch_rm = fetch
        sleeps = []
        with patch.object(SC.time, 'sleep', side_effect=lambda s: sleeps.append(s)):
            d, info = con.live_run('x', 'p.inp', 340, 60, 20, '448x256', lead=30.0)
        hw.resume.assert_not_called()                                     # (hw.resume verifies for up to 6 s: the late bursts)
        hw.poke.assert_called_once_with(0x2F8CB0, struct.pack('<f', 1.0).hex(), verify=False)
        self.assertAlmostEqual(sleeps[0], (60 - 30 - 12) / 30.0, places=3)
        self.assertEqual((info['el_resume'], info['burst_tick0'], info['burst_tick1'], info['lead']), (12, 60, 79, 30.0))
        self.assertIn('sent_at', info); self.assertNotIn('trigger_est', info)
        # ticks not advancing after the write: fail, paused, burst cancelled
        hw.reset_mock(); ticks = iter([1000, 1000, 1000]); con.tick = lambda: next(ticks)
        with patch.object(SC.time, 'sleep'):
            with self.assertRaisesRegex(SC.Fail, 'did not advance'): con.live_run('x', 'p.inp', 340, 60, 20, '448x256')
        hw.pause.assert_called(); hw.burst_cancel.assert_called()

    def test_strict_pairing_excludes_takes_without_same_tick_reference(self):
        import seam_sweep as SW, temporal as T
        def take(cfg, t0, pop, n=20):
            return {'take': {'cfg': cfg, 'epoch': 1}, 'series': [{'tick': t0 + i, 'pop': pop + (i % 3), 'ghost': 0.0} for i in range(n)],
                    'burst_ticks': [t0, t0 + n - 1]}
        takes = {'a': take('ref_full', 60, 10), 'b': take('ref_full', 61, 10), 'c': take('ref_full', 60, 11), 'can': take('canary_drop', 62, 80),
                 'late': take('cb34c5f3d', 150, 500)}
        self.assertEqual(T.paired_excess([takes['late']], [takes['a']], 'pop', strict=True), (None, False))
        self.assertIsNotNone(T.paired_excess([takes['late']], [takes['a']], 'pop')[0])          # (the old fallback to the all-frames mean)
        live = SW.live_summary(takes, [])
        self.assertIn('late', live['unpaired']); self.assertNotIn('cb34c5f3d', live['entries'])
        self.assertTrue(live['check']['canary_detected'], live['check']['detail'])
        self.assertTrue(live['check']['valid'])

    def test_mask_metric_counts_line_drops_and_flashes_not_the_scene(self):
        import temporal as T
        K = 12; fr = []
        for k in range(K):
            f = synth.frame(sx=0.6 * k, sy=0.0, w=320, h=180, tex_f=0.3)[0].copy()
            f[90:92, int(40 + 0.6 * k):int(200 + 0.6 * k)] = (1.0, 0.0, 1.0)        # a SEAM line moving with the scene
            fr.append(f)
        meta = [{'tick': 100 + k, 'yaw': 0.0, 'pitch': 0.0} for k in range(K)]
        steady = T.mask_metrics(fr, meta)
        self.assertEqual((steady['pop_lum'], steady['ghost_lum']), (0.0, 0.0))
        drop = list(fr); drop[6] = synth.frame(sx=0.6 * 6, sy=0.0, w=320, h=180, tex_f=0.3)[0]
        flash = list(fr); flash[4] = fr[4].copy(); flash[4][130:132, 60:180] = (1.0, 0.0, 1.0)
        d = {f['i']: f for f in T.mask_metrics(drop, meta)['series']}; g = {f['i']: f for f in T.mask_metrics(flash, meta)['series']}
        self.assertGreater(d[6]['pop'], 1000); self.assertEqual(d[6]['ghost'], 0.0)
        self.assertGreater(g[4]['ghost'], 1000); self.assertEqual(g[4]['pop'], 0.0)
        self.assertEqual(sum(f['pop'] + f['ghost'] for i, f in d.items() if abs(i - 6) > 2), 0.0)

    def test_fake_live_mask_run_is_valid_and_ranks_by_the_line_set(self):
        """the redesigned live stage end to end (fake console): debug-mask takes next to the normal takes; live = the line-set metric
        (canary far above the ref_full floor), costs from the normal takes, the appearance metric kept as a diagnostic"""
        import seam_sweep as SW
        m = json.load(open(self.MF)); m['name'] = 'mask099'
        m['measure'] = {'static': False, 'crawl': False, 'live': True, 'repeats': 3, 'anchor_every': 3, 'live_mask': True}
        mf = os.path.join(self.d, 'm.json'); json.dump(m, open(mf, 'w'))
        out = os.path.join(self.d, 'out')
        cfgs, items = SW.plan(SW.load_matrix(mf))
        self.assertEqual(sum(1 for k, *_ in items if k.endswith('|mask')), sum(1 for k, kind, *_ in items if kind == 'take' and not k.endswith('|mask')))
        rc_, txt = self.sw('run', mf, '--fake', '--out', out)
        self.assertEqual(rc_, 0, txt[-2000:])
        rc_, txt = self.sw('revalidate', out)
        self.assertIn('beach live: VALID', txt)
        lv = SW.jload(os.path.join(out, 'results', 'scores.json'))['scenes']['beach']['live']
        self.assertEqual(lv['metric'], 'line_mask')
        d = lv['check']['detail']
        self.assertGreater(d['canary_units'], 3 * d['noise_floor_units'], d)
        self.assertTrue(lv['check']['mask_seen'])
        self.assertIsNotNone(lv['entries']['ref_full']['cost'])
        self.assertTrue(all('debug-mask' in v for k, v in lv['cost_skipped'].items() if k.endswith('_mask')))
        self.assertIsNotNone(lv['appearance'])
        self.assertEqual(lv['entries']['ref_off']['temporal'], 0.0)


class SweepLean108(unittest.TestCase):
    """No hardware: protocol-faithful memory fake plus image-producing sweep fake."""
    def setUp(self):
        import tempfile
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        self.d = tempfile.mkdtemp(prefix='sweep108_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.d, ignore_errors=True))

    def console(self):
        import hw, sweep_console as SC
        from unittest.mock import patch
        addresses = {'seam_st': 0x10000, 'seam_bst': 0x20000}
        mem = {}; calls = []
        def resolve(sym):
            if isinstance(sym, int): return sym, None
            if sym not in addresses: addresses[sym] = 0x30000 + len(addresses) * 4096
            return addresses[sym], sym
        def write(a, data):
            for i, v in enumerate(data): mem[a + i] = v
        def read(a, n): return bytes(mem.get(a + i, 0) for i in range(n))
        def agent(cmd, *args, **kw):
            calls.append(cmd)
            if cmd == 'poke':
                a = int(kw['addr'], 0); d = bytes.fromhex(kw['hex']); write(a, d)
                return {'readback': d.hex()}
            if cmd == 'peek': return {'hex': read(int(kw['addr'], 0), kw['len']).hex()}
            if cmd == 'peek_many':
                return {'reads': [{'addr': q['addr'], 'hex': read(int(q['addr'], 0), q['len']).hex()} for q in kw['reads']]}
            raise AssertionError(cmd)
        for name, value in [('_resolve', resolve), ('need', lambda *a: None), ('log', lambda *a, **k: None), ('agent', agent)]:
            p = patch.object(hw, name, value); p.start(); self.addCleanup(p.stop)
        con = object.__new__(SC.HwConsole); con.hw = hw; con._addr = {}; con.floats = hw.SM_FLOATS
        con.meter = SC.Meter(); con._pending = {}; con._runs0 = None
        con._call = lambda fn, *a, **kw: fn(*a, **kw)
        row = addresses['seam_st'] + 4 * list(hw.SM_ST).index('row')
        write(row, struct.pack('<I', 1)); write(addresses['seam_st'], struct.pack('<I', 10))
        def advance(_): write(addresses['seam_st'], struct.pack('<I', 11))
        return con, calls, write, read, advance

    def test_protocol_batches_reads_and_reduces_item_commands_and_gaps(self):
        import hw, sweep_console as SC
        from unittest.mock import patch
        con, calls, write, read, advance = self.console()
        knobs = {'seam.src': 15, 'seam.drop': 0, 'seam.lodl': 0.0, 'seam.ctr': 1, 'seam.sbud': 1000000, 'poke.gown_chk': '00000000'}
        # Before: poke reads each old word; settle reads two separated words twice.
        for k, v in knobs.items():
            sym, hx = SC.encode_knob(k, v, hw.SM_FLOATS); hw.poke(sym, hx)
        for _ in range(2): hw._peek_many([(0x10000, 4), (0x20000, 4)])
        old_commands = len(calls) + 28       # unchanged burst/file commands (2-frame still)
        calls.clear()
        self.assertEqual(con.set_knobs(knobs), [])
        with patch.object(SC.time, 'sleep', side_effect=advance) as sleep:
            settled = con.settle()
        self.assertEqual(calls.count('peek_many'), 2)     # all old values + baseline; all verify/settle words
        self.assertEqual(calls.count('peek'), 0)
        self.assertEqual(calls.count('poke'), len(knobs))
        self.assertEqual(settled['reads'], 1); sleep.assert_called_once_with(3.0)
        new_commands = len(calls) + 28
        self.assertEqual((old_commands, new_commands), (44, 36))
        old_gaps, new_gaps = old_commands * 0.5 + 2.0, new_commands * SC.CMD_GAP + 0.2
        # Fake mailbox latency 0.25s, identical capture/transfer + one settle (23.26s).
        old_s = 23.26 + 0.25 * old_commands + old_gaps
        new_s = 23.26 + 0.25 * new_commands + new_gaps
        self.assertAlmostEqual(old_gaps - new_gaps, 23.8)
        self.assertLess(new_s, old_s * 0.6)
        print('108 fake still: commands %d -> %d; gaps %.1f -> %.1f s; model %.2f -> %.2f s' %
              (old_commands, new_commands, old_gaps, new_gaps, old_s, new_s))

    def test_batch_verify_fails_closed_and_off_does_not_need_runs(self):
        import hw, sweep_console as SC
        from unittest.mock import patch
        con, calls, write, read, advance = self.console()
        con.set_knobs({'seam.src': 15})
        write(con.addr('seam_src'), bytes(4))
        with patch.object(SC.time, 'sleep', side_effect=advance):
            with self.assertRaisesRegex(SC.Fail, 'readback'): con.settle()
        con.set_knobs({'seam.src': 0})
        with patch.object(SC.time, 'sleep'): self.assertEqual(con.settle(lines=False)['reads'], 1)
        con.set_knobs({'seam.src': 15})
        with patch.object(SC.time, 'sleep'):
            with self.assertRaisesRegex(SC.Fail, 'did not settle'): con.settle(tries=1)
        # Validate the whole batch before any mutation.
        calls.clear()
        with self.assertRaisesRegex(hw.HwError, 'guarded'):
            hw.poke_many([('seam_src', '01000000'), (hw.GUARD[0], '01')])
        self.assertEqual(calls, [])

    def test_pc_agent_uses_sequential_existing_messages_and_rejects_short_reads(self):
        try: import xbox_agent as agent
        except ImportError: self.skipTest('the external console agent is in the local-only ops repo')
        import hw
        from unittest.mock import Mock, patch
        net = Mock(); events = []
        net.send.side_effect = lambda data: events.append(('send', data))
        def wait(kind, pred, timeout):
            a, n = struct.unpack('<II', events[-1][1][1:]); self.assertEqual(kind, 'peek')
            self.assertTrue(pred((a, bytes(n)))); events.append(('wait', a)); return a, bytes(n)
        net.wait.side_effect = wait
        with patch.object(agent, 'NET', net):
            r = agent.c_peek_many({'reads': [{'addr': '0x10000', 'len': 4}, {'addr': '0x20000', 'len': 8}]})
            self.assertEqual([e[0] for e in events], ['send', 'wait', 'send', 'wait'])
            self.assertEqual([len(bytes.fromhex(q['hex'])) for q in r['reads']], [4, 8])
            self.assertTrue(all(e[1][:1] == b'M' for e in events if e[0] == 'send'))
            net.wait.return_value = (0x10000, b''); net.wait.side_effect = None
            with self.assertRaisesRegex(RuntimeError, 'short peek'): agent.c_peek_many({'reads': [{'addr': '0x10000', 'len': 4}]})
            with self.assertRaises(ValueError): agent.c_peek_many({'reads': [{'addr': '0x10000', 'len': 1025}]})
        with patch.object(hw, 'agent', return_value={'reads': [{'addr': '0x10000', 'hex': ''}]}):
            with self.assertRaisesRegex(hw.HwError, 'short reply'): hw._peek_many([(0x10000, 4)], batch=True)

    def test_reference_cache_survives_epochs_but_rechecks_pose_and_missing_files(self):
        import seam_sweep as SW, sweep_console as SC
        from unittest.mock import Mock
        m = SW.load_matrix(os.path.join(ROOT, 'tools/aa_eval/examples/seam_sweep_calib4_099.json'))
        con = SC.FakeConsole(self.d); r = SW.Runner(m, self.d, con)
        con.goto_scene('beach', SW.scene_cfg(m, 'beach'))
        captured = []
        def capture():
            captured.append(1); os.makedirs(target, exist_ok=True)
            with open(os.path.join(target, 'ss4.png'), 'wb') as f: f.write(b'reference')
            return {}
        for ep in (1, 2):
            target = r.path('beach', 'e%d' % ep, 'static')
            result = r.cached_reference('beach', 'static_refs', target, capture)
            self.assertEqual(result['cached'], ep == 2)
        self.assertEqual(len(captured), 1)
        con.pose[0] += 0.001
        target = r.path('beach', 'e3', 'static')
        self.assertTrue(r.cached_reference('beach', 'static_refs', target, capture)['drift'])
        self.assertEqual(len(captured), 2)
        os.remove(r.path('beach', '_references', 'static_refs', 'ss4.png'))
        r.cached_reference('beach', 'static_refs', target, capture)
        self.assertEqual(len(captured), 3)
        con.ticks += 1
        r.cached_reference('beach', 'static_refs', target, capture)
        self.assertEqual(len(captured), 4)
        con.paused = False
        with self.assertRaisesRegex(SC.Fail, 'not paused'): r.cached_reference('beach', 'static_refs', target, capture)

    def test_paused_references_captured_once_per_position_across_epochs(self):
        import seam_sweep as SW, sweep_console as SC
        class Console(SC.FakeConsole):
            def __init__(c, root): super().__init__(root); c.shots = []; c.stills = []
            def shot(c, scene, tag): c.shots.append(tag); return super().shot(scene, tag)
            def still(c, rel, *a): c.stills.append(rel); return super().still(rel, *a)
        m = SW.load_matrix(os.path.join(ROOT, 'tools/aa_eval/examples/seam_sweep_calib4_099.json'))
        con = Console(self.d); r = SW.Runner(m, self.d, con)
        for ep in (1, 2):
            r.do_goto('beach', {})
            self.assertEqual(r.do_static_refs('beach', {})['cached'], ep == 2)
            for cid in ('ref_full', 'ref_off'):
                self.assertEqual(r.do_static('beach', {'cfg': cid})['cached'], ep == 2)
            r.do_crawl_move('beach', {'step': 1})
            self.assertEqual(r.do_crawl_refs('beach', {'step': 1})['cached'], ep == 2)
            for cid in ('ref_full', 'ref_off'):
                self.assertEqual(r.do_crawl('beach', {'cfg': cid, 'step': 1})['cached'], ep == 2)
        self.assertEqual(con.shots, ['ss4', 'noaa_shot', 'crawl01_ss4'])
        self.assertEqual(len(con.stills), 6)
        con.pose[0] += 0.01
        self.assertFalse(r.do_crawl_refs('beach', {'step': 1})['cached'])
        self.assertEqual(con.shots.count('crawl01_ss4'), 2)

    def test_unsupported_reference_is_not_cached(self):
        import seam_sweep as SW, sweep_console as SC
        m = SW.load_matrix(os.path.join(ROOT, 'tools/aa_eval/examples/seam_sweep_calib4_099.json'))
        m['base']['seam.nosuch'] = 1
        r = SW.Runner(m, self.d, SC.FakeConsole(self.d)); r.do_goto('beach', {})
        self.assertEqual(r.do_static('beach', {'cfg': 'ref_full'}), {'unsupported': ['seam_nosuch']})
        self.assertFalse(os.path.exists(r.path('beach', '_references', 'static_ref_full.json')))

    def test_lean_keeps_validity_and_reports_timings(self):
        import seam_sweep as SW, sweep_console as SC, contextlib, io
        m = SW.load_matrix(os.path.join(ROOT, 'tools/aa_eval/examples/seam_sweep_lean.json'))
        cfgs, items = SW.plan(m)
        self.assertTrue(all(p.get('mask') for _, k, _, p in items if k == 'take'))
        self.assertFalse(any(k.startswith('crawl') for _, k, _, _ in items))
        self.assertGreaterEqual(sum(1 for _, k, _, p in items if k == 'take' and p['cfg'] == 'ref_full'), 2)
        self.assertEqual(m['limits']['cmd_gap_s'], 0)
        SW.jsave(os.path.join(self.d, 'matrix.json'), m)
        SW.jsave(os.path.join(self.d, 'configs.json'), cfgs)
        r = SW.Runner(m, self.d, SC.FakeConsole(self.d)); r.st['fake'] = True
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(r.run()[0], 0)
            scores = SW.score_dir(self.d)
        dg = SW.diagnose(self.d, scores)
        self.assertTrue(all(d['valid'] for stages in dg.values() for d in stages.values()), dg)
        self.assertEqual(scores['scenes']['beach']['live']['metric'], 'line_mask')
        self.assertIsNone(scores['scenes']['beach']['live']['appearance'])
        self.assertIn('TIME PER ITEM', output.getvalue())
        for group in r.st['time_breakdown'].values():
            timing = group['per_item_s']
            self.assertAlmostEqual(sum(v for k, v in timing.items() if k != 'total'), timing['total'], delta=0.003)
        e = SW.estimate(m)
        self.assertEqual(e['hours'], e['hours_left'])
        self.assertLess(e['hours'], 2.5)


class SweepInplace109(unittest.TestCase):
    def setUp(self):
        import tempfile
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        self.d = tempfile.mkdtemp(prefix='sweep109_')
        self.addCleanup(lambda: __import__('shutil').rmtree(self.d, ignore_errors=True))

    def test_one_core_load_per_take_and_restart_only_at_limit(self):
        import seam_sweep as SW, sweep_console as SC
        from unittest.mock import patch
        for limit in (3, SC.DEFAULT_MAX_LOADS):
            with self.subTest(limit=limit):
                m = SW.load_matrix(os.path.join(ROOT, 'tools/aa_eval/examples/seam_sweep_calib4_099.json'))
                m['limits']['max_loads_per_launch'] = limit
                out = os.path.join(self.d, str(limit)); os.makedirs(out)
                con = SC.FakeConsole(out); runner = SW.Runner(m, out, con)
                runner.do_goto('beach', {}); sc = SW.scene_cfg(m, 'beach')
                con.save_scene('private'); t0 = con.tick(); pose = con.player()
                with patch.object(con, 'relaunch', wraps=con.relaunch) as launch:
                    for i in range(limit - 2):
                        con.ticks += 300; con.pose[0] += 4
                        runner.restore_scene('private', sc, live=True)
                        self.assertEqual(con.tick(), t0); self.assertEqual(con.player(), pose)
                        self.assertEqual(launch.call_count, 0)
                    self.assertEqual(runner.st['loads_since_launch'], limit)
                    runner.restore_scene('private', sc, live=True)
                    self.assertEqual(launch.call_count, 1)
                    self.assertEqual(runner.st['loads_since_launch'], 2)  # map + core after restart
                    self.assertEqual(con.tick(), t0); self.assertEqual(con.player(), pose)
                    runner.restore_scene('private', sc, live=True)
                    self.assertEqual(launch.call_count, 1)
                    self.assertEqual(runner.st['loads_since_launch'], 3)

    def test_hw_same_map_restore_uses_running_game(self):
        import sweep_console as SC
        from unittest.mock import Mock, patch
        con = object.__new__(SC.HwConsole); hw = Mock(); con.hw = hw
        con._call = lambda fn, *a, **kw: fn(*a, **kw)
        hw._scenes.return_value = {'private': {'map': 'b30', 'difficulty': 1, 'pos': [1, 2, 3]}}
        hw.DIFFS = ['easy', 'normal', 'heroic', 'legendary']
        hw.state.return_value = {'screen': 'game', 'map': 'b30'}
        hw.scene_load.return_value = {'verified': True}; hw.player.return_value = {'pos': [1, 2, 3]}
        import hw as real_hw
        hw.scene_prepare.side_effect = real_hw.scene_prepare
        with patch.object(SC.time, 'sleep'), patch.multiple(real_hw, _scenes=hw._scenes, state=hw.state,
                to_game=hw.to_game, pause=hw.pause, scene_load=hw.scene_load):
            for _ in range(4):
                self.assertEqual(con.scene_loads('private', {'map': 'b30'}), 1)
                _, loads = con.load_scene('private', {'map': 'b30'})
                self.assertEqual(loads, 1)
        self.assertEqual(hw.state.call_count, 4)  # preflight reused, no duplicate command
        self.assertEqual(hw.scene_load.call_count, 4)
        hw.to_game.assert_not_called(); hw.agent.assert_not_called()

    def test_live_tick_drift_fails_before_playback(self):
        import seam_sweep as SW, sweep_console as SC
        from unittest.mock import patch
        m = SW.load_matrix(os.path.join(ROOT, 'tools/aa_eval/examples/seam_sweep_calib4_099.json'))
        con = SC.FakeConsole(self.d); runner = SW.Runner(m, self.d, con)
        runner.do_goto('beach', {})
        runner._live_t0 = {('beach', runner.st['epoch']['beach']): con.tick() - 1}
        with patch.object(con, 'live_run') as play:
            with self.assertRaisesRegex(SC.Fail, 'game tick t0 .* differs'):
                runner.do_take('beach', {'cfg': 'ref_full', 'rep': 0, '_key': 'beach|live|r0|00|ref_full'})
            play.assert_not_called()

    def scene_rig(self):
        import hw
        from unittest.mock import patch
        self.hw = hw; self.pose = [290.45, -650.74, 56.51]
        self.rec = {'map': 'c40', 'build': 't', 'difficulty': 1, 'pos': [289.51, -650.49, 56.20], 'yaw': 0, 'pitch': 0}
        self.record_path = os.path.join(self.d, 'scenes.json')
        with open(self.record_path, 'w') as f: json.dump({'battle1': self.rec}, f)
        fixtures = {'need': lambda *a: None, '_room': lambda *a: None, 'log': lambda *a, **k: None,
                    'scenes_path': lambda: self.record_path, 'slot_path': lambda: os.path.join(self.d, 'slot.json'),
                    'DRY': None, '_in_game': lambda: {'map': 'c40', 'build': 't'}, '_u8': lambda *a: 0,
                    '_root_ls': lambda: ([['scene_battle1.bin', str(hw.CORE_SIZE), 'f']], False),
                    '_scene_copy': lambda *a: {'seconds': 0, 'value': hw.CORE_SIZE},
                    '_player': lambda **k: {'pos': list(self.pose), 'yaw': 0.3, 'pitch': 0.4},
                    '_core_request': lambda *a: 0.5, 'set_deathless': lambda on=True: {'on': on}}   # task 164: scene_load sets deathless
        for name, val in fixtures.items():
            p = patch.object(hw, name, val); p.start(); self.addCleanup(p.stop)
        return hw

    def test_scene_small_offset_warns_and_persists_loaded_pose(self):
        from unittest.mock import patch
        hw = self.scene_rig()
        with patch('sys.stderr') as err:
            res = hw.scene_load('battle1', tol=0.05)
        self.assertTrue(res['verified']); self.assertGreater(res['error_to_expect'], 1)
        self.assertTrue(any('re-recording' in n for n in res['notes'])); self.assertTrue(err.write.called)
        rec = hw._scenes()['battle1']
        self.assertEqual(rec['pos'], self.pose); self.assertEqual(rec['yaw'], 0.3)
        self.assertEqual(rec['difficulty'], 1)
        self.assertEqual(hw.core_slot()['pos'], self.pose)
        self.assertEqual(hw.scene_load('battle1')['error_to_expect'], 0)

    def test_scene_wrong_map_or_large_offset_still_fails(self):
        from unittest.mock import patch
        hw = self.scene_rig()
        with patch.object(hw, '_in_game', return_value={'map': 'b30', 'build': 't'}), patch.object(hw, '_scene_copy') as copy:
            with self.assertRaisesRegex(hw.HwError, 'saved in c40 but the game is in b30'):
                hw.scene_load('battle1')
            copy.assert_not_called()
        with patch.object(hw, '_in_game', side_effect=[{'map': 'c40', 'build': 't'}] * 2 + [{'map': 'b30', 'build': 't'}]):
            with self.assertRaisesRegex(hw.HwError, 'wrong map after core-load'): hw.scene_load('battle1')
        self.pose = [self.rec['pos'][0] + 3, *self.rec['pos'][1:]]
        with self.assertRaisesRegex(hw.HwError, 'from the expected'): hw.scene_load('battle1')
        self.pose[0] = self.rec['pos'][0] + 2
        with self.assertRaisesRegex(hw.HwError, 'must be < 2'): hw.scene_load('battle1')
        self.assertEqual(hw._scenes()['battle1'], self.rec)
        self.assertIsNone(hw.core_slot()['map'])

    def test_core_load_keeps_strict_explicit_tolerance(self):
        hw = self.scene_rig()
        with self.assertRaisesRegex(hw.HwError, 'from the expected'):
            hw.core_load(expect=self.rec['pos'], tol=0.05)


if __name__ == '__main__':
    unittest.main()
