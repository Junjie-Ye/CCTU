import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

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
                self.wfile.write(response)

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
        for thinking in (False, True):
            with self.subTest(thinking=thinking), tempfile.TemporaryDirectory() as tmp:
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
                tool_message = self.requests[1][2]['messages'][-1]
                self.assertEqual(tool_message, {'role': 'tool', 'content': '42', 'tool_call_id': 'call_1'})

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


if __name__ == '__main__':
    unittest.main()
