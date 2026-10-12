"""Resident, text-only local workers. Importing this module starts no processes."""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import socketserver
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid


ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / 'runtime/local-model.json'
DEFAULT_STATE = Path.home() / '.local/state/ostadix-voice-local'
LIMITS = {'active': 2, 'queued': 8, 'task_chars': 6000, 'max_tokens': 1024,
          'result_bytes': 65536, 'timeout_seconds': 120}
TERMINAL = ('completed', 'cancelled', 'failed', 'interrupted')


class LocalError(RuntimeError):
    pass


def _state(path):
    path = Path(path).expanduser()
    if path.is_symlink():
        raise LocalError('Local worker state must not be a symlink')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise LocalError('Local worker state belongs to another account')
    path.chmod(0o700)
    return path.resolve()


def _private_file(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    return fd


def _environment():
    prefix = '/data/data/com.termux/files/usr'
    env = {key: os.environ[key] for key in ('HOME', 'TMPDIR', 'LANG', 'ANDROID_ROOT', 'ANDROID_DATA') if key in os.environ}
    env['PATH'] = prefix + '/bin:/usr/bin:/bin'
    env['PREFIX'] = prefix
    preload = Path(prefix) / 'lib/libtermux-exec.so'
    if preload.exists():
        env['LD_PRELOAD'] = str(preload)
    return env


def _bounded_text(value, size):
    encoded = value.encode('utf-8')
    return encoded[:size].decode('utf-8', errors='ignore'), len(encoded) > size


def _owner(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value):
        raise LocalError('Invalid local worker owner')
    return value


def _integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise LocalError(f'{name} must be an integer from {low} to {high}')
    return value


def _model_options(manifest):
    """Allow only bounded sampling and thinking settings from the pinned profile."""
    configured = manifest.get('sampling', {})
    ranges = {'temperature': (0, 2), 'top_p': (0, 1), 'min_p': (0, 1),
              'repeat_penalty': (1, 2), 'presence_penalty': (-2, 2), 'top_k': (0, 1000)}
    if not isinstance(configured, dict) or configured.keys() - ranges.keys():
        raise LocalError('Unsupported local model sampling options')
    sampling = {'temperature': .4}
    for name, value in configured.items():
        low, high = ranges[name]
        if (type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high
                or (name == 'top_p' and value == 0) or (name == 'top_k' and type(value) is not int)):
            raise LocalError('Invalid local model sampling value: ' + name)
        sampling[name] = value
    template = manifest.get('chat_template_kwargs', {})
    if not isinstance(template, dict) or template.keys() - {'enable_thinking'}:
        raise LocalError('Unsupported local model chat template options')
    if 'enable_thinking' in template and type(template['enable_thinking']) is not bool:
        raise LocalError('enable_thinking must be a JSON boolean')
    if 'minicpm5' in str(manifest.get('provenance_repo', '')).lower():
        # Upstream warns that llama.cpp's min_p default can produce repetitions.
        # These bounded local workers use the template's non-thinking mode.
        if sampling.get('min_p') != 0 or template.get('enable_thinking') is not False:
            raise LocalError('MiniCPM5 workers require min_p=0 and enable_thinking=false')
    return sampling, dict(template)


def _interrupt(connection):
    if connection is not None:
        try:
            sock = getattr(connection, 'sock', None) or getattr(connection, '_local_socket', None)
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        connection.close()


class LlamaEngine:
    def __init__(self, state):
        self.state = state
        self.process = None
        self.stopped = threading.Event()
        self.model = None
        self.log = None
        self.sampling, self.chat_template_kwargs = _model_options({})

    def start(self):
        try:
            manifest = json.loads(MANIFEST.read_text())
        except (OSError, ValueError) as error:
            raise LocalError('Local model is not installed: runtime/local-model.json is missing or invalid') from error
        required = {'server_path', 'model_path', 'model_name', 'model_sha256', 'model_bytes', 'model_repo',
                    'model_revision', 'quantization', 'threads', 'parallel', 'context_per_worker',
                    'source_commit', 'provenance_repo', 'provenance_revision'}
        if not isinstance(manifest, dict) or not required <= manifest.keys() or manifest.keys() - required - {'available_models', 'threads_batch', 'schema_version', 'sampling', 'chat_template_kwargs'}:
            raise LocalError('Local model manifest has unexpected or missing fields')
        if type(manifest.get('schema_version', 1)) is not int or manifest.get('schema_version', 1) != 1:
            raise LocalError('Unsupported local model manifest schema version')
        self.sampling, self.chat_template_kwargs = _model_options(manifest)
        if not isinstance(manifest['provenance_repo'], str) or not manifest['provenance_repo'].startswith('huihui-ai/') or 'abliterated' not in manifest['provenance_repo'].lower():
            raise LocalError('Local model must have explicit huihui-ai abliterated provenance')
        for field in ('model_revision', 'source_commit', 'provenance_revision'):
            if not isinstance(manifest[field], str) or not re.fullmatch('[0-9a-f]{40}', manifest[field]):
                raise LocalError('Local model revisions must be pinned full commit hashes')
        if not isinstance(manifest['model_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', manifest['model_sha256']):
            raise LocalError('Local model requires a SHA-256 digest')
        paths = {}
        for field in ('server_path', 'model_path'):
            value = manifest[field]
            if not isinstance(value, str):
                raise LocalError('Invalid local model installation path')
            path = Path(value)
            path = (ROOT / path if not path.is_absolute() else path).resolve(strict=True)
            if not path.is_relative_to((ROOT / 'runtime').resolve()) or not path.is_file():
                raise LocalError('Local model installation paths must be files inside runtime')
            paths[field] = path
        threads = _integer(manifest['threads'], 1, 8, 'threads')
        threads_batch = _integer(manifest.get('threads_batch', 4), 1, 8, 'threads_batch')
        parallel = _integer(manifest['parallel'], 1, 2, 'parallel')
        context = _integer(manifest['context_per_worker'], 512, 4096, 'context_per_worker')
        expected_bytes = _integer(manifest['model_bytes'], 1, 8 * 1024 ** 3, 'model_bytes')
        if paths['model_path'].stat().st_size != expected_bytes:
            raise LocalError('Local model file size does not match its pinned manifest')
        digest = hashlib.sha256()
        with paths['model_path'].open('rb') as source:
            while block := source.read(4 * 1024 * 1024):
                if self.stopped.is_set():
                    raise LocalError('Local worker service stopped during model verification')
                digest.update(block)
        if digest.hexdigest() != manifest['model_sha256']:
            raise LocalError('Local model SHA-256 verification failed')
        self.model = {key: manifest[key] for key in ('model_name', 'quantization', 'model_repo', 'model_revision', 'provenance_repo')}
        self.model.update(name=manifest['model_name'], repo=manifest['model_repo'], revision=manifest['model_revision'],
                          context_per_worker=context, parallel=parallel, threads=threads, threads_batch=threads_batch,
                          sampling=self.sampling.copy(), chat_template_kwargs=self.chat_template_kwargs.copy(),
                          backend='llama-cpu')
        self.context = context
        self.key = uuid.uuid4().hex + uuid.uuid4().hex
        key_path = self.state / 'engine.key'
        with os.fdopen(_private_file(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), 'w') as keyfile:
            keyfile.write(self.key + '\n')
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            self.port = reserve.getsockname()[1]
        command = [str(paths['server_path']), '--model', str(paths['model_path']), '--host', '127.0.0.1',
                   '--port', str(self.port), '--api-key-file', str(key_path), '--parallel', str(parallel),
                   '--ctx-size', str(context * parallel), '--threads', str(threads), '--threads-batch', str(threads_batch), '--no-webui',
                   '--no-context-shift', '--log-verbosity', '1']
        if self.chat_template_kwargs:
            command.append('--jinja')
        self.log = os.fdopen(_private_file(self.state / 'engine.log', os.O_WRONLY | os.O_CREAT | os.O_TRUNC), 'wb')
        if self.stopped.is_set():
            raise LocalError('Local worker service stopped')
        # The single-threaded helper sets Linux parent-death SIGKILL before exec.
        # The loader thread remains alive to supervise this engine for its lifetime.
        command = [sys.executable, str(Path(__file__).resolve()), '--engine-parent', str(os.getpid()), '--engine-exec', *command]
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
                                        env=_environment(), cwd=ROOT, start_new_session=True)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline = time.monotonic() + 120
        while not self.stopped.wait(.15):
            if self.process.poll() is not None:
                raise LocalError('Local model server stopped during startup; inspect private engine.log')
            try:
                request = urllib.request.Request(f'http://127.0.0.1:{self.port}/health', headers={'Authorization': 'Bearer ' + self.key})
                with opener.open(request, timeout=.5) as response:
                    if response.status == 200:
                        return self.model
            except (OSError, urllib.error.URLError):
                pass
            if time.monotonic() >= deadline:
                raise LocalError('Local model server startup timed out; inspect private engine.log')
        raise LocalError('Local worker service stopped')

    def run(self, task, role, max_tokens, cancelled, register):
        class Connection(http.client.HTTPConnection):
            def connect(self):
                if cancelled.is_set():
                    raise LocalError('Local worker cancelled')
                super().connect()
                self._local_socket = self.sock
                if cancelled.is_set():
                    _interrupt(self)
                    raise LocalError('Local worker cancelled')
        class Handler(urllib.request.HTTPHandler):
            def http_open(self, request):
                def connection(host, **kwargs):
                    result = Connection(host, **kwargs)
                    register(result)
                    if cancelled.is_set():
                        raise LocalError('Local worker cancelled')
                    return result
                return self.do_open(connection, request)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Handler())
        system = ('You are a local ' + role + ' assisting the user. Complete only the supplied task. '
                  'Return concise plain text. You have no tools, shell, filesystem, network, or delegation access. '
                  'Do not claim to execute actions or verify facts you have not been given.')
        payload = {'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': task}],
                   'max_tokens': max_tokens, 'stream': True, 'stream_options': {'include_usage': True},
                   'cache_prompt': True, **self.sampling}
        template_request = {'messages': payload['messages'], 'add_generation_prompt': True}
        if self.chat_template_kwargs:
            # The context check and actual generation must render the same prompt.
            template_options = {'chat_template_kwargs': self.chat_template_kwargs.copy(), 'reasoning_format': 'deepseek'}
            template_request.update(template_options)
            payload.update(template_options)
        def json_request(route, data):
            request = urllib.request.Request(f'http://127.0.0.1:{self.port}' + route,
                      data=json.dumps(data).encode(), headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'})
            with opener.open(request, timeout=120) as response:
                content = response.read(131073)
                if len(content) > 131072:
                    raise LocalError('Local model preprocessing returned an oversized response')
                return json.loads(content)
        rendered = json_request('/apply-template', template_request)
        if not isinstance(rendered, dict) or not isinstance(rendered.get('prompt'), str):
            raise LocalError('Local model did not return a usable chat template')
        tokenized = json_request('/tokenize', {'content': rendered['prompt'], 'add_special': True, 'parse_special': True})
        if not isinstance(tokenized, dict) or not isinstance(tokenized.get('tokens'), list):
            raise LocalError('Local model did not return a usable prompt token count')
        if len(tokenized['tokens']) + max_tokens > self.context:
            raise LocalError('Task exceeds the local model context; shorten the task or reduce max_tokens')
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}/v1/chat/completions',
                   data=json.dumps(payload).encode(), headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'})
        pieces, size, usage, truncated, finished, token_limited = [], 0, {}, False, False, False
        deadline = time.monotonic() + 120
        try:
            with opener.open(request, timeout=120) as response:
                while not cancelled.is_set():
                    if time.monotonic() >= deadline:
                        raise LocalError('Local worker exceeded its 120-second time limit')
                    line = response.readline(LIMITS['result_bytes'] + 1)
                    if not line:
                        break
                    if len(line) > LIMITS['result_bytes']:
                        raise LocalError('Local model returned an oversized response frame')
                    if not line.startswith(b'data:'):
                        continue
                    data = line[5:].strip()
                    if data == b'[DONE]':
                        finished = True
                        break
                    event = json.loads(data)
                    if event.get('usage'):
                        usage = event['usage']
                    for choice in event.get('choices', []):
                        token_limited |= choice.get('finish_reason') == 'length'
                        value = choice.get('delta', {}).get('content') or ''
                        value, clipped = _bounded_text(value, LIMITS['result_bytes'] - size)
                        pieces.append(value)
                        size += len(value.encode())
                        truncated |= clipped
                    if truncated:
                        break
        except urllib.error.HTTPError as error:
            detail = error.read(2048).decode(errors='replace')
            if error.code == 400 and any(word in detail.lower() for word in ('context', 'token', 'prompt')):
                raise LocalError('Task exceeds the local model context; shorten the task or reduce max_tokens') from error
            raise LocalError(f'Local model request failed (HTTP {error.code}): ' + detail[:300]) from error
        if not finished and not truncated and not cancelled.is_set():
            raise LocalError('Local model stream ended before completion; task was not replayed')
        result = ''.join(pieces)
        if not result.strip() and not cancelled.is_set():
            raise LocalError('Local model returned no final answer text within its token budget; shorten the task')
        return result, usage, truncated or token_limited

    def is_alive(self):
        return self.process is not None and self.process.poll() is None and not self.stopped.is_set()

    def close(self):
        self.stopped.set()
        process = self.process
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=1)
            except ProcessLookupError:
                pass
        if self.log:
            self.log.close()
        (self.state / 'engine.key').unlink(missing_ok=True)


def selected_engine(state):
    """Select an explicit backend; never substitute CPU for a failed NPU."""
    try:
        profile = json.loads(MANIFEST.read_text())
    except (OSError, ValueError):
        # Preserve the existing loader's clear missing/invalid-profile error.
        return LlamaEngine(state)
    backend = profile.get('backend') if isinstance(profile, dict) else None
    if backend is None:
        return LlamaEngine(state)
    if backend == 'litert-npu':
        from npu_runtime import LiteRTEngine
        return LiteRTEngine(state, manifest_path=MANIFEST)
    raise LocalError('Unsupported local model backend: ' + str(backend))


class LocalRuntime:
    """One scheduler and one model engine, independent of frontend sessions."""
    def __init__(self, state, engine_factory=None):
        self.state = _state(state)
        self.condition = threading.Condition(threading.RLock())
        self.db = sqlite3.connect(self.state / 'jobs.sqlite3', check_same_thread=False)
        (self.state / 'jobs.sqlite3').chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, owner TEXT NOT NULL, task TEXT NOT NULL,
            role TEXT NOT NULL, max_tokens INTEGER NOT NULL, state TEXT NOT NULL, created REAL NOT NULL,
            started REAL, finished REAL, result TEXT NOT NULL DEFAULT '', usage TEXT NOT NULL DEFAULT '{}',
            result_truncated INTEGER NOT NULL DEFAULT 0, error TEXT);''')
        with self.db:
            self.db.execute("UPDATE jobs SET state='interrupted',finished=?,error='Local service restarted; task was not replayed' WHERE state IN ('queued','running')", (time.time(),))
        self.engine = (engine_factory or selected_engine)(self.state)
        self.worker_capacity = LIMITS['active']
        self.ready = False
        self.error = None
        self.stopping = False
        self.active = {}
        self.threads = []
        self.loader = threading.Thread(target=self._load, name='local-model-loader', daemon=True)
        self.loader.start()

    def _load(self):
        try:
            self.engine.start()
            with self.condition:
                if self.stopping:
                    return
                model = self.engine.model or {}
                self.worker_capacity = _integer(model.get('parallel', LIMITS['active']),
                                                1, LIMITS['active'], 'parallel')
                self.ready = True
                for number in range(self.worker_capacity):
                    worker = threading.Thread(target=self._work, name=f'local-worker-{number}', daemon=True)
                    self.threads.append(worker)
                    worker.start()
                self.condition.notify_all()
            while True:
                with self.condition:
                    if self.stopping:
                        return
                    if not self.engine.is_alive():
                        raise LocalError('Local model server stopped; stop and start the service explicitly to recover')
                    self.condition.wait(.25)
        except Exception as error:
            with self.condition, self.db:
                self.ready = False
                self.error = str(error)[:500]
                self.db.execute("UPDATE jobs SET state='failed',finished=?,error=? WHERE state IN ('queued','running')", (time.time(), self.error))
                handles = list(self.active.values())
                for handle in handles:
                    handle['cancel'].set()
                self.condition.notify_all()
            for handle in handles:
                _interrupt(handle.get('connection'))
            self.engine.close()

    def status(self):
        with self.condition:
            queued = self.db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]
            limits = dict(LIMITS, active=self.worker_capacity)
            model = self.engine.model or {}
            limits['max_tokens'] = model.get('max_output_tokens', LIMITS['max_tokens'])
            return {'running': not self.stopping, 'ready': self.ready and not self.stopping,
                    'model': self.engine.model, 'active': len(self.active), 'queued': queued,
                    'limits': limits, 'error': self.error, 'daemon_pid': os.getpid(),
                    'engine_pid': getattr(getattr(self.engine, 'process', None), 'pid', None)}

    @staticmethod
    def _job(row, read=False, limit=4000):
        if row is None:
            raise LocalError('Unknown local job for this conversation')
        result = {key: row[key] for key in ('id', 'owner', 'role', 'max_tokens', 'state', 'created', 'started', 'finished', 'error')}
        result['status'] = row['state']
        result['result_truncated'] = bool(row['result_truncated'])
        if read:
            result['result'], clipped = _bounded_text(row['result'], limit)
            result['result_truncated'] |= clipped
            result['result_bytes'] = len(row['result'].encode())
            result['usage'] = json.loads(row['usage'])
        result['truncated'] = result['result_truncated']
        return result

    def submit(self, owner, task, max_tokens=512, role='assistant'):
        _owner(owner)
        model = self.engine.model or {}
        _integer(max_tokens, 1, model.get('max_output_tokens', LIMITS['max_tokens']), 'max_tokens')
        if not isinstance(task, str) or not task.strip() or len(task) > LIMITS['task_chars'] or '\0' in task:
            raise LocalError('Local task must contain 1–6000 characters of text')
        if not isinstance(role, str) or not re.fullmatch(r'[A-Za-z0-9 _-]{1,40}', role):
            raise LocalError('Local role must be 1–40 letters, numbers, spaces, underscores or hyphens')
        with self.condition, self.db:
            if self.stopping or self.error:
                raise LocalError(self.error or 'Local worker service is stopping')
            if self.db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0] >= LIMITS['queued']:
                raise LocalError('Local worker queue is full (8 waiting jobs); read or cancel existing jobs first')
            ident = uuid.uuid4().hex
            self.db.execute('INSERT INTO jobs(id,owner,task,role,max_tokens,state,created) VALUES(?,?,?,?,?,?,?)',
                            (ident, owner, task, role, max_tokens, 'queued', time.time()))
            row = self.db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            self.condition.notify_all()
            return self._job(row)

    def jobs(self, owner):
        _owner(owner)
        with self.condition:
            return [self._job(row) for row in self.db.execute('SELECT * FROM jobs WHERE owner=? ORDER BY created DESC LIMIT 100', (owner,))]

    def read(self, owner, job_id, wait=0, limit=4000):
        _owner(owner)
        if not isinstance(job_id, str) or not re.fullmatch('[0-9a-f]{32}', job_id):
            raise LocalError('Invalid local job ID')
        if type(wait) not in (int, float) or not 0 <= wait <= 120:
            raise LocalError('wait must be between 0 and 120 seconds')
        _integer(limit, 1, LIMITS['result_bytes'], 'limit')
        deadline = time.monotonic() + wait
        with self.condition:
            while True:
                row = self.db.execute('SELECT * FROM jobs WHERE owner=? AND id=?', (owner, job_id)).fetchone()
                if row is None or row['state'] in TERMINAL or time.monotonic() >= deadline:
                    return self._job(row, True, limit)
                self.condition.wait(min(.25, deadline - time.monotonic()))

    def cancel(self, owner, job_id=None):
        _owner(owner)
        if job_id is not None and (not isinstance(job_id, str) or not re.fullmatch('[0-9a-f]{32}', job_id)):
            raise LocalError('Invalid local job ID')
        connections = []
        with self.condition, self.db:
            rows = self.db.execute("SELECT id FROM jobs WHERE owner=? AND state IN ('queued','running')" + (' AND id=?' if job_id else ''),
                                   (owner, job_id) if job_id else (owner,)).fetchall()
            for row in rows:
                self.db.execute("UPDATE jobs SET state='cancelled',finished=?,error='Cancelled explicitly' WHERE id=?", (time.time(), row['id']))
                handle = self.active.get(row['id'])
                if handle:
                    handle['cancel'].set()
                    connections.append(handle.get('connection'))
            self.condition.notify_all()
        for connection in connections:
            _interrupt(connection)
        return {'cancelled': len(rows)}

    def _work(self):
        while True:
            with self.condition:
                while not self.stopping and not self.error:
                    row = self.db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
                    if row:
                        break
                    self.condition.wait()
                if self.stopping or self.error:
                    return
                ident = row['id']
                handle = {'cancel': threading.Event(), 'connection': None}
                self.active[ident] = handle
                with self.db:
                    self.db.execute("UPDATE jobs SET state='running',started=? WHERE id=?", (time.time(), ident))
            def register(connection):
                with self.condition:
                    handle['connection'] = connection
                    if handle['cancel'].is_set():
                        _interrupt(connection)
            result, usage, clipped, error = '', {}, False, None
            timer = threading.Timer(120, lambda: self._timeout(ident, handle))
            timer.daemon = True
            timer.start()
            try:
                result, usage, clipped = self.engine.run(row['task'], row['role'], row['max_tokens'], handle['cancel'], register)
                result, bounded = _bounded_text(result, LIMITS['result_bytes'])
                clipped |= bounded
                if not isinstance(usage, dict) or len(json.dumps(usage)) > 4096:
                    usage = {}
            except Exception as caught:
                error = str(caught)[:500]
            finally:
                timer.cancel()
                _interrupt(handle.get('connection'))
                with self.condition, self.db:
                    self.db.execute("UPDATE jobs SET state=?,finished=?,result=?,usage=?,result_truncated=?,error=? WHERE id=? AND state='running'",
                                    ('failed' if error else 'completed', time.time(), result, json.dumps(usage), int(clipped), error, ident))
                    self.active.pop(ident, None)
                    self.condition.notify_all()

    def _timeout(self, ident, handle):
        with self.condition, self.db:
            if self.active.get(ident) is not handle:
                return
            handle['cancel'].set()
            self.db.execute("UPDATE jobs SET state='failed',finished=?,error='Local worker exceeded its 120-second time limit' WHERE id=? AND state='running'", (time.time(), ident))
            connection = handle.get('connection')
            self.condition.notify_all()
        _interrupt(connection)

    def close(self):
        with self.condition, self.db:
            self.stopping = True
            self.ready = False
            self.db.execute("UPDATE jobs SET state='interrupted',finished=?,error='Local service stopped; task was not replayed' WHERE state IN ('queued','running')", (time.time(),))
            handles = list(self.active.values())
            for handle in handles:
                handle['cancel'].set()
            self.condition.notify_all()
        for handle in handles:
            _interrupt(handle.get('connection'))
        self.engine.close()
        self.loader.join(timeout=4)
        for worker in self.threads:
            worker.join(timeout=2)
        # Never close sqlite beneath a late worker; process exit closes it safely.
        if not self.loader.is_alive() and not any(worker.is_alive() for worker in self.threads):
            self.db.close()


def _dispatch(runtime, request):
    if not isinstance(request, dict) or not isinstance(request.get('command'), str):
        raise LocalError('Expected a local worker command object')
    command = request['command']
    if command.startswith('assistant_'):
        methods = {'create': {'owner', 'name', 'role'}, 'list': {'owner'},
                   'read': {'owner', 'assistant_id'},
                   'assign': {'owner', 'assistant_id', 'task', 'max_steps', 'max_tokens'},
                   'guide': {'owner', 'assistant_id', 'text'},
                   'pause': {'owner', 'assistant_id'}, 'resume': {'owner', 'assistant_id'},
                   'cancel': {'owner', 'assistant_id'}, 'cancel_owner': {'owner'}}
        method = command[len('assistant_'):]
        if method not in methods or request.keys() - {'command'} - methods[method]:
            raise LocalError('Unknown assistant command or fields')
        coordinator = getattr(runtime, 'assistants', None)
        if coordinator is None:
            raise LocalError('Persistent assistants are not available in this daemon')
        try:
            return getattr(coordinator, method)(**{key: value for key, value in request.items() if key != 'command'})
        except (ValueError, TypeError, RuntimeError) as error:
            raise LocalError(str(error)) from error
    allowed = {'status': set(), 'submit': {'owner', 'task', 'max_tokens', 'role'}, 'jobs': {'owner'},
               'read': {'owner', 'job_id', 'wait', 'limit'}, 'cancel': {'owner', 'job_id'}, 'stop': set()}
    if command not in allowed or request.keys() - {'command'} - allowed[command]:
        raise LocalError('Unknown local worker command or fields')
    if command == 'stop':
        # Publish stopping before acknowledging it, so an immediate start cannot
        # mistake this daemon for a reusable instance while teardown is pending.
        with runtime.condition:
            runtime.stopping = True
            runtime.ready = False
            runtime.condition.notify_all()
        return {'stopping': True}
    try:
        return getattr(runtime, command)(**{key: value for key, value in request.items() if key != 'command'})
    except TypeError as error:
        raise LocalError('Missing or invalid local worker command fields') from error


def serve(state, engine_factory=None):
    if os.getuid() == 0:
        raise LocalError('Run the local worker service as the normal Termux user, outside root')
    os.umask(0o077)
    state = _state(state)
    lock = os.fdopen(_private_file(state / 'daemon.lock', os.O_WRONLY | os.O_CREAT), 'w')
    deadline = time.monotonic() + 15
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            # A preceding stop may have closed its listener while its engine
            # still owns memory and the lock. Wait for that cleanup to finish.
            if LocalClient(state).status()['running']:
                lock.close()
                return
            if time.monotonic() >= deadline:
                lock.close()
                raise LocalError('Previous local worker daemon did not finish stopping within 15 seconds')
            time.sleep(.05)
    socket_path = state / 'control.sock'
    runtime = coordinator = server = None
    socket_owned = False
    previous_signals = {}
    try:
        from local_assistants import AssistantCoordinator
        # Validate/open durable assistant state before starting a model loader.
        # Internal scheduling calls the same validated runtime methods directly;
        # it must not depend on its own control listener during shutdown.
        coordinator = AssistantCoordinator(state / 'assistants', client_factory=lambda: runtime)
        runtime = LocalRuntime(state, engine_factory)
        runtime.assistants = coordinator
        socket_path.unlink(missing_ok=True)
        socket_owned = True
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(120)
                stop_requested = False
                try:
                    if hasattr(socket, 'SO_PEERCRED'):
                        _, uid, _ = struct.unpack('3i', self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                        if uid != os.getuid():
                            raise LocalError('Local worker control is restricted to this account')
                    frame = self.rfile.readline(131073)
                    if len(frame) > 131072 or not frame.endswith(b'\n'):
                        raise LocalError('Local worker command exceeds its frame limit')
                    request = json.loads(frame)
                    result = _dispatch(runtime, request)
                    stop_requested = request['command'] == 'stop'
                    self.wfile.write(json.dumps({'ok': True, 'result': result}).encode() + b'\n')
                    self.wfile.flush()
                except (LocalError, ValueError, OSError) as error:
                    try:
                        self.wfile.write(json.dumps({'ok': False, 'error': str(error)[:500]}).encode() + b'\n')
                    except OSError:
                        pass
                finally:
                    if stop_requested:
                        threading.Thread(target=server.shutdown, daemon=True).start()
        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            request_queue_size = 16
        server = Server(str(socket_path), Handler)
        socket_path.chmod(0o600)
        coordinator.start()
        def stop(*_):
            threading.Thread(target=server.shutdown, daemon=True).start()
        for number in (signal.SIGTERM, signal.SIGINT):
            previous_signals[number] = signal.signal(number, stop)
        server.serve_forever(poll_interval=.1)
    finally:
        # ExitStack attempts every cleanup even if one earlier close fails.
        with ExitStack() as cleanup:
            cleanup.callback(lock.close)
            if socket_owned:
                cleanup.callback(socket_path.unlink, missing_ok=True)
            for number, handler in previous_signals.items():
                cleanup.callback(signal.signal, number, handler)
            if runtime is not None:
                cleanup.callback(runtime.close)
            if server is not None:
                cleanup.callback(server.server_close)
            if coordinator is not None:
                cleanup.callback(coordinator.close)


class LocalClient:
    def __init__(self, state_dir=None):
        self.state = Path(state_dir) if state_dir is not None else DEFAULT_STATE

    def assistant_create(self, owner, name, role='assistant'):
        return self._call('assistant_create', owner=owner, name=name, role=role)

    def assistant_list(self, owner):
        return self._call('assistant_list', owner=owner)

    def assistant_read(self, owner, assistant_id):
        return self._call('assistant_read', owner=owner, assistant_id=assistant_id)

    def assistant_assign(self, owner, assistant_id, task, max_steps=2, max_tokens=512):
        return self._call('assistant_assign', owner=owner, assistant_id=assistant_id,
                          task=task, max_steps=max_steps, max_tokens=max_tokens)

    def assistant_guide(self, owner, assistant_id, text):
        return self._call('assistant_guide', owner=owner, assistant_id=assistant_id, text=text)

    def assistant_pause(self, owner, assistant_id):
        return self._call('assistant_pause', owner=owner, assistant_id=assistant_id)

    def assistant_resume(self, owner, assistant_id):
        return self._call('assistant_resume', owner=owner, assistant_id=assistant_id)

    def assistant_cancel(self, owner, assistant_id):
        return self._call('assistant_cancel', owner=owner, assistant_id=assistant_id)

    def assistant_cancel_owner(self, owner):
        return self._call('assistant_cancel_owner', owner=owner)

    def _call(self, command, timeout=2, **params):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(self.state / 'control.sock'))
            if hasattr(socket, 'SO_PEERCRED'):
                _, uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid != os.getuid():
                    raise LocalError('Local worker daemon belongs to another account')
            client.sendall(json.dumps({'command': command, **params}).encode() + b'\n')
            with client.makefile('rb') as stream:
                frame = stream.readline(262145)
            if len(frame) > 262144 or not frame.endswith(b'\n'):
                raise LocalError('Invalid local worker response')
            response = json.loads(frame)
            if not response.get('ok'):
                raise LocalError(response.get('error', 'Local worker request failed'))
            return response['result']

    def status(self):
        try:
            result = self._call('status', timeout=.4)
        except (OSError, ValueError):
            result = {'running': False, 'ready': False, 'model': None, 'active': 0, 'queued': 0, 'limits': LIMITS.copy(), 'error': None}
        from local_service import service_status
        result.update(service_status(self.state))
        return result

    def start(self):
        from local_service import LocalService
        return LocalService(self.state).enable()

    def _start_once(self):
        if os.getuid() == 0:
            raise LocalError('Start local workers from normal Termux, outside root')
        status = self.status()
        if status['running']:
            return status
        state = _state(self.state)
        with os.fdopen(_private_file(state / 'daemon.log', os.O_WRONLY | os.O_CREAT | os.O_APPEND), 'ab') as log:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--daemon', '--state-dir', str(state)],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=_environment(), start_new_session=True)
        # Do not wait for hash verification, model load, or generation.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            time.sleep(.025)
            status = self.status()
            if status['running']:
                return status
        status['starting'] = True
        return status

    def submit(self, owner, task, max_tokens=512, role='assistant'):
        try:
            return self._call('submit', owner=owner, task=task, max_tokens=max_tokens, role=role)
        except OSError as error:
            raise LocalError('Local worker service is not available; start it explicitly first') from error

    def jobs(self, owner):
        return self._call('jobs', owner=owner)

    def read(self, owner, job_id, wait=0, limit=4000):
        if type(wait) not in (int, float) or not 0 <= wait <= 120:
            raise LocalError('wait must be between 0 and 120 seconds')
        return self._call('read', timeout=min(120, max(2, wait + 1)), owner=owner, job_id=job_id, wait=wait, limit=limit)

    def cancel(self, owner, job_id=None):
        return self._call('cancel', owner=owner, job_id=job_id)

    def stop(self):
        from local_service import LocalService
        return LocalService(self.state).disable()

    def _stop_once(self):
        try:
            return self._call('stop')
        except (FileNotFoundError, ConnectionRefusedError):
            return {'stopping': False, 'running': False}


if __name__ == '__main__':
    if len(sys.argv) >= 5 and sys.argv[1] == '--engine-parent' and sys.argv[3] == '--engine-exec':
        import ctypes
        expected_parent = int(sys.argv[2])
        if os.getuid() == 0 or os.getppid() != expected_parent:
            raise SystemExit('Local engine parent or account changed before startup')
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != expected_parent:
            raise SystemExit('Unable to bind local engine lifetime to its daemon')
        os.execv(sys.argv[4], sys.argv[4:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--daemon', action='store_true', required=True)
    parser.add_argument('--state-dir', type=Path, default=DEFAULT_STATE)
    args = parser.parse_args()
    serve(args.state_dir)
