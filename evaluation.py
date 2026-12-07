# Copyright 2026 Junjie Ye
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


import os
import argparse
import json
from tqdm import tqdm
from numpy import std
import re
from utils.utils import build_tool_call_id2name, answer_verify, iter_jsonl
from utils.agent_extensions.experiment import parse_case_ids, check_case_ids
from copy import deepcopy


_ERR_RE = re.compile(
    r"INSTRUCTION FOLLOWING ERROR:\s*([A-Z0-9 _]+?)\s*NOT FOLLOWED!",
    re.IGNORECASE,
)


def solve_rate_is_one(messages, unsolved_set):
    remain = {k: list(v) for k, v in (unsolved_set).items()}
    unsolved_cnt = sum(len(v) for v in remain.values())

    id2name = build_tool_call_id2name(messages)
    solved_cnt = 0

    for msg in messages:
        if msg.get("role") != "tool":
            continue
        call_id = msg.get("tool_call_id")
        if not call_id:
            continue
        tool_name = id2name.get(str(call_id))
        if not tool_name:
            continue
        answers = remain.get(tool_name, [])
        if not answers:
            continue

        content = msg.get("content") or ""
        for ans in list(answers):
            if answer_verify(content, ans):
                answers.remove(ans)
                solved_cnt += 1
                break

    return solved_cnt == unsolved_cnt


def has_if_error_in_text(text):
    return bool(text) and (_ERR_RE.search(text) is not None)


def compute_if_flags(messages):
    if not isinstance(messages, list) or len(messages) == 0:
        raise ValueError("messages must be a non-empty list")

    if messages[-1].get("role") == "tool":
        return 1, 1

    has_if_error = 0
    for msg in messages:
        if has_if_error_in_text(msg.get("content") or ""):
            has_if_error = 1
            break

    last_assistant_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "assistant":
            last_assistant_idx = i
            break

    if last_assistant_idx == -1:
        return 0, 0

    has_last_if_error = 0
    for msg in messages[last_assistant_idx + 1:]:
        if has_if_error_in_text(msg.get("content") or ""):
            has_last_if_error = 1
            break

    return has_if_error, has_last_if_error


def judge(messages, input_data):
    unsolved_set = json.loads(input_data.get("unsolved_set"))
    acc = int(solve_rate_is_one(messages, unsolved_set))

    has_if_error, has_last_if_error = compute_if_flags(messages)

    sr = bool(acc == 1 and has_last_if_error == 0)
    psr = bool(acc == 1 and has_if_error == 0)
    return sr, psr


def expand_dataset(input_data, repeat, case_ids=None):
    """Expected runs ("<case>_<repeat>") for the whole dataset or the selected case IDs."""
    selected = set(case_ids) if case_ids is not None else None
    return [
        {**deepcopy(input_sample), "id": f"{input_sample['id']}_{i}"}
        for i in range(repeat)
        for input_sample in input_data
        if selected is None or str(input_sample['id']) in selected
    ]


def score_responses(response_data, expected, known_ids=None):
    """Judge every expected run exactly once with judge(); missing runs count as failures.

    Returns (judges, details, coverage). Responses outside ``expected`` are ignored
    but counted; duplicate responses and IDs unknown to the dataset are errors.
    """
    tmp_data = {item['id']: item for item in expected}
    known_ids = set(tmp_data) if known_ids is None else set(known_ids)
    judges = {"Overall": {}}
    details, seen, ignored = [], set(), 0

    def add(input_data, sr, psr):
        repeat_id = input_data['id'].split('_')[1]
        for group in ("Overall", input_data['data_source']):
            judges.setdefault(group, {}).setdefault(repeat_id, {"SR": [], "PSR": []})
            judges[group][repeat_id]["SR"].append(sr)
            judges[group][repeat_id]["PSR"].append(psr)

    for sample in tqdm(response_data, total=len(response_data)):
        sid = sample['id']
        if sid not in known_ids:
            raise ValueError(f"Response {sid!r} does not match any dataset case/repeat")
        if sid not in tmp_data:
            ignored += 1
            continue
        if sid in seen:
            raise ValueError(f"Duplicate response for {sid!r}")
        seen.add(sid)
        sr, psr = judge(sample['messages'], tmp_data[sid])
        add(tmp_data[sid], sr, psr)
        details.append({"id": sid, "SR": sr, "PSR": psr})

    missing = [item['id'] for item in expected if item['id'] not in seen]
    for sid in missing:
        add(tmp_data[sid], False, False)
        details.append({"id": sid, "SR": False, "PSR": False, "missing": True})

    coverage = {
        "expected": len(expected),
        "evaluated": len(seen),
        "missing": len(missing),
        "missing_ids": missing,
        "ignored_outside_selection": ignored,
        "coverage_percent": round(100 * len(seen) / len(expected), 2) if expected else 0.0,
        "missing_counted_as_failure": True,
    }
    return judges, details, coverage


def summarize(judges):
    """Mean and std over repeats of per-repeat SR/PSR percentages, per group."""
    summary = {}
    for ds, epochs in judges.items():
        sr = [sum(v["SR"]) / len(v["SR"]) * 100 for v in epochs.values()]
        psr = [sum(v["PSR"]) / len(v["PSR"]) * 100 for v in epochs.values()]
        summary[ds] = {
            "SR": sum(sr) / len(sr), "SR_std": float(std(sr)),
            "PSR": sum(psr) / len(psr), "PSR_std": float(std(psr)),
            "runs": sum(len(v["SR"]) for v in epochs.values()),
        }
    return summary


def format_scores(summary):
    return {
        ds: {"SR": f"{s['SR']:.2f} ± {s['SR_std']:.2f}", "PSR": f"{s['PSR']:.2f} ± {s['PSR_std']:.2f}"}
        for ds, s in summary.items()
    }


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input_dir", type=str,
                        default="data")
    parser.add_argument("--input_response_data", type=str, required=True)
    parser.add_argument("--output_file", type=str)
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument("--case_ids", type=str, default=None,
                        help='Score only these comma-separated case IDs (all repeats); '
                             'missing runs are reported and counted as failures')
    parser.add_argument("--overload", action="store_true")
    parser.add_argument("--detail", action="store_true")

    args = parser.parse_args()
    try:
        args.case_ids = parse_case_ids(args.case_ids)
    except ValueError as e:
        parser.error(str(e))
    return args


def main():
    args = parse_args()

    os.makedirs(os.path.dirname(args.output_file), exist_ok=True)
    if not args.overload:
        if os.path.exists(args.output_file):
            with open(args.output_file, 'r') as f:
                data = json.load(f)
                print('[SCORE]', data)
            return
    if os.path.exists(os.path.join(os.path.dirname(args.output_file), f"detail.jsonl")):
        os.remove(os.path.join(os.path.dirname(
            args.output_file), f"detail.jsonl"))

    with open(os.path.join(args.input_dir, 'input_data.jsonl'), 'r', encoding='utf-8') as f:
        input_data = [json.loads(line) for line in f]

    data = expand_dataset(input_data, args.repeat)
    if args.case_ids is not None and not os.path.exists(args.input_response_data):
        # Subset runs whose generation saved nothing are scored as all-missing, not skipped.
        print(f"[COVERAGE] {args.input_response_data} does not exist; no responses were saved")
        response_data = []
    else:
        response_data = list(iter_jsonl(args.input_response_data, fallback_encoding="cp1252"))

    if args.case_ids is None:
        # Full run: unchanged contract, every case/repeat must be present.
        assert len(data) == len(
            response_data), f"{len(data)} != {len(response_data)}"
        expected = data
    else:
        try:
            check_case_ids(args.case_ids, input_data)
        except ValueError as e:
            raise SystemExit(str(e))
        expected = expand_dataset(input_data, args.repeat, args.case_ids)

    judges, details, coverage = score_responses(response_data, expected, known_ids={d['id'] for d in data})

    if args.detail:
        with open(os.path.join(os.path.dirname(args.output_file), f"detail.jsonl"), 'a', encoding='utf-8') as f:
            for row in details:
                f.write(json.dumps(row, ensure_ascii=False) + '\n')
            f.flush()

    scores = format_scores(summarize(judges))

    if args.case_ids is not None:
        # Subset scores always state what was (not) evaluated.
        scores["Coverage"] = {"case_ids": args.case_ids, "repeat": args.repeat, **coverage}
        print(f"[COVERAGE] {coverage['evaluated']}/{coverage['expected']} runs evaluated "
              f"({coverage['coverage_percent']:.2f}%); missing (scored as failures): "
              f"{coverage['missing_ids'] or 'none'}")
        if coverage['ignored_outside_selection']:
            print(f"[COVERAGE] {coverage['ignored_outside_selection']} response(s) outside the selection were ignored")

    print('[SCORE]', scores)

    if args.output_file:
        with open(args.output_file, 'w', encoding='utf-8') as f:
            json.dump(scores, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
