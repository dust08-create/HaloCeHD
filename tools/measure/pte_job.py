#!/usr/bin/env python3
"""pte_job.py BUILD - task-008: check every dev-cave PTE through the build manifest's image_end."""
import argparse
import json
import os
import struct
import sys
import time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import deploy_safety as DS

CAVE_START = 0x3B5000
PAGE = 0x1000
MAX_PEEK = 512


def image_end(manifest):
    value = manifest['image_end']
    end = int(value, 0) if isinstance(value, str) else int(value)
    if end <= CAVE_START or end % PAGE or end > 0x80000000:
        raise ValueError('image_end must be page-aligned and above 0x3B5000 in the title address space')
    return end


def pte_address(va):
    return 0xC0000000 + (va >> 12) * 4


def peek_ranges(end):
    size = (end - CAVE_START) // PAGE * 4
    first = pte_address(CAVE_START)
    return [(first + offset, min(MAX_PEEK, size - offset)) for offset in range(0, size, MAX_PEEK)]


def decode(data, end):
    """Little-endian x86 PTEs. Only present entries name frames; the forbidden range is inclusive.
    Missing pages are listed separately, as in the task-008 manual check; FAIL means a forbidden present frame.
    """
    end = image_end({'image_end': end})
    if len(data) != (end - CAVE_START) // PAGE * 4:
        raise ValueError('short/extra PTE read: expected %d bytes, got %d' % ((end - CAVE_START) // PAGE * 4, len(data)))
    pages = []
    for i, (pte,) in enumerate(struct.iter_unpack('<I', data)):
        pages.append({'va': CAVE_START + i * PAGE, 'pte': pte, 'present': bool(pte & 1), 'frame': pte >> 12})
    forbidden = [p for p in pages if p['present'] and 0x61 <= p['frame'] <= 0x19A5]
    return {'pass': not forbidden, 'pages': pages, 'forbidden': forbidden,
            'not_present': [p['va'] for p in pages if not p['present']]}


def wait_healthy(hw, build, timeout=180):
    """Two fresh pongs on the requested build with forward-moving presents, before any PTE peeks."""
    deadline = time.monotonic() + timeout
    previous = None
    while time.monotonic() < deadline:
        h = hw.health()
        if h.get('console_down'): raise hw.HwError('console is latched; PM must clear it before the PTE job')
        p = h.get('pong') or {}
        if h.get('health') == 'alive' and p.get('build') == build:
            if previous and hw._pongs_advance(previous, p): return p
            previous = p
        else: previous = None
        time.sleep(2)
    raise hw.HwError('no healthy advancing pong from %s within %d s' % (build, timeout))


def range_refusal(builds_dir, build, proof):
    """#150: (refusal text or None, proof_needed). The first step of this job puts the build on the console, so an image past the
    hardware-checked end (sidecar image_end > hw_checked_image_end) is refused here, before the console is touched, unless the PM
    passes --image-range-proof (this run IS the proof). Then the deploy carries image_range_proof to the agent."""
    bad = DS.image_range_problem(os.path.join(builds_dir, build + '.xbe'))
    if not bad: return None, False
    if proof: return None, True
    return 'refused, nothing sent to the console: %s (pass --image-range-proof to deploy it for the PTE check)' % bad, False


def deploy(hw, build, proof):
    if not proof: return hw.ensure_build(build)
    p = (hw.health().get('pong') or {})
    if p.get('build') == build: return {'already running': build}
    try: return hw.agent('deploy_net', hw.DEPLOY_WAIT, resumable=True, xbe='mod/builds/%s.xbe' % build, image_range_proof=True)
    finally: del hw._VPAD[:]                                                   # the reboot clears vpad (as ensure_build)


def run(hw, build, end, proof=False):
    print('ensure_build', deploy(hw, build, proof), flush=True)
    print('healthy pong', wait_healthy(hw, build), flush=True)
    data = bytearray()
    for addr, size in peek_ranges(end):
        reply = bytes.fromhex(hw.peek(addr, size)['hex'])
        if len(reply) != size: raise ValueError('short peek at %#x: expected %d bytes, got %d' % (addr, size, len(reply)))
        data.extend(reply)
    result = decode(data, end)
    print('%s: %d PTEs, VA %#x..%#x, first PTE %#x; %d present frames in forbidden 0x61..0x19A5' %
          ('PASS' if result['pass'] else 'FAIL', len(result['pages']), CAVE_START, end - 1,
           pte_address(CAVE_START), len(result['forbidden'])), flush=True)
    for p in result['forbidden']:
        print('  FAIL VA %#x PTE %#010x frame %#x' % (p['va'], p['pte'], p['frame']), flush=True)
    print('not-present pages inside image: %s' % (', '.join('%#x' % va for va in result['not_present']) or 'none'), flush=True)
    return 0 if result['pass'] else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build')
    ap.add_argument('--image-range-proof', action='store_true', help='deploy a build whose image_end is past the hardware-checked end (this run obtains the proof)')
    a = ap.parse_args(argv)
    builds = os.path.join(os.environ.get('HW_DATA_DIR') or MOD, 'builds')
    refusal, proof = range_refusal(builds, a.build, a.image_range_proof)        # static, before hw is even imported: no lease, no console traffic
    if refusal: print('PTE check ' + refusal, flush=True); return 2
    import hw
    try:
        with open(os.path.join(builds, a.build + '.json')) as f: end = image_end(json.load(f))
        token = hw.acquire('pm', task='008 PTE read', ttl=1800)['token']
        hw.OWNER, hw.TOKEN = 'pm', token
        try: return run(hw, a.build, end, proof)
        finally:
            try: print('release', hw.release('pm', token), flush=True)
            except hw.HwError as e: print('release failed:', e, flush=True)
    except hw.ConsoleDown as e: print(str(e), flush=True); return 3
    except (hw.HwError, OSError, ValueError, KeyError) as e: print('PTE check failed:', str(e), flush=True); return 2


if __name__ == '__main__':
    sys.exit(main())
