#!/usr/bin/env python3
"""pt_crash_job.py TAG [LAUNCHES] - hardware proof of the PLAYTEST kernel-stop record (#323, D-arch-91 / D-arch-92), in ONE console job.
The playtest-flavour test build TAG (build: H720_RCTEST=stop:900 h720-build ... TAG --playtest, e.g. TAG t323zp; the flavour is plain playtest, not ptagent: a ptagent
build has telem.c's hook instead) is uploaded as D:\\rctest.bin and launched by the console's kexec (hw.py's ensure_build refuses images without the agent, so the upload
+ launch_net of rc_page_job.py). Launch 1: at frame 600 pt_kbc_arm patches KeBugCheckEx / KeBugCheck and reserves the record page through the allocator (96 MB first,
the 128 MB console of D-arch-92), at frame 900 rc_test_frame forces KeBugCheckEx(0x290, 1, 2, 3, 4): the stop is written into the page and the box cold-reboots (dashboard,
autoboot of dev.xbe: the default build answers). Launch 2: the same image reaches frame 600, reserves the same physical page (the previous bytes are intact), finds the
record and writes D:\\crashes\\crash0001.txt, then stops again at 900 and cold-reboots (a third launch would write crash0002.txt: LAUNCHES 3).
The reports are pulled to telemetry/323/ (hw.pull_crash_reports: every report in D:\\crashes) and must read SEQ 1.., KeBugCheckEx, code 00000290, p1..p4 = 1..4.
RESULT RECORD ok | FAILED (exit 5). Console silence = HANG (exit 3, latch kept, as crash_test_job.py; no restore is attempted on a dead console).
Then the default build is restored exactly as the standing restore args do (set_good t291cpta ;; ensure_build tag=t261mrpta retry=true ;; health) and the lease is
released with the menu-drawn cleanup. RESULT RESTORE ok | FAILED (exit 6). The build's files must be in the mirror's builds/. D:\\rctest.bin stays on the console.
usage: pt_crash_job.py TAG [LAUNCHES]   (LAUNCHES 2..3, default 2: ~7 min of console time)"""
import os, re, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import deploy_safety as DS
NAME = 'rctest.bin'
EXIT_RECORD, EXIT_RESTORE = 5, 6
RESTORE = (('--budget', '450', 'set_good', 't291cpta'), ('--budget', '450', 'ensure_build', 'tag=t261mrpta', 'retry=true'), ('health',))
HEAD = 'P323 SEQ=%08X\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller='


def load():
    sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import hw, crash_test_job as C
    return hw, C


def verify(texts, launches):
    """texts: {report name: text}. Launch k+1 writes record k, so LAUNCHES 2 leaves SEQ 1 in crash0001.txt; 3 leaves SEQ 1 and 2 (crash0001 / crash0002).
    -> (ok, why)"""
    want = {'crash0001.txt': 1, 'crash0002.txt': 2}
    names = sorted(want)[:launches - 1]
    if sorted(texts) != names: return False, 'reports %s, wanted %s' % (sorted(texts), names)
    for n in names:
        t = texts[n]
        if not (t.startswith(HEAD % want[n]) and 'stack words=' in t): return False, '%s does not read SEQ %d / KeBugCheckEx 0x290 / p1..p4 1..4: %r' % (n, want[n], t[:150])
    return True, ''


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
    """the standing restore (hw_cmds_job's `set_good ;; ensure_build ;; health`), on the lease `t` this job holds. -> True when every step returned 0"""
    env = dict(os.environ, HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1')
    for c in RESTORE:
        r = subprocess.run([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + list(c), cwd=MOD, env=env, capture_output=True, text=True, creationflags=DS.win_flags())
        print('restore >>', ' '.join(c), '<< rc', r.returncode, (r.stdout + r.stderr).strip()[-200:], flush=True)
        if r.returncode: return False
    return True


def main(argv, hw=None, C=None):
    if not argv or not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', argv[0]): sys.exit(__doc__)
    tag = argv[0]; launches = int(argv[1]) if len(argv) > 1 else 2
    if launches not in (2, 3): sys.exit(__doc__)
    if hw is None: hw, C = load()
    here = os.path.join(hw.data_dir(), 'builds', tag + '.xbe')
    if not os.path.isfile(here): sys.exit('pt_crash_job: no %s' % here)
    t0 = time.time()
    tok = hw.acquire('pm', task='pt_crash', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    hw.OWNER, hw.TOKEN = 'pm', t; os.environ.update(HW_OWNER='pm', HW_TOKEN=t)
    print('before: build', C.ping_held(), flush=True)
    upload(hw, tag); time.sleep(3)
    for k in range(1, launches + 1):
        res = launch_and_wait(hw, C, t0, 'launch %d of %d' % (k, launches))
        if not res['back']:
            code = C.hang(res)
            try: hw.release('pm', t)
            except Exception as e: print('release failed', e, flush=True)
            return code
    texts = {}
    try:
        for g in hw.pull_crash_reports('mod/telemetry/323'):
            texts[g['name']] = open(g['local'], 'rb').read().decode('ascii', 'replace')
            print('--- D:\\crashes\\' + g['name'], flush=True); print(texts[g['name']], flush=True)
    except Exception as e: print('pull failed:', str(e)[:200], flush=True)
    good, why = verify(texts, launches)
    print('RESULT RECORD %s%s' % ('ok' if good else 'FAILED', '' if good else ': ' + why), flush=True)
    rest = restore(t)
    print('RESULT RESTORE %s' % ('ok' if rest else 'FAILED'), flush=True)
    rc = C.clean_after_return(t)
    print('RESULT TIME %.0f s of console time' % (time.time() - t0), flush=True)
    return EXIT_RECORD if not good else EXIT_RESTORE if not rest else rc


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
