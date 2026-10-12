"""Bounded NPU diagnostic; runs its child as the actual Termux app identity.

Root is used only by the collector to read TPU telemetry and switch the child
to Termux's existing UID/context. This does not change any Android permission.
"""
import argparse
import ctypes
import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from npu_telemetry import snapshot

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shell-pid', type=int, required=True)
    parser.add_argument('--dispatch-dir', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--prompt', default='What is 2 plus 3? Answer with only the number.')
    args = parser.parse_args()
    if os.getuid() != 0:
        parser.error('The telemetry collector requires the existing root context.')
    if not args.model.is_file() or args.model.suffix != '.litertlm':
        parser.error('Supply the completed, verified .litertlm model file.')
    source = Path('/proc') / str(args.shell_pid)
    if source.stat().st_uid != 10402:
        parser.error('Environment source must be a live Termux process.')
    environment = dict(item.decode().split('=', 1) for item in
                       (source / 'environ').read_bytes().split(b'\0') if b'=' in item)
    environment.pop('LD_PRELOAD', None)
    environment['LD_LIBRARY_PATH'] = str(ROOT / 'c_api-0.1.0/lib/android_arm64') + ':/vendor/lib64'
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    evidence = ROOT / 'evidence' / ('probe-' + stamp)
    evidence.mkdir(mode=0o700)
    os.chown(evidence, 10402, 10402)
    print('Evidence directory: ' + str(evidence), flush=True)
    # Keep Android runtime variables from the real shell private. Never save
    # its environment or command history to diagnostic artifacts.
    code = ('import ctypes,os,sys; '
            's=ctypes.CDLL("libselinux.so",use_errno=True); '
            'os.setgroups([3003]); os.setgid(10402); os.setuid(10402); '
            'assert s.setcon(b"u:r:untrusted_app_27:s0:c146,c257,c512,c768")==0; '
            'os.execv(sys.argv[1],sys.argv[1:])')
    command = [sys.executable, '-c', code, str(ROOT / 'litert_npu_probe'),
               str(args.model.resolve()), str(args.dispatch_dir.resolve()), args.prompt, '20']
    start = time.monotonic()
    expired = False
    with (evidence / 'stdout.txt').open('wb') as stdout, \
            (evidence / 'stderr.txt').open('wb') as stderr, \
            (evidence / 'telemetry.ndjson').open('w') as telemetry:
        def record(pids=()):
            telemetry.write(json.dumps(snapshot(pids)) + '\n')
            telemetry.flush()
        record()
        process = subprocess.Popen(command, env=environment, stdout=stdout,
                                   stderr=stderr, stdin=subprocess.DEVNULL,
                                   start_new_session=True)
        try:
            while process.poll() is None:
                record([process.pid])
                if time.monotonic() - start > 180:
                    expired = True
                    os.killpg(process.pid, signal.SIGKILL)
                    break
                time.sleep(.25)
            process.wait(timeout=5)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
            record()
    report = {'backend_requested': 'npu', 'pid': process.pid,
              'child_uid': 10402, 'exit_code': process.returncode,
              'timeout': expired, 'elapsed_seconds': time.monotonic() - start,
              'model_path': str(args.model.resolve()), 'prompt': args.prompt,
              'evidence': str(evidence),
              'verification': 'Pending review of output, dispatcher and request-correlated TPU telemetry.'}
    (evidence / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    for path in evidence.iterdir():
        path.chmod(0o600)
        os.chown(path, 10402, 10402)
    print(json.dumps(report, indent=2))
    print('--- model stdout ---')
    print((evidence / 'stdout.txt').read_text(errors='replace')[-4000:])
    print('--- runtime stderr tail ---')
    print((evidence / 'stderr.txt').read_text(errors='replace')[-5000:])


if __name__ == '__main__':
    main()
