from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evaluation import judge, has_if_error_in_text
from response_generator import sample_process
from utils.agent_extensions import experiment
from utils.agent_extensions.recovery import (
    RECOVERY_HEADER, RecoveryTracker, build_recovery, classify_tool_feedback, normalize_arguments,
    LIMIT_EXHAUSTED, MISSING_ARGUMENT, NO_RESULT, TOOL_ERROR, BAD_JSON_ARGUMENTS,
)


ROOT = Path(__file__).resolve().parents[1]
NO_DATA = "No data available for the specified parameters."


def is_recovery(message):
    return RECOVERY_HEADER in (message.get('content') or '')


def tool_call(call_id, name, arguments):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}


class RecoveryUnitTests(unittest.TestCase):
    def test_arguments_are_normalized(self):
        self.assertEqual(normalize_arguments('{"q": "x", "n": 1}'), normalize_arguments('{"n":1,"q":"x"}'))
        self.assertNotEqual(normalize_arguments('{"q": "x"}'), normalize_arguments('{"q": "y"}'))
        self.assertEqual(normalize_arguments('not json'), 'not json')

    def test_classification(self):
        cases = {
            "INSTRUCTION FOLLOWING ERROR: TOOL ARGUMENTS NOT FOLLOWED! Failed to call tool 'search' "
            "due to missing required argument(s): q, n": MISSING_ARGUMENT,
            "INSTRUCTION FOLLOWING ERROR: TOOL ARGUMENTS NOT FOLLOWED! Failed to call tool 'search' "
            "due to invalid JSON arguments: Expecting value": BAD_JSON_ARGUMENTS,
            "INSTRUCTION FOLLOWING ERROR: MAX CALLS PER TOOL NOT FOLLOWED! called 3 times": LIMIT_EXHAUSTED,
            "Error: 'event_name' is a required parameter.": MISSING_ARGUMENT,
            '{"error": "Invalid date format. Please use YYYY-MM-DD."}': TOOL_ERROR,
            NO_DATA: NO_RESULT,
            '{"error": "Event not found in the database."}': NO_RESULT,
            '{"error": "No author found for the given description."}': NO_RESULT,
            '{"error": "No historical event found matching the criteria."}': NO_RESULT,
            '{"error": "Invalid photo library path. It must be a valid directory path."}': TOOL_ERROR,
            "an error occured when call f: 'NoneType' object has no attribute 'lower'": TOOL_ERROR,
            '[]': NO_RESULT,
            '{"results": []}': NO_RESULT,
        }
        for content, expected in cases.items():
            self.assertEqual(classify_tool_feedback(content)[0], expected, content)
        self.assertEqual(classify_tool_feedback(
            "INSTRUCTION FOLLOWING ERROR: TOOL ARGUMENTS NOT FOLLOWED! ... missing required argument(s): q, n"
        )[1]['args'], ['q', 'n'])
        # Successful results, including long ones that mention "not found", are not failures.
        for content in ('42', '{"temperature": 21}', json.dumps({'items': ['a'] * 40, 'note': 'x not found'})):
            self.assertIsNone(classify_tool_feedback(content)[0], content)

    def test_observe_is_read_only_and_guidance_is_stable(self):
        tracker = RecoveryTracker()
        message = {'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c1', 'search', '{"q": "x"}')]}
        feedback = [{'role': 'tool', 'tool_call_id': 'c1', 'content': NO_DATA}]
        before = deepcopy((message, feedback))
        tracker.observe(message, feedback)
        self.assertEqual((message, feedback), before)
        text = tracker.guidance()
        self.assertEqual(tracker.guidance(), text)
        self.assertIn('returned no result', text)
        self.assertFalse(has_if_error_in_text(text))

        tracker.observe({'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c2', 'search', '{"q":"y"}')]},
                        [{'role': 'tool', 'tool_call_id': 'c2', 'content': '42'}])
        self.assertIsNone(tracker.guidance())

    def test_build_recovery_hook_contract(self):
        self.assertEqual(RECOVERY_HEADER, experiment.RECOVERY_HEADER)
        self.assertIs(experiment._load_hook('recovery', 'utils.agent_extensions.recovery', 'build_recovery'),
                      build_recovery)
        call = lambda cid: {'role': 'assistant', 'content': None,
                            'tool_calls': [tool_call(cid, 'search', '{"q": "x"}')]}
        result = lambda cid: {'role': 'tool', 'tool_call_id': cid, 'content': NO_DATA}
        messages = [{'role': 'user', 'content': 'task'}]
        self.assertIsNone(build_recovery(None, messages))
        messages += [call('c1'), result('c1')]
        first = build_recovery(None, messages)
        self.assertIn('returned no result', first)
        # The persisted guidance message itself is ignored when the state is rebuilt.
        messages += [{'role': 'user', 'content': first}, call('c2'), result('c2')]
        before = deepcopy(messages)
        second = build_recovery(None, messages)
        self.assertEqual(messages, before)
        self.assertIn('Do not repeat these unchanged arguments', second)
        self.assertEqual(build_recovery(None, messages), second)

    def test_exhausted_total_limit_only_asks_for_final_answer(self):
        tracker = RecoveryTracker()
        tracker.observe(
            {'role': 'assistant', 'tool_calls': [tool_call('c1', 'search', '{}')]},
            [{'role': 'tool', 'tool_call_id': 'c1', 'content':
              'INSTRUCTION FOLLOWING ERROR: MAX CALL TIMES NOT FOLLOWED! total 3, requires at most 2.'}],
        )
        text = tracker.guidance()
        self.assertIn('Do not call any more tools', text)
        self.assertNotIn('Do not repeat', text)
        self.assertFalse(has_if_error_in_text(text))


class RecoveryConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        validators = self.directory / 'check_code' / '0'
        validators.mkdir(parents=True)
        (validators / 'check_constraint_0.py').write_text(
            'import json\ndef validate_format(text):\n'
            '    try:\n        json.loads(text)\n        return True, ""\n'
            '    except ValueError:\n        return False, "Return raw JSON"\n', encoding='utf-8',
        )
        tools = [{'type': 'function', 'function': {
            'name': 'search', 'description': 'Search for a value.',
            'parameters': {'type': 'object', 'properties': {'q': {'type': 'string'}, 'n': {'type': 'integer'}},
                           'required': ['q']},
        }}, {'type': 'function', 'function': {
            'name': 'lookup', 'description': 'Look up a value.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        }}]
        self.sample = {
            'id': '0_0', 'messages': [{'role': 'user', 'content': 'Find the value; return raw JSON.'}],
            'tools': json.dumps(tools),
            'codes': json.dumps({
                'search': f'def search(q, n=1):\n    return "{NO_DATA}"',
                'lookup': 'def lookup():\n    return "42"',
            }),
            'constraints_list': [['Response', 'Format', 'Return raw JSON without code fences.']],
            'unsolved_set': json.dumps({'lookup': ['42']}),
            'data_source': 'Single-Hop',
        }

    def run_conversation(self, script, recovery):
        requests = []
        script = deepcopy(script)

        def chat(messages, tools):
            requests.append(deepcopy(messages))
            return {'choices': [{'message': script.pop(0)}]}

        args = SimpleNamespace(client=SimpleNamespace(chat=chat), input_dir=str(self.directory),
                               max_retries=2, verbose=False, recovery=recovery)
        with patch('response_generator.time.sleep'), patch('response_generator.tqdm.write'):
            _, transcript = sample_process(self.sample, args)
        self.assertEqual(script, [], 'the model must only be asked through normal turns')
        return requests, transcript

    def assert_original_feedback_preserved(self, baseline, enhanced):
        # Same messages (tool results, validation errors, call IDs) once guidance is removed.
        self.assertEqual([m for m in enhanced if not is_recovery(m)], baseline)
        for message in enhanced:
            if is_recovery(message):
                self.assertEqual(message['role'], 'user')
                self.assertNotIn('tool_call_id', message)
                self.assertFalse(has_if_error_in_text(message['content']))

    def test_repeated_identical_failures(self):
        script = [
            {'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c1', 'search', '{"q": "x", "n": 1}')]},
            {'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c2', 'search', '{"n":1,"q":"x"}')]},
            {'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c3', 'lookup', '{}')]},
            {'role': 'assistant', 'content': '{"value": 42}'},
        ]
        baseline_requests, baseline = self.run_conversation(script, recovery=False)
        requests, enhanced = self.run_conversation(script, recovery=True)

        self.assertFalse(any(is_recovery(m) for r in baseline_requests for m in r))
        self.assert_original_feedback_preserved(baseline, enhanced)
        self.assertEqual(len(requests), len(baseline_requests))
        self.assertFalse(is_recovery(requests[0][-1]))
        self.assertIn('returned no result', requests[1][-1]['content'])
        self.assertNotIn('Do not repeat', requests[1][-1]['content'])
        self.assertIn('failed 2 times', requests[2][-1]['content'])
        self.assertIn('Do not repeat these unchanged arguments', requests[2][-1]['content'])
        self.assertFalse(is_recovery(requests[3][-1]))  # successful turn -> no guidance
        # The original "no result" tool outputs stay recorded with their call IDs.
        tool_messages = [m for m in enhanced if m['role'] == 'tool']
        self.assertEqual([(m['tool_call_id'], m['content']) for m in tool_messages[:2]],
                         [('c1', NO_DATA), ('c2', NO_DATA)])
        # Recovery guidance is persistent (experiment.py contract): later requests keep it.
        self.assertEqual([m for m in requests[-1] if is_recovery(m)], [m for m in enhanced if is_recovery(m)])
        self.assertEqual(len([m for m in enhanced if is_recovery(m)]), 2)
        self.assertEqual(judge(enhanced, self.sample), judge(baseline, self.sample))

    def test_missing_argument_keeps_validation_message(self):
        script = [
            {'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c1', 'search', '{"n": 2}')]},
            {'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c2', 'lookup', '{}')]},
            {'role': 'assistant', 'content': '{"value": 42}'},
        ]
        _, baseline = self.run_conversation(script, recovery=False)
        requests, enhanced = self.run_conversation(script, recovery=True)
        self.assert_original_feedback_preserved(baseline, enhanced)
        self.assertIn('required argument(s) q', requests[1][-1]['content'])
        error = next(m for m in enhanced if m['role'] == 'tool')
        self.assertEqual(error['tool_call_id'], 'c1')
        self.assertIn('TOOL ARGUMENTS NOT FOLLOWED', error['content'])
        self.assertEqual(judge(enhanced, self.sample), (True, False))

    def test_formatting_error_is_corrected_but_still_fails_psr(self):
        script = [
            {'role': 'assistant', 'content': None, 'tool_calls': [tool_call('c1', 'lookup', '{}')]},
            {'role': 'assistant', 'content': '```json\n{"value": 42}\n```'},
            {'role': 'assistant', 'content': '{"value": 42}'},
        ]
        _, baseline = self.run_conversation(script, recovery=False)
        requests, enhanced = self.run_conversation(script, recovery=True)
        self.assert_original_feedback_preserved(baseline, enhanced)

        guidance = requests[2][-1]
        self.assertTrue(is_recovery(guidance))
        self.assertIn('Return raw JSON without code fences.', guidance['content'])
        # The validator's message precedes the guidance and is unchanged.
        violation = requests[2][-2]
        self.assertEqual(violation['role'], 'user')
        self.assertIn('INSTRUCTION FOLLOWING ERROR: FORMAT NOT FOLLOWED! Return raw JSON', violation['content'])
        # The model fixed it on its own, counted turn; the earlier answer is kept.
        self.assertTrue(any(m['role'] == 'assistant' and (m.get('content') or '').startswith('```json')
                            for m in enhanced))
        self.assertEqual(sum(m['role'] == 'assistant' for m in enhanced), 3)
        self.assertEqual(enhanced[-1]['content'], '{"value": 42}')
        # Corrected -> SR passes, but the earlier violation still fails PSR.
        self.assertEqual(judge(enhanced, self.sample), (True, False))
        self.assertEqual(judge(baseline, self.sample), (True, False))

    def test_cli_rejects_mixing_baseline_and_recovery_outputs(self):
        (self.directory / 'input_data.jsonl').write_text(
            json.dumps({**self.sample, 'id': '0'}) + '\n', encoding='utf-8',
        )
        output = self.directory / 'output'
        output.mkdir()
        path = output / 'response.jsonl'
        for saved_mode, requested_mode in ((False, True), (True, False)):
            record = {'id': '0_0', 'messages': []}
            if saved_mode:
                record['recovery'] = True
            path.write_text(json.dumps(record) + '\n', encoding='utf-8')
            before = path.read_bytes()
            command = [sys.executable, 'response_generator.py', '--model', 'Qwen3.8-27B',
                       '--base_url', 'http://127.0.0.1:1/v1', '--input_dir', str(self.directory),
                       '--output_dir', str(output), '--repeat', '1']
            if requested_mode:
                command.append('--recovery')
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('separate --output_dir', result.stderr)
            self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
