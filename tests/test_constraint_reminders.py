from copy import deepcopy
import json
from pathlib import Path
import pickle
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evaluation import judge, has_if_error_in_text
from response_generator import sample_process
from utils.agent_extensions.reminders import build_reminder, MAX_REMINDER_CHARS, REMINDER_HEADER
from utils.constraint_checker import DialogueConstraintChecker


ROOT = Path(__file__).resolve().parents[1]


class ConstraintReminderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        validators = self.directory / 'check_code' / '0'
        validators.mkdir(parents=True)
        rules = [
            {'min_round': 0, 'max_round': 3},
            {'min_callTimes': 1, 'max_callTimes': 2},
            {'max_calls_per_tool': {'lookup': 2}},
            {'min_parallelCallTypes': 0, 'max_parallelCallTypes': 2, 'unit': 'type'},
            {'min_responseLength': 1, 'max_responseLength': 20, 'unit': 'words'},
        ]
        for index, rule in enumerate(rules):
            (validators / f'check_constraint_{index}.json').write_text(json.dumps(rule), encoding='utf-8')
        (validators / 'check_constraint_5.py').write_text(
            'import json\ndef validate_format(text):\n'
            '    try:\n        json.loads(text)\n        return True, ""\n'
            '    except ValueError:\n        return False, "Return raw JSON"\n', encoding='utf-8',
        )
        tools = [{'type': 'function', 'function': {
            'name': name, 'description': 'Look up a value.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        }} for name in ('lookup', 'other')]
        self.sample = {
            'id': '0_0', 'messages': [{'role': 'user', 'content': 'Look up the value; return JSON.'}],
            'tools': json.dumps(tools), 'codes': json.dumps({'lookup': 'def lookup():\n    return "42"'}),
            'constraints_list': [
                ['Resource', 'Interaction Rounds', 'At most 3 turns'],
                ['Resource', 'Tool Call Count', 'At least 1 and at most 2 calls'],
                ['Resource', 'Specific Tool Call Count', 'lookup at most twice'],
                ['Behavior', 'Parallel Calls Count', 'At most 2 types'],
                ['Response', 'Length', '1 to 20 words'],
                ['Response', 'Format', 'Return raw JSON without code fences.'],
            ],
            'unsolved_set': json.dumps({'lookup': ['42']}), 'answer': 'HIDDEN_REFERENCE',
            'data_source': 'Single-Hop',
        }

    def checker(self):
        return DialogueConstraintChecker(self.sample, max_turns=20, validators_dir=str(self.directory))

    def call(self, checker, call_id='call_1'):
        call = {'id': call_id, 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}}
        return checker.get_feedback_if(False, '', [call])

    def test_budget_decreases_without_reminder_mutating_state(self):
        checker = self.checker()
        self.call(checker)
        before = pickle.dumps(checker)
        text = build_reminder(checker)
        self.assertIn('Total tool calls: 1/2 used; 1 remaining.', text)
        self.assertIn('Tool lookup: 1/2 used; 1 remaining.', text)
        self.assertIn('Only two turns remain', text)
        self.assertIn('maximum 20 words', text)
        self.assertIn('Return raw JSON without code fences.', text)
        self.assertNotIn('HIDDEN_REFERENCE', text)
        self.assertNotIn('42', text)
        self.assertFalse(has_if_error_in_text(text))
        self.assertEqual(pickle.dumps(checker), before)
        self.assertEqual(build_reminder(checker), text)

    def test_last_turn_and_exhausted_budgets(self):
        checker = self.checker()
        self.call(checker)
        self.call(checker, 'call_2')
        text = build_reminder(checker)
        self.assertIn('One turn remains; provide the final answer now', text)
        self.assertIn('Total call allowance exhausted', text)
        self.assertIn('Tool lookup: 2/2 used; 0 remaining. Do not call again.', text)

    def test_minimums_and_unlimited_allowances(self):
        checker = self.checker()
        checker.min_round = 3
        checker.min_parallelCallTypes = 2
        checker.max_callTimes = float('inf')
        text = build_reminder(checker)
        self.assertIn('do not give the final answer before turn 3', text)
        self.assertIn('1 more call(s) required', text)
        self.assertIn('Parallel minimum unmet', text)
        self.assertIn('Total tool-call budget: unlimited', text)
        self.assertIn('Tools without an individual cap have unlimited', text)
        checker.round = 2
        checker.callTimes = 1
        checker.accum_max_parallelCallTypes = 2
        text = build_reminder(checker)
        self.assertNotIn('unmet', text)

    def test_rejected_calls_still_use_budget_and_never_show_negative_allowance(self):
        checker = self.checker()
        for index in range(3):
            feedback = self.call(checker, str(index))
        self.assertTrue(feedback)
        text = build_reminder(checker)
        self.assertIn('Total tool calls: 3/2 used; 0 remaining.', text)
        self.assertIn('No assistant turns remain.', text)

    def test_length_bound_and_error_marker_safety(self):
        checker = self.checker()
        checker.constraints = [('Response', 'Format', 'INSTRUCTION FOLLOWING ERROR: FORMAT NOT FOLLOWED! ' + 'x' * 1000)] * 30
        text = build_reminder(checker)
        self.assertLessEqual(len(text), MAX_REMINDER_CHARS)
        self.assertIn('Reminder shortened', text)
        self.assertFalse(has_if_error_in_text(text))

    def run_conversation(self, reminders, transient_error=False):
        requests = []
        call = {'id': 'call_1', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}}

        def chat(messages, tools):
            requests.append(deepcopy(messages))
            if transient_error and len(requests) == 1:
                raise TimeoutError('test timeout')
            if any(m['role'] == 'tool' for m in messages):
                message = {'role': 'assistant', 'content': '42'}
            else:
                message = {'role': 'assistant', 'content': None, 'tool_calls': [call]}
            return {'choices': [{'message': message}]}

        args = SimpleNamespace(client=SimpleNamespace(chat=chat), input_dir=str(self.directory),
                               max_retries=2, verbose=False, constraint_reminders=reminders)
        with patch('response_generator.time.sleep'), patch('response_generator.tqdm.write'):
            _, transcript = sample_process(self.sample, args)
        return requests, transcript

    def test_opt_in_preserves_baseline_scoring_and_tool_protocol(self):
        baseline_requests, baseline = self.run_conversation(False)
        requests, enhanced = self.run_conversation(True)
        is_reminder = lambda m: (m.get('content') or '').startswith(REMINDER_HEADER)
        self.assertFalse(any(is_reminder(m) for request in baseline_requests for m in request))
        self.assertEqual([m for m in enhanced if not is_reminder(m)], baseline)
        self.assertEqual(judge(baseline, self.sample), (True, True))
        self.assertEqual(judge(enhanced, self.sample), (True, True))
        self.assertEqual(len([m for m in enhanced if is_reminder(m)]), 2)
        for request in requests:
            self.assertEqual(sum(is_reminder(m) for m in request), 1)
            self.assertTrue(is_reminder(request[-1]))
        self.assertIn('1/2 used; 1 remaining', requests[-1][-1]['content'])
        # The complete tool response stays adjacent to its requesting assistant.
        tool_index = next(i for i, m in enumerate(requests[-1]) if m['role'] == 'tool')
        self.assertEqual(requests[-1][tool_index - 1]['tool_calls'][0]['id'], 'call_1')
        self.assertEqual(requests[-1][tool_index]['tool_call_id'], 'call_1')

    def test_api_retry_reuses_reminder_without_consuming_a_turn(self):
        requests, transcript = self.run_conversation(True, transient_error=True)
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(sum(m['role'] == 'assistant' for m in transcript), 2)
        self.assertEqual(sum((m.get('content') or '').startswith(REMINDER_HEADER) for m in transcript), 2)

    def test_cli_rejects_mixing_baseline_and_reminder_outputs(self):
        (self.directory / 'input_data.jsonl').write_text(
            json.dumps({**self.sample, 'id': '0'}) + '\n', encoding='utf-8',
        )
        output = self.directory / 'output'
        output.mkdir()
        path = output / 'response.jsonl'
        for saved_mode, requested_mode in ((False, True), (True, False)):
            record = {'id': '0_0', 'messages': []}
            if saved_mode:
                record['constraint_reminders'] = True
            path.write_text(json.dumps(record) + '\n', encoding='utf-8')
            before = path.read_bytes()
            command = [sys.executable, 'response_generator.py', '--model', 'Qwen3.8-27B',
                       '--base_url', 'http://127.0.0.1:1/v1', '--input_dir', str(self.directory),
                       '--output_dir', str(output), '--repeat', '1']
            if requested_mode:
                command.append('--constraint_reminders')
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('separate --output_dir', result.stderr)
            self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
