"""The console tools work from a checkout in any folder (not only Halo720Project/mod).

Copies the top-level tools/*.py into <tmp>/proj/HaloCeHD/tools and checks that a local= / command path written as
mod/... resolves into that checkout in hw.py, xbox_agent.py and agent_cmd.py."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PROBE = r'''
import os, sys
sys.path.insert(0, os.path.join(os.getcwd(), 'tools'))
import hw, xbox_agent, agent_cmd
print('HW', hw.MODREL, hw._local('mod/telemetry/x.bin')[0], hw._local('mod/telemetry/x.bin')[1])
print('AG', xbox_agent.MODREL, xbox_agent.ppath('mod/builds/t.xbe'), xbox_agent.ppath('agent/inbox'))
'''


class CheckoutName(unittest.TestCase):
    def test_mod_prefix_maps_to_any_checkout_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / 'proj'
            checkout = proj / 'HaloCeHD'
            (checkout / 'tools').mkdir(parents=True)
            for p in (ROOT / 'tools').glob('*.py'):
                shutil.copy(p, checkout / 'tools' / p.name)
            env = dict(os.environ)
            env.pop('HW_AGENT_DIR', None)
            r = subprocess.run([sys.executable, '-c', PROBE], cwd=checkout, env=env,
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr[-3000:])
            lines = dict(l.split(' ', 1) for l in r.stdout.splitlines() if l[:3] in ('HW ', 'AG '))
            hw_modrel, hw_rel, hw_path = lines['HW'].split(' ')
            self.assertEqual((hw_modrel, hw_rel), ('HaloCeHD', 'HaloCeHD/telemetry/x.bin'))
            self.assertEqual(Path(hw_path), checkout / 'telemetry' / 'x.bin')
            ag_modrel, ag_xbe, ag_inbox = lines['AG'].split(' ')
            self.assertEqual(ag_modrel, 'HaloCeHD')
            self.assertEqual(Path(ag_xbe), checkout / 'builds' / 't.xbe')
            self.assertEqual(Path(ag_inbox), proj / 'agent' / 'inbox')


if __name__ == '__main__':
    unittest.main()
