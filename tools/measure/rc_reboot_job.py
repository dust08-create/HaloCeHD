#!/usr/bin/env python3
"""rc_reboot_job.py TAG [WAIT_S] - hardware proof of the release crash reset (#290, D-arch-78): a RELEASE-flavour test build TAG
(built with H720_RCTEST=stop for a forced kernel stop, =exc for a forced exception; builds/TAG.* must be in the mirror) is run on the console
and must cold-reboot by itself.
ensure_build refuses release builds (no network agent), so this job uploads builds/TAG.xbe as D:\\rctest.bin (the agent's upload, CRC-checked) and
launches it by the console's kexec ('X', launch_net). The release build then says nothing; its test hook (crash_rel.c rc_test_frame) forces the stop
900 Presents after the ini load; the reset goes to the dashboard, whose autoboot runs dev.xbe again, and THAT build's pong is the proof (the agent's
BOOT lines in agent.log name it). Silence for 240 s = HANG: the job exits 3, records the console-down latch if nobody has, never clears it (as
crash_test_job.py): only the owner's power cycle plus the PM's console-up does.
The job starts by reporting the build that answers now (no ensure_build is possible for a release image) and ends with the cleanup + lease release of
crash_test_job.clean_after_return."""
import os, re, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hw
import crash_test_job as C

NAME = 'rctest.bin'                              # D:\ name of the uploaded image (hw.put refuses .xbe; the console launches by name)


def main(argv):
    if not argv or not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', argv[0]): sys.exit(__doc__)
    tag = argv[0]; wait = float(argv[1]) if len(argv) > 1 else 5.0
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
    print('launch_net', hw.agent('launch_net', 30, name=NAME), flush=True)          # the old build goes silent; the release image runs
    res = C.wait_back(C.ping_held)
    for e in res['errors'][-5:]: print('poll', e, flush=True)
    if not res['back']:
        code = C.hang(res)
        try: hw.release('pm', t)
        except Exception as e: print('release failed', e, flush=True)
        return code
    print('RESULT back as %s after %.0f s from the launch (release test build %s)' % (res['back'], time.time() - t0, tag), flush=True)
    return C.clean_after_return(t)


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
