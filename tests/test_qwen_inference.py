import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from threading import Thread
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import httpx
from openai import AuthenticationError
from response_generator import sample_process
from utils.utils import iter_jsonl

from utils.client import client


ROOT = Path(__file__).resolve().parents[1]


class QwenInferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                cls.requests.append((self.path, self.headers['Authorization'], body))
                if body['model'] == 'test/slow':
                    time.sleep(0.5)
                if any(msg['role'] == 'tool' for msg in body['messages']):
                    message = {'role': 'assistant', 'content': '42'}
                    finish_reason = 'stop'
                else:
                    message = {
                        'role': 'assistant', 'content': None,
                        'tool_calls': [{
                            'id': 'call_1', 'type': 'function',
                            'function': {'name': 'lookup', 'arguments': '{}'},
                        }],
                    }
                    finish_reason = 'tool_calls'
                response = json.dumps({
                    'id': 'chatcmpl-test', 'object': 'chat.completion', 'created': 0,
                    'model': body['model'],
                    'choices': [{'index': 0, 'message': message, 'finish_reason': finish_reason}],
                }).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(response)))
                self.end_headers()
                try:
                    self.wfile.write(response)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.base_url = f'http://127.0.0.1:{cls.server.server_port}/v1'
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=30,
        )

    def test_generation_and_evaluation_with_tool_results(self):
        sample = {
            'id': '0', 'messages': [{'role': 'user', 'content': 'Look up the answer.'}],
            'tools': json.dumps([{'type': 'function', 'function': {
                'name': 'lookup', 'description': 'Return the answer.',
                'parameters': {'type': 'object', 'properties': {}, 'required': []},
            }}]),
            'codes': json.dumps({'lookup': 'def lookup():\n    return "42"'}),
            'constraints_list': [], 'unsolved_set': json.dumps({'lookup': ['42']}),
            'data_source': 'Single-Hop',
        }
        modes = ((False, False, False), (True, False, False), (False, True, False),
                 (False, False, True), (False, True, True))
        for thinking, reminders, planning in modes:
            with self.subTest(thinking=thinking, reminders=reminders, planning=planning), \
                    tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                (work / 'input_data.jsonl').write_text(json.dumps(sample) + '\n', encoding='utf-8')
                output = work / 'output'
                args = [
                    'response_generator.py', '--model', 'Qwen3.8-27B',
                    '--base_url', self.base_url, '--input_dir', str(work),
                    '--output_dir', str(output), '--repeat', '1',
                    '--max_workers', '1', '--max_retries', '1',
                ]
                if thinking:
                    args += ['--thinking', '--served_model', 'custom/qwen', '--api_key', 'test-key']
                if reminders:
                    args += ['--constraint_reminders']
                if planning:
                    args += ['--tool_planning']
                self.requests.clear()
                generated = self.run_script(*args)
                self.assertEqual(generated.returncode, 0, generated.stderr)
                self.assertEqual(len(self.requests), 2)
                for path, auth, body in self.requests:
                    self.assertEqual(path, '/v1/chat/completions')
                    self.assertEqual(auth, 'Bearer test-key' if thinking else 'Bearer EMPTY')
                    self.assertEqual(body['model'], 'custom/qwen' if thinking else 'Qwen3.8-27B')
                    self.assertEqual(body['tools'], json.loads(sample['tools']))
                    self.assertEqual(body['chat_template_kwargs'], {'enable_thinking': thinking})
                    reminder_count = sum((m.get('content') or '').startswith('[Current constraint reminder]')
                                         for m in body['messages'])
                    self.assertEqual(reminder_count, int(reminders))
                    plan_count = sum('[Tool-call planning preview]' in (m.get('content') or '')
                                     for m in body['messages'])
                    self.assertEqual(plan_count, int(planning))
                tool_message = next(m for m in self.requests[1][2]['messages'] if m['role'] == 'tool')
                self.assertEqual(tool_message, {'role': 'tool', 'content': '42', 'tool_call_id': 'call_1'})
                saved = json.loads((output / 'response.jsonl').read_text(encoding='utf-8'))
                self.assertEqual(saved.get('constraint_reminders', False), reminders)
                self.assertEqual(saved.get('tool_planning', False), planning)

                scored = self.run_script(
                    'evaluation.py', '--input_dir', str(work), '--repeat', '1',
                    '--input_response_data', str(output / 'response.jsonl'),
                    '--output_file', str(output / 'eval_result.json'),
                )
                self.assertEqual(scored.returncode, 0, scored.stderr)
                scores = json.loads((output / 'eval_result.json').read_text(encoding='utf-8'))
                self.assertTrue(scores['Overall']['SR'].startswith('100.00'))
                self.assertTrue(scores['Overall']['PSR'].startswith('100.00'))

                # Restarting generation must not send requests for saved samples.
                resumed = self.run_script(*args)
                self.assertEqual(resumed.returncode, 0, resumed.stderr)
                self.assertEqual(len(self.requests), 2)

    def test_missing_endpoint_fails_before_loading_dataset(self):
        result = self.run_script(
            'response_generator.py', '--model', 'Qwen3.8-27B', '--output_dir', 'unused',
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn('--base_url is required', result.stderr)

    def test_served_model_cannot_silently_change_a_gateway_model(self):
        with self.assertRaisesRegex(ValueError, '--served_model'):
            client('Qwen3.5-Plus', None, None, served_model='custom/qwen')

    def test_existing_qwen_gateway_request_is_preserved(self):
        gateway = client('Qwen3.5-Plus', 'test-user', 'test-key', self.base_url, thinking=True)
        try:
            gateway.chat([{'role': 'user', 'content': 'test'}], tools=[])
        finally:
            gateway.client.close()
        _, auth, body = self.requests[-1]
        self.assertEqual(auth, 'Bearer test-user:test-key')
        self.assertEqual(body['model'], 'api_ali_qwen3.5-plus')
        self.assertTrue(body['enable_thinking'])
        self.assertNotIn('chat_template_kwargs', body)

    def test_request_timeout_is_honored(self):
        from openai import APITimeoutError
        inference = client('Qwen3.8-27B', None, None, self.base_url,
                           served_model='test/slow', request_timeout=0.1)
        inference.client.max_retries = 0
        try:
            with self.assertRaises(APITimeoutError):
                inference.chat([{'role': 'user', 'content': 'test'}], tools=[])
        finally:
            inference.client.close()

    def test_empty_responses_exhaust_retries(self):
        sample = {'id': '0_0', 'messages': [], 'tools': '[]', 'constraints_list': []}
        api = unittest.mock.Mock()
        api.chat.return_value = {'choices': []}
        args = SimpleNamespace(client=api, input_dir='data', max_retries=2, verbose=True)
        with patch('response_generator.time.sleep'), patch('response_generator.tqdm.write'):
            self.assertEqual(sample_process(sample, args), ('0_0', None))
        self.assertEqual(api.chat.call_count, 2)

    def test_authentication_errors_are_not_retried(self):
        sample = {'id': '0_0', 'messages': [], 'tools': '[]', 'constraints_list': []}
        api = unittest.mock.Mock()
        api.chat.side_effect = AuthenticationError(
            'Invalid key', response=httpx.Response(401, request=httpx.Request('POST', self.base_url)),
            body=None,
        )
        args = SimpleNamespace(client=api, input_dir='data', max_retries=15, verbose=False)
        with self.assertRaisesRegex(RuntimeError, 'HTTP 401'):
            sample_process(sample, args)
        self.assertEqual(api.chat.call_count, 1)

    def test_mixed_legacy_and_utf8_responses_are_read_without_modification(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'response.jsonl'
            rows = [{'id': '0_0', 'content': 'caf\u00e9'}, {'id': '1_0', 'content': '\u6771\u4eac'}]
            data = (json.dumps(rows[0], ensure_ascii=False) + '\n').encode('cp1252')
            data += (json.dumps(rows[1], ensure_ascii=False) + '\n').encode('utf-8')
            path.write_bytes(data)
            with self.assertWarnsRegex(UserWarning, 'legacy cp1252'):
                self.assertEqual(list(iter_jsonl(path, fallback_encoding='cp1252')), rows)
            self.assertEqual(path.read_bytes(), data)


if __name__ == '__main__':
    unittest.main()
