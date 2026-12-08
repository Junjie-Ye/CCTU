"""Targeted recovery guidance and repeated-failure detection.

Entry point for the experiment modes (``--recovery``, see experiment.py):

    build_recovery(checker, messages) -> str | None

The tracker only *reads* what the conversation loop already produced: the
assistant messages and the feedback messages returned by the checker, the
argument checker and the tool executor. It never edits those messages, never
changes call IDs, never mutates the checker, never reads reference data, and
never issues requests itself. Its output is a short, separate guidance text
shown before the model's next normal turn, so every correction is still a
counted assistant turn and every original violation stays in the transcript
(a corrected case still fails PSR).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple


RECOVERY_HEADER = "[Recovery guidance]"
MAX_GUIDANCE_CHARS = 1500
MAX_NOTES = 6

# Same marker evaluation.py uses to detect instruction-following violations.
_ERR_RE = re.compile(r"INSTRUCTION FOLLOWING ERROR:\s*([A-Z0-9 _]+?)\s*NOT FOLLOWED!", re.I)

_NO_RESULT_RE = re.compile(
    r"\bno (?:results?|data|matches|matching \w+|records?|entries|information|events?|items?)"
    r"(?: (?:were |was )?(?:found|available|returned))?\b"
    r"|\bno\s+(?:[\w'-]+\s+){1,3}(?:was |were )?(?:found|available|returned)\b"
    r"|\bnot found\b|\bcould not (?:find|locate)\b|\bcouldn't (?:find|locate)\b"
    r"|\bnothing (?:was )?found\b|\bzero results\b",
    re.I,
)
_TOOL_ERROR_RE = re.compile(r"^\s*(?:error\b|an error occur)", re.I)
_REQUIRED_RE = re.compile(r"\brequired\b|\bmissing\b", re.I)
_LENGTH_RE = re.compile(r"too (long|short): (\d+), (?:max|min) is (\d+)", re.I)

# Categories, also used by tests.
MISSING_ARGUMENT = "missing_argument"
INVALID_ARGUMENT = "invalid_argument"
UNKNOWN_TOOL = "unknown_tool"
BAD_JSON_ARGUMENTS = "bad_json_arguments"
LIMIT_EXHAUSTED = "limit_exhausted"
PARALLEL_LIMIT = "parallel_limit"
ORDER = "order"
NO_RESULT = "no_result"
TOOL_ERROR = "tool_error"
FORMAT = "format"
LENGTH = "length"
PUNCTUATION = "punctuation"
IDENTIFIERS = "identifiers"
PREMATURE_FINAL = "premature_final"


def _safe(text: Any, limit: int = 160) -> str:
    """Single-line, bounded text that can never look like an evaluator violation."""
    text = " ".join(str(text).split())
    text = re.sub(r"INSTRUCTION FOLLOWING ERROR\s*:", "", text, flags=re.I)
    text = re.sub(r"NOT FOLLOWED!", "not met.", text, flags=re.I)
    text = text.strip()
    return text if len(text) <= limit else text[:limit - 3] + "..."


def normalize_arguments(raw: Any) -> str:
    """Canonical form of a call's JSON arguments (key order and spacing ignored)."""
    if isinstance(raw, (dict, list)):
        value = raw
    else:
        try:
            value = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return " ".join(str(raw).split())
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _error_kinds(text: str) -> List[str]:
    return [" ".join(k.upper().split()) for k in _ERR_RE.findall(text or "")]


def _is_no_result(text: str) -> bool:
    stripped = (text or "").strip()
    if stripped.lower() in ("", "[]", "{}", "null", "none", '""'):
        return True
    try:
        value = json.loads(stripped)
    except ValueError:
        value = None
    if isinstance(value, (list, dict)) and not value:
        return True
    if isinstance(value, dict) and len(value) == 1:
        only = next(iter(value.values()))
        if isinstance(only, (list, dict)) and not only:
            return True
        if isinstance(only, str) and _NO_RESULT_RE.search(only):
            return True
    # Long payloads that merely mention "not found" somewhere are real results.
    return len(stripped) <= 200 and bool(_NO_RESULT_RE.search(stripped))


def _is_tool_error(text: str) -> bool:
    stripped = (text or "").strip()
    if _TOOL_ERROR_RE.search(stripped):
        return True
    try:
        value = json.loads(stripped)
    except ValueError:
        return bool(re.match(r"^\{\s*['\"]error['\"]\s*:", stripped))
    return isinstance(value, dict) and "error" in value and len(value) <= 2


def classify_tool_feedback(content: Any) -> Tuple[Optional[str], Dict[str, Any]]:
    """Return (category, details) for one tool message, or (None, {}) on success."""
    text = "" if content is None else str(content)
    kinds = _error_kinds(text)

    if any(k in ("MAX CALL TIMES", "MAX CALLS PER TOOL") for k in kinds):
        return LIMIT_EXHAUSTED, {"total": "MAX CALL TIMES" in kinds}
    if "MAX PARALLEL CALLS" in kinds:
        return PARALLEL_LIMIT, {}
    if "TOOL ARGUMENTS" in kinds:
        match = re.search(r"missing required argument\(s\): ([^\n]+)", text)
        if match:
            return MISSING_ARGUMENT, {"args": [a.strip() for a in match.group(1).split(",") if a.strip()]}
        match = re.search(r"extra argument\(s\): ([^\n]+)", text)
        if match:
            return INVALID_ARGUMENT, {"extra": [a.strip() for a in match.group(1).split(",") if a.strip()]}
        if "does not exist" in text:
            return UNKNOWN_TOOL, {}
        if "invalid JSON arguments" in text or "expected JSON object" in text:
            return BAD_JSON_ARGUMENTS, {}
        return INVALID_ARGUMENT, {}
    if "TOOL ORDER" in kinds or "TOOL PARALLEL" in kinds:
        return ORDER, {"parallel": "TOOL PARALLEL" in kinds}
    if kinds:
        return TOOL_ERROR, {}

    if _is_tool_error(text):
        if _REQUIRED_RE.search(text):
            names = re.findall(r"'([A-Za-z_][\w]*)'", text)
            return MISSING_ARGUMENT, {"args": names[:4]}
        if _NO_RESULT_RE.search(text):
            return NO_RESULT, {}
        return TOOL_ERROR, {}
    if _is_no_result(text):
        return NO_RESULT, {}
    return None, {}


def classify_final_feedback(content: Any) -> List[str]:
    """Categories found in the checker's user-role feedback on a final answer."""
    categories = []
    for kind in _error_kinds("" if content is None else str(content)):
        if kind == "FORMAT":
            categories.append(FORMAT)
        elif kind in ("MAX LENGTH", "MIN LENGTH"):
            categories.append(LENGTH)
        elif kind == "PUNCTUATION":
            categories.append(PUNCTUATION)
        elif kind == "IDENTIFIERS":
            categories.append(IDENTIFIERS)
        elif kind in ("MIN ROUND", "MIN CALL TIMES", "MIN PARALLEL CALLS"):
            categories.append(PREMATURE_FINAL)
    return list(dict.fromkeys(categories))


_FENCE_RE = re.compile(r"```[\w-]*\s*\n?(.*?)\n?```", re.S)


def _fenced_body(answer: str) -> Optional[str]:
    match = _FENCE_RE.search(answer or "")
    return match.group(1).strip() if match else None


@dataclass
class RecoveryTracker:
    """Per-conversation tracker. Call observe() after each checked turn and
    guidance() before the next request."""

    failures: Dict[Tuple[str, str], int] = field(default_factory=dict)
    final_failures: Dict[str, int] = field(default_factory=dict)
    _notes: List[str] = field(default_factory=list)

    # ---- observation ----
    def observe(self, assistant_message: Dict[str, Any], feedback: Iterable[Dict[str, Any]]) -> None:
        """Record this turn's outcome. Inputs are read, never modified."""
        feedback = list(feedback or [])
        tool_calls = assistant_message.get("tool_calls") or []
        notes: List[str] = []
        if tool_calls:
            notes = self._observe_tool_turn(tool_calls, feedback)
        else:
            notes = self._observe_final_turn(assistant_message.get("content") or "", feedback)
        self._notes = list(dict.fromkeys(notes))

    def _observe_tool_turn(self, tool_calls, feedback) -> List[str]:
        by_id: Dict[str, List[str]] = {}
        for msg in feedback:
            if msg.get("role") == "tool" and msg.get("tool_call_id"):
                by_id.setdefault(str(msg["tool_call_id"]), []).append(str(msg.get("content") or ""))

        notes: List[str] = []
        total_exhausted = False
        for call in tool_calls:
            fn = call.get("function") or {}
            name = str(fn.get("name") or "")
            key = (name, normalize_arguments(fn.get("arguments")))
            content = "\n".join(by_id.get(str(call.get("id") or ""), []))
            category, details = classify_tool_feedback(content)
            if category is None:
                continue
            count = self.failures.get(key, 0) + 1
            self.failures[key] = count
            if category == LIMIT_EXHAUSTED and details.get("total"):
                total_exhausted = True
            notes.append(self._tool_note(name, key[1], category, details, count))

        if total_exhausted:
            # Any other advice would only spend more turns; answer instead.
            return ["The total tool-call limit is used up. Do not call any more tools; "
                    "give the final answer now using the results you already have."]
        return notes

    def _tool_note(self, name, args, category, details, count) -> str:
        tool = f"`{_safe(name, 60)}`"
        if category == LIMIT_EXHAUSTED:
            return f"The call limit for {tool} is used up. Do not call {tool} again; use other tools or answer."
        if category == PARALLEL_LIMIT:
            return "Too many tool calls in one turn. Make fewer calls per turn."
        if category == ORDER:
            if details.get("parallel"):
                return f"{tool} must be called in the same turn as its required partner tools; call them together."
            return f"{tool} was called too early. First call the tools the instructions require before it."
        if category == UNKNOWN_TOOL:
            return f"{tool} is not an available tool. Use only tools from the provided list."
        if category == BAD_JSON_ARGUMENTS:
            return f"Arguments for {tool} must be one valid JSON object (no code fences, comments or trailing text)."

        if count >= 2:
            prefix = (f"{tool} failed {count} times with the same arguments {_safe(args, 120)}. "
                      "Do not repeat these unchanged arguments; ")
        else:
            prefix = ""
        if category == MISSING_ARGUMENT:
            missing = ", ".join(_safe(a, 40) for a in details.get("args") or [])
            what = f"include the required argument(s) {missing}" if missing else "include every required argument"
            return prefix + f"{what} when calling {tool}." if prefix else f"Call {tool} again and {what}."
        if category == INVALID_ARGUMENT:
            extra = details.get("extra")
            if extra:
                fix = f"remove unsupported argument(s) {', '.join(_safe(a, 40) for a in extra)} from {tool}"
            else:
                fix = f"change the argument values for {tool} to match its schema and the error message"
            return prefix + fix + "." if prefix else fix[0].upper() + fix[1:] + "."
        if category == NO_RESULT:
            fix = ("try corrected or broader argument values, or another tool" if not prefix
                   else "try different argument values or another tool")
            return prefix + fix + "." if prefix else f"{tool} returned no result for these arguments; {fix}."
        # TOOL_ERROR
        fix = "read the tool's error message and fix the arguments it names"
        return prefix + fix + "." if prefix else f"{tool} returned an error; {fix} before calling it again."

    def _observe_final_turn(self, answer: str, feedback) -> List[str]:
        notes: List[str] = []
        for msg in feedback:
            if msg.get("role") != "user":
                continue
            content = str(msg.get("content") or "")
            for category in classify_final_feedback(content):
                count = self.final_failures.get(category, 0) + 1
                self.final_failures[category] = count
                note = self._final_note(category, answer, content)
                if count >= 2:
                    note += " The previous answer failed this same check, so change it, not just reword it."
                notes.append(note)
        return notes

    def _final_note(self, category, answer, content) -> str:
        if category == FORMAT:
            body = _fenced_body(answer)
            if body is not None:
                try:
                    json.loads(body)
                    return "Return raw JSON without code fences."
                except ValueError:
                    return "Remove the code fences and return only the required format."
            detail = re.search(r"FORMAT NOT FOLLOWED!\s*(.+)", content)
            hint = f" Detail: {_safe(detail.group(1))}" if detail and detail.group(1).strip() else ""
            return "Rewrite only the formatting of the final answer to match the required format exactly." + hint
        if category == LENGTH:
            match = _LENGTH_RE.search(content)
            if match:
                direction, _, bound = match.groups()
                unit = "words" if "(words)" in content else "characters"
                if direction.lower() == "long":
                    return f"Shorten the final answer to at most {bound} {unit}."
                return f"Expand the final answer to at least {bound} {unit}."
            return "Adjust the final answer length to the required range."
        if category == PUNCTUATION:
            detail = re.search(r"PUNCTUATION NOT FOLLOWED!\s*(.+)", content)
            hint = f" Detail: {_safe(detail.group(1))}" if detail else ""
            return "Fix the punctuation of the final answer as the instructions require." + hint
        if category == IDENTIFIERS:
            detail = re.search(r"IDENTIFIERS NOT FOLLOWED!\s*(.+)", content)
            hint = f" Detail: {_safe(detail.group(1))}" if detail else ""
            return "Add the required identifiers/markers to the final answer." + hint
        # PREMATURE_FINAL
        return "The final answer came too early. Continue with the required tool calls or turns before answering."

    # ---- output ----
    def guidance(self) -> Optional[str]:
        """Guidance for the next turn, or None when the last turn had no failure.

        Pure: calling it repeatedly (e.g. on API retries) returns the same text.
        """
        if not self._notes:
            return None
        lines = [RECOVERY_HEADER]
        lines += [f"- {note}" for note in self._notes[:MAX_NOTES]]
        if len(self._notes) > MAX_NOTES:
            lines.append("- Further failures: see the messages above.")
        lines.append("The original error messages above still apply; this is only a suggested next step.")
        text = "\n".join(lines)
        if len(text) > MAX_GUIDANCE_CHARS:
            text = text[:MAX_GUIDANCE_CHARS - 3].rsplit("\n", 1)[0] + "\n..."
        return text


def build_recovery(checker: Any, messages: List[Dict[str, Any]]) -> Optional[str]:
    """Hook for experiment.ExtensionSet: guidance for the turn that just ended.

    ``messages`` is a copy of the transcript so far. The tracker is rebuilt from
    it on every call, so repeated failures are counted across the whole
    conversation and API retries get the same text. ``checker`` is not used:
    everything needed is already in the recorded feedback.
    """
    tracker = RecoveryTracker()
    turn: Optional[Dict[str, Any]] = None
    feedback: List[Dict[str, Any]] = []
    for message in messages or []:
        role = message.get("role")
        if role == "assistant":
            if turn is not None:
                tracker.observe(turn, feedback)
            turn, feedback = message, []
        elif turn is not None and role in ("tool", "user"):
            feedback.append(message)
    if turn is None:
        return None
    tracker.observe(turn, feedback)
    return tracker.guidance()
