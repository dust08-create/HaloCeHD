#!/usr/bin/env python3
"""rc_reboot_job.py TAG [LAUNCHES] [WAIT_S] - hardware proof of the release crash reset (#290, D-arch-78): a RELEASE-flavour test build TAG
(built with H720_RCTEST=stop for a forced kernel stop, =exc for a forced exception; builds/TAG.* must be in the mirror) is run on the console
and must cold-reboot by itself.
ensure_build refuses release builds (no network agent), so this job uploads builds/TAG.xbe as D:\\rctest.bin (the agent's upload, CRC-checked) and
launches it by the console's kexec ('X', launch_net). The release build then says nothing; its test hook (crash_rel.c rc_test_frame) forces the stop
900 Presents after the ini load; the reset goes to the dashboard, whose autoboot runs dev.xbe again, and THAT build's pong is the proof (the agent's
BOOT lines in agent.log name it). Silence for 240 s = HANG: the job exits 3, records the console-down latch if nobody has, never clears it (as
crash_test_job.py): only the owner's power cycle plus the PM's console-up does.
The job starts by reporting the build that answers now (no ensure_build is possible for a release image) and ends with the cleanup + lease release of
crash_test_job.clean_after_return.
LAUNCHES (default 1; the crash record, #290 D-arch-87): the same stop image is launched that many times. Launch k+1 finds the record launch k left in its
reserved page, writes it as D:/crashes/crash000N.txt (two slots, the oldest replaced; give 3 or more launches to see both) and stops again; after the last cold reboot the job pulls
both reports to telemetry/290/ (hw.get) and prints them: the report names the forced stop (code 0x290, p1..p4 = 1..4) and the slot / SEQ logic is visible
(4 launches leave SEQ 3 and 2). Any missing or wrong report is RESULT RECORD FAILED (exit 5)."""
import os, re, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hw
import crash_test_job as C

NAME = 'rctest.bin'                              # D:\ name of the uploaded image (hw.put refuses .xbe; the console launches by name)


def main(argv):
    if not argv or not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', argv[0]): sys.exit(__doc__)
    tag = argv[0]; launches = int(argv[1]) if len(argv) > 1 else 1; wait = float(argv[2]) if len(argv) > 2 else 5.0
    rel = '%s/builds/%s.xbe' % (hw.modrel(), tag); here = os.path.join(hw.data_dir(), 'builds', tag + '.xbe')
    if not os.path.isfile(here): sys.exit('rc_reboot_job: no %s' % here)
    size = os.path.getsize(here)
    tok = hw.acquire('pm', task='rc_reboot', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    hw.OWNER, hw.TOKEN = 'pm', t
    print('before: build', C.ping_held(), flush=True)
    r = hw.agent('upload', 15 + size / 1024.0 / hw.PUT_KBS, io_s=size / 1048576.0 * hw.MOUNT_S_PER_MB, local=rel, name=NAME)
    print('uploaded', tag, 'as D:\\' + NAME, r.get('bytes'), 'B crc', r.get('crc32'), flush=True)
    time.sleep(wait)
    t0 = time.time()
    for k in range(launches):
        print('launch', k + 1, 'of', launches, hw.agent('launch_net', 30, name=NAME), flush=True)       # the old build goes silent; the release image runs
        res = C.wait_back(C.ping_held)
        for e in res['errors'][-5:]: print('poll', e, flush=True)
        if not res['back']:
            code = C.hang(res)
            try: hw.release('pm', t)
            except Exception as e: print('release failed', e, flush=True)
            return code
        print('RESULT back as %s after %.0f s from launch %d (release test build %s)' % (res['back'], time.time() - t0, k + 1, tag), flush=True)
    if launches > 2:
        got = {}
        for n in ('crash0001.txt', 'crash0002.txt'):
            try:
                r = hw.get('crashes\\' + n, local='mod/telemetry/290/' + n, overwrite=True)
                with open(r['local'], 'rb') as f: got[n] = f.read().decode('ascii', 'replace')
                print('--- D:\\crashes\\' + n, flush=True); print(got[n], flush=True)
            except Exception as e: print('get', n, 'failed:', str(e)[:200], flush=True)
        seqs = sorted(re.findall(r'R290 SEQ=([0-9A-F]{8})', ' '.join(got.values())))
        want = ['%08X' % x for x in sorted(range(max(1, launches - 2), launches))]        # records 1..launches-1 were written (launch k+1 writes record k): the last two stay
        ok = len(got) == 2 and seqs == want and all('code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004' in v for v in got.values())
        print('RESULT RECORD %s: SEQ %s, wanted %s' % ('ok' if ok else 'FAILED', seqs, want), flush=True)
        if not ok:
            try: hw.release('pm', t)
            except Exception as e: print('release failed', e, flush=True)
            return 5
    return C.clean_after_return(t)


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
