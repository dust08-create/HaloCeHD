#!/usr/bin/env python3
"""rc_page_job.py [TAG] - hardware proof of the release crash RECORD (#321, child of #290, D-arch-87 / D-arch-88), in ONE console job.
The release-flavour test build TAG (default t321zr, H720_RCTEST=stop:900) is uploaded as D:\\rctest.bin and launched (hw.py's ensure_build refuses release
images, so the upload + launch_net of rc_reboot_job.py). Launch 1: at frame 600 the image reserves the record page through the allocator, at frame 900 it
forces KeBugCheckEx(0x290, 1, 2, 3, 4): the stop is written into the page and the box cold-reboots. Launch 2: the same image reaches frame 600, reserves the
same physical page (the previous bytes are intact), finds the record and writes D:\\crashes\\crash0001.txt, then stops again at frame 900.
The report is pulled to telemetry/321/ and must read SEQ 1, KeBugCheckEx, code 00000290, p1..p4 = 1..4. RESULT RECORD ok | FAILED (exit 5).
Console silence = HANG (exit 3, latch kept, as crash_test_job.py). The build's files must be in the mirror's builds/. D:\\rctest.bin stays on the console."""
import os, re, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAME = 'rctest.bin'


def load():
    sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import hw, crash_test_job as C
    return hw, C


def launch_and_wait(hw, C, t0, label):
    print('launch', label, hw.agent('launch_net', 30, name=NAME), flush=True)
    res = C.wait_back(C.ping_held)
    if res['back']: print('RESULT back as %s after %.0f s (%s)' % (res['back'], time.time() - t0, label), flush=True)
    return res


def upload(hw, tag):
    rel = '%s/builds/%s.xbe' % (hw.modrel(), tag); here = os.path.join(hw.data_dir(), 'builds', tag + '.xbe')
    size = os.path.getsize(here)
    r = hw.agent('upload', 15 + size / 1024.0 / hw.PUT_KBS, io_s=size / 1048576.0 * hw.MOUNT_S_PER_MB, local=rel, name=NAME)
    print('uploaded', tag, r.get('bytes'), 'B crc', r.get('crc32'), flush=True)


def verify(text):
    return (text.startswith('R290 SEQ=00000001\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=')
            and 'stack words=' in text)


def main(argv, hw=None, C=None):
    if hw is None: hw, C = load()
    tag = argv[0] if argv else 't321zr'
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', tag): sys.exit(__doc__)
    t0 = time.time()
    tok = hw.acquire('pm', task='rc_page', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    hw.OWNER, hw.TOKEN = 'pm', t
    print('before: build', C.ping_held(), flush=True)
    upload(hw, tag); time.sleep(3)
    for k in (1, 2):
        res = launch_and_wait(hw, C, t0, 'launch %d of 2' % k)
        if not res['back']:
            code = C.hang(res)
            try: hw.release('pm', t)
            except Exception as e: print('release failed', e, flush=True)
            return code
    try:
        r = hw.get('crashes\\crash0001.txt', local='mod/telemetry/321/' + 'crash0001.txt', overwrite=True)
        text = open(r['local'], 'rb').read().decode('ascii', 'replace'); print('--- D:\\crashes\\crash0001.txt', flush=True); print(text, flush=True)
    except Exception as e:
        text = ''; print('get failed:', str(e)[:200], flush=True)
    good = verify(text)
    print('RESULT RECORD %s' % ('ok' if good else 'FAILED'), flush=True)
    rc = C.clean_after_return(t)
    return rc if good else 5


if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
