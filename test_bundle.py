"""Exercise offline recovery, destination boundaries and restoration metadata."""
import argparse
import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import bundle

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
        self.file.chmod(0o600)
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

    def test_pack_keeps_offline_inputs_and_omits_derived_runtime(self):
        addon = self.repo / 'custom-models/minicpm5'
        for name in ('model.gguf', 'wheels/example.whl', 'native/npu_pipe', 'venv/bin/python',
                     'results/run.json', 'validation/first-logits.npy'):
            path = addon / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')
        archive = self.base / 'runtime.run'
        result = self.run_cli('pack', archive)
        self.assertEqual(result.returncode, 0, result.stderr)
        restored = self.base / 'restored'
        result = subprocess.run(['sh', str(archive), str(restored)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = restored / 'custom-models/minicpm5'
        for name in ('model.gguf', 'wheels/example.whl', 'native/npu_pipe'):
            self.assertTrue((output / name).is_file())
        for name in ('venv', 'results', 'validation'):
            self.assertFalse((output / name).exists())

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

    def test_canonical_root_and_bundle_boundaries_reject_unpack(self):
        alias = self.base / 'alias'
        alias.symlink_to(self.repo, target_is_directory=True)
        for directory in (self.base / '..' / '..', alias / '..' / '..' / '..',
                          self.base, self.repo / 'stage', alias / 'stage'):
            with self.subTest(directory=directory):
                result = self.run_cli('unpack', directory)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Choose a separate staging directory', result.stderr)
        self.assertFalse((self.repo / 'stage').exists())

    def test_bundle_alias_cannot_redirect_archive_inside_bundle(self):
        alias = self.base / 'alias'
        alias.symlink_to(self.repo, target_is_directory=True)
        result = self.run_cli('pack', alias / 'device.run')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('outside this bundle', result.stderr)
        self.assertFalse((self.repo / 'device.run').exists())

    def test_pack_preserves_preexisting_dangling_symlink(self):
        archive = self.base / 'device.run'
        archive.symlink_to(self.base / 'missing')
        result = self.run_cli('pack', archive)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(archive.is_symlink())
        self.assertEqual(os.readlink(archive), str(self.base / 'missing'))

    def test_exclusive_create_failure_does_not_delete_concurrent_output(self):
        archive = self.base / 'device.run'
        real_open = os.open
        def concurrent_create(path, flags, mode):
            archive.write_bytes(b'another writer')
            return real_open(path, flags, mode)
        with mock.patch.object(bundle, 'ROOT', self.repo), mock.patch.object(bundle.os, 'open', side_effect=concurrent_create):
            with self.assertRaises(FileExistsError): bundle.pack(argparse.Namespace(output=archive))
        self.assertEqual(archive.read_bytes(), b'another writer')

    def test_archive_is_private_during_creation_and_owned_failure_is_cleaned(self):
        archive = self.base / 'device.run'
        def inspect_then_fail(**kwargs):
            self.assertEqual(stat.S_IMODE(os.fstat(kwargs['fileobj'].fileno()).st_mode), 0o600)
            raise RuntimeError('fixture write failure')
        previous = os.umask(0o022)
        try:
            with mock.patch.object(bundle, 'ROOT', self.repo), mock.patch.object(bundle.tarfile, 'open', side_effect=inspect_then_fail):
                with self.assertRaisesRegex(RuntimeError, 'fixture write failure'):
                    bundle.pack(argparse.Namespace(output=archive))
        finally:
            os.umask(previous)
        self.assertFalse(archive.exists())

    def test_pack_failure_preserves_replacement_inode(self):
        archive = self.base / 'device.run'
        def replace_then_fail(**kwargs):
            archive.rename(self.base / 'owned-original')
            archive.write_bytes(b'another writer')
            raise RuntimeError('fixture replacement')
        with mock.patch.object(bundle, 'ROOT', self.repo), mock.patch.object(bundle.tarfile, 'open', side_effect=replace_then_fail):
            with self.assertRaisesRegex(RuntimeError, 'fixture replacement'):
                bundle.pack(argparse.Namespace(output=archive))
        self.assertEqual(archive.read_bytes(), b'another writer')

    def test_matching_contents_with_wrong_mode_are_replaced_and_backed_up(self):
        staged = self.base / 'stage'
        target = staged / self.path.lstrip('/')
        target.parent.mkdir(parents=True)
        target.write_bytes(self.bytes); target.chmod(0o644)
        old_inode = target.stat().st_ino
        backup = self.base / 'backup'
        with mock.patch.object(bundle, 'ROOT', self.repo):
            self.assertTrue(bundle.restore_file(self.manifest['files'][0], staged, {}, backup=backup))
            self.assertFalse(bundle.restore_file(self.manifest['files'][0], staged, {}))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertNotEqual(target.stat().st_ino, old_inode)
        saved = backup / self.path.lstrip('/')
        self.assertEqual(saved.read_bytes(), self.bytes)
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o644)

    def test_hardlinked_mode_repair_detaches_without_changing_payload(self):
        staged = self.base / 'stage'
        target = staged / self.path.lstrip('/')
        target.parent.mkdir(parents=True)
        original = self.base / 'captured-original'
        os.link(self.file, original)
        os.link(self.file, target)
        target.chmod(0o644)
        with mock.patch.object(bundle, 'ROOT', self.repo):
            self.assertTrue(bundle.restore_file(self.manifest['files'][0], staged, {}, hardlink=True))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(original.stat().st_mode), 0o644)
        self.assertTrue(original.samefile(self.file))
        self.assertFalse(target.samefile(self.file))

    @unittest.skipUnless(os.getuid() == 0, 'ownership restoration fixture requires root')
    def test_apply_repairs_owner_on_matching_contents_without_touching_source(self):
        staged = self.base / 'stage'
        target = staged / self.path.lstrip('/')
        target.parent.mkdir(parents=True)
        target.write_bytes(self.bytes); target.chmod(0o600)
        os.chown(target, 65534, 65534)
        with mock.patch.object(bundle, 'ROOT', self.repo):
            self.assertTrue(bundle.restore_file(self.manifest['files'][0], staged, {}, apply=True))
        self.assertEqual((target.stat().st_uid, target.stat().st_gid), (0, 0))
        self.assertEqual((self.file.stat().st_uid, self.file.stat().st_gid), (0, 0))

    @unittest.skipUnless(os.getuid() == 0, 'symlink ownership fixture requires root')
    def test_apply_repairs_symlink_owner_without_following_link(self):
        staged = self.base / 'stage'
        target = staged / self.path.lstrip('/')
        target.parent.mkdir(parents=True)
        referent = self.base / 'referent'; referent.write_bytes(b'untouched')
        target.symlink_to(referent)
        os.chown(target, 65534, 65534, follow_symlinks=False)
        self.file.unlink(); self.file.symlink_to(referent)
        record = dict(self.manifest['files'][0], type='symlink', target=str(referent), mode=0o777)
        before = referent.stat()
        with mock.patch.object(bundle, 'ROOT', self.repo):
            self.assertTrue(bundle.restore_file(record, staged, {}, apply=True))
        self.assertEqual((target.lstat().st_uid, target.lstat().st_gid), (0, 0))
        self.assertEqual(os.readlink(target), str(referent))
        self.assertEqual(referent.stat(), before)

    def test_apply_repairs_selinux_label_before_replacing_symlink(self):
        staged = self.base / 'stage'
        target = staged / self.path.lstrip('/')
        target.parent.mkdir(parents=True)
        target.symlink_to('/fixture/referent')
        record = dict(self.manifest['files'][0], type='symlink', target='/fixture/referent',
                      mode=0o777, uid=os.getuid(), gid=os.getgid(), selinux='fixture:label')
        labels = []
        def label_temporary(path, name, value, **kwargs):
            self.assertNotEqual(path, target)
            self.assertTrue(path.is_symlink())
            self.assertTrue(target.is_symlink())
            self.assertEqual(name, 'security.selinux')
            self.assertEqual(kwargs, {'follow_symlinks': False})
            labels.append(value)
        with mock.patch.object(bundle.os, 'getxattr', return_value=b'old:label\0'), \
             mock.patch.object(bundle.os, 'setxattr', side_effect=label_temporary):
            self.assertTrue(bundle.restore_file(record, staged, {}, apply=True))
        self.assertEqual(labels, [b'fixture:label\0'])

    def test_label_failure_preserves_existing_file(self):
        staged = self.base / 'stage'
        target = staged / self.path.lstrip('/')
        target.parent.mkdir(parents=True)
        target.write_bytes(self.bytes); target.chmod(0o600)
        record = dict(self.manifest['files'][0], uid=os.getuid(), gid=os.getgid(), selinux='fixture:label')
        old_inode = target.stat().st_ino
        with mock.patch.object(bundle, 'ROOT', self.repo), \
             mock.patch.object(bundle.os, 'getxattr', return_value=b'wrong:label\0'), \
             mock.patch.object(bundle.os, 'setxattr', side_effect=PermissionError('fixture label rejection')):
            with self.assertRaises(PermissionError): bundle.restore_file(record, staged, {}, apply=True)
        self.assertEqual(target.stat().st_ino, old_inode)
        self.assertEqual(target.read_bytes(), self.bytes)
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_install_plan_is_read_only_and_never_runs_preflight(self):
        with mock.patch.object(bundle, 'preflight', side_effect=AssertionError('live preflight')), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            bundle.install(self.manifest, argparse.Namespace(apply=False))
        self.assertEqual(json.loads(output.getvalue())['mode'], 'review-only')
        self.assertFalse((self.repo / 'restore-backups').exists())

    def test_service_restarted_during_verification_stops_install_before_restoring(self):
        (self.repo / 'settings.json').write_text(json.dumps({'ostadix_gemini_nano_tool_mode': 'local-o-v1'}))
        (self.repo / 'packages.json').write_text('[]')
        data = dict(self.manifest, files=[dict(self.manifest['files'][0], path=str(self.base / 'new-file'))])
        with mock.patch.object(bundle, 'ROOT', self.repo), mock.patch.object(bundle, 'preflight', return_value=os.getuid()), \
             mock.patch.object(bundle, 'verify'), mock.patch.object(bundle, 'restore_file') as restore, \
             mock.patch.object(bundle, 'ensure_services_stopped', side_effect=SystemExit('fixture service restarted')):
            with self.assertRaisesRegex(SystemExit, 'service restarted'):
                bundle.install(data, argparse.Namespace(apply=True, overwrite=False, start=False))
        restore.assert_not_called()
        self.assertFalse((self.base / 'new-file').exists())


class ServicePreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.home = self.base / 'home'
        self.proc = self.base / 'proc'
        self.uid = os.getuid()
        self.local = self.home / '.local/state/ostadix-voice-local'
        self.local.mkdir(parents=True)
        self.home_patch = mock.patch.object(bundle, 'HOME', self.home); self.home_patch.start()
        self.proc_patch = mock.patch.object(bundle, 'PROC', self.proc); self.proc_patch.start()

    def tearDown(self):
        self.proc_patch.stop(); self.home_patch.stop(); self.temp.cleanup()

    def process(self, pid=123, stamp='456', state='S'):
        process = self.proc / str(pid); process.mkdir(parents=True, exist_ok=True)
        (process / 'stat').write_text(f'{pid} (fixture with ) spaces) ' + ' '.join([state] + ['0'] * 18 + [stamp]))

    def test_plain_pid_schema_rejects_running_local_supervisor(self):
        self.process()
        (self.local / 'supervisor.json').write_text(json.dumps({'pid': 123, 'process_stamp': '456'}))
        with self.assertRaisesRegex(SystemExit, 'service is running'): bundle.ensure_services_stopped(self.uid)

    def test_reused_pid_and_zombie_do_not_block_restore(self):
        for stamp, state in (('999', 'S'), ('456', 'Z')):
            with self.subTest(stamp=stamp, state=state):
                self.process(stamp=stamp, state=state)
                (self.local / 'supervisor.json').write_text(json.dumps({'pid': 123, 'process_stamp': '456'}))
                bundle.ensure_services_stopped(self.uid)

    def test_local_supervisor_in_different_account_does_not_match(self):
        self.process()
        (self.local / 'supervisor.json').write_text(json.dumps({'pid': 123, 'process_stamp': '456'}))
        bundle.ensure_services_stopped(self.uid + 1)

    def test_assistant_pid_schema_checks_start_ticks(self):
        self.process()
        config = self.home / '.config/ostadix/gemini'; config.mkdir(parents=True)
        state = config / 'host-supervisor.json'
        state.write_text(json.dumps({'host_pid': 123, 'host_start_ticks': '999'}))
        bundle.ensure_services_stopped(self.uid)
        state.write_text(json.dumps({'host_pid': 123, 'host_start_ticks': '456'}))
        with self.assertRaisesRegex(SystemExit, 'service is running'): bundle.ensure_services_stopped(self.uid)

    def test_existing_process_with_unreadable_identity_is_rejected(self):
        self.process()
        (self.proc / '123/stat').write_text('invalid fixture stat')
        (self.local / 'supervisor.json').write_text(json.dumps({'pid': 123, 'process_stamp': '456'}))
        with self.assertRaisesRegex(SystemExit, 'service is running'): bundle.ensure_services_stopped(self.uid)

    def test_daemon_lock_rejects_running_service_without_metadata(self):
        path = self.local / 'daemon.lock'; path.touch()
        with path.open('rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(SystemExit, 'holds its lock'): bundle.ensure_services_stopped(self.uid)
        bundle.ensure_services_stopped(self.uid)

if __name__ == '__main__': unittest.main()
