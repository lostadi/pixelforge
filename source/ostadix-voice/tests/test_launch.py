"""Session stop and launch regressions; no models or audio."""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import launch
from server import AppError


SESSION_FIXTURE = '''\
import fcntl
from pathlib import Path
import signal
import sys
import time

state, mode, ready, stopped = map(Path, sys.argv[1:])
state.mkdir(parents=True, exist_ok=True)
lock = (state / 'server.lock').open('a')

def shutdown(signum, frame):
    stopped.write_text('SIGTERM received')
    raise SystemExit(0)

signal.signal(signal.SIGTERM, signal.SIG_IGN if str(mode) == 'ignore' else shutdown)
if str(mode) != 'open-only':
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
ready.write_text('ready')
try:
    while True:
        time.sleep(.02)
finally:
    lock.close()
'''


@unittest.skipUnless(Path('/proc/self/fdinfo').is_dir(), 'Requires Linux process lock information')
class StopSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = self.root / 'app'
        self.app.mkdir()
        self.state = self.root / 'state'
        self.processes = []
        self.app_patch = patch.object(launch, 'APP', self.app)
        self.app_patch.start()
        for name in ('terminal.py', 'server.py', 'unknown_holder.py'):
            (self.app / name).write_text(SESSION_FIXTURE)

    def tearDown(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
        self.app_patch.stop()
        self.temp.cleanup()

    def start_session(self, script='terminal.py', state=None, mode='graceful'):
        number = len(self.processes)
        ready = self.root / ('ready-' + str(number))
        stopped = self.root / ('stopped-' + str(number))
        process = subprocess.Popen(
            [sys.executable, str(self.app / script), str(state or self.state),
             mode, str(ready), str(stopped)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.processes.append(process)
        deadline = time.monotonic() + 5
        while not ready.exists():
            if process.poll() is not None:
                output, error = process.communicate()
                self.fail('Session fixture failed: ' + output + error)
            if time.monotonic() >= deadline:
                self.fail('Session fixture did not acquire its lock')
            time.sleep(.01)
        return process, stopped

    def test_no_session_does_not_create_state(self):
        self.assertFalse(launch.stop(self.state, timeout=.2))
        self.assertFalse(self.state.exists())

    def test_stale_lock_is_preserved_and_does_not_signal_any_process(self):
        self.state.mkdir()
        lock = self.state / 'server.lock'
        lock.write_text('old metadata is not process ownership')
        inode = lock.stat().st_ino
        with patch.object(launch.os, 'kill') as kill:
            self.assertFalse(launch.stop(self.state, timeout=.2))
        kill.assert_not_called()
        self.assertEqual(lock.stat().st_ino, inode)
        self.assertEqual(lock.read_text(), 'old metadata is not process ownership')

    def test_terminal_without_metadata_shuts_down_gracefully_and_keeps_lock_inode(self):
        process, stopped = self.start_session()
        lock = self.state / 'server.lock'
        inode = lock.stat().st_ino
        saved = self.state / 'saved-conversation'
        saved.write_text('keep this session')
        self.assertFalse((self.state / 'browser.json').exists())

        self.assertTrue(launch.stop(self.state, timeout=3))

        self.assertEqual(process.wait(timeout=3), 0)
        self.assertEqual(stopped.read_text(), 'SIGTERM received')
        self.assertFalse(launch.running(self.state))
        self.assertEqual(lock.stat().st_ino, inode)
        self.assertEqual(saved.read_text(), 'keep this session')
        self.assertFalse(launch.stop(self.state, timeout=.2))

    def test_browser_server_without_metadata_can_be_stopped(self):
        process, stopped = self.start_session('server.py')

        self.assertTrue(launch.stop(self.state, timeout=3))

        self.assertEqual(process.wait(timeout=3), 0)
        self.assertTrue(stopped.exists())

    def test_suspended_session_shuts_down_gracefully_and_keeps_lock_inode(self):
        process, stopped = self.start_session()
        lock = self.state / 'server.lock'
        inode = lock.stat().st_ino
        process.send_signal(signal.SIGSTOP)
        status = Path('/proc') / str(process.pid) / 'status'
        deadline = time.monotonic() + 3
        while True:
            state_line = next(line for line in status.read_text().splitlines()
                              if line.startswith('State:'))
            if state_line.split()[1] == 'T':
                break
            if time.monotonic() >= deadline:
                self.fail('Session fixture did not suspend')
            time.sleep(.01)
        self.assertTrue(launch.running(self.state))

        self.assertTrue(launch.stop(self.state, timeout=3))

        self.assertEqual(process.wait(timeout=3), 0)
        self.assertEqual(stopped.read_text(), 'SIGTERM received')
        self.assertFalse(launch.running(self.state))
        self.assertEqual(lock.stat().st_ino, inode)

    def test_only_the_requested_state_is_stopped(self):
        other_state = self.root / 'other-state'
        other, other_stopped = self.start_session(state=other_state)
        target, target_stopped = self.start_session()

        self.assertTrue(launch.stop(self.state, timeout=3))

        self.assertEqual(target.wait(timeout=3), 0)
        self.assertTrue(target_stopped.exists())
        self.assertIsNone(other.poll())
        self.assertFalse(other_stopped.exists())
        self.assertTrue(launch.running(other_state))

    def test_open_file_descriptor_without_flock_is_not_a_session_owner(self):
        bystander, bystander_stopped = self.start_session(mode='open-only')
        target, target_stopped = self.start_session('server.py')

        self.assertTrue(launch.stop(self.state, timeout=3))

        self.assertEqual(target.wait(timeout=3), 0)
        self.assertTrue(target_stopped.exists())
        self.assertIsNone(bystander.poll())
        self.assertFalse(bystander_stopped.exists())

    def test_unrecognized_lock_holder_is_not_signalled(self):
        process, stopped = self.start_session('unknown_holder.py')
        lock = self.state / 'server.lock'
        inode = lock.stat().st_ino

        with self.assertRaises(AppError):
            launch.stop(self.state, timeout=.2)

        self.assertIsNone(process.poll())
        self.assertFalse(stopped.exists())
        self.assertTrue(launch.running(self.state))
        self.assertEqual(lock.stat().st_ino, inode)

    def test_timeout_keeps_held_lock_and_does_not_force_kill(self):
        process, stopped = self.start_session(mode='ignore')
        lock = self.state / 'server.lock'
        inode = lock.stat().st_ino

        with self.assertRaises(AppError):
            launch.stop(self.state, timeout=.15)

        self.assertIsNone(process.poll())
        self.assertFalse(stopped.exists())
        self.assertTrue(launch.running(self.state))
        self.assertEqual(lock.stat().st_ino, inode)


class StopCommandTests(unittest.TestCase):
    def test_stop_exits_before_workspace_updates_or_local_model_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / 'separate-state'
            local_client = Mock(side_effect=AssertionError('Must not manage the local model'))
            local_service = Mock(side_effect=AssertionError('Must not start the local model'))
            modules = {
                'local_runtime': types.SimpleNamespace(LocalClient=local_client),
                'local_service': types.SimpleNamespace(LocalService=local_service),
            }
            for result, message in (
                (True, 'Stopped Ostadix Voice. Run c to start it again.'),
                (False, 'No Ostadix Voice session is running.'),
            ):
                with self.subTest(stopped=result), contextlib.ExitStack() as stack:
                    stack.enter_context(patch.object(launch.os, 'geteuid', return_value=1000))
                    stop = stack.enter_context(patch.object(launch, 'stop', return_value=result))
                    prepare = stack.enter_context(patch.object(launch, 'prepare_ostadix'))
                    workspace = stack.enter_context(patch.object(launch, 'saved_workspace'))
                    execute = stack.enter_context(patch.object(launch.os, 'execv'))
                    stack.enter_context(patch.dict(sys.modules, modules))
                    output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

                    launch.main(['--stop', '--state-dir', str(state)])

                    stop.assert_called_once_with(state.resolve())
                    self.assertEqual(output.getvalue().strip(), message)
                    prepare.assert_not_called()
                    workspace.assert_not_called()
                    execute.assert_not_called()
            local_client.assert_not_called()
            local_service.assert_not_called()
            self.assertFalse(state.exists())

    def test_stop_rejects_other_commands_and_launch_arguments_before_signalling(self):
        for argument in ('--local-status', '--start-local', '--stop-local',
                         '--optimizer-status', '--start-optimizer', '--stop-optimizer', '--optimizer-history',
                         '--companion-status', '--start-companion', '--stop-companion', '--companion-read',
                         '--update-ostadix', '--browser', '/nonexistent/workspace'):
            with self.subTest(argument=argument), \
                    patch.object(launch.os, 'geteuid', return_value=1000), \
                    patch.object(launch, 'stop') as stop, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    launch.main(['--stop', argument])
                self.assertEqual(error.exception.code, 2)
                stop.assert_not_called()


class CompanionCommandTests(unittest.TestCase):
    def test_controls_exit_before_tty_updates_takeover_or_local_startup(self):
        cases = [('--companion-status', 'status'), ('--start-companion', 'enable'),
                 ('--stop-companion', 'disable'), ('--companion-read', 'read')]
        for argument, operation in cases:
            with self.subTest(argument=argument), contextlib.ExitStack() as stack:
                controller = Mock()
                getattr(controller, operation).return_value = {'operation': operation}
                factory = Mock(return_value=controller)
                local_client = Mock(side_effect=AssertionError('Control must not start a local model'))
                stack.enter_context(patch.dict(sys.modules, {
                    'companion': types.SimpleNamespace(CompanionControl=factory),
                    'local_runtime': types.SimpleNamespace(LocalClient=local_client),
                }))
                stack.enter_context(patch.object(launch.os, 'geteuid', return_value=10402))
                stack.enter_context(patch.object(launch.sys.stdin, 'isatty', return_value=False))
                prepare = stack.enter_context(patch.object(launch, 'prepare_ostadix'))
                workspace = stack.enter_context(patch.object(launch, 'saved_workspace'))
                stop = stack.enter_context(patch.object(launch, 'stop'))
                execute = stack.enter_context(patch.object(launch.os, 'execv'))
                output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                launch.main([argument])
                factory.assert_called_once_with()
                getattr(controller, operation).assert_called_once_with()
                self.assertEqual(len(controller.method_calls), 1)
                self.assertEqual(json.loads(output.getvalue())['operation'], operation)
                prepare.assert_not_called(); workspace.assert_not_called(); stop.assert_not_called()
                execute.assert_not_called(); local_client.assert_not_called()

    def test_control_errors_are_reported_without_launching(self):
        controller = Mock()
        controller.read.side_effect = RuntimeError('Message is unavailable')
        with patch.dict(sys.modules, {'companion': types.SimpleNamespace(CompanionControl=lambda: controller)}), \
                patch.object(launch.os, 'geteuid', return_value=10402), \
                patch.object(launch.os, 'execv') as execute:
            with self.assertRaisesRegex(AppError, 'Companion: Message is unavailable'):
                launch.main(['--companion-read'])
            execute.assert_not_called()


class OptimizerCommandTests(unittest.TestCase):
    def test_controls_exit_before_session_updates_or_local_startup(self):
        cases = [(['--optimizer-status'], 'status', {}),
                 (['--optimizer-history'], 'history', {'limit': 10}),
                 (['--stop-optimizer'], 'disable', {}),
                 (['--start-optimizer'], 'enable', {'objective': 'balanced'}),
                 (['--start-optimizer', '--optimizer-objective', 'performance'], 'enable', {'objective': 'performance'}),
                 (['--start-optimizer', '--optimizer-objective', 'battery'], 'enable', {'objective': 'battery'})]
        for argv, operation, expected in cases:
            with self.subTest(argv=argv), contextlib.ExitStack() as stack:
                controller = Mock()
                getattr(controller, operation).return_value = {'operation': operation, 'managed_effects': []}
                factory = Mock(return_value=controller)
                local_client = Mock(side_effect=AssertionError('CLI must not start the local model'))
                stack.enter_context(patch.dict(sys.modules, {
                    'optimizer': types.SimpleNamespace(OptimizerControl=factory),
                    'local_runtime': types.SimpleNamespace(LocalClient=local_client),
                }))
                stack.enter_context(patch.object(launch.os, 'geteuid', return_value=10402))
                prepare = stack.enter_context(patch.object(launch, 'prepare_ostadix'))
                workspace = stack.enter_context(patch.object(launch, 'saved_workspace'))
                stop = stack.enter_context(patch.object(launch, 'stop'))
                execute = stack.enter_context(patch.object(launch.os, 'execv'))
                output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                launch.main(argv)
                factory.assert_called_once_with()
                getattr(controller, operation).assert_called_once_with(**expected)
                self.assertEqual(len(controller.method_calls), 1)
                self.assertEqual(json.loads(output.getvalue())['operation'], operation)
                prepare.assert_not_called(); workspace.assert_not_called()
                stop.assert_not_called(); execute.assert_not_called(); local_client.assert_not_called()

    def test_objective_requires_explicit_start_and_valid_choice(self):
        for argv in (['--optimizer-objective', 'battery'],
                     ['--optimizer-status', '--optimizer-objective', 'performance'],
                     ['--start-optimizer', '--optimizer-objective', 'root']):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    launch.main(argv)
                self.assertEqual(error.exception.code, 2)

    def test_controller_error_is_reported_without_launching(self):
        controller = Mock()
        controller.disable.side_effect = RuntimeError('Restoration is still pending')
        with patch.dict(sys.modules, {'optimizer': types.SimpleNamespace(OptimizerControl=lambda: controller)}), \
                patch.object(launch.os, 'geteuid', return_value=10402), \
                patch.object(launch.os, 'execv') as execute:
            with self.assertRaisesRegex(AppError, 'Optimizer: Restoration is still pending'):
                launch.main(['--stop-optimizer'])
            execute.assert_not_called()


class AutoRestartCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'saved-project'
        self.workspace.mkdir()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(launch, 'DEFAULT_STATE', self.state))
        self.stack.enter_context(patch.object(launch.os, 'geteuid', return_value=1000))
        self.stdin = self.stack.enter_context(patch.object(launch.sys, 'stdin'))
        self.stdin.isatty.return_value = True
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.running = self.stack.enter_context(patch.object(launch, 'running', return_value=True))
        self.saved = self.stack.enter_context(
            patch.object(launch, 'saved_workspace', return_value=str(self.workspace)))
        self.stop = self.stack.enter_context(patch.object(launch, 'stop', return_value=True))
        self.prepare = self.stack.enter_context(patch.object(launch, 'prepare_ostadix'))
        self.execute = self.stack.enter_context(patch.object(launch.os, 'execv'))
        self.service = Mock(state=self.root / 'local-service')
        self.service.enable.return_value = {}
        self.service.resume.return_value = {}
        self.local_service = Mock(return_value=self.service)
        self.stack.enter_context(patch.dict(sys.modules, {
            'local_service': types.SimpleNamespace(LocalService=self.local_service),
        }))
        self.calls = Mock()
        for name, mock in (('stop', self.stop), ('prepare', self.prepare),
                           ('local_service', self.local_service), ('execute', self.execute)):
            self.calls.attach_mock(mock, name)

    def assert_not_launched(self):
        self.prepare.assert_not_called()
        self.local_service.assert_not_called()
        self.execute.assert_not_called()

    def test_plain_c_stops_existing_session_before_starting_saved_workspace(self):
        launch.main([])

        self.stop.assert_called_once_with(self.state.resolve())
        self.saved.assert_called_once_with(self.state.resolve())
        self.assertEqual([call[0] for call in self.calls.mock_calls],
                         ['prepare', 'stop', 'local_service', 'execute'])
        self.service.enable.assert_called_once_with()
        self.execute.assert_called_once_with(sys.executable, [
            sys.executable, str(launch.APP / 'terminal.py'),
            '--workspace', str(self.workspace), '--state-dir', str(self.state),
            '--voice',
        ])

    def test_fresh_launch_does_not_stop_any_session(self):
        self.running.return_value = False

        launch.main([])

        self.stop.assert_not_called()
        self.prepare.assert_called_once()
        self.execute.assert_called_once()

    def test_voice_launch_replaces_session_and_forwards_explicit_activation(self):
        launch.main(['--voice'])

        self.stop.assert_called_once_with(self.state.resolve())
        self.assertEqual(self.execute.call_args.args[1][-1], '--voice')

    def test_incompatible_voice_options_do_not_stop_existing_session(self):
        for option in ('--browser', '--no-audio', '--stop', '--text'):
            with self.subTest(option=option), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    launch.main(['--voice', option])
                self.assertEqual(error.exception.code, 2)
        self.stop.assert_not_called()
        self.assert_not_launched()

    def test_browser_switch_stops_old_session_and_opens_requested_workspace(self):
        requested = self.root / 'requested-project'
        requested.mkdir()
        self.stdin.isatty.return_value = False

        launch.main(['--browser', str(requested)])

        self.stop.assert_called_once_with(self.state.resolve())
        self.execute.assert_called_once_with(sys.executable, [
            sys.executable, str(launch.APP / 'server.py'),
            '--workspace', str(requested), '--state-dir', str(self.state), '--open',
        ])

    def test_invalid_workspace_leaves_existing_session_running(self):
        file_path = self.root / 'ordinary-file'
        file_path.write_text('not a project directory')
        for arguments in ([str(self.root / 'missing-project')], [str(file_path)], []):
            with self.subTest(arguments=arguments):
                self.saved.return_value = str(self.root / 'missing-saved-project')

                with self.assertRaises((AppError, OSError)):
                    launch.main(arguments)

                self.stop.assert_not_called()
                self.assert_not_launched()

    def test_noninteractive_terminal_leaves_existing_session_running(self):
        self.stdin.isatty.return_value = False

        with self.assertRaises(AppError):
            launch.main([])

        self.stop.assert_not_called()
        self.assert_not_launched()

    def test_failed_stop_prevents_starting_replacement(self):
        self.stop.side_effect = AppError('The session is still shutting down.')

        with self.assertRaisesRegex(AppError, 'still shutting down'):
            launch.main([])

        self.stop.assert_called_once_with(self.state.resolve())
        self.prepare.assert_called_once_with(offline=False)
        self.local_service.assert_not_called()
        self.execute.assert_not_called()

    def test_failed_verification_leaves_existing_session_running(self):
        self.prepare.side_effect = AppError('Run c --update-ostadix to repair it.')

        with self.assertRaisesRegex(AppError, 'c --update-ostadix'):
            launch.main([])

        self.stop.assert_not_called()
        self.local_service.assert_not_called()
        self.execute.assert_not_called()

    def test_explicit_update_exits_without_replacing_session(self):
        self.stdin.isatty.return_value = False

        launch.main(['--update-ostadix'])

        self.prepare.assert_called_once_with(required_update=True)
        self.saved.assert_not_called()
        self.stop.assert_not_called()
        self.local_service.assert_not_called()
        self.execute.assert_not_called()


if __name__ == '__main__':
    unittest.main()
