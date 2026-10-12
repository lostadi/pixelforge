#!/data/data/com.termux/files/usr/bin/python
"""Run the authorized persistent-NPU integration with root read-only telemetry.

The actual integration runs as Termux UID10402 in its ordinary app context.
Android runtime environment is inherited privately from --shell-pid. Neither
environment nor process arguments are saved. No Android permission is changed.
The 240-second collector budget includes 30 seconds for SIGINT cleanup; only
the collector's own child may receive a signal. Never signal a process group.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

from npu_telemetry import process_identity, snapshot

ROOT = Path(__file__).resolve().parent
APP_ROOT = ROOT.parent.parent
EVIDENCE_ROOT = ROOT / 'evidence'
TERMUX_UID = 10402
APP_CONTEXT = 'u:r:untrusted_app_27:s0:c146,c257,c512,c768'
MAX_SECONDS = 240
CLEANUP_SECONDS = 30
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
PERSISTENT_NAME = re.compile(r'persistent-\d{8}T\d{6}Z')


def checked_evidence_path(value, existing):
    """Accept only this integration's new immediate evidence directory."""
    candidate = Path(value)
    if not candidate.is_absolute() or not PERSISTENT_NAME.fullmatch(candidate.name):
        raise ValueError('Invalid integration evidence directory')
    if candidate.parent != EVIDENCE_ROOT or candidate.is_symlink():
        raise ValueError('Integration evidence must be a direct nonsymlink child')
    resolved = candidate.resolve(strict=True)
    if resolved.parent != EVIDENCE_ROOT.resolve() or resolved in existing:
        raise ValueError('Integration evidence is outside the root or predates this run')
    info = resolved.stat()
    if not resolved.is_dir() or info.st_uid != TERMUX_UID:
        raise ValueError('Integration evidence owner or type is invalid')
    return resolved


def report_engine_pids(directory):
    report_file = directory / 'report.json'
    try:
        if report_file.is_symlink():
            raise ValueError('Integration report must not be a symlink')
        with report_file.open('rb') as source:
            data = source.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError('Integration report exceeds byte bound')
        report = json.loads(data)
    except FileNotFoundError:
        return [], None
    if not isinstance(report, dict):
        raise ValueError('Integration report is not an object')
    candidates = []
    for key in ('initial_status', 'final_status'):
        status = report.get(key)
        if isinstance(status, dict):
            candidates.append(status.get('engine_pid'))
    recovery = report.get('recovery')
    if isinstance(recovery, dict):
        candidates.extend(recovery.get(key) for key in ('old_engine_pid', 'new_engine_pid'))
    return sorted({value for value in candidates if type(value) is int and value > 0}), report


def private_shell_environment(pid):
    identity = process_identity(pid)
    if identity['uid'] != [TERMUX_UID] * 4 or identity['selinux_context'] != APP_CONTEXT:
        raise ValueError('Shell must have the existing ordinary Termux UID and app context')
    source = Path('/proc') / str(pid)
    with (source / 'environ').open('rb') as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError('Shell environment exceeds byte bound')
    environment = dict(item.decode().split('=', 1) for item in data.split(b'\0') if b'=' in item)
    if process_identity(pid) != identity:
        raise ValueError('Shell identity changed while reading its environment')
    environment.pop('LD_PRELOAD', None)
    return environment


def prepare_owned(path, directory=False):
    if directory:
        path.mkdir(mode=0o700)
    else:
        path.touch(mode=0o600, exist_ok=False)
    os.chown(path, TERMUX_UID, TERMUX_UID)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shell-pid', required=True, type=int)
    args = parser.parse_args()
    if os.getuid() != 0 or args.shell_pid <= 0:
        parser.error('Requires the existing root context and a positive Termux shell PID')
    environment = private_shell_environment(args.shell_pid)
    existing = {path.resolve() for path in EVIDENCE_ROOT.iterdir() if path.is_dir()}
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    evidence = EVIDENCE_ROOT / ('service-observation-' + stamp)
    prepare_owned(evidence, directory=True)
    paths = {name: evidence / name for name in ('stdout.txt', 'stderr.txt', 'telemetry.ndjson', 'report.json')}
    for path in paths.values():
        prepare_owned(path)
    print('OBSERVATION ' + str(evidence), flush=True)
    # The wrapper drops identity before importing or executing application code.
    wrapper = ('import ctypes,os,sys; '
               's=ctypes.CDLL("libselinux.so",use_errno=True); '
               'os.setgroups([3003]); os.setgid(10402); os.setuid(10402); '
               'assert s.setcon(b"' + APP_CONTEXT + '")==0; '
               'os.execv(sys.executable,[sys.executable,"-I",sys.argv[1],"--activate","--recovery"])')
    command = [sys.executable, '-I', '-c', wrapper, str(APP_ROOT / 'tests/integration_npu_service.py')]
    started = time.monotonic()
    process = None
    cancelled = None
    interrupted_at = None
    report = {'schema': 'ostadix.persistent-npu-observation/v1', 'started_utc': stamp,
              'child_uid': TERMUX_UID, 'sample_interval_seconds': .25,
              'total_budget_seconds': MAX_SECONDS, 'cleanup_budget_seconds': CLEANUP_SECONDS,
              'signal_actions': [], 'engine_pids': [], 'integration_evidence': None,
              'errors': [], 'success': False}
    integration_directory = None
    stdout_offset = 0
    stdout_pending = b''
    integration_report = None
    previous_handlers = {}

    def request_cancel(signum, frame):
        nonlocal cancelled
        cancelled = signum

    def signal_owned_child(signum, reason):
        if process is not None and process.poll() is None:
            process.send_signal(signum)
            report['signal_actions'].append({'signal': signal.Signals(signum).name,
                                              'reason': reason, 'pid': process.pid})

    def discover_integration():
        nonlocal integration_directory, stdout_offset, stdout_pending, integration_report
        with paths['stdout.txt'].open('rb') as source:
            source.seek(stdout_offset)
            chunk = source.read(65536)
        stdout_offset += len(chunk)
        stdout_pending += chunk
        lines = stdout_pending.split(b'\n')
        stdout_pending = lines.pop()
        if len(stdout_pending) > 65536:
            raise ValueError('Integration stdout line exceeds byte bound')
        for line in lines:
            if line.startswith(b'EVIDENCE '):
                directory = checked_evidence_path(line[9:].decode('utf-8'), existing)
                if integration_directory is not None and directory != integration_directory:
                    raise ValueError('Integration announced multiple evidence directories')
                integration_directory = directory
        if integration_directory is None:
            candidates = []
            for directory in EVIDENCE_ROOT.iterdir():
                if PERSISTENT_NAME.fullmatch(directory.name) and directory.resolve() not in existing:
                    candidates.append(checked_evidence_path(str(directory), existing))
            if len(candidates) == 1:
                integration_directory = candidates[0]
            elif len(candidates) > 1:
                raise ValueError('Ambiguous new integration evidence directories')
        if integration_directory is not None:
            pids, integration_report = report_engine_pids(integration_directory)
            report['integration_evidence'] = str(integration_directory)
            report['engine_pids'] = sorted(set(report['engine_pids']) | set(pids))

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_cancel)
        with paths['stdout.txt'].open('ab', buffering=0) as stdout, \
                paths['stderr.txt'].open('ab', buffering=0) as stderr, \
                paths['telemetry.ndjson'].open('w', encoding='utf-8') as telemetry:
            def record():
                telemetry.write(json.dumps(snapshot(report['engine_pids']), separators=(',', ':')) + '\n')
                telemetry.flush()
            record()
            process = subprocess.Popen(command, env=environment, cwd=APP_ROOT,
                                       stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                       start_new_session=True)
            report['child_pid'] = process.pid
            while process.poll() is None:
                now = time.monotonic()
                try:
                    discover_integration()
                    if any(paths[name].stat().st_size > MAX_OUTPUT_BYTES for name in ('stdout.txt', 'stderr.txt')):
                        raise ValueError('Integration output exceeds byte bound')
                except (OSError, ValueError, UnicodeError) as error:
                    if not report['errors'] or report['errors'][-1] != str(error):
                        report['errors'].append(str(error))
                    cancelled = cancelled or signal.SIGINT
                record()
                if interrupted_at is None and (cancelled is not None or now - started >= MAX_SECONDS - CLEANUP_SECONDS):
                    signal_owned_child(signal.SIGINT, 'collector_cancelled' if cancelled else 'integration_deadline')
                    interrupted_at = now
                if interrupted_at is not None and (now - interrupted_at >= CLEANUP_SECONDS or now - started >= MAX_SECONDS):
                    signal_owned_child(signal.SIGKILL, 'owned_child_cleanup_timeout')
                    report['restoration_unknown'] = True
                    break
                time.sleep(.25)
            process.wait(timeout=2)
            discover_integration()
            record()
            report['exit_code'] = process.returncode
            report['interrupted'] = interrupted_at is not None
            if isinstance(integration_report, dict):
                report['integration_success'] = integration_report.get('success')
                report['previous_profile_restored'] = integration_report.get('previous_profile_restored', False)
            report['success'] = (process.returncode == 0 and interrupted_at is None
                                 and not report['errors'] and report.get('integration_success') is True)
    except BaseException as error:
        report['errors'].append(type(error).__name__ + ': ' + str(error))
        if process is not None and process.poll() is None:
            signal_owned_child(signal.SIGINT, 'collector_exception')
            remaining = max(0.0, min(CLEANUP_SECONDS, MAX_SECONDS - (time.monotonic() - started)))
            try:
                process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                signal_owned_child(signal.SIGKILL, 'owned_child_cleanup_timeout')
                report['restoration_unknown'] = True
                process.wait(timeout=2)
            report['exit_code'] = process.returncode
    finally:
        report['elapsed_seconds'] = round(time.monotonic() - started, 3)
        paths['report.json'].write_text(json.dumps(report, indent=2) + '\n')
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report['success'] else 1


if __name__ == '__main__':
    sys.exit(main())
