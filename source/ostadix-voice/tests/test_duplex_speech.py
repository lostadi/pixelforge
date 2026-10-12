import queue
import threading
import unittest

from agent import AppError
from android_voice.bridge import NativeVoiceError
from duplex_speech import DuplexSpeech


class FakeFallback:
    def __init__(self):
        self.mode = None
        self.stopping = False
        self.started = []
        self.stop_count = 0
        self.closed = False
        self.events = queue.Queue()

    def start(self, mode, text=None):
        if self.mode:
            raise AppError('busy')
        self.mode = mode
        self.started.append((mode, text))

    def stop(self):
        self.mode = None
        self.stop_count += 1

    def close(self):
        self.closed = True
        self.stop()


class FakeBridge:
    def __init__(self, callback, start_gate=None, close_gate=None, failure=None):
        self.callback = callback
        self.start_gate = start_gate
        self.close_gate = close_gate
        self.failure = failure
        self.started = threading.Event()
        self.ready = threading.Event()
        self.close_entered = threading.Event()
        self.closed = threading.Event()
        self.spoken = []
        self.interruptions = 0
        self.capabilities = {}

    def start(self):
        self.started.set()
        if self.start_gate is not None:
            self.start_gate.wait(2)
        if self.failure:
            raise self.failure
        self.capabilities.update(mic_active=True, capture_continuous=True)
        self.callback({'type': 'ready', 'mic_active': True})
        self.ready.set()
        return {'on_device_available': True}

    def speak(self, text, identifier):
        self.spoken.append((text, identifier))

    def stop_speaking(self):
        self.interruptions += 1

    def close(self):
        self.close_entered.set()
        if self.close_gate is not None:
            self.close_gate.wait(2)
        self.capabilities.update(mic_active=False, capture_continuous=False, status_fresh=True, capture_state='stopped')
        self.closed.set()


class DuplexSpeechTests(unittest.TestCase):
    def create(self, **settings):
        fallback = FakeFallback()
        created = []
        def factory(callback):
            bridge = FakeBridge(callback, **settings)
            created.append(bridge)
            return bridge
        audio = DuplexSpeech(fallback, factory)
        self.addCleanup(audio.close)
        return audio, fallback, created

    def ready(self, audio, created):
        audio.start('listening')
        self.assertTrue(created[-1].ready.wait(1))
        return created[-1]

    def test_reviewed_dictation_stays_one_shot(self):
        audio, fallback, created = self.create()
        audio.start_once()
        self.assertEqual(fallback.started, [('listening', None)])
        self.assertEqual(audio.mode, 'listening')
        self.assertFalse(audio.listening)
        self.assertEqual(created, [])
        fallback.events.put(('heard', 'review before sending'))
        self.assertEqual(audio.events.get_nowait(), ('heard', 'review before sending'))

    def test_text_mode_playback_does_not_start_microphone(self):
        audio, fallback, created = self.create()
        audio.start('speaking', 'Hello')
        self.assertEqual(audio.mode, 'speaking')
        self.assertEqual(fallback.started, [('speaking', 'Hello')])
        self.assertEqual(created, [])

    def test_continuous_and_reviewed_capture_cannot_overlap(self):
        audio, _, created = self.create()
        self.ready(audio, created)
        with self.assertRaises(AppError):
            audio.start_once()

    def test_barge_in_stops_playback_and_keeps_microphone(self):
        audio, _, created = self.create()
        bridge = self.ready(audio, created)
        audio.start('speaking', 'An answer')
        identifier = audio.playback_id
        self.assertEqual(audio.mode, 'listening and speaking')
        bridge.callback({'type': 'speech_start', 'during_playback': True})
        self.assertEqual(bridge.interruptions, 1)
        self.assertTrue(audio.listening)
        self.assertTrue(audio.user_speaking)
        self.assertEqual(audio.mode, 'listening')
        self.assertFalse(bridge.closed.is_set())
        bridge.callback({'type': 'tts_start', 'id': identifier})
        bridge.callback({'type': 'tts_done', 'id': identifier})
        self.assertFalse(audio.speaking)
        bridge.callback({'type': 'final', 'text': 'My next request'})
        self.assertFalse(audio.user_speaking)
        self.assertIn(('heard', 'My next request'), list(audio.events.queue))

    def test_partial_barge_in_without_begin_callback(self):
        audio, _, created = self.create()
        bridge = self.ready(audio, created)
        audio.start('speaking', 'An answer')
        bridge.callback({'type': 'partial', 'text': 'Wait'})
        self.assertTrue(audio.user_speaking)
        self.assertFalse(audio.speaking)
        self.assertEqual(bridge.interruptions, 1)
        self.assertTrue(audio.listening)

    def test_late_old_playback_events_do_not_end_new_answer(self):
        audio, _, created = self.create()
        bridge = self.ready(audio, created)
        audio.start('speaking', 'First')
        previous = audio.playback_id
        audio.start('speaking', 'Second')
        latest = audio.playback_id
        bridge.callback({'type': 'tts_done', 'id': previous})
        self.assertTrue(audio.speaking)
        self.assertEqual(audio.playback_id, latest)
        bridge.callback({'type': 'tts_done', 'id': latest})
        self.assertFalse(audio.speaking)
        self.assertTrue(audio.listening)

    def test_playback_during_start_waits_for_native_ready(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        audio, fallback, created = self.create(start_gate=gate)
        audio.start('listening')
        bridge = created[0]
        self.assertTrue(bridge.started.wait(1))
        audio.start('speaking', 'Queued answer')
        self.assertEqual(bridge.spoken, [])
        self.assertEqual(fallback.started, [])
        gate.set()
        self.assertTrue(bridge.ready.wait(1))
        self.assertEqual(bridge.spoken[0][0], 'Queued answer')

    def test_close_waits_for_native_teardown(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        audio, fallback, created = self.create(close_gate=gate)
        bridge = self.ready(audio, created)
        done = threading.Event()
        closer = threading.Thread(target=lambda: (audio.close(), done.set()))
        closer.start()
        self.assertTrue(bridge.close_entered.wait(1))
        self.assertFalse(done.is_set())
        self.assertFalse(fallback.closed)
        self.assertFalse(audio.capabilities['status_fresh'])
        self.assertNotIn('mic_active', audio.capabilities)
        self.assertEqual(audio.capabilities['capture_state'], 'stopping')
        gate.set()
        self.assertTrue(done.wait(1))
        closer.join(1)
        self.assertTrue(fallback.closed)
        self.assertTrue(bridge.closed.is_set())
        self.assertFalse(audio.capabilities['mic_active'])
        self.assertTrue(audio.capabilities['status_fresh'])
        self.assertEqual(audio.capabilities['capture_state'], 'stopped')

    def test_close_waits_for_inflight_launcher_and_ignores_its_events(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        audio, _, created = self.create(start_gate=gate)
        audio.start('listening')
        bridge = created[0]
        self.assertTrue(bridge.started.wait(1))
        done = threading.Event()
        closer = threading.Thread(target=lambda: (audio.close(), done.set()))
        closer.start()
        self.assertTrue(bridge.close_entered.wait(1))
        self.assertFalse(done.is_set())
        bridge.callback({'type': 'final', 'text': 'stale private words'})
        gate.set()
        self.assertTrue(done.wait(1))
        closer.join(1)
        self.assertFalse(audio.listening)
        self.assertTrue(audio.events.empty())

    def test_repeated_stop_does_not_clear_stopping_early(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        audio, _, created = self.create(close_gate=gate)
        bridge = self.ready(audio, created)
        audio.stop()
        self.assertTrue(bridge.close_entered.wait(1))
        audio.stop()
        self.assertTrue(audio.stopping)
        with self.assertRaises(AppError):
            audio.start('listening')
        gate.set()
        audio.close()
        self.assertFalse(audio.stopping)

    def test_start_failure_closes_bridge_and_reports_once(self):
        audio, _, created = self.create(failure=NativeVoiceError('recognizer unavailable'))
        audio.start('listening')
        self.assertEqual(audio.events.get(timeout=1), ('error', 'recognizer unavailable'))
        audio.close()
        self.assertTrue(created[0].closed.is_set())
        self.assertFalse(audio.listening)
        self.assertTrue(audio.events.empty())

    def test_native_failure_does_not_fall_back_to_half_duplex(self):
        audio, fallback, created = self.create()
        bridge = self.ready(audio, created)
        bridge.callback({'type': 'error', 'scope': 'capture', 'fatal': True, 'message': 'Microphone blocked'})
        audio.close()
        self.assertEqual(fallback.started, [])
        self.assertTrue(bridge.closed.is_set())
        self.assertFalse(audio.listening)


if __name__ == '__main__':
    unittest.main()
