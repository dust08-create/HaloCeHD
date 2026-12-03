#!/usr/bin/env python3
"""rc_page_job.py - hardware proof of the release crash RECORD (#321, child of #290, D-arch-87), in ONE console job.
Phase 1: the test build t321allr (H720_RCTEST=stop:900:ALL) is uploaded as D:\\rctest.bin and launched (hw.py's ensure_build refuses release images, so the
upload + launch_net of rc_reboot_job.py); at frame 900 it forces a kernel stop, whose record is written to EVERY candidate page the console maps
(96, 112, 80 and 63 MB). When the dev build answers again the job peeks the four pages and prints them: a page that still holds the 'R290' magic survived the
SMC reset + the dashboard + the dev boot.
Phase 2 (only if a page survived): the build t321p<i>r that forces that page is launched twice. Launch 1 stops and leaves the record, launch 2 reads it at
ini_load, writes D:\\crashes\\crash0001.txt and stops again. The report is pulled to telemetry/321/ and must read SEQ 1, KeBugCheckEx, code 00000290, p1..p4 = 1..4.
RESULT lines: PAGES (the peek data), RECORD ok | FAILED, NO PAGE SURVIVES (exit 6: hand the data to the PM). Console silence = HANG (exit 3, latch kept).
The builds' files must be in the mirror's builds/. D:\\rctest.bin stays on the console (hw.py has no delete)."""
import os, re, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAME = 'rctest.bin'
CAND = (0x06000000, 0x07000000, 0x05000000, 0x03F00000)          # src/crash_rel.c rc_phys
MAGIC = bytes.fromhex('52323930')                                # 'R290' as stored (0x30393252 little endian)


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


def survivors(pages):
    """pages: {index: bytes}. -> indexes whose bytes start with the magic and carry the 160-byte length"""
    return [i for i, b in sorted(pages.items()) if b[:4] == MAGIC and int.from_bytes(b[4:8], 'little') == 160]


def verify(text):
    return (text.startswith('R290 SEQ=00000001\r\nKeBugCheckEx code=00000290 p1=00000001 p2=00000002 p3=00000003 p4=00000004 caller=')
            and 'stack words=' in text)


def main(argv, hw=None, C=None):
    if hw is None: hw, C = load()
    t0 = time.time()
    tok = hw.acquire('pm', task='rc_page', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    hw.OWNER, hw.TOKEN = 'pm', t
    print('before: build', C.ping_held(), flush=True)

    def stop_hang(res):
        code = C.hang(res)
        try: hw.release('pm', t)
        except Exception as e: print('release failed', e, flush=True)
        return code
    upload(hw, 't321allr'); time.sleep(3)
    res = launch_and_wait(hw, C, t0, 'phase 1: stop, record to every mapped page')
    if not res['back']: return stop_hang(res)
    pages = {}
    for i, p in enumerate(CAND):
        try: pages[i] = bytes.fromhex(hw.peek(hex(0x80000000 + p), 48)['hex'])
        except Exception as e: print('peek', i, 'failed:', str(e)[:150], flush=True)
        print('PAGES %d phys 0x%08X: %s' % (i, p, pages[i].hex() if i in pages else 'unreadable'), flush=True)
    ok = survivors(pages)
    if not ok:
        print('RESULT NO PAGE SURVIVES: %s' % {i: (pages[i][:8].hex() if i in pages else None) for i in range(4)}, flush=True)
        try: hw.release('pm', t)
        except Exception as e: print('release failed', e, flush=True)
        return 6
    i = ok[0]; print('RESULT PAGE survives: candidate %d (phys 0x%08X); all survivors %s' % (i, CAND[i], ok), flush=True)
    upload(hw, 't321p%dr' % i); time.sleep(3)
    for k in (1, 2):
        res = launch_and_wait(hw, C, t0, 'phase 2: launch %d of 2' % k)
        if not res['back']: return stop_hang(res)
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
