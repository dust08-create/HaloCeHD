#!/usr/bin/env python3
"""scall286_job.py BUILD [--only b30probe,a10probe,b30run,a10run] [--budget S] [--restore BUILD] - #286: the poke-driven script call of src/dev/scall.c (sc_cmd 1 switch_bsp,
2 / 3 device position immediate / by motion) used to reach the two spots #276 could not: the a10e stairs and a b30 elevator ride; psub (src/dev/psub.c) stock vs mode 2 there.
One hw-bridge job (psub_job.py's lease rig; the sections are independent, each in its own try / except):
  b30probe: scene-prepare b30_elev (the player at the 'door small platform' machine, scenario machine 193), dump the platform's device words, call device_set_position (sc_cmd 3) up,
            then put the player on the raised platform, call it down, and print the player (pos, vel, parent) and the platform every 1.5 s.
  a10probe: to_game a10 (fresh), switch_bsp 4 (a10e: the stairs) with sc_cmd 1 while the cryo cutscene still runs, put the player at the foot of the stairs facing along them, clear
            input_disabled, print what the game does, scene-save a10_stairs.
  b30run / a10run: stock and splitj (psub_on 0 / 2) on the saved scene, a recording, the platform call fired at the resume (b30), 390 ticks, the trace dumped (psub_read.py).
Dumps: telemetry/286/<tag>_<scene>_<mode>.bin / .json. The symbols are those of src/dev/psub.c and src/dev/scall.c."""
import argparse, json, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import psub_job as P
import psub276_job as Q
hw = P.hw

PLAT_IDX = 193                                          # b30 scenario machine 'door small platform' (276: OBJ machine 193 at 2.176 -23.121 2.146)
STAIRS_BSP = 4                                          # a10e (276_result.md: read from the map file)
STAIRS_XYZ = (-84.3, 23.2, 0.5)                         # the foot of the 11-step flight (z 0 at x -84.5, up to z 1.03 at x -86.4, y 23): 276_result.md
STAIRS_YAW = 3.14159265                                 # forward = (cos yaw, sin yaw) = -x, along the flight
ELEV_REC = 'psub286e.inp'
STAIR_REC = 'psub286s.inp'
# elevator recording: stand 90 ticks, jump at 90 (A), stand, jump at 240, stand (the platform call is fired at the resume)
ELEV_SEGS = [(0, 90, 0, 0, 0), (90, 93, 0, 0, 255), (93, 240, 0, 0, 0), (240, 243, 0, 0, 255), (243, 390, 0, 0, 0)]
# stairs recording: stand 30 ticks, walk forward 120 ticks, stand
STAIR_SEGS = [(0, 30, 0, 0, 0), (30, 150, 0, 32767, 0), (150, 390, 0, 0, 0)]


def sym(s): return hw._resolve(s)[0]
def f2u(x): return struct.unpack('<I', struct.pack('<f', x))[0]
def u2f(x): return struct.unpack('<f', struct.pack('<I', x))[0]


def wr32(s, v): hw.poke(sym(s), struct.pack('<I', v & 0xFFFFFFFF).hex())


def sc_set(cmd, arg, val=0.0):
    """poke the arguments then the command word (a command poke the game consumes: no read-back verification); nothing runs while the game is paused"""
    wr32('sc_arg', arg); wr32('sc_val', f2u(val)); wr32('sc_state', 0)
    P.cmd_poke('sc_cmd', cmd)


def sc_read():
    r = {k: P.sym32(k) for k in ('sc_cmd', 'sc_state', 'sc_res', 'sc_tick', 'sc_grp', 'sc_bsp', 'sc_gval', 'sc_cyc', 'sc_n')}
    for k in ('sc_grp', 'sc_bsp'):
        if r[k] >= 1 << 31: r[k] -= 1 << 32
    r['sc_gval'] = round(u2f(r['sc_gval']), 4); r['sc_state'] = hex(r['sc_state'])
    return r


def sc_do(cmd, arg, val=0.0, wait=6.0):
    """a call on the RUNNING game: set, wait for sc_cmd to be consumed, return the result words"""
    sc_set(cmd, arg, val); t0 = time.time(); r = sc_read()
    while time.time() - t0 < wait and (r['sc_cmd'] or r['sc_state'] == '0x0'):
        time.sleep(0.4); r = sc_read()
    print('SC cmd %d arg %d val %s -> %s' % (cmd, arg, val, json.dumps(r)), flush=True)
    return r


def obj_entry(i):
    t = hw._u32(hw.OBJECTS); data = hw._u32(t + 0x34); e = hw._peek(data + i * 12, 12)
    return struct.unpack_from('<H', e, 0)[0], e[3], struct.unpack_from('<I', e, 8)[0]


def tag_name(o):
    ta = hw._u32(0x39CE24); tg = struct.unpack_from('<H', hw._peek(o, 2))[0]
    np_ = struct.unpack_from('<I', hw._peek(ta + tg * 32, 32), 0x10)[0]
    return hw._peek(np_, 64).split(b'\0')[0].decode('latin1')


def dev_words(o):
    """the device words +0x1A0..+0x1C0 (flags, power / position group, targets), as hex"""
    w = struct.unpack('<8I', hw._peek(o + 0x1A0, 32))
    return ' '.join('%08x' % x for x in w)


def plat_obj():
    salt, typ, o = obj_entry(PLAT_IDX)
    nm = tag_name(o)
    if typ != 7 or 'platform' not in nm: raise RuntimeError('object %d is type %s %r, not the platform' % (PLAT_IDX, typ, nm))
    return o


def look(tag, plat):
    p = hw._player(cam=False)
    s = 'LOOK %s player pos %s vel %s parent %s' % (tag, p.get('pos'), p.get('vel'), p.get('parent'))
    if plat:
        s += ' platform pos %s words %s' % ([round(x, 3) for x in struct.unpack('<3f', hw._peek(plat + 0xC, 12))], dev_words(plat))
    print(s, flush=True)
    return p


def rec_bytes(segs, name):
    out = [struct.pack('<6I32s2I', 0x43455248, 1, P.TICKS, 24, 0, 0, name.encode()[:31], 0, 0)]
    for t in range(P.TICKS):
        lx, ly, a = next((s[2], s[3], s[4]) for s in segs if s[0] <= t < s[1])
        out.append(struct.pack('<IH', t, 0) + struct.pack('<H8s4h', 0, bytes([a]) + bytes(7), lx, ly, 0, 0))
    return b''.join(out)


def quick(tag, po, plat):
    """a light sample on the RUNNING game: the player object's position, velocity z, parent and flags +0x424, and the platform's device words +0x1B8 / +0x1BC (no pause, 3 peeks)"""
    b = hw._peek(po + 0xC, 0x18); par = hw._u32(po + 0xCC); fl = hw._u32(po + 0x424); pw = struct.unpack('<2f', hw._peek(plat + 0x1B8, 8))
    print('Q %s player %s vz %.4f parent %s fl %08x | platform pos/chg %s' % (tag, [round(x, 4) for x in struct.unpack_from('<3f', b, 0)], struct.unpack_from('<f', b, 0x14)[0],
          hex(par) if par != 0xFFFFFFFF else None, fl, [round(x, 4) for x in pw]), flush=True)


def b30look(a, budget_end):
    if Q._cli('scene-prepare', 'b30_elev', 'via=pc'): raise RuntimeError('scene-prepare failed')
    plat = plat_obj(); po = Q.player_obj(); Q._cli('pause'); look('start', plat); Q._cli('screenshot', 'fetch=true'); Q._cli('resume'); time.sleep(0.5)
    quick('t0', po, plat)
    for val in (0.0, 1.0):
        r = sc_do(3, PLAT_IDX, val)
        for i in range(8): time.sleep(0.7); quick('val %s +%d' % (val, i), po, plat)
        Q._cli('pause'); look('after val %s' % val, plat); Q._cli('screenshot', 'fetch=true'); Q._cli('resume')


def b30probe(a, budget_end):
    if Q._cli('scene-prepare', 'b30_elev', 'via=pc'): raise RuntimeError('scene-prepare failed')
    plat = plat_obj(); print('platform object', hex(plat), flush=True)
    Q._cli('pause'); look('start', plat)
    Q._cli('resume'); time.sleep(1.0)
    r = sc_do(3, PLAT_IDX, 1.0)
    for i in range(6):
        time.sleep(1.5); Q._cli('pause'); look('up %d' % i, plat); Q._cli('resume')
    Q._cli('pause'); look('up end', plat)
    p = hw._player(cam=False); x, y, z = struct.unpack('<3f', hw._peek(plat + 0xC, 12))
    Q.tele((x + 0.004, y - 0.001, z + 0.6)); look('player onto platform', plat)
    Q._cli('resume'); time.sleep(1.0); Q._cli('pause'); look('on platform 1 s', plat)
    Q._cli('resume'); r = sc_do(3, PLAT_IDX, 0.0)
    for i in range(7):
        time.sleep(1.5); Q._cli('pause'); look('down %d' % i, plat); Q._cli('resume')
    Q._cli('pause')


def a10probe(a, budget_end):
    if Q._cli('to_game', 'map=a10', 'via=pc', 'fresh=true'): raise RuntimeError('to_game a10 failed')
    time.sleep(2.0)
    v = hw.state(True); print('STATE after load', json.dumps({k: v.get(k) for k in ('screen', 'map', 'cutscene', 'input_disabled', 'ticks_advancing', 'paused')}), flush=True)
    Q._cli('pause'); p = hw._player(cam=False); print('LOOK a10 start', json.dumps({k: p.get(k) for k in ('pos', 'vel', 'parent', 'bsp', 'yaw', 'seat')}), flush=True)
    Q._cli('resume'); time.sleep(0.5)
    r = sc_do(1, STAIRS_BSP, wait=30.0)
    Q._cli('pause'); p = hw._player(cam=False); print('LOOK after switch_bsp', json.dumps({k: p.get(k) for k in ('pos', 'vel', 'parent', 'bsp', 'seat')}), flush=True)
    o = Q.tele(STAIRS_XYZ)
    c = hw._u32(hw.PCONTROL); hw.poke(c + 0x1C, struct.pack('<2f', STAIRS_YAW, 0.0).hex())
    pg = hw._u32(hw.PLAYERS_G); hw.poke(pg + 0x29, '00')                                  # input_disabled
    Q._cli('resume'); time.sleep(2.0); Q._cli('pause')
    p = hw._player(cam=False); print('LOOK on stairs foot', json.dumps({k: p.get(k) for k in ('pos', 'vel', 'parent', 'bsp', 'yaw')}), flush=True)
    v = hw.state(True); print('STATE', json.dumps({k: v.get(k) for k in ('screen', 'cutscene', 'input_disabled')}), flush=True)


def to_stairs(po=None):
    """paused game: the player to the foot of the a10e stairs, facing along them, input enabled (players_globals +0x29)"""
    o = Q.tele(STAIRS_XYZ)
    c = hw._u32(hw.PCONTROL); hw.poke(c + 0x1C, struct.pack('<2f', STAIRS_YAW, 0.0).hex())
    pg = hw._u32(hw.PLAYERS_G); hw.poke(pg + 0x29, '00')
    return o


def settled(tag):
    """resume 2.5 s, pause, return the player's z; (a frozen cutscene player does not fall: z stays at the poke)"""
    Q._cli('resume'); time.sleep(2.5); Q._cli('pause')
    p = hw._player(cam=False); print('LOOK %s %s' % (tag, json.dumps({k: p.get(k) for k in ('pos', 'vel', 'parent', 'bsp', 'yaw')})), flush=True)
    return p


def a10run(a, budget_end, out_dir):
    if Q._cli('to_game', 'map=a10', 'via=pc', 'fresh=true'): raise RuntimeError('to_game a10 failed')
    time.sleep(2.0); t0 = time.time()
    Q._cli('resume'); time.sleep(0.5)
    r = sc_do(1, STAIRS_BSP, wait=30.0)
    if r['sc_bsp'] != STAIRS_BSP: raise RuntimeError('bsp switch did not land: %s' % r)
    Q._cli('pause'); to_stairs(); p = settled('stairs shortcut')
    z = p['pos'][2]
    if abs(z - STAIRS_XYZ[2]) < 1e-4:                    # frozen: the cryo cutscene still owns the player. Wait for control (the first probe: about 100 s cutscene + the wake-up)
        print('player frozen at the poke height: clearing the cutscene flag [[CINE]+9] (the 286-c wait of 220 s never got control)', flush=True)
        c = hw._u32(hw.CINE); hw.poke(c + 9, '00'); to_stairs(); p = settled('stairs, cutscene flag cleared')
        if abs(p['pos'][2] - STAIRS_XYZ[2]) < 1e-4: raise RuntimeError('player still frozen with the cutscene flag cleared: %s' % p.get('pos'))
        Q._cli('resume')
        if hw._u16(hw.BSP) != STAIRS_BSP: sc_do(1, STAIRS_BSP, wait=30.0)       # the level script may have switched it back
        Q._cli('pause'); to_stairs(); p = settled('stairs after control')
    zz = p['pos'][2]
    print('stairs foot z %.4f (shortcut %s, %.0f s)' % (zz, 'no' if abs(z - STAIRS_XYZ[2]) < 1e-4 else 'yes', time.time() - t0), flush=True)
    if not (-0.5 < zz < 0.4): raise RuntimeError('not on the stairs foot: z %s' % zz)
    if Q._cli('scene-save', 'a10_stairs', 'overwrite=true'): raise RuntimeError('scene-save failed')
    if not P.arm(True): raise RuntimeError('arm failed (psub_state %#x)' % P.sym32('psub_state'))
    Q.SKIP[0] = True; P.REC_NAME = STAIR_REC
    try:
        for mode in a.modes.split(','): P.run_one(a.build, 'a10_stairs', mode, out_dir, budget_end)
    finally:
        P.REC_NAME = 'psub264.inp'


HOOK = [False]
_prev_cli = P.cli
def _cli(*a):                                           # the platform call is poked while the game is paused and runs at the first Present after the resume of the run
    if a == ('resume',) and HOOK[0]:
        HOOK[0] = False; sc_set(3, PLAT_IDX, 0.0)
    return _prev_cli(*a)
P.cli = _cli


def b30run(a, budget_end, out_dir):
    if Q._cli('scene-prepare', 'b30_elev', 'via=pc'): raise RuntimeError('scene-prepare failed')
    plat = plat_obj(); po = Q.player_obj(); px, py, pz = struct.unpack('<3f', hw._peek(plat + 0xC, 12))
    Q._cli('pause'); Q.tele((px, py, pz + 1.5)); p = settled('onto the platform')
    z0 = p['pos'][2]
    print('player settled at z %.4f (platform origin z %.3f)' % (z0, pz), flush=True)
    if Q._cli('core-save'): raise RuntimeError('core-save failed')
    Q._cli('resume'); time.sleep(0.3); sc_do(3, PLAT_IDX, 0.0)
    zs = []
    for i in range(12):
        time.sleep(0.5)
        try: b = hw._peek(po + 0xC, 12); par = hw._u32(po + 0xCC)
        except Exception as e: print('ride sample %d failed: %s' % (i, e), flush=True); break
        pos = struct.unpack('<3f', b); zs.append(pos[2])
        print('RIDE %d player %s parent %s platform words %s' % (i, [round(x, 4) for x in pos], hex(par) if par != 0xFFFFFFFF else None, dev_words(plat)), flush=True)
    Q._cli('pause')
    if not zs or min(zs) > z0 - 0.3: raise RuntimeError('no ride: z %s (start %.4f)' % ([round(z, 3) for z in zs], z0))
    P.REC_NAME = ELEV_REC
    try:
        if not P.arm(True): raise RuntimeError('arm failed (psub_state %#x)' % P.sym32('psub_state'))
        for mode in a.modes.split(','):
            HOOK[0] = True
            P.run_one(a.build, 'b30_ride', mode, out_dir, budget_end); print('SC after run', json.dumps(sc_read()), flush=True)
    finally:
        P.REC_NAME = 'psub264.inp'; HOOK[0] = False


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build'); ap.add_argument('--budget', type=float, default=600.0); ap.add_argument('--restore', default='')
    ap.add_argument('--only', default='b30probe'); ap.add_argument('--modes', default='stock,splitj')
    a = ap.parse_args(); only = a.only.split(','); start = time.time(); budget_end = start + a.budget
    tok = hw.acquire('pm', task='scall286', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)
    os.environ.update(HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1'); hw.OWNER, hw.TOKEN = 'pm', t
    out_dir = os.path.join(hw.data_dir(), 'telemetry', '286'); rc = 1; bad = []
    try:
        if Q._cli('--budget', '450', 'ensure_build', a.build):
            if Q._cli('--budget', '450', 'set_good', 't274bpta') or Q._cli('--budget', '450', 'ensure_build', a.build, 'retry=true'): raise RuntimeError('ensure_build failed')
        print('sc_state at start', hex(P.sym32('sc_state')), 'sc_n', P.sym32('sc_n'), flush=True)
        if any(x.endswith('run') for x in only):
            if not P.check_sites(False): raise RuntimeError('stock sites differ before arming')
            Q.upload(P.REC_NAME, P.recording()); Q.upload(STAIR_REC, rec_bytes(STAIR_SEGS, 'psub286 stairs')); Q.upload(ELEV_REC, rec_bytes(ELEV_SEGS, 'psub286 elevator'))
        for nm, fn in (('b30probe', b30probe), ('b30look', b30look), ('a10probe', a10probe), ('a10run', lambda a, b: a10run(a, b, out_dir)), ('b30run', lambda a, b: b30run(a, b, out_dir))):
            if nm in only and not Q.sect(nm, lambda f=fn: f(a, budget_end)): bad.append(nm)
        rc = 1 if bad else 0
    except Exception as e:
        print('FAILED', type(e).__name__, e, flush=True)
    finally:
        try: Q._cli('resume')
        except Exception as e: print('resume failed', e, flush=True)
        try: P.cmd_poke('psub_cmd', 2); time.sleep(2.5); print('final psub_state', hex(P.sym32('psub_state')), flush=True)
        except Exception as e: print('disarm failed', e, flush=True)
        try: Q._cli('poke', 'addr=psub_on', 'hex=00')
        except Exception as e: print('psub_on reset failed', e, flush=True)
        try: hw.agent('play', 10, on=False)
        except Exception as e: print('play off failed', e, flush=True)
        if a.restore:
            try: Q._cli('--budget', '450', 'ensure_build', a.restore)
            except Exception as e: print('restore failed', e, flush=True)
        try: print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
        print('job seconds', round(time.time() - start, 1), flush=True)
    sys.exit(rc)


if __name__ == '__main__': main()
