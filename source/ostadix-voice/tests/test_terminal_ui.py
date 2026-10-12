"""Offline UI, live PTY, and local routing checks. No cloud or model requests."""
import copy
import errno
import io
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile
import termios
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from terminal import TerminalPrompt, TerminalSession, TerminalUI, cell_width
from test_app import FakeRPC, eventually
from test_terminal import Audio


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.prompt = TerminalPrompt(self.output)

    def test_split_unicode_and_editing_preserve_exact_request(self):
        encoded = 'Ask 🦙 مرحبا'.encode()
        lines = []
        for byte in encoded:
            lines += self.prompt.feed(bytes([byte]))
        self.assertEqual(lines, [])
        self.assertEqual(self.prompt.text, 'Ask 🦙 مرحبا')
        self.prompt.feed(b'\x1b[D\x7f')
        self.assertEqual(self.prompt.feed(b'\r'), ['Ask 🦙 مرحا'])

    def test_bracketed_paste_cannot_dispatch_commands(self):
        self.assertEqual(self.prompt.feed(b'\x1b[200~hello\n/approve deadbeef\n/quit\x1b[201~'), [])
        self.assertEqual(self.prompt.feed(b'\r'), ['hello /approve deadbeef /quit'])

    def test_edit_while_output_arrives_preserves_input(self):
        self.prompt.visible = True
        self.prompt.feed('Draft 🦙 request'.encode())
        self.prompt.feed(b'\x1b[D\x1b[D')
        position = self.prompt.position
        self.prompt.write('Local worker completed')
        self.assertEqual(self.prompt.text, 'Draft 🦙 request')
        self.assertEqual(self.prompt.position, position)
        self.assertIn('Local worker completed\n', self.output.getvalue())
        self.assertIn('Draft 🦙 request', self.output.getvalue().split('\n')[-1])

    def test_crlf_is_one_submit_and_history_restores_draft(self):
        self.assertEqual(self.prompt.feed(b'one\r\n'), ['one'])
        self.prompt.feed(b'draft\x1b[A')
        self.assertEqual(self.prompt.text, 'one')
        self.prompt.feed(b'\x1b[B')
        self.assertEqual(self.prompt.text, 'draft')

    def test_resize_bounds_wide_input_without_discarding_text(self):
        self.prompt.feed(('全' * 90).encode())
        with patch('terminal.shutil.get_terminal_size', return_value=os.terminal_size((32, 20))):
            frame = self.prompt.frame()
            shown = frame.split('\x1b[2K', 1)[1].split('\r', 1)[0]
            self.assertLess(cell_width(shown), 32)
            self.assertEqual(self.prompt.text, '全' * 90)

    def test_stream_preview_does_not_erase_pending_input(self):
        self.prompt.visible = True
        self.prompt.feed(b'next question')
        self.prompt.preview = 'Codex · Answer arriving'
        self.prompt.render()
        self.prompt.preview = ''
        self.prompt.write('Codex: Answer arriving now.')
        self.assertIn('\x1b[1A', self.output.getvalue())
        self.assertEqual(self.prompt.feed(b'\n'), ['next question'])

    def test_real_pty_keeps_bytes_and_restores_terminal_modes(self):
        master, slave = pty.openpty()
        stream = os.fdopen(os.dup(slave), 'w', buffering=1)
        input_stream = os.fdopen(os.dup(slave), 'r')
        original = termios.tcgetattr(slave)
        try:
            prompt = TerminalPrompt(stream, input_stream)
            with prompt:
                self.assertFalse(termios.tcgetattr(slave)[3] & termios.ICANON)
                os.write(master, 'Phone dictation 🦙'.encode())
                self.assertTrue(select.select([slave], [], [], 2)[0])
                self.assertEqual(prompt.feed(os.read(slave, 4096)), [])
                prompt.write('Worker finished while typing')
                os.write(master, b'\r')
                self.assertTrue(select.select([slave], [], [], 2)[0])
                self.assertEqual(prompt.feed(os.read(slave, 4096)), ['Phone dictation 🦙'])
            self.assertEqual(termios.tcgetattr(slave), original)
            self.assertTrue(select.select([master], [], [], 2)[0])
            output = b''
            deadline = time.monotonic() + 2
            while b'\x1b[?2004l' not in output and time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    output += os.read(master, 8192)
            self.assertIn(b'\x1b[?2004h', output)
            self.assertIn(b'\x1b[?2004l', output)
        finally:
            stream.close()
            input_stream.close()
            os.close(master)
            os.close(slave)

    def test_real_ui_typing_survives_background_event_and_quits(self):
        source = '''
import pathlib, tempfile, threading, time
from terminal import TerminalSession, TerminalUI
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory) / 'workspace'; root.mkdir()
    session = TerminalSession(root, pathlib.Path(directory) / 'state')
    ui = TerminalUI(session, audio=False); ui.local = None
    ui.companion_next_poll = float('inf')
    def notice():
        time.sleep(.3)
        session.store.event(session.sid, 'local_assistant', {
            'action': 'create', 'id': 'listener-fixture', 'name': 'Listener', 'state': 'waiting'})
        session.store.event(session.sid, 'notice', {'text': 'BACKGROUND EVENT'})
    threading.Thread(target=notice, daemon=True).start()
    try: ui.run()
    finally: session.close()
'''
        master, slave = pty.openpty()
        process = subprocess.Popen([sys.executable, '-c', source], stdin=slave, stdout=slave, stderr=slave,
                                   cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, TERM='xterm-256color'))
        captured = b''
        def read_until(marker):
            nonlocal captured
            deadline = time.monotonic() + 4
            while marker not in captured and time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    captured += os.read(master, 16384)
            self.assertIn(marker, captured)
        try:
            read_until(b'\x1b[?2004h')
            os.write(master, b'/sta')
            read_until(b'BACKGROUND EVENT')
            self.assertNotIn(b'Traceback', captured)
            os.write(master, b'tus\r')
            read_until(b'Codex: ready on demand')
            os.write(master, b'/quit\r')
            process.wait(timeout=4)
            self.assertEqual(process.returncode, 0, captured.decode(errors='replace'))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            os.close(master)
            os.close(slave)

    def test_stopped_background_session_exits_and_preserves_shell_terminal(self):
        # A controlling terminal and separate process groups are necessary:
        # openpty/Popen alone cannot expose SIGTTIN/SIGTTOU job-control stops.
        source = '''
import copy, fcntl, json, os, signal, sys, termios, time
from pathlib import Path

fcntl.ioctl(0, termios.TIOCSCTTY, 0)
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
original = termios.tcgetattr(0)
ready_read, ready_write = os.pipe()
go_read, go_write = os.pipe()
child = os.fork()
if child == 0:
    os.setpgid(0, 0)
    signal.signal(signal.SIGTTOU, signal.SIG_DFL)
    os.close(ready_read); os.close(go_write)
    os.read(go_read, 1)
    import terminal
    def wait_for_stop(ui):
        os.write(ready_write, b'R')
        if sys.argv[3] == 'read':
            os.read(0, 1)
        else:
            while not ui.quit:
                time.sleep(.01)
    terminal.TerminalUI.run_loop = wait_for_stop
    # The fixture has no model/audio requests and must also run in root CI.
    terminal.os.geteuid = lambda: 10000
    terminal.main(['--workspace', sys.argv[1], '--state-dir', sys.argv[2], '--no-audio'])
    raise SystemExit(0)

os.close(ready_write); os.close(go_read)
reaped = False
try:
    os.setpgid(child, child)
    os.tcsetpgrp(0, child)
    os.write(go_write, b'G')
    assert os.read(ready_read, 1) == b'R', 'app did not reach input loop'
    os.kill(child, signal.SIGSTOP)
    _, status = os.waitpid(child, os.WUNTRACED)
    assert os.WIFSTOPPED(status), 'app did not suspend'
    os.tcsetpgrp(0, os.getpgrp())
    shell_modes = copy.deepcopy(original)
    shell_modes[3] ^= termios.ECHONL
    shell_modes[3] |= termios.TOSTOP
    termios.tcsetattr(0, termios.TCSANOW, shell_modes)
    os.kill(child, signal.SIGTERM)
    os.kill(child, signal.SIGCONT)
    deadline = time.monotonic() + 3
    outcome = {'timeout': True}
    while time.monotonic() < deadline:
        pid, status = os.waitpid(child, os.WNOHANG | os.WUNTRACED)
        if pid:
            if os.WIFSTOPPED(status):
                outcome = {'stopped_again': os.WSTOPSIG(status)}
            else:
                reaped = True
                outcome = {'exit': os.waitstatus_to_exitcode(status)}
            break
        time.sleep(.01)
    outcome['shell_modes_preserved'] = termios.tcgetattr(0) == shell_modes
    if reaped:
        with (Path(sys.argv[2]) / 'server.lock').open('r') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        outcome['session_released'] = True
    print('JOB_CONTROL_RESULT=' + json.dumps(outcome), flush=True)
finally:
    if not reaped:
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'workspace'
            root.mkdir()
            for mode in ('read', 'idle'):
                with self.subTest(mode=mode):
                    master, slave = pty.openpty()
                    process = subprocess.Popen(
                        [sys.executable, '-c', source, str(root), str(Path(directory) / mode), mode],
                        stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                        cwd=Path(__file__).resolve().parents[1],
                        env=dict(os.environ, TERM='xterm-256color'))
                    os.close(slave)
                    captured = b''
                    try:
                        deadline = time.monotonic() + 8
                        while time.monotonic() < deadline:
                            if select.select([master], [], [], .1)[0]:
                                try:
                                    chunk = os.read(master, 16384)
                                except OSError as error:
                                    if error.errno != errno.EIO:
                                        raise
                                    break
                                if not chunk:
                                    break
                                captured += chunk
                            elif process.poll() is not None:
                                break
                        process.wait(timeout=2)
                        output = captured.decode(errors='replace')
                        self.assertEqual(process.returncode, 0, output)
                        self.assertIn('JOB_CONTROL_RESULT=', output)
                        result = json.loads(output.split('JOB_CONTROL_RESULT=', 1)[1].splitlines()[0])
                        self.assertEqual(result, {'exit': 0, 'shell_modes_preserved': True,
                                                  'session_released': True}, output)
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait(timeout=3)
                        os.close(master)


class LocalFixture:
    def __init__(self):
        self.calls = []
        self.job = {'id': '12345678abcdef', 'state': 'queued', 'role': 'assistant'}
    def status(self):
        self.calls.append(('status',))
        return {'running': True, 'ready': True, 'model': {'name': 'Huihui LFM2', 'quantization': 'Q8_0'}, 'active': 0, 'queued': 0}
    def submit(self, owner, task, **options):
        self.calls.append(('submit', owner, task, options))
        return self.job.copy()
    def jobs(self, owner):
        self.calls.append(('jobs', owner))
        return [self.job.copy()]
    def read(self, owner, job_id, **options):
        self.calls.append(('read', owner, job_id, options))
        return dict(self.job, state='completed', result='Local answer', usage={'completion_tokens': 4})
    def cancel(self, owner, job_id=None):
        self.calls.append(('cancel', owner, job_id))
        return {'cancelled': 1}


class AssistantFixture(LocalFixture):
    def __init__(self):
        super().__init__()
        self.assistants = {}

    def assistant_create(self, owner, name, role='assistant'):
        self.calls.append(('assistant_create', owner, name, role))
        item = {'id': 'abcdef1234567890abcdef1234567890', 'owner': owner, 'name': name, 'role': role,
                'state': 'waiting', 'guidance': '', 'memory': '', 'assignment': None}
        self.assistants[(owner, name)] = item
        return copy.deepcopy(item)

    def assistant_list(self, owner):
        self.calls.append(('assistant_list', owner))
        return [copy.deepcopy(item) for (scope, _), item in self.assistants.items() if scope == owner]

    def assistant_read(self, owner, name):
        self.calls.append(('assistant_read', owner, name))
        return copy.deepcopy(self.assistants[(owner, name)])

    def assistant_assign(self, owner, name, task, max_steps=2, max_tokens=512):
        self.calls.append(('assistant_assign', owner, name, task, max_steps, max_tokens))
        item = self.assistants[(owner, name)]
        item.update(state='queued', assignment={'id': 'assignment-123', 'state': 'queued', 'task': task,
                    'max_steps': max_steps, 'max_tokens': max_tokens, 'completed_steps': 0, 'latest_result': '', 'steps': []})
        return copy.deepcopy(item)

    def assistant_guide(self, owner, name, text):
        self.calls.append(('assistant_guide', owner, name, text))
        self.assistants[(owner, name)]['guidance'] = text
        return copy.deepcopy(self.assistants[(owner, name)])

    def assistant_pause(self, owner, name):
        self.calls.append(('assistant_pause', owner, name))
        self.assistants[(owner, name)]['state'] = 'pause_pending'
        return copy.deepcopy(self.assistants[(owner, name)])

    def assistant_resume(self, owner, name):
        self.calls.append(('assistant_resume', owner, name))
        self.assistants[(owner, name)]['state'] = 'running'
        return copy.deepcopy(self.assistants[(owner, name)])

    def assistant_cancel(self, owner, name):
        self.calls.append(('assistant_cancel', owner, name))
        self.assistants[(owner, name)]['state'] = 'cancelled'
        return copy.deepcopy(self.assistants[(owner, name)])


class FluidUITests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        self.root = base / 'workspace'
        self.root.mkdir()
        self.session = TerminalSession(self.root, base / 'state', FakeRPC)
        self.output = []
        self.audio = Audio()
        self.ui = TerminalUI(self.session, self.audio, self.output.append)
        self.ui.local = None
        self.ui.companion = Mock()
        self.ui.companion.messages.return_value = {'messages': [], 'eligible': False}
        self.ui.restore()
    def tearDown(self):
        self.session.close()
        self.directory.cleanup()

    def settle_local(self):
        eventually(lambda: not self.ui.local_events.empty())
        self.ui.pump_local()

    def test_compact_banner_and_full_help_on_request(self):
        self.output.clear()
        self.ui.banner()
        banner = '\n'.join(self.output)
        self.assertLessEqual(len(banner.splitlines()), 2)
        self.assertIn('Ostadix', banner)
        self.assertIn('spoken replies', banner)
        self.assertIn('Type to chat', banner)
        self.assertIn('Enter to talk', banner)
        for command in ('/voice on', '/help'):
            self.assertIn(command, banner)
        self.assertNotIn('/approve ID', banner)
        self.ui.handle('/help')
        self.assertIn('/approvals on|off', self.output[-1])
        self.assertIn('/help all', self.output[-1])
        self.assertLessEqual(len(self.output[-1].splitlines()), 10)
        self.assertNotIn('/assistant create', self.output[-1])
        self.ui.handle('/help all')
        self.assertIn('/audio', self.output[-1])
        self.assertIn('/assistant create', self.output[-1])

    def test_audio_controls_report_installed_commands_without_using_hardware(self):
        self.output.clear()
        with patch('terminal.shutil.which', side_effect=lambda name: '/fixture/' + name), \
                patch('terminal.subprocess.Popen') as popen, \
                patch('terminal.subprocess.run') as run:
            self.ui.handle('/audio')
        output = '\n'.join(self.output)
        self.assertIn('idle', output)
        self.assertIn('automatic speech on', output)
        self.assertIn('installed', output.lower())
        self.assertIn('microphone', output.lower())
        self.assertIn('speaker', output.lower())
        self.assertIn('allow microphone', output.lower())
        self.assertIn('foreground', output.lower())
        for claim in ('microphone verified', 'speaker verified', 'audio verified'):
            self.assertNotIn(claim, output.lower())
        self.assertEqual(self.audio.calls, [])
        self.assertIsNone(self.session.agent.rpc)
        popen.assert_not_called()
        run.assert_not_called()

    def test_audio_controls_explain_missing_commands_and_keyboard_fallback(self):
        self.output.clear()
        with patch('terminal.shutil.which', return_value=None):
            self.ui.handle('/audio')
        output = '\n'.join(self.output)
        self.assertIn('missing', output.lower())
        self.assertIn('termux-api', output)
        self.assertIn('Termux:API', output)
        self.assertIn('keyboard', output.lower())
        self.assertEqual(self.audio.calls, [])
        self.assertIsNone(self.session.agent.rpc)

    def test_status_uses_the_audio_summary_and_shows_stopping(self):
        self.audio.stopping = True
        self.ui.audio = False
        with patch('terminal.shutil.which', return_value=None):
            self.output.clear()
            self.ui.handle('/audio')
            audio_lines = [line for line in self.output
                           if line.startswith(('Audio:', 'Microphone:', 'Speaker:'))]
            self.output.clear()
            self.ui.handle('/status')
        self.assertEqual(len(audio_lines), 3)
        self.assertTrue(all(line in self.output for line in audio_lines))
        output = '\n'.join(self.output)
        self.assertIn('stopping', output.lower())
        self.assertIn('automatic speech off', output)
        self.assertEqual(self.audio.calls, [])
        self.assertIsNone(self.session.agent.rpc)

    def test_failed_or_cancelled_task_never_speaks_as_an_answer(self):
        for status in ('failed', 'interrupted'):
            self.session.store.event(self.session.sid, 'finished', {'status': status, 'text': 'Task error'})
            self.ui.pump()
        self.assertEqual(self.audio.calls, [])
        self.assertEqual(self.ui.last_answer, '')

    def test_companion_controls_are_local_and_reply_text_is_data(self):
        controller = self.ui.companion
        controller.status.return_value = {'enabled': True, 'running': True, 'phase': 'waiting'}
        controller.read.return_value = {'message': {'id': 'greeting', 'text': 'What would you like to learn?'}}
        controller.reply.return_value = {'phase': 'queued'}
        controller.snooze.return_value = {'enabled': True, 'snoozed_until': time.time() + 3600}
        controller.dismiss.return_value = {}
        for command, operation, expected in (
                ('/companion', 'status', ()), ('/companion read', 'read', ()),
                ('/companion reply /quit is a command I am learning', 'reply', ('/quit is a command I am learning',)),
                ('/companion snooze', 'snooze', ()), ('/companion dismiss', 'dismiss', ())):
            self.ui.handle(command)
            eventually(lambda: not self.ui.companion_busy)
            self.ui.companion_next_poll = time.monotonic() + 100
            self.ui.pump_companion()
            if operation == 'snooze':
                controller.snooze.assert_called_once_with(minutes=60)
            else:
                getattr(controller, operation).assert_called_once_with(*expected)
        self.assertTrue(any('What would you like to learn?' in text for text in self.output))
        self.assertTrue(any('reply queued on your phone' in text for text in self.output))
        self.assertFalse(self.ui.quit)
        controller.enable.assert_not_called(); controller.disable.assert_not_called()
        self.assertIsNone(self.session.agent.rpc)
        self.assertEqual(self.audio.calls, [])

    def test_companion_control_requests_remain_responsive_and_ordered(self):
        controller = self.ui.companion
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def enable():
            entered.set()
            self.assertTrue(release.wait(3))
            return {'enabled': True, 'running': True}
        controller.enable.side_effect = enable
        controller.disable.return_value = {'enabled': False}
        self.ui.handle('/companion on')
        self.assertTrue(entered.wait(1))
        self.ui.handle('/companion off')
        self.ui.handle('/help all')
        self.assertIn('/companion off', self.output[-1].replace('/companion on|off', '/companion off'))
        controller.disable.assert_not_called()
        release.set()
        eventually(lambda: not self.ui.companion_busy)
        self.ui.companion_next_poll = time.monotonic() + 100
        self.ui.pump_companion()
        self.assertEqual([item[0] for item in controller.method_calls[:2]], ['enable', 'disable'])
        self.assertIn('Local companion · off', '\n'.join(self.output))
        self.assertEqual(self.audio.calls, [])
        self.assertIsNone(self.session.agent.rpc)

    def test_companion_invalid_controls_never_reach_service(self):
        for command in ('/companion on extra', '/companion read extra', '/companion reply',
                        '/companion snooze 0', '/companion snooze -1', '/companion snooze 1441',
                        '/companion snooze 5 hours', '/companion snooze ' + '9' * 5000,
                        '/companion dismiss extra', '/companion unknown'):
            with self.subTest(command=command[:60]), self.assertRaisesRegex(Exception, 'Use /companion'):
                self.ui.handle(command)
        self.assertEqual(self.ui.companion.method_calls, [])

    def companion_poll_event(self, *, eligible=True, ident='checkin-one', text='What do you predict?', **fields):
        message = dict(id=ident, text=text, kind='checkin', display_pending=True)
        message.update(fields)
        self.ui.companion_next_poll = time.monotonic() + 100
        self.ui.companion_events.put(('poll', {'eligible': eligible, 'messages': [message]}, None))

    def test_companion_never_interrupts_typing_drafts_audio_or_tasks(self):
        self.output.clear()
        guards = [
            (lambda: setattr(self.ui, 'prompt', types.SimpleNamespace(text='draft', pasting=False)),
             lambda: setattr(self.ui, 'prompt', None)),
            (lambda: self.session.draft('saved speech'), lambda: self.session.draft('')),
            (lambda: setattr(self.audio, 'mode', 'speaking'), lambda: setattr(self.audio, 'mode', None)),
            (lambda: setattr(self.audio, 'mode', 'listening'), lambda: setattr(self.audio, 'mode', None)),
            (lambda: setattr(self.ui, 'handsfree', True), lambda: setattr(self.ui, 'handsfree', False)),
            (lambda: setattr(self.session.agent, 'active', True), lambda: setattr(self.session.agent, 'active', False)),
            (lambda: self.ui.local_status.update(active=1), lambda: self.ui.local_status.update(active=0)),
            (lambda: self.ui.local_status.update(queued=1), lambda: self.ui.local_status.update(queued=0)),
        ]
        for enable, disable in guards:
            enable()
            try:
                self.companion_poll_event()
                self.ui.pump_companion()
                self.assertEqual(self.output, [])
            finally:
                disable()
        self.ui.pump_companion()
        self.assertEqual(len(self.output), 1)
        self.assertIn('Local companion: What do you predict?', self.output[0])
        self.assertIn('/companion reply YOUR MESSAGE', self.output[0])
        self.assertEqual(self.audio.calls, [])
        self.assertIsNone(self.session.agent.rpc)

    def test_companion_pending_messages_require_current_eligibility_and_are_not_replayed(self):
        self.output.clear()
        self.companion_poll_event(eligible=False)
        self.ui.pump_companion()
        self.assertEqual(self.output, [])
        self.companion_poll_event()
        self.ui.pump_companion()
        self.companion_poll_event()
        self.ui.pump_companion()
        self.assertEqual(len(self.output), 1)
        self.assertIn('checkin-one', json.loads(self.session.store.setting('terminal_companion_seen')))
        self.ui = TerminalUI(self.session, self.audio, self.output.append)
        self.ui.local = None
        self.ui.companion = Mock()
        self.companion_poll_event()
        self.ui.pump_companion()
        self.assertEqual(len(self.output), 1)
        self.companion_poll_event(ident='new-reply', kind='reply')
        self.ui.pump_companion()
        self.assertEqual(len(self.output), 2)

    def test_companion_errors_and_shutdown_do_not_start_audio_or_show_pending_message(self):
        self.output.clear()
        self.ui.companion_next_poll = time.monotonic() + 100
        self.ui.companion_events.put(('poll', None, 'Temporary unavailable'))
        self.ui.pump_companion()
        self.assertEqual(self.output, [])
        self.ui.companion_events.put(('read', None, 'Message unavailable'))
        self.ui.pump_companion()
        self.assertEqual(self.output, ['Local companion: Message unavailable'])
        self.ui.quit = True
        self.companion_poll_event()
        self.ui.pump_companion()
        self.assertEqual(len(self.output), 1)
        self.assertEqual(self.audio.calls, [])
        self.ui.companion.enable.assert_not_called()

    def test_optimizer_status_and_history_are_local_read_only_controls(self):
        controller = Mock()
        controller.status.return_value = {'enabled': False, 'running': False, 'objective': 'balanced',
                                          'model_backend': 'litert-npu', 'managed_effects': []}
        controller.history.return_value = {'events': [{'kind': 'stopped', 'message': 'Restoration completed'}]}
        self.ui.optimizer = controller
        for command, operation in (('/optimizer', 'status'), ('/optimizer history', 'history')):
            self.ui.handle(command)
            eventually(lambda: not self.ui.optimizer_events.empty())
            self.ui.pump_optimizer()
            self.assertIn('Optimizer ' + operation, self.output[-1])
        controller.status.assert_called_once_with()
        controller.history.assert_called_once_with(limit=10)
        controller.enable.assert_not_called(); controller.disable.assert_not_called()
        self.assertIn('completed', self.output[-1])
        self.assertIsNone(self.session.agent.rpc)
        self.assertEqual(self.audio.calls, [])

    def test_optimizer_controls_remain_responsive_and_keep_request_order(self):
        controller = Mock()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def enable(**kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return {'enabled': True, 'objective': kwargs['objective']}
        controller.enable.side_effect = enable
        controller.disable.return_value = {'enabled': False, 'managed_effects': [],
                                           'restoration': {'ok': True, 'restored': 5, 'skipped': []}}
        self.ui.optimizer = controller
        started = time.monotonic()
        self.ui.handle('/optimizer on battery')
        self.assertLess(time.monotonic() - started, .5)
        self.assertTrue(entered.wait(1))
        self.ui.handle('/optimizer off')
        self.ui.handle('/help all')
        self.assertIn('/optimizer off', self.output[-1])
        controller.disable.assert_not_called()
        release.set()
        eventually(lambda: not self.ui.optimizer_busy)
        self.ui.pump_optimizer()
        self.assertEqual([call[0] for call in controller.method_calls], ['enable', 'disable'])
        controller.enable.assert_called_once_with(objective='battery')
        self.assertIn('Restoration: 5 threads restored', self.output[-1])
        self.assertIsNone(self.session.agent.rpc)
        self.assertEqual(self.audio.calls, [])

    def test_optimizer_invalid_controls_never_reach_controller(self):
        controller = Mock()
        self.ui.optimizer = controller
        for command in ('/optimizer on root', '/optimizer off performance', '/optimizer run',
                        '/optimizer history 99', '/optimizer on balanced extra'):
            with self.subTest(command=command), self.assertRaisesRegex(Exception, 'Use /optimizer'):
                self.ui.handle(command)
        self.assertEqual(controller.method_calls, [])
        self.assertFalse(self.ui.optimizer_busy)

    def test_optimizer_failure_does_not_claim_settings_were_restored(self):
        controller = Mock()
        controller.disable.side_effect = RuntimeError('Baseline restoration could not be confirmed')
        self.ui.optimizer = controller
        self.ui.handle('/optimizer off')
        eventually(lambda: not self.ui.optimizer_events.empty())
        self.ui.pump_optimizer()
        self.assertEqual(self.output[-1], 'Optimizer: Baseline restoration could not be confirmed')
        self.assertIsNone(self.session.agent.rpc)
        self.assertEqual(self.audio.calls, [])

    def test_optimizer_status_is_compact_and_shows_actual_change_not_pending_advice(self):
        result = {'enabled': True, 'running': True, 'objective': 'balanced', 'phase': 'monitoring',
                  'model_backend': 'litert-npu', 'sample_seconds': 10, 'analysis_seconds': 60,
                  'last_observation': {'battery_percent': 52, 'battery_temp_c': 32.4, 'memory_available_mb': 3686.4},
                  'last_model_analysis': {'recommendation': {'action': 'normal', 'reason': 'Conditions are healthy.'}},
                  'last_decision': {'action': 'observe', 'nice_delta': 0},
                  'last_action': {'decision': {'nice_delta': 5}, 'result': {'ok': True, 'applied': 5}},
                  'managed_effects': {'threads': [{'internal_journal_marker': 'hidden'}] * 512}}
        self.ui.optimizer_events.put(('status', result, None))
        self.ui.pump_optimizer()
        output = self.output[-1]
        self.assertIn('running · balanced · monitoring', output)
        self.assertIn('Backend NPU · samples 10s · analysis 60s when idle', output)
        self.assertIn('battery 52% · 32.4°C · 3.6 GiB available', output)
        self.assertIn('Model: normal · Conditions are healthy.', output)
        self.assertIn('Last change: nice +5 from baseline · 5 threads', output)
        self.assertNotIn('internal_journal_marker', output)
        self.assertNotIn('last_decision', output)
        self.assertLess(len(output), 600)
        self.assertEqual(len(output.splitlines()), 5)
        self.assertEqual(self.audio.calls, [])
        self.assertIsNone(self.session.agent.rpc)

    def test_optimizer_compact_output_preserves_unknowns_and_restoration_errors(self):
        result = {'enabled': False, 'running': False, 'objective': 'battery', 'phase': 'stopped',
                  'last_observation': {'battery_percent': None, 'battery_temp_c': None},
                  'restoration': {'ok': False, 'error': 'Readback did not match'},
                  'error': 'Priority restoration remains incomplete', 'guardian_error': 'Recovery unavailable',
                  'wake_release_error': 'Lease release failed; expires within 30 seconds'}
        self.ui.optimizer_events.put(('off', result, None))
        self.ui.pump_optimizer()
        output = self.output[-1]
        self.assertIn('Optimizer off · off · battery', output)
        self.assertIn('Phone: battery unknown · unknown · unknown', output)
        self.assertIn('Restoration: incomplete · Readback did not match', output)
        self.assertIn('Error: Priority restoration remains incomplete', output)
        self.assertIn('Recovery error: Recovery unavailable', output)
        self.assertIn('Wake release error: Lease release failed', output)
        self.assertNotIn('threads restored', output)
        result['running'] = True
        self.ui.optimizer_events.put(('off', result, None))
        self.ui.pump_optimizer()
        self.assertIn('disabled, stopping', self.output[-1])

    def test_optimizer_history_is_bounded_and_shows_assessments_actions_and_errors(self):
        events = [{'kind': 'model_analysis', 'recommendation': {'action': 'eco', 'reason': 'Reduce CPU pressure.'}},
                  {'kind': 'priority_action', 'decision': {'nice_delta': 0}, 'result': {'ok': True, 'restored': 5}},
                  {'kind': 'error', 'message': 'NPU unavailable\n' + 'x' * 1000},
                  {'kind': 'observation', 'telemetry': {'battery_percent': 50, 'battery_temp_c': 33,
                                                      'memory_available_mb': 2048}}]
        events += [{'kind': 'analysis_submitted', 'job_id': 'private_job_marker'}] * 8
        self.ui.optimizer_events.put(('history', {'events': events}, None))
        self.ui.pump_optimizer()
        output = self.output[-1]
        self.assertIn('Optimizer history · newest first', output)
        self.assertIn('model eco · Reduce CPU pressure.', output)
        self.assertIn('priority restored baseline · 5 threads', output)
        self.assertIn('error · NPU unavailable', output)
        self.assertIn('battery 50% · 33.0°C · 2.0 GiB available', output)
        self.assertIn('NPU analysis queued', output)
        self.assertNotIn('private_job_marker', output)
        self.assertNotIn('x' * 200, output)
        self.assertEqual(len(output.splitlines()), 11)

    def test_completed_answer_printed_once_and_spoken_once(self):
        self.session.store.event(self.session.sid, 'assistant', {'text': 'Here is the result.'})
        self.session.store.event(self.session.sid, 'finished', {'status': 'idle', 'text': 'Here is the result.'})
        self.ui.pump()
        self.assertEqual(sum('Here is the result.' in line for line in self.output), 1)
        self.assertEqual(self.audio.calls, [('speaking', 'Here is the result.')])

    def test_tool_preview_is_bounded_and_logs_are_lossless(self):
        content = 'long output\n' * 1000 + 'FINAL SENTINEL'
        self.session.store.event(self.session.sid, 'tool_result', {'success': True, 'result': {'content': content}})
        self.ui.pump()
        self.assertLess(len('\n'.join(self.output)), 1200)
        self.assertNotIn('FINAL SENTINEL', '\n'.join(self.output))
        self.ui.handle('/logs')
        self.assertIn('FINAL SENTINEL', '\n'.join(self.output))

    def test_approval_full_arguments_remain_visible(self):
        argument = 'x' * 1800 + 'EXACT END'
        self.session.store.event(self.session.sid, 'approval', {'id': 'abcdef123456', 'warning': 'Review exact action', 'arguments': {'command': argument}})
        self.ui.pump()
        output = '\n'.join(self.output)
        self.assertIn(argument, output)
        self.assertIn('/approve abcdef12', output)

    def test_local_job_is_bounded_saved_and_never_wakes_codex(self):
        fixture = LocalFixture()
        self.ui.local = fixture
        self.ui.handle('/local ask Summarize this locally')
        self.settle_local()
        self.assertIsNone(self.session.agent.rpc)
        submit = next(call for call in fixture.calls if call[0] == 'submit')
        self.assertEqual(submit[2], 'Summarize this locally')
        self.assertEqual(submit[3]['max_tokens'], 512)
        self.assertEqual(submit[1], self.session.local_owner())
        self.ui.local_next_poll = 0
        self.ui.pump_local()
        self.settle_local()
        self.ui.pump()
        events = self.session.store.events(self.session.sid)
        self.assertEqual(len([event for event in events if event['kind'] == 'local_result']), 1)
        self.assertFalse(any(event['kind'] in ('user', 'finished') for event in events))
        self.assertFalse(self.session.agent.active)
        self.assertIsNone(self.session.agent.rpc)
        self.assertEqual(self.audio.calls, [])

    def test_local_async_completion_keeps_original_conversation(self):
        self.ui.local = LocalFixture()
        original = self.session.sid
        self.ui.handle('/local ask First conversation')
        self.session.new('.')
        self.settle_local()
        self.assertTrue(any(event['kind'] == 'local_job' for event in self.session.store.events(original)))
        self.assertEqual(self.session.store.events(self.session.sid), [])

    def test_worker_read_shows_full_saved_result_beyond_preview_limit(self):
        self.ui.local = LocalFixture()
        content = 'saved result line\n' * 500 + 'FINAL SAVED SENTINEL'
        full_result = dict(self.ui.local.job, state='completed', result=content,
                           result_bytes=len(content.encode()), result_truncated=False)
        with patch.object(self.ui.local, 'read', return_value=full_result) as read:
            self.ui.handle('/workers read 12345678')
            self.settle_local()
            self.assertEqual(read.call_args.kwargs, {'wait': 0, 'limit': 65536})
        self.assertIn(content, self.output)
        self.assertFalse(any('display limit' in line for line in self.output))
        self.assertIsNone(self.session.agent.rpc)

    def test_worker_read_distinguishes_source_limit_from_display_truncation(self):
        self.ui.local = LocalFixture()
        limited = dict(self.ui.local.job, state='completed', result='Saved incomplete answer',
                       result_truncated=True, finish_reason='length')
        with patch.object(self.ui.local, 'read', return_value=limited):
            self.ui.handle('/workers read 12345678')
            self.settle_local()
        self.assertIn('Saved incomplete answer', self.output)
        self.assertIn('Worker output reached a token or storage limit; the complete saved portion is shown.', self.output)
        self.assertFalse(any('display limit' in line for line in self.output))

    def test_workers_cancel_all_cancels_only_current_conversation(self):
        self.ui.local = LocalFixture()
        owner = self.session.local_owner()
        self.ui.handle('/workers cancel all')
        self.settle_local()
        self.assertIn(('cancel', owner, None), self.ui.local.calls)
        self.assertIsNone(self.session.agent.rpc)
        self.assertEqual(self.audio.calls, [])

    def test_local_starting_status_is_loading(self):
        self.ui.local = LocalFixture()
        self.ui.local_status = {'running': False, 'ready': False, 'starting': True}
        self.assertIn('Local loading', self.ui.local_summary())
        self.assertNotIn('stopped', self.ui.local_summary())

    def test_local_preview_points_to_worker_full_result(self):
        self.session.store.event(self.session.sid, 'local_result', {
            'id': '12345678abcdef', 'state': 'completed', 'result': 'part ' * 1000,
            'result_truncated': True, 'result_bytes': 10000})
        self.ui.pump()
        output = '\n'.join(self.output)
        self.assertIn('/workers read 12345678', output)
        self.assertNotIn('Full result: /logs', output)

    def assistant_command(self, line):
        self.ui.handle(line)
        self.settle_local()
        self.ui.pump()

    def test_named_assistant_controls_are_local_scoped_and_preserve_task_text(self):
        self.ui.local = AssistantFixture()
        owner = self.session.local_owner()
        self.assistant_command('/assistant create "code helper" reviewer')
        task = 'Return JSON {"answer": 42} and keep `code` unchanged.'
        self.assistant_command('/assistant ask "code helper" ' + task)
        self.assistant_command('/assistant guide "code helper" Use only the supplied facts.')
        self.assistant_command('/assistant pause "code helper"')
        self.assistant_command('/assistant resume "code helper"')
        self.assistant_command('/assistant read "code helper"')
        self.assistant_command('/assistant cancel "code helper"')
        self.assistant_command('/assistants')
        self.assertIn(('assistant_create', owner, 'code helper', 'reviewer'), self.ui.local.calls)
        self.assertIn(('assistant_assign', owner, 'code helper', task, 2, 512), self.ui.local.calls)
        self.assertIn(('assistant_guide', owner, 'code helper', 'Use only the supplied facts.'), self.ui.local.calls)
        for operation in ('pause', 'resume', 'read', 'cancel'):
            self.assertIn(('assistant_' + operation, owner, 'code helper'), self.ui.local.calls)
        self.assertIsNone(self.session.agent.rpc)
        self.assertFalse(self.session.agent.active)
        self.assertEqual(self.audio.calls, [])
        self.assertTrue(any('Pausing after the current step' in line for line in self.output))

    def test_assistant_completion_is_saved_and_rendered_once_across_ui_reopen(self):
        fixture = AssistantFixture()
        self.ui.local = fixture
        owner = self.session.local_owner()
        fixture.assistant_create(owner, 'helper')
        fixture.assistant_assign(owner, 'helper', 'A local task')
        item = fixture.assistants[(owner, 'helper')]
        item['state'] = 'completed'
        item['assignment'].update(state='completed', completed_steps=2, latest_result='Unique local result.',
                                  steps=[{'ordinal': 2, 'state': 'completed', 'job_id': '12345678abcdef12345678abcdef123456'}])
        for _ in range(2):
            self.ui.local_action('poll', {})
            self.settle_local()
            self.ui.pump()
        self.assertEqual(self.output.count('Unique local result.'), 1)
        old_sid = self.session.sid
        reopened = TerminalUI(self.session, self.audio, self.output.append, audio=False)
        reopened.local = fixture
        reopened.restore()
        self.ui = reopened
        self.ui.local_action('poll', {})
        self.settle_local()
        self.ui.pump()
        self.assertEqual(self.output.count('Unique local result.'), 1)
        self.assertEqual(len([event for event in self.session.store.events(old_sid) if event['kind'] == 'local_assistant']), 1)
        self.assertIsNone(self.session.agent.rpc)

    def test_async_assistant_reply_never_appears_in_switched_conversation(self):
        fixture = AssistantFixture()
        self.ui.local = fixture
        sid, owner = self.session.sid, self.session.local_owner()
        fixture.assistant_create(owner, 'private-helper')
        fixture.assistant_assign(owner, 'private-helper', 'Original conversation only')
        self.ui.handle('/assistant read private-helper')
        self.session.new('.')
        self.output.clear()
        self.settle_local()
        self.ui.pump()
        self.assertNotIn('Original conversation only', '\n'.join(self.output))
        self.assertTrue(any(event['kind'] == 'local_assistant_detail' for event in self.session.store.events(sid)))
        self.assertFalse(any(event['kind'].startswith('local_assistant') for event in self.session.store.events(self.session.sid)))
        self.assertIn(('assistant_read', owner, 'private-helper'), fixture.calls)

    def test_queued_assistant_control_retains_original_owner_after_switch(self):
        fixture = AssistantFixture()
        self.ui.local = fixture
        sid, owner = self.session.sid, self.session.local_owner()
        self.ui.local_busy = True
        self.ui.handle('/assistant create queued-helper')
        self.session.new('.')
        self.ui.local_busy = False
        self.ui.pump_local()
        self.settle_local()
        self.assertIn(('assistant_create', owner, 'queued-helper', 'assistant'), fixture.calls)
        self.assertTrue(any(event['kind'] == 'notice' for event in self.session.store.events(sid)))
        self.assertNotIn((self.session.local_owner(), 'queued-helper'), fixture.assistants)

    def test_status_exposes_resident_service_phase_without_starting_it(self):
        self.ui.local_status = {'running': False, 'ready': False, 'service_enabled': True,
                               'supervised': True, 'service_phase': 'backoff', 'restart_count': 2}
        self.ui.handle('/status')
        self.assertTrue(any('Resident service: enabled · backoff · restarts 2' in line for line in self.output))
        self.assertIsNone(self.session.agent.rpc)


if __name__ == '__main__':
    unittest.main(verbosity=2)
