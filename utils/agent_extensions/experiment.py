"""Experiment modes: independent opt-in extensions around the unchanged benchmark.

Ownership: this module and the small hooks in response_generator.py belong to the
experiment integration. Planning and recovery live in their own modules and only
need to provide the functions below; nothing else in the pipeline changes.

    utils/agent_extensions/planning.py
        def build_plan(checker, messages) -> str | None

    utils/agent_extensions/recovery.py
        def build_recovery(checker, messages) -> str | None

Both hooks are called once per assistant turn, before the model request (API
retries reuse the result). ``messages`` is a deep copy of the transcript so far,
including tool results and checker feedback from the previous turn. ``checker`` is
the live DialogueConstraintChecker: read its public limits and counters, never
mutate it, and never read reference data (sample["answer"], sample["unsolved_set"]
or sample["codes"]). Return None to add nothing for this turn. Returned text is
added as one user message that stays in the transcript and in all later requests,
prefixed with the extension header. Evaluator error markers are neutralised so
guidance can never be scored as a constraint violation.

Constraint reminders (reminders.py) keep their existing behaviour: rebuilt every
turn, only the latest one is sent, and it is always the last request message.
"""

import hashlib
import importlib
import json
import re
from copy import deepcopy


# CLI flag / record field, short mode name. Order defines mode naming and output order.
EXTENSIONS = (
    ("constraint_reminders", "reminders"),
    ("planning", "planning"),
    ("recovery", "recovery"),
)
FLAG_NAMES = tuple(flag for flag, _ in EXTENSIONS)
MODE_ORDER = ("baseline", "reminders", "planning", "recovery", "combined")

PLANNING_HEADER = "[Planning guidance]"
RECOVERY_HEADER = "[Recovery guidance]"

# (flag, module, function, header) for the persistent extensions, in insertion order.
_PERSISTENT_HOOKS = (
    ("planning", "utils.agent_extensions.planning", "build_plan", PLANNING_HEADER),
    ("recovery", "utils.agent_extensions.recovery", "build_recovery", RECOVERY_HEADER),
)

_ERROR_MARKER = re.compile(r"INSTRUCTION FOLLOWING ERROR\s*:", re.I)


def flags_from(obj):
    """Read extension flags from argparse args, a dict, or a saved record (missing = False)."""
    get = obj.get if isinstance(obj, dict) else (lambda key, default=False: getattr(obj, key, default))
    return {flag: bool(get(flag, False)) for flag in FLAG_NAMES}


def mode_name(flags):
    enabled = [short for flag, short in EXTENSIONS if flags.get(flag)]
    if not enabled:
        return "baseline"
    if len(enabled) == len(EXTENSIONS):
        return "combined"
    return "+".join(enabled)


def flags_for_mode(mode):
    if mode == "baseline":
        return {flag: False for flag in FLAG_NAMES}
    if mode == "combined":
        return {flag: True for flag in FLAG_NAMES}
    parts = set(mode.split("+"))
    known = {short: flag for flag, short in EXTENSIONS}
    if not parts or parts - set(known):
        raise ValueError(f"Unknown mode {mode!r}; use baseline, combined or a '+' list of {sorted(known)}")
    return {flag: known_short in parts for known_short, flag in known.items()}


def parse_case_ids(text):
    """'0, 4,17' -> ['0', '4', '17'] (order kept, duplicates rejected). None stays None."""
    if text is None:
        return None
    ids = [part for part in re.split(r"[\s,]+", str(text).strip()) if part]
    if not ids:
        raise ValueError("--case_ids is empty")
    bad = [i for i in ids if not i.isdigit()]
    if bad:
        raise ValueError(f"--case_ids must be dataset case IDs (integers), got {bad}")
    ids = [str(int(i)) for i in ids]
    dupes = sorted({i for i in ids if ids.count(i) > 1}, key=int)
    if dupes:
        raise ValueError(f"--case_ids contains duplicates: {dupes}")
    return ids


def check_case_ids(case_ids, input_data):
    known = {str(row["id"]) for row in input_data}
    unknown = [i for i in case_ids or [] if i not in known]
    if unknown:
        raise ValueError(f"Case IDs not in the dataset: {unknown}")


def dataset_fingerprint(input_data):
    """Content hash independent of line endings and file encoding."""
    digest = hashlib.sha256()
    for row in input_data:
        digest.update(json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


class ExtensionSet:
    """Resolved hooks for one run. With every flag off it is inert."""

    def __init__(self, flags, persistent_hooks=None):
        self.flags = dict(flags)
        self.reminders = self.flags.get("constraint_reminders", False)
        self.persistent = []
        for flag, module, function, header in _PERSISTENT_HOOKS:
            if not self.flags.get(flag):
                continue
            hook = (persistent_hooks or {}).get(flag) or _load_hook(flag, module, function)
            self.persistent.append((flag, header, hook))

    @classmethod
    def from_args(cls, args):
        existing = getattr(args, "extensions", None)
        if isinstance(existing, ExtensionSet):
            return existing
        return cls(flags_from(args))

    @property
    def enabled(self):
        return self.reminders or bool(self.persistent)

    def prepare_request(self, messages, checker, transient_indices):
        """Mutate the transcript for this turn and return the request message list.

        Baseline (no extension) returns ``messages`` itself, exactly as before.
        """
        if not self.enabled:
            return messages
        for flag, header, hook in self.persistent:
            try:
                text = hook(checker, deepcopy(messages))
            except Exception as e:
                raise RuntimeError(f"{flag} extension failed: {type(e).__name__}: {e}") from e
            if text is not None and str(text).strip():
                messages.append({"role": "user", "content": _wrap(header, text)})
        request = [m for i, m in enumerate(messages) if i not in transient_indices]
        if self.reminders:
            from .reminders import build_reminder
            # Keep guidance in the saved transcript, but send only the latest
            # reminder so obsolete budgets do not accumulate in model context.
            reminder = {"role": "user", "content": build_reminder(checker)}
            transient_indices.add(len(messages))
            messages.append(reminder)
            request.append(reminder)
        return request


def _wrap(header, text):
    text = _ERROR_MARKER.sub("Constraint note:", str(text).strip())
    return text if text.startswith(header) else f"{header}\n{text}"


def _load_hook(flag, module, function):
    try:
        loaded = importlib.import_module(module)
    except ModuleNotFoundError as e:
        if e.name != module:
            raise
        raise SystemExit(
            f"--{flag} needs {module.replace('.', '/')}.py defining {function}(checker, messages); "
            f"it does not exist yet."
        ) from None
    hook = getattr(loaded, function, None)
    if not callable(hook):
        raise SystemExit(f"--{flag}: {module} must define {function}(checker, messages)")
    return hook
