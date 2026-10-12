"""Exercise independent archive recovery and protection against damaged payloads."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent

class BundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.repo = self.base / 'bundle'
        self.repo.mkdir()
        for name in ('bundle.py', 'setup.sh'):
            shutil.copyfile(HERE / name, self.repo / name)
        self.bytes = b'offline integration fixture\n'
        self.path = '/data/local/ostadix-assistant/example.txt'
        self.file = self.repo / 'payload' / self.path.lstrip('/')
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(self.bytes)
        self.manifest = dict(schema=1, fingerprint='fixture-device', directories=[], missing=[],
            bytes=len(self.bytes), files=[dict(path=self.path, group='fixture', type='file',
            mode=0o600, uid=0, gid=0, bytes=len(self.bytes), sha256=hashlib.sha256(self.bytes).hexdigest())])
        (self.repo / 'manifest.json').write_text(json.dumps(self.manifest))

    def tearDown(self): self.temp.cleanup()

    def run_cli(self, *args, repo=None):
        return subprocess.run([sys.executable, str((repo or self.repo) / 'bundle.py'), *map(str,args)],
                              text=True, capture_output=True)

    def test_self_extractor_survives_original_directory_removal(self):
        archive = self.base / 'device.run'
        result = self.run_cli('pack', archive)
        self.assertEqual(result.returncode, 0, result.stderr)
        shutil.rmtree(self.repo)
        restored = self.base / 'restored'
        result = subprocess.run(['sh', str(archive), str(restored)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_cli('verify', repo=restored).returncode, 0)
        staged = self.base / 'stage'
        result = self.run_cli('unpack', staged, repo=restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((staged / self.path.lstrip('/')).read_bytes(), self.bytes)

    def test_corruption_stops_unpack_before_any_staging(self):
        self.file.write_bytes(b'x' * len(self.bytes))
        staged = self.base / 'stage'
        result = self.run_cli('unpack', staged)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SHA-256 mismatch', result.stderr)
        self.assertFalse(staged.exists())

    def test_existing_file_is_preserved_without_overwrite(self):
        staged = self.base / 'stage'
        target = staged / self.path.lstrip('/')
        target.parent.mkdir(parents=True)
        target.write_bytes(b'existing file')
        result = self.run_cli('unpack', staged)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_bytes(), b'existing file')

    def test_symlink_parent_cannot_redirect_unpack(self):
        staged = self.base / 'stage'; staged.mkdir()
        outside = self.base / 'outside'; outside.mkdir()
        (staged / 'data').symlink_to(outside, target_is_directory=True)
        result = self.run_cli('unpack', staged)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Refusing symlink parent', result.stderr)
        self.assertEqual(list(outside.iterdir()), [])

if __name__ == '__main__': unittest.main()
