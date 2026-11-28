#!/usr/bin/env python3
"""sweep_console.py - task 073: the console side of the SEAM tuning sweep (tools/aa_eval/seam_sweep.py), behind one small API:

  HwConsole   the real console through tools/hw.py (PC VM, run from mod/ under a lease: HW_OWNER / HW_TOKEN), reusing hwcap.py's
              setup / mode switch / assert_state / screenshot. New console-side symbols (telem, src/seam.c task 073) are reached by
              NAME: seam_drop (forced-drop canary), seam_fcr / seam_fcn (per-frame cost ring), seam_dropc.
  FakeConsole a deterministic stand-in for dry runs and tests: synth.py frames, an emulated SEAM (a blend toward the supersampled frame
              whose strength follows the knobs), forced drops, contrast-style instability, a cost ring, simulated BUG-040 locks.

LOW TRAFFIC (PM 11-11: BUG-040 locks cluster around heavy PC -> console command traffic, e.g. a `seam status` = ~60 single peeks):
every agent command HwConsole causes (hw.py's own included) goes through one counting wrapper (optional CMD_GAP, default zero) and is
counted (`cmds`: the driver stores it per item / take and with every lock). No polling loops: waits are computed from known durations
(K frames, the path's ticks) with at most a few bounded re-checks; counters are read as whole structs in batched windows (hw._peek_many),
once before and once after a take, the per-frame cost accumulates console-side (seam_fcr) and is read once; `seam status` / hwcap's SEAM
assert_state (which calls it) are never used; burst files are fetched without a directory listing per file.

Both raise Down (the console is gone: hard lock / latch -> the driver records the item and stops) and Fail (this item failed; the
driver records it and goes on). Every method is one step of the sweep; nothing here decides what to capture."""
import hashlib, json, math, os, shutil, struct, sys, time
from contextlib import contextmanager
try: import numpy as np            # (FakeConsole only: the HW run path is numpy-free so the hw bridge can run it on a bare Windows Python)
except ImportError: np = None
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


CMD_GAP = 0.0        # request/reply already paces the protocol; optional matrix override for diagnosis
DEFAULT_MAX_LOADS = 32  # finite batch limit after task 079's BUG-040 fixes
G0_BYTES = 40 * 4 + 256 * 144 * 2   # one gNN.raw (src/dev/burst.c G0: 40 u32 header + occ_zb 256 x 144 u16; g0_register.read_g0)


class Meter:
    def __init__(self): self.seconds = dict(capture=0.0, transfer=0.0, settle=0.0, gaps=0.0)

    @contextmanager
    def phase(self, name):
        t = time.monotonic(); g = self.seconds['gaps']
        try: yield
        finally: self.seconds[name] += max(0.0, time.monotonic() - t - (self.seconds['gaps'] - g))


class Down(Exception): pass          # console down (BUG-040 hard lock, latch set): stop, the owner power-cycles
class Fail(Exception): pass          # this item failed; the console is fine


def burst_files(meta):
    """Every raw file promised by burst.json, with its on-disk size (not ring padding)."""
    image_bytes = meta.get('pitch', meta['w'] * 4) * meta['h']
    for frame in meta['frames']:
        for key in ('hook', 'final', 'g0'):
            if frame.get(key): yield frame[key], G0_BYTES if key == 'g0' else image_bytes


def validate_burst_files(here, meta):
    """A successful transfer must leave every listed file intact before console cleanup."""
    for name, size in burst_files(meta):
        path = os.path.join(here, name)
        if not os.path.isfile(path): raise Fail('burst %s: missing listed file %s (want %d bytes)' % (here, name, size))
        actual = os.path.getsize(path)
        if actual != size: raise Fail('burst %s %s: %d bytes on disk, want %d' % (here, name, actual, size))


def encode_knob(name, value, floats=()):
    """'seam.X' -> ('seam_X', u32 hex little-endian; float bits when X is a float poke), 'poke.SYM' -> (SYM, hex as given)"""
    kind, _, k = name.partition('.')
    if kind == 'seam':
        if k in floats: u = struct.unpack('<I', struct.pack('<f', float(value)))[0]
        else: u = int(str(value), 0) if isinstance(value, str) else int(value)
        if not 0 <= u <= 0xFFFFFFFF: raise ValueError('%s = %s: not a u32' % (name, value))
        return 'seam_' + k, struct.pack('<I', u).hex()
    if kind == 'poke':
        hx = str(value).lower().replace('0x', '')
        bytes.fromhex(hx)
        return k, hx
    raise ValueError('knob %r: seam.<poke> or poke.<symbol>' % name)


def hrec(segments, name='seam_sweep path'):
    """an input recording for the console's playback (telem.c HREC: 64-byte header + one 24-byte sample per game tick {u32 tick, u16 sub,
    XINPUT_GAMEPAD: buttons u16, analog[8], lx ly rx ry s16}), as hw.py _hold_rec builds it. segments: [{ticks, lx, ly, rx, ry}]"""
    smp = []; t = 0
    for s in segments:
        pad = struct.pack('<H8s4h', 0, bytes(8), int(s.get('lx', 0)), int(s.get('ly', 0)), int(s.get('rx', 0)), int(s.get('ry', 0)))
        for _ in range(int(s['ticks'])): smp.append(struct.pack('<IH', t, 0) + pad); t += 1
    hdr = struct.pack('<6I32s2I', 0x43455248, 1, len(smp), 24, 0, 0, name.encode()[:31], 0, 0)
    return hdr + b''.join(smp)


def path_ticks(path): return sum(int(s['ticks']) for s in path['segments'])


# Halo's stick dead zone (input_update 0xE3980: 0x2328 per axis, then rescaled; docs/modules/dev.md, HW-verified
# : RX 2500..9000 gave exactly 0 yaw). A non-zero stick at or below it does NOTHING (task 099: the
# calib2 / calib3 crawl look 4000 / -1600 and the paths' rx 9000 never turned the camera). HW pan curve ():
# 9300 0.28, 9800 0.76, 10200 1.1, 10600 1.5, 11000 2.7 px / frame; one-read crawl step `look 9300 -9300 1` = 0.43 / 0.21 px.
DEADZONE = 9000


def dead_sticks(segments_or_look):
    """the stick values that are non-zero but inside the dead zone: [(where, axis, value)]"""
    bad = []
    for i, s in enumerate(segments_or_look):
        for ax in ('lx', 'ly', 'rx', 'ry'):
            v = int(s.get(ax, 0))
            if v and abs(v) <= DEADZONE: bad.append((i, ax, v))
    return bad


# ============================================================================================================== the real console
class HwConsole:
    kind = 'hw'

    def __init__(self, session, rel_root):
        """session: hwcap session name (its state.json / screenshots); rel_root: the sweep's output folder relative to the project
        root (Halo720Project), where the agent writes fetched files (e.g. mod/telemetry/seam_sweep/NAME)"""
        sys.path.insert(0, os.path.join(HERE, '..'))
        import hw, hwcap
        self.hw, self.cap = hw, hwcap
        hw.OWNER = os.environ.get('HW_OWNER'); hw.TOKEN = os.environ.get('HW_TOKEN')
        hwcap.use_session(session); hwcap.seed_session()
        self.rel_root = rel_root.rstrip('/'); self._addr = {}; self._gt = None
        self.floats = tuple(hw.SM_FLOATS)
        self.cmds = 0; self.gap = CMD_GAP; self._last = 0.0
        self.meter = Meter(); self._pending = {}; self._runs0 = None
        orig = hw._agent1
        def paced(cmd, *a, **k):                                   # every console command: paced and counted
            dt = time.time() - self._last
            if dt < self.gap:
                t = time.monotonic(); time.sleep(self.gap - dt)
                self.meter.seconds['gaps'] += time.monotonic() - t
            self.cmds += 1
            try: return orig(cmd, *a, **k)
            finally: self._last = time.time()
        hw._agent1 = paced

    def latched(self):
        return bool(self.hw.latched())

    # ---- plumbing -------------------------------------------------------------------------------------------------
    def _call(self, fn, *a, **k):
        hw = self.hw
        try: return fn(*a, **k)
        except hw.ConsoleDown as e: raise Down(str(e))
        except self.cap.AssertFail as e: raise Fail('assert: %s' % e)
        except (hw.HwError, OSError, ValueError, KeyError) as e:
            if isinstance(e, hw.NoReply) and not hw.latched():      # (BUG-040 11-11: a hard lock first shows as NoReply - ask once)
                try: hw.health()
                except hw.ConsoleDown as d: raise Down('%s (health: %s)' % (e, d))
                except Exception: pass
            if hw.latched(): raise Down('%s (latched: %s)' % (e, hw.latched().get('reason')))
            raise Fail('%s: %s' % (type(e).__name__, e)) from e

    def abs_path(self, rel): return self.hw._local(rel)[1]                 # mod/ = this checkout; refuses absolute / ..
    def local(self, *parts): return '/'.join([self.rel_root] + list(parts))

    def addr(self, sym):
        if sym not in self._addr: self._addr[sym] = self._call(self.hw._resolve, sym)[0]
        return self._addr[sym]

    def has(self, sym):
        try: self.addr(sym); return True
        except Fail: return False

    def build(self): return (self.hw.status().get('pong') or {}).get('build')
    def presents(self): return (self.hw.status().get('pong') or {}).get('presents') or 0
    def lease_ok(self):
        self._call(self.hw.need, 60)

    def u32s(self, sym, n): return list(struct.unpack('<%dI' % n, self._call(self.hw._peek, self.addr(sym), 4 * n)))

    # ---- session ----------------------------------------------------------------------------------------------------
    def setup(self):
        """720P direct, DYN / governor / stats off (hwcap it_setup: the user's values are kept for restore); returns notes"""
        r = self._call(self.cap.it_setup)
        slow = self._call(self.hw._u32, self.addr('g_slow_pm')) if self.has('g_slow_pm') else 0
        return {'setup': r.get('now'), 'slow_pm': slow}

    def restore(self, knobs_orig):
        for k, v in (knobs_orig or {}).items(): self.write_raw(k, v)
        if self.has('seam_drop'): self.write_raw('seam_drop', '00000000')
        if self.has('g_seam_force'): self._call(self.hw.poke, 'g_seam_force', '00')
        return self._call(self.cap.it_restore)

    def relaunch(self, tag, wait=150):
        """the agent's launch_net of D:\\dev.xbe, only at the configured load limit."""
        hw = self.hw
        self._call(hw.agent, 'launch_net', 30, name='dev.xbe')
        t0 = time.time()
        while time.time() - t0 < wait:
            time.sleep(5)
            try: p = hw.status().get('pong') or {}; age = hw.status().get('pong_age_s')
            except hw.HwError: continue
            if p.get('build') == tag and (age is not None and age < 5): break
        else: raise Fail('relaunch: no pong from %s within %d s' % (tag, wait))
        del hw._VPAD[:]
        self._prepared_scene = None; self._gt = None
        time.sleep(10)
        return {'build': tag, 'seconds': round(time.time() - t0)}

    # ---- scene ------------------------------------------------------------------------------------------------------
    def scene_record(self, name): return (self.hw._scenes() or {}).get(name) or {}

    def scene_loads(self, name, sc):
        """Count the actual map/core loads; reuse this state read in goto_scene."""
        st = self._call(self.hw.state, False)
        self._prepared_scene = (name, st)
        m = self.scene_record(name).get('map') or sc['map']
        return 1 if st.get('screen') == 'game' and st.get('map') == m else 2

    def goto_scene(self, name, sc, paused_load=False):
        """the scene's map at ITS difficulty (to_game only when another map runs: a load), scene-load (a load), deathless, paused.
        Returns (info, loads)"""
        hw = self.hw; self._gt = None
        prepared = getattr(self, '_prepared_scene', None); self._prepared_scene = None
        st = prepared[1] if prepared and prepared[0] == name else None
        # Shared with command jobs; also pauses before the recovery core-load.
        # task 164: scene_prepare enters via the menus from the ui map and makes the player deathless (restored on release)
        prep = self._call(hw.scene_prepare, name, sc, paused_load=paused_load, current_state=st, deathless=sc.get('deathless', True))
        m, dname, r, loads = prep['map'], prep['difficulty'], prep['load'], prep['loads']
        if not paused_load: time.sleep(2.0)
        self._call(hw.pause)
        if not paused_load: time.sleep(2.0)
        # Live knob settling will also supply the post-load render window.
        self._load_mark = self._call(hw.status) if paused_load else None
        pl = self.player()
        return {'map': m, 'difficulty': dname, 'load': {k: r.get(k) for k in ('error_to_expect', 'verified', 'seconds')}, 'player': pl}, loads

    def player(self):
        p = self._call(self.hw.player)
        return {k: p.get(k) for k in ('pos', 'yaw', 'pitch', 'health', 'shield', 'dead', 'ticks')}

    def reference_pose(self):
        """Cheap drift guard: two PC batches, no traversal of player/object tables; never cache these pointers across loads."""
        hw = self.hw
        reqs = [(hw.CAMERA, 12), (hw.PCONTROL, 4), (hw.GAME_TIME, 4), (hw.BSP, 2)]
        g = self._call(hw._peek_many, reqs, batch=True)
        ctrl = int.from_bytes(g[hw.PCONTROL], 'little'); gt = int.from_bytes(g[hw.GAME_TIME], 'little')
        if not ctrl or not gt: raise Fail('reference drift check: no camera / game time')
        v = self._call(hw._peek_many, [(ctrl + 0x1C, 8), (gt + 0xC, 16)], batch=True)
        if struct.unpack_from('<f', v[gt + 0xC], 12)[0] != 0.0: raise Fail('reference drift check: game is not paused')
        st = self._call(hw.status); pong = st.get('pong') or {}
        if st.get('pong_age_s') is None or st['pong_age_s'] >= 5 or not pong.get('build'):
            raise Fail('reference drift check: stale pong / unknown build')
        return {'camera': g[hw.CAMERA].hex(), 'angles': v[ctrl + 0x1C].hex(), 'bsp': g[hw.BSP].hex(),
                'time': v[gt + 0xC][:12].hex(), 'map': pong.get('map'), 'build': pong['build']}

    def save_scene(self, name):
        return self._call(self.hw.scene_save, name, overwrite=True)

    def calm_pose(self):
        """Decoded view after goto's post-load render wait; no mod counters or cached pointers.
        Keep reference_pose's strict byte guard unchanged for the other sweep jobs.
        Observer forward/up/FOV are the rendered orientation (the retail RE notes 2d), whereas
        burst yaw/pitch are player-control angles. Read both.
        """
        raw = self.reference_pose()  # also verifies speed == 0 and fresh build/map
        hw = self.hw
        view = self._call(hw._peek_many, [(hw.CAMERA + 0x20, 28)], batch=True)[hw.CAMERA + 0x20]
        player = self.player()
        forward, up, fov = struct.unpack('<3f', view[:12]), struct.unpack('<3f', view[12:24]), struct.unpack('<f', view[24:])[0]
        times = struct.unpack('<3I', bytes.fromhex(raw['time']))
        yaw, pitch = struct.unpack('<2f', bytes.fromhex(raw['angles']))
        return {'camera': list(struct.unpack('<3f', bytes.fromhex(raw['camera']))),
                'forward': list(forward), 'up': list(up), 'fov': fov,
                'player': player.get('pos'), 'yaw': yaw, 'pitch': pitch,
                'map': raw['map'], 'build': raw['build'], 'bsp': int.from_bytes(bytes.fromhex(raw['bsp']), 'little'),
                'tick': times[0], 'timer_words': list(times[1:])}

    def load_scene(self, name, sc):
        # Reuse the map/difficulty, core-copy/load, deathless and pause checks.
        return self.goto_scene(name, sc, paused_load=True)

    def wait_scene_loaded(self, want_map, frames=60, tries=3):
        """Paused rendering must advance after the load, with a fresh pong from the expected map.
        Bounded reads of the agent's pong cache; no extra console polling commands."""
        baseline = getattr(self, '_load_mark', None); self._load_mark = None
        st = baseline or self._call(self.hw.status); p0 = st.get('pong') or {}
        age = st.get('pong_age_s')
        start = p0.get('presents') if p0.get('map') == want_map and age is not None and age < 5 else None
        advanced = 0
        for i in range(tries):
            if i or baseline is None: time.sleep((frames / 30.0) * (i + 1))
            st = self._call(self.hw.status); p = st.get('pong') or {}; age = st.get('pong_age_s')
            present = p.get('presents')
            if p.get('map') != want_map or age is None or age >= 5 or present is None:
                start = None; advanced = 0; continue
            if start is None or present < start: start = present
            advanced = present - start
            if advanced >= frames:
                return {'map': want_map, 'frames': advanced, 'required_frames': frames, 'reads': i + 2}
        raise Fail('live core-load did not settle: want map %s and %d frames; last pong %s (age %s), frames %d'
                   % (want_map, frames, p.get('map'), age, advanced))

    def pause(self): return self._call(self.hw.pause)
    def resume(self): return self._call(self.hw.resume)

    def look(self, rx, ry, frames):
        """one stop-motion step: resume, the look stick for `frames` reads, pause (hwcap it_step's sequence)"""
        self.resume(); time.sleep(0.5)
        self._call(self.hw.look, rx, ry, frames)
        self.pause(); time.sleep(1.0)
        return self.player()

    # ---- modes and knobs --------------------------------------------------------------------------------------------
    def mode(self, m):
        """'ss4' / 'noaa' (the AA menu, hwcap.switch + assert_state) or 'seam' (menu SEAM, then the telem override on)"""
        if m == 'seam':                                             # (no hwcap.assert_state('seam'): it calls seam status, ~60 peeks; settle() checks)
            self._call(self.cap.switch, 'seam', settle=False)
            if self.has('g_seam_force'): self._call(self.hw.seam_onoff, True)
        else:
            self._call(self.cap.switch, m); self._call(self.cap.assert_state, m)

    def seam_lines(self, on):
        """inside the SEAM mode: the override off (the no-AA frame of THIS pipeline: the hook capture, no lines) or on"""
        self._call(self.hw.seam_onoff, bool(on))

    def write_raw(self, sym, hx): self._call(self.hw.poke, sym, hx)

    def read_raw(self, sym, n=4): return self._call(self.hw._peek, self.addr(sym), n).hex()

    def set_knobs(self, knobs):
        """write every knob; returns the symbols missing on this build (the config is then unsupported: not written at all)"""
        enc = []
        for k, v in knobs.items():
            sym, hx = encode_knob(k.lstrip('?'), v, self.floats)
            if not self.has(sym):
                if k.startswith('?'): continue                     # (optional: this build has no such knob)
                return [sym]
            enc.append((sym, hx))
        a = self.addr('seam_st')
        old = self._call(self.hw.poke_many, enc, checks=[(a, 4)])
        self._runs0 = struct.unpack('<I', old[a])[0]
        self._pending = {self.addr(sym): bytes.fromhex(hx) for sym, hx in enc}
        return []

    def settle(self, wait=3.0, tries=3, lines=True):
        """SEAM drawing a fully grown set: after a fixed wait, ONE batched read of seam_st runs + seam_bst need (runs advanced, need 0);
        at most `tries` reads in all (no polling loop)"""
        hw = self.hw; ib = list(hw.SM_BST).index('need')
        a_st, a_b = self.addr('seam_st'), self.addr('seam_bst')
        pending = self._pending
        reqs = [(a_st, 4), (a_b + 4 * ib, 4)] + [(a, len(d)) for a, d in pending.items()]
        # Check direct back-buffer rendering as well as the written config. No seam status single peeks.
        row = a_st + 4 * list(hw.SM_ST).index('row'); reqs.append((row, 4))
        r0 = self._runs0
        if r0 is None: r0 = self.u32s('seam_st', 1)[0]
        with self.meter.phase('settle'):
            for i in range(tries):
                # Three seconds allows the bounded edge builder AND 068's 30-frame hold to converge.
                time.sleep(wait * (i + 1))
                g = self._call(hw._peek_many, reqs, batch=True)
                for a, d in pending.items():
                    if g[a] != d: raise Fail('knob readback at %x: %s want %s' % (a, g[a].hex(), d.hex()))
                runs = struct.unpack('<I', g[a_st])[0]; need = struct.unpack('<I', g[a_b + 4 * ib])[0]
                advanced = (runs - r0) & 0xFFFFFFFF
                if (not lines or 0 < advanced < 0x80000000 and need == 0) and struct.unpack('<I', g[row])[0] == 1:
                    self._pending = {}; self._runs0 = runs
                    return {'runs': (runs - r0) & 0xFFFFFFFF, 'need': need, 'reads': i + 1}
        raise Fail('SEAM did not settle (runs +%d, need %d after %d reads)' % (runs - r0, need, tries + 1))

    # ---- captures ---------------------------------------------------------------------------------------------------
    def shot(self, scene, tag):
        """full 1280x720 screenshot (front buffer, post-HUD) -> PNG; returns its absolute path"""
        r = self._call(self.cap.shoot, scene, tag, 'static', meter=self.meter)
        return os.path.join(self.cap.root(), r['png'])

    def _trigger(self, k):
        """TRIGGER without hw.py's 0.5 s status polling: wait the known duration (K frames + ~2K + 3 Presents of writing, at >= 20 fps),
        then one status read; at most 3 more, spaced"""
        hw = self.hw
        self._call(hw.burst_trigger, False)
        time.sleep((3 * k + 6) / 20.0 + 1.0)
        for i in range(4):
            st = self._call(hw._burst_st)
            if st['state_name'] in ('done', 'error'): break
            time.sleep(2.0 + 2 * i)
        if st['state_name'] != 'done': raise Fail('burst: state %s after the trigger (%s)' % (st['state_name'], st.get('error')))
        return st

    def _burst_fetch_rm(self, st, rel):
        """burst.json (one listed get), then every frame file by its known size (no listing per file: hw.get lists the folder first), rm"""
        hw = self.hw; n = st['dir']; d = 'burst\\%04d' % n
        shutil.rmtree(self.abs_path(rel), ignore_errors=True)    # (frames of an earlier attempt of this item (a lock mid-fetch, a retry in a later epoch) are
                                                                  #  never reused under the new burst.json: they are other frames)
        self._call(hw.get, d + '\\burst.json', rel + '/burst.json', True)
        here = self.abs_path(rel)
        with open(os.path.join(here, 'burst.json')) as f: j = json.load(f)
        for nm, size in burst_files(j):
            loc = os.path.join(here, nm)
            if os.path.isfile(loc) and os.path.getsize(loc) == size: continue
            r = self._call(hw.agent, 'get', 15 + size / 1024.0 / hw.GET_KBS, io_s=size / 1048576.0 * hw.MOUNT_S_PER_MB, name=d + '\\' + nm, local=rel + '/' + nm)
            if r.get('bytes') != size: raise Fail('burst %04d %s: %s bytes, want %d' % (n, nm, r.get('bytes'), size))
        validate_burst_files(here, j)
        try: self._call(hw.burst_rm, n)
        except Fail: pass                                        # (D: space only: the next rm / the owner cleans up)
        return here

    def still(self, rel, crop, k=2, src='hook'):
        """k consecutive frames of the PAUSED scene from src (hook pre-HUD or final post-HUD, optionally G0)
        -> the folder containing burst.json and all its listed raw files."""
        hw = self.hw
        with self.meter.phase('capture'):
            self._call(hw.burst_arm, k, crop, 1, src)
            st = self._trigger(k)
        with self.meter.phase('transfer'): return self._burst_fetch_rm(st, rel)

    def counters(self):
        """the SEAM counter blocks (few batched peeks): st, rigid, skin, cst (068 builds), sbs (078 builds), dropc, fcn"""
        hw = self.hw
        blocks = [('st', 'seam_st', hw.SM_ST), ('rigid', 'seam_rst', hw.SM_RST), ('skin', 'seam_kst', hw.SM_KST)]
        if getattr(hw, 'SM_CST', None) and self.has('seam_cst'): blocks.append(('cst', 'seam_cst', hw.SM_CST))
        if getattr(hw, 'SM_SBS', None) and self.has('seam_sbs'): blocks.append(('sbs', 'seam_sbs', hw.SM_SBS))   # task 078: the GEAA BUDGET
        reqs = [(self.addr(sym), 4 * len(names)) for _, sym, names in blocks]
        extra = [s for s in ('seam_dropc', 'seam_fcn', 'gown_chk') if self.has(s)]
        reqs += [(self.addr(s), 8 if s == 'seam_fcn' else 4) for s in extra]
        got = self._call(hw._peek_many, reqs, batch=True)
        out = {}
        for nm, sym, names in blocks:
            b = got[self.addr(sym)]; out[nm] = dict(zip(names, struct.unpack('<%dI' % len(names), b)))
        if 'seam_dropc' in extra: out['dropc'] = struct.unpack('<I', got[self.addr('seam_dropc')])[0]
        if 'seam_fcn' in extra: out['fcn'] = list(struct.unpack('<2I', got[self.addr('seam_fcn')]))
        if 'gown_chk' in extra: out['gown_chk'] = struct.unpack('<I', got[self.addr('gown_chk')])[0]
        return out

    def cost_ring(self):
        if not self.has('seam_fcr'): return None
        return list(struct.unpack('<512H', self._call(self.hw._peek, self.addr('seam_fcr'), 1024)))

    def tick(self):
        hw = self.hw
        if not self._gt: self._gt = self._call(hw._u32, hw.GAME_TIME)           # (the game-time globals: fixed while a map runs; reset at goto)
        return self._call(hw._u32, self._gt + 0xC) if self._gt else None

    def upload_path(self, name, data):
        """the path recording -> D:\\<name> (once per scene; overwritten)"""
        hw = self.hw; rel = self.local('paths', name)
        here = self.abs_path(rel); os.makedirs(os.path.dirname(here), exist_ok=True)
        with open(here, 'wb') as f: f.write(data)
        self._call(hw.agent, 'upload', 30, local=rel, name=name)
        return {'name': name, 'bytes': len(data)}

    def resume_fast(self):
        """game_speed 1.0 in ONE write, no verify (task 099: hw.resume watches the pongs for up to SPEED_VERIFY_S = 6 s, so the live take's
        tick read came ~150 ticks into the path and every burst missed its trigger tick 60). The caller checks the ticks advanced."""
        hw = self.hw
        self._call(hw.poke, hw._speed_addr(), struct.pack('<f', 1.0).hex(), verify=False)

    def live_run(self, rel, path_name, ticks, trigger, k, crop, deadline_s=120.0, lead=0.0, src='hook'):
        """one live take from the paused start: arm a burst, start the playback (it waits at its first sample while paused), resume (one
        game_speed write), ONE tick read, sleep until start + trigger - lead ticks (30 / s; lead = the measured trigger latency in ticks, the
        driver's running median), trigger, sleep out the rest of the path, pause. No polling.
        Returns (burst folder, info): info t0, el_resume (path ticks at the first read after resume), sent_at (estimated path tick the trigger
        was sent at), burst_tick0 / burst_tick1 (the burst's real first / last frame, path ticks, from burst.json), end_at.
        src: the burst source (hw.BURST_SRC; task 123 takes 'hook+g0' for the per-frame occ depth)."""
        hw = self.hw; info = {}; st = None
        meter = getattr(self, 'meter', Meter()); start = time.monotonic(); gap0 = meter.seconds['gaps']
        self._call(hw._vpad, 0)
        self._call(hw.burst_arm, k, crop, 1, src)
        t0 = self.tick(); info['t0'] = t0
        try:
            r = self._call(hw.agent, 'play', 10, file=path_name)
            # the reply is the agent's status; the console starts the playback at its next input poll, so read the pong a few times
            # (hw.move does the same: its own pong may be lost). status.json is rewritten every second.
            tp = time.time()
            while not (r or {}).get('play_on') and not (r or {}).get('play_n') and time.time() - tp < 3.0:
                time.sleep(0.4); r = hw.status().get('pong') or {}
            if not (r or {}).get('play_on') and not (r or {}).get('play_n'):
                raise Fail('playback did not start (file %s missing on D:, or no input poll while paused?): %s'
                           % (path_name, {k: (r or {}).get(k) for k in ('play_on', 'play_n', 'play_idx', 'map', 'build')}))
            self.resume_fast(); t = self.tick(); tw = time.time()
            el = (t - t0) if t is not None and t0 is not None else 0
            info['el_resume'] = el; info['lead'] = round(float(lead), 1)
            if t is not None and t0 is not None and el <= 0: raise Fail('resume: the ticks did not advance (game_speed write not taken?)')
            time.sleep(max(0.0, (trigger - lead - el) / 30.0))
            info['sent_at'] = round(el + (time.time() - tw) * 30.0, 1)    # (the old trigger_est was read AFTER the trigger's ~4 s wait)
            st = self._trigger(k)
            time.sleep(max(0.0, (ticks + 3 - el) / 30.0 - (time.time() - tw)))
        finally:
            try: self.pause()
            except Fail: pass
            if st is None:
                try: self._call(hw.burst_cancel)
                except Fail: pass
        t1 = self.tick(); info['end_at'] = (t1 - t0) if t1 is not None and t0 is not None else None
        meter.seconds['capture'] += max(0.0, time.monotonic() - start - (meter.seconds['gaps'] - gap0))
        with meter.phase('transfer'): d = self._burst_fetch_rm(st, rel)
        info.update(burst_ticks(d, t0))
        return d, info


def burst_ticks(d, t0):
    """the burst's real first / last frame tick relative to the path start (burst.json), {} when unknown"""
    try: fr = json.load(open(os.path.join(d, 'burst.json')))['frames']
    except (OSError, ValueError, KeyError): return {}
    tk = [f.get('tick') for f in fr if f.get('tick') is not None]
    if not tk or t0 is None: return {}
    return {'burst_tick0': tk[0] - t0, 'burst_tick1': tk[-1] - t0}


# ============================================================================================================== the fake console
LIVE_SCALE = 2667.0      # (fake only) live-path pan: rx 10200 -> 0.45 px / tick, the rate the fake's temporal-metric tests were tuned on (HW: 1.1)


class FakeConsole:
    """deterministic console model for dry runs (no hardware). Frames: synth.py's scene panned by the pose; SEAM output = no-AA blended toward
    the supersampled frame by a quality alpha from the knobs; seam.drop / seam.ctr make lines vanish for frames; a mover seeded by
    restored world time is the 'AI'. Cost ring from a simple model of the knobs. lock_after = n: the n-th live take raises Down once
    (a BUG-040 lock), then the console is 'power-cycled' (the next instance works)."""
    kind = 'fake'
    W, H = 448, 240

    def __init__(self, root, lock_after=None, lock_file=None):
        import synth
        self.synth = synth; self.root = root
        self.knobs = {}; self.paused = True; self.lines = True; self.m = 'noaa'
        self.pose = [0.0, 0.0]; self.ticks = 1000; self.scene = None; self.takes = 0; self.loads = 0
        self.lock_after = lock_after; self.lock_file = lock_file or os.path.join(root, 'fake_lock_done')
        self.fcn = [0, 0]; self.fcr = [0] * 512; self.dropc = 0; self.st = {'runs': 0, 'lines_sum': 0}; self.flips = 0; self.recs = 0
        self._cache = {}; self.cmds = 0
        self.meter = Meter(); self.gap = CMD_GAP
        self.saved_scenes = {}
        self.floats = ('sigma', 'kov', 'px', 'py', 'kb', 'ko', 'k3', 'k3th', 'loda', 'lodb', 'lodl', 'tca')
        self.missing = {'seam_nosuch'}
        # task 099 failure models (off = a correct console): burst_skips_seam = pre-099 builds (seam_post skipped while a burst captured:
        # every capture is no-AA, sk_busy counts the burst frames); trigger_latency = ticks between the trigger send and the burst's first
        # frame (HW calib3: the burst landed 90-145 ticks late with the verified resume)
        self.burst_skips_seam = False; self.trigger_latency = 0; self.sk_busy = 0

    def abs_path(self, rel): return os.path.join(self.root, rel)
    def local(self, *parts): return '/'.join(parts)
    def has(self, sym): return sym not in self.missing
    def latched(self): return False
    def _c(self, n): self.cmds += n                    # (the fake counts what the real console would be sent, roughly)
    def build(self): return 'fake-telem'
    def presents(self): return 1
    def lease_ok(self): return True
    def setup(self): return {'setup': 'fake', 'slow_pm': 0}
    def restore(self, knobs_orig): self.knobs = {}; return {}
    def relaunch(self, tag, wait=150): self.loads = 0; self._map = None; return {'build': tag}
    def scene_record(self, name): return {}

    def scene_loads(self, name, sc): return 1 if getattr(self, '_map', None) == sc['map'] else 2

    def goto_scene(self, name, sc):
        loads = self.scene_loads(name, sc); self._map = sc['map']
        self.scene = name; h = int(hashlib.md5(name.encode()).hexdigest()[:6], 16)
        self.pose = [(h % 37) * 0.13, (h % 11) * 0.07]; self.start = list(self.pose); self.paused = True
        return {'map': sc.get('map'), 'difficulty': sc.get('difficulty'), 'player': self.player()}, loads

    def save_scene(self, name):
        self._c(8); self.saved_scenes[name] = (self.scene, list(self.pose), self.ticks)
        return {'scene': name}

    def load_scene(self, name, sc):
        loads = self.scene_loads(name, sc); self._map = sc['map']
        self._c(8); self.scene, pose, self.ticks = self.saved_scenes[name]
        self.pose = list(pose); self.paused = True
        return {'map': sc['map'], 'player': self.player()}, loads

    def wait_scene_loaded(self, want_map, frames=60, tries=3):
        return {'map': want_map, 'frames': frames, 'required_frames': frames, 'reads': 2}

    def player(self): return {'pos': [round(self.pose[0], 4), round(self.pose[1], 4), 0.0], 'yaw': -self.pose[0] / 806.0, 'pitch': -self.pose[1] / 806.0,
                              'health': 1.0, 'dead': False, 'ticks': self.ticks}
    def reference_pose(self):
        self._c(2)
        if not self.paused: raise Fail('reference drift check: game is not paused')
        return {'pose': list(self.pose), 'ticks': self.ticks, 'scene': self.scene, 'build': self.build()}
    def pause(self): self.paused = True
    def resume(self): self.paused = False

    @staticmethod
    def stick(v, scale=1100.0):
        """px / read of a look stick (lx: the strafe's pan) through Halo's dead zone, after the HW curve ((|v| - 9000) / 1100 px / frame)"""
        a = abs(int(v))
        return 0.0 if a <= DEADZONE else math.copysign((a - DEADZONE) / scale, v)

    def look(self, rx, ry, frames):
        self.pose[0] += self.stick(rx) * frames; self.pose[1] -= self.stick(ry) * frames
        return self.player()

    def mode(self, m): self.m = m; self.lines = True
    def seam_lines(self, on): self.lines = bool(on)
    def write_raw(self, sym, hx): self.knobs[sym] = hx
    def read_raw(self, sym, n=4): return self.knobs.get(sym, '00' * n)

    def set_knobs(self, knobs):
        enc = []
        for k, v in knobs.items():
            sym, hx = encode_knob(k.lstrip('?'), v, self.floats)
            if not self.has(sym):
                if k.startswith('?'): continue                     # (optional: this build has no such knob)
                return [sym]
            enc.append((sym, hx))
        for sym, hx in enc: self.knobs[sym] = hx
        self._c(len(enc) + 1); return []

    def settle(self, wait=3.0, tries=3, lines=True): self._c(1); return {'runs': 8, 'need': 0, 'reads': 1}

    def _kv(self, k, default=0.0):
        hx = self.knobs.get('seam_' + k)
        if hx is None: return default
        u = struct.unpack('<I', bytes.fromhex(hx))[0]
        return struct.unpack('<f', struct.pack('<I', u))[0] if k in self.floats else u

    def _alpha(self, tick, region=False):
        """SEAM quality of this frame (and for the contrast-instability region)"""
        if self.m != 'seam' or not self.lines or not (int(self._kv('src', 15)) & 1): return 0.0
        if self.burst_skips_seam and getattr(self, '_in_burst', False): return 0.0
        lodl, sigma = self._kv('lodl', 0.0), self._kv('sigma', 0.0)
        a = max(0.0, min(1.0, 0.7 - 0.12 * min(lodl, 3.0) - 0.8 * abs(sigma - 0.1) * (sigma > 0)))
        d = int(self._kv('drop', 0))
        if d & 255 and tick % (d & 255) < ((d >> 8 & 15) or 1): return 0.0
        c = int(self._kv('ctr', 0))
        if region and not (c & 1) and 'seam_ctr' in self.knobs and (int(hashlib.md5(b'%d %d' % (tick, c)).hexdigest()[:4], 16) % 100) < 12: return 0.0
        return a

    def _render(self, sx, sy, tick, mover=None):
        key = (round(sx, 4), round(sy, 4))
        if key not in self._cache:
            if len(self._cache) > 400: self._cache.clear()
            self._cache[key] = self.synth.frame(sx, sy, self.W, self.H, 4, tex_f=0.3)
        noaa, ref = self._cache[key]
        if self.m == 'ss4': img = ref.copy()
        else:
            # SEAM changes edge pixels only: the blend weight is a smooth edge mask (where no-AA and SS differ, blurred), so a moving edge
            # gets no band-boundary flicker of its own
            if key + ('w',) not in self._cache:
                import cv2
                d = np.abs(ref - noaa).max(axis=2); self._cache[key + ('w',)] = np.clip(cv2.GaussianBlur(d, (0, 0), 1.0) / 0.02, 0, 1)[..., None]
            wm = self._cache[key + ('w',)]
            a = self._alpha(tick); img = noaa + a * wm * (ref - noaa)
            ar = self._alpha(tick, region=True)
            if ar != a:                                            # (the 'contrast-penalised' object: the third polygon's area)
                img[110:215, 325:435] = (noaa + ar * wm * (ref - noaa))[110:215, 325:435]
            if int(self._kv('dbg', 0)) == 1:                       # task 099: seam_dbg 1 = the lines solid magenta on the no-AA scene, no blend
                on = (a * wm[..., 0]) > 0.25
                if ar != a: on[110:215, 325:435] = (ar * wm[..., 0])[110:215, 325:435] > 0.25
                img = noaa.copy(); img[on] = (1.0, 0.0, 1.0)
        if mover is not None:                                      # (the 'AI': a 12 px square at sub-pixel positions, area-sampled edges as SEAM
            mx, my = mover[0] % (self.W - 20), mover[1] % (self.H - 20)   #  would give a skinned model; restored with the world state)
            yy, xx = np.mgrid[0:self.H, 0:self.W].astype(np.float32) + 0.5
            cov = np.clip(np.minimum(np.minimum(xx - mx, mx + 12 - xx), np.minimum(yy - my, my + 12 - yy)) + 0.5, 0, 1)[..., None]
            img = img * (1 - cov) + 0.15 * cov
        return np.clip(img, 0, 1).astype(np.float32)

    def _cost(self, tick):
        a = self._alpha(tick); lodl = self._kv('lodl', 0.0); c = int(self._kv('ctr', 0))
        j = (int(hashlib.md5(b'%d' % tick).hexdigest()[:2], 16) - 128) / 128.0
        cpu = 700 + 1100 * a - 180 * min(lodl, 2.0) + 60 * j + (2500 if tick % 97 == 0 else 0)
        gpu = 300 + 500 * a + (150 if 'seam_ctr' in self.knobs and not c & 1 else 0) + 30 * j
        return int(max(cpu, 1)), int(max(gpu, 1))

    def _frame_book(self, tick):
        if self.m != 'seam': return
        if self.burst_skips_seam and getattr(self, '_in_burst', False): self.sk_busy += 1; return
        cpu, gpu = self._cost(tick)
        self.fcr[self.fcn[0] & 255] = cpu; self.fcr[256 + (self.fcn[1] & 255)] = gpu; self.fcn[0] += 1; self.fcn[1] += 1
        self.st['runs'] += 1; self.st['lines_sum'] += int(2000 * self._alpha(tick)); self.recs += 10
        d = int(self._kv('drop', 0))
        if d & 255 and tick % (d & 255) < ((d >> 8 & 15) or 1): self.dropc += 1
        if self._alpha(tick, True) != self._alpha(tick): self.flips += 1

    def _write_burst(self, rel, frames, meta):
        d = self.abs_path(rel); os.makedirs(d, exist_ok=True)
        js = {'w': self.W, 'h': self.H, 'pitch': self.W * 4, 'frames': []}
        for i, (f, m) in enumerate(zip(frames, meta)):
            b = np.clip(f * 255 + 0.5, 0, 255).astype(np.uint8)[..., ::-1]
            raw = np.concatenate([b, np.full(b.shape[:2] + (1,), 255, np.uint8)], 2)
            nm = 'h%02d.raw' % i; raw.tofile(os.path.join(d, nm))
            js['frames'].append(dict(m, hook=nm, x=0, y=0, rw=1280, rh=720))
        with open(os.path.join(d, 'burst.json'), 'w') as f: json.dump(js, f)
        return d

    def shot(self, scene, tag):
        from PIL import Image
        p = os.path.join(self.root, 'shots', scene, tag + '.png'); os.makedirs(os.path.dirname(p), exist_ok=True)
        img = self._render(self.pose[0], self.pose[1], self.ticks)
        Image.fromarray(np.clip(img * 255 + 0.5, 0, 255).astype(np.uint8)).save(p)
        return p

    def still(self, rel, crop, k=2):
        self._c(26 + k); fr = []; meta = []
        self._in_burst = True
        for i in range(k):
            self._frame_book(self.ticks); fr.append(self._render(self.pose[0], self.pose[1], self.ticks))
            meta.append({'present': i, 'tick': self.ticks, 'yaw': -self.pose[0] / 806.0, 'pitch': -self.pose[1] / 806.0})
        self._in_burst = False
        return self._write_burst(rel, fr, meta)

    def counters(self):
        self._c(1)
        return {'st': dict(self.st, sk_busy=self.sk_busy), 'rigid': {'rec': self.recs, 'shed': 0, 'evict': 0, 'swait': 0}, 'skin': {'rec': 0},
                'cst': {'rec': self.recs, 'flip': self.flips, 'pen': self.flips, 'evc': 0}, 'dropc': self.dropc, 'fcn': list(self.fcn),
                'gown_chk': struct.unpack('<I', bytes.fromhex(self.knobs.get('gown_chk', '00000000')))[0]}

    def cost_ring(self): self._c(1); return list(self.fcr)
    def tick(self): return self.ticks

    def upload_path(self, name, data):
        os.makedirs(os.path.join(self.root, 'fake_D'), exist_ok=True)          # (like D:\ it outlives a relaunch / power cycle)
        with open(os.path.join(self.root, 'fake_D', name), 'wb') as f: f.write(data)
        self._c(1); return {'name': name, 'bytes': len(data)}

    def live_run(self, rel, path_name, ticks, trigger, k, crop, deadline_s=120.0, lead=0.0, src='hook'):
        self.takes += 1; self._c(14 + k)
        if self.lock_after and self.takes >= self.lock_after and not os.path.exists(self.lock_file):
            open(self.lock_file, 'w').write('locked once\n')
            raise Down('fake BUG-040 hard lock at live take %d' % self.takes)
        data = open(os.path.join(self.root, 'fake_D', path_name), 'rb').read(); n = struct.unpack_from('<I', data, 8)[0]
        smp = [struct.unpack_from('<IH2x8x4h', data, 64 + 24 * i) for i in range(n)]
        rng = np.random.RandomState(int(self.ticks) % 1000)                # restored world state, identical movers and trigger timing per take
        jitter = int(rng.randint(0, 3))                                         # (the trigger lands a frame or two late, as over the network)
        sent = max(0, int(round(trigger - lead)))
        start = sent + int(self.trigger_latency) + jitter                       # (the burst's first frame, path ticks)
        mover = [rng.uniform(40, 380), rng.uniform(40, 200)]; mv = rng.uniform(-3, 3, 2)
        x, y = self.pose; t0 = self.ticks; fr, meta = [], []
        for t in range(ticks + 3):
            lx, ly, rx, ry = smp[min(t, n - 1)][2:6]
            x += self.stick(rx, LIVE_SCALE) + self.stick(lx, 33000.0); y -= self.stick(ry, LIVE_SCALE)
            mover = [mover[0] + mv[0], mover[1] + mv[1]]
            tick = t0 + t
            if start <= t < start + k:
                self._in_burst = True
                self._frame_book(tick); fr.append(self._render(x, y, tick, mover))
                meta.append({'present': t, 'tick': tick, 'yaw': -x / 806.0, 'pitch': -y / 806.0})
                self._in_burst = False
            elif self.m == 'seam': self._frame_book(tick)
        self.ticks += ticks + 3
        self.pose = [x, y]
        d = self._write_burst(rel, fr, meta)
        info = {'t0': t0, 'trigger_at': start, 'sent_at': sent, 'lead': round(float(lead), 1), 'el_resume': 0, 'end_at': ticks + 3}
        info.update(burst_ticks(d, t0))
        return d, info
