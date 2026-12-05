"""deploy_safety.py - the pure checks behind a console deploy (#72). Shared by tools/xbox_agent.py (runs them on the PC around
the upload) and tools/hw.py (the standing default build, the boot record). No console traffic and no state in here.

Incident 11-29 14:25: a restore deployed builds/t215p.xbe as test.xbe, 7,168 B short; good.xbe was the same build, so the
console's boot guard (src/dev/hang.c) had no different fallback to fall back to, and the console looped."""
import json
import os
import re
import shutil
import struct
import subprocess
import zlib

WSL_DISTRO = 'Ubuntu-24.04'  # #123: the PC has no git.exe, only wsl.exe: the repo work runs in this distro on /mnt/c
WIN_PATH = re.compile(r'([A-Za-z]):[\\/](.*)', re.S)
WSL_PATH = re.compile(r'/mnt/([a-z])(?:/(.*))?', re.S)


def to_wsl(p):
    """C:\\a\\b -> /mnt/c/a/b; anything that is not a drive path (a ref name, /tmp/x, a relative path) is returned as it is"""
    m = WIN_PATH.fullmatch(str(p))
    return '/mnt/%s/%s' % (m.group(1).lower(), m.group(2).replace('\\', '/')) if m else str(p)


def from_wsl(p):
    """/mnt/c/a/b -> C:\\a\\b (the inverse of to_wsl); other paths are returned as they are"""
    m = WSL_PATH.fullmatch(str(p))
    return '%s:\\%s' % (m.group(1).upper(), (m.group(2) or '').replace('/', '\\')) if m else str(p)


def git_argv(mod):
    """#123/#146: (argv prefix, is_wsl), the one place that says how git is run. Native git when it is on PATH, else wsl.exe running git in WSL_DISTRO on the mirror as /mnt/c/... (the PC as it is)"""
    g = shutil.which('git')
    if g:
        return [g, '-C', str(mod)], False
    w = shutil.which('wsl.exe') or shutil.which('wsl')
    if w:
        return [w, '-d', WSL_DISTRO, '--exec', 'git', '-C', to_wsl(mod)], True       # --exec: every argument literal (`--` alone runs them through the shell: $HOME expands, `;` splits)
    raise OSError('no git and no wsl.exe on PATH')


def win_flags(extra=0):
    """#151: subprocess creationflags for a PC-side spawn: CREATE_NO_WINDOW (0x08000000) on Windows, so no console window pops up on the
    owner's screen while jobs run; `extra` (e.g. CREATE_NEW_PROCESS_GROUP) is OR'ed in. 0 elsewhere (POSIX Popen takes creationflags=0)."""
    return (extra | 0x08000000) if os.name == 'nt' else 0

BANNED_BUILDS = {'t215p'}                          # never the fallback or the standing default (pre-migration; boot-looped 11-29, #72)
BG_MAGIC = 0x47423748                              # src/dev/hang.c struct bg_rec: u32 magic, u32 state, char cur[40], char bad[40]
BG_STATES = {0: 'clear (the last boot was healthy or reset)', 1: 'pending (an attempt that never reached healthy)', 2: 'planned relaunch', 3: 'crash after healthy (a strike at the next boot)'}
HW_IMAGE_END_FLOOR = 0x465000                      # = gate/crates/build/src/flavour.rs HW_IMAGE_END (a test keeps them equal); sidecars of builds made before the raise still say 0x425000
BOOT_FLG = 'h720boot.flg'
BG_STAGES = {0: 'none recorded (an older record, or nothing written)', 1: 'ini_load entered, watchdog armed', 2: 'ini read, boot-guard record written (stopped before the first Present)',
             3: 'boot guard decided', 4: 'first Present reached (stopped before healthy)', 5: 'healthy (60 s, 600 Presents, a load)'}   # src/dev/hang.c HS_*


class Unsafe(RuntimeError):
    """a deploy refused on the PC before it can reach the console's boot path"""


_CRC = {}                                          # path -> (mtime_ns, size, crc32)


def crc32_file(path):
    st = os.stat(path); key = (st.st_mtime_ns, st.st_size); hit = _CRC.get(path)
    if hit and hit[:2] == key: return hit[2]
    with open(path, 'rb') as f: crc = zlib.crc32(f.read()) & 0xFFFFFFFF
    _CRC[path] = key + (crc,)
    return crc


def _builds(builds_dir):
    """(tag, path) of every builds/<tag>.xbe that has its builds/<tag>.json sidecar (a build the build tool made), plus every banned tag's xbe"""
    try: names = sorted(os.listdir(builds_dir))
    except OSError: return
    for n in names:
        tag = n[:-4]
        if n.endswith('.xbe') and (tag in BANNED_BUILDS or os.path.isfile(os.path.join(builds_dir, tag + '.json'))): yield tag, os.path.join(builds_dir, n)


def known_crcs(builds_dir, size=None):
    """{crc32: tag} of the known builds (the first tag by name when two are byte-identical). size narrows it by file size first, so only
    the builds that could match are read (the crc of an unchanged file is cached)."""
    out = {}
    for tag, p in _builds(builds_dir):
        try:
            if size is None or os.path.getsize(p) == size: out.setdefault(crc32_file(p), tag)
        except OSError: pass
    return out


def banned_crcs(builds_dir):
    """{crc32: tag} of the banned builds' files: a ban holds for every build with the same bytes, whatever it is named"""
    out = {}
    for tag, p in _builds(builds_dir):
        if tag in BANNED_BUILDS:
            try: out.setdefault(crc32_file(p), tag)
            except OSError: pass
    return out


def fallback_problem(new_crc, good_crc, banned, why=None, good_tag=None, new_tag=None, who='good.xbe'):
    """None when D:\\good.xbe may stay the boot guard's fallback for a deploy of the build with crc new_crc, else the reason. Compares
    crcs, not names. good_crc None = unreadable; why says what is wrong with an unknown one. banned = {crc: tag} (banned_crcs)."""
    if good_crc is None: return '%s is %s: the fallback must be a known build (builds/<tag>.xbe with its .json); run set_good first' % (who, why or 'unreadable')
    if good_crc == new_crc: return '%s holds %s, the build being deployed: the boot guard would have no different fallback; run set_good with another known-good build' % (who, new_tag or 'the same bytes')
    if good_crc in banned: return '%s holds %s, a banned build (%s): run set_good with a known-good build' % (who, banned[good_crc], ', '.join(sorted(BANNED_BUILDS)))
    if why: return '%s is %s: the fallback must be a known build (builds/<tag>.xbe with its .json); run set_good first' % (who, why)
    return None

def image_range_problem(xbe_path):
    """#150: None when the build's image fits the range proven on hardware, else why not. The build tool's sidecar (<xbe>.json, next to
    the .xbe) holds image_end and hw_checked_image_end; an image past the checked end has unverified pages (11-30: t140b, image_end
    0x46A000 over the checked 0x465000, was deployed as the first step of a PTE job and the console crash-looped). Fail closed: a sidecar that
    cannot say is a refusal too. The caller's explicit `image_range_proof` argument skips this (the run that obtains the proof)."""
    side = os.path.splitext(xbe_path)[0] + '.json'; name = os.path.basename(side)
    try:
        with open(side) as f: meta = json.load(f)
        end, lim = [int(meta[k], 0) if isinstance(meta[k], str) else int(meta[k]) for k in ('image_end', 'hw_checked_image_end')]
    except (OSError, ValueError, KeyError, TypeError):
        return '%s is missing or has no image_end / hw_checked_image_end: cannot tell that the image lies in the range checked on hardware' % name
    lim = max(lim, HW_IMAGE_END_FLOOR)                                             # 11-30: t139hw (0x465000) ran healthy for hours; older sidecars carry the old 0x425000
    if end > lim:
        return ('%s: image_end %#x is %d B past the hardware-checked end %#x: pages in that range were never proven on the console; deploy only with '
                'image_range_proof (the PTE job)' % (name, end, end - lim, lim))
    return None


def parse_boot_flg(b):
    """D:\\h720boot.flg -> {state, cur, bad, ...}; torn / foreign contents say so. 88 B = the record before #150, 92 B adds strikes, 100 B (#192) adds stage, prev_stage"""
    if len(b) < 88: return {'raw_len': len(b), 'note': 'short (%d B of 88): torn or not a boot record' % len(b), 'hex': b.hex()}
    magic, state, cur, bad = struct.unpack_from('<II40s40s', b, 0)
    s = lambda x: x.split(b'\0')[0].decode('latin-1')
    out = {'magic_ok': magic == BG_MAGIC, 'state': state, 'state_text': BG_STATES.get(state, 'unknown'), 'attempt': s(cur), 'known_bad': s(bad)}
    if len(b) >= 92: out['strikes'] = struct.unpack_from('<I', b, 88)[0]
    if len(b) >= 100:                                                  # #192: stage = the boot stage at this record's last write, prev_stage = what the previous boot's record held (where it stopped)
        st, pv = struct.unpack_from('<II', b, 92)
        out.update(stage=st, stage_text=BG_STAGES.get(st, 'unknown'), prev_stage=pv, prev_stage_text=BG_STAGES.get(pv, 'unknown'))
    if magic != BG_MAGIC: out['hex'] = b[:88].hex()
    return out


def known_bad_problem(rec, tag):
    """#319: None, or why a promote of `tag` to dev.xbe on D: cannot boot. The boot guard (src/dev/hang.c hg_ini) keeps the image it struck out as `bad`
    ("<leaf>|<tag>", lowercase leaf) until ANOTHER image is struck out; it is keyed by the tag, not the bytes, so redeploying the same tag boots
    good.xbe at once (319-d: t315 struck out 12-02 17:13, redeployed 12-04, back as the fallback after 18.5 s, no crash). rec = parse_boot_flg()."""
    if not isinstance(rec, dict) or not rec.get('magic_ok'): return None
    if (rec.get('known_bad') or '').lower() == 'dev.xbe|%s' % tag.lower():
        return ('the boot guard record on the console has dev.xbe|%s as known bad (struck out earlier): dev.xbe of this tag boots good.xbe at once; deploy the build under a NEW tag' % tag)
    return None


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
    try: rc = subprocess.run(git_argv(repo)[0] + ['merge-base', '--is-ancestor', c, 'origin/main'], capture_output=True, timeout=50, creationflags=win_flags()).returncode   # 50 s: a cold WSL VM start (#123)
    except (OSError, subprocess.SubprocessError): return 'git cannot be run here: cannot tell that %s (commit %s) is on origin/main' % (tag, c[:8])
    if rc == 0: return None
    return '%s (commit %s) is %s: the default must be a fresh build of main, or the build installed as dev.xbe (%s)' % (
        tag, c[:8], 'not on origin/main' if rc == 1 else 'unknown to this git (rc %d)' % rc, dev_tag or 'unknown')
