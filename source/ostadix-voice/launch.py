#!/usr/bin/env python3
"""Start Ostadix Voice here, automatically stopping the previous interface."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import time

from server import AppError, DEFAULT_STATE

APP = Path(__file__).resolve().parent


def running(state):
    lock_path = state / 'server.lock'
    if not lock_path.exists():
        return False
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def _session_processes():
    """Find our UI processes, including sessions started before --stop existed."""
    scripts = {APP / 'terminal.py', APP / 'server.py'}
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            if process.stat().st_uid != os.geteuid():
                continue
            argv = (process / 'cmdline').read_bytes().split(b'\0')
            if len(argv) < 2:
                continue
            script = Path(os.fsdecode(argv[1]))
            if not script.is_absolute():
                script = (process / 'cwd').resolve() / script
            if script.resolve() in scripts:
                yield process
        except (OSError, ValueError):
            continue  # A process may exit while /proc is being inspected.


def _owns_lock(process, identity):
    """Require kernel lock ownership, not merely an open file or a saved PID."""
    try:
        for fd in (process / 'fd').iterdir():
            try:
                info = fd.stat()
                if (info.st_dev, info.st_ino) != identity:
                    continue
                for line in (process / 'fdinfo' / fd.name).read_text().splitlines():
                    fields = line.split()
                    if (fields[:1] == ['lock:'] and
                            fields[2:6] == ['FLOCK', 'ADVISORY', 'WRITE', process.name]):
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def stop(state, timeout=50):
    """Gracefully close only the UI holding this store, preserving its history."""
    try:
        lock = (state / 'server.lock').open('r')
    except FileNotFoundError:
        return False
    with lock:
        def available():
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                return False

        if available():
            return False
        info = os.fstat(lock.fileno())
        identity = (info.st_dev, info.st_ino)
        owner = next((process for process in _session_processes()
                      if _owns_lock(process, identity)), None)
        if owner is None:
            if available():
                return False
            raise AppError('The session lock is held, but its Ostadix Voice process could not be identified. '
                           'Use /quit in its terminal (Ctrl-C in browser mode).')
        # Recheck the kernel-owned lock immediately before sending the signal.
        # Never unlink server.lock: doing so would admit a second live interface.
        if _owns_lock(owner, identity):
            try:
                os.kill(int(owner.name), signal.SIGTERM)
                # A suspended terminal job cannot run its SIGTERM handler.
                # Resume it only after requesting shutdown, so cleanup can run.
                if _owns_lock(owner, identity):
                    os.kill(int(owner.name), signal.SIGCONT)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + timeout
        while True:
            if available():
                return True
            if time.monotonic() >= deadline:
                raise AppError('The session is still shutting down. Wait, then retry c --stop. '
                               'Its session lock was kept in place.')
            time.sleep(.1)


def metadata(state):
    try:
        data = json.loads((state / 'browser.json').read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def saved_workspace(state):
    database = state / 'sessions.sqlite3'
    if database.exists():
        connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
        try:
            row = connection.execute("SELECT value FROM settings WHERE key='launch_workspace'").fetchone()
            if row:
                return row[0]
        finally:
            connection.close()
    return metadata(state).get('workspace')


def prepare_ostadix(offline=False, required_update=False):
    """Verify the installed pair; fetch/build only for an explicit update."""
    from ostadix_pair import PairError, load_pair, update_pair
    report = lambda message: print('[OSTADIX] ' + message, flush=True)
    if required_update:
        if offline:
            raise AppError('--update-ostadix cannot be combined with --offline')
        try:
            return update_pair(progress=report)
        except PairError as error:
            raise AppError(str(error)) from error
    try:
        pair = load_pair()
    except PairError as error:
        raise AppError('OSTADIX is unavailable: ' + str(error) +
                       '\nRun c --update-ostadix to install or repair it, then run c again.') from error
    report('Using verified installed revision ' + pair['revision'][:12] + '.')
    return pair


def main(argv=None):
    parser = argparse.ArgumentParser(prog='c', description=__doc__)
    parser.add_argument('workspace', nargs='?', type=Path, help='Project directory; defaults to the previous workspace, or the example workspace on first launch')
    parser.add_argument('--browser', '-b', action='store_true', help='Use the optional browser interface')
    parser.add_argument('--no-audio', action='store_true', help='Disable automatic speech in the terminal')
    parser.add_argument('--voice', action='store_true', help='Start continuous voice conversation (the default)')
    parser.add_argument('--text', action='store_true', help='Start without opening the microphone; /voice on enables it later')
    parser.add_argument('--no-local', action='store_true', help='Do not start the resident local model on launch')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--stop', action='store_true', help='Stop the running terminal/browser session, preserving saved history')
    action.add_argument('--local-status', action='store_true', help='Show local model/worker status without starting Codex')
    action.add_argument('--start-local', action='store_true', help='Start the resident local model, then exit')
    action.add_argument('--stop-local', action='store_true', help='Stop the local model and cancel its unfinished workers')
    action.add_argument('--optimizer-status', action='store_true', help='Inspect the local optimizer without starting it or Codex')
    action.add_argument('--start-optimizer', action='store_true', help='Enable the persistent local optimizer, then exit')
    action.add_argument('--stop-optimizer', action='store_true', help='Disable the optimizer and restore its managed settings')
    action.add_argument('--optimizer-history', action='store_true', help='Show the optimizer\'s recent observations and actions')
    action.add_argument('--companion-status', action='store_true', help='Inspect local companion check-ins without starting Codex')
    action.add_argument('--start-companion', action='store_true', help='Enable local companion check-ins while you use the phone')
    action.add_argument('--stop-companion', action='store_true', help='Disable local companion check-ins')
    action.add_argument('--companion-read', action='store_true', help='Read the latest local companion message')
    parser.add_argument('--optimizer-objective', choices=('balanced', 'performance', 'battery'),
                        help='Objective for --start-optimizer (default: balanced)')
    parser.add_argument('--state-dir', type=Path, default=DEFAULT_STATE, help='Optional separate local session store')
    action.add_argument('--update-ostadix', action='store_true', help='Update and verify the matched OSTADIX repository/MCP, then exit')
    parser.add_argument('--offline', action='store_true', help='Compatibility option: startup already uses the verified installed OSTADIX pair')
    args = parser.parse_args(argv)
    if args.optimizer_objective is not None and not args.start_optimizer:
        parser.error('--optimizer-objective requires --start-optimizer')
    if args.voice and (args.browser or args.no_audio or args.stop or args.text):
        parser.error('--voice starts the terminal microphone; do not combine it with --browser, --no-audio, --text, or --stop')
    if args.update_ostadix and args.offline:
        parser.error('--update-ostadix cannot be combined with --offline')
    if args.stop and (args.workspace is not None or args.browser):
        parser.error('--stop selects the running session by --state-dir; omit the workspace and --browser')
    if os.geteuid() == 0:
        raise AppError('Run c in normal Termux, outside su/root. Phone commands can use your existing su grant when needed.')
    state = args.state_dir.expanduser().resolve()
    if args.stop:
        if stop(state):
            print('Stopped Ostadix Voice. Run c to start it again.')
        else:
            print('No Ostadix Voice session is running.')
        return
    if args.local_status or args.start_local or args.stop_local:
        from local_runtime import LocalClient
        client = LocalClient()
        result = client.start() if args.start_local else client.stop() if args.stop_local else client.status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.optimizer_status or args.start_optimizer or args.stop_optimizer or args.optimizer_history:
        try:
            from optimizer import OptimizerControl
            control = OptimizerControl()
            if args.start_optimizer:
                result = control.enable(objective=args.optimizer_objective or 'balanced')
            elif args.stop_optimizer:
                result = control.disable()
            elif args.optimizer_history:
                result = control.history(limit=10)
            else:
                result = control.status()
        except Exception as error:
            raise AppError('Optimizer: ' + str(error)) from error
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.companion_status or args.start_companion or args.stop_companion or args.companion_read:
        try:
            from companion import CompanionControl
            control = CompanionControl()
            if args.start_companion:
                result = control.enable()
            elif args.stop_companion:
                result = control.disable()
            elif args.companion_read:
                result = control.read()
            else:
                result = control.status()
        except Exception as error:
            raise AppError('Companion: ' + str(error)) from error
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.update_ostadix:
        prepare_ostadix(required_update=True)
        return
    if not args.browser and not sys.stdin.isatty():
        raise AppError('Run c in an interactive terminal. Piped input cannot approve local actions.')
    requested = args.workspace.expanduser().resolve(strict=True) if args.workspace else None
    if requested is not None and not requested.is_dir():
        raise AppError('Select a project directory')
    previous = saved_workspace(state)
    workspace = requested or (Path(previous) if previous else APP / 'example-workspace')
    if not workspace.is_absolute() or not workspace.is_dir():
        raise AppError('The previous workspace is unavailable. Run c /absolute/path/to/project to select one.')
    try:
        prepare_ostadix(offline=args.offline)
    except RuntimeError as error:
        raise AppError(str(error)) from error
    if running(state):
        print('Restarting Ostadix Voice here. Stopping the previous session...', flush=True)
        stop(state)
    if not args.no_local:
        try:
            from local_service import LocalService
            service = LocalService()
            # A normal UI restart respects an explicit stop. Only first setup
            # and the user's manual start control enable persistent supervision.
            status = service.resume() if (service.state / 'service.json').exists() else service.enable()
            if status.get('error'):
                print('[Local] ' + str(status['error']), flush=True)
        except Exception as error:
            print('[Local] ' + str(error) + ' — Codex and saved sessions remain available.', flush=True)
    if args.browser:
        command = [sys.executable, str(APP / 'server.py'), '--workspace', str(workspace), '--state-dir', str(state), '--open']
    else:
        command = [sys.executable, str(APP / 'terminal.py'), '--workspace', str(workspace), '--state-dir', str(state)]
        if args.no_audio:
            command.append('--no-audio')
        if not args.no_audio and not args.text:
            command.append('--voice')
    os.execv(sys.executable, command)


if __name__ == '__main__':
    try:
        main()
    except (AppError, OSError, ValueError, sqlite3.Error) as error:
        raise SystemExit(str(error))
