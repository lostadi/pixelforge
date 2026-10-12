"""Continuous UI conversation using a fake recorder, real inbox, and offline RPC."""
import contextlib
import io
import queue
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import launch
from terminal import TerminalPrompt, TerminalSession, TerminalUI
from test_app import FakeRPC, eventually


class DuplexRPC(FakeRPC):
    def call(self, method, params, **kwargs):
        if method == 'turn/steer':
            self.calls.append((method, params))
            return {'turnId': params['expectedTurnId']}
        return super().call(method, params, **kwargs)


class Recorder:
    duplex = True

    def __init__(self):
        self.events = queue.Queue()
        self.listening = False
        self.speaking = False
        self.user_speaking = False
        self.stopping = False
        self.capabilities = {'mic_active': True, 'aec_enabled': True, 'mic_silenced': False}
        self.calls = []
        self.once = False

    @property
    def mode(self):
        if self.listening and self.speaking:
            return 'listening and speaking'
        if self.listening:
            return 'listening'
        return 'speaking' if self.speaking else None

    def start(self, mode, text=None):
        self.calls.append((mode, text))
        if mode == 'listening':
            self.listening = True
        elif mode == 'speaking':
            self.speaking = True

    def start_once(self):
        self.calls.append(('once', None))
        self.once = self.listening = True

    def interrupt_speech(self):
        self.calls.append(('interrupt_speech', None))
        self.speaking = False

    def stop(self):
        self.calls.append(('stop', None))
        self.listening = self.speaking = self.user_speaking = self.once = False

    def close(self):
        self.stop()

    def heard(self, text):
        if self.once:
            self.once = self.listening = False
        self.user_speaking = False
        self.events.put(('heard', text))


class ContinuousTerminalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / 'workspace'; self.root.mkdir()
        command = patch('agent.codex_command', return_value=['offline-protocol-fixture'])
        command.start(); self.addCleanup(command.stop)
        self.session = TerminalSession(self.root, self.base / 'state', DuplexRPC)
        self.speech = Recorder()
        self.output = []
        self.ui = TerminalUI(self.session, self.speech, self.output.append)
        self.ui.local = None
        self.ui.companion_next_poll = float('inf')
        self.display = io.StringIO()
        self.ui.prompt = self.prompt = TerminalPrompt(self.display)

    def tearDown(self):
        self.speech.close()
        self.session.close()
        self.temp.cleanup()

    def active(self):
        self.session.agent.submit(self.session.sid, 'Original question', 'duplex-start-12345')
        eventually(lambda: self.session.store.session(self.session.sid)['turn_id'])
        return self.session.agent.rpc

    def pump_until(self, check):
        def tick():
            self.ui.pump()
            return check()
        eventually(tick, timeout=8)

    @staticmethod
    def steers(rpc):
        return [params for method, params in rpc.calls if method == 'turn/steer']

    def test_capture_stays_open_while_agent_runs_tts_plays_and_user_types(self):
        self.ui.set_voice(True)
        self.active()
        self.ui.speak('Answer playing while the microphone stays open.')
        self.prompt.feed(b'a typed follow-up')
        self.ui.pump()
        self.assertTrue(self.speech.listening)
        self.assertTrue(self.speech.speaking)
        self.assertEqual(self.speech.mode, 'listening and speaking')
        self.assertNotIn(('stop', None), self.speech.calls)
        self.assertEqual(self.prompt.text, 'a typed follow-up')

    def test_live_partial_and_answer_preview_use_independent_rows(self):
        self.ui.set_voice(True)
        self.active()
        self.session.store.event(self.session.sid, 'assistant_delta',
                                 {'item_id': 'answer-1', 'text': 'The answer is arriving'})
        self.speech.events.put(('partial', 'Wait, another detail'))
        self.ui.pump()
        self.assertEqual(self.prompt.preview, 'Ostadix · The answer is arriving')
        self.assertEqual(self.prompt.transcript, 'You · Wait, another detail')
        self.prompt.visible = True
        self.prompt.render()
        rendered = self.display.getvalue()
        self.assertIn('The answer is arriving', rendered)
        self.assertIn('Wait, another detail', rendered)
        self.assertEqual(self.prompt.rendered_rows, 2)

    def test_final_speech_during_task_steers_without_draft_or_mic_restart(self):
        self.ui.set_voice(True)
        rpc = self.active()
        self.speech.heard('Use the latest notes instead')
        self.pump_until(lambda: bool(self.steers(rpc)))
        self.assertEqual(self.steers(rpc)[0]['input'], [{'type': 'text', 'text': 'Use the latest notes instead'}])
        self.assertEqual(self.session.draft(), '')
        self.assertTrue(self.speech.listening)
        self.assertEqual(self.speech.calls.count(('listening', None)), 1)
        self.assertFalse(any('Wait for' in text or 'press Enter' in text for text in self.output))

    def test_typing_during_reply_interrupts_only_speech_and_steers_task(self):
        self.ui.set_voice(True)
        rpc = self.active()
        self.ui.speak('An answer to interrupt')
        self.ui.handle('Also include the battery reading')
        self.assertFalse(self.speech.speaking)
        self.assertTrue(self.speech.listening)
        self.pump_until(lambda: bool(self.steers(rpc)))
        self.assertEqual(self.steers(rpc)[0]['input'][0]['text'], 'Also include the battery reading')
        self.assertEqual(self.session.draft(), '')

    def test_mute_stops_playback_and_keeps_continuous_capture_enabled(self):
        self.ui.set_voice(True)
        self.ui.speak('Spoken answer')
        self.ui.handle('/mute')
        self.ui.pump()
        self.assertFalse(self.ui.audio)
        self.assertFalse(self.speech.speaking)
        self.assertTrue(self.ui.handsfree)
        self.assertTrue(self.speech.listening)
        self.assertEqual(self.session.store.setting('terminal_auto_audio'), 'off')
        self.assertNotIn(('stop', None), self.speech.calls)

    def test_stop_discards_already_queued_partial_and_final_capture(self):
        self.ui.set_voice(True)
        self.prompt.transcript = 'You · unfinished words'
        self.speech.events.put(('partial', 'late partial already queued'))
        self.speech.heard('late final already queued')
        self.ui.handle('/stop')
        self.ui.pump()
        self.assertFalse(self.ui.handsfree)
        self.assertFalse(self.speech.listening)
        self.assertEqual(self.prompt.transcript, '')
        self.assertEqual(self.session.draft(), '')
        self.assertFalse(self.ui.inbox.pending)
        self.assertFalse(self.session.agent.active)

    def test_manual_talk_uses_reviewed_one_shot_and_preserves_draft(self):
        self.ui.handle('/talk')
        self.assertFalse(self.ui.handsfree)
        self.assertIn(('once', None), self.speech.calls)
        self.assertNotIn(('listening', None), self.speech.calls)
        self.speech.heard('Review these words before sending')
        self.ui.pump()
        self.assertEqual(self.session.draft(), 'Review these words before sending')
        self.assertFalse(self.session.agent.active)
        self.assertFalse(self.speech.listening)

    def test_manual_talk_queued_during_task_uses_one_shot_after_reply(self):
        self.active()
        self.ui.handle('/talk')
        self.assertEqual(self.ui.pending_talk_sid, self.session.sid)
        self.assertNotIn(('once', None), self.speech.calls)
        self.ui.audio = False
        self.session.agent.finish('idle', 'Finished silently')
        self.ui.pump()
        self.assertIn(('once', None), self.speech.calls)
        self.assertFalse(self.ui.handsfree)

    def test_recognized_slash_commands_are_user_data_and_cannot_change_controls(self):
        self.ui.set_voice(True)
        rpc = self.active()
        self.speech.heard('/quit /approvals off /cancel')
        self.pump_until(lambda: bool(self.steers(rpc)))
        self.assertEqual(self.steers(rpc)[0]['input'][0]['text'], '/quit /approvals off /cancel')
        self.assertFalse(self.ui.quit)
        self.assertTrue(self.session.agent.active)
        self.assertEqual(self.session.agent.action_policy(), 'auto')
        self.assertTrue(self.speech.listening)

    def test_cancel_pauses_queued_speech_before_it_can_restart_work(self):
        self.ui.set_voice(True)
        rpc = self.active()
        self.ui.inbox.add('Queued words before cancellation')
        self.ui.handle('/cancel')
        self.pump_until(lambda: not self.session.agent.active)
        self.ui.pump()
        self.assertEqual(self.steers(rpc), [])
        self.assertIn('Queued words before cancellation', self.ui.inbox.review_text())
        self.assertFalse(self.session.agent.active)

    def test_new_answer_is_spoken_while_older_cancelled_input_stays_saved_for_review(self):
        self.ui.set_voice(True)
        self.active()
        self.ui.inbox.add('Older cancelled input')
        self.ui.handle('/cancel')
        self.pump_until(lambda: not self.session.agent.active)
        self.speech.heard('A new question after cancellation')
        self.pump_until(lambda: self.session.agent.active and
                        self.session.store.session(self.session.sid)['turn_id'])
        self.assertIn('Older cancelled input', self.ui.inbox.review_text())
        self.session.agent.finish('idle', 'Here is the answer to your new question.')
        self.ui.pump()
        self.assertIn(('speaking', 'Here is the answer to your new question.'), self.speech.calls)
        self.assertTrue(self.speech.listening)

    def test_task_failure_keeps_mic_open_without_replaying_failed_task(self):
        self.ui.set_voice(True)
        rpc = self.active()
        self.session.agent.finish('failed', 'Connection lost; the prior task may be incomplete.')
        self.ui.pump()
        self.assertTrue(self.ui.handsfree)
        self.assertTrue(self.speech.listening)
        self.assertFalse(self.session.agent.active)
        self.assertEqual(sum(method == 'turn/start' for method, _ in rpc.calls), 1)
        self.assertEqual(self.steers(rpc), [])


class DefaultVoiceLaunchTests(unittest.TestCase):
    def test_c_defaults_to_voice_and_explicit_text_or_no_audio_never_opens_mic(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for arguments, voice, no_audio in (([], True, False), (['--voice'], True, False),
                    (['--text'], False, False), (['--no-audio'], False, True)):
                with self.subTest(arguments=arguments), contextlib.ExitStack() as stack:
                    stack.enter_context(patch.object(launch.os, 'geteuid', return_value=10402))
                    stack.enter_context(patch.object(launch.sys.stdin, 'isatty', return_value=True))
                    stack.enter_context(patch.object(launch, 'saved_workspace', return_value=str(root)))
                    stack.enter_context(patch.object(launch, 'prepare_ostadix'))
                    stack.enter_context(patch.object(launch, 'running', return_value=False))
                    execute = stack.enter_context(patch.object(launch.os, 'execv'))
                    launch.main(['--no-local', '--state-dir', str(root / 'state'), *arguments])
                    argv = execute.call_args.args[1]
                    self.assertEqual('--voice' in argv, voice)
                    self.assertEqual('--no-audio' in argv, no_audio)
                    self.assertEqual(argv[:2], [sys.executable, str(launch.APP / 'terminal.py')])
