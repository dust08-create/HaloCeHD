"""#151: no console window may pop up on the owner's PC while console jobs run. Every subprocess spawn under tools/ must pass
creationflags built by deploy_safety.win_flags() (CREATE_NO_WINDOW on Windows, 0 elsewhere) or the literal 0x08000000, or be a file
named in WSL_SIDE below with the reason it never runs as a Windows process. The check reads the source (ast): no spawn is run."""
import ast
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import deploy_safety as DS

SPAWN = {('subprocess', n) for n in ('run', 'Popen', 'call', 'check_output', 'check_call')}
NO_FLAGS = {('os', n) for n in ('system', 'startfile', 'popen')}      # cannot carry creationflags: never allowed, even allowlisted
NO_WINDOW = 0x08000000

# file (relative to tools/) -> why it never spawns from a Windows process. An entry covers every spawn in the file.
WSL_SIDE = {
    'build.py': 'the build driver shim: `python build.py` hands the caller console to h720-build (a hidden console would swallow its output)',
    'cpu_slots.py': '`run` passes the caller console through to the command it slots (a hidden console would swallow its output)',
    'packet_runner.py': '`chunk` re-runs itself per packet and passes the caller console through (a hidden console would swallow the output)',
    'check_isa.py': 'objdump / nasm host check; Linux toolchain, run by the gate in WSL',
    'packet_check.py': 'clang syntax check of work packets; Linux toolchain, WSL only',
    'packet_make.py': 'makes work packets from the WSL checkout (git, clang)',
    'measure/sim/gov_sim.py': 'gcc-built host simulation; Linux only',
    're/re.py': 'runs the gate binary (gate/target/release/gate[.exe]) and passes the caller console through',
}


def _name(n):
    return (n.value.id, n.attr) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) else None


def _has_flag(expr):
    for n in ast.walk(expr):
        if isinstance(n, ast.Call) and (getattr(n.func, 'attr', None) == 'win_flags' or getattr(n.func, 'id', None) == 'win_flags'):
            return True
        if isinstance(n, ast.Constant) and n.value == NO_WINDOW:
            return True
    return False


def unflagged(path):
    """[(line, call)] of the spawns in the file at `path` that lack a no-window creationflags"""
    out = []
    for n in ast.walk(ast.parse(Path(path).read_text(encoding='utf-8'), str(path))):
        if not isinstance(n, ast.Call): continue
        f = _name(n.func)
        if f in NO_FLAGS: out.append((n.lineno, '%s.%s' % f))
        elif f in SPAWN or (f and f[0] == 'asyncio' and f[1].startswith('create_subprocess')):
            kw = [k.value for k in n.keywords if k.arg == 'creationflags']
            if not kw or not _has_flag(kw[0]): out.append((n.lineno, '%s.%s' % f))
    return out


class NoWindow(unittest.TestCase):
    def test_every_spawn_is_hidden(self):
        bad = []
        files = sorted(list((ROOT / 'tools').rglob('*.py')) + list((ROOT / 'tools').rglob('*.pyw')))
        self.assertTrue(files)
        for p in files:
            rel = p.relative_to(ROOT / 'tools').as_posix()
            for line, call in unflagged(p):
                if rel in WSL_SIDE and not call.startswith('os.'): continue
                bad.append('tools/%s:%d %s lacks creationflags=win_flags()' % (rel, line, call))
        self.assertEqual(bad, [], '\n'.join(bad))

    def test_allowlist_is_live(self):
        """an allowlisted file must exist, have a reason, and still spawn something (a stale entry hides a future spawn)"""
        for rel, why in WSL_SIDE.items():
            p = ROOT / 'tools' / rel
            self.assertTrue(p.is_file(), rel)
            self.assertTrue(why.strip(), rel)
            self.assertTrue(unflagged(p), '%s no longer spawns an unflagged process: drop it from WSL_SIDE' % rel)

    def test_win_flags(self):
        with mock.patch.object(DS.os, 'name', 'nt'):
            self.assertEqual(DS.win_flags(), NO_WINDOW)
            self.assertEqual(DS.win_flags(0x200), NO_WINDOW | 0x200)        # CREATE_NEW_PROCESS_GROUP is kept
        with mock.patch.object(DS.os, 'name', 'posix'):
            self.assertEqual(DS.win_flags(0x200), 0)

    def test_checker_catches_a_bare_spawn(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / 'x.py'
            f.write_text("import subprocess\nsubprocess.run(['a'])\nsubprocess.run(['a'], creationflags=0)\n"
                         "subprocess.run(['a'], creationflags=win_flags())\nsubprocess.Popen(['a'], creationflags=DS.win_flags(8))\n")
            self.assertEqual([l for l, _ in unflagged(f)], [2, 3])


if __name__ == '__main__':
    unittest.main()
