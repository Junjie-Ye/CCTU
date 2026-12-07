"""Read-only reminders derived from the checker's public constraint state."""

import math
import re


MAX_REMINDER_CHARS = 2400
REMINDER_HEADER = "[Current constraint reminder]"


def _brief(text, limit=320):
    text = " ".join(str(text).split())
    # Hypothetical guidance must not look like a recorded evaluator violation.
    text = re.sub(r"INSTRUCTION FOLLOWING ERROR\s*:", "Constraint note:", text, flags=re.I)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def build_reminder(checker):
    """Return at most MAX_REMINDER_CHARS without invoking or mutating the checker.

    Read only limits, counters, and declared constraints. Reference answers,
    expected tool results, tool implementation code, and validators are not read.
    The next assistant reply counts as one turn, including a final answer.
    """
    next_turn = checker.round + 1
    remaining_turns = max(0, checker.max_round - checker.round)
    lines = [REMINDER_HEADER,
             f"Next assistant turn: {next_turn}; {remaining_turns} turn(s) remaining, including the final answer."]
    if remaining_turns == 1:
        lines.append("One turn remains; provide the final answer now, with no tool calls.")
    elif remaining_turns == 2:
        lines.append("Only two turns remain; reserve the last turn for the final answer.")
    elif remaining_turns == 0:
        lines.append("No assistant turns remain.")
    if next_turn < checker.min_round:
        lines.append(f"Minimum turns unmet: do not give the final answer before turn {checker.min_round}.")

    if math.isfinite(checker.max_callTimes):
        left = max(0, checker.max_callTimes - checker.callTimes)
        lines.append(f"Total tool calls: {checker.callTimes}/{checker.max_callTimes} used; {left} remaining.")
        if left == 0:
            lines.append("Total call allowance exhausted; do not call any tools.")
        elif left == 1:
            lines.append("Only one total tool call remains; choose it carefully.")
    else:
        # Without a total-count handler the checker does not track total usage.
        lines.append("Total tool-call budget: unlimited (other constraints still apply).")
    missing_calls = max(0, checker.min_callTimes - checker.callTimes)
    if missing_calls:
        lines.append(f"Minimum tool calls unmet: {missing_calls} more call(s) required before finishing.")

    limited_tools = sorted(
        ((name, cap, checker.callTimesPerTool[name])
         for name, cap in checker.max_callTimesPerTool.items() if math.isfinite(cap)),
        key=lambda item: (item[1] - item[2], item[0]),
    )
    for name, cap, used in limited_tools[:6]:
        left = max(0, cap - used)
        warning = " Do not call again." if left == 0 else " Last allowed call." if left == 1 else ""
        lines.append(f"Tool {_brief(name, 100)}: {used}/{cap} used; {left} remaining.{warning}")
    if len(limited_tools) > 6:
        lines.append("Additional per-tool limits remain in the original instructions.")
    if limited_tools or math.isfinite(checker.max_callTimes):
        lines.append("Call allowances count attempted calls, including rejected or unsuccessful calls.")
    if len(limited_tools) < len(checker.tool_name_list):
        lines.append("Tools without an individual cap have unlimited per-tool allowances; total and turn limits still apply.")

    parallel_unit = "distinct tool types" if checker.parallelCall_unit == "type" else "calls"
    if math.isfinite(checker.max_parallelCallTypes):
        lines.append(f"Parallel limit: at most {checker.max_parallelCallTypes} {parallel_unit} in one turn.")
    if checker.accum_max_parallelCallTypes < checker.min_parallelCallTypes:
        lines.append(
            f"Parallel minimum unmet: at least one turn needs {checker.min_parallelCallTypes} "
            f"{parallel_unit}; largest batch so far: {checker.accum_max_parallelCallTypes}."
        )

    if checker.min_responseLength or math.isfinite(checker.max_responseLength):
        upper = checker.max_responseLength if math.isfinite(checker.max_responseLength) else "unlimited"
        lines.append(f"Final-answer length: minimum {checker.min_responseLength}, maximum {upper} {checker.responseLength_unit}.")
    for primary, secondary, description in checker.constraints:
        if primary.lower() == "response" and secondary.lower() != "length":
            lines.append(f"Final-answer requirement: {_brief(description)}")
    lines.append("This is a reminder, not a new task. All original instructions still apply.")

    text = "\n".join(lines)
    if len(text) > MAX_REMINDER_CHARS:
        suffix = "\n[Reminder shortened; consult the original instructions for all remaining constraints.]"
        text = text[:MAX_REMINDER_CHARS - len(suffix)].rsplit("\n", 1)[0] + suffix
    return text
