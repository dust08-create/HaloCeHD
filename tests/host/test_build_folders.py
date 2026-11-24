"""Build release with the dev and playtest source folders absent."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class BuildFolders(unittest.TestCase):
    def test_release_without_optional_folders(self):
        with tempfile.TemporaryDirectory(prefix='release-folders-') as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / 'src', root / 'src',
                            ignore=shutil.ignore_patterns('dev', 'playtest', 'gen'))
            (root / 'tools').mkdir()
            for name in ('build.py', 'build_c.py', 'xbe_add_section.py'):
                shutil.copy2(ROOT / 'tools' / name, root / 'tools' / name)
            (root / 'base').mkdir()
            (root / 'base/defaultHaloCE.xbe').symlink_to(ROOT / 'base/defaultHaloCE.xbe')
            self.assertFalse((root / 'src/dev').exists())
            self.assertFalse((root / 'src/playtest').exists())
            result = subprocess.run([sys.executable, str(root / 'tools/build.py'),
                                     'foldersr', '--dirty'], cwd=root,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((root / 'builds/foldersr.xbe').is_file())


if __name__ == '__main__':
    unittest.main()
