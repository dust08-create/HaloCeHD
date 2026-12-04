#!/usr/bin/env python3
"""pt_crash_job.py TAG - hardware proof of the PLAYTEST kernel-stop record (#323, D-arch-91 / D-arch-92), in ONE console job.
The playtest-flavour test build TAG (build: H720_RCTEST=stop:900 python3 tools/build.py TAG --playtest, e.g. TAG t323zp; the flavour is plain playtest, not ptagent: a
ptagent build has telem.c's hook instead) is uploaded as D:\\rctest.bin and launched by the console's kexec (hw.py's ensure_build refuses images without the agent, so the
upload + launch_net of rc_page_job.py). Launch 1: at frame 600 pt_kbc_arm patches KeBugCheckEx / KeBugCheck and reserves the record page through the allocator, at frame
900 rc_test_frame forces KeBugCheckEx(0x290, 1, 2, 3, 4): the stop is written into the page and the box cold-reboots (dashboard, autoboot of dev.xbe: the default build
answers). Launch 2: the same image reaches frame 600, reserves the same physical page (the previous bytes are intact), finds the record and writes it as a report in
D:\\crashes, then stops again at 900 and cold-reboots (the next boot would write that second record).
D:\\crashes may already hold reports (the #321 release experiment left an R290 one). The job pulls the folder BEFORE launch 1 and AFTER launch 2 (hw.pull_crash_reports,
telemetry/323/before and telemetry/323/after) and passes on ONE or TWO reports that are new or changed (a record an earlier run left in the page is written by launch 1 of this one, the
record of this run by launch 2: job 323-c), all P323 reports of KeBugCheckEx, code 00000290, p1..p4 = 1..4, a caller and the stack words, with SEQs consecutive from the highest
SEQ before + 1. RESULT RECORD ok | FAILED.
Order of the end: HANG (console silence after a launch: exit 3, latch kept, no restore) | otherwise the standing restore runs whatever happened (set_good t291cpta,
ensure_build tag=t261mrpta retry=true, health: ALL THREE steps, each bounded by its --budget + 30 s) | the lease is released in a finally (the menu-drawn cleanup first on the
normal path). Exit: 0 ok; 3 hang; 5 record FAILED; 6 restore FAILED; 7 an exception (printed; after the upload the restore still ran); the cleanup's own code otherwise.
Console time: typical 6-8 min (HW run 277 s + the restore). Worst case (every wait at its bound): before-pull + upload ~2 min, 2 x (launch 30 s + wait 240 s) = 9 min, pull ~1 min,
restore (120 + 30) + (300 + 30) + (60 + 30) = 570 s = 9.5 min, cleanup ~5 min: about 27 min, inside the ticket's 30 min console limit and the 1800 s lease TTL (the restore bounds
apply only when a step hangs). A silent console ends at the HANG exit after about 11 min.
usage: pt_crash_job.py TAG"""
import os, re, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import deploy_safety as DS
NAME = 'rctest.bin'
EXIT_RECORD, EXIT_RESTORE, EXIT_ERROR = 5, 6, 7
RESTORE = (('--budget', '120', 'set_good', 't291cpta'), ('--budget', '300', 'ensure_build', 'tag=t261mrpta', 'retry=true'), ('--budget', '60', 'health'))   # (the standing restore, with short budgets: the default build is normally already installed)
EXIT_HANG = 3
REPORT = re.compile(r'P323 SEQ=([0-9A-F]{8})\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=[0-9A-F]{8}\r\nstack words=[0-9A-F]{8}\r\n')
ANY_SEQ = re.compile(r'SEQ=([0-9A-F]{8})')


def load():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import hw, crash_test_job as C
    return hw, C


def verify(before, after):
    """before / after: {report name: text} of D:\\crashes. Exactly one report is new or changed; it is a P323 report of the forced stop whose SEQ is the highest before + 1.
    -> (ok, why)"""
    new = sorted(n for n, t in after.items() if before.get(n) != t)
    if not 1 <= len(new) <= 2: return False, 'new or changed reports: %s (wanted one or two); before %s, after %s' % (new, sorted(before), sorted(after))
    seqs = []
    for n in new:
        m = REPORT.match(after[n])
        if not m: return False, '%s is not a P323 report of KeBugCheckEx 0x290 with p1..p4 = 1..4: %r' % (n, after[n][:160])
        seqs.append(int(m.group(1), 16))
    top = max([int(x, 16) for v in before.values() for x in ANY_SEQ.findall(v[:40])] or [0])
    if sorted(seqs) != list(range(top + 1, top + 1 + len(seqs))): return False, 'SEQs %s, wanted %s (highest before %d, consecutive)' % (sorted(seqs), list(range(top + 1, top + 1 + len(seqs))), top)
    return True, ''


def snapshot(hw, local):
    """{name: text} of every report in D:\\crashes, copied to `local` (telemetry)"""
    out = {}
    for g in hw.pull_crash_reports(local):
        with open(g['local'], 'rb') as f: out[g['name']] = f.read().decode('ascii', 'replace')
    return out


def upload(hw, tag):
    rel = '%s/builds/%s.xbe' % (hw.modrel(), tag); here = os.path.join(hw.data_dir(), 'builds', tag + '.xbe')
    size = os.path.getsize(here)
    r = hw.agent('upload', 15 + size / 1024.0 / hw.PUT_KBS, io_s=size / 1048576.0 * hw.MOUNT_S_PER_MB, local=rel, name=NAME)
    print('uploaded', tag, r.get('bytes'), 'B crc', r.get('crc32'), flush=True)


def launch_and_wait(hw, C, t0, label):
    print('launch', label, hw.agent('launch_net', 30, name=NAME), flush=True)
    res = C.wait_back(C.ping_held)
    if res['back']: print('RESULT back as %s after %.0f s (%s)' % (res['back'], time.time() - t0, label), flush=True)
    return res


def restore(t):
    """the standing restore (hw_cmds_job's `set_good ;; ensure_build ;; health`), on the lease `t` this job holds: every step runs, whatever the one before returned
    (health is always reached), each bounded by its --budget + 60 s. -> True when all three returned 0"""
    env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1'); ok = True
    for c in RESTORE:
        limit = float(c[1]) + 30.0
        try:
            r = subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + list(c), cwd=MOD, env=env, capture_output=True, text=True, timeout=limit, creationflags=DS.win_flags())
            rc, tail = r.returncode, (r.stdout + r.stderr).strip()[-200:]
        except subprocess.TimeoutExpired:
            rc, tail = 'timeout after %.0f s' % limit, ''
        print('restore >>', ' '.join(c), '<< rc', rc, tail, flush=True)
        if rc != 0: ok = False
    return ok


def main(argv, hw=None, C=None):
    if len(argv) != 1 or not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', argv[0]): sys.exit(__doc__)
    tag = argv[0]
    if hw is None: hw, C = load()
    here = os.path.join(hw.data_dir(), 'builds', tag + '.xbe')
    if not os.path.isfile(here): sys.exit('pt_crash_job: no %s' % here)
    t0 = time.time()
    tok = hw.acquire('pm', task='pt_crash', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    released = False; uploaded = False; hung = None; err = False; good = False
    try:
        hw.OWNER, hw.TOKEN = 'pm', t; os.environ.update(HW_OWNER='pm', HW_TOKEN=t)
        try:
            print('before: build', C.ping_held(), flush=True)
            before = snapshot(hw, 'mod/telemetry/323/before')
            print('D:\\crashes before:', sorted(before), flush=True)
            uploaded = True                                    # (from here on the console may be mid-launch: the restore always runs)
            upload(hw, tag); time.sleep(3)
            for k in (1, 2):
                res = launch_and_wait(hw, C, t0, 'launch %d of 2' % k)
                if not res['back']:
                    try: hung = C.hang(res)
                    except Exception as e: print('hang() raised %s: %s' % (type(e).__name__, str(e)[:200]), flush=True); hung = EXIT_HANG
                    break
            if hung is None:
                after = snapshot(hw, 'mod/telemetry/323/after')
                for n in sorted(after):
                    if before.get(n) != after[n]: print('--- D:\\crashes\\' + n, flush=True); print(after[n], flush=True)
                good, why = verify(before, after)
                print('RESULT RECORD %s%s' % ('ok' if good else 'FAILED', '' if good else ': ' + why), flush=True)
        except Exception as e:
            err = True; print('RESULT EXCEPTION %s: %s' % (type(e).__name__, str(e)[:300]), flush=True)
        if hung is not None:
            try: hw.release('pm', t)
            except Exception as e: print('release failed', e, flush=True)
            released = True
            return hung
        rest = True
        if uploaded:
            rest = restore(t)
            print('RESULT RESTORE %s' % ('ok' if rest else 'FAILED'), flush=True)
        rc = 0
        if uploaded or not err:
            released = True                                    # clean_after_return releases the lease itself, in its own finally
            rc = C.clean_after_return(t)
        print('RESULT TIME %.0f s of console time' % (time.time() - t0), flush=True)
        return EXIT_ERROR if err else EXIT_RECORD if not good else EXIT_RESTORE if not rest else rc
    finally:
        if not released:
            try: hw.release('pm', t)
            except Exception as e: print('release failed', e, flush=True)


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
