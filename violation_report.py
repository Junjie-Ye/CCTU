"""Count constraint-violation feedback by category in generated transcripts.

Usage:
    python violation_report.py evaluation_results/qwen38/response.jsonl \
        evaluation_results/qwen38-planning/response.jsonl

Counts the checker feedback (tool and user messages) that the evaluator scores
as violations, using the evaluator's own marker. Each cell shows
"feedback messages (samples affected)". Compare runs that use the same model,
thinking mode and repetition settings. Files are only read.
"""

import argparse
from collections import Counter, defaultdict

from evaluation import _ERR_RE
from utils.utils import iter_jsonl


FOCUS = ("TOOL ORDER", "TOOL PARALLEL")


def count_violations(path):
    """Return (records, feedback messages per category, samples per category)."""
    messages, samples, records = Counter(), defaultdict(set), 0
    for row in iter_jsonl(path, fallback_encoding="cp1252"):
        records += 1
        for message in row.get("messages", []):
            content = message.get("content")
            if message.get("role") not in ("tool", "user") or not isinstance(content, str):
                continue
            for category in _ERR_RE.findall(content):
                category = " ".join(category.upper().split())
                messages[category] += 1
                samples[category].add(row["id"])
    return records, messages, {category: len(ids) for category, ids in samples.items()}


def main():
    parser = argparse.ArgumentParser(description="Compare violation feedback across response.jsonl files.")
    parser.add_argument("responses", nargs="+", help="response.jsonl files, for example a baseline and a planning run")
    args = parser.parse_args()

    results = [count_violations(path) for path in args.responses]
    seen = Counter()
    for _, messages, _ in results:
        seen.update(messages)
    categories = list(FOCUS) + [c for c, _ in seen.most_common() if c not in FOCUS]

    width = max(len(c) for c in categories)
    header = "".join(f"{f'[{i}]':>16}" for i in range(1, len(results) + 1))
    print(f"{'':<{width}}{header}")
    print(f"{'records':<{width}}" + "".join(f"{records:>16}" for records, _, _ in results))
    for category in categories:
        cells = "".join(f"{f'{messages[category]} ({samples.get(category, 0)})':>16}"
                        for _, messages, samples in results)
        print(f"{category:<{width}}{cells}")
    for i, path in enumerate(args.responses, 1):
        print(f"[{i}] {path}")
    print("Cells: feedback messages (samples affected).")


if __name__ == "__main__":
    main()
