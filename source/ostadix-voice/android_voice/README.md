# Native Android voice transport

Package: `org.ostadix.voicebridge`; entry activity: `.BridgeActivity`.
The Termux UI owns one live socket and a fresh 256-bit session token. The Android
helper owns the microphone for that conversation and releases it when the socket
closes, heartbeat expires, or the notification's Stop action is used. Installation,
import, and `probe()` never start recording. `close()` waits up to three seconds for a native acknowledgement sent after microphone and TTS release, then closes the transport. No boot receiver or unattended restart
is installed. The Activity returns to Termux after starting the foreground service.

`AudioRecord` captures PCM16 mono at 16 kHz using `VOICE_COMMUNICATION`. Capture
continues while same-app Android TTS plays; AEC and noise suppression are requested
and their actual enabled state is reported. The capture stream feeds Android's
on-device speech recognizer through an audio-source pipe, with partial and segmented
final transcripts. Native capture does not stop for a recognition result or speech
playback. A bounded two-second PCM queue absorbs recognizer handoffs. Queue loss is
reported as `dropped_frames`; it is not represented as uninterrupted transcription.
No PCM is saved or transmitted outside the Android helper. Android speech models
and their language support still determine recognition accuracy and segmentation.

Playback explicitly selects Google's installed TTS engine and an offline voice for
the selected locale. Recognition requires an installed on-device recognizer; there
is no automatic online recognizer fallback. ASR uses Android's on-device AIAI
provider on this phone; ASR execution on the NPU has not been established.

## Build and install

The existing Android SDK 37.2 plus Termux javac, d8, aapt2, and apksigner build the
app without downloading dependencies:

```
python android_voice/build.py --install
```

`--install` uses root only to install this package and grant its microphone and
notification permissions. It does not start the microphone. Later launches run
as the installed ordinary Android app UID. Keep the private `local-signing.p12`
file for updates; it is not an externally distributed release signing key.

## Python API

```
from android_voice.bridge import NativeVoiceBridge
bridge = NativeVoiceBridge(on_event, language='en-US')
bridge.probe()  # separate instance; no microphone or playback

bridge = NativeVoiceBridge(on_event)
bridge.start()  # call from worker thread; waits up to 20 seconds for ASR ready
bridge.speak('Hello', utterance_id='answer-1')
bridge.stop_speaking()  # microphone stays on
bridge.send({'cmd': 'status'})
bridge.close()  # idempotent; stops capture and playback
```

Callbacks contain `type`. Transcript events `partial` and `final` include `text`,
`during_playback`, a connection-scoped `seq`, and Android monotonic `time_ms`.
`speech_start` arrives as soon as the recognizer detects speech; `tts_start` and
`tts_done` include the requested `id`. Recoverable recognition errors include
`scope=recognition`, `code`, and `recovering=true`; capture failure is fatal.
`stopped` means the transport closed. UI code must handle that as microphone-off.

`capabilities` reports `on_device_available`, `recognizer`, `mic_active`,
`mic_silenced`, `aec_available`, `aec_enabled`, `noise_suppression_enabled`,
`segmented_confirmed`, `frames` (cumulative samples at 16 kHz), `dropped_frames`,
`tts_ready`, and `speaking`. `source_acceptance=recognizer_ready` alone is not proof
that a provider honors external PCM. The isolated synthetic probe in
`runtime/asr-probe/verification.json` verifies this phone's provider independently.

## Checks and limits

- Seven fake-peer transport tests exercise authentication, no-mic probing,
  partial-event delivery, playback-only cancellation, command bounds, launch
  failure, and idempotent closure: `python -m unittest android_voice.test_bridge`.
- `probe.json` records the real capability probe from ordinary Termux UID/SELinux:
  on-device ASR and AEC available, microphone inactive.
- The token is passed in an explicit Activity intent using the Termux `am` wrapper.
  It is never logged by bridge.py. Root or a same-UID debugger could inspect launch
  arguments; the token is not intended to defend against the user's root account.
- AEC availability or enabled state is not proof of intelligible overlapping
  speech. Physical microphone/speaker tests and actual conversation are separate
  from the synthetic ASR and transport checks.

Native stop acknowledgement was then verified from ordinary Termux UID and its
real SELinux context: recognition ready in 0.972 seconds, acknowledged close in
0.128 seconds, followed by no active recording/service and restored normal audio
mode. See `stop-verification.json`; no transcript, PCM, or speaker playback was
stored or used in that teardown test.
