#!/usr/bin/env python3
"""psub_job.py BUILD [--scenes beach] [--runs stock,split] - task 264 (#264): stock biped update vs the same update as two half steps (psub_on),
over ONE synthetic tl_xin recording, on a saved scene or a fresh map. A hw-bridge job (hw_cmds_job's lease rig). Per scene and mode: scene-prepare,
poke psub_on / psub_tn, upload + play the recording, resume, wait for the playback to end, peek the build's psub_buf (hist + the first 512 trace records of 32 B) and
the counters, pause. Raw dumps -> telemetry/psub/<tag>_<scene>_<mode>.bin (+ .json counters); the summary (run speed, jump apex, min z) is printed
by the analysis in tools/measure/psub_read.py. The recording (30 Hz game ticks, start = the tick the playback starts):
  0-29 neutral | 30-149 stick forward | 150-152 A (jump while running) | 153-209 forward | 210-239 neutral | 240-242 A (standing jump) |
  243-299 neutral | 300-359 stick right (strafe) | 360-389 neutral.
Usage:  python3 tools/measure/psub_job.py BUILD --scenes beach,map:a10 [--runs stock,split] [--budget 900]"""
import argparse, json, os, struct, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw

REC_NAME = 'psub264.inp'
TICKS = 390
SEGS = [(0, 30, 0, 0, 0), (30, 150, 0, 32767, 0), (150, 153, 0, 32767, 255), (153, 210, 0, 32767, 0), (210, 240, 0, 0, 0), (240, 243, 0, 0, 255),
        (243, 300, 0, 0, 0), (300, 360, 32767, 0, 0), (360, 390, 0, 0, 0)]


def recording():
    """HREC file: 64-byte header + one 24-byte sample {u32 tick, u16 sub, XINPUT_GAMEPAD} per tick (telem.c tl_smp / tl_rechdr)"""
    hdr = struct.pack('<6I32s2I', 0x43455248, 1, TICKS, 24, 0, 0, b'psub264 walk jump strafe', 0, 0)
    out = [hdr]
    for t in range(TICKS):
        lx, ly, a = next((s[2], s[3], s[4]) for s in SEGS if s[0] <= t < s[1])
        analog = bytes([a]) + bytes(7)
        out.append(struct.pack('<IH', t, 0) + struct.pack('<H8s4h', 0, analog, lx, ly, 0, 0))
    return b''.join(out)


def cli(*a):
    """a hw.py subcommand under the job's lease (env set by main); prints its output; returns rc"""
    print('>>', ' '.join(a), flush=True)
    rc = subprocess.call([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + list(a), cwd=MOD, env=os.environ, stdout=sys.stdout, stderr=subprocess.STDOUT, creationflags=hw.DS.win_flags())
    print('<< rc', rc, flush=True)
    return rc


def u32(sym, n=4):
    a, _ = hw._resolve(sym)
    return hw._peek(a, n)


def run_one(tag, scene, mode, out_dir, budget_end):
    if time.time() > budget_end: raise RuntimeError('budget: no run starts after the job budget')
    t0 = time.time()
    if scene.startswith('map:'):
        if cli('to_game', 'map=' + scene[4:], 'fresh=true'): raise RuntimeError('to_game failed')
    elif cli('scene-prepare', scene): raise RuntimeError('scene-prepare failed')
    hw._vpad()
    cli('pause')                       # the trace must start with the playback: no ticks between the poke of psub_tn and the first sample
    on = {'split': 1, 'splitj': 2}.get(mode, 0)
    if cli('poke', 'addr=psub_on', 'hex=%02x' % on): raise RuntimeError('poke psub_on failed')
    if cli('poke', 'addr=psub_tn', 'hex=00000000'): raise RuntimeError('poke psub_tn failed')
    hw.agent('play', 10, on=False)
    r = hw.agent('play', 10, file=REC_NAME) or hw.status().get('pong') or {}
    if not r.get('play_on') and not r.get('play_n'):
        raise RuntimeError('playback did not start: %s' % {k: r.get(k) for k in ('play_on', 'play_n', 'play_idx')})
    if cli('resume'): raise RuntimeError('resume failed')
    end = time.time() + TICKS / 30.0 + 25
    time.sleep(max(0.0, TICKS / 30.0 - 1.5))
    while time.time() < end and (hw.status().get('pong') or {}).get('play_on'): time.sleep(0.1)
    cli('pause')
    base = int.from_bytes(u32('psub_buf'), 'little')
    meta = u32('psub_tn', 40)                                   # psub_tn, psub_cnt[3], psub_sum[3 x u64]
    blk = hw._peek(base, 3072 + 16384) if base else b''
    p = hw.status().get('pong') or {}
    os.makedirs(out_dir, exist_ok=True)
    name = '%s_%s_%s' % (tag, scene.replace(':', '-'), mode)
    open(os.path.join(out_dir, name + '.bin'), 'wb').write(blk)
    info = dict(tag=tag, scene=scene, mode=mode, buf=hex(base), tn=struct.unpack_from('<I', meta, 0)[0], cnt=list(struct.unpack_from('<3I', meta, 4)),
                sum=list(struct.unpack_from('<3Q', meta, 16)), slow_pm=p.get('slow_pm'), tsc_per_us=p.get('tsc_per_us'), map=p.get('map'), play_on=p.get('play_on'),
                seconds=round(time.time() - t0, 1))
    open(os.path.join(out_dir, name + '.json'), 'w').write(json.dumps(info))
    print('RESULT', json.dumps(info), flush=True)
    return info


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build'); ap.add_argument('--scenes', default='beach'); ap.add_argument('--runs', default='stock,split')
    ap.add_argument('--budget', type=float, default=900.0); ap.add_argument('--no-deploy', action='store_true')
    a = ap.parse_args()
    start = time.time(); budget_end = start + a.budget
    tok = hw.acquire('pm', task='psub264', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)
    os.environ.update(HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1'); hw.OWNER, hw.TOKEN = 'pm', t
    rc = 1
    try:
        if not a.no_deploy and cli('ensure_build', a.build): raise RuntimeError('ensure_build failed')
        rel, here = hw._local('mod/telemetry/' + REC_NAME)
        os.makedirs(os.path.dirname(here), exist_ok=True)
        open(here, 'wb').write(recording())
        hw.agent('upload', 20, local=rel, name=REC_NAME)
        out_dir = os.path.join(hw.data_dir(), 'telemetry', 'psub')
        for scene in a.scenes.split(','):
            for mode in a.runs.split(','): run_one(a.build, scene, mode, out_dir, budget_end)
        rc = 0
    except Exception as e:
        print('FAILED', type(e).__name__, e, flush=True)
    finally:
        try: cli('poke', 'addr=psub_on', 'hex=00')
        except Exception as e: print('psub_on reset failed', e, flush=True)
        try: hw.agent('play', 10, on=False)
        except Exception as e: print('play off failed', e, flush=True)
        try: print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
        print('job seconds', round(time.time() - start, 1), flush=True)
    sys.exit(rc)


if __name__ == '__main__': main()
