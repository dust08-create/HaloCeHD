#!/usr/bin/env python3
"""prof_run.py - drive the gov10 sampling profiler through the agent (run from mod/).

  python3 tools/prof_run.py builds/v2.15-telem57.syms install            # probe + install (prints state)
  python3 tools/prof_run.py builds/v2.15-telem57.syms run SECONDS OUT    # sample, stop, dump the ring -> OUT
  python3 tools/prof_run.py builds/v2.15-telem57.syms state
"""
import sys, os, json, re, subprocess, struct, time
import deploy_safety as DS

def S(path):
    d = {}
    for ln in open(path):
        m = re.match(r'OCC_(prof_\w+)\s+equ\s+0x([0-9a-fA-F]+)', ln)
        if m: d[m.group(1)] = int(m.group(2), 16)
    return d

def agent(*args):
    """one agent command. Under `python3 tools/hw.py run -- <tool> ...` (env HW_RUN) it goes through hw.agent as the
    lease holder (lease check, hw_log, read retries). Otherwise refused: the console is shared (HW_DIRECT=1 = the
    old direct agent_cmd.py path, only with the owner's OK and nobody holding the lease)."""
    if os.environ.get('HW_RUN'):
        import hw
        try: return hw.run_agent([str(a) for a in args])
        except hw.HwError as e: raise RuntimeError(str(e)[:400])
    if not os.environ.get('HW_DIRECT'):
        raise SystemExit('console commands of measurement tools run under the lease: python3 tools/hw.py run -- %s ...'
                         % os.path.relpath(sys.argv[0]))
    command = os.environ.get('H720_AGENT_CMD')
    if not command:
        raise SystemExit('HW_DIRECT requires H720_AGENT_CMD pointing to the local console command script')
    r = subprocess.run([sys.executable, command] + list(args), capture_output=True, text=True, creationflags=DS.win_flags())
    i = r.stdout.find('{')
    j = json.loads(r.stdout[i:]) if i >= 0 else {'ok': False, 'error': r.stdout + r.stderr}
    if not j.get('ok'): raise RuntimeError(str(j.get('error'))[:400])
    return j['result']

def peek(a, n=4): return bytes.fromhex(agent('peek', 'addr=0x%x' % a, 'len=%d' % n)['hex'])
def r32(a): return struct.unpack('<I', peek(a))[0]
def w32(a, v): agent('poke', 'addr=0x%x' % a, 'hex=' + struct.pack('<I', v).hex())

def state(s):
    out = {k: r32(v) for k, v in sorted(s.items()) if k not in ('prof_isr', 'prof_service')}
    print(' '.join('%s=%s' % (k[5:], hex(v)) for k, v in out.items())); return out

def main():
    s = S(sys.argv[1]); cmd = sys.argv[2]
    if cmd == 'state': state(s)
    elif cmd == 'install':
        w32(s['prof_req'], 3); time.sleep(1); st = state(s)
        # #184: with the dev watchdog on, the gate holds hang.c's hg_isr (cave code): the profiler stacks in front of it
        if not ((0x80010000 <= st['prof_orig'] < 0x80200000 or 0x3B5000 <= st['prof_orig'] < 0x3C5000) and st['prof_gate'] == 0x8E00): sys.exit('probe looks wrong; not installing')
        w32(s['prof_req'], 1); time.sleep(1); t0 = r32(s['prof_ticks']); time.sleep(2); t1 = r32(s['prof_ticks'])
        st = state(s); print('ticks/s ~ %.0f' % ((t1 - t0) / 2.0))
    elif cmd == 'run':
        sec = float(sys.argv[3]); out = sys.argv[4]
        sh = r32(s['prof_sh']) if 'prof_sh' in s else 0; mask = r32(s['prof_mask'])
        w32(s['prof_idx'], 0); w32(s['prof_on'], 1); time.sleep(sec); w32(s['prof_on'], 0)
        n = min(r32(s['prof_idx']), mask + 1); buf = r32(s['prof_buf'])
        print('records %d (sh %d, ring %d)' % (n, sh, mask + 1))
        r = agent('dump', 'addr=0x%x' % buf, 'len=0x%x' % (n * (4 << sh)), 'out=' + out, 'timeout=250')
        print('dumped', r.get('bytes'), 'missing', r.get('n_missing'))
        open(out.replace('mod/', '', 1) + '.json', 'w').write(json.dumps({'sh': sh, 'n': n, 'seconds': sec}))

if __name__ == '__main__': main()
