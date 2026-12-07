"""#455: the orphan sweep kills an old gate process whose chain has no live claude.exe, and leaves live chains, the console agent
and young processes alone; old %TEMP%\\gate-checks-* dirs go, fresh ones stay. The sweep function runs for real with a recording
kill; one test also starts a real process and kills it."""
import os, subprocess, sys, tempfile, time, unittest, shutil
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tools'))
import gate_sweep as S

NOW = 1_000_000.0
OLD = NOW - 3600


def P(pid, ppid, name, started=OLD, cmd=''):
    return {'pid': pid, 'ppid': ppid, 'name': name, 'started': started, 'cmd': cmd}


class Sweep(unittest.TestCase):
    def run_sweep(self, procs, tmp=None):
        killed = []
        tmp = tmp or tempfile.mkdtemp(prefix='sw455_'); self.addCleanup(shutil.rmtree, tmp, True)
        lines = []
        k, r = S.sweep(procs, NOW, tmp, kill=killed.append, say=lines.append)
        self.assertEqual(k, killed); return killed, r, lines

    def test_an_old_orphan_is_killed_with_one_line_each(self):
        procs = [P(10, 999, 'gate.exe'), P(11, 10, 'cargo.exe'), P(12, 11, 'rustc.exe'), P(13, 999, 'checks-1a2b.exe')]
        killed, _, lines = self.run_sweep(procs)
        self.assertEqual(sorted(killed), [10, 11, 12, 13]); self.assertEqual(len(lines), 4)
        self.assertIn('killed pid 10 gate.exe', lines[0])

    def test_a_live_chain_is_left_alone(self):
        procs = [P(1, 0, 'claude.exe'), P(2, 1, 'powershell.exe'), P(10, 2, 'gate.exe'), P(11, 10, 'cargo.exe'), P(12, 11, 'rustc.exe')]
        self.assertEqual(self.run_sweep(procs)[0], [])

    def test_the_console_agent_and_other_names_are_never_killed(self):
        procs = [P(5, 0, 'agent_supervisor.pyw'), P(6, 5, 'pythonw.exe', cmd='pythonw tools/agent_supervisor.pyw'), P(7, 6, 'cargo.exe'),
                 P(8, 999, 'python.exe', cmd='python tools/xbox_agent.py'), P(9, 999, 'git.exe'), P(14, 999, 'claude.exe')]
        self.assertEqual(self.run_sweep(procs)[0], [])

    def test_a_young_orphan_is_left_alone(self):
        self.assertEqual(self.run_sweep([P(10, 999, 'gate.exe', started=NOW - 600)])[0], [])
        self.assertEqual(self.run_sweep([P(10, 999, 'gate.exe', started=NOW - 1300)])[0], [10])

    def test_old_temp_dirs_go_and_new_ones_stay(self):
        tmp = tempfile.mkdtemp(prefix='sw455t_'); self.addCleanup(shutil.rmtree, tmp, True)
        for n in ('gate-checks-old', 'gate-checks-new', 'other-old'): os.makedirs(os.path.join(tmp, n))
        for n in ('gate-checks-old', 'other-old'): os.utime(os.path.join(tmp, n), (OLD, OLD))
        os.utime(os.path.join(tmp, 'gate-checks-old'), (NOW - 3 * 86400, NOW - 3 * 86400))
        os.utime(os.path.join(tmp, 'gate-checks-new'), (NOW - 60, NOW - 60))
        killed, removed, _ = self.run_sweep([], tmp)
        self.assertEqual([os.path.basename(d) for d in removed], ['gate-checks-old'])
        self.assertEqual(sorted(os.listdir(tmp)), ['gate-checks-new', 'other-old'])

    def test_the_real_kill_ends_a_real_process(self):
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(p.kill)
        S.kill(p.pid); p.wait(timeout=20)
        self.assertIsNotNone(p.poll())


if __name__ == '__main__':
    unittest.main()
