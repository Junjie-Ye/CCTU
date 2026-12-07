"""Anticipatory tool-call planning built on the checker's own constraint checks.

Before an assistant turn, a small set of possible next actions is previewed:
every tool called alone and every parallel group declared by the constraints.
Each preview runs the existing handlers on a deep copy of the live checker with
placeholder arguments and then reads the copy's projected counters. Previews
never execute tool implementations or answer validators, never read reference
answers, and never modify the live checker. Real proposals still go through the
unchanged validation and execution path.

Results describe structural feasibility only: ordering, parallel groups, call
budgets and remaining turns. Argument correctness and tool outcomes remain
unknown until the model makes a real call.
"""

from __future__ import annotations

import copy
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple


PLAN_HEADER = "[Tool-call planning preview]"
MAX_PLAN_CHARS = 2400
MAX_SINGLE_LINES = 10
MAX_GROUP_LINES = 6

# Categories as reported by the existing handlers.
ORDER = "TOOL ORDER"
PARALLEL = "TOOL PARALLEL"
TOOL_CAP = "MAX CALLS PER TOOL"
TOTAL_CAP = "MAX CALL TIMES"
PARALLEL_CAP = "MAX PARALLEL CALLS"
MIN_ROUND = "MIN ROUND"
MIN_CALLS = "MIN CALL TIMES"
MIN_PARALLEL = "MIN PARALLEL CALLS"

# The evaluator's violation marker. It is parsed from preview feedback and must
# never appear in guidance, where it would be scored as a recorded violation.
_ERROR_RE = re.compile(r"INSTRUCTION FOLLOWING ERROR:\s*([A-Z0-9 _]+?)\s*NOT FOLLOWED!", re.IGNORECASE)
_MARKER_RE = re.compile(r"INSTRUCTION FOLLOWING ERROR\s*:", re.IGNORECASE)
_PREREQUISITE_RE = re.compile(r"should be called after '([^']+)'")
# Handler kinds whose final-turn checks do not read the answer text.
_ANSWER_INDEPENDENT_KINDS = ("interact", "tool")


@dataclass(frozen=True)
class Issue:
    """One violation the checker reported for a previewed action."""
    category: str
    tool: Optional[str]
    detail: str


@dataclass
class ActionPreview:
    """Projected consequences of making `calls` together in the next turn."""
    calls: Tuple[str, ...]
    declared_group: bool
    issues: Tuple[Issue, ...]
    turns_left_after: float
    total_calls_left_after: float
    tool_calls_left_after: Dict[str, float]
    meets_parallel_minimum: bool

    @property
    def leaves_final_turn(self) -> bool:
        return self.turns_left_after >= 1

    @property
    def feasible(self) -> bool:
        """No checker issue and a turn would remain for the final answer."""
        return not self.issues and self.leaves_final_turn

    @property
    def categories(self) -> set:
        return {issue.category for issue in self.issues}

    def prerequisites(self, tool: Optional[str] = None) -> List[str]:
        """Tools that must be called in an earlier turn, per the order check."""
        found = []
        for issue in self.issues:
            if issue.category == ORDER and tool in (None, issue.tool):
                found.extend(_PREREQUISITE_RE.findall(issue.detail))
        return list(dict.fromkeys(found))


@dataclass
class TurnPlan:
    next_turn: int
    turns_left: float
    actions: List[ActionPreview]
    final_answer_issues: List[Issue]

    def action(self, *calls: str) -> ActionPreview:
        wanted = Counter(calls)
        for action in self.actions:
            if Counter(action.calls) == wanted:
                return action
        raise KeyError(f"no previewed action for {calls}")


def candidate_actions(checker: Any) -> List[Tuple[Tuple[str, ...], bool]]:
    """Every tool alone, then each declared parallel group not already covered."""
    seen = set()
    candidates = []
    for name in checker.tool_name_list:
        if (name,) not in seen:
            seen.add((name,))
            candidates.append(((name,), False))
    for group in checker.tool_parallel:
        key = tuple(sorted(group))
        if group and key not in seen:
            seen.add(key)
            candidates.append((tuple(group), True))
    return candidates


def preview_action(checker: Any, calls: Sequence[str], declared_group: bool = False) -> ActionPreview:
    """Run the existing turn checks for `calls` on a deep copy of the checker."""
    sim = copy.deepcopy(checker)
    # Placeholder arguments: argument validation is not part of a preview.
    proposal = [{"id": f"preview_{i}", "type": "function",
                 "function": {"name": name, "arguments": "{}"}}
                for i, name in enumerate(calls)]
    tool_by_id = {call["id"]: call["function"]["name"] for call in proposal}
    feedback = sim.get_feedback_if(is_final=False, content="", tool_calls=proposal)
    issues = tuple(issue for message in feedback
                   for issue in _issues(message.get("content"), tool_by_id.get(message.get("tool_call_id"))))
    caps = sim.max_callTimesPerTool
    return ActionPreview(
        calls=tuple(calls),
        declared_group=declared_group,
        issues=issues,
        turns_left_after=sim.max_round - sim.round,
        total_calls_left_after=sim.max_callTimes - sim.callTimes,
        tool_calls_left_after={name: caps[name] - sim.callTimesPerTool[name]
                               for name in dict.fromkeys(calls) if math.isfinite(caps.get(name, math.inf))},
        meets_parallel_minimum=sim.accum_max_parallelCallTypes >= sim.min_parallelCallTypes,
    )


def preview_final_answer(checker: Any) -> List[Issue]:
    """Turn, call-count and parallel minimums that a final answer now would miss.

    The answer text is unknown, so length, format and content handlers are
    skipped and no answer validator runs.
    """
    sim = copy.deepcopy(checker)
    sim.handlers = [h for h in sim.handlers if h.key[0] in _ANSWER_INDEPENDENT_KINDS]
    feedback = sim.get_feedback_if(is_final=True, content="", tool_calls=[])
    return [issue for message in feedback for issue in _issues(message.get("content"), None)]


def plan_next_turn(checker: Any) -> TurnPlan:
    """Preview every candidate action; the live checker is left unchanged."""
    return TurnPlan(
        next_turn=checker.round + 1,
        turns_left=checker.max_round - checker.round,
        actions=[preview_action(checker, calls, group) for calls, group in candidate_actions(checker)],
        final_answer_issues=preview_final_answer(checker),
    )


def build_plan(checker: Any) -> str:
    """Concise guidance of at most MAX_PLAN_CHARS for the next assistant turn."""
    return render_plan(checker, plan_next_turn(checker))


def render_plan(checker: Any, plan: TurnPlan) -> str:
    unit = "distinct tool" if checker.parallelCall_unit == "type" else "call"
    lines = [
        PLAN_HEADER,
        "Each tool alone and each required parallel group was previewed against the current constraints; "
        "no tools were run. Structurally feasible means no ordering, parallel or call-budget rule would be "
        "broken; it does not mean the call is useful, its arguments are valid, or it will succeed.",
    ]
    if plan.turns_left <= 0:
        lines.append("No assistant turns remain.")
        return _bounded(lines)

    after = plan.turns_left - 1
    turn = f"Next assistant turn: {plan.next_turn}"
    if not math.isfinite(plan.turns_left):
        lines.append(f"{turn}; no turn limit.")
    elif after == 0:
        lines.append(f"{turn} of at most {_num(checker.max_round)}. It is the last turn: "
                     "a tool call now would leave no turn for the final answer.")
    elif after == 1:
        lines.append(f"{turn} of at most {_num(checker.max_round)}. After a tool turn, only 1 turn "
                     "would remain, and it must be the final answer.")
    else:
        lines.append(f"{turn} of at most {_num(checker.max_round)}. After a tool turn, "
                     f"{_num(after)} turns would remain for the final answer.")

    total_left = checker.max_callTimes - checker.callTimes
    total_used = f"{_num(checker.callTimes)}/{_num(checker.max_callTimes)}"
    if after <= 0 or total_left <= 0:
        reason = ("no turn would remain for the final answer" if after <= 0
                  else f"the total call limit is reached ({total_used} used)")
        lines.append(f"No tool call is structurally feasible now: {reason}. Give the final answer in this turn.")
        lines.append(_final_line(checker, plan, unit))
        return _bounded(lines)

    singles = [a for a in plan.actions if not a.declared_group]
    groups = [a for a in plan.actions if a.declared_group]
    feasible = [a for a in singles if a.feasible]
    # A member whose only problem is a missing partner is covered by the group list.
    group_only = [a for a in singles if not a.feasible and a.categories == {PARALLEL}]
    blocked = [a for a in singles if not a.feasible and a.categories != {PARALLEL}]
    last_calls = [a.calls[0] for a in feasible if a.tool_calls_left_after.get(a.calls[0]) == 0]
    last_note = " Last allowed call for: " + ", ".join(last_calls) + "." if last_calls else ""
    if not blocked and not group_only:
        lines.append(f"Structurally feasible single calls: all {len(singles)} tools.{last_note}")
    elif len(feasible) > 8:
        lines.append("Structurally feasible single calls: every tool except the "
                     f"{_plural(len(singles) - len(feasible), 'tool')} named below.{last_note}")
    else:
        names = [f"{a.calls[0]} (last allowed call)" if a.calls[0] in last_calls else a.calls[0]
                 for a in feasible]
        lines.append("Structurally feasible single calls: " + (", ".join(names) or "none") + ".")
    if group_only:
        lines.append("Call only together with a full parallel group (see groups below): "
                     + ", ".join(a.calls[0] for a in group_only) + ".")
    if blocked:
        lines.append("Single calls to avoid now:")
        lines += [f"- {a.calls[0]}: {'; '.join(_reasons(checker, a, unit))}." for a in blocked[:MAX_SINGLE_LINES]]
        if len(blocked) > MAX_SINGLE_LINES:
            lines.append(f"- {len(blocked) - MAX_SINGLE_LINES} more tool(s) are blocked; follow the original instructions.")

    if groups:
        lines.append("Required parallel groups (a member may be called only in a turn that includes one of its groups in full):")
        minimum_unmet = checker.accum_max_parallelCallTypes < checker.min_parallelCallTypes
        for a in groups[:MAX_GROUP_LINES]:
            if a.feasible:
                status = f"structurally feasible; uses {_plural(len(a.calls), 'call')}"
                if math.isfinite(a.total_calls_left_after):
                    status += f", leaving {_num(a.total_calls_left_after)} of the total"
                if minimum_unmet and a.meets_parallel_minimum:
                    status += "; meets the parallel minimum"
            else:
                status = "not feasible now: " + "; ".join(_reasons(checker, a, unit))
            lines.append(f"- {' + '.join(a.calls)}: {status}.")
        if len(groups) > MAX_GROUP_LINES:
            lines.append(f"- {len(groups) - MAX_GROUP_LINES} more group(s) are in the original instructions.")
    if checker.accum_max_parallelCallTypes < checker.min_parallelCallTypes:
        lines.append(f"Parallel minimum unmet: some turn must include at least "
                     f"{_plural(checker.min_parallelCallTypes, unit)} (largest so far: "
                     f"{_num(checker.accum_max_parallelCallTypes)}).")
    if math.isfinite(checker.max_parallelCallTypes):
        lines.append(f"Per-turn parallel limit: at most {_plural(checker.max_parallelCallTypes, unit)}.")

    if math.isfinite(checker.max_callTimes):
        if total_left == 1:
            lines.append(f"Total tool calls: {total_used} used; one more call uses the last one, "
                         "after which only the final answer remains.")
        else:
            lines.append(f"Total tool calls: {total_used} used; a single call would leave {_num(total_left - 1)}.")
    else:
        lines.append("Total tool calls: no overall limit.")
    lines.append(_final_line(checker, plan, unit))
    return _bounded(lines)


def _issues(text: Optional[str], tool: Optional[str]) -> List[Issue]:
    text = text or ""
    marks = list(_ERROR_RE.finditer(text))
    if not marks:
        return [Issue("OTHER", tool, text.strip())] if text.strip() else []
    issues = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        issues.append(Issue(" ".join(mark.group(1).upper().split()), tool, text[mark.end():end].strip()))
    return issues


_REASON_ORDER = (ORDER, PARALLEL, TOOL_CAP, TOTAL_CAP, PARALLEL_CAP)


def _reasons(checker: Any, action: ActionPreview, unit: str) -> List[str]:
    reasons = []
    counts = Counter(action.calls)
    rank = lambda issue: (_REASON_ORDER.index(issue.category)
                          if issue.category in _REASON_ORDER else len(_REASON_ORDER))
    for issue in sorted(action.issues, key=rank):
        tool = issue.tool or "?"
        who = f"{tool} " if action.declared_group else ""
        if issue.category == ORDER:
            # Chains list every earlier member; the first ones are what to call next.
            needed = list(dict.fromkeys(_PREREQUISITE_RE.findall(issue.detail)))
            if len(needed) > 3:
                needed = needed[:2] + [f"{len(needed) - 2} more tools"]
            if len(needed) == 1:
                reasons.append(f"{who}requires {needed[0]} in an earlier turn")
            elif needed:
                reasons.append(f"{who}requires {', '.join(needed[:-1])} and {needed[-1]} in earlier turns")
            else:
                reasons.append(f"{who}breaks a tool-order rule")
        elif issue.category == PARALLEL:
            reasons.append(f"{who}call only together with a full parallel group (see groups below)")
        elif issue.category == TOOL_CAP:
            used = checker.callTimesPerTool.get(tool, 0)
            cap = checker.max_callTimesPerTool.get(tool, math.inf)
            if action.declared_group:
                reasons.append(f"{tool} has {_plural(max(0, cap - used), 'call')} left but the group needs {counts[tool]}")
            else:
                reasons.append(f"per-tool limit reached ({_num(used)}/{_num(cap)} used)")
        elif issue.category == TOTAL_CAP:
            left = max(0, checker.max_callTimes - checker.callTimes)
            reasons.append(f"needs {_plural(len(action.calls), 'call')} but only {_num(left)} "
                           f"remain{'s' if left == 1 else ''} in the total budget")
        elif issue.category == PARALLEL_CAP:
            reasons.append(f"exceeds the per-turn parallel limit (at most {_plural(checker.max_parallelCallTypes, unit)})")
        else:
            reasons.append(_brief(who + issue.detail))
    return list(dict.fromkeys(reasons))


def _final_line(checker: Any, plan: TurnPlan, unit: str) -> str:
    reasons = []
    for issue in plan.final_answer_issues:
        if issue.category == MIN_ROUND:
            reasons.append(f"requires at least {_plural(checker.min_round, 'turn')} "
                           f"(this would be turn {plan.next_turn})")
        elif issue.category == MIN_CALLS:
            reasons.append(f"requires at least {_plural(checker.min_callTimes, 'tool call')} "
                           f"({_num(checker.callTimes)} so far)")
        elif issue.category == MIN_PARALLEL:
            reasons.append(f"requires a turn with at least {_plural(checker.min_parallelCallTypes, unit)}")
        else:
            reasons.append(_brief(issue.detail))
    if reasons:
        return "Final answer now: too early; " + "; ".join(dict.fromkeys(reasons)) + "."
    return ("Final answer now: no turn, call-count or parallel minimum would be missed "
            "(length, format and content rules are not previewed).")


def _num(value: Any) -> str:
    if isinstance(value, float):
        if math.isinf(value):
            return "unlimited"
        if value.is_integer():
            return str(int(value))
    return str(value)


def _plural(count: Any, noun: str) -> str:
    return f"{_num(count)} {noun}" + ("" if count == 1 else "s")


def _brief(text: str, limit: int = 200) -> str:
    text = _MARKER_RE.sub("Constraint note:", " ".join(str(text).split()))
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _bounded(lines: List[str]) -> str:
    text = _MARKER_RE.sub("Constraint note:", "\n".join(lines))
    if len(text) > MAX_PLAN_CHARS:
        suffix = "\n[Preview shortened; the original instructions remain authoritative.]"
        text = text[:MAX_PLAN_CHARS - len(suffix)].rsplit("\n", 1)[0] + suffix
    return text
