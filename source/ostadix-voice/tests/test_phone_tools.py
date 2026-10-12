import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import AppError
from phone_tools import PhoneTools, _run


FOCUS = 'Window{a1 u0 com.example.notes/.MainActivity}'
TERMUX_FOCUS = 'Window{b2 u0 com.termux/com.termux.app.TermuxActivity}'
XML = '''<hierarchy rotation="0">
<node package="com.example.notes" class="android.widget.FrameLayout" bounds="[0,0][200,400]">
 <node package="com.example.notes" class="android.widget.EditText" bounds="[10,10][190,90]"
 text="Public note" content-desc="Note text" focused="true" password="false"/>
 <node package="com.example.notes" class="android.widget.Button" bounds="[10,100][190,150]"
 text="Save" clickable="true" resource-id="com.example.notes:id/save"/>
 <node package="com.example.notes" class="android.widget.EditText" bounds="[10,160][190,200]"
 text="secret-password" content-desc="secret-description" password="true">
  <node package="com.example.notes" class="android.widget.TextView" bounds="[10,160][190,180]" text="secret-child"/>
 </node>
</node></hierarchy>'''


class FakePhone:
    def __init__(self):
        self.calls = []
        self.focus = FOCUS
        self.focus_sequence = []
        self.display = 0
        self.xml = XML
        self.volume = 5
        self.max_volume = 15
        self.deny_packages = False
        self.am_error = None
        self.root_error = None
        self.api_read_error = None
        self.api_set_error = None
        self.hook = None

    def __call__(self, argv, timeout=8, cancel_event=None):
        self.calls.append(list(argv))
        root = argv[0] == '/system/bin/su'
        command = shlex.split(argv[2]) if root else list(argv)
        if self.hook:
            self.hook(command)
        if root and self.root_error:
            return subprocess.CompletedProcess(argv, 1, self.root_error)
        if command[:2] == ['/system/bin/dumpsys', 'window']:
            focus = self.focus_sequence.pop(0) if self.focus_sequence else self.focus
            output = f'mCurrentFocus={focus}\nmTopFocusedDisplayId={self.display}\n'
        elif command[:3] == ['/system/bin/uiautomator', 'dump', '--compressed']:
            output = 'UI hierarchy dumped\n'
        elif command[0] == '/system/bin/cat':
            output = self.xml
        elif command[:4] == ['/system/bin/cmd', 'package', 'list', 'packages']:
            if self.deny_packages and not root:
                return subprocess.CompletedProcess(argv, 1, 'Permission denied')
            output = 'package:com.example.notes\npackage:com.example.music\npackage:com.example.notes\npackage:invalid;command\n'
        elif command[:3] == ['/system/bin/cmd', 'package', 'resolve-activity']:
            output = 'priority=0 preferredOrder=0 match=0x108000\ncom.example.notes/.MainActivity\n'
        elif command[0] == '/fake/termux-volume':
            if len(command) == 3:
                if self.api_set_error:
                    raise AppError(self.api_set_error)
                self.volume = int(command[2])
                output = ''
            else:
                if self.api_read_error:
                    raise AppError(self.api_read_error)
                output = json.dumps([{'stream': 'music', 'volume': self.volume, 'max_volume': self.max_volume}])
        elif command[:5] == ['/system/bin/cmd', 'media_session', 'volume', '--stream', '3']:
            if command[5] == '--set':
                self.volume = int(command[6])
            output = f'[V] volume is {self.volume} in range [0..{self.max_volume}]\n'
        elif command[0] == '/fake/am':
            if self.am_error:
                return subprocess.CompletedProcess(argv, 0, self.am_error)
            output = 'Starting: Intent\n'
        elif command[:2] == ['/system/bin/cmd', 'input']:
            output = ''
        else:
            raise AssertionError('Unexpected command: ' + repr(command))
        return subprocess.CompletedProcess(argv, 0, output)

    def input_commands(self):
        return [shlex.split(argv[2]) for argv in self.calls
                if argv[0] == '/system/bin/su' and shlex.split(argv[2])[:2] == ['/system/bin/cmd', 'input']]


class PhoneToolsTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakePhone()
        self.now = 100.
        self.tools = PhoneTools(runner=self.backend, clock=lambda: self.now)
        self.approvals = []
        self.updates = []
        self.approval_hook = None
        self.agent = SimpleNamespace(sid='session-a', cancelled=threading.Event(),
            store=SimpleNamespace(update=lambda *a, **kw: self.updates.append((a, kw))),
            wait_approval=self.approve)
        self.which = patch('phone_tools.shutil.which', side_effect=lambda name: {
            'am': '/fake/am', 'termux-volume': '/fake/termux-volume'}.get(name))
        self.which.start()
        self.addCleanup(self.which.stop)
        real_isfile = os.path.isfile
        self.root_present = patch('phone_tools.os.path.isfile', side_effect=lambda path:
                                  path == '/system/bin/su' or real_isfile(path))
        self.root_present.start()
        self.addCleanup(self.root_present.stop)
        self.sleep = patch('phone_tools.time.sleep', side_effect=self.advance)
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def advance(self, seconds):
        self.now += seconds

    def approve(self, request):
        self.approvals.append(request)
        if self.approval_hook:
            self.approval_hook()

    def command(self, *args):
        return self.tools.execute(self.agent, self.agent.sid, ['@phone', *args])

    def screen(self):
        return self.command('screen')['screen_token']

    def test_invalid_argv_never_runs_a_command(self):
        invalid = [None, 'status', ['@phone'], ['wrong', 'status'], ['@phone', ['status']],
                   ['@phone', 'apps', 'foo;bar'], ['@phone', 'status', 'extra'],
                   ['@phone', 'open', 'com.example.notes;touch'], ['@phone', 'settings', 'danger'],
                   ['@phone', 'open', 'com.example.\x00notes'], ['@phone', 'volume', '-1'],
                   ['@phone', 'volume', '1.5'], ['@phone', 'volume', '1001']]
        for argv in invalid:
            with self.subTest(argv=argv), self.assertRaises(AppError):
                self.tools.execute(self.agent, 'session-a', argv)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.approvals, [])

    def test_help_and_status_do_not_probe_root_or_invent_permissions(self):
        self.assertIn('commands', self.command('help'))
        self.assertIn('not probed', self.command('status')['root_access'])
        self.assertEqual(self.backend.calls, [])

    def test_apps_filter_deduplicates_and_does_not_need_approval(self):
        result = self.command('apps', 'example')
        self.assertEqual(result['packages'], ['com.example.music', 'com.example.notes'])
        self.assertEqual(self.backend.calls[0][-1], 'example')
        self.assertEqual(self.approvals, [])

    def test_package_reads_can_fall_back_to_existing_root(self):
        self.backend.deny_packages = True
        self.assertEqual(self.command('apps')['count'], 2)
        self.assertEqual(len(self.backend.calls), 2)
        self.assertEqual(self.backend.calls[-1][0], '/system/bin/su')

    def test_open_resolves_exact_package_and_no_extra_approval(self):
        result = self.command('open', 'com.example.notes')
        self.assertTrue(result['command_accepted'])
        self.assertEqual(self.backend.calls[-1], ['/fake/am', 'start', '-a', 'android.intent.action.MAIN',
            '-c', 'android.intent.category.LAUNCHER', '-n', 'com.example.notes/.MainActivity'])
        self.assertEqual(self.approvals, [])
        with self.assertRaisesRegex(AppError, 'exact package'):
            self.command('open', 'com.example.other')

    def test_settings_home_back_are_bounded_direct_controls(self):
        self.command('settings', 'audio')
        self.assertEqual(self.backend.calls[-1], ['/fake/am', 'start', '-a', 'android.settings.SOUND_SETTINGS'])
        self.command('home'); self.command('back')
        self.assertEqual(self.backend.input_commands(), [
            ['/system/bin/cmd', 'input', '-d', '0', 'keyevent', '3'],
            ['/system/bin/cmd', 'input', '-d', '0', 'keyevent', '4']])
        self.assertEqual(self.approvals, [])

    def test_failed_mutation_is_never_retried_with_root(self):
        self.backend.am_error = 'Error: Activity could not start'
        with self.assertRaisesRegex(AppError, 'Android phone operation failed'):
            self.command('settings', 'main')
        self.assertEqual(len(self.backend.calls), 1)
        self.assertEqual(self.backend.calls[0][0], '/fake/am')

    def test_media_volume_is_bounded_by_actual_max_and_verified(self):
        self.assertEqual(self.command('volume')['volume'], 5)
        result = self.command('volume', '9')
        self.assertEqual(result['stream'], 'music')
        self.assertTrue(result['verified'])
        self.assertEqual(result['volume'], 9)
        with self.assertRaisesRegex(AppError, '0 to 15'):
            self.command('volume', '16')
        self.assertEqual(self.backend.volume, 9)
        self.assertEqual(self.approvals, [])

    def test_screen_redacts_passwords_and_nested_secret_text(self):
        result = self.command('screen')
        output = json.dumps(result)
        self.assertIn('Public note', output)
        for secret in ('secret-password', 'secret-description', 'secret-child'):
            self.assertNotIn(secret, output)
        self.assertEqual(sum(node['password'] for node in result['nodes']), 2)
        self.assertEqual(result['foreground'], 'com.example.notes/.MainActivity')
        self.assertEqual((result['width'], result['height']), (200, 400))
        self.assertEqual(self.approvals, [])

    def test_volume_read_uses_existing_root_when_termux_api_times_out(self):
        self.backend.api_read_error = 'Phone command timed out'
        result = self.command('volume')
        self.assertEqual(result['volume'], 5)
        self.assertEqual(result['backend'], 'android-root')
        self.assertEqual(len(self.backend.calls), 2)
        self.command('volume')
        self.assertEqual(len(self.backend.calls), 3)  # Cache the working read backend.
        self.assertEqual(self.approvals, [])

    def test_volume_set_and_verification_stay_with_selected_backend(self):
        self.backend.api_read_error = 'Phone command timed out'
        result = self.command('volume', '7')
        self.assertTrue(result['verified'])
        self.assertEqual(result['backend'], 'android-root')
        commands = [shlex.split(argv[2]) for argv in self.backend.calls if argv[0] == '/system/bin/su']
        self.assertEqual([command[5] for command in commands], ['--get', '--set', '--get'])
        self.assertEqual(commands[1][-1], '7')

    def test_volume_mutation_timeout_is_not_replayed_via_root(self):
        self.backend.api_set_error = 'Phone command timed out'
        with self.assertRaisesRegex(AppError, 'timed out'):
            self.command('volume', '7')
        self.assertEqual(len(self.backend.calls), 2)
        self.assertFalse(any(argv[0] == '/system/bin/su' for argv in self.backend.calls))

    def test_volume_verification_failure_does_not_switch_backends(self):
        def break_read_after_set(command):
            if command[:2] == ['/fake/termux-volume', 'music']:
                self.backend.api_read_error = 'Phone command timed out'
        self.backend.hook = break_read_after_set
        with self.assertRaisesRegex(AppError, 'timed out'):
            self.command('volume', '7')
        self.assertEqual(self.backend.volume, 7)
        self.assertFalse(any(argv[0] == '/system/bin/su' for argv in self.backend.calls))

    def test_cancelled_volume_read_does_not_probe_fallback(self):
        def cancel_read(command):
            self.agent.cancelled.set()
            raise AppError('Phone command cancelled')
        self.backend.hook = cancel_read
        with self.assertRaisesRegex(AppError, 'cancelled'):
            self.command('volume')
        self.assertEqual(len(self.backend.calls), 1)

    def test_screen_requires_focused_default_display_and_matching_hierarchy(self):
        self.backend.display = 1
        with self.assertRaisesRegex(AppError, 'display 0'):
            self.screen()
        self.backend.display = 0
        self.backend.focus = 'Window{abc u0 NotificationShade}'
        with self.assertRaisesRegex(AppError, 'no app component'):
            self.screen()
        self.backend.focus = 'Window{abc u0 com.example.other/.Main}'
        with self.assertRaisesRegex(AppError, 'does not match'):
            self.screen()
        self.assertEqual(self.tools.screens, {})

    def test_screen_changed_during_capture_issues_no_token(self):
        self.backend.focus_sequence = [FOCUS, TERMUX_FOCUS]
        with self.assertRaisesRegex(AppError, 'changed during'):
            self.screen()
        self.assertEqual(self.tools.screens, {})

    def test_tap_requires_exact_approval_and_consumes_token_once(self):
        token = self.screen()
        result = self.command('tap', token, '20', '120')
        self.assertTrue(result['command_accepted'])
        self.assertEqual(self.approvals[0]['argv'], ['@phone', 'tap', token, '20', '120'])
        self.assertIn('Save', self.approvals[0]['description'])
        self.assertIn('within 12 seconds', self.approvals[0]['description'])
        self.assertEqual(self.backend.input_commands(), [['/system/bin/cmd', 'input', '-d', '0', 'tap', '20', '120']])
        with self.assertRaisesRegex(AppError, 'Screen token'):
            self.command('tap', token, '20', '120')
        self.assertEqual(len(self.approvals), 1)

    def test_approval_waits_for_return_from_termux_to_original_window(self):
        token = self.screen()
        self.approval_hook = lambda: setattr(self.backend, 'focus_sequence', [TERMUX_FOCUS, 'Window{c u0 NotificationShade}', FOCUS])
        self.command('tap', token, '20', '120')
        self.assertGreater(self.now, 100)
        self.assertEqual(len(self.backend.input_commands()), 1)

    def test_changed_window_after_approval_times_out_without_input(self):
        token = self.screen()
        self.approval_hook = lambda: setattr(self.backend, 'focus', TERMUX_FOCUS)
        with self.assertRaisesRegex(AppError, 'within 12 seconds'):
            self.command('tap', token, '20', '120')
        self.assertEqual(self.backend.input_commands(), [])
        self.assertNotIn(token, self.tools.screens)

    def test_token_must_belong_to_same_session_and_be_unexpired(self):
        token = self.screen()
        self.agent.sid = 'session-b'
        with self.assertRaisesRegex(AppError, 'another conversation'):
            self.command('tap', token, '20', '120')
        self.agent.sid = 'session-a'
        self.now += 61
        with self.assertRaisesRegex(AppError, 'expired'):
            self.command('tap', token, '20', '120')
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.backend.input_commands(), [])

    def test_expiry_during_approval_or_return_never_sends_input(self):
        token = self.screen()
        self.approval_hook = lambda: self.advance(61)
        with self.assertRaisesRegex(AppError, 'expired'):
            self.command('tap', token, '20', '120')
        token = self.screen()
        def leave_little_time():
            self.advance(59.9)
            self.backend.focus = TERMUX_FOCUS
        self.approval_hook = leave_little_time
        with self.assertRaisesRegex(AppError, 'expired'):
            self.command('tap', token, '20', '120')
        self.assertEqual(self.backend.input_commands(), [])

    def test_cancel_or_denial_while_approving_never_sends_input(self):
        token = self.screen()
        self.approval_hook = self.agent.cancelled.set
        with self.assertRaisesRegex(AppError, 'cancelled'):
            self.command('tap', token, '20', '120')
        self.assertNotIn(token, self.tools.screens)
        self.agent.cancelled.clear()
        token = self.screen()
        def deny():
            raise AppError('User denied this action')
        self.approval_hook = deny
        with self.assertRaisesRegex(AppError, 'denied'):
            self.command('tap', token, '20', '120')
        self.assertNotIn(token, self.tools.screens)
        self.assertEqual(self.backend.input_commands(), [])

    def test_cancel_while_returning_to_app_prevents_input(self):
        token = self.screen()
        def cancel_on_foreground(command):
            if command[:2] == ['/system/bin/dumpsys', 'window']:
                self.agent.cancelled.set()
        self.backend.hook = cancel_on_foreground
        with self.assertRaisesRegex(AppError, 'cancelled'):
            self.command('tap', token, '20', '120')
        self.assertEqual(self.backend.input_commands(), [])

    def test_ui_coordinates_and_swipe_duration_validate_before_approval(self):
        token = self.screen()
        for args in [('tap', token, '200', '1'), ('tap', token, '1', '400'),
                     ('tap', token, '-1', '1'), ('swipe', token, '1', '1', '2', '2', '99'),
                     ('swipe', token, '1', '1', '2', '2', '2001')]:
            with self.subTest(args=args), self.assertRaises(AppError):
                self.command(*args)
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.backend.input_commands(), [])
        self.command('swipe', token, '10', '350', '10', '30', '500')
        self.assertEqual(self.backend.input_commands()[-1],
                         ['/system/bin/cmd', 'input', '-d', '0', 'swipe', '10', '350', '10', '30', '500'])

    def test_typing_preserves_literal_shell_characters_and_does_not_press_enter(self):
        token = self.screen()
        value = "hello ' \" $(touch /never) ; x"
        self.command('type', token, value)
        self.assertEqual(self.approvals[0]['argv'], ['@phone', 'type', token, value])
        self.assertEqual(self.backend.input_commands(),
                         [['/system/bin/cmd', 'input', '-d', '0', 'text', value.replace(' ', '%s')]])

    def test_typing_rejects_passwords_unicode_controls_and_percent(self):
        token = self.screen()
        for value in ('', 'a\nb', '100%', 'café'):
            with self.subTest(value=value), self.assertRaises(AppError):
                self.command('type', token, value)
        for node in self.tools.screens[token]['nodes']:
            if node['editable'] and node['focused']:
                node['password'] = True
        with self.assertRaisesRegex(AppError, 'non-password'):
            self.command('type', token, 'abc')
        self.assertEqual(self.approvals, [])

    def test_automated_input_into_termux_is_blocked(self):
        token = self.screen()
        self.tools.screens[token]['focus'] = TERMUX_FOCUS
        with self.assertRaisesRegex(AppError, 'Termux is blocked'):
            self.command('tap', token, '20', '120')
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.backend.input_commands(), [])

    def test_new_screen_or_direct_navigation_invalidates_old_token(self):
        old = self.screen()
        new = self.screen()
        self.assertNotIn(old, self.tools.screens)
        self.assertIn(new, self.tools.screens)
        self.command('settings', 'main')
        self.assertNotIn(new, self.tools.screens)

    def test_token_consumption_is_atomic_across_competing_requests(self):
        token = self.screen()
        barrier = threading.Barrier(2)
        results = []
        def consume():
            barrier.wait()
            try:
                results.append(self.tools._snapshot('session-a', token, consume=True))
            except AppError:
                results.append(None)
        workers = [threading.Thread(target=consume) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(1)
            self.assertFalse(worker.is_alive())
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_stale_or_cancelled_request_does_not_start_any_command(self):
        with self.assertRaisesRegex(AppError, 'stale'):
            self.tools.execute(self.agent, 'other', ['@phone', 'home'])
        self.agent.cancelled.set()
        with self.assertRaisesRegex(AppError, 'cancelled'):
            self.command('home')
        self.assertEqual(self.backend.calls, [])


class PhoneRunnerTests(unittest.TestCase):
    def test_already_cancelled_command_never_spawns(self):
        event = threading.Event(); event.set()
        with patch('phone_tools.subprocess.Popen') as popen, self.assertRaisesRegex(AppError, 'before it started'):
            _run([sys.executable, '-c', 'pass'], cancel_event=event)
        popen.assert_not_called()

    def test_closed_output_does_not_hide_timeout(self):
        source = 'import os,time; os.close(1); os.close(2); time.sleep(20)'
        start = time.monotonic()
        with self.assertRaisesRegex(AppError, 'timed out'):
            _run([sys.executable, '-c', source], timeout=.2)
        self.assertLess(time.monotonic() - start, 2)

    def test_closed_output_does_not_hide_cancellation(self):
        event = threading.Event()
        timer = threading.Timer(.15, event.set)
        timer.start()
        start = time.monotonic()
        try:
            with self.assertRaisesRegex(AppError, 'cancelled'):
                _run([sys.executable, '-c', 'import os,time; os.close(1); os.close(2); time.sleep(20)'],
                     timeout=10, cancel_event=event)
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - start, 2)


if __name__ == '__main__':
    unittest.main()
