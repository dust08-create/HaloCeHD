#!/usr/bin/env python3
"""psub276_job.py BUILD [--budget S] [--restore BUILD] [--only elev,battle,a10] - #276: psub (src/dev/psub.c, #268) at the spots #268 could not measure.
One hw-bridge job (psub_job.py's lease rig and run_one), each section in its own try / except so a failure keeps the earlier dumps:
  battle: scene-prepare b30_battle (via=pc), object scan (machines of the map, position + tag name), then mode 2 (splitj) on the saved scene.
  elev:   the b30 elevator machine ('door small platform', scenario machine 120 at 2.18 -23.12 2.15): poke the player onto it (position + zero velocity at
          obj +0xC), settle, log the platform and player z over time, scene-save b30_elev, then stock and splitj with a standing-jump recording.
  a10:    to_game a10 via=pc, wait for control (the cryo cutscene), scene-save a10_start, then stock / split / splitj with the standard psub_job recording.
          The a10 stairs (collision treads, 11 steps of 0.103) are in bsp a10e (index 4); the game loads another bsp only by script (switch_bsp), the start bsp
          a10a has no stairs and no ramps, so the stairs cannot be reached by a poke: see docs/measure/276_result.md.
Dumps: telemetry/276/<tag>_<scene>_<mode>.bin / .json, read by tools/measure/psub_read.py DIR TAG SCENE. The symbols are those of src/dev/psub.c."""
import argparse, json, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import psub_job as P
hw = P.hw

ELEV_REC = 'psub276e.inp'
# elevator recording: stand 90 ticks (the platform runs, if it does), jump (A), stand, jump again at 240, stand
ELEV_SEGS = [(0, 90, 0, 0, 0), (90, 93, 0, 0, 255), (93, 240, 0, 0, 0), (240, 243, 0, 0, 255), (243, 390, 0, 0, 0)]
ELEV_XYZ = (2.18, -23.12, 2.6)                         # scenario machine 120 'door small platform' (2.18 -23.12 2.15); floor around it 2.135. The player settles at 2.1346 = the FLOOR height, parent None: the standing surface is not confirmed to be the platform (2.146)


def rec_bytes(segs):
    out = [struct.pack('<6I32s2I', 0x43455248, 1, P.TICKS, 24, 0, 0, b'psub276 elevator', 0, 0)]
    for t in range(P.TICKS):
        lx, ly, a = next((s[2], s[3], s[4]) for s in segs if s[0] <= t < s[1])
        out.append(struct.pack('<IH', t, 0) + struct.pack('<H8s4h', 0, bytes([a]) + bytes(7), lx, ly, 0, 0))
    return b''.join(out)


def upload(name, data):
    rel, here = hw._local('mod/telemetry/' + name)
    os.makedirs(os.path.dirname(here), exist_ok=True)
    open(here, 'wb').write(data)
    hw.agent('upload', 20, local=rel, name=name)


def objrows(near=None, r=1.5):
    """[(kind, index, object address, [x y z], tag name)] of the MACHINE objects (type 7) of the map. A full scan (scenery 714 + control 42 + machine 129, three peeks each)
    took 0.77 s per object (job 276-d, killed at 310 of ~885): one peek per machine only, the tag name only for those within r of `near`."""
    t = hw._u32(hw.OBJECTS); hd = hw._peek(t + 0x20, 0x18); mx = struct.unpack_from('<h', hd, 0)[0]; data = struct.unpack_from('<I', hd, 0x14)[0]
    tab = hw._peek(data, mx * 12); ta = hw._u32(0x39CE24); rows = []
    for i in range(mx):
        e = tab[i * 12:i * 12 + 12]
        if e[3] != 7: continue
        o = struct.unpack_from('<I', e, 8)[0]
        ob = hw._peek(o, 0x20); pos = [round(x, 3) for x in struct.unpack_from('<3f', ob, 0xC)]
        if near and sum((a - b) ** 2 for a, b in zip(pos, near)) > r * r: continue
        tg = struct.unpack_from('<H', ob, 0)[0]
        np_ = struct.unpack_from('<I', hw._peek(ta + tg * 32, 32), 0x10)[0]
        try: nm = hw._peek(np_, 64).split(b'\0')[0].decode('latin1')
        except Exception: nm = '?'
        rows.append(('machine', i, o, pos, nm))
    return rows


def player_obj():
    return int(hw._player(cam=False)['chain']['object'], 16)


def tele(xyz):
    """the player object's position (+0xC) and a zero velocity (+0x18), the game paused"""
    o = player_obj()
    hw.poke(o + 0x18, bytes(12).hex()); hw.poke(o + 0xC, struct.pack('<3f', *xyz).hex())      # hw.poke verifies the read-back of each write
    got = struct.unpack('<3f', hw._peek(o + 0xC, 12))
    if max(abs(a - b) for a, b in zip(got, xyz)) > 1e-4: raise RuntimeError('teleport read-back %s != %s' % (got, xyz))
    return o


def look(tag, plat=None):
    p = hw._player(cam=False)
    s = 'LOOK %s player pos %s vel %s parent %s' % (tag, p.get('pos'), p.get('vel'), p.get('parent'))
    if plat:
        try: s += ' platform pos %s' % [round(x, 3) for x in struct.unpack('<3f', hw._peek(plat + 0xC, 12))]
        except Exception as e: s += ' platform ?: %s' % e
    print(s, flush=True)
    return p


def wait_control(timeout):
    end = time.time() + timeout; last = None; ok = None; t0 = time.time()
    while time.time() < end:
        v = hw.state(True)
        tk = (hw.status().get('pong') or {}).get('ticks')
        good = v.get('screen') == 'game' and v.get('cutscene') is False and v.get('input_disabled') is False and last is not None and tk is not None and tk > last
        last = tk if tk is not None else last
        print('  wait_control screen %s cutscene %s input_disabled %s ticks %s good %s' % (v.get('screen'), v.get('cutscene'), v.get('input_disabled'), tk, good), flush=True)
        if good:
            ok = ok or time.time()
            if time.time() - ok >= 3: return round(time.time() - t0, 1)
        else: ok = None
        time.sleep(5.0)
    raise RuntimeError('no control in %d s' % timeout)


SKIP = [False]
_cli = P.cli
def cli(*a):                                           # the first run after a scene-save / scene-prepare needs no core-load: the game IS that state
    if a == ('core-load',) and SKIP[0]:
        SKIP[0] = False; print('(core-load skipped: the game state is the scene)', flush=True); return 0
    return _cli(*a)
P.cli = cli


def sect(name, fn):
    t0 = time.time(); print('=== %s start' % name, flush=True)
    try: fn(); print('=== %s ok %.0fs' % (name, time.time() - t0), flush=True); return True
    except Exception as e: print('=== %s FAILED %s %s (%.0fs)' % (name, type(e).__name__, e, time.time() - t0), flush=True); return False


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build'); ap.add_argument('--budget', type=float, default=1500.0); ap.add_argument('--restore', default='', help='build to ensure_build at the end (default: none; the default console build is t261mrpta)')
    ap.add_argument('--only', default='battle,elev,a10')
    a = ap.parse_args(); only = a.only.split(',')
    start = time.time(); budget_end = start + a.budget
    tok = hw.acquire('pm', task='psub276', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)
    os.environ.update(HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1'); hw.OWNER, hw.TOKEN = 'pm', t
    out_dir = os.path.join(hw.data_dir(), 'telemetry', '276'); rc = 1; bad = []
    try:
        if _cli('--budget', '450', 'ensure_build', a.build):               # good.xbe may hold this very build (the boot guard refuses): install another known-good build as the fallback, retry once
            if _cli('--budget', '450', 'set_good', 't274bpta') or _cli('--budget', '450', 'ensure_build', a.build, 'retry=true'): raise RuntimeError('ensure_build failed')
        if not P.check_sites(False): raise RuntimeError('stock sites differ before arming')
        if not P.arm(True): raise RuntimeError('arm failed')
        if not P.arm(False): raise RuntimeError('disarm failed')
        print('SMOKE PASS (install + restore)', flush=True)
        upload(P.REC_NAME, P.recording()); upload(ELEV_REC, rec_bytes(ELEV_SEGS))
        state = {'armed': False}

        def arm():
            if not state['armed']:
                if not P.arm(True): raise RuntimeError('arm failed (psub_state %#x)' % P.sym32('psub_state'))
                state['armed'] = True

        def battle():
            if _cli('scene-prepare', 'b30_battle', 'via=pc'): raise RuntimeError('scene-prepare failed')
            arm(); SKIP[0] = True
            P.run_one(a.build, 'b30_battle', 'splitj', out_dir, budget_end)

        def elev():
            if _cli('scene-prepare', 'b30_battle', 'via=pc'): raise RuntimeError('scene-prepare failed')
            plat = next((r[2] for r in objrows(near=(2.18, -23.12, 2.15), r=3.0) if 'platform' in r[4]), None)
            print('platform object', hex(plat) if plat else None, flush=True)
            cli('pause'); look('before', plat)
            tele(ELEV_XYZ); look('poked', plat)
            cli('resume'); time.sleep(1.5); cli('pause'); look('after 1.5 s', plat)
            cli('resume'); time.sleep(3.0); cli('pause'); look('after 4.5 s', plat)
            if _cli('core-save'): raise RuntimeError('core-save failed')                 # the slot = the elevator state; scene-save from_slot after the runs
            arm(); SKIP[0] = True
            P.REC_NAME = ELEV_REC
            try:
                P.run_one(a.build, 'b30_elev', 'stock', out_dir, budget_end)
                P.run_one(a.build, 'b30_elev', 'splitj', out_dir, budget_end)
            finally:
                P.REC_NAME = 'psub264.inp'
            _cli('scene-save', 'b30_elev', 'from_slot=true', 'overwrite=true')

        def a10():
            if _cli('to_game', 'map=a10', 'via=pc', 'fresh=true'): raise RuntimeError('to_game a10 failed')
            print('control after %s s' % wait_control(180), flush=True)
            cli('pause'); look('a10 start')
            if _cli("scene-save", "a10_start", "overwrite=true"): raise RuntimeError('scene-save a10_start failed')
            arm(); SKIP[0] = True
            for mode in ('stock', 'split', 'splitj'): P.run_one(a.build, 'a10_start', mode, out_dir, budget_end)

        for nm, fn in (('battle', battle), ('elev', elev), ('a10', a10)):
            if nm in only and not sect(nm, fn):
                bad.append(nm); state['armed'] = False          # a hang or reset may have dropped the patches: arm again for the next section
        rc = 1 if bad else 0
    except Exception as e:
        print('FAILED', type(e).__name__, e, flush=True)
    finally:
        try: _cli('resume')                                   # a paused game never services psub_cmd
        except Exception as e: print('resume failed', e, flush=True)
        try: P.cmd_poke('psub_cmd', 2); time.sleep(2.5); print('final psub_state', hex(P.sym32('psub_state')), flush=True)
        except Exception as e: print('disarm failed', e, flush=True)
        try: _cli('poke', 'addr=psub_on', 'hex=00')
        except Exception as e: print('psub_on reset failed', e, flush=True)
        try: hw.agent('play', 10, on=False)
        except Exception as e: print('play off failed', e, flush=True)
        if a.restore:
            try: _cli('--budget', '450', 'ensure_build', a.restore)
            except Exception as e: print('restore failed', e, flush=True)
        try: print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
        print('job seconds', round(time.time() - start, 1), flush=True)
    sys.exit(rc)


if __name__ == '__main__': main()
