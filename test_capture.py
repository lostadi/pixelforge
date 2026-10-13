"""Exercise interrupted-capture retries using independent temporary fixtures."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

import capture


class CaptureRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.payload = self.base / 'payload'
        self.source = self.base / 'source'; self.source.write_bytes(b'AAAA')
        self.source.chmod(0o600)
        self.target = self.payload / 'fixture/file'
        self.patches = [mock.patch.object(capture, 'PAYLOAD', self.payload),
                        mock.patch.object(capture, 'records', {}), mock.patch.object(capture, 'missing', []),
                        mock.patch.object(capture, 'inode_hashes', {}), mock.patch.object(capture, 'linked', 0)]
        for patch in self.patches: patch.start()

    def tearDown(self):
        for patch in reversed(self.patches): patch.stop()
        self.temp.cleanup()

    def add(self): capture.add(self.source, 'fixture', '/fixture/file')

    def retry(self):
        capture.records.clear()
        self.add()

    def test_retry_replaces_stale_same_length_bytes(self):
        self.add()
        source_stat = self.source.stat()
        old_stamp = capture.stamp(source_stat)
        real_stamp = capture.stamp
        self.source.write_bytes(b'BBBB')
        # Model a filesystem clock that leaves this rewrite's timestamps equal.
        def coarse_stamp(s):
            return old_stamp if (s.st_dev, s.st_ino) == (source_stat.st_dev, source_stat.st_ino) else real_stamp(s)
        with mock.patch.object(capture, 'stamp', side_effect=coarse_stamp): self.retry()
        self.assertEqual(self.target.read_bytes(), b'BBBB')
        self.assertEqual(capture.records['/fixture/file']['sha256'], hashlib.sha256(b'BBBB').hexdigest())

    def test_retry_preserves_valid_existing_copy(self):
        self.add()
        inode = self.target.stat().st_ino
        self.retry()
        self.assertEqual(self.target.stat().st_ino, inode)
        self.assertEqual(capture.records['/fixture/file']['storage'], 'copy')

    def test_retry_does_not_write_through_existing_symlink(self):
        self.target.parent.mkdir(parents=True)
        referent = self.base / 'unrelated'; referent.write_bytes(b'KEEP')
        self.target.symlink_to(referent)
        self.add()
        self.assertFalse(self.target.is_symlink())
        self.assertEqual(self.target.read_bytes(), b'AAAA')
        self.assertEqual(referent.read_bytes(), b'KEEP')

    def test_retry_detaches_stale_hardlink_without_mutating_unrelated_file(self):
        self.target.parent.mkdir(parents=True)
        unrelated = self.base / 'unrelated'; unrelated.write_bytes(b'KEEP')
        os.link(unrelated, self.target)
        self.add()
        self.assertEqual(self.target.read_bytes(), b'AAAA')
        self.assertEqual(unrelated.read_bytes(), b'KEEP')
        self.assertFalse(self.target.samefile(unrelated))

    def test_matching_bytes_with_wrong_mode_are_detached_before_metadata_change(self):
        self.target.parent.mkdir(parents=True)
        unrelated = self.base / 'unrelated'; unrelated.write_bytes(b'AAAA'); unrelated.chmod(0o644)
        os.link(unrelated, self.target)
        self.add()
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(unrelated.stat().st_mode), 0o644)
        self.assertFalse(self.target.samefile(unrelated))

    def test_symlink_retry_refreshes_changed_target(self):
        self.source.unlink(); self.source.symlink_to('first')
        self.add()
        self.source.unlink(); self.source.symlink_to('second')
        self.retry()
        self.assertEqual(os.readlink(self.target), 'second')
        self.assertEqual(capture.records['/fixture/file']['target'], 'second')

    def test_changed_source_during_copy_is_rejected_before_replacing_prior_capture(self):
        self.add()
        self.source.write_bytes(b'BBBB')
        real_copy = capture.shutil.copy2
        def change_after_copy(src, dst):
            result = real_copy(src, dst)
            self.source.write_bytes(b'CCCC')
            return result
        capture.records.clear()
        with mock.patch.object(capture.shutil, 'copy2', side_effect=change_after_copy):
            with self.assertRaisesRegex(SystemExit, 'Source changed during capture'): self.add()
        self.assertEqual(self.target.read_bytes(), b'AAAA')
        self.assertEqual(capture.records, {})
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_large_capture_remains_a_hardlink_and_retry_does_not_chmod_source(self):
        with self.source.open('wb') as stream: stream.truncate(8 * 1024 * 1024)
        self.add()
        self.assertTrue(self.target.samefile(self.source))
        with mock.patch.object(capture.Path, 'chmod', side_effect=AssertionError('chmod of shared inode')):
            self.retry()
        self.assertEqual(capture.records['/fixture/file']['storage'], 'hardlink')
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o600)


if __name__ == '__main__': unittest.main()
