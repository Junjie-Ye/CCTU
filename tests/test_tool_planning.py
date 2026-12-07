from collections import Counter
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
import warnings

from evaluation import judge, has_if_error_in_text
from response_generator import sample_process
from utils.agent_extensions.planner import (
    MAX_PLAN_CHARS, PLAN_HEADER, build_plan, candidate_actions, plan_next_turn, preview_action, render_plan,
)
from utils.agent_extensions.reminders import REMINDER_HEADER
from utils.constraint_checker import DialogueConstraintChecker
from utils.constraint_checker.handlers.base import BaseHandler
from utils.utils import get_feedback_tools, iter_jsonl


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data' / 'input_data.jsonl'
BASELINE = ROOT / 'evaluation_results' / 'qwen38' / 'response.jsonl'

ROUNDS = ('Resource', 'Interaction Rounds')
CALLS = ('Resource', 'Tool Call Count')
TOOL_CALLS = ('Resource', 'Specific Tool Call Count')
PARALLEL_COUNT = ('Behavior', 'Parallel Calls Count')
ORDER = ('Behavior', 'Sequential Dependencies')
PARALLEL = ('Behavior', 'Parallel Dependencies')
FORMAT = ('Response', 'Format')
STRUCTURAL = {'TOOL ORDER', 'TOOL PARALLEL', 'MAX CALLS PER TOOL', 'MAX CALL TIMES', 'MAX PARALLEL CALLS'}
FINAL_MINIMUMS = {'MIN ROUND', 'MIN CALL TIMES', 'MIN PARALLEL CALLS'}


def call(name, call_id):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': '{}'}}


class MarkerEchoHandler(BaseHandler):
    """Reports an unrecognized category whose text repeats the evaluator marker."""
    key = ('tool', 'test marker echo')

    def configure(self, checker, idx):
        pass

    def check(self, checker, ctx, fb):
        for tool_call in ctx.tool_calls:
            if tool_call['function']['name'] == 'C':
                fb.add_tool(tool_call['id'], 'INSTRUCTION FOLLOWING ERROR: CUSTOM RULE NOT FOLLOWED! '
                                             'Quoted INSTRUCTION FOLLOWING ERROR: text.')


class PlannerFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.tool_log = self.directory / 'executed_tools.log'

    def make_sample(self, rules, tools=('A', 'B', 'C')):
        validators = self.directory / 'check_code' / '0'
        validators.mkdir(parents=True, exist_ok=True)
        constraints = []
        for index, (primary, secondary, data) in enumerate(rules):
            if isinstance(data, str):
                (validators / f'check_constraint_{index}.py').write_text(data, encoding='utf-8')
            else:
                (validators / f'check_constraint_{index}.json').write_text(json.dumps(data), encoding='utf-8')
            constraints.append([primary, secondary, f'{secondary} requirement.'])
        specs = [{'type': 'function', 'function': {
            'name': name, 'description': 'Look up a value.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        }} for name in tools]
        # Every implementation leaves a trace, so any execution is detectable.
        codes = {name: (f'def {name}():\n'
                        f'    with open({str(self.tool_log)!r}, "a") as log:\n'
                        f'        log.write("{name}\\n")\n'
                        f'    return "{name}-RESULT-SENTINEL"\n') for name in tools}
        self.sample = {
            'id': '0_0', 'messages': [{'role': 'user', 'content': 'Use the tools, then answer.'}],
            'tools': json.dumps(specs), 'codes': json.dumps(codes), 'constraints_list': constraints,
            'unsolved_set': json.dumps({tools[0]: [f'{tools[0]}-RESULT-SENTINEL']}),
            'answer': 'HIDDEN_REFERENCE', 'data_source': 'Multi-Hop',
        }
        return self.sample

    def make_checker(self, rules, tools=('A', 'B', 'C')):
        sample = self.make_sample(rules, tools)
        return DialogueConstraintChecker(sample, max_turns=20, validators_dir=str(self.directory))


class ToolPlanningTests(PlannerFixture):
    def test_order_prerequisite_is_flagged_before_and_eligible_after(self):
        checker = self.make_checker([(*ORDER, {'order_constraints': [['A', 'B']]})])
        plan = plan_next_turn(checker)
        self.assertFalse(plan.action('B').feasible)
        self.assertEqual(plan.action('B').categories, {'TOOL ORDER'})
        self.assertEqual(plan.action('B').prerequisites(), ['A'])
        self.assertTrue(plan.action('A').feasible)
        text = build_plan(checker)
        self.assertIn('Structurally feasible single calls: A, C.', text)
        self.assertIn('- B: requires A in an earlier turn.', text)
        # The real checker agrees, and a same-turn call to A does not count as earlier.
        real = deepcopy(checker).get_feedback_if(False, '', [call('B', 'b')])
        self.assertIn('TOOL ORDER NOT FOLLOWED', real[0]['content'])
        self.assertEqual(preview_action(checker, ['A', 'B']).prerequisites('B'), ['A'])

        self.assertEqual(checker.get_feedback_if(False, '', [call('A', 'call_1')]), [])
        plan = plan_next_turn(checker)
        self.assertTrue(plan.action('B').feasible)
        self.assertEqual(plan.action('B').prerequisites(), [])
        text = build_plan(checker)
        self.assertIn('Structurally feasible single calls: all 3 tools.', text)
        self.assertNotIn('requires A', text)
        self.assertEqual(checker.get_feedback_if(False, '', [call('B', 'call_2')]), [])

    def test_previews_leave_checker_unchanged_and_invoke_no_tools(self):
        validator_log = self.directory / 'validator.log'
        validator = ('def validate_format(text):\n'
                     f'    with open({str(validator_log)!r}, "a") as log:\n'
                     '        log.write("ran\\n")\n'
                     '    return True, ""\n')
        checker = self.make_checker([
            (*ROUNDS, {'min_round': 2, 'max_round': 6}),
            (*CALLS, {'min_callTimes': 1, 'max_callTimes': 4}),
            (*TOOL_CALLS, {'max_calls_per_tool': {'A': 2}}),
            (*PARALLEL_COUNT, {'min_parallelCallTypes': 2, 'max_parallelCallTypes': 2, 'unit': 'type'}),
            (*ORDER, {'order_constraints': [['A', 'B']]}),
            (*PARALLEL, {'parallel_groups': [['B', 'C']]}),
            (*FORMAT, validator),
        ])
        checker.get_feedback_if(False, '', [call('A', 'call_1')])
        before = pickle.dumps(checker)
        with patch('utils.utils.call_function', side_effect=AssertionError('tool executed')) as run_tool, \
                patch('response_generator.get_feedback_tools', side_effect=AssertionError('tool executed')) as run_tools:
            plan = plan_next_turn(checker)
            text = build_plan(checker)
        self.assertEqual(pickle.dumps(checker), before)
        run_tool.assert_not_called()
        run_tools.assert_not_called()
        self.assertFalse(self.tool_log.exists())
        self.assertFalse(validator_log.exists())
        self.assertEqual(build_plan(checker), text)
        self.assertTrue(plan.action('B', 'C').feasible)
        self.assertTrue(plan.action('B', 'C').meets_parallel_minimum)
        # Positive controls: the same traces appear when the real paths run.
        get_feedback_tools([], [call('A', 'call_2')], json.loads(self.sample['codes']))
        self.assertEqual(self.tool_log.read_text(), 'A\n')
        checker.get_feedback_if(True, 'answer', [])
        self.assertTrue(validator_log.exists())

    def test_candidates_are_single_tools_and_declared_groups(self):
        checker = self.make_checker([(*PARALLEL, {'parallel_groups': [['A', 'B'], ['B', 'A'], ['C']]})])
        self.assertEqual(candidate_actions(checker),
                         [(('A',), False), (('B',), False), (('C',), False), (('A', 'B'), True)])

    def test_parallel_groups_including_a_repeated_tool(self):
        checker = self.make_checker([(*PARALLEL, {'parallel_groups': [['A', 'B'], ['T', 'T']]})],
                                    tools=('A', 'B', 'C', 'T'))
        plan = plan_next_turn(checker)
        for name in ('A', 'B', 'T'):
            self.assertEqual(plan.action(name).categories, {'TOOL PARALLEL'})
        self.assertTrue(plan.action('C').feasible)
        self.assertTrue(plan.action('A', 'B').feasible)
        self.assertTrue(plan.action('T', 'T').feasible)
        text = build_plan(checker)
        self.assertIn('Structurally feasible single calls: C.', text)
        self.assertIn('Call only together with a full parallel group (see groups below): A, B, T.', text)
        self.assertIn('- A + B: structurally feasible; uses 2 calls.', text)
        self.assertIn('- T + T: structurally feasible; uses 2 calls.', text)
        real = deepcopy(checker).get_feedback_if(False, '', [call('T', 't')])
        self.assertIn('TOOL PARALLEL NOT FOLLOWED', real[0]['content'])
        self.assertEqual(checker.get_feedback_if(False, '', [call('T', 't1'), call('T', 't2')]), [])

    def test_parallel_group_waits_for_its_order_prerequisite(self):
        checker = self.make_checker([
            (*ORDER, {'order_constraints': [['A', 'B']]}),
            (*PARALLEL, {'parallel_groups': [['B', 'C']]}),
        ])
        group = plan_next_turn(checker).action('B', 'C')
        self.assertFalse(group.feasible)
        self.assertEqual(group.prerequisites('B'), ['A'])
        self.assertIn('- B + C: not feasible now: B requires A in an earlier turn.', build_plan(checker))
        checker.get_feedback_if(False, '', [call('A', 'call_1')])
        self.assertTrue(plan_next_turn(checker).action('B', 'C').feasible)
        self.assertEqual(checker.get_feedback_if(False, '', [call('B', 'call_2'), call('C', 'call_3')]), [])

    def test_projected_budgets_and_exhausted_allowances(self):
        checker = self.make_checker([
            (*ROUNDS, {'min_round': 0, 'max_round': 8}),
            (*CALLS, {'min_callTimes': 0, 'max_callTimes': 3}),
            (*TOOL_CALLS, {'max_calls_per_tool': {'A': 1}}),
            (*PARALLEL, {'parallel_groups': [['B', 'C']]}),
        ], tools=('A', 'B', 'C', 'T'))
        plan = plan_next_turn(checker)
        self.assertEqual(plan.action('A').tool_calls_left_after, {'A': 0})
        self.assertEqual(plan.action('A').total_calls_left_after, 2)
        self.assertEqual(plan.action('B', 'C').total_calls_left_after, 1)
        text = build_plan(checker)
        self.assertIn('Structurally feasible single calls: A (last allowed call), T.', text)
        self.assertIn('- B + C: structurally feasible; uses 2 calls, leaving 1 of the total.', text)
        self.assertIn('Total tool calls: 0/3 used; a single call would leave 2.', text)

        checker.get_feedback_if(False, '', [call('A', 'call_1')])
        checker.get_feedback_if(False, '', [call('T', 'call_2')])
        text = build_plan(checker)
        self.assertIn('- A: per-tool limit reached (1/1 used).', text)
        self.assertIn('- B + C: not feasible now: needs 2 calls but only 1 remains in the total budget.', text)
        self.assertIn('Total tool calls: 2/3 used; one more call uses the last one', text)
        checker.get_feedback_if(False, '', [call('T', 'call_3')])
        self.assertIn('No tool call is structurally feasible now: the total call limit is reached (3/3 used).',
                      build_plan(checker))
        self.assertFalse(any(action.feasible for action in plan_next_turn(checker).actions))

    def test_final_answer_turn_is_projected_without_running_validators(self):
        never_run = 'def validate_format(text):\n    raise AssertionError("validator ran")\n'
        checker = self.make_checker([(*ROUNDS, {'min_round': 3, 'max_round': 3}), (*FORMAT, never_run)])
        text = build_plan(checker)
        self.assertIn('Next assistant turn: 1 of at most 3. After a tool turn, 2 turns would remain', text)
        self.assertIn('Final answer now: too early; requires at least 3 turns (this would be turn 1).', text)

        checker.get_feedback_if(False, '', [call('C', 'call_1')])
        self.assertIn('After a tool turn, only 1 turn would remain, and it must be the final answer.',
                      build_plan(checker))
        self.assertTrue(all(action.leaves_final_turn for action in plan_next_turn(checker).actions))

        checker.get_feedback_if(False, '', [call('C', 'call_2')])
        plan = plan_next_turn(checker)
        self.assertTrue(plan.actions)
        self.assertFalse(any(action.leaves_final_turn or action.feasible for action in plan.actions))
        self.assertEqual(plan.final_answer_issues, [])
        text = render_plan(checker, plan)
        self.assertIn('It is the last turn: a tool call now would leave no turn for the final answer.', text)
        self.assertIn('No tool call is structurally feasible now: no turn would remain for the final answer.', text)
        self.assertIn('Final answer now: no turn, call-count or parallel minimum would be missed', text)

    def test_guidance_is_bounded_and_never_scored_as_a_violation(self):
        tools = tuple(f'tool_with_a_long_descriptive_name_{i:02d}' for i in range(30))
        checker = self.make_checker([(*ORDER, {'order_constraints': [list(tools)]})], tools=tools)
        text = build_plan(checker)
        self.assertLessEqual(len(text), MAX_PLAN_CHARS)
        self.assertIn('- 19 more tool(s) are blocked; follow the original instructions.', text)
        self.assertFalse(has_if_error_in_text(text))
        self.assertNotIn('HIDDEN_REFERENCE', text)
        self.assertNotIn('RESULT-SENTINEL', text)
        with patch('utils.agent_extensions.planner.MAX_PLAN_CHARS', 700):
            short = build_plan(checker)
        self.assertLessEqual(len(short), 700)
        self.assertTrue(short.startswith(PLAN_HEADER))
        self.assertTrue(short.endswith('[Preview shortened; the original instructions remain authoritative.]'))

        checker = self.make_checker([])
        checker.handlers.append(MarkerEchoHandler())
        plan = plan_next_turn(checker)
        self.assertEqual(plan.action('C').categories, {'CUSTOM RULE'})
        text = render_plan(checker, plan)
        self.assertIn('- C: Quoted Constraint note: text.', text)
        self.assertNotIn('INSTRUCTION FOLLOWING ERROR', text)

    def run_conversation(self, planning, reminders=False, transient_error=False):
        self.make_sample([(*ROUNDS, {'min_round': 0, 'max_round': 4}), (*ORDER, {'order_constraints': [['A', 'B']]})])
        requests = []

        def chat(messages, tools):
            requests.append(deepcopy(messages))
            if transient_error and len(requests) == 1:
                raise TimeoutError('test timeout')
            tool_results = sum(m['role'] == 'tool' for m in messages)
            if tool_results < 2:
                name, call_id = (('A', 'call_1'), ('B', 'call_2'))[tool_results]
                message = {'role': 'assistant', 'content': None, 'tool_calls': [call(name, call_id)]}
            else:
                message = {'role': 'assistant', 'content': 'A-RESULT-SENTINEL'}
            return {'choices': [{'message': message}]}

        args = SimpleNamespace(client=SimpleNamespace(chat=chat), input_dir=str(self.directory), max_retries=2,
                               verbose=False, constraint_reminders=reminders, tool_planning=planning)
        with patch('response_generator.time.sleep'), patch('response_generator.tqdm.write'):
            _, transcript = sample_process(self.sample, args)
        return requests, transcript

    def test_opt_in_preserves_baseline_validation_scoring_and_tool_protocol(self):
        baseline_requests, baseline = self.run_conversation(planning=False)
        requests, planned = self.run_conversation(planning=True)
        is_plan = lambda m: (m.get('content') or '').startswith(PLAN_HEADER)
        self.assertFalse(any(is_plan(m) for request in baseline_requests for m in request))
        self.assertEqual([m for m in planned if not is_plan(m)], baseline)
        self.assertEqual(judge(baseline, self.sample), (True, True))
        self.assertEqual(judge(planned, self.sample), (True, True))
        self.assertEqual(len(requests), 3)
        self.assertEqual(sum(is_plan(m) for m in planned), 3)
        for request in requests:
            self.assertEqual(sum(is_plan(m) for m in request), 1)
            self.assertTrue(is_plan(request[-1]))
        self.assertIn('- B: requires A in an earlier turn.', requests[0][-1]['content'])
        self.assertIn('Structurally feasible single calls: all 3 tools.', requests[1][-1]['content'])
        tool_index = next(i for i, m in enumerate(requests[1]) if m['role'] == 'tool')
        self.assertEqual(requests[1][tool_index - 1]['tool_calls'][0]['id'], 'call_1')
        self.assertEqual(requests[1][tool_index]['tool_call_id'], 'call_1')

    def test_reminders_and_planning_share_one_guidance_message(self):
        requests, transcript = self.run_conversation(planning=True, reminders=True)
        for request in requests:
            guidance = [m for m in request if m['role'] == 'user' and REMINDER_HEADER in (m.get('content') or '')]
            self.assertEqual(guidance, [request[-1]])
            self.assertTrue(request[-1]['content'].startswith(REMINDER_HEADER))
            self.assertIn('\n\n' + PLAN_HEADER, request[-1]['content'])
        self.assertEqual(judge(transcript, self.sample), (True, True))

    def test_api_retry_reuses_the_plan_without_consuming_a_turn(self):
        requests, transcript = self.run_conversation(planning=True, transient_error=True)
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(sum(m['role'] == 'assistant' for m in transcript), 3)
        self.assertEqual(sum((m.get('content') or '').startswith(PLAN_HEADER) for m in transcript), 3)

    def test_cli_rejects_mixing_planning_and_baseline_outputs(self):
        self.make_sample([])
        (self.directory / 'input_data.jsonl').write_text(
            json.dumps({**self.sample, 'id': '0'}) + '\n', encoding='utf-8',
        )
        output = self.directory / 'output'
        output.mkdir()
        path = output / 'response.jsonl'
        for saved_mode, requested_mode in ((False, True), (True, False)):
            record = {'id': '0_0', 'messages': []}
            if saved_mode:
                record['tool_planning'] = True
            path.write_text(json.dumps(record) + '\n', encoding='utf-8')
            before = path.read_bytes()
            command = [sys.executable, 'response_generator.py', '--model', 'Qwen3.8-27B',
                       '--base_url', 'http://127.0.0.1:1/v1', '--input_dir', str(self.directory),
                       '--output_dir', str(output), '--repeat', '1']
            if requested_mode:
                command.append('--tool_planning')
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('different tool-planning mode', result.stderr)
            self.assertEqual(path.read_bytes(), before)


@unittest.skipUnless(DATA.exists(), 'benchmark data is not present')
class DatasetPlanningTests(unittest.TestCase):
    def setUp(self):
        lines = DATA.read_text(encoding='utf-8').splitlines()
        self.samples = {row['id']: row for row in map(json.loads, filter(str.strip, lines))}

    def checker(self, record_id):
        sample = {**self.samples[record_id.split('_')[0]], 'id': record_id}
        return DialogueConstraintChecker(sample, max_turns=20, validators_dir=str(ROOT / 'data'))

    def test_every_sample_gets_a_bounded_plan_without_side_effects(self):
        for sample_id in self.samples:
            checker = self.checker(f'{sample_id}_0')
            before = pickle.dumps(checker)
            text = build_plan(checker)
            self.assertLessEqual(len(text), MAX_PLAN_CHARS, sample_id)
            self.assertFalse(has_if_error_in_text(text), sample_id)
            self.assertEqual(pickle.dumps(checker), before, sample_id)

    @unittest.skipUnless(BASELINE.exists(), 'saved baseline transcripts are not present')
    def test_previews_match_the_real_checker_on_saved_transcripts(self):
        compared = Counter()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            records = list(iter_jsonl(BASELINE, fallback_encoding='cp1252'))
        for record in records:
            checker = self.checker(record['id'])
            for message in record['messages']:
                if message.get('role') != 'assistant':
                    continue
                calls = message.get('tool_calls') or []
                plan = plan_next_turn(checker)
                try:
                    feedback = checker.get_feedback_if(not calls, message.get('content') or '', calls)
                except KeyError:  # an unknown tool name also stops the real run
                    break
                tool_of = {c.get('id', ''): c['function']['name'] for c in calls}
                real = [(tool_of.get(f.get('tool_call_id')), category)
                        for f in feedback for category in _categories(f.get('content'))]
                if not calls:
                    predicted = {i.category for i in plan.final_answer_issues}
                    self.assertEqual(predicted, {c for _, c in real} & FINAL_MINIMUMS, record['id'])
                    compared['final'] += 1
                    continue
                for tool, category in real:
                    if category in ('TOOL ORDER', 'TOOL PARALLEL'):
                        self.assertIn(category, plan.action(tool).categories, record['id'])
                        compared['flagged beforehand'] += 1
                try:
                    action = plan.action(*[c['function']['name'] for c in calls])
                except KeyError:
                    continue  # this combination was not a previewed candidate
                predicted = {(i.tool, i.category) for i in action.issues}
                self.assertEqual(predicted, {r for r in real if r[1] in STRUCTURAL}, record['id'])
                self.assertEqual(action.turns_left_after, checker.max_round - checker.round, record['id'])
                compared['candidate turns'] += 1
        self.assertGreater(compared['candidate turns'], 0)
        self.assertGreater(compared['final'], 0)


def _categories(text):
    from utils.agent_extensions.planner import _ERROR_RE
    return [' '.join(m.upper().split()) for m in _ERROR_RE.findall(text or '')]


if __name__ == '__main__':
    unittest.main()
