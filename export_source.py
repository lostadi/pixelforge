#!/usr/bin/env python3
"""Export reviewable source from the local snapshot, never from live state."""
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

ROOT = Path(__file__).resolve().parent
HOME = Path('/data/data/com.termux/files/home')
TEXT = {'.py', '.c', '.h', '.sh', '.java', '.xml', '.md', '.js', '.cjs',
        '.css', '.html', '.O', '.list', '.prop', '.txt', '.properties'}
NPU = {'resident.c', 'probe.c', 'vendor_probe.c', 'build_resident.sh',
       'build_probe.sh', 'npu_telemetry.py', 'run_instrumented_probe.py',
       'test_resident_protocol.py', 'verify_persistent.py', 'runtime_manifest.json'}

def select(path):
    try: relative = path.relative_to(HOME)
    except ValueError:
        return 'device/guardian.py' if str(path) == '/data/adb/ostadix-optimizer/guardian.py' else None
    parts = relative.parts
    if not parts: return None
    if parts[0] == 'ostadix-voice':
        rest = Path(*parts[1:])
        if len(rest.parts) == 1 and (rest.suffix in ('.py', '.md')): return str(relative)
        if rest.parts[0] in ('static', 'tests', 'benchmarks', 'android_voice'):
            if 'build' not in rest.parts and '__pycache__' not in rest.parts and rest.suffix in TEXT:
                return str(relative)
        if str(rest) == 'runtime/local-model.json': return str(relative)
        if rest.parts[:2] == ('runtime', 'npu'):
            if len(rest.parts) == 3 and rest.name in NPU: return str(relative)
            if rest.parts[2:4] == ('c_api-0.1.0', 'include') and rest.suffix == '.h': return str(relative)
    if parts[0] == 'OSTADIX':
        rest = Path(*parts[1:])
        if str(rest) in ('LICENSE', 'NOTICE'): return str(relative)
        if rest.parts[:1] == ('scripts',) and rest.suffix in ('.py', '.sh'): return str(relative)
        if str(rest) in ('tests/test_appfunction_host.py', 'tests/test_assistant_service.py',
                         'tests/test_assistant_permissions.py'): return str(relative)
        if rest.parts[:2] == ('tools', 'nano-factory-reader') and rest.suffix in TEXT:
            if 'build' not in rest.parts and '__pycache__' not in rest.parts: return str(relative)
        if rest.parts[:2] in (('apps', 'aicore-ostadix-extension'), ('apps', 'android-terminal')):
            if 'build' not in rest.parts and rest.suffix in TEXT: return str(relative)
    return None

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    snapshot = json.loads((ROOT / 'manifest.json').read_text())
    exported = []
    for record in snapshot['files']:
        target = select(Path(record['path']))
        if target is None or record['type'] != 'file': continue
        src = ROOT / 'payload' / record['path'].lstrip('/')
        if sha(src) != record['sha256']: raise SystemExit('Changed snapshot source: ' + record['path'])
        src.read_text(encoding='utf-8')  # Refuse unexpected binaries.
        dst = ROOT / 'source' / target
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and sha(dst) != record['sha256']:
            raise SystemExit('Refusing to overwrite modified exported source: ' + str(dst))
        shutil.copyfile(src, dst)
        dst.chmod(0o755 if record['mode'] & 0o111 else 0o644)
        exported.append(dict(path=str(dst.relative_to(ROOT)), original_path=record['path'],
                             sha256=record['sha256'], bytes=record['bytes']))
    index = ROOT / 'inventory'
    index.mkdir(exist_ok=True)
    groups = {}
    for r in snapshot['files']:
        group = groups.setdefault(r['group'], dict(files=0, bytes=0))
        group['files'] += 1; group['bytes'] += r.get('bytes', 0)
    (index / 'groups.json').write_text(json.dumps(dict(captured_at=snapshot['captured_at'],
        total_files=len(snapshot['files']), total_bytes=snapshot['bytes'], groups=groups), indent=2) + '\n')
    for name in ('npu', 'nano', 'assistant-host', 'private-config'):
        # Metadata only; never include config/key/certificate file contents.
        files = [{k:r[k] for k in ('path','type','bytes','sha256') if k in r}
                 for r in snapshot['files'] if r['group'] == name]
        (index / (name + '.json')).write_text(json.dumps(dict(group=name, files=files), indent=2) + '\n')
    archive = ROOT / 'payload' / str(HOME / 'ostadix-voice/runtime/npu/litert_lm_c_api-0.1.0.zip').lstrip('/')
    with zipfile.ZipFile(archive) as z:
        content = z.read('LICENSE')
        destination = ROOT / 'source/ostadix-voice/runtime/npu/c_api-0.1.0/LICENSE'
        destination.write_bytes(content)
        exported.append(dict(path=str(destination.relative_to(ROOT)), original_path=str(archive.relative_to(ROOT)) + '!/LICENSE',
                             sha256=hashlib.sha256(content).hexdigest(), bytes=len(content)))
    (ROOT / 'SOURCE_MANIFEST.json').write_text(json.dumps(dict(snapshot_captured_at=snapshot['captured_at'],
        mechanism='byte-identical source export from local payload; no live deployment changes',
        files=exported), indent=2) + '\n')
    print(json.dumps(dict(exported_files=len(exported), exported_bytes=sum(r['bytes'] for r in exported))))

if __name__ == '__main__': main()
