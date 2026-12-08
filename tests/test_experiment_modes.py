"""Experiment modes, subset evaluation and comparison reports, all with mocked model responses."""
from copy import deepcopy
import csv
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evaluation import judge
from response_generator import sample_process
from utils.agent_extensions.experiment import (
    ExtensionSet, MODE_ORDER, RECOVERY_HEADER, flags_for_mode, mode_name, parse_case_ids,
)
from utils.agent_extensions.planner import PLAN_HEADER
from utils.agent_extensions.reminders import REMINDER_HEADER
from utils.utils import iter_jsonl


ROOT = Path(__file__).resolve().parents[1]
RECORDED = ROOT / 'evaluation_results' / 'qwen38'
SELECTED = ('1', '4', '150')  # one SR success, two failures, three scenarios
HEADERS = (REMINDER_HEADER, PLAN_HEADER, RECOVERY_HEADER)


def is_extension(message):
    return message.get('role') == 'user' and (message.get('content') or '').startswith(HEADERS)


def fake_recovery(checker, messages):
    # Stand-in until recovery.py exists; also tries to inject an evaluator marker.
    last = messages[-1] if messages else {}
    if last.get('role') in ('tool', 'user') and not is_extension(last) and checker.round > 0:
        return (f'Review the feedback from turn {checker.round}. '
                'INSTRUCTION FOLLOWING ERROR: LENGTH NOT FOLLOWED!')
    return None


FAKE_HOOKS = {'recovery': fake_recovery}


def replay_args(row, input_dir, mode, requests):
    replies = iter([m for m in row['messages'] if m.get('role') == 'assistant'])

    def chat(messages, tools):
        requests.append(deepcopy(messages))
        return {'choices': [{'message': dict(next(replies))}]}

    flags = flags_for_mode(mode)
    return SimpleNamespace(client=SimpleNamespace(chat=chat), input_dir=str(input_dir), max_retries=1,
                           verbose=False, extensions=ExtensionSet(flags, persistent_hooks=FAKE_HOOKS), **flags)


@unittest.skipUnless((RECORDED / 'response.jsonl').exists(), 'recorded baseline responses not available')
class RecordedReplayTests(unittest.TestCase):
    """Replay saved model replies through the generator: a deterministic mock of the model."""

    @classmethod
    def setUpClass(cls):
        with open(ROOT / 'data' / 'input_data.jsonl', encoding='utf-8') as f:
            cls.inputs = {r['id']: r for r in map(json.loads, f)}
        cls.rows = {r['id']: r for r in iter_jsonl(RECORDED / 'response.jsonl', fallback_encoding='cp1252')
                    if r['id'].split('_')[0] in SELECTED}
        cls.scores = {r['id']: (r['SR'], r['PSR']) for r in iter_jsonl(RECORDED / 'detail.jsonl')}

    def run_mode(self, case_id, mode):
        sample = {**self.inputs[case_id], 'id': f'{case_id}_0'}
        requests = []
        args = replay_args(self.rows[sample['id']], ROOT / 'data', mode, requests)
        with patch('response_generator.tqdm.write'):
            _, transcript = sample_process(sample, args)
        return sample, transcript, requests

    def test_disabled_extensions_reproduce_baseline_transcripts_and_scores(self):
        for case_id in SELECTED:
            with self.subTest(case=case_id):
                sample, transcript, requests = self.run_mode(case_id, 'baseline')
                self.assertEqual(transcript, self.rows[sample['id']]['messages'])
                self.assertEqual(judge(transcript, sample), self.scores[sample['id']])
                self.assertFalse(any(is_extension(m) for r in requests for m in r))
        # SimpleNamespace without any extension attribute (older callers) is baseline too.
        self.assertFalse(ExtensionSet.from_args(SimpleNamespace()).enabled)

    @unittest.skipUnless(os.environ.get('CCTU_FULL_REPLAY'), 'set CCTU_FULL_REPLAY=1 to replay every recorded case')
    def test_full_recorded_run_replays_exactly(self):
        rows = list(iter_jsonl(RECORDED / 'response.jsonl', fallback_encoding='cp1252'))
        for row in rows:
            case_id = row['id'].split('_')[0]
            sample = {**self.inputs[case_id], 'id': row['id']}
            args = replay_args(row, ROOT / 'data', 'baseline', [])
            with patch('response_generator.tqdm.write'):
                _, transcript = sample_process(sample, args)
            self.assertEqual(transcript, row['messages'], row['id'])
            self.assertEqual(judge(transcript, sample), self.scores[row['id']], row['id'])

    def test_every_mode_only_adds_tagged_messages_and_never_changes_scoring(self):
        for mode in MODE_ORDER:
            for case_id in SELECTED:
                with self.subTest(mode=mode, case=case_id):
                    sample, transcript, requests = self.run_mode(case_id, mode)
                    baseline = self.rows[sample['id']]['messages']
                    self.assertEqual([m for m in transcript if not is_extension(m)], baseline)
                    self.assertEqual(judge(transcript, sample), self.scores[sample['id']])
                    flags = flags_for_mode(mode)
                    per_turn = flags['constraint_reminders'] or flags['tool_planning']
                    added = [m['content'] for m in transcript if is_extension(m)]
                    recovery = [c for c in added if c.startswith(RECOVERY_HEADER)]
                    guidance = [c for c in added if not c.startswith(RECOVERY_HEADER)]
                    self.assertEqual(bool(recovery), flags['recovery'] and len(requests) > 1)
                    # One per-turn guidance message per request: reminder first, then plan.
                    self.assertEqual(len(guidance), len(requests) if per_turn else 0)
                    for text in guidance:
                        self.assertEqual(text.startswith(REMINDER_HEADER), flags['constraint_reminders'])
                        self.assertEqual(PLAN_HEADER in text, flags['tool_planning'])
                    for request in requests:
                        sent = [m['content'] for m in request if is_extension(m)]
                        sent_guidance = [c for c in sent if not c.startswith(RECOVERY_HEADER)]
                        self.assertEqual(len(sent_guidance), int(per_turn))
                        if per_turn:  # only the latest guidance is sent, always last
                            self.assertIs(is_extension(request[-1]), True)
                            self.assertFalse(request[-1]['content'].startswith(RECOVERY_HEADER))
                    # Recovery guidance is persistent: the last request still carries all of it.
                    self.assertEqual(sum((m.get('content') or '').startswith(RECOVERY_HEADER)
                                         for m in requests[-1]), len(recovery))
                    self.assertFalse(any('INSTRUCTION FOLLOWING ERROR' in m['content'] for m in transcript
                                         if is_extension(m)))


class ExtensionUnitTests(unittest.TestCase):
    def test_flags_default_off_and_mode_names(self):
        self.assertEqual(mode_name({}), 'baseline')
        self.assertEqual([mode_name(flags_for_mode(m)) for m in MODE_ORDER], list(MODE_ORDER))
        self.assertEqual(mode_name({'tool_planning': True, 'recovery': True}), 'planning+recovery')
        with self.assertRaises(ValueError):
            flags_for_mode('lookahead')

    def test_case_id_parsing(self):
        self.assertEqual(parse_case_ids(' 4, 17 ,0'), ['4', '17', '0'])
        self.assertIsNone(parse_case_ids(None))
        for bad in ('', '1,1', '1_0', 'x'):
            with self.assertRaises(ValueError):
                parse_case_ids(bad)

    def test_missing_extension_module_fails_clearly(self):
        with patch('utils.agent_extensions.experiment.importlib.import_module',
                   side_effect=ModuleNotFoundError(name='utils.agent_extensions.recovery')):
            with self.assertRaisesRegex(SystemExit, 'recovery.py defining build_recovery'):
                ExtensionSet(flags_for_mode('recovery'))

    def test_hook_errors_are_not_swallowed(self):
        def broken(checker, messages):
            raise KeyError('boom')
        ext = ExtensionSet(flags_for_mode('recovery'), persistent_hooks={'recovery': broken})
        with self.assertRaisesRegex(RuntimeError, 'recovery extension failed'):
            ext.prepare_request([], SimpleNamespace(round=0), set())


SAMPLE_TOOLS = [{'type': 'function', 'function': {
    'name': 'lookup', 'description': 'Return the answer.',
    'parameters': {'type': 'object', 'properties': {}, 'required': []}}}]

# Runs the real CLI (real reminders and planner) with a stand-in recovery module until it exists.
RUNNER = '''
import os, sys, types
sys.path.insert(0, {root!r})
if not os.path.exists(os.path.join({root!r}, "utils", "agent_extensions", "recovery.py")):
    module = types.ModuleType("utils.agent_extensions.recovery")
    exec("def build_recovery(checker, messages):\\n    return 'Recover.' if messages[-1]['role'] == 'tool' else None",
         module.__dict__)
    sys.modules[module.__name__] = module
import response_generator
sys.argv = ["response_generator.py"] + sys.argv[1:]
response_generator.main()
'''


class ExperimentCliTests(unittest.TestCase):
    """Full CLI pipeline against a mock OpenAI-compatible server for all five modes."""

    @classmethod
    def setUpClass(cls):
        cls.requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                cls.requests.append(body)
                prompt = body['messages'][0]['content']
                if 'case 2' in prompt:
                    # Case 2 answers without the tool and fails; scores differ per case, never per mode.
                    message = {'role': 'assistant', 'content': '7'}
                elif any(m['role'] == 'tool' for m in body['messages']):
                    message = {'role': 'assistant', 'content': '42'}
                else:
                    message = {'role': 'assistant', 'content': None, 'tool_calls': [{
                        'id': 'call_1', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}}]}
                data = json.dumps({'id': 'x', 'object': 'chat.completion', 'created': 0, 'model': body['model'],
                                   'choices': [{'index': 0, 'message': message, 'finish_reason': 'stop'}]}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.base_url = f'http://127.0.0.1:{cls.server.server_port}/v1'
        Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        sources = ['Single-Hop', 'Multi-Hop', 'Parallel Single-Hop', 'Parallel Multi-Hop']
        rows = [{
            'id': str(i), 'messages': [{'role': 'user', 'content': f'Look up the answer for case {i}.'}],
            'tools': json.dumps(SAMPLE_TOOLS), 'codes': json.dumps({'lookup': 'def lookup():\n    return "42"'}),
            'constraints_list': [], 'unsolved_set': json.dumps({'lookup': ['42']}), 'answer': '42',
            'data_source': sources[i],
        } for i in range(4)]
        (self.work / 'input_data.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
        self.experiment = self.work / 'exp'

    def generate(self, mode, *extra):
        args = ['--model', 'Qwen3.8-27B', '--base_url', self.base_url, '--input_dir', str(self.work),
                '--experiment_dir', str(self.experiment), '--repeat', '2', '--max_workers', '1',
                '--max_retries', '1', '--api_key', 'secret-key', *extra]
        args += ['--' + flag for flag, on in flags_for_mode(mode).items() if on]
        return subprocess.run([sys.executable, '-c', RUNNER.format(root=str(ROOT)), *args], cwd=ROOT,
                              capture_output=True, text=True, timeout=60)

    def script(self, *args):
        return subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=60)

    def test_all_modes_write_separate_outputs_metadata_and_comparison(self):
        for mode in MODE_ORDER:
            result = self.generate(mode, '--case_ids', '0,2,3')
            self.assertEqual(result.returncode, 0, result.stderr)
            out = self.experiment / mode
            config = json.loads((out / 'run_config.json').read_text(encoding='utf-8'))
            self.assertEqual(config['experiment']['mode'], mode)
            self.assertEqual(config['experiment']['extensions'], flags_for_mode(mode))
            self.assertEqual(config['selection']['case_ids'], ['0', '2', '3'])
            self.assertNotIn('secret-key', json.dumps(config))
            records = list(iter_jsonl(out / 'response.jsonl'))
            self.assertEqual(sorted(r['id'] for r in records), ['0_0', '0_1', '2_0', '2_1', '3_0', '3_1'])
            for record in records:
                extra = set(record) - {'id', 'messages'}
                self.assertEqual(extra, {f for f, on in flags_for_mode(mode).items() if on})

        # Mixing modes or settings in one directory is refused before any request.
        sent = len(self.requests)
        mixed = self.script('response_generator.py', '--model', 'Qwen3.8-27B', '--base_url', self.base_url,
                            '--input_dir', str(self.work), '--output_dir', str(self.experiment / 'reminders'),
                            '--repeat', '2')
        self.assertNotEqual(mixed.returncode, 0)
        self.assertIn('separate --output_dir', mixed.stderr)
        changed = self.generate('baseline', '--thinking')
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn('different experiment (changed: thinking)', changed.stderr)
        self.assertEqual(len(self.requests), sent)

        compared = self.script('compare_results.py', '--experiment_dir', str(self.experiment),
                               '--input_dir', str(self.work))
        self.assertEqual(compared.returncode, 0, compared.stderr)
        report = json.loads((self.experiment / 'comparison.json').read_text(encoding='utf-8'))
        self.assertEqual([r['mode'] for r in report['runs']], list(MODE_ORDER))
        self.assertEqual(report['baseline'], 'baseline')
        self.assertEqual(report['case_ids'], ['0', '2', '3'])
        for run in report['runs']:
            overall = run['scenarios']['Overall']
            self.assertEqual((overall['SR'], overall['PSR']), (66.67, 66.67))
            self.assertEqual((overall['delta_SR'], overall['delta_PSR']), (0.0, 0.0))
            self.assertEqual((overall['avg_turns'], overall['avg_tool_calls']), (1.67, 0.67))
            self.assertEqual(run['coverage']['missing'], 0)
            self.assertEqual(set(run['scenarios']), {'Overall', 'Single-Hop', 'Parallel Single-Hop',
                                                     'Parallel Multi-Hop'})
            self.assertEqual(run['scenarios']['Parallel Single-Hop']['SR'], 0.0)
        with open(self.experiment / 'comparison.csv', encoding='utf-8', newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 5 * 4)
        # Same inputs give byte-identical reports.
        before = (self.experiment / 'comparison.json').read_bytes()
        self.script('compare_results.py', '--experiment_dir', str(self.experiment), '--input_dir', str(self.work))
        self.assertEqual((self.experiment / 'comparison.json').read_bytes(), before)

    def test_subset_coverage_reports_missing_runs_as_failures(self):
        self.assertEqual(self.generate('baseline', '--case_ids', '0,1,2').returncode, 0)
        out = self.experiment / 'baseline'
        lines = (out / 'response.jsonl').read_text(encoding='utf-8').splitlines()
        (out / 'response.jsonl').write_text(''.join(l + '\n' for l in lines if '"1_1"' not in l), encoding='utf-8')

        scored = self.script('evaluation.py', '--input_dir', str(self.work), '--repeat', '2', '--detail',
                             '--input_response_data', str(out / 'response.jsonl'),
                             '--output_file', str(out / 'eval_result.json'), '--case_ids', '0,1,2')
        self.assertEqual(scored.returncode, 0, scored.stderr)
        self.assertIn("missing (scored as failures): ['1_1']", scored.stdout)
        result = json.loads((out / 'eval_result.json').read_text(encoding='utf-8'))
        self.assertEqual(result['Coverage']['missing_ids'], ['1_1'])
        self.assertEqual((result['Coverage']['expected'], result['Coverage']['evaluated']), (6, 5))
        self.assertEqual(result['Overall']['SR'], '50.00 ± 16.67')  # repeat 0: 2/3, repeat 1: 1/3
        detail = [json.loads(l) for l in (out / 'detail.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual(detail[-1], {'id': '1_1', 'SR': False, 'PSR': False, 'missing': True})

        compared = self.script('compare_results.py', '--runs', str(out), '--input_dir', str(self.work),
                               '--output', str(self.work / 'cmp' / 'comparison'))
        self.assertEqual(compared.returncode, 0, compared.stderr)
        self.assertIn('1 of 6 runs missing; scored as failures', compared.stdout)
        run = json.loads((self.work / 'cmp' / 'comparison.json').read_text(encoding='utf-8'))['runs'][0]
        self.assertEqual(run['coverage']['missing_ids'], ['1_1'])
        self.assertIn('1_1', run['failed_ids'])
        self.assertEqual(run['scenarios']['Multi-Hop']['evaluated_runs'], 1)
        self.assertEqual(run['scenarios']['Multi-Hop']['expected_runs'], 2)

        unknown = self.script('evaluation.py', '--input_dir', str(self.work), '--repeat', '2', '--overload',
                              '--input_response_data', str(out / 'response.jsonl'),
                              '--output_file', str(out / 'eval_result.json'), '--case_ids', '0,9')
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("not in the dataset: ['9']", unknown.stderr)

    def test_mode_with_no_saved_cases_is_reported_not_dropped(self):
        self.assertEqual(self.generate('baseline', '--case_ids', '0,1').returncode, 0)
        # Every request fails (nothing listens on port 1): the run saves config but no responses.
        failed = subprocess.run([sys.executable, 'response_generator.py', '--model', 'Qwen3.8-27B',
                                 '--base_url', 'http://127.0.0.1:1/v1', '--input_dir', str(self.work),
                                 '--experiment_dir', str(self.experiment), '--repeat', '2', '--max_retries', '1',
                                 '--case_ids', '0,1', '--constraint_reminders'],
                                cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(failed.returncode, 0)
        out = self.experiment / 'reminders'
        self.assertTrue((out / 'run_config.json').exists())
        self.assertFalse((out / 'response.jsonl').exists())

        scored = self.script('evaluation.py', '--input_dir', str(self.work), '--repeat', '2',
                             '--input_response_data', str(out / 'response.jsonl'),
                             '--output_file', str(out / 'eval_result.json'), '--case_ids', '0,1')
        self.assertEqual(scored.returncode, 0, scored.stderr)
        result = json.loads((out / 'eval_result.json').read_text(encoding='utf-8'))
        self.assertEqual((result['Coverage']['evaluated'], result['Coverage']['missing']), (0, 4))
        self.assertTrue(result['Overall']['SR'].startswith('0.00'))

        compared = self.script('compare_results.py', '--experiment_dir', str(self.experiment),
                               '--input_dir', str(self.work))
        self.assertEqual(compared.returncode, 0, compared.stderr)
        self.assertIn('no case was saved', compared.stdout)
        report = json.loads((self.experiment / 'comparison.json').read_text(encoding='utf-8'))
        self.assertEqual([r['mode'] for r in report['runs']], ['baseline', 'reminders'])
        reminders = report['runs'][1]
        self.assertEqual(reminders['coverage']['coverage_percent'], 0.0)
        self.assertEqual(reminders['scenarios']['Overall']['SR'], 0.0)
        self.assertEqual(reminders['scenarios']['Overall']['delta_SR'], -100.0)
        self.assertIsNone(reminders['scenarios']['Overall']['avg_turns'])

    def test_unavailable_extension_stops_before_requests(self):
        if (ROOT / 'utils' / 'agent_extensions' / 'recovery.py').exists():
            self.skipTest('recovery extension is implemented')
        sent = len(self.requests)
        result = self.script('response_generator.py', '--model', 'Qwen3.8-27B', '--base_url', self.base_url,
                             '--input_dir', str(self.work), '--experiment_dir', str(self.experiment),
                             '--repeat', '1', '--recovery')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('recovery.py defining build_recovery', result.stderr)
        self.assertEqual(len(self.requests), sent)
        self.assertFalse((self.experiment / 'recovery').exists())


if __name__ == '__main__':
    unittest.main()
