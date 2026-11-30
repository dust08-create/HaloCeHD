#!/usr/bin/env python3
"""probe_job.py - task 208: try a planned console sequence BY HAND (as a short job) before it is automated. Runs a STEP LIST on the console and saves a
screenshot after each `shot:` step, so the PM (or an agent's reviewer) LOOKS at the pictures before a real job is written or queued. Why: the first scope-zoom
run (a30) found only after a 20 min job + analysis that the spawn has the assault rifle in hand (a weapon swap Y is needed) and that the visual check compared
two different game moments; one look at two screenshots would have shown both. A hw-bridge job (holds the pm lease); tools only, no mod code, built on the rig of
edgeaa_job / scope_zoom_job (JobRig, scene load, press input, pause, shot, restore in finally, lease release = the virtual pad is handed back).

  python3 tools/measure/probe_job.py BUILD --steps "STEP;STEP;..." [--tag NAME] [--budget 300] [--scene-map a30] [--difficulty normal] [--freeze-shots]
        [--no-stats] [--control-timeout 180] [--control-wait 5] [--max-loads 32] [--dry-run]
  python3 tools\\measure\\probe_job.py --help      (starts under the PC's Python 3.13; numpy / Pillow are only needed for the PNG + contact sheet)

STEP GRAMMAR (steps are separated by ';', a step is NAME or NAME:ARGS; run in order; the first step that fails stops the list, the restore runs, rc 1):
  map:MAP[,DIFFICULTY]       a FRESH level (hw.to_game fresh), waits until the player has control (in game, no cutscene, input enabled, ticks advancing), then pauses
  load:SCENE                 a saved scene (core-load, deathless, paused, like every measure job); --scene-map / --difficulty say the map if the scene record has none
  press:BUTTON[,SECONDS]     hold a button (or A+B) for SECONDS (default 0.2) then release; A B X Y LT RT LB (= BLACK) RB (= WHITE) BLACK WHITE R3 L3 START BACK
                             and the d-pad: UP DOWN LEFT RIGHT (also DPAD_UP ... or DPADUP). Runs the game if it is paused (see RUNNING below)
  stick:L|R,X,Y,SECONDS      hold a stick: X, Y in -1..1 (fractions of full deflection; a value with |v| > 1 is raw counts, max 32767) for SECONDS; keep it out of the
                             dead zone (about 0.25); runs the game if it is paused
  wait:SECONDS               let console time pass (the game runs if it is paused: use `pause` or `ticks` to freeze again)
  ticks:N                    advance exactly N game ticks, then pause (tick-exact: needs g_b42_stop_tick in the build); ticks are 30 / s
  pause | resume             game_speed 0 / 1.0
  shot:NAME                  a screenshot -> shots/NN_NAME.png (NN = the step number); with --freeze-shots the game is paused for the shot and resumed after
  peek:ADDR,LEN              hex dump of LEN (<= 4096) bytes at ADDR (hex 0x.. / decimal / a symbol of the build), written into the log, summary.txt and steps.json
  sym:NAME                   read a symbol (u32: hex, decimal, float) of a TELEM build; a symbol the build does not have FAILS the step (a probe wants to know)
RUNNING. A scene / map load leaves the game PAUSED. press / stick / wait / ticks need it running: they resume it themselves (steps.json says `resumed`), and the game then
  keeps running until a `pause` or `ticks` step; a shot of a running game is a moving frame (--freeze-shots: pause, shot, resume). At the end the game is paused again.

OUTPUT telemetry/probe/<tag>_<time>/: steps.json (per step: ok / error, tick, `facts` = g_res_cur + map + tick read AFTER the step, seconds, shot / dump / value),
  shots/NN_NAME.png, sheet.png (ALL shots in ONE row, scaled to <= 1900 px wide, the step number + name burned in: LOOK AT THIS ONE IMAGE), summary.txt. Paths in the json use '/'.
  The stats overlay is left as it is by default (it shows the build + tick, useful in a probe); --no-stats pokes set_stats 0 when the build has it (restored at the end).
EXIT 0 = every step ran; 1 = a step failed / the budget ran out (restored); 2 = usage / setup error; 3 = console down (power-cycle + console-up).
BUDGET --budget (default 300 s): no step starts after it; the restore and the lease release always run.

EXAMPLES (job lines)
  scope zoom, a30 spawn: is the pistol in hand (Y = weapon swap), does R3 zoom?
    {"owner":"pm","script":"tools/measure/probe_job.py","args":["BUILD","--steps","load:zoom_a30;shot:spawn;press:Y;wait:1.0;shot:after_y;press:R3;wait:0.5;shot:zoom","--tag","zoom"]}
  visual check: do two runs of battle1 land on the same picture at tick 45 and tick 200?
    {"owner":"pm","script":"tools/measure/probe_job.py","args":["BUILD","--steps","load:battle1;ticks:45;shot:a45;ticks:155;shot:a200;load:battle1;ticks:45;shot:b45;ticks:155;shot:b200","--tag","same_picture"]}
"""
import argparse, json, os, re, shutil, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in ('tools', os.path.join('tools', 'aa_eval'), os.path.join('tools', 'measure')): sys.path.insert(0, os.path.join(MOD, _p))

SHEET_W, GAP, LABEL_H = 1900, 4, 18
HZ = 30.0                                                   # controller reads / game ticks per second (hw.press: secs = frames / 30)
BTN_ALIAS = {'LB': 'BLACK', 'RB': 'WHITE', 'DPAD_UP': 'UP', 'DPAD_DOWN': 'DOWN', 'DPAD_LEFT': 'LEFT', 'DPAD_RIGHT': 'RIGHT',
             'DPADUP': 'UP', 'DPADDOWN': 'DOWN', 'DPADLEFT': 'LEFT', 'DPADRIGHT': 'RIGHT'}
BTN_OK = ('A', 'B', 'X', 'Y', 'LT', 'RT', 'BLACK', 'WHITE', 'R3', 'L3', 'START', 'BACK', 'UP', 'DOWN', 'LEFT', 'RIGHT')    # = hw.BUTTONS
KINDS = ('map', 'load', 'press', 'stick', 'wait', 'ticks', 'pause', 'resume', 'shot', 'peek', 'sym')
DEFAULT_HOLD = 0.2


class Usage(Exception): pass


# ------------------------------------------------------------------------------------------------ the step list (pure)
def _num(s, what):
    try: return float(s)
    except ValueError: raise Usage('%s: %r is not a number' % (what, s))


def _secs(s, what, lo=0.0, hi=600.0):
    v = _num(s, what)
    if not lo <= v <= hi: raise Usage('%s: %s s outside %g..%g' % (what, s, lo, hi))
    return v


def parse_step(text):
    """'press:R3,0.5' -> {'kind': 'press', 'text': ..., ...}; raises Usage"""
    text = text.strip(); kind, _, arg = text.partition(':'); kind = kind.strip().lower(); arg = arg.strip()
    if kind not in KINDS: raise Usage('unknown step %r (have %s)' % (text, ', '.join(KINDS)))
    st = {'kind': kind, 'text': text}; parts = [p.strip() for p in arg.split(',')] if arg else []
    if kind in ('pause', 'resume'):
        if arg: raise Usage('%s takes no argument' % kind)
    elif kind == 'map':
        if not 1 <= len(parts) <= 2 or not parts[0]: raise Usage('map:MAP[,DIFFICULTY]')
        st['map'] = parts[0]; st['difficulty'] = parts[1] if len(parts) == 2 else 'normal'
    elif kind == 'load':
        if len(parts) != 1 or not parts[0]: raise Usage('load:SCENE')
        st['scene'] = parts[0]
    elif kind == 'press':
        if not 1 <= len(parts) <= 2 or not parts[0]: raise Usage('press:BUTTON[,SECONDS]')
        names = []
        for b in re.split(r'[+]', parts[0]):
            b = b.strip().upper().replace('-', '_'); b = BTN_ALIAS.get(b, b)
            if b not in BTN_OK: raise Usage('press: unknown button %r (have A B X Y LT RT LB RB BLACK WHITE R3 L3 START BACK UP DOWN LEFT RIGHT)' % b)
            names.append(b)
        st['buttons'] = names; st['seconds'] = _secs(parts[1], 'press seconds', 1 / HZ, 100.0) if len(parts) == 2 else DEFAULT_HOLD
    elif kind == 'stick':
        if len(parts) != 4: raise Usage('stick:L|R,X,Y,SECONDS')
        side = parts[0].upper()
        if side not in ('L', 'R'): raise Usage('stick: first argument L or R, not %r' % parts[0])
        v = [_num(parts[1], 'stick X'), _num(parts[2], 'stick Y')]
        raw = [int(round(x * 32767)) if abs(x) <= 1.0 else int(round(x)) for x in v]
        if any(not -32768 <= r <= 32767 for r in raw): raise Usage('stick: values outside -1..1 / -32768..32767')
        st['side'] = side; st['x'], st['y'] = raw; st['seconds'] = _secs(parts[3], 'stick seconds', 1 / HZ, 100.0)
    elif kind == 'wait':
        if len(parts) != 1 or not parts[0]: raise Usage('wait:SECONDS')
        st['seconds'] = _secs(parts[0], 'wait seconds', 0.0, 600.0)
    elif kind == 'ticks':
        if len(parts) != 1 or not parts[0].isdigit() or not 1 <= int(parts[0]) <= 36000: raise Usage('ticks:N (1..36000)')
        st['n'] = int(parts[0])
    elif kind == 'shot':
        if len(parts) != 1 or not re.fullmatch(r'[A-Za-z0-9_.-]+', parts[0]): raise Usage('shot:NAME (letters, digits, _ . -)')
        st['name'] = parts[0]
    elif kind == 'peek':
        if len(parts) != 2 or not parts[0] or not parts[1].isdigit() or not 1 <= int(parts[1]) <= 4096: raise Usage('peek:ADDR,LEN (LEN 1..4096)')
        st['addr'] = parts[0]; st['len'] = int(parts[1])
    elif kind == 'sym':
        if len(parts) != 1 or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', parts[0]): raise Usage('sym:NAME')
        st['sym'] = parts[0]
    return st


def parse_steps(text):
    out = [parse_step(s) for s in (text or '').split(';') if s.strip()]
    if not out: raise Usage('--steps is empty')
    return out


def hexdump(base, data):
    """16 bytes per line: ADDR  hex  ascii"""
    L = []
    for o in range(0, len(data), 16):
        c = data[o:o + 16]
        L.append('%08X  %-47s  %s' % (base + o, ' '.join('%02X' % b for b in c), ''.join(chr(b) if 32 <= b < 127 else '.' for b in c)))
    return L


def jpath(p): return str(p).replace(os.sep, '/').replace('\\', '/')


def jdump(o, p):
    os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
    with open(p, 'w') as f: json.dump(o, f, indent=1, default=str)


# ------------------------------------------------------------------------------------------------ pictures (host)
def to_png(src, dst):
    """BMP (or any image) -> PNG; returns None, or a note when Pillow is missing (then the file is copied as it is)"""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try: from PIL import Image
    except ImportError:
        shutil.copyfile(src, os.path.splitext(dst)[0] + (os.path.splitext(src)[1] or '.bmp')); return 'Pillow missing: the shot was copied as it is, no PNG'
    with Image.open(src) as im: im.convert('RGB').save(dst, 'PNG')
    return None


def sheet_layout(sizes, total=SHEET_W, gap=GAP):
    """scale factor and the (x, w, h) of every cell of ONE row of shots (w_i x h_i) so that the row is <= total px wide (never upscaled)"""
    n = len(sizes)
    if not n: return 1.0, []
    s = min(1.0, (total - gap * (n - 1)) / float(sum(w for w, h in sizes)))
    cells, x = [], 0
    for w, h in sizes:
        cw, ch = max(1, int(w * s)), max(1, int(h * s)); cells.append((x, cw, ch)); x += cw + gap
    return s, cells


def make_sheet(shots, dst):
    """shots [(label, png path)] -> one image in a row, the label burned in at the top of each cell; returns the (w, h) or None when there is nothing / no Pillow"""
    if not shots: return None
    try: from PIL import Image, ImageDraw, ImageFont
    except ImportError: return None
    ims = []
    for label, p in shots:
        try: ims.append((label, Image.open(p).convert('RGB')))
        except Exception: pass
    if not ims: return None
    s, cells = sheet_layout([im.size for _, im in ims])
    W = cells[-1][0] + cells[-1][1]; H = max(c[2] for c in cells) + LABEL_H
    sheet = Image.new('RGB', (W, H), (24, 24, 24)); d = ImageDraw.Draw(sheet)
    try: font = ImageFont.load_default(size=13)
    except TypeError: font = ImageFont.load_default()
    for (label, im), (x, cw, ch) in zip(ims, cells):
        sheet.paste(im.resize((cw, ch), Image.LANCZOS if cw < im.size[0] else Image.NEAREST), (x, LABEL_H))
        d.rectangle([x, 0, x + cw - 1, LABEL_H - 1], fill=(0, 0, 0)); d.text((x + 3, 2), label, fill=(255, 255, 0), font=font)
    sheet.save(dst, 'PNG'); return sheet.size


# ------------------------------------------------------------------------------------------------ console part
def is_paused(rig):
    """game_speed == 0 (hw._speed); a build / rig that cannot say counts as running"""
    try: return rig.con._call(rig.hw._speed) == 0
    except Exception: return False


def facts_of(rig):
    f = {'g_res_cur': None, 'map': None, 'tick': None}
    try:
        if rig.has('g_res_cur'): f['g_res_cur'] = rig.u32('g_res_cur')
    except Exception as e: f['g_res_cur_error'] = str(e)[:80]
    try: f['map'] = (rig.con._call(rig.hw.status).get('pong') or {}).get('map')
    except Exception as e: f['map_error'] = str(e)[:80]
    try: f['tick'] = rig.tick()
    except Exception as e: f['tick_error'] = str(e)[:80]
    return f


def ensure_running(rig, rec):
    """a paused game is resumed for an input / wait step (one write); recorded in the step as `resumed`"""
    if is_paused(rig): rig.con.resume_fast(); rec['resumed'] = True; time.sleep(0.4)


def run_ticks(rig, n, rec):
    """advance exactly n ticks then pause (g_b42_stop_tick, the task 149 exact stop that freeze_pan uses)"""
    if not rig.has('g_b42_stop_tick'): raise rig.SC.Fail('this build has no g_b42_stop_tick (no tick-exact stop): use wait / pause instead')
    start = rig.tick(); target = start + n; rec['from_tick'] = start; rec['to_tick'] = target
    rig.poke32('g_b42_stop_tick', target)
    try:
        ensure_running(rig, rec); end = time.monotonic() + n / 15.0 + 30
        while time.monotonic() < end:
            if rig.tick() >= target:
                rig.pause()
                if rig.tick() != target: raise rig.SC.Fail('exact stop overshot %d (tick %s)' % (target, rig.tick()))
                return
            time.sleep(0.2)
        raise rig.SC.Fail('tick %d not reached in %.0f s' % (target, n / 15.0 + 30))
    finally:
        rig.poke32('g_b42_stop_tick', 0)


def resolve_addr(rig, a):
    if a[:1].isdigit():
        try: return int(a, 0)
        except ValueError: raise rig.SC.Fail('peek: bad address %r' % a)
    if not rig.has(a): raise rig.SC.Fail('peek: %r is not a symbol of this build' % a)
    return rig.con.addr(a)


def do_step(rig, st, i, a, out_dir, log, notes):
    """one step; returns the record fields (raises on failure)"""
    k, rec = st['kind'], {}
    if k == 'map':
        rig.con._call(rig.hw.to_game, st['map'], st['difficulty'], fresh=True)
        import scope_zoom_job as Z
        rec['control'] = Z.wait_control(rig, a.control_timeout, a.control_wait, log); rig.con.pause()
    elif k == 'load':
        sc = {'map': a.scene_map, 'difficulty': a.difficulty, 'deathless': True}
        rec['loaded'] = rig.goto(st['scene'], sc, a.max_loads).get('map')
    elif k == 'press':
        ensure_running(rig, rec); fr = max(1, int(round(st['seconds'] * HZ)))
        rig.con._call(rig.hw.press, ','.join(st['buttons']), fr, 6); rec['frames'] = fr
    elif k == 'stick':
        ensure_running(rig, rec); fr = max(1, int(round(st['seconds'] * HZ))); kw = {('lx' if st['side'] == 'L' else 'rx'): st['x'], ('ly' if st['side'] == 'L' else 'ry'): st['y']}
        rig.con._call(rig.hw.press, '', fr, 6, **kw); rec['frames'] = fr
    elif k == 'wait':
        ensure_running(rig, rec); time.sleep(st['seconds'])
    elif k == 'ticks': run_ticks(rig, st['n'], rec)
    elif k == 'pause': rig.pause()
    elif k == 'resume': rig.con.resume_fast()
    elif k == 'shot':
        was = False
        if a.freeze_shots and not is_paused(rig): rig.pause(); was = True
        try: src = rig.shot()
        finally:
            if was: rig.con.resume_fast(); rec['resumed'] = True
        if not (src and os.path.isfile(str(src))): raise rig.SC.Fail('screenshot failed: %s' % src)
        rel = 'shots/%02d_%s.png' % (i, st['name']); note = to_png(str(src), os.path.join(out_dir, rel))
        rec['shot'] = rel if not note else None
        if note: notes.append(note); rec['shot_note'] = note
    elif k == 'peek':
        ad = resolve_addr(rig, st['addr']); data = bytes(rig.con._call(rig.hw._peek, ad, st['len']))
        rec['addr'] = '0x%08X' % ad; rec['dump'] = hexdump(ad, data)
        for l in rec['dump']: log('   ' + l)
    elif k == 'sym':
        if not rig.has(st['sym']): raise rig.SC.Fail('symbol %s is not in this build' % st['sym'])
        v = rig.u32(st['sym']); rec['value'] = {'u32': v, 'hex': '0x%08X' % v, 'float': struct.unpack('<f', struct.pack('<I', v & 0xFFFFFFFF))[0]}
        log('   %s = %d (0x%08X, float %g)' % (st['sym'], v, v, rec['value']['float']))
    return rec


def run_steps(rig, steps, a, out_dir, log=print, deadline=None):
    """-> (records, status) status ok | failed | down. The first failing step stops the list. A budget that ran out is a failure (budget)"""
    recs, notes = [], []
    for i, st in enumerate(steps, 1):
        r = {'i': i, 'step': st['text'], 'kind': st['kind']}; recs.append(r)
        if deadline and time.time() > deadline:
            r.update(ok=False, error='budget exhausted (%g s): step not started' % a.budget); log('%02d %-24s NOT STARTED: budget' % (i, st['text'])); return recs, 'failed', notes
        t0 = time.time(); log('%02d %s' % (i, st['text']))
        try:
            r.update(do_step(rig, st, i, a, out_dir, log, notes)); r['ok'] = True
        except rig.SC.Down as e:
            r.update(ok=False, error='console down: %s' % e); log('   console down: %s' % e); r['seconds'] = round(time.time() - t0, 1); return recs, 'down', notes
        except Exception as e:                                     # Fail / HwError / anything: this step failed, the list stops, the restore runs
            r.update(ok=False, error='%s: %s' % (type(e).__name__, e)); log('   FAILED: %s' % r['error'])
        r['seconds'] = round(time.time() - t0, 1)
        try: r['facts'] = facts_of(rig)
        except rig.SC.Down as e:
            r['facts'] = {'error': 'console down: %s' % e}; return recs, 'down', notes
        except Exception as e: r['facts'] = {'error': str(e)[:80]}
        r['tick'] = (r.get('facts') or {}).get('tick')
        if not r['ok']: return recs, 'failed', notes
    return recs, 'ok', notes


def summary_text(top):
    L = ['PROBE %s: build %s, %d step(s), status %s, rc %s' % (top['tag'], top['build'], len(top['steps']), top['status'], top['rc'])]
    for r in top['steps']:
        f = r.get('facts') or {}
        L.append('%02d %-3s %-28s tick %-8s map %-10s g_res_cur %-4s %.1fs%s%s' % (r['i'], 'ok' if r.get('ok') else 'ERR', r['step'], f.get('tick'), f.get('map'), f.get('g_res_cur'), r.get('seconds', 0),
                 ('  -> ' + r['shot']) if r.get('shot') else '', ('  [resumed the game]' if r.get('resumed') else '')))
        if r.get('error'): L.append('      ERROR: ' + r['error'])
        for l in r.get('dump') or []: L.append('      ' + l)
        if r.get('value'): L.append('      value %s' % r['value'])
    for n in top.get('notes') or []: L.append('NOTE: ' + n)
    if top.get('stopped_at'): L.append('STOPPED at step %s' % top['stopped_at'])
    L.append('LOOK AT: %s' % (top.get('sheet') or 'no contact sheet (no shots)'))
    return '\n'.join(L) + '\n'


def lift_deadline(hw, rig):
    for h in (hw, getattr(rig, 'hw', None)):
        if h is not None and getattr(h, 'DEADLINE', None) is not None:
            try: h.DEADLINE = None
            except Exception: pass


# ------------------------------------------------------------------------------------------------ main
def main(argv=None, make_rig=None, hw_mod=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--steps', help='the step list, ";"-separated (see the module docstring)')
    ap.add_argument('--tag'); ap.add_argument('--budget', type=float, default=300.0)
    ap.add_argument('--scene-map', default='a30', help='map for a scene whose record has none (load:SCENE)'); ap.add_argument('--difficulty', default='normal')
    ap.add_argument('--freeze-shots', action='store_true', help='pause for every shot (and resume after) so the frame is still')
    ap.add_argument('--no-stats', action='store_true', help='poke set_stats 0 (stats overlay off) when the build has it; restored at the end')
    ap.add_argument('--control-timeout', type=float, default=180.0); ap.add_argument('--control-wait', type=float, default=5.0); ap.add_argument('--max-loads', type=int, default=32)
    ap.add_argument('--dry-run', action='store_true', help='parse and print the step list, no console')
    a = ap.parse_args(argv)
    try:
        if not a.build and not a.dry_run: raise Usage('BUILD')
        if not a.steps: raise Usage('--steps "STEP;STEP;..."')
        if not 10 <= a.budget <= 3000: raise Usage('--budget 10..3000 s')
        steps = parse_steps(a.steps)
    except Usage as e:
        print('usage: %s' % e); return 2
    if a.dry_run:
        for i, s in enumerate(steps, 1): print('%02d %s' % (i, json.dumps({k: v for k, v in s.items() if k != 'text'})))
        return 0
    tag = re.sub(r'[^A-Za-z0-9_.-]', '_', a.tag or a.build)
    out_dir = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'telemetry', 'probe', '%s_%s' % (tag, time.strftime('%Y%m%d-%H%M%S')))
    os.makedirs(os.path.join(out_dir, 'shots'), exist_ok=True)
    log = lambda s: print(s, flush=True)
    top = {'tag': tag, 'build': a.build, 'steps_arg': a.steps, 'budget': a.budget, 'freeze_shots': a.freeze_shots, 'no_stats': a.no_stats, 'started': time.strftime('%Y-%m-%d %H:%M:%S'),
           'steps': [], 'status': 'setup_failed', 'rc': 2, 'sheet': None, 'notes': []}
    hw = hw_mod or __import__('hw'); rel = 'mod/telemetry/probe/%s' % os.path.basename(out_dir)
    if make_rig is None:
        import edgeaa_job as EJ
        make_rig = lambda r, o, b: EJ.JobRig(r, o, b)
    rig, t, orig = None, None, {}
    try:
        tok = hw.acquire('pm', task='208 probe %s' % tag, ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
        os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
        deadline = time.time() + a.budget
        if getattr(hw, 'JOB', False): hw.DEADLINE = min(deadline + 900, hw.JOB_SOFT or 1e18)
        log('ensure_build %s' % hw.ensure_build(a.build))
        rig = make_rig(rel, out_dir, a.build)
        if a.no_stats and rig.has('set_stats'): orig['set_stats'] = rig.u8('set_stats'); rig.poke('set_stats', '00')
        elif a.no_stats: top['notes'].append('--no-stats: this build has no set_stats switch (overlay left as it is)')
        recs, status, notes = run_steps(rig, steps, a, out_dir, log, deadline)
        top['steps'], top['status'], top['notes'] = recs, status, top['notes'] + notes
        top['rc'] = 0 if status == 'ok' else (3 if status == 'down' else 1)
        bad = next((r for r in recs if not r.get('ok')), None)
        if bad: top['stopped_at'] = '%d (%s)' % (bad['i'], bad['step'])
    except Exception as e:                                           # setup: lease / deploy / rig; a Down here = console down
        down = rig is not None and isinstance(e, rig.SC.Down) or type(e).__name__ in ('ConsoleDown', 'Down')
        top['status'], top['rc'] = ('down', 3) if down else ('setup_failed', 2); top['error'] = '%s: %s' % (type(e).__name__, e); log('setup: %s' % top['error'])
    finally:
        lift_deadline(hw, rig)
        if rig is not None:
            try:
                if not is_paused(rig) and top['status'] != 'down': rig.pause()
            except Exception as e: log('final pause failed: %s' % e)
            for sym, v in orig.items():
                try: rig.poke(sym, '%02x' % (int(v) & 255))
                except Exception as e: log('restore %s failed: %s' % (sym, e)); top['notes'].append('restore %s FAILED: %s' % (sym, e))
            try:
                if rig.has('g_b42_stop_tick'): rig.poke32('g_b42_stop_tick', 0)
            except Exception as e: log('restore g_b42_stop_tick failed: %s' % e)
        try:
            if t: hw.OWNER, hw.TOKEN = 'pm', t; log('release %s' % hw.release('pm', t))        # hands the virtual pad back
        except Exception as e: log('release failed %s' % e)
    shots = [('%02d %s' % (r['i'], r['step'].split(':', 1)[1]), os.path.join(out_dir, r['shot'])) for r in top['steps'] if r.get('shot')]
    try:
        if make_sheet(shots, os.path.join(out_dir, 'sheet.png')): top['sheet'] = 'sheet.png'
    except Exception as e: top['notes'].append('contact sheet failed: %s' % e)
    jdump(top, os.path.join(out_dir, 'steps.json'))
    txt = summary_text(top)
    with open(os.path.join(out_dir, 'summary.txt'), 'w') as f: f.write(txt)
    print(txt, end=''); print('out', out_dir)
    return top['rc']


if __name__ == '__main__':
    sys.exit(main())
