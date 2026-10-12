"""Offline resident worker tests: fake text engine and private loopback HTTP only."""
import http.server
import fcntl
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from local_runtime import LIMITS, LlamaEngine, LocalClient, LocalError, LocalRuntime, _dispatch, _interrupt, _model_options, selected_engine, serve


def eventually(check, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.01)
    raise AssertionError('Timed out waiting for local worker fixture')


class FakeEngine:
    def __init__(self, state):
        self.model = {'name': 'offline-fixture'}
        self.calls = []
        self.gate = threading.Event()
        self.alive = True
        self.closed = False
    def start(self):
        return self.model
    def is_alive(self):
        return self.alive
    def run(self, task, role, max_tokens, cancelled, register):
        self.calls.append((task, role, max_tokens))
        while not self.gate.wait(.01):
            if cancelled.is_set():
                return '', {}, False
        return task, {'completion_tokens': 3}, False
    def close(self):
        self.closed = True
        self.alive = False
        self.gate.set()


class ModelOptionTests(unittest.TestCase):
    def test_backend_selection_is_explicit_and_does_not_fall_back_from_npu(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / 'profile.json'
            with patch('local_runtime.MANIFEST', manifest):
                manifest.write_text('{}')
                self.assertIsInstance(selected_engine(Path(directory)), LlamaEngine)
                factory = Mock()
                with patch.dict(sys.modules, {'npu_runtime': types.SimpleNamespace(LiteRTEngine=factory)}):
                    manifest.write_text('{"backend":"litert-npu"}')
                    self.assertIs(selected_engine(Path(directory)), factory.return_value)
                    factory.assert_called_once_with(Path(directory), manifest_path=manifest)
                    factory.side_effect = LocalError('NPU unavailable')
                    with self.assertRaisesRegex(LocalError, 'NPU unavailable'):
                        selected_engine(Path(directory))
                manifest.write_text('{"backend":"unknown"}')
                with self.assertRaisesRegex(LocalError, 'Unsupported local model backend'):
                    selected_engine(Path(directory))

    def test_single_slot_engine_queues_second_request_and_reports_own_limit(self):
        class SerialEngine(FakeEngine):
            def __init__(self, state):
                super().__init__(state)
                self.model.update(parallel=1, max_output_tokens=64)
        with tempfile.TemporaryDirectory() as directory:
            runtime = LocalRuntime(Path(directory) / 'state', SerialEngine)
            try:
                eventually(lambda: runtime.ready)
                first = runtime.submit('a', 'first', 64)
                eventually(lambda: runtime.status()['active'] == 1)
                second = runtime.submit('a', 'second', 64)
                self.assertEqual(runtime.status()['queued'], 1)
                self.assertEqual(runtime.status()['limits']['active'], 1)
                self.assertEqual(runtime.status()['limits']['max_tokens'], 64)
                with self.assertRaisesRegex(LocalError, 'max_tokens'):
                    runtime.submit('a', 'too long', 65)
                runtime.engine.gate.set()
                eventually(lambda: all(job['state'] == 'completed' for job in runtime.jobs('a')))
                self.assertEqual([call[0] for call in runtime.engine.calls], ['first', 'second'])
            finally:
                runtime.close()

    def test_family_specific_sampling_preserves_top_k_and_presence_penalty(self):
        sampling = {'temperature': 1.0, 'top_p': 1.0, 'top_k': 20,
                    'min_p': 0.0, 'presence_penalty': 2.0, 'repeat_penalty': 1.0}
        self.assertEqual(_model_options({'sampling': sampling}), (sampling, {}))
        for field, value in [('top_k', True), ('top_k', 1.5), ('top_k', -1),
                             ('top_k', 1001), ('presence_penalty', 2.1),
                             ('presence_penalty', -2.1), ('presence_penalty', float('nan'))]:
            with self.subTest(field=field, value=value), self.assertRaises(LocalError):
                _model_options({'sampling': {field: value}})

    def test_absent_profile_preserves_lfm_sampling(self):
        self.assertEqual(_model_options({}), ({'temperature': .4}, {}))
    def test_minicpm_profile_requires_nonthinking_and_disabled_min_p(self):
        profile = {'provenance_repo': 'huihui-ai/Huihui-MiniCPM5-2B-abliterated',
                   'sampling': {'temperature': 1.0, 'top_p': .95, 'min_p': 0.0, 'repeat_penalty': 1.05},
                   'chat_template_kwargs': {'enable_thinking': False}}
        self.assertEqual(_model_options(profile), (profile['sampling'], profile['chat_template_kwargs']))
        for changes in [{'sampling': {'temperature': 1.0}}, {'sampling': {'min_p': .05}},
                        {'chat_template_kwargs': {}}, {'chat_template_kwargs': {'enable_thinking': True}}]:
            with self.subTest(changes=changes), self.assertRaisesRegex(LocalError, 'MiniCPM5 workers require'):
                _model_options({**profile, **changes})
    def test_profile_rejects_unknown_nonfinite_and_unbounded_options(self):
        for value in [{'sampling': None}, {'sampling': {'endpoint': 'http://other'}},
                      {'sampling': {'temperature': True}}, {'sampling': {'temperature': float('nan')}},
                      {'sampling': {'temperature': float('inf')}}, {'sampling': {'temperature': 2.01}},
                      {'sampling': {'temperature': -.1}}, {'sampling': {'top_p': 0}},
                      {'sampling': {'top_p': 1.1}}, {'sampling': {'min_p': -.1}},
                      {'sampling': {'min_p': 1.1}}, {'sampling': {'repeat_penalty': .9}},
                      {'sampling': {'repeat_penalty': 2.1}}, {'chat_template_kwargs': None},
                      {'chat_template_kwargs': {'enable_thinking': 'false'}},
                      {'chat_template_kwargs': {'enable_thinking': 0}},
                      {'chat_template_kwargs': {'tools': []}}]:
            with self.subTest(value=value), self.assertRaises(LocalError):
                _model_options(value)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'state'
        self.runtime = LocalRuntime(self.path, FakeEngine)
        eventually(lambda: self.runtime.ready)
    def tearDown(self):
        self.runtime.close()
        self.temp.cleanup()
    def test_idle_engine_never_generates_and_status_does_not_submit(self):
        self.assertTrue(self.runtime.status()['ready'])
        self.assertEqual(self.runtime.engine.calls, [])
        self.assertEqual(self.runtime.jobs('conversation'), [])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.path / 'jobs.sqlite3').stat().st_mode & 0o777, 0o600)
    def test_two_active_eight_queued_and_one_engine(self):
        self.runtime.submit('a', 'first')
        self.runtime.submit('b', 'second')
        eventually(lambda: self.runtime.status()['active'] == 2)
        for number in range(8):
            self.runtime.submit('a', f'queued-{number}')
        with self.assertRaisesRegex(LocalError, 'queue is full'):
            self.runtime.submit('a', 'overflow')
        self.assertEqual(self.runtime.status()['active'], 2)
        self.assertEqual(self.runtime.status()['queued'], 8)
        self.assertEqual(len(self.runtime.engine.calls), 2)
        self.runtime.engine.gate.set()
        eventually(lambda: all(job['state'] == 'completed' for owner in ('a', 'b') for job in self.runtime.jobs(owner)))
        self.assertEqual(len(self.runtime.engine.calls), 10)
    def test_results_owner_isolation_usage_and_explicit_truncation(self):
        self.runtime.engine.gate.set()
        job = self.runtime.submit('a', 'é' * 100, max_tokens=64, role='reviewer')
        result = self.runtime.read('a', job['id'], wait=2, limit=11)
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(result['result'], 'é' * 5)
        self.assertTrue(result['truncated'])
        self.assertTrue(result['result_truncated'])
        self.assertEqual(result['result_bytes'], 200)
        self.assertEqual(result['usage']['completion_tokens'], 3)
        self.assertEqual(self.runtime.jobs('b'), [])
        with self.assertRaisesRegex(LocalError, 'Unknown local job'):
            self.runtime.read('b', job['id'])
    def test_cancel_owner_only_stops_running_and_queued_without_replay(self):
        first = self.runtime.submit('a', 'running-a')
        self.runtime.submit('b', 'running-b')
        eventually(lambda: self.runtime.status()['active'] == 2)
        queued = self.runtime.submit('a', 'queued-a')
        result = self.runtime.cancel('a')
        self.assertEqual(result['cancelled'], 2)
        eventually(lambda: self.runtime.status()['active'] == 1)
        self.assertEqual(self.runtime.read('a', first['id'])['state'], 'cancelled')
        self.assertEqual(self.runtime.read('a', queued['id'])['state'], 'cancelled')
        self.assertEqual(self.runtime.jobs('b')[0]['state'], 'running')
        self.assertEqual(len(self.runtime.engine.calls), 2)
    def test_restart_marks_unfinished_interrupted_and_preserves_completed(self):
        self.runtime.engine.gate.set()
        completed = self.runtime.submit('a', 'saved result')
        self.assertEqual(self.runtime.read('a', completed['id'], wait=2)['state'], 'completed')
        stale = self.runtime.submit('a', 'must never replay')
        self.runtime.close()
        with sqlite3.connect(self.path / 'jobs.sqlite3') as db:
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (stale['id'],))
        self.runtime = LocalRuntime(self.path, FakeEngine)
        eventually(lambda: self.runtime.ready)
        self.assertEqual(self.runtime.read('a', stale['id'])['state'], 'interrupted')
        self.assertIn('not replayed', self.runtime.read('a', stale['id'])['error'])
        self.assertEqual(self.runtime.read('a', completed['id'])['result'], 'saved result')
        self.assertEqual(self.runtime.engine.calls, [])
    def test_engine_crash_fails_waiting_and_running_without_recovery_loop(self):
        self.runtime.submit('a', 'first')
        self.runtime.submit('a', 'second')
        eventually(lambda: self.runtime.status()['active'] == 2)
        self.runtime.submit('a', 'queued')
        self.runtime.engine.alive = False
        eventually(lambda: self.runtime.error is not None)
        self.assertFalse(self.runtime.status()['ready'])
        self.assertTrue(all(job['state'] == 'failed' for job in self.runtime.jobs('a')))
        with self.assertRaises(LocalError):
            self.runtime.submit('a', 'do not restart')
        self.assertTrue(self.runtime.engine.closed)
    def test_strict_fields_limits_and_no_tool_execution_surface(self):
        for request in [
            {'command': 'submit', 'owner': 'a', 'task': 'x', 'argv': ['sh']},
            {'command': 'submit', 'owner': 'a', 'task': 'x', 'max_tokens': True},
            {'command': 'submit', 'owner': 'a', 'task': 'x', 'max_tokens': 1025},
            {'command': 'submit', 'owner': 'a', 'task': 'x' * 6001},
            {'command': 'submit', 'owner': '../other', 'task': 'x'},
            {'command': 'status', 'endpoint': 'https://example.invalid'},
            {'command': 'start', 'server_path': '/bin/sh'},
            {'command': 'submit', 'owner': 'a', 'task': 'x', 'role': 'bad\nrole'},
        ]:
            with self.subTest(request=request), self.assertRaises(LocalError):
                _dispatch(self.runtime, request)
        self.assertEqual(self.runtime.engine.calls, [])
    def test_result_storage_is_bounded_even_if_engine_overproduces(self):
        self.runtime.engine.run = lambda *_: ('x' * (LIMITS['result_bytes'] + 100), {}, False)
        job = self.runtime.submit('a', 'small task')
        result = self.runtime.read('a', job['id'], wait=2, limit=LIMITS['result_bytes'])
        self.assertEqual(len(result['result']), LIMITS['result_bytes'])
        self.assertTrue(result['truncated'])
    def test_status_when_absent_is_fast_and_never_starts(self):
        client = LocalClient(self.path / 'absent')
        before = time.monotonic()
        with patch('local_runtime.subprocess.Popen') as spawn:
            self.assertFalse(client.status()['running'])
            spawn.assert_not_called()
        self.assertLess(time.monotonic() - before, .5)
        self.assertFalse((self.path / 'absent').exists())
    def test_stop_treats_stale_socket_as_already_stopped(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(str(self.path / 'control.sock'))
        self.assertEqual(LocalClient(self.path)._stop_once(), {'stopping': False, 'running': False})


class StreamingHTTPTests(unittest.TestCase):
    def setUp(self):
        self.started = threading.Event()
        self.disconnected = threading.Event()
        self.mode = 'stall'
        self.requests = []
        fixture = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fixture.requests.append((self.path, body, self.headers.get('Authorization')))
                if self.path == '/apply-template':
                    value = {'prompt': 'rendered chat'}
                elif self.path == '/tokenize':
                    value = {'tokens': list(range(2048 if fixture.mode == 'oversize' else 10))}
                else:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    if fixture.mode in ('reasoning', 'reasoning_only'):
                        self.wfile.write(b'data: {"choices":[{"delta":{"content":null,"reasoning_content":"internal planning text"}}]}\n\n')
                    if fixture.mode != 'reasoning_only':
                        self.wfile.write(b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n')
                    self.wfile.flush()
                    fixture.started.set()
                    if fixture.mode in ('complete', 'length', 'reasoning', 'reasoning_only'):
                        if fixture.mode == 'reasoning':
                            self.wfile.write(b'data: {"choices":[{"delta":{"content":" world"}}]}\n\n')
                        if fixture.mode == 'length':
                            self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n')
                        self.wfile.write(b'data: {"choices":[],"usage":{"completion_tokens":1}}\n\ndata: [DONE]\n\n')
                        self.wfile.flush()
                        return
                    self.connection.settimeout(3)
                    try:
                        if self.connection.recv(1) == b'':
                            fixture.disconnected.set()
                    except OSError:
                        pass
                    return
                encoded = json.dumps(value).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.temp = tempfile.TemporaryDirectory()
        self.engine = LlamaEngine(Path(self.temp.name))
        self.engine.port = self.server.server_port
        self.engine.key = 'fixture-private-key'
        self.engine.context = 2048
    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()
    def test_cancel_closes_stalled_stream_before_any_further_tokens(self):
        cancel = threading.Event()
        connections, errors = [], []
        def run():
            try:
                self.engine.run('short task', 'assistant', 32, cancel, connections.append)
            except Exception as error:
                errors.append(error)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.assertTrue(self.started.wait(2))
        # urllib clears HTTPConnection.sock after returning its response.
        eventually(lambda: connections[-1].sock is None)
        self.assertIsNotNone(connections[-1]._local_socket)
        cancel.set()
        _interrupt(connections[-1])
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertTrue(self.disconnected.wait(1))
    def test_prompt_context_is_checked_before_generation(self):
        self.mode = 'oversize'
        with self.assertRaisesRegex(LocalError, 'exceeds the local model context'):
            self.engine.run('short task', 'assistant', 32, threading.Event(), lambda _: None)
        self.assertFalse(self.started.is_set())
        self.assertEqual([path for path, _, _ in self.requests], ['/apply-template', '/tokenize'])
    def test_stream_usage_and_loopback_ignore_ambient_proxy_credentials(self):
        self.mode = 'complete'
        with patch.dict(os.environ, {'http_proxy': 'http://127.0.0.1:1', 'HTTP_PROXY': 'http://127.0.0.1:1', 'OPENAI_API_KEY': 'must-not-be-sent'}):
            result, usage, truncated = self.engine.run('short task', 'reviewer', 32, threading.Event(), lambda _: None)
        self.assertEqual(result, 'hello')
        self.assertEqual(usage['completion_tokens'], 1)
        self.assertFalse(truncated)
        self.assertTrue(all(auth == 'Bearer fixture-private-key' for _, _, auth in self.requests))
        payload = self.requests[-1][1]
        self.assertNotIn('tools', payload)
        self.assertNotIn('endpoint', payload)
        self.assertEqual(payload['max_tokens'], 32)
        self.assertEqual(payload['temperature'], .4)
        self.assertNotIn('chat_template_kwargs', payload)
        self.assertNotIn('reasoning_format', payload)
    def test_model_profile_matches_template_preflight_and_generation(self):
        self.mode = 'complete'
        profile = {'provenance_repo': 'huihui-ai/Huihui-MiniCPM5-2B-abliterated',
                   'sampling': {'temperature': 1.0, 'top_p': .95, 'min_p': 0.0},
                   'chat_template_kwargs': {'enable_thinking': False}}
        self.engine.sampling, self.engine.chat_template_kwargs = _model_options(profile)
        self.engine.run('short task', 'reviewer', 32, threading.Event(), lambda _: None)
        preflight, generation = self.requests[0][1], self.requests[-1][1]
        self.assertEqual(preflight['messages'], generation['messages'])
        self.assertEqual(preflight['chat_template_kwargs'], generation['chat_template_kwargs'])
        self.assertIs(generation['chat_template_kwargs']['enable_thinking'], False)
        self.assertEqual(preflight['reasoning_format'], generation['reasoning_format'])
        self.assertEqual(generation['reasoning_format'], 'deepseek')
        for name, value in profile['sampling'].items():
            self.assertEqual(generation[name], value)
    def test_reasoning_is_excluded_but_all_answer_chunks_are_preserved(self):
        self.mode = 'reasoning'
        result, usage, truncated = self.engine.run('short task', 'assistant', 32, threading.Event(), lambda _: None)
        self.assertEqual(result, 'hello world')
        self.assertNotIn('planning', result)
        self.assertEqual(usage['completion_tokens'], 1)
        self.assertFalse(truncated)
    def test_reasoning_only_stream_is_not_reported_as_a_completed_answer(self):
        self.mode = 'reasoning_only'
        with self.assertRaisesRegex(LocalError, 'no final answer text'):
            self.engine.run('short task', 'assistant', 32, threading.Event(), lambda _: None)
    def test_token_budget_truncation_keeps_reading_final_usage(self):
        self.mode = 'length'
        result, usage, truncated = self.engine.run('short task', 'assistant', 1, threading.Event(), lambda _: None)
        self.assertEqual(result, 'hello')
        self.assertTrue(truncated)
        self.assertEqual(usage['completion_tokens'], 1)


@unittest.skipIf(os.getuid() == 0, 'Resident daemon must run as the normal application user')
class ServeCleanupTests(unittest.TestCase):
    def assert_unlocked(self, state):
        with (state / 'daemon.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    def test_coordinator_init_failure_never_starts_model_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch('local_assistants.AssistantCoordinator', side_effect=RuntimeError('fixture state invalid')), \
                 patch('local_runtime.LocalRuntime') as runtime:
                with self.assertRaisesRegex(RuntimeError, 'fixture state invalid'):
                    serve(state, FakeEngine)
                runtime.assert_not_called()
            self.assert_unlocked(state)
    def test_bind_failure_closes_coordinator_and_runtime_even_if_close_raises(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            runtime = Mock()
            coordinator = Mock()
            coordinator.close.side_effect = RuntimeError('fixture close error')
            with patch('local_assistants.AssistantCoordinator', return_value=coordinator), \
                 patch('local_runtime.LocalRuntime', return_value=runtime), \
                 patch('local_runtime.socketserver.ThreadingUnixStreamServer.__init__', side_effect=OSError('fixture bind failure')):
                with self.assertRaisesRegex(RuntimeError, 'fixture close error'):
                    serve(state, FakeEngine)
            coordinator.close.assert_called_once_with()
            runtime.close.assert_called_once_with()
            self.assertFalse((state / 'control.sock').exists())
            self.assert_unlocked(state)
    def test_coordinator_start_failure_closes_bound_socket_and_model(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            runtime = Mock()
            coordinator = Mock()
            coordinator.start.side_effect = RuntimeError('fixture scheduler start failed')
            with patch('local_assistants.AssistantCoordinator', return_value=coordinator), \
                 patch('local_runtime.LocalRuntime', return_value=runtime):
                with self.assertRaisesRegex(RuntimeError, 'fixture scheduler start failed'):
                    serve(state, FakeEngine)
            coordinator.close.assert_called_once_with()
            runtime.close.assert_called_once_with()
            self.assertFalse((state / 'control.sock').exists())
            self.assert_unlocked(state)


@unittest.skipIf(os.getuid() == 0, 'Resident daemon must run as the normal application user')
class DaemonLifecycleTests(unittest.TestCase):
    def test_immediate_stop_start_waits_for_previous_engine_cleanup(self):
        fixture = r'''
import os, sys, time
from pathlib import Path
from local_runtime import serve
class Engine:
    def __init__(self, state):
        self.state = state
        self.model = {'name': 'offline-subprocess-fixture'}
        self.alive = True
    def record(self, event):
        with (self.state / 'lifecycle.log').open('a') as log:
            log.write(str(os.getpid()) + ' ' + event + '\n')
    def start(self):
        self.record('started')
        return self.model
    def is_alive(self):
        return self.alive
    def run(self, task, role, max_tokens, cancelled, register):
        return task, {}, False
    def close(self):
        self.record('closing')
        time.sleep(.7)
        self.alive = False
        self.record('closed')
serve(Path(sys.argv[1]), Engine)
'''
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / 'state'
            client = LocalClient(state)
            processes = []
            real_spawn = subprocess.Popen
            def spawn_fixture(command, **kwargs):
                process = real_spawn([sys.executable, '-c', fixture, str(state)], **kwargs)
                processes.append(process)
                return process
            with patch('local_runtime.subprocess.Popen', side_effect=spawn_fixture):
                try:
                    first = client._start_once()
                    self.assertTrue(first['running'])
                    eventually(lambda: client.status()['ready'])
                    self.assertEqual(client._start_once()['daemon_pid'], first['daemon_pid'])
                    client._stop_once()
                    self.assertFalse(client.status()['running'])
                    second = client._start_once()
                    self.assertTrue(second['running'], second)
                    self.assertNotEqual(second['daemon_pid'], first['daemon_pid'])
                    eventually(lambda: client.status()['ready'])
                    events = (state / 'lifecycle.log').read_text().splitlines()
                    self.assertLess(events.index(str(first['daemon_pid']) + ' closed'),
                                    events.index(str(second['daemon_pid']) + ' started'))
                    job = client.submit('fixture', 'fresh daemon accepts work')
                    self.assertEqual(client.read('fixture', job['id'], wait=2)['result'], 'fresh daemon accepts work')
                finally:
                    client._stop_once()
                    for process in processes:
                        process.wait(timeout=4)
if __name__ == '__main__':
    unittest.main()
