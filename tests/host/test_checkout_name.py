"""The console tools work from a checkout in any folder (not only Halo720Project/mod).

Copies the top-level tools/*.py into <tmp>/proj/<name>/tools and checks that a local= / command path written as
mod/... resolves into that checkout in hw.py, xbox_agent.py and agent_cmd.py, and that the agent refuses command
paths outside the project folder (drive parts, '..', a symlink out)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PROBE = r'''
import json, os, sys
sys.path.insert(0, os.path.join(os.getcwd(), 'tools'))
import hw, xbox_agent, agent_cmd
out = {'hw_modrel': hw.modrel(), 'hw_local': list(hw._local('mod/telemetry/x.bin')),
       'ag_modrel': xbox_agent.MODREL, 'ag_xbe': xbox_agent.ppath('mod/builds/t.xbe'),
       'ag_inbox': xbox_agent.ppath('agent/inbox'), 'map_sym': agent_cmd.map_sym('probe_sym'), 'refused': {}}
for bad in ('../../etc/passwd', '/etc/x', 'C:/x', 'mod/..\\..\\x', 'mod/D:/x', 'mod/x::$DATA', 'mod/out/x'):
    try: xbox_agent.ppath(bad); out['refused'][bad] = False
    except ValueError: out['refused'][bad] = True
    try: hw._local(bad); out['refused']['hw ' + bad] = False
    except hw.HwError: out['refused']['hw ' + bad] = True
print('JSON ' + json.dumps(out))
'''


def probe(name):
    """run the tools from <tmp>/proj/<name>; returns (temp dir, result dict, proj, checkout)"""
    tmp = tempfile.TemporaryDirectory()
    proj = Path(tmp.name) / 'proj'
    checkout = proj / name
    (checkout / 'tools').mkdir(parents=True)
    for p in (ROOT / 'tools').glob('*.py'):
        shutil.copy(p, checkout / 'tools' / p.name)
    (proj / 'agent').mkdir()
    (proj / 'agent' / 'deployed.txt').write_text('2026-11-28 mod/builds/t.xbe\n')
    (checkout / 'builds').mkdir()
    (checkout / 'builds' / 't.map').write_text('00123456 probe_sym\n')
    (Path(tmp.name) / 'outside').mkdir()
    os.symlink(Path(tmp.name) / 'outside', checkout / 'out')                # mod/out/x leaves the project folder
    env = dict(os.environ)
    env.pop('HW_AGENT_DIR', None)
    r = subprocess.run([sys.executable, '-c', PROBE], cwd=checkout, env=env, capture_output=True, text=True, timeout=120)
    line = [l for l in r.stdout.splitlines() if l.startswith('JSON ')]
    if r.returncode or not line:
        tmp.cleanup()
        raise AssertionError(r.stderr[-3000:])
    return tmp, json.loads(line[0][5:]), proj, checkout


class CheckoutName(unittest.TestCase):
    def check(self, name):
        tmp, out, proj, checkout = probe(name)
        with tmp:
            self.assertEqual((out['hw_modrel'], out['ag_modrel']), (name, name))
            self.assertEqual(out['hw_local'][0], name + '/telemetry/x.bin')
            self.assertEqual(Path(out['hw_local'][1]), checkout / 'telemetry' / 'x.bin')
            self.assertEqual(Path(out['ag_xbe']), checkout / 'builds' / 't.xbe')
            self.assertEqual(Path(out['ag_inbox']), proj / 'agent' / 'inbox')
            self.assertEqual(out['map_sym'], 0x123456)
            self.assertEqual(len(out['refused']), 14)
            self.assertTrue(all(out['refused'].values()), out['refused'])

    def test_mod_prefix_maps_to_any_checkout_folder(self):
        self.check('HaloCeHD')

    def test_checkout_named_mod_still_works(self):
        self.check('mod')


if __name__ == '__main__':
    unittest.main()
