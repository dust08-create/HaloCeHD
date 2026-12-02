#!/usr/bin/env python3
"""test_ini_vsync.py - #288 (D-arch-77): V-sync OFF (uncapped) is gone. The VSYNC rows are 0 ON / 1 SOFT / 2 ADAPTIVE under the keys vsyn3_menu / vsyn3_sp /
vsyn3_mp; an older ini's vsync_* line (0 OFF 1 ON 2 SOFT 3 ADAPTIVE) is rewritten by the shipping ini cleaner (src/fsx.c fx_ini_clean, which calls
fx_ini_vs3) before the asm ini_load parses it: OFF loads as ON, the others keep their choice. The real functions are cut out of fsx.c and compiled with gcc (no copy,
no stub). The menu half (the list has 3 entries, ON first) is checked in tests/emu_menu.py. Plain unittest."""
import shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def cut(src, head):
    """the text of the C function starting at the line `head`, to its closing brace at column 0"""
    a = src.index(head)
    b = src.index('\n}\n', a) + 3
    return src[a:b]


HARNESS = r'''
#include <stdio.h>
#include <string.h>
typedef unsigned char u8; typedef unsigned int u32;
%s
%s
int main(void)
{
    static u8 b[4096]; int n;
    n = (int)fread(b, 1, sizeof b - 1, stdin); b[n] = 0;
    fx_ini_clean(b, (u32)n);
    fputs((const char *)b, stdout);
    return 0;
}
'''


class IniVsync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = shutil.which('gcc') or shutil.which('cc')
        if not cc: raise unittest.SkipTest('no C compiler on this host')
        src = (ROOT / 'src' / 'fsx.c').read_text()
        code = HARNESS % (cut(src, 'static void fx_ini_vs3('), cut(src, 'static void fx_ini_clean('))
        cls.td = tempfile.TemporaryDirectory()
        c, exe = Path(cls.td.name) / 't.c', Path(cls.td.name) / 't'
        c.write_text(code)
        r = subprocess.run([cc, '-O2', '-Wall', '-o', str(exe), str(c)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        cls.exe = exe

    @classmethod
    def tearDownClass(cls): cls.td.cleanup()

    def clean(self, text):
        return subprocess.run([str(self.exe)], input=text.encode(), capture_output=True, check=True).stdout.decode()

    def test_old_off_loads_as_on(self):
        for k in ('menu', 'sp', 'mp'):
            self.assertEqual(self.clean('vsync_%s=0\n' % k), 'vsyn3_%s=0\n' % k)

    def test_old_values_keep_their_choice(self):
        # old 1 ON, 2 SOFT, 3 ADAPTIVE -> list positions 0, 1, 2
        for old, new in ((1, 0), (2, 1), (3, 2)):
            self.assertEqual(self.clean('vsync_sp=%d\r\n' % old), 'vsyn3_sp=%d\r\n' % new)

    def test_value_past_adaptive_stays_past_the_list(self):
        # 4 (never valid) -> 3: >= the list count 3, the asm ini_load clamp drops it (row stays ON)
        self.assertEqual(self.clean('vsync_mp=4\n'), 'vsyn3_mp=3\n')

    def test_same_length_and_other_lines_untouched(self):
        ini = 'res_sp=3\nvsync_menu=003 ;x\nfps_sp=1\n; vsync_sp=3\nvsync_mp=abc\n'
        out = self.clean(ini)
        self.assertEqual(len(out), len(ini))
        self.assertEqual(out.split('\n')[0], 'res_sp=3')
        self.assertEqual(out.split('\n')[1], 'vsyn3_menu=002 ;x')
        self.assertEqual(out.split('\n')[2], 'fps_sp=1')
        self.assertEqual(out.split('\n')[3], '; vsync_sp=3')               # a comment stays
        self.assertEqual(out.split('\n')[4], ';sync_mp=abc')                # junk becomes a comment, as before

    def test_new_keys_pass_through(self):
        ini = 'vsyn3_menu=2\nvsyn3_sp=1\nvsyn3_mp=0\n'
        self.assertEqual(self.clean(ini), ini)


if __name__ == '__main__':
    unittest.main()
