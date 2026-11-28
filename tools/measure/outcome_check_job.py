#!/usr/bin/env python3
"""outcome_check_job.py - task 206 Part B: does a module DO what it is meant to do (D-proc-22: an OUTCOME check next to 'nothing changed / nothing crashed').
A hw-bridge job (holds the pm lease) on edgeaa_job's rig: a saved scene, the HREC route played to an exact tick, game paused (frames still rendered),
per config: the module's counters over 8 Presents + a screenshot. NO mod change: it only uses what main has; what is missing is listed in the output
('NOT MEASURABLE') and in tasks/206-outcome-checks.md (gap list).

  python3 tools/measure/outcome_check_job.py BUILD --module shadows|lights [--scenes battle1,b30_battle] [--ticks 45,120] [--route pan_only]
                                          [--dbg-view] [--thr 4] [--blur-px 150] [--tag NAME] [--max-loads 32]
  python3 tools/measure/outcome_check_job.py --analyse telemetry/outcome/RUN      (re-write the analysis from the saved files, no console)

SHADOWS (main: src/features/shadows.c, task 201 / 202). Configs per tick: normal | off (Halo's own gate: the object-shadow call 0x5B710 is gated by
  byte [0x1F869C] = the hs global render_shadows; the job reads the hs record 0x22113C -> value*, falls back to 0x1F869C, and PROVES the switch worked: with
  it off the shd_S volume / blur counters must stop and the picture must change, else 'switch ineffective') | dbg (--dbg-view: hs global
  rasterizer_shadows_debug 1, Halo's own debug draw, effect unknown: judged by eye, never scored).
  Counters (shd_S, 64 B, cumulative; deltas per frame): blur skipped / kept (shd_blur_wanted), volumes with a rect (VOL_N); the receiver scissor and the
  receiver-draw skip are compiled OUT on main (SHD_RCV_SCIS / SHD_RCV_SKIP 0: their counters stay 0): 'receiver scissor: not measurable: compiled out'.
  Pixels: normal vs off = the shadow FOOTPRINT (changed pixels, HUD masked) -> connected blobs (one per shadow, merged shadows count once): bbox per blob.
  Blur-skip rule: the module skips iff max(volume w, h) + 5 < blur-px (150) window px. A blob's bbox is inside its volume box, so: a blob wider than
  1.25 x blur-px must have been BLURRED (kept), a blob under 0.5 x blur-px was probably skipped. Checks (flags, not proofs): kept per frame >= large
  blobs; skipped per frame >= small blobs - merged; skipped + kept <= volumes. The last walked volume rect (shd_S.vol, NDC) is drawn on the picture and
  tested against the blobs it overlaps (changed pixels outside the rect = the rect is wrong / would cut; rect area vs footprint = wasted saving): that is ONE
  shadow of N: a per-shadow rect list does not exist (gap).
LIGHTS (main: asm 43_lights.asm + 45_occ_glue.asm, branch task/204-lights = src/features/lights.c). Configs per tick (as light_scissor_job): on | off (triangle
  clip off, POPT_LTRI 0x40) | scissors_off (0x42 off: every light pass draws unclipped) | on_again (the determinism control). The scissor is correct iff
  the lighting it removes is invisible: on vs scissors_off changes NO pixel beyond the control's noise; changed pixels = lit pixels outside the rect =
  WRONG, reported with their bbox and drawn. Counters (last frame, 49_gpu_markers): passes g_lsc_last_n, coverage % g_lsc_last_c, cone-bounded
  g_lsc_last_k, triangle-clip % g_lgt_last_t, multi-rect draws g_lgt_last_m, stock spot draws g_lgt_last_n, skipped draws g_lgt_last_k; the LAST light's volume
  rect lsc_vrect and the 8 multi-rect windows lsc_mrect are read when the build has them (task 204 moves them into lgt_S: 'n/a' then). No per-light rect list.
OUTPUT telemetry/outcome/<module>_<tag>_<time>/: result.json (per scene x tick x config: counters, shot), analysis.json, summary.txt (tables), table.tsv,
  annotated/<scene>_T<tick>_<module>.png (the normal shot with blobs / rects drawn: LOOK AT IT), shots/.
EXIT 0 = ran, nothing flagged ('not measurable' parts are information); 1 = flags (an inconsistent counter / ineffective switch / wrong scissor / failed shot);
  2 = setup (build without the symbols); 3 = console down. Every poke is restored in a finally (also when the console goes down)."""
import argparse, json, os, shutil, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))

THR_PX = 4.0 / 255
BASE_NEED = ('g_b42_stop_tick', 'g_gov_en', 'set_popts', 'telem_apply_req', 'telem_applied', 'g_res_pending')
HS_REC = {'render_shadows': 0x22113C, 'rasterizer_shadows_debug': 0x21FE98, 'rasterizer_shadows_convolution': 0x21FE70}   # re/hs_globals.tsv (record: +0 name*, +4 type, +8 value*)
RENDER_SHADOWS_GATE = 0x1F869C                      # byte gating render_shadows 0x5B710 (docs/archive/NOTES_v2.14-gov6.md perf17); verified at run time by effect
SHD_FIELDS = ('blur_skip', 'blur_kept', 'rcv_skip', 'rcv_clip', 'rcv_pm', 'vol_pm', 'vol_n', 'clip_cyc')      # enum shd_stat (src/features/shadows.h)
LGT_CTRS = (('passes', 'g_lsc_last_n'), ('coverage_pct_sum', 'g_lsc_last_c'), ('cone', 'g_lsc_last_k'), ('tri_pm', 'g_lgt_last_t'), ('multi', 'g_lgt_last_m'),
            ('stock_spot', 'g_lgt_last_n'), ('skipped', 'g_lgt_last_k'), ('tri_us', 'g_lgt_last_us'))
LGT_NEED = ('g_popts_mask', 'g_popts_eff', 'g_popts_last', 'g_gov_lv')
SHADOW_CONFIGS = ('normal', 'off', 'dbg')
LIGHT_CONFIGS = ('on', 'off', 'scissors_off', 'on_again')
GROW_MERGE, BLK = 6, 4


def jdump(o, p):
    os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
    with open(p, 'w') as f: json.dump(o, f, indent=1, default=str)


def jload(p):
    with open(p) as f: return json.load(f)


def s32(v): return v - 0x100000000 if v & 0x80000000 else v


# ------------------------------------------------------------------------------------------------ console helpers
def peek(rig, addr, n): return rig.con._call(rig.hw._peek, addr, n)


def poke_addr(rig, addr, hx): return rig.con._call(rig.hw.poke, addr, hx)


def hs_global_addr(rig, name):
    """the value address of an hs global from its record (name* / type / value*); the NAME is read back to prove the record is the right one.
    (address, note): address None = no storage in this retail image (value* 0) or a record that is not what re/hs_globals.tsv says"""
    rec = HS_REC[name]; nptr, typ, vptr = struct.unpack('<IHxxI', peek(rig, rec, 12))
    try: nm = peek(rig, nptr, 40).split(b'\0')[0].decode('ascii', 'replace') if nptr else ''
    except Exception as e: return None, 'record %#x: name pointer %#x unreadable (%s)' % (rec, nptr, e)
    if nm != name: return None, 'record %#x holds %r, not %s' % (rec, nm, name)
    if not vptr: return None, 'hs global %s has no storage in this image (value pointer 0)' % name
    return vptr, 'hs record %#x -> value %#x (type %d)' % (rec, vptr, typ)


def shadow_switches(rig):
    """{'off': (addr, on_value, note), 'dbg': (addr, note) | None, ...}; render_shadows through its hs record, else the stock gate byte"""
    out = {}
    a, note = hs_global_addr(rig, 'render_shadows')
    if a is None:
        g = peek(rig, RENDER_SHADOWS_GATE, 1)[0]
        if g in (0, 1): a, note = RENDER_SHADOWS_GATE, '%s; using the gate byte %#x (value %d)' % (note, RENDER_SHADOWS_GATE, g)
        else: note += '; gate byte %#x reads %d (not 0 / 1): not used' % (RENDER_SHADOWS_GATE, g)
    out['render_shadows'] = (a, peek(rig, a, 1)[0] if a else None, note)
    a2, note2 = hs_global_addr(rig, 'rasterizer_shadows_debug')
    out['dbg'] = (a2, peek(rig, a2, 1)[0] if a2 else None, note2)
    return out


def shd_read(rig):
    """shd_S (64 B): u8 phase, vol_valid, blur_skip, ab; vol rect_ndc_t {u0 v0 u1 v1} f32; cur; frame; clip_cyc; st[8]"""
    if not rig.has('shd_S'): return None
    w = rig.con.u32s('shd_S', 16); f = struct.unpack('<4f', struct.pack('<4I', *w[1:5]))
    return {'vol': list(f), 'vol_valid': (w[0] >> 8) & 255, 'frame': w[6], 'st': dict(zip(SHD_FIELDS, w[8:16]))}


def shd_delta(a, b, n):
    return {k: round(((b['st'][k] - a['st'][k]) & 0xFFFFFFFF) / float(n), 3) for k in SHD_FIELDS} if a and b and n else None


def lgt_read(rig):
    c = {k: (s32(rig.u32(sym)) if rig.has(sym) else None) for k, sym in LGT_CTRS}
    if rig.has('lsc_vrect'): c['vrect'] = [s32(x) for x in rig.con.u32s('lsc_vrect', 4)]
    if rig.has('lsc_mrect'): c['mrect'] = [[s32(x) for x in r] for r in (lambda v: [v[i:i + 4] for i in range(0, 32, 4)])(rig.con.u32s('lsc_mrect', 32))]
    return c


def wait_presents(rig, n, timeout=20.0):
    p0 = rig.con.presents(); end = time.monotonic() + timeout
    while rig.con.presents() - p0 < n:
        if time.monotonic() >= end: raise rig.SC.Fail('%d Presents not reached in %.0f s' % (n, timeout))
        time.sleep(0.1)
    return rig.con.presents() - p0


def shot_copy(rig, out_dir, name):
    src = rig.shot()
    if src and os.path.isfile(str(src)):
        dst = os.path.join(out_dir, 'shots', name + (os.path.splitext(src)[1] or '.bmp')); os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst); return os.path.relpath(dst, out_dir)
    return 'failed: %s' % src


def base_pokes(rig, o=None):
    """governor / adaptive quality off, 720p fixed (the same frame for every config). The ORIGINALS are written into the caller's dict o BEFORE the first poke
    (an exception after a poke must still find them to restore); a symbol already in o keeps its first (true) value, so a second call never records poked values"""
    o = {} if o is None else o
    for s in ('g_gov_en', 'set_popts', 'set_res_sp', 'set_dyn_sp', 'g_popts_last', 'g_popts_mask'):
        if rig.has(s) and s not in o: o[s] = rig.u8(s)
    for s, v in (('g_gov_en', 0), ('set_popts', 0), ('set_res_sp', 3), ('set_dyn_sp', 0), ('g_popts_last', 255)):
        if rig.has(s): rig.poke(s, '%02x' % v)
    rig.apply_settings(); wait_presents(rig, 12)
    return o


def restore(rig, orig, extra=(), log=print):
    done = {}
    for addr, v in extra:
        try: poke_addr(rig, addr, '%02x' % v); done['%#x' % addr] = v
        except Exception as e: done['%#x' % addr] = 'FAILED %s' % e; log('restore %#x failed: %s' % (addr, e))
    for s, v in orig.items():
        if s == 'g_popts_last': continue
        try: rig.poke(s, '%02x' % v); done[s] = v
        except Exception as e: done[s] = 'FAILED %s' % e; log('restore %s failed: %s' % (s, e))
    try: rig.poke32('g_b42_stop_tick', 0); done['g_b42_stop_tick'] = 0
    except Exception as e: done['g_b42_stop_tick'] = 'FAILED %s' % e
    if 'g_popts_last' in orig:
        try: rig.poke('g_popts_last', 'ff'); rig.apply_settings(); rig.poke('g_popts_last', '%02x' % orig['g_popts_last'])
        except Exception as e: done['apply_settings'] = 'FAILED %s' % e
    return done


def run(rig, a, out_dir, log=print):
    import geaa_accept_job as GA
    top = {'build': a.build, 'module': a.module, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'scenes': {}, 'notes': []}
    sc_all = jload(GA.SCENES); orig = {}; extra = []
    try:
        need = list(BASE_NEED) + (['shd_S'] if a.module == 'shadows' else list(LGT_NEED))
        miss = [s for s in need if not rig.has(s)]
        if miss: top['error'] = 'build %s has no %s (not a telem build with the module counters)' % (a.build, ', '.join(miss)); return top
        top['orig'] = orig; base_pokes(rig, orig)
        sw = shadow_switches(rig) if a.module == 'shadows' else None
        if sw: top['switches'] = {k: {'addr': v[0], 'value': v[1], 'note': v[-1]} for k, v in sw.items()}
        for scene in a.scenes:
            sc = dict(sc_all.get('defaults', {}), **(sc_all['scenes'].get(scene) or {}))
            ticks = max(a.ticks); rd, _ = GA.route_hrec(sc_all['paths'], a.route.split(','), ticks / 30.0 + 1.0)
            top['scenes'][scene] = {'ticks': []}
            for t in a.ticks:
                log('== %s T%d (%s)' % (scene, t, a.module))
                try: top['scenes'][scene]['ticks'].append(point(rig, a, scene, sc, t, rd, orig, sw, extra, out_dir, log))
                except rig.SC.Down: raise
                except rig.SC.Fail as e: top['scenes'][scene]['ticks'].append({'tick': t, 'error': str(e)}); log('   failed: %s' % e)
    except rig.SC.Down as e: top['aborted'] = 'console down: %s' % e; log(top['aborted'])
    except rig.SC.Fail as e: top['error'] = str(e); log('setup failed: %s' % e)
    finally:
        top['restore'] = restore(rig, orig, extra, log) if orig else {}
    return top


def point(rig, a, scene, sc, tick, rd, orig, sw, extra, out_dir, log):
    """one frozen pose, every config's counters + shot"""
    rig.goto(scene, sc, a.max_loads); rig.upload('oc206.inp', rd)
    base_pokes(rig, orig)
    start = rig.freeze_pan('oc206.inp', tick); rig.settle_frozen()
    res = {'tick': tick, 'start_tick': start, 'configs': {}}
    cfgs = LIGHT_CONFIGS if a.module == 'lights' else [c for c in SHADOW_CONFIGS if c != 'dbg' or a.dbg_view]
    for cfg in cfgs:
        note = apply_cfg(rig, a, cfg, orig, sw, extra)
        wait_presents(rig, 12)
        c0 = shd_read(rig) if a.module == 'shadows' else None
        n = wait_presents(rig, 8)
        c1 = shd_read(rig) if a.module == 'shadows' else None
        row = {'note': note, 'presents': n}
        if a.module == 'shadows': row['per_frame'] = shd_delta(c0, c1, n); row['vol'] = c1['vol'] if c1 else None; row['vol_valid'] = c1['vol_valid'] if c1 else None
        else: row['lights'] = lgt_read(rig); row['effective'] = rig.u8('g_popts_eff')
        row['shot'] = shot_copy(rig, out_dir, '%s_T%d_%s' % (scene, tick, cfg)); res['configs'][cfg] = row
        log('   %s: %s, shot %s' % (cfg, row.get('per_frame') or row.get('lights'), row['shot']))
    apply_cfg(rig, a, 'normal' if a.module == 'shadows' else 'on', orig, sw, extra)
    return res


def apply_cfg(rig, a, cfg, orig, sw, extra):
    if a.module == 'lights':
        mask = orig['g_popts_mask'] | 0x42
        if cfg == 'off': mask &= ~0x40
        if cfg == 'scissors_off': mask &= ~0x42
        rig.poke('g_popts_mask', '%02x' % mask); rig.poke('g_popts_last', 'ff'); rig.apply_settings(); wait_presents(rig, 12)
        if rig.u8('g_popts_eff') & 0x42 != mask & 0x42: raise rig.SC.Fail('light clip mask %#x did not settle (effective %#x)' % (mask & 0x42, rig.u8('g_popts_eff')))
        return 'mask %#x' % mask
    notes = []
    a_rs, v_rs = sw['render_shadows'][0], sw['render_shadows'][1]
    if cfg == 'off' and a_rs is None: return 'not measurable: %s' % sw['render_shadows'][2]
    if a_rs is not None:
        if (a_rs, v_rs) not in extra: extra.append((a_rs, v_rs))
        poke_addr(rig, a_rs, '%02x' % (0 if cfg == 'off' else v_rs)); notes.append('render_shadows %s' % ('0' if cfg == 'off' else v_rs))
    a_d, v_d = sw['dbg'][0], sw['dbg'][1]
    if a_d is not None:
        if (a_d, v_d) not in extra: extra.append((a_d, v_d))
        poke_addr(rig, a_d, '%02x' % (1 if cfg == 'dbg' else v_d))
    elif cfg == 'dbg': return 'not measurable: %s' % sw['dbg'][2]
    return ', '.join(notes)


# ------------------------------------------------------------------------------------------------ analysis (host, numpy)
def _dil(m, n=1):
    for _ in range(n):
        o = m.copy(); o[1:] |= m[:-1]; o[:-1] |= m[1:]; o[:, 1:] |= m[:, :-1]; o[:, :-1] |= m[:, 1:]; m = o
    return m


def blobs(mask, merge=GROW_MERGE, blk=BLK, min_px=12):
    """4-connected blobs of a changed-pixel mask, near pixels merged (dither / thin edges): [{bbox x0 y0 x1 y1, px, w, h}] biggest first"""
    import numpy as np
    h, w = mask.shape; H, W = h // blk, w // blk
    g = _dil(mask[:H * blk, :W * blk].reshape(H, blk, W, blk).any(axis=(1, 3)), max(1, merge // blk))
    lab = np.zeros((H, W), np.int32); n = 0; out = []
    for y0, x0 in zip(*np.nonzero(g)):
        if lab[y0, x0]: continue
        n += 1; st = [(y0, x0)]; lab[y0, x0] = n
        while st:
            y, x = st.pop()
            for yy, xx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= yy < H and 0 <= xx < W and g[yy, xx] and not lab[yy, xx]: lab[yy, xx] = n; st.append((yy, xx))
    full = np.zeros((h, w), np.int32); full[:H * blk, :W * blk] = np.repeat(np.repeat(lab, blk, 0), blk, 1)
    for i in range(1, n + 1):
        sel = (full == i) & mask; px = int(sel.sum())
        if px < min_px: continue
        ys, xs = np.nonzero(sel); x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
        out.append({'bbox': [x0, y0, x1, y1], 'px': px, 'w': x1 - x0, 'h': y1 - y0})
    return sorted(out, key=lambda b: -b['px'])


def load_diff(out_dir, ra, rb, thr=THR_PX):
    import numpy as np, common as C
    pa, pb = (os.path.join(out_dir, r['shot']) for r in (ra, rb))
    if str(ra['shot']).startswith('failed') or str(rb['shot']).startswith('failed') or not (os.path.isfile(pa) and os.path.isfile(pb)): return None
    A, B = C.load(pa), C.load(pb)
    if A.shape != B.shape: return None
    d = np.abs(C.luma(A) - C.luma(B)); valid = ~C.hud_mask(d.shape)
    return A, B, d, valid, (d > thr) & valid


def vol_px(vol, shape):
    h, w = shape[:2]; c = lambda v, n: int(max(-1.0, min(2.0, v)) * n)
    return [max(0, c(vol[0], w) - 2), max(0, c(vol[1], h) - 2), min(w, c(vol[2], w) + 3), min(h, c(vol[3], h) + 3)]


def draw_boxes(img, boxes, path):
    import numpy as np
    from PIL import Image, ImageDraw
    im = Image.fromarray((np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)); dr = ImageDraw.Draw(im)
    for (x0, y0, x1, y1), col in boxes: dr.rectangle([x0, y0, x1 - 1, y1 - 1], outline=col, width=2)
    os.makedirs(os.path.dirname(path), exist_ok=True); im.save(path)


def analyse_shadows(out_dir, scene, tk, a, flags):
    import numpy as np
    r = {'tick': tk['tick']}
    if 'error' in tk: r['error'] = tk['error']; flags.append('%s T%s: %s' % (scene, tk['tick'], tk['error'])); return r
    cf = tk['configs']; nrm, off = cf.get('normal'), cf.get('off')
    r['counters'] = nrm.get('per_frame'); pf = r['counters']
    r['scissor'] = 'not measurable: receiver scissor compiled out on main (SHD_RCV_SCIS 0; counters rcv_skip / rcv_clip stay 0): per-shadow scissor rects do not exist'
    if pf is None: r['verdict'] = 'not measurable: shd_S missing'; return r
    if pf['rcv_skip'] or pf['rcv_clip']: r['scissor'] = 'counters rcv_skip %s / rcv_clip %s non-zero: the receiver clip is ON in this build; no per-shadow rect list is readable' % (pf['rcv_skip'], pf['rcv_clip'])
    if pf['blur_skip'] + pf['blur_kept'] > pf['vol_n'] + 0.5: flags.append('%s T%s: blur decisions (%.2f per frame) exceed volumes with a rect (%.2f)' % (scene, tk['tick'], pf['blur_skip'] + pf['blur_kept'], pf['vol_n']))
    if not off or str(off.get('note', '')).startswith('not measurable'):
        r['footprint'] = off.get('note') if off else 'no off config'; r['verdict'] = 'counters only: %s' % r['footprint']; return r
    p_off = off.get('per_frame') or {}
    if (p_off.get('vol_n') or 0) > 0 or (p_off.get('blur_skip', 0) + p_off.get('blur_kept', 0)) > 0:
        flags.append('%s T%s: shadows-off switch INEFFECTIVE: shd_S counters still run (%s) with %s' % (scene, tk['tick'], p_off, off['note'])); r['verdict'] = 'switch ineffective'; return r
    dd = load_diff(out_dir, nrm, off)
    if dd is None: r['verdict'] = 'FAIL: shots missing / sizes differ'; flags.append('%s T%s: shots missing' % (scene, tk['tick'])); return r
    A, B, d, valid, ch = dd; h, w = d.shape
    if not ch.any():
        flags.append('%s T%s: shadows off changes NO pixel: no shadow in this frame, or the off switch does not stop the drawing' % (scene, tk['tick'])); r['verdict'] = 'no footprint'; return r
    bl = blobs(ch); thr_px = a.blur_px; rows = []; big = small = 0
    for b in bl:
        m = max(b['w'], b['h']); cls = 'blur' if m > 1.25 * thr_px else 'skip?' if m < 0.5 * thr_px else 'border'
        big += cls == 'blur'; small += cls == 'skip?'; rows.append(dict(b, max_side=m, expect=cls))
    r['blobs'] = rows; r['footprint_px'] = int(ch.sum()); r['footprint_frac'] = round(float(ch.sum()) / valid.sum(), 5)
    if pf['blur_kept'] + 0.5 < big: flags.append('%s T%s: %d large shadow footprints (> %d px) but only %.2f blurs per frame: a large shadow skipped its blur?' % (scene, tk['tick'], big, int(1.25 * thr_px), pf['blur_kept']))
    if pf['blur_skip'] + 0.5 + max(0, len(bl) - pf['vol_n']) < small: flags.append('%s T%s: %d small footprints (< %d px) but only %.2f blur skips per frame: small shadows not skipping?' % (scene, tk['tick'], small, int(0.5 * thr_px), pf['blur_skip']))
    boxes = [(b['bbox'], (0, 255, 0) if b['expect'] == 'skip?' else (255, 0, 0) if b['expect'] == 'blur' else (255, 220, 0)) for b in rows]
    vr = None
    if nrm.get('vol_valid') or (nrm.get('vol') and nrm['vol'][2] > nrm['vol'][0]):
        vr = vol_px(nrm['vol'], d.shape); boxes.append((vr, (255, 0, 255)))
        sel = np.zeros((h, w), bool); sel[vr[1]:vr[3], vr[0]:vr[2]] = True
        touching = [b for b in rows if not (b['bbox'][2] <= vr[0] or b['bbox'][0] >= vr[2] or b['bbox'][3] <= vr[1] or b['bbox'][1] >= vr[3])]
        if touching:
            tb = np.zeros((h, w), bool)
            for b in touching: tb[b['bbox'][1]:b['bbox'][3], b['bbox'][0]:b['bbox'][2]] = True
            inside = int((ch & sel & tb).sum()); total = int((ch & tb).sum()); outside = total - inside
            area = (vr[2] - vr[0]) * (vr[3] - vr[1]); fp_area = sum((b['bbox'][2] - b['bbox'][0]) * (b['bbox'][3] - b['bbox'][1]) for b in touching)
            r['last_volume'] = {'rect_px': vr, 'overlapping_blobs': len(touching), 'changed_inside': inside, 'changed_outside': outside, 'rect_area': area, 'footprint_bbox_area': fp_area,
                                'waste_ratio': round(area / float(fp_area), 2) if fp_area else None}
            if outside > 0.02 * max(total, 1) + 8: flags.append('%s T%s: last volume rect %s misses %d of %d changed pixels of the shadow it covers (rect wrong / would cut)' % (scene, tk['tick'], vr, outside, total))
        else: r['last_volume'] = {'rect_px': vr, 'overlapping_blobs': 0}
    ap = os.path.join(out_dir, 'annotated', '%s_T%d_shadows.png' % (scene, tk['tick'])); draw_boxes(A, boxes, ap); r['annotated'] = os.path.relpath(ap, out_dir)
    r['verdict'] = '%d footprint blobs (%d expected blurred, %d expected skipped); counters per frame: volumes %.2f, blur skipped %.2f kept %.2f' % (len(rows), big, small, pf['vol_n'], pf['blur_skip'], pf['blur_kept'])
    return r


def analyse_lights(out_dir, scene, tk, a, flags):
    import numpy as np
    r = {'tick': tk['tick']}
    if 'error' in tk: r['error'] = tk['error']; flags.append('%s T%s: %s' % (scene, tk['tick'], tk['error'])); return r
    cf = tk['configs']; on, so, ag = cf['on'], cf['scissors_off'], cf['on_again']
    r['counters'] = {k: on['lights'].get(k) for k in ('passes', 'coverage_pct_sum', 'cone', 'tri_pm', 'multi', 'stock_spot', 'skipped', 'vrect', 'mrect')}
    if not on['lights'].get('passes'): r['note'] = 'no light pass scissored in this frame (g_lsc_last_n 0): nothing to check here'
    noise = load_diff(a_out(out_dir), on, ag)
    dd = load_diff(out_dir, on, so)
    if dd is None or noise is None: r['verdict'] = 'FAIL: shots missing / sizes differ'; flags.append('%s T%s: shots missing' % (scene, tk['tick'])); return r
    A, B, d, valid, ch = dd; nz = int(noise[4].sum()); r['noise_px'] = nz; r['scissor_cut_px'] = int(ch.sum())
    boxes = []
    vr = (on['lights'] or {}).get('vrect')
    if vr and vr[2] > vr[0]: boxes.append(([max(0, vr[0]), max(0, vr[1]), min(d.shape[1], vr[2]), min(d.shape[0], vr[3])], (255, 0, 255)))
    for m in (on['lights'] or {}).get('mrect') or []:
        if m[2] > m[0] and m[3] > m[1] and m != [0, 0, 1, 1] and [m[0], m[1]] != [0, 0] or (m[2] > m[0] + 1 and m[3] > m[1] + 1):
            boxes.append(([max(0, m[0]), max(0, m[1]), min(d.shape[1], m[2]), min(d.shape[0], m[3])], (0, 200, 255)))
    if ch.sum() > nz + a.effect_px:
        bl = blobs(ch); r['lit_outside_rect'] = [{'bbox': b['bbox'], 'px': b['px']} for b in bl[:10]]
        boxes += [(b['bbox'], (255, 0, 0)) for b in bl[:10]]
        flags.append('%s T%s: scissors cut %d visible pixels (control noise %d): lit pixels outside the scissor rect, bbox %s' % (scene, tk['tick'], int(ch.sum()), nz, [b['bbox'] for b in bl[:3]]))
        r['verdict'] = 'WRONG: %d lit pixels outside the rect (largest blob %s)' % (int(ch.sum()), bl[0]['bbox'])
    else: r['verdict'] = 'ok: scissors on vs off changes %d px (control noise %d)' % (int(ch.sum()), nz)
    dt = load_diff(out_dir, on, cf['off']); r['tri_clip_changed_px'] = int(dt[4].sum()) if dt is not None else None
    if dt is not None and r['tri_clip_changed_px'] > nz + a.effect_px: flags.append('%s T%s: triangle clip (LTRI) on vs off changes %d px (noise %d)' % (scene, tk['tick'], r['tri_clip_changed_px'], nz))
    ap = os.path.join(out_dir, 'annotated', '%s_T%d_lights.png' % (scene, tk['tick'])); draw_boxes(A, boxes, ap); r['annotated'] = os.path.relpath(ap, out_dir)
    return r


def a_out(o): return o


def analyse(out_dir, top, a):
    flags = []; res = {'module': top.get('module'), 'scenes': {}, 'flags': flags}
    if top.get('error'): flags.append('setup: %s' % top['error'])
    if top.get('aborted'): flags.append(top['aborted'])
    try: import numpy, common   # noqa
    except ImportError as e: flags.append('numpy / PIL missing: %s' % e); return res
    fn = analyse_shadows if top.get('module') == 'shadows' else analyse_lights
    for scene, s in (top.get('scenes') or {}).items(): res['scenes'][scene] = [fn(out_dir, scene, tk, a, flags) for tk in s['ticks']]
    for k, v in (top.get('restore') or {}).items():
        if str(v).startswith('FAILED'): flags.append('restore %s: %s' % (k, v))
    return res


def summary(top, an):
    L = ['OUTCOME CHECK (task 206 B) module %s build %s (%s)' % (top.get('module'), top.get('build'), top.get('time'))]
    for k, v in (top.get('switches') or {}).items(): L.append('switch %s: %s' % (k, v))
    for scene, rows in an['scenes'].items():
        for r in rows:
            L.append('%s T%s: %s' % (scene, r['tick'], r.get('error') or r.get('verdict')))
            if r.get('counters'): L.append('   counters per frame: %s' % r['counters'])
            if r.get('scissor'): L.append('   receiver scissor: %s' % r['scissor'])
            if r.get('last_volume'): L.append('   last walked volume (ONE shadow of N): %s' % r['last_volume'])
            for b in r.get('blobs') or []: L.append('   blob bbox %s %dx%d px %d changed, expected %s' % (b['bbox'], b['w'], b['h'], b['px'], b['expect']))
            for k in ('noise_px', 'scissor_cut_px', 'tri_clip_changed_px', 'lit_outside_rect', 'note'):
                if r.get(k) is not None: L.append('   %s: %s' % (k, r[k]))
            if r.get('annotated'): L.append('   picture: %s' % r['annotated'])
    L.append('FLAGS (%d)%s' % (len(an['flags']), ':' if an['flags'] else ': none')); L += ['  ' + f for f in an['flags']]
    if top.get('module') == 'shadows':
        L.append('NOT MEASURABLE on main: a scissor rect per shadow, a per-shadow blur-skipped marker / reason, a debug view of the receiver scissor (see the gap list in tasks/206-outcome-checks.md)')
    else: L.append('NOT MEASURABLE on main: a rect list per light pass (lsc_vrect / lsc_mrect hold only the last light)')
    return '\n'.join(L) + '\n'


def table(an):
    rows = ['scene\ttick\tkind\tbbox\tpx\tinfo']
    for scene, rs in an['scenes'].items():
        for r in rs:
            for b in r.get('blobs') or []: rows.append('%s\t%s\tblob\t%s\t%d\t%s' % (scene, r['tick'], b['bbox'], b['px'], b['expect']))
            for b in r.get('lit_outside_rect') or []: rows.append('%s\t%s\tlit_outside\t%s\t%d\t' % (scene, r['tick'], b['bbox'], b['px']))
    return '\n'.join(rows) + '\n'


def rc_of(top, an):
    if top.get('aborted'): return 3
    if top.get('error'): return 2
    return 1 if an['flags'] else 0


class JobRig:
    def __init__(s, rel, out_dir, build):
        import edgeaa_job as EJ
        s._r = EJ.JobRig(rel, out_dir, build); s.hw, s.SC, s.con = s._r.hw, s._r.SC, s._r.con
    def __getattr__(s, k): return getattr(s._r, k)


def main(argv=None, make_rig=None, hw_mod=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--module', choices=('shadows', 'lights'))
    ap.add_argument('--scenes', default='battle1'); ap.add_argument('--ticks', default='45,120'); ap.add_argument('--route', default='pan_only')
    ap.add_argument('--dbg-view', action='store_true', help='shadows: also one shot with Halo\'s own rasterizer_shadows_debug (effect unknown, by eye)')
    ap.add_argument('--blur-px', type=float, default=150.0); ap.add_argument('--effect-px', type=int, default=60, help='changed pixels above the control noise that count')
    ap.add_argument('--max-loads', type=int, default=32); ap.add_argument('--tag'); ap.add_argument('--analyse', metavar='RUN_DIR')
    a = ap.parse_args(argv)
    if a.analyse:
        top = jload(os.path.join(a.analyse, 'result.json'))
        for k, v in (top.get('args') or {}).items(): setattr(a, k, v) if k not in ('analyse',) else None
        an = analyse(a.analyse, top, a); jdump(an, os.path.join(a.analyse, 'analysis.json')); txt = summary(top, an)
        with open(os.path.join(a.analyse, 'summary.txt'), 'w') as f: f.write(txt)
        print(txt, end=''); return 0
    if not (a.build and a.module): ap.error('BUILD and --module shadows|lights (or --analyse RUN_DIR)')
    a.scenes = [s.strip() for s in a.scenes.split(',') if s.strip()]; a.ticks = [int(x) for x in a.ticks.split(',') if x.strip()]
    if any(t <= 0 or t > 3000 for t in a.ticks): ap.error('--ticks 1..3000')
    import geaa_accept_job as GA
    sc_all = jload(GA.SCENES); bad = [s for s in a.scenes if s not in sc_all['scenes']]
    if bad: ap.error('unknown scene %s' % bad)
    try: import numpy, common   # noqa
    except ImportError as e: print('setup: numpy / PIL missing (%s)' % e); return 2
    out_dir = os.path.join(MOD, 'telemetry', 'outcome', '%s_%s_%s' % (a.module, a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))); os.makedirs(out_dir, exist_ok=True)
    hw = hw_mod or __import__('hw'); rel = 'mod/telemetry/outcome/%s' % os.path.basename(out_dir)
    if make_rig is None:
        def make_rig(build): return JobRig(rel, out_dir, build)
    tok = hw.acquire('pm', task='206 outcome check (%s)' % a.module, ttl=3600); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        top = run(make_rig(a.build), a, out_dir, log=lambda s: print(s, flush=True))
    finally:
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    top['args'] = {k: getattr(a, k) for k in ('scenes', 'ticks', 'route', 'dbg_view', 'blur_px', 'effect_px', 'module')}
    jdump(top, os.path.join(out_dir, 'result.json'))
    an = analyse(out_dir, top, a); jdump(an, os.path.join(out_dir, 'analysis.json')); txt = summary(top, an)
    with open(os.path.join(out_dir, 'summary.txt'), 'w') as f: f.write(txt)
    with open(os.path.join(out_dir, 'table.tsv'), 'w') as f: f.write(table(an))
    print(txt, end=''); print('out', out_dir)
    return rc_of(top, an)


if __name__ == '__main__':
    sys.exit(main())
