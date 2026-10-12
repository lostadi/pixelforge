#!/usr/bin/env python3
"""Verify, stage, restore or export the captured Android integration offline."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
HOME = Path('/data/data/com.termux/files/home')
PREFIX = HOME.parent / 'usr'
SKIP_INSTALL = {'platform-reference', 'android-apk', 'android-native', 'framework-state'}

def fail(message):
    raise SystemExit(message)

def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda: f.read(4 * 1024 * 1024), b''): h.update(b)
    return h.hexdigest()

def load():
    data = json.loads((ROOT / 'manifest.json').read_text())
    if data['schema'] != 1: fail('Unsupported snapshot schema')
    for r in data['files']:
        p = PurePosixPath(r['path'])
        if not p.is_absolute() or '..' in p.parts: fail('Invalid payload destination')
    return data

def source(r):
    return ROOT / 'payload' / r['path'].lstrip('/')

def verify(data, groups=None):
    checked = 0
    seen = {}
    for r in data['files']:
        if groups and r['group'] not in groups: continue
        p = source(r)
        if r['type'] == 'symlink':
            if not p.is_symlink() or os.readlink(p) != r['target']: fail('Symlink mismatch: ' + r['path'])
        else:
            if p.is_symlink() or not p.is_file() or p.stat().st_size != r['bytes']:
                fail('Missing or changed payload: ' + r['path'])
            s = p.stat(); key = (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
            actual = seen.setdefault(key, sha(p)) if key not in seen else seen[key]
            if actual != r['sha256']: fail('SHA-256 mismatch: ' + r['path'])
        checked += 1
    if data['missing']: fail('Capture has missing required files; see manifest.json')
    print(json.dumps(dict(verified=checked, logical_bytes=data['bytes'], fingerprint=data['fingerprint'])))

def command(*args):
    return subprocess.check_output(list(args), text=True, stderr=subprocess.STDOUT).strip()

def ensure_parents(destination, base, dirs, apply):
    relative = destination.relative_to(base)
    cursor = base
    for component in relative.parts[:-1]:
        cursor = cursor / component
        if cursor.is_symlink(): fail('Refusing symlink parent: ' + str(cursor))
        if not cursor.exists():
            cursor.mkdir(mode=0o700)
            original = '/' + str(cursor.relative_to(base))
            d = dirs.get(original)
            if apply and d:
                os.chown(cursor, d['uid'], d['gid']); cursor.chmod(d['mode'])

def restore_file(r, base, dirs, overwrite=False, hardlink=False, apply=False, backup=None):
    destination = base / r['path'].lstrip('/')
    ensure_parents(destination, base, dirs, apply)
    present = destination.exists() or destination.is_symlink()
    if present:
        same = (destination.is_symlink() and r['type'] == 'symlink' and os.readlink(destination) == r['target'])
        if r['type'] == 'file' and destination.is_file() and not destination.is_symlink():
            same = destination.stat().st_size == r['bytes'] and sha(destination) == r['sha256']
        if same: return False
        if not overwrite: fail('Different existing file; use --overwrite after review: ' + str(destination))
        if backup:
            saved = backup / r['path'].lstrip('/')
            saved.parent.mkdir(parents=True, exist_ok=True)
            if destination.is_symlink(): saved.symlink_to(os.readlink(destination))
            else: shutil.copy2(destination, saved)
    temporary = destination.with_name(destination.name + '.ostadix-restore-' + str(os.getpid()))
    if temporary.exists() or temporary.is_symlink(): fail('Temporary file already exists: ' + str(temporary))
    try:
        if r['type'] == 'symlink': temporary.symlink_to(r['target'])
        elif hardlink:
            os.link(source(r), temporary)
        else:
            shutil.copyfile(source(r), temporary)
            temporary.chmod(r['mode'])
            if apply: os.chown(temporary, r['uid'], r['gid'])
        os.replace(temporary, destination)
        if apply and r['type'] == 'symlink': os.chown(destination, r['uid'], r['gid'], follow_symlinks=False)
        if apply and 'selinux' in r:
            os.setxattr(destination, 'security.selinux', (r['selinux'] + '\0').encode(), follow_symlinks=False)
    finally:
        if temporary.exists() or temporary.is_symlink(): temporary.unlink()
    return True

def stage(data, args):
    base = args.directory.expanduser().absolute()
    if base == Path('/') or base.is_symlink() or ROOT == base or ROOT.is_relative_to(base):
        fail('Choose a separate staging directory')
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    dirs = {d['path']: d for d in data['directories']}
    records = [r for r in data['files'] if not args.group or r['group'] in args.group]
    if args.hardlink:
        print('Staging with hard links. Do not edit staged files; edits also affect this bundle.')
    count = sum(restore_file(r, base, dirs, args.overwrite, args.hardlink) for r in records)
    print(json.dumps(dict(staged=count, directory=str(base))))

def preflight(data):
    if os.getuid() != 0: fail('Restore requires an Android root terminal')
    if not Path('/dev/binder').exists(): fail('Android Binder is unavailable. Run from the Android root terminal, outside the Linux chroot.')
    fingerprint = command('/system/bin/getprop', 'ro.build.fingerprint')
    if fingerprint != data['fingerprint']: fail('Firmware differs from the captured Pixel; compatibility review required')
    if not (PREFIX / 'bin/python').exists(): fail('Install Termux first; this bundle restores its runtime files, not its Android account')
    if not Path('/data/adb/service.d').is_dir(): fail('The existing root boot-service framework is required')
    for pkg in json.loads((ROOT / 'packages.json').read_text()):
        if pkg['name'].startswith('org.ostadix.') and pkg.get('userId'):
            text = command('/system/bin/pm', 'list', 'packages', '-U', pkg['name'])
            if 'uid:' + pkg['userId'] not in text:
                fail('Initialize the captured Ostadix app account with its original UID before exact-device restoration: ' + pkg['name'])
        if pkg['name'].startswith('com.google.'):
            paths = command('/system/bin/pm', 'path', pkg['name']).splitlines()
            expected = {r['sha256'] for r in data['files'] if r['group'] == 'android-apk'
                        and str(PurePosixPath(r['path']).parent) == pkg['codePath']}
            actual = {sha(p.removeprefix('package:')) for p in paths}
            if actual != expected: fail('Installed Google APKs differ from snapshot: ' + pkg['name'])
    # Account IDs are embedded in private file ownership and boot launchers.
    old_uid = next(r['uid'] for r in data['files'] if r['path'] == str(HOME / '.config/ostadix/gemini/host.json'))
    if HOME.stat().st_uid != old_uid: fail('Termux UID differs; this exact-device snapshot needs ownership/launcher migration')
    for path in [HOME / '.config/ostadix/gemini/host-supervisor.json',
                 HOME / '.local/state/ostadix-voice-local/supervisor.json']:
        if not path.exists(): continue
        state = json.loads(path.read_text())
        for key,value in state.items():
            if key.endswith('_pid') and type(value) is int and Path('/proc/' + str(value)).exists():
                fail('A captured service is running. Stop it after requests settle before restoring: ' + str(path))

def configure_vector(data):
    original = next((r for r in data['files'] if r['group'] == 'framework-state'), None)
    if not original: fail('Vector configuration snapshot missing')
    target = Path(original['path'])
    if not target.exists(): fail('Initialize Vector first so its database schema exists')
    with sqlite3.connect(source(original)) as src, sqlite3.connect(target) as dst:
        src.row_factory = sqlite3.Row
        module = src.execute('SELECT * FROM modules WHERE module_pkg_name=?', ('org.ostadix.aicore.extension',)).fetchone()
        if module is None: fail('Captured extension has no Vector module registration')
        apk = command('/system/bin/pm', 'path', module['module_pkg_name']).splitlines()[0].removeprefix('package:')
        dst.execute('INSERT INTO modules(module_pkg_name,apk_path,enabled,auto_include) VALUES(?,?,?,?) '
                    'ON CONFLICT(module_pkg_name) DO UPDATE SET apk_path=excluded.apk_path,enabled=excluded.enabled,auto_include=excluded.auto_include',
                    (module['module_pkg_name'], apk, module['enabled'], module['auto_include']))
        mid = dst.execute('SELECT mid FROM modules WHERE module_pkg_name=?', (module['module_pkg_name'],)).fetchone()[0]
        dst.execute('DELETE FROM scope WHERE mid=?', (mid,))
        for row in src.execute('SELECT app_pkg_name,user_id FROM scope WHERE mid=?', (module['mid'],)):
            dst.execute('INSERT INTO scope(mid,app_pkg_name,user_id) VALUES(?,?,?)', (mid,*row))

def install(data, args):
    records = [r for r in data['files'] if r['group'] not in SKIP_INSTALL]
    if not args.apply:
        print(json.dumps(dict(plan_files=len(records), mode='review-only',
            firmware=data['fingerprint'], instructions='Use install --apply from an idle Android root terminal.')))
        return
    preflight(data)
    verify(data)
    settings = json.loads((ROOT / 'settings.json').read_text())
    if settings.get('ostadix_gemini_nano_tool_mode') != 'local-o-v1': fail('Captured local route is not the supported explicit route')
    backup = ROOT / 'restore-backups' / str(__import__('time').time_ns())
    backup.mkdir(parents=True, mode=0o700)
    dirs = {d['path']: d for d in data['directories']}
    # Check every collision before the first mutation.
    for r in records:
        p = Path(r['path'])
        if p.exists() or p.is_symlink():
            same = p.is_symlink() and r['type'] == 'symlink' and os.readlink(p) == r['target']
            if r['type'] == 'file' and p.is_file() and not p.is_symlink(): same = sha(p) == r['sha256']
            if not same and not args.overwrite: fail('Different existing file: ' + str(p))
    changed = sum(restore_file(r, Path('/'), dirs, args.overwrite, apply=True, backup=backup) for r in records)
    for pkg in json.loads((ROOT / 'packages.json').read_text()):
        if not pkg['name'].startswith('org.ostadix.'): continue
        apks = [source(r) for r in data['files'] if r['group'] == 'android-apk'
                and str(PurePosixPath(r['path']).parent) == pkg['codePath']]
        if not apks: fail('Owned APK missing: ' + pkg['name'])
        command('/system/bin/pm', 'install-multiple', '-r', *map(str, apks))
        # Package installation selects the UID. Reject stale private ownership.
        if pkg.get('userId'):
            text = command('/system/bin/pm', 'list', 'packages', '-U', pkg['name'])
            if 'uid:' + pkg['userId'] not in text: fail('Restored app UID changed: ' + pkg['name'])
    configure_vector(data)
    command('/system/bin/pm', 'grant', 'org.ostadix.aicore.extension', 'android.permission.POST_NOTIFICATIONS')
    for name,value in settings.items(): command('/system/bin/settings', 'put', 'global', name, value)
    for name in ('ostadix_asoss_smart_reply_experiment', 'ostadix_asi_autofill_experiment'):
        if name not in settings: command('/system/bin/settings', 'delete', 'global', name)
    if args.start:
        command(str(PREFIX / 'bin/python'), str(HOME / 'OSTADIX/scripts/ostadix_assistant_service.py'), 'start')
    print(json.dumps(dict(restored=changed, backup=str(backup),
        next_step='Reboot manually to reload Vector and hooks, then run documented service checks.')))

def pack(args):
    output = args.output.expanduser().absolute()
    if output.is_relative_to(ROOT): fail('Write the archive outside this bundle, preferably to external storage')
    if output.exists(): fail('Output exists')
    header = b'''#!/bin/sh
set -eu
dest=${1:-ostadix-device-bundle}
if [ -e "$dest" ]; then echo "Destination already exists: $dest" >&2; exit 1; fi
umask 077
mkdir -p "$dest"
line=$(awk '/^__OSTADIX_ARCHIVE__$/ {print NR + 1; exit}' "$0")
tail -n +"$line" "$0" | tar -xz -C "$dest"
echo "Extracted to $dest. Run: sh $dest/setup.sh verify"
exit 0
__OSTADIX_ARCHIVE__
'''
    try:
        with output.open('xb') as stream:
            stream.write(header)
            with tarfile.open(fileobj=stream, mode='w|gz', dereference=False) as archive:
                for p in sorted(ROOT.iterdir()):
                    if p.name in ('.git', '__pycache__', 'restore-backups'): continue
                    archive.add(p, arcname=p.name)
        output.chmod(0o700)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    print(json.dumps(dict(self_extracting_archive=str(output), bytes=output.stat().st_size)))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    v = subs.add_parser('verify'); v.add_argument('--group', action='append')
    s = subs.add_parser('unpack'); s.add_argument('directory', type=Path)
    s.add_argument('--group', action='append'); s.add_argument('--overwrite', action='store_true')
    s.add_argument('--hardlink', action='store_true')
    i = subs.add_parser('install'); i.add_argument('--apply', action='store_true')
    i.add_argument('--overwrite', action='store_true'); i.add_argument('--start', action='store_true')
    p = subs.add_parser('pack'); p.add_argument('output', type=Path)
    args = parser.parse_args()
    data = load()
    if args.action == 'verify': verify(data, args.group)
    elif args.action == 'unpack': verify(data, args.group); stage(data, args)
    elif args.action == 'install': install(data, args)
    elif args.action == 'pack': verify(data); pack(args)

if __name__ == '__main__': main()
