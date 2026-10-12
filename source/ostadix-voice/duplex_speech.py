"""Terminal audio adapter for a continuously capturing Android voice service."""
import queue
import threading
import uuid

from android_voice.bridge import NativeVoiceBridge, NativeVoiceError
from agent import AppError


class DuplexSpeech:
    duplex = True

    def __init__(self, fallback, bridge_factory=NativeVoiceBridge):
        self.events = queue.Queue()
        self.fallback = fallback
        self.fallback.events = self.events
        self.bridge_factory = bridge_factory
        self.bridge = None
        self.lock = threading.RLock()
        self.generation = 0
        self.closed = False
        self.starting = False
        self.listening = False
        self.speaking = False
        self.user_speaking = False
        self._stopping = False
        self.playback_id = None
        self.capabilities = {}
        self._pending_speech = None
        self._connect_thread = None
        self._stop_thread = None

    @property
    def mode(self):
        with self.lock:
            if self.starting:
                return 'starting microphone'
            if self.listening and self.speaking:
                return 'listening and speaking'
            if self.listening:
                return 'listening'
            return self.fallback.mode

    @property
    def stopping(self):
        with self.lock:
            return self._stopping or self.fallback.stopping

    def _clear_native_state(self):
        self.starting = self.listening = self.speaking = self.user_speaking = False
        self.playback_id = None
        self._pending_speech = None

    def _event(self, generation, event):
        with self.lock:
            if generation != self.generation or self.closed:
                return
            kind = event.get('type')
            if kind == 'capabilities':
                self.capabilities.update(event)
                self.capabilities['status_fresh'] = True
            elif kind == 'ready':
                self.starting = False
                self.listening = event.get('mic_active') is True
                self.capabilities.update(event)
                self.capabilities['status_fresh'] = True
                if not self.listening:
                    self.events.put(('error', 'The native microphone did not start.'))
                    self.stop()
                elif self._pending_speech is not None:
                    text, identifier = self._pending_speech
                    self._pending_speech = None
                    self._speak_native(text, identifier)
            elif kind == 'partial':
                text = str(event.get('text', ''))[:8000]
                if text:
                    self.user_speaking = True
                    if self.speaking:
                        self.interrupt_speech()
                    self.events.put(('partial', text))
            elif kind == 'final':
                self.user_speaking = False
                text = str(event.get('text', '')).strip()
                if text:
                    self.events.put(('heard', text[:8000]))
            elif kind == 'speech_start':
                self.user_speaking = True
                if self.speaking:
                    self.interrupt_speech()
                self.events.put(('speech_start', ''))
            elif kind == 'speech_end':
                self.user_speaking = False
            elif kind == 'tts_start' and event.get('id') == self.playback_id:
                self.speaking = True
            elif kind == 'tts_done' and event.get('id') == self.playback_id:
                self.speaking = False
                self.playback_id = None
            elif kind == 'error':
                if event.get('scope') == 'recognition':
                    self.user_speaking = False
                if not event.get('recovering'):
                    if event.get('scope') == 'tts':
                        self.speaking = False
                        self.playback_id = None
                        self._pending_speech = None
                    self.events.put(('error', str(event.get('message', 'Native voice failed.'))))
                    if event.get('fatal'):
                        self.stop()
            elif kind == 'stopped':
                self.events.put(('error', str(event.get('message', 'Native voice disconnected.'))))
                self.stop()

    def _speak_native(self, text, identifier):
        try:
            self.bridge.speak(text, identifier)
        except (NativeVoiceError, OSError) as error:
            self.speaking = False
            self.playback_id = None
            self.events.put(('error', str(error)))

    def start_once(self):
        """Reviewed one-shot dictation, without enabling continuous capture."""
        with self.lock:
            if self.closed or self.stopping:
                raise AppError('Audio is stopping; try again shortly.')
            if self.listening or self.starting or self.bridge is not None:
                raise AppError('Continuous voice is already listening. Turn /voice off before reviewed dictation.')
            return self.fallback.start('listening')

    def start(self, mode, text=None):
        with self.lock:
            if self.closed or self.stopping:
                raise AppError('Audio is stopping; try again shortly.')
            if mode == 'speaking':
                if self.bridge is None or not (self.listening or self.starting):
                    # /hear or /speaker in text mode must not open a microphone.
                    return self.fallback.start(mode, text)
                self.playback_id = uuid.uuid4().hex
                self.speaking = True
                if self.starting:
                    self._pending_speech = (text or '', self.playback_id)
                else:
                    self._speak_native(text or '', self.playback_id)
                return
            if mode != 'listening':
                raise AppError('Unknown audio mode')
            if self.listening or self.starting:
                return
            if self.fallback.mode:
                raise AppError('Wait for the current audio to finish before opening voice mode.')
            self.generation += 1
            generation = self.generation
            self.starting = True
            self.capabilities = {'status_fresh': False, 'capture_state': 'starting'}
            try:
                self.bridge = bridge = self.bridge_factory(lambda event: self._event(generation, event))
            except Exception:
                self.starting = False
                raise

            def connect():
                try:
                    result = bridge.start()
                    with self.lock:
                        if generation == self.generation and not self.closed:
                            self.capabilities.update(result)
                except (NativeVoiceError, OSError, RuntimeError) as error:
                    with self.lock:
                        if generation == self.generation and not self.closed:
                            self.events.put(('error', str(error)))
                            self.stop()
                finally:
                    with self.lock:
                        stale = generation != self.generation or self.closed
                    if stale:
                        bridge.close()

            self._connect_thread = threading.Thread(target=connect, name='voice-connect', daemon=True)
            self._connect_thread.start()

    def interrupt_speech(self):
        """Barge-in cancels the answer audio without stopping capture."""
        with self.lock:
            self.speaking = False
            self.playback_id = None
            self._pending_speech = None
            if self.bridge is not None and (self.listening or self.starting):
                if self.listening:
                    try:
                        self.bridge.stop_speaking()
                    except (NativeVoiceError, OSError) as error:
                        self.events.put(('error', str(error)))
            elif self.fallback.mode == 'speaking':
                self.fallback.stop()

    def stop(self):
        with self.lock:
            self.generation += 1
            bridge, self.bridge = self.bridge, None
            connector, self._connect_thread = self._connect_thread, None
            self._clear_native_state()
            self.fallback.stop()
            if bridge is None and connector is None:
                return  # A previous teardown may still own _stopping.
            self._stopping = True
            for key in ('mic_active', 'capture_continuous', 'speaking'):
                self.capabilities.pop(key, None)
            self.capabilities.update(status_fresh=False, capture_state='stopping')

            def disconnect():
                try:
                    if bridge is not None:
                        bridge.close()
                    # A pending Activity launch must finish before a new c can
                    # acquire the session lock and start its own native service.
                    if connector is not None and connector is not threading.current_thread():
                        connector.join(timeout=36)
                finally:
                    with self.lock:
                        if self._stop_thread is threading.current_thread():
                            self.capabilities.update(getattr(bridge, 'capabilities', {'status_fresh': False, 'capture_state': 'unknown'}))
                            self._stopping = False

            self._stop_thread = threading.Thread(target=disconnect, name='voice-close', daemon=True)
            self._stop_thread.start()

    def close(self):
        with self.lock:
            self.closed = True
            self.stop()
            worker = self._stop_thread
        # Keep the terminal session lock until native teardown and any Activity
        # launcher have completed. Ordinary closure is milliseconds; bounds cover
        # the launch command's 15-second timeout plus transport cleanup.
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=41)
        self.fallback.close()
