#!/usr/bin/env python3
"""stock_profile.py - #283 (#240 slice 4, D-proc-101, INVARIANTS.md "validate at emulated stock CPU"): run a hardware job "as a stock Xbox" and prove it.
A hardware profile is two knobs of the dev build: the slow-disk simulation (disk_slow mode: src/dev/disk_sim.c, the poke dk_req = mode + 1) and the stock
CPU emulation (g_slow_pm per mille, 1910 = the 733 MHz box on the 1.4 GHz test box). Profiles:
  stock   disk_slow 1 (5400 rpm UDMA 2 model, requests delayed) + g_slow_pm 1910        owner   disk_slow 0 + g_slow_pm 1000 (the console as it is)
Library (host-testable, no hw import): read_state / stamp / apply / restore / Applied (a context manager: restores in every exit, a failure included),
check_result (a result that claims the stock CPU must carry a profile record). A console is anything with `u32s(sym, n) -> [int]` and `poke32(sym, v)`:
HwConsole (tools/hw.py), RigConsole (a measure job's Rig). Profile state does not survive a reboot (ensure_build, relaunch, a crash restore the build's
defaults), so apply it after the last one, and stamp each result from the live console.
hw_cmds_job.py commands: `profile stock|owner [WAIT_S]` applies (prints one `profile {json}` line: before, after, in_force), `profile status` prints the live
state, and the job restores what it changed when it ends (also after a failed command). Exit 0 only when the profile is in force."""
import json, os, struct, sys, time

PROFILES = {'stock': {'disk_slow': 1, 'g_slow_pm': 1910}, 'owner': {'disk_slow': 0, 'g_slow_pm': 1000}}
STOCK_CPU_PM = 1500                                  # a g_slow_pm from here up is a stock-CPU claim (1910 = stock; 1000 = native)
DKC_WORDS = 11                                       # dk_c: ver, state, err, mode, hz, irql0, thr_h, loops, irql1, arm, stale (src/dev/disk_sim.c)
ST_HOOKED, ST_THREAD = 2, 4                          # dk_c.state bits: the dispatch pointers are ours / the forwarder thread is up
POLL_S = 1.5                                         # seconds between two reads while a mode request is carried out
WAIT_S = 45.0                                        # the mode request is carried out DK_ARM_S = 10 s after a map has loaded, then a Present


class ProfileError(Exception): pass


def read_state(con):
    """the live knobs: disk_slow (dk_c.mode), the dk_req still pending (0 = carried out), g_slow_pm, dk_c.state / err / arm"""
    try:
        w = con.u32s('dk_c', DKC_WORDS); req = con.u32s('dk_req', 1)[0]; pm = con.u32s('g_slow_pm', 1)[0]
    except ProfileError: raise
    except Exception as e: raise ProfileError('cannot read the profile knobs (dk_c, dk_req, g_slow_pm; a build without the slow-disk simulation?): %s' % e)
    return {'disk_slow': w[3], 'dk_state': w[1], 'dk_err': w[2], 'dk_arm': w[9], 'dk_req': req, 'g_slow_pm': pm}


def in_force(st, want):
    """st (read_state) is the profile `want` ({'disk_slow', 'g_slow_pm'}): both knobs, the request consumed, and for a simulated disk the hook installed, no error"""
    if st['g_slow_pm'] != want['g_slow_pm'] or st['disk_slow'] != want['disk_slow'] or st['dk_req']: return False
    hooked = bool(st['dk_state'] & ST_HOOKED)
    if want['disk_slow'] == 0: return not hooked
    if st['dk_err'] or not hooked: return False
    return want['disk_slow'] != 1 or bool(st['dk_state'] & ST_THREAD)


def classify(st):
    """the profile name of a live state: stock, owner, stock_cpu (stock CPU, real disk), else custom"""
    for n, p in PROFILES.items():
        if in_force(st, p): return n
    if st['g_slow_pm'] >= STOCK_CPU_PM and st['disk_slow'] == 0 and not st['dk_req']: return 'stock_cpu'
    return 'custom'


def stamp(con):
    """the record a result carries (read from the console now): {'hw_profile': name, 'disk_slow', 'g_slow_pm', ...}"""
    st = read_state(con); return dict(st, hw_profile=classify(st))


def _same_knobs(st, want):
    """the light test (restore): the mode and the per-mille are the wanted ones and no request is pending (health is not demanded of a found state)"""
    return st['disk_slow'] == want['disk_slow'] and st['g_slow_pm'] == want['g_slow_pm'] and not st['dk_req']


def _set(con, want, cur, wait_s, sleep, clock, poll_s, ok=in_force):
    sleep, clock, poll_s = sleep or time.sleep, clock or time.monotonic, POLL_S if poll_s is None else poll_s
    if cur['g_slow_pm'] != want['g_slow_pm']: con.poke32('g_slow_pm', want['g_slow_pm'])
    if cur['dk_req'] or not ok(dict(cur, g_slow_pm=want['g_slow_pm']), want):
        con.poke32('dk_req', want['disk_slow'] + 1)    # (an unchanged, healthy mode is not re-requested: a request clears the statistics)
    end = clock() + wait_s
    while True:
        st = read_state(con)
        if ok(st, want): return st
        if clock() >= end: break
        sleep(poll_s)
    raise ProfileError('profile %s not in force after %.0f s: disk_slow %d (want %d), dk_req %d, g_slow_pm %d (want %d), dk_state %#x, dk_err %#x, arm %d'
                       % (json.dumps(want, sort_keys=True), wait_s, st['disk_slow'], want['disk_slow'], st['dk_req'], st['g_slow_pm'], want['g_slow_pm'],
                          st['dk_state'], st['dk_err'], st['dk_arm']))


def apply(con, name, wait_s=WAIT_S, sleep=None, clock=None, poll_s=None):
    """put the console in profile `name`; returns {'hw_profile', 'want', 'before', 'after', 'in_force': True}. On failure the knobs go back to what was found
    and ProfileError is raised (the message says how far it got)"""
    if name not in PROFILES: raise ProfileError('unknown profile %r (have %s)' % (name, ', '.join(PROFILES)))
    want = PROFILES[name]; before = read_state(con)
    try: after = _set(con, want, before, wait_s, sleep, clock, poll_s)
    except ProfileError as e:
        try: restore(con, before, 15.0, sleep, clock, poll_s)
        except ProfileError as e2: raise ProfileError('%s; and the restore failed too: %s' % (e, e2))
        raise
    return {'hw_profile': name, 'want': dict(want), 'before': before, 'after': after, 'in_force': True}


def restore(con, before, wait_s=WAIT_S, sleep=None, clock=None, poll_s=None):
    """both knobs back to what read_state saw before apply (g_slow_pm 0 reads as 1000); returns the state read after, raises ProfileError when it does not match"""
    want = {'disk_slow': before['disk_slow'], 'g_slow_pm': before['g_slow_pm'] or 1000}
    try: return _set(con, want, read_state(con), wait_s, sleep, clock, poll_s, ok=_same_knobs)
    except ProfileError as e: raise ProfileError('restore failed: %s' % e)


class Applied:
    """with Applied(con, 'stock') as rec: ... the profile is in force inside; both knobs are restored on every exit (an exception included).
    rec['restored'] is the state read after the restore. A restore that fails raises ProfileError (after the body's own error, which it then names)"""
    def __init__(self, con, name, **kw): self.con, self.name, self.kw, self.rec = con, name, kw, None

    def __enter__(self): self.rec = apply(self.con, self.name, **self.kw); return self.rec

    def __exit__(self, et, ev, tb):
        try: self.rec['restored'] = restore(self.con, self.rec['before'], **self.kw)
        except ProfileError as e:
            self.rec['restore_failed'] = str(e)
            if et is None: raise
            raise ProfileError('%s (the body failed with %r)' % (e, ev))
        return False


def claims_stock_cpu(d): return isinstance(d, dict) and isinstance(d.get('g_slow_pm'), int) and d['g_slow_pm'] >= STOCK_CPU_PM


def check_result(res, path='result'):
    """the stock-hardware check for a result dict (a job's JSON): every sub-dict that claims the stock CPU (g_slow_pm >= 1500) must carry an `hw_profile` record
    (stamp) that agrees with it, in itself or in an ancestor. Returns the list of problems (empty = ok)"""
    out = []
    def walk(d, p, prof):
        if isinstance(d, dict):
            hp = d.get('hw_profile')
            if isinstance(hp, dict): prof = hp
            if claims_stock_cpu(d):
                if not isinstance(prof, dict) or not prof.get('hw_profile'): out.append('%s: g_slow_pm %d with no hw_profile record' % (p, d['g_slow_pm']))
                elif prof.get('g_slow_pm') is not None and prof['g_slow_pm'] != d['g_slow_pm']: out.append('%s: g_slow_pm %d but the hw_profile record says %s' % (p, d['g_slow_pm'], prof['g_slow_pm']))
            for k, v in d.items(): walk(v, '%s.%s' % (p, k), prof)
        elif isinstance(d, list):
            for i, v in enumerate(d): walk(v, '%s[%d]' % (p, i), prof)
    walk(res, path, None); return out


class HwConsole:
    """tools/hw.py as a console (job mode: HW_OWNER / HW_TOKEN in the environment or hw.OWNER / hw.TOKEN set)"""
    def __init__(self, hw): self.hw = hw

    def u32s(self, sym, n): return list(struct.unpack('<%dI' % n, bytes.fromhex(self.hw.peek(sym, 4 * n)['hex'])))

    def poke32(self, sym, v): self.hw.poke(sym, struct.pack('<I', v).hex(), verify=sym != 'dk_req')   # (the game thread may consume dk_req before the read-back)


class RigConsole:
    """a measure job's Rig (geaa_accept_job.Rig: .con.u32s, .poke32)"""
    def __init__(self, rig): self.rig = rig

    def u32s(self, sym, n): return self.rig.con.u32s(sym, n)

    def poke32(self, sym, v): self.rig.poke32(sym, v)


class JobProfile:
    """hw_cmds_job.py's `profile` commands: remembers what the job found at its first apply and puts it back at the end (restore_all)"""
    def __init__(self, con, out=print, **kw): self.con, self.out, self.kw, self.found, self.name = con, out, kw, None, None

    def command(self, args):
        """args after `profile`: NAME [WAIT_S] | status; returns the exit code (0 = ok)"""
        if not args: self.out('profile: usage: profile stock|owner [WAIT_S] | profile status'); return 2
        try:
            if args[0] == 'status': self.out('profile ' + json.dumps(stamp(self.con), sort_keys=True)); return 0
            kw = dict(self.kw)
            if len(args) > 1: kw['wait_s'] = float(args[1])
            first = self.found is None
            if first: self.found = read_state(self.con)
            rec = apply(self.con, args[0], **kw); self.name = args[0]
            self.out('profile ' + json.dumps(rec, sort_keys=True)); return 0
        except ValueError as e:
            self.out('profile: bad argument: %s' % e); return 2
        except Exception as e:                                     # (ProfileError, or the console failing under a poke: HwError)
            self.out('profile FAILED: %s' % e); return 1

    def restore_all(self):
        """put both knobs back (only when a profile command ran); returns 0 ok, 1 failed. Prints the `profile restored {json}` line"""
        if self.found is None: return 0
        try: st = restore(self.con, self.found, **self.kw)
        except Exception as e: self.out('profile restore FAILED: %s' % e); return 1
        self.found = None; self.out('profile restored ' + json.dumps(st, sort_keys=True)); return 0


def main(argv=None):
    """stock_profile.py status | apply NAME | check RESULT.json   (status / apply need the hw environment of a job)"""
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ('-h', '--help'): print(__doc__); return 0 if a else 2
    if a[0] == 'check':
        bad = check_result(json.load(open(a[1]))); print('\n'.join(bad) or 'ok'); return 1 if bad else 0
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '..', 'tools'))
    import hw
    jp = JobProfile(HwConsole(hw)); return jp.command(a)


if __name__ == '__main__':
    sys.exit(main())
