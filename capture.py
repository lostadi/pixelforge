#!/usr/bin/env python3
"""Capture this device's owned integration without changing its running setup."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
import xml.etree.ElementTree as ET
import struct
import tempfile

BUNDLE = Path(__file__).resolve().parent
PAYLOAD = BUNDLE / 'payload'
HOME = Path('/data/data/com.termux/files/home')
PREFIX = HOME.parent / 'usr'
records = {}
missing = []
linked = 0
inode_hashes = {}

def read_android_xml(path):
    """Read Android's ABX typed XML without requiring Binder/app_process."""
    data = Path(path).read_bytes()
    if not data.startswith(b'ABX\0'):
        return ET.fromstring(data)
    offset, strings, stack, root = 4, [], [], None
    def take(n):
        nonlocal offset
        if offset + n > len(data): raise ValueError('Truncated Android XML')
        result = data[offset:offset+n]; offset += n; return result
    def short(): return struct.unpack('>H', take(2))[0]
    def utf(): return take(short()).decode('utf-8')
    def intern():
        index = short()
        if index != 65535: return strings[index]
        value = utf(); strings.append(value); return value
    def value(kind):
        if kind == 1: return ''
        if kind == 2: return utf()
        if kind == 3: return intern()
        if kind in (4,5):
            import base64
            b = take(short())
            return b.hex() if kind == 4 else base64.b64encode(b).decode()
        if kind in (6,7): return str(struct.unpack('>i', take(4))[0])
        if kind in (8,9): return str(struct.unpack('>q', take(8))[0])
        if kind == 10: return str(struct.unpack('>f', take(4))[0])
        if kind == 11: return str(struct.unpack('>d', take(8))[0])
        if kind == 12: return 'true'
        if kind == 13: return 'false'
        raise ValueError('Unknown Android XML value type')
    while offset < len(data):
        token = take(1)[0]; kind, event = token >> 4, token & 15
        if event in (0,1): continue
        if event == 2:
            element = ET.Element(intern())
            if stack: stack[-1].append(element)
            elif root is None: root = element
            else: root.append(element)
            stack.append(element)
        elif event == 3:
            name = intern()
            if stack.pop().tag != name: raise ValueError('Android XML tag mismatch')
        elif event == 15:
            stack[-1].set(intern(), value(kind))
        else:
            text = value(kind)
            if stack and event in (4,5): stack[-1].text = (stack[-1].text or '') + text
    if stack or root is None: raise ValueError('Incomplete Android XML')
    return root

def stamp(s):
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

def digest(path, fresh=False):
    key = stamp(path.stat())
    if fresh or key not in inode_hashes:
        h = hashlib.sha256()
        with path.open('rb') as f:
            for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
                h.update(block)
        inode_hashes[key] = h.hexdigest()
    return inode_hashes[key]

def add(path, group, destination=None):
    global linked
    path = Path(path)
    destination = str(destination or path)
    if destination in records:
        return
    try:
        s = path.lstat()
    except FileNotFoundError:
        missing.append(str(path))
        return
    if not (stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode)):
        return
    target = PAYLOAD / destination.lstrip('/')
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    r = dict(path=destination, source=str(path), group=group,
             mode=stat.S_IMODE(s.st_mode), uid=s.st_uid, gid=s.st_gid)
    try:
        r['selinux'] = os.getxattr(path, 'security.selinux', follow_symlinks=False).decode().rstrip('\0')
    except OSError:
        pass
    if stat.S_ISLNK(s.st_mode):
        r.update(type='symlink', target=os.readlink(path))
        reusable = target.is_symlink() and os.readlink(target) == r['target']
    else:
        # A retry must not trust cached timestamps on a coarse-clock filesystem.
        r.update(type='file', bytes=s.st_size, sha256=digest(path, fresh=True))
        # Keep large immutable model/library artifacts alive without duplicating
        # gigabytes. Never chmod/chown a hard link: that would change its source.
        reusable = False
        if not target.is_symlink() and target.is_file():
            captured = target.stat()
            same_inode = (captured.st_dev, captured.st_ino) == (s.st_dev, s.st_ino)
            reusable = (captured.st_size == s.st_size and digest(target, fresh=True) == r['sha256']
                        and (same_inode or stat.S_IMODE(captured.st_mode) == r['mode']))
            if reusable: r['storage'] = 'hardlink' if same_inode else 'copy'
    if not reusable:
        # Replace stale captures without writing through symlinks or shared inodes.
        with tempfile.TemporaryDirectory(prefix='.ostadix-capture-', dir=target.parent) as directory:
            temporary = Path(directory) / 'file'
            if r['type'] == 'symlink':
                temporary.symlink_to(r['target'])
            else:
                r['storage'] = 'copy'
                if s.st_size >= 8 * 1024 * 1024:
                    try:
                        os.link(path, temporary)
                        r['storage'] = 'hardlink'
                        # Creating our link changes ctime; other source metadata
                        # and the bytes must still match the initial snapshot.
                        after_link = path.lstat()
                        if (stamp(after_link)[:-1] != stamp(s)[:-1]
                                or (after_link.st_mode, after_link.st_uid, after_link.st_gid)
                                != (s.st_mode, s.st_uid, s.st_gid)):
                            raise SystemExit('Source changed during capture: ' + str(path))
                        s = after_link
                    except OSError:
                        pass
                if r['storage'] == 'copy':
                    shutil.copy2(path, temporary)
                    temporary.chmod(r['mode'])
                if digest(temporary, fresh=True) != r['sha256']: raise SystemExit('Source changed during capture: ' + str(path))
                if r['storage'] == 'copy' and digest(path, fresh=True) != r['sha256']:
                    raise SystemExit('Source changed during capture: ' + str(path))
            if stamp(path.lstat()) != stamp(s): raise SystemExit('Source changed during capture: ' + str(path))
            os.replace(temporary, target)
    elif stamp(path.lstat()) != stamp(s):
        raise SystemExit('Source changed during capture: ' + str(path))
    if r.get('storage') == 'hardlink': linked += 1
    records[destination] = r

def tree(root, group, exclude=()):
    root = Path(root)
    if not root.exists():
        missing.append(str(root)); return
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in exclude]
        for name in dirs[:]:
            p = Path(base) / name
            if p.is_symlink():
                add(p, group); dirs.remove(name)
        for name in files:
            if name not in exclude:
                add(Path(base) / name, group)

def checkout(root, group, with_git=False):
    root = Path(root)
    git = ['git', '-c', 'safe.directory=' + str(root), '-C', str(root)]
    for name in subprocess.check_output(git + ['ls-files', '-z']).decode().split('\0'):
        if name:
            add(root / name, group)
    for directory in [root / 'target/release', root / 'mcp/ostadix_lang_mcp_server/target/release']:
        if directory.is_dir():
            for p in directory.iterdir():
                if p.is_file() and os.access(p, os.X_OK) and not p.name.startswith('.'):
                    add(p, group)
    if with_git:
        tree(root / '.git', group, ('hooks', 'logs'))

def main():
    if (BUNDLE / 'manifest.json').exists():
        raise SystemExit('Completed capture is immutable; use a new directory for a new snapshot.')
    PAYLOAD.mkdir(mode=0o700, exist_ok=True)
    print('Capturing source and native runtime...', flush=True)
    checkout(HOME / 'OSTADIX', 'ostadix', True)
    for name in ('android-terminal', 'aicore-ostadix-extension'):
        tree(HOME / 'OSTADIX/apps' / name / 'build', 'android-build', ('classes', 'generated', 'dex'))
    tree(HOME / 'ostadix-voice', 'voice-source', ('runtime', '__pycache__', 'example-workspace'))
    voice = HOME / 'ostadix-voice/runtime'
    add(voice / 'local-model.json', 'npu')
    profile = json.loads((voice / 'local-model.json').read_text())
    for key in ('model_path', 'server_path', 'runtime_library_path', 'dispatch_library_path'):
        add(HOME / 'ostadix-voice' / profile[key], 'npu')
    tree(voice / 'npu', 'npu', ('models', 'c_api-0.1.0', 'dispatch-2.1.6', 'dispatch-2.2.0', '__pycache__'))
    tree(voice / 'npu/c_api-0.1.0/include', 'npu')
    pair = json.loads((voice / 'ostadix/current.json').read_text())
    add(voice / 'ostadix/current.json', 'voice-pair')
    checkout(pair['root'], 'voice-pair', True)
    for p in pair['binaries'].values():
        add(p, 'voice-pair')
    print('Capturing Nano factory assets...', flush=True)
    nano = Path('/data/data/com.google.android.aicore/files/ostadix-nano-probe')
    add(nano / 'manifest.json', 'nano')
    manifest = json.loads((nano / 'manifest.json').read_text())
    for value in manifest['files'].values():
        # /data/user/0 is an Android alias not available inside this chroot.
        add(value.replace('/data/user/0/', '/data/data/'), 'nano')
    tree(nano / 'raw-factory', 'nano')
    print('Capturing host and boot configuration...', flush=True)
    for p in [HOME / '.config/ostadix/gemini/host.json', HOME / '.config/ostadix/gemini/host.crt',
              HOME / '.config/ostadix/gemini/host.key', HOME / '.android/debug.keystore',
              Path('/data/data/org.ostadix.terminal/files/ostadix-mcp-host.json'),
              Path('/data/data/org.ostadix.aicore.extension/files/ostadix-mcp-host.json'),
              Path('/data/adb/service.d/40-ostadix-assistant.sh'),
              Path('/data/adb/service.d/82-ostadix-npu-optimizer.sh'),
              HOME / '.termux/boot/70-ostadix-local',
              HOME / '.local/state/ostadix-voice-local/optimizer/config.json',
              HOME / '.local/state/ostadix-voice-local/service.json',
              Path('/data/adb/ostadix-optimizer/guardian.py')]:
        if p.exists(): add(p, 'private-config')
    tree('/data/local/ostadix-assistant', 'assistant-host', ('boot.log',))
    for name in ('ostadix-mcp', 'O', 'o', 'o-cli', 'olangc', 'c'):
        p = HOME / '.local/bin' / name
        if p.exists() or p.is_symlink(): add(p, 'launchers')
    tree('/data/adb/modules/ostadix-cli', 'root-module')
    tree('/data/adb/modules/zygisk_vector', 'vector', ('disable', 'remove', 'update'))
    # Snapshot only this integration's framework enablement/scope as data.
    db = Path('/data/adb/lspd/config/modules_config.db')
    if db.exists():
        import sqlite3
        out = PAYLOAD / 'data/adb/lspd/config/modules_config.db'
        out.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect('file:' + str(db) + '?mode=ro', uri=True) as src, sqlite3.connect(out) as dst:
            src.backup(dst)
        src.close(); dst.close()
        s = db.stat()
        records[str(db)] = dict(path=str(db), source=str(db), group='framework-state', type='file',
                               mode=0o600, uid=s.st_uid, gid=s.st_gid, bytes=out.stat().st_size,
                               sha256=digest(out), storage='sqlite-backup')
    print('Capturing Android APKs and compatibility information...', flush=True)
    packages = read_android_xml('/data/system/packages.xml')
    wanted = {'org.ostadix.terminal', 'org.ostadix.aicore.extension', 'org.ostadix.voicebridge',
              'com.google.android.aicore', 'com.google.android.as', 'com.google.android.as.oss',
              'com.google.android.googlequicksearchbox'}
    identities = []
    for entry in packages.findall('package'):
        if entry.get('name') in wanted:
            info = {k: entry.get(k) for k in ('name', 'codePath', 'version', 'userId', 'sharedUserId')}
            identities.append(info)
            path = Path(entry.get('codePath'))
            if path.is_dir():
                for apk in path.glob('*.apk'): add(apk, 'android-apk')
                tree(path / 'lib', 'android-native') if (path / 'lib').exists() else None
            elif path.is_file(): add(path, 'android-apk')
    (BUNDLE / 'packages.json').write_text(json.dumps(identities, indent=2) + '\n')
    settings = read_android_xml('/data/system/users/0/settings_global.xml')
    selected_settings = {e.get('name'): e.get('value') for e in settings.iter()
                         if e.get('name', '') in ('ostadix_aicore_extension_token',
                         'ostadix_nano_local_probe_token', 'ostadix_gemini_nano_tool_mode',
                         'ostadix_asoss_smart_reply_experiment', 'ostadix_asi_autofill_experiment')}
    (BUNDLE / 'settings.json').write_text(json.dumps(selected_settings, indent=2) + '\n')
    for p in ['/system/build.prop', '/vendor/build.prop', '/product/build.prop']:
        if Path(p).is_file(): add(p, 'platform-reference')
    # Runtime dependencies: Python standard library, Android rust sysroot,
    # Clang linker, and direct ELF library dependencies, all offline.
    print('Capturing Termux runtime dependency closure...', flush=True)
    for root in PREFIX.glob('lib/python*'):
        if root.is_dir(): tree(root, 'termux-runtime', ('site-packages', '__pycache__'))
    for root in [PREFIX / 'lib/rustlib/aarch64-linux-android', PREFIX / 'lib/rustlib/etc', PREFIX / 'lib/clang', PREFIX / 'include']:
        tree(root, 'termux-runtime', ('__pycache__',))
    for p in (PREFIX / 'lib').glob('*.so*'):
        if p.is_file() or p.is_symlink(): add(p, 'termux-runtime')
    for name in ['python', 'python3', 'python3.14', 'bash', 'sh', 'env', 'git', 'rustc', 'cargo',
                 'clang', 'clang-21', 'cc', 'ld', 'ld.lld', 'lld', 'llvm-ar', 'ar', 'tar', 'gzip',
                 'date', 'printf', 'cat', 'mkdir', 'chmod', 'cp', 'rm', 'sleep', 'sort', 'getprop',
                 'termux-wake-lock', 'termux-wake-unlock']:
        p = PREFIX / 'bin' / name
        if p.exists() or p.is_symlink(): add(p, 'termux-runtime')
    # Resolve all captured runtime symlinks, including multi-call coreutils.
    unresolved = True
    while unresolved:
        unresolved = False
        for r in list(records.values()):
            if r['type'] != 'symlink': continue
            p = Path(r['source']).resolve()
            if str(p) in records or not p.is_relative_to(PREFIX): continue
            before = len(records)
            if p.is_dir(): tree(p, 'termux-runtime', ('__pycache__',))
            elif p.is_file(): add(p, 'termux-runtime')
            unresolved |= len(records) != before
    tree(PREFIX / 'libexec/git-core', 'termux-runtime')
    # Capture recursive dependencies outside the ordinary library root too.
    queue = [Path(p) for p,r in records.items() if r['type'] == 'file' and r['group'] != 'platform-reference']
    seen = set()
    while queue:
        p = queue.pop()
        if str(p) in seen: continue
        seen.add(str(p))
        try:
            with p.open('rb') as f:
                if f.read(4) != b'\x7fELF': continue
            text = subprocess.check_output(['readelf', '-d', str(p)], text=True, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError): continue
        import re
        for name in re.findall(r'\(NEEDED\).*?\[([^\]]+)\]', text):
            for lib in [PREFIX / 'lib' / name, PREFIX / 'lib/llvm' / name]:
                if lib.exists():
                    add(lib, 'termux-runtime')
                    queue.append(lib.resolve())
                    if lib.is_symlink(): add(lib.resolve(), 'termux-runtime')
                    break
    fingerprint = subprocess.check_output(['getprop', 'ro.build.fingerprint'], text=True).strip()
    directories = {}
    for r in records.values():
        for p in Path(r['source']).parents:
            if str(p) in ('/', '/data', '/data/data', '/data/app', '/system', '/vendor', '/product'):
                break
            if p.is_dir() and not p.is_symlink():
                s = p.stat()
                directories[str(p)] = dict(path=str(p), mode=stat.S_IMODE(s.st_mode), uid=s.st_uid, gid=s.st_gid)
    data = dict(schema=1, captured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                fingerprint=fingerprint, files=list(records.values()), missing=missing,
                directories=list(directories.values()), linked_files=linked,
                bytes=sum(r.get('bytes', 0) for r in records.values()))
    (BUNDLE / 'manifest.json').write_text(json.dumps(data, indent=2) + '\n')
    print(json.dumps(dict(files=len(records), logical_bytes=data['bytes'], linked_files=linked, missing=missing)), flush=True)

if __name__ == '__main__': main()
