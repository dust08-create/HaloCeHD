"""deploy_safety.py - the pure checks behind a console deploy (#72). Shared by tools/xbox_agent.py (runs them on the PC around
the upload) and tools/hw.py (the standing default build, the boot record). No console traffic and no state in here.

Incident 11-29 14:25: a restore deployed builds/t215p.xbe as test.xbe, 7,168 B short; good.xbe was the same build, so the
console's boot guard (src/dev/hang.c) had no different fallback to fall back to, and the console looped."""
import json
import os
import struct
import subprocess
import zlib

BANNED_BUILDS = {'t215p'}                          # never the fallback or the standing default (pre-migration; boot-looped 11-29, #72)
BG_MAGIC = 0x47423748                              # src/dev/hang.c struct bg_rec: u32 magic, u32 state, char cur[40], char bad[40]
BG_STATES = {0: 'clear (the last boot was healthy or reset)', 1: 'pending (an attempt that never reached healthy)', 2: 'planned relaunch'}
BOOT_FLG = 'h720boot.flg'


class Unsafe(RuntimeError):
    """a deploy refused on the PC before it can reach the console's boot path"""


_CRC = {}                                          # path -> (mtime_ns, size, crc32)


def crc32_file(path):
    st = os.stat(path); key = (st.st_mtime_ns, st.st_size); hit = _CRC.get(path)
    if hit and hit[:2] == key: return hit[2]
    with open(path, 'rb') as f: crc = zlib.crc32(f.read()) & 0xFFFFFFFF
    _CRC[path] = key + (crc,)
    return crc


def known_builds(builds_dir):
    """{crc32: tag} of every builds/<tag>.xbe that has its builds/<tag>.json sidecar (a build the build tool made)"""
    out = {}
    try: names = sorted(os.listdir(builds_dir))
    except OSError: return out
    for n in names:
        if n.endswith('.xbe') and os.path.isfile(os.path.join(builds_dir, n[:-4] + '.json')):
            try: out.setdefault(crc32_file(os.path.join(builds_dir, n)), n[:-4])
            except OSError: pass
    return out


def fallback_problem(new_tag, good_tag, why=None):
    """None when D:\\good.xbe may stay the boot guard's fallback for a deploy of new_tag, else the reason. good_tag None = unknown
    (not on the console, or not any known build); why says which."""
    if good_tag is None: return 'good.xbe is %s: the fallback must be a known build (builds/<tag>.xbe with its .json); run set_good first' % (why or 'unknown')
    if good_tag == new_tag: return 'good.xbe holds %s, the build being deployed: the boot guard would have no different fallback; run set_good with another known-good build' % new_tag
    if good_tag in BANNED_BUILDS: return 'good.xbe holds %s, a banned build (%s): run set_good with a known-good build' % (good_tag, ', '.join(sorted(BANNED_BUILDS)))
    return None


def parse_boot_flg(b):
    """D:\\h720boot.flg -> {state, cur, bad, ...}; torn / foreign contents say so"""
    if len(b) < 88: return {'raw_len': len(b), 'note': 'short (%d B of 88): torn or not a boot record' % len(b), 'hex': b.hex()}
    magic, state, cur, bad = struct.unpack_from('<II40s40s', b, 0)
    s = lambda x: x.split(b'\0')[0].decode('latin-1')
    out = {'magic_ok': magic == BG_MAGIC, 'state': state, 'state_text': BG_STATES.get(state, 'unknown'), 'attempt': s(cur), 'known_bad': s(bad)}
    if magic != BG_MAGIC: out['hex'] = b[:88].hex()
    return out


def default_build_problem(tag, builds_dir, repo, dev_tag=None):
    """None when `tag` may be the standing default build ("restore default"), else why not. The default is a fresh build from main
    (its sidecar's commit is on origin/main, tree clean) or the build now installed as dev.xbe (dev_tag): never a dated file in builds/."""
    if tag in BANNED_BUILDS: return '%s is banned (%s)' % (tag, ', '.join(sorted(BANNED_BUILDS)))
    if dev_tag and tag == dev_tag: return None
    try:
        with open(os.path.join(builds_dir, tag + '.json')) as f: meta = json.load(f)
    except (OSError, ValueError): return 'builds/%s.json is missing or unreadable: not a build the build tool made' % tag
    c = meta.get('commit')
    if meta.get('dirty') or not isinstance(c, str) or len(c) < 7 or not all(x in '0123456789abcdef' for x in c):
        return 'builds/%s.json: a dirty tree or no commit: not a build of main' % tag
    try: rc = subprocess.run(['git', 'merge-base', '--is-ancestor', c, 'origin/main'], cwd=repo, capture_output=True, timeout=20).returncode
    except (OSError, subprocess.SubprocessError): return 'git cannot be run here: cannot tell that %s (commit %s) is on origin/main' % (tag, c[:8])
    if rc == 0: return None
    return '%s (commit %s) is %s: the default must be a fresh build of main, or the build installed as dev.xbe (%s)' % (
        tag, c[:8], 'not on origin/main' if rc == 1 else 'unknown to this git (rc %d)' % rc, dev_tag or 'unknown')
