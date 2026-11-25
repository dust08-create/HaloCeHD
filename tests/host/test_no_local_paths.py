"""Fail while local paths/addresses remain in tracked files."""
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]

WINDOWS_PATH = re.compile(r'c:[\\/]users[\\/]', re.IGNORECASE)
LAN_ADDRESS = re.compile(r'\b192\.168\.\d{1,3}\.\d{1,3}\b')


class NoLocalPaths(unittest.TestCase):
    def test_no_local_paths(self):
        tracked = subprocess.check_output(
            ['git', 'ls-files'], cwd=ROOT, text=True).splitlines()
        offenders = {}
        for rel in tracked:
            path = ROOT / rel
            if path.resolve() == Path(__file__).resolve():
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if b'\x00' in data:
                continue
            try:
                text = data.decode('utf-8')
            except UnicodeDecodeError:
                continue
            hits = []
            for lineno, line in enumerate(text.splitlines(), 1):
                if WINDOWS_PATH.search(line) or LAN_ADDRESS.search(line):
                    hits.append(f'line {lineno}: {line.strip()}')
            if hits:
                offenders[rel] = hits
        report = '\n'.join(
            f'{rel}:\n  ' + '\n  '.join(hits)
            for rel, hits in sorted(offenders.items()))
        self.assertEqual(offenders, {},
                         'local paths/addresses found:\n' + report)


if __name__ == '__main__':
    unittest.main()
