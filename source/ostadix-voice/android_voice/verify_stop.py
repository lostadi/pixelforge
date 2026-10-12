"""Brief microphone-only teardown check. No text, PCM, or playback is recorded."""
from pathlib import Path
import importlib.util
import json
import os
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('duplex_preflight',ROOT/'runtime/asr-probe/verify_duplex_capture.py')
HELPER=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)

CLIENT='''
import json,sys,time
sys.path.insert(0, '/data/data/com.termux/files/home/ostadix-voice')
from android_voice.bridge import NativeVoiceBridge
bridge=NativeVoiceBridge(lambda event: None)
report={'transcripts_saved':False,'pcm_saved':False,'playback_used':False}
try:
    before=time.monotonic()
    bridge.start(timeout=15)
    report['ready_seconds']=round(time.monotonic()-before,3)
    bridge.send({'cmd':'status'})
    time.sleep(.3)
    caps=bridge.capabilities
    report['before_close']={key:caps.get(key) for key in ('mic_active','mic_silenced','frames','aec_enabled')}
finally:
    before=time.monotonic()
    bridge.close()
    report['close_seconds']=round(time.monotonic()-before,3)
    report['native_stop_ack']=bridge._native_stopped.is_set()
    caps=bridge.capabilities
    report['after_close']={key:caps.get(key) for key in ('mic_active','capture_continuous','speaking','capture_state','status_fresh')}
print(json.dumps(report))
'''

def main():
    report={'preflight':HELPER.preflight()}
    if '--run' not in sys.argv or not all(report['preflight'].values()):
        print(json.dumps(report,indent=2));return 0 if '--run' not in sys.argv else 1
    result=subprocess.run([sys.executable,'-c',CLIENT],env=HELPER.normal_termux_environment(),preexec_fn=HELPER.drop_to_termux,capture_output=True,text=True,timeout=25)
    if result.returncode:
        report['client_failed']=True
    else:
        report.update(json.loads(result.stdout))
    time.sleep(.5)
    report['after']=HELPER.preflight()
    report['passed']=bool(report.get('native_stop_ack')) and all(report['after'].values()) and report.get('after_close',{}).get('mic_active') is False
    path=ROOT/'android_voice/stop-verification.json'
    path.write_text(json.dumps(report,indent=2)+'\n');os.chown(path,10402,10402)
    print(json.dumps(report,indent=2))
    return 0 if report['passed'] else 1
if __name__=='__main__':raise SystemExit(main())
