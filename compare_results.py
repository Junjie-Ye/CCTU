"""Compare baseline and extension runs: overall/per-scenario SR and PSR, turns, tool calls.

Each run directory holds response.jsonl and (for runs made by response_generator.py)
run_config.json. Scoring reuses evaluation.judge() unchanged. Missing runs are listed
and counted as failures, never dropped.

    python compare_results.py --experiment_dir evaluation_results/qwen38-exp
    python compare_results.py --runs evaluation_results/qwen38 evaluation_results/qwen38-reminders \
        --case_ids 0,4,17 --output evaluation_results/cmp/comparison
"""

import argparse
import csv
import json
import os

from evaluation import expand_dataset, score_responses, summarize
from utils.agent_extensions.experiment import (
    MODE_ORDER, flags_from, mode_name, parse_case_ids, check_case_ids, dataset_fingerprint,
)
from utils.utils import iter_jsonl


RUN_CONFIG = "run_config.json"
RESPONSES = "response.jsonl"
SCENARIOS = ("Single-Hop", "Parallel Single-Hop", "Multi-Hop", "Parallel Multi-Hop")
# Settings that must agree for two runs to be comparable.
COMPARABLE_KEYS = ("model", "served_model", "thinking", "repeat", "max_turns", "dataset_sha256")


def transcript_stats(messages, prompt_len):
    """Assistant turns and tool calls made by the model (the original prompt is excluded)."""
    produced = messages[prompt_len:]
    assistant = [m for m in produced if m.get("role") == "assistant"]
    return len(assistant), sum(len(m.get("tool_calls") or []) for m in assistant)


def load_run(path, input_data, repeat_override=None):
    responses_path = os.path.join(path, RESPONSES)
    config_path = os.path.join(path, RUN_CONFIG)
    if not os.path.exists(responses_path) and not os.path.exists(config_path):
        raise SystemExit(f"{path}: neither {RESPONSES} nor {RUN_CONFIG}")
    warnings = []
    if os.path.exists(responses_path):
        rows = list(iter_jsonl(responses_path, fallback_encoding="cp1252"))
    else:
        # The run started but saved nothing (e.g. every case failed): report 0% coverage.
        rows = []
        warnings.append(f"no {RESPONSES}: no case was saved; every expected run counts as a failure")
    config = None
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
    modes = {mode_name(flags_from(r)) for r in rows}
    if len(modes) > 1:
        raise SystemExit(f"{path}: response.jsonl mixes modes {sorted(modes)}")
    experiment = (config or {}).get("experiment", {})
    record_mode = next(iter(modes)) if modes else None
    mode = experiment.get("mode") or record_mode or "baseline"
    if record_mode is not None and record_mode != mode:
        raise SystemExit(f"{path}: run_config says {mode} but responses are {record_mode}")
    if config is None:
        warnings.append("no run_config.json (legacy run); mode inferred from records")
    repeat = repeat_override or experiment.get("repeat")
    if repeat is None:
        repeat = 1 + max((int(r["id"].split("_")[1]) for r in rows), default=0)
        warnings.append(f"repeat inferred from response IDs: {repeat}")
    if experiment.get("dataset_sha256") not in (None, dataset_fingerprint(input_data)):
        warnings.append("dataset differs from the one used for generation")
    return {
        "name": os.path.basename(os.path.normpath(path)), "path": path, "rows": rows, "mode": mode,
        "flags": experiment.get("extensions") or flags_from(rows[0] if rows else {}),
        "repeat": repeat, "config": config, "warnings": warnings,
        "selection": ((config or {}).get("selection") or {}).get("case_ids"),
    }


def analyse(run, input_data, case_ids):
    known = {d["id"] for d in expand_dataset(input_data, run["repeat"])}
    expected = expand_dataset(input_data, run["repeat"], case_ids)
    judges, details, coverage = score_responses(run["rows"], expected, known_ids=known)
    summary = summarize(judges)

    by_id = {item["id"]: item for item in expected}
    stats = {}
    for row in run["rows"]:
        if row["id"] not in by_id:
            continue
        sample = by_id[row["id"]]
        turns, calls = transcript_stats(row["messages"], len(sample["messages"]))
        for group in ("Overall", sample["data_source"]):
            acc = stats.setdefault(group, [0, 0, 0])
            acc[0] += 1
            acc[1] += turns
            acc[2] += calls
    scenarios = {}
    for group in ("Overall",) + tuple(s for s in SCENARIOS if s in summary) + tuple(
            sorted(s for s in summary if s not in SCENARIOS and s != "Overall")):
        if group not in summary:
            continue
        n, turns, calls = stats.get(group, [0, 0, 0])
        s = summary[group]
        scenarios[group] = {
            "SR": round(s["SR"], 2), "SR_std": round(s["SR_std"], 2),
            "PSR": round(s["PSR"], 2), "PSR_std": round(s["PSR_std"], 2),
            "expected_runs": s["runs"], "evaluated_runs": n,
            "avg_turns": round(turns / n, 2) if n else None,
            "avg_tool_calls": round(calls / n, 2) if n else None,
        }
    return scenarios, coverage, details


def comparable_settings(run):
    experiment = (run["config"] or {}).get("experiment", {})
    return {k: experiment.get(k, run["repeat"] if k == "repeat" else None) for k in COMPARABLE_KEYS}


def discover(experiment_dir):
    found = [os.path.join(experiment_dir, d) for d in os.listdir(experiment_dir)
             if any(os.path.isfile(os.path.join(experiment_dir, d, f)) for f in (RESPONSES, RUN_CONFIG))]
    rank = {m: i for i, m in enumerate(MODE_ORDER)}
    return sorted(found, key=lambda p: (rank.get(os.path.basename(p), len(rank)), os.path.basename(p)))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--experiment_dir", help="Directory with one sub-directory per mode")
    parser.add_argument("--runs", nargs="+", help="Explicit run directories (first baseline run is the reference)")
    parser.add_argument("--input_dir", default="data")
    parser.add_argument("--case_ids", default=None,
                        help="Compare only these case IDs; default: the selection saved in run_config.json, else all")
    parser.add_argument("--repeat", type=int, default=None, help="Override repeat for runs without run_config.json")
    parser.add_argument("--baseline", default=None, help="Run name used for deltas (default: the baseline mode)")
    parser.add_argument("--output", default=None,
                        help="Output path prefix (default: <experiment_dir>/comparison); writes .json and .csv")
    args = parser.parse_args()
    if bool(args.experiment_dir) == bool(args.runs):
        parser.error("give exactly one of --experiment_dir or --runs")
    if args.output is None:
        if not args.experiment_dir:
            parser.error("--output is required with --runs")
        args.output = os.path.join(args.experiment_dir, "comparison")
    try:
        args.case_ids = parse_case_ids(args.case_ids)
    except ValueError as e:
        parser.error(str(e))
    return args


def main():
    args = parse_args()
    with open(os.path.join(args.input_dir, "input_data.jsonl"), "r", encoding="utf-8") as f:
        input_data = [json.loads(line) for line in f]

    paths = discover(args.experiment_dir) if args.experiment_dir else args.runs
    if not paths:
        raise SystemExit("No run directories (response.jsonl or run_config.json) found")
    runs = [load_run(p, input_data, args.repeat) for p in paths]
    names = [r["name"] for r in runs]
    if len(set(names)) != len(names):
        for r in runs:
            r["name"] = os.path.normpath(r["path"])

    case_ids = args.case_ids
    if case_ids is None:
        selections = {json.dumps(r["selection"]) for r in runs}
        if len(selections) > 1:
            raise SystemExit("Runs were generated for different case selections; pass --case_ids to compare a common set")
        case_ids = runs[0]["selection"]
    try:
        check_case_ids(case_ids, input_data)
    except ValueError as e:
        raise SystemExit(str(e))

    warnings = []
    reference = comparable_settings(runs[0])
    for r in runs[1:]:
        diff = [k for k, v in comparable_settings(r).items() if v != reference[k] and None not in (v, reference[k])]
        if diff:
            warnings.append(f"{r['name']} differs from {runs[0]['name']} in {', '.join(diff)}; deltas are not like-for-like")

    results = []
    for r in runs:
        scenarios, coverage, details = analyse(r, input_data, case_ids)
        if coverage["missing"]:
            r["warnings"].append(f"{coverage['missing']} of {coverage['expected']} runs missing; scored as failures")
        results.append({
            "name": r["name"], "path": r["path"], "mode": r["mode"], "extensions": r["flags"],
            "repeat": r["repeat"], "settings": comparable_settings(r), "coverage": coverage,
            "scenarios": scenarios, "warnings": r["warnings"],
            "failed_ids": [d["id"] for d in details if not d["SR"]],
        })

    baseline_name = args.baseline or next((r["name"] for r in results if r["mode"] == "baseline"), None)
    baseline = next((r for r in results if r["name"] == baseline_name), None)
    if args.baseline and baseline is None:
        raise SystemExit(f"--baseline {args.baseline!r} is not one of {[r['name'] for r in results]}")
    for r in results:
        for group, s in r["scenarios"].items():
            ref = baseline["scenarios"].get(group) if baseline else None
            for metric in ("SR", "PSR", "avg_turns", "avg_tool_calls"):
                ok = ref is not None and None not in (s[metric], ref[metric])
                s[f"delta_{metric}"] = round(s[metric] - ref[metric], 2) if ok else None

    report = {
        "case_ids": case_ids, "baseline": baseline_name, "warnings": warnings,
        "notes": "SR/PSR are mean ± std over repeats (percent); missing runs count as failures. "
                 "avg_turns/avg_tool_calls are per evaluated run; deltas are run minus baseline.",
        "runs": results,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
        f.write("\n")

    columns = ["run", "mode", "scenario", "SR", "SR_std", "PSR", "PSR_std", "delta_SR", "delta_PSR",
               "avg_turns", "avg_tool_calls", "delta_avg_turns", "delta_avg_tool_calls",
               "expected_runs", "evaluated_runs", "coverage_percent"]
    with open(args.output + ".csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for r in results:
            for group, s in r["scenarios"].items():
                writer.writerow({"run": r["name"], "mode": r["mode"], "scenario": group,
                                 "coverage_percent": round(100 * s["evaluated_runs"] / s["expected_runs"], 2),
                                 **{k: s[k] for k in columns if k in s}})

    for w in warnings + [f"{r['name']}: {w}" for r in results for w in r["warnings"]]:
        print("[WARNING]", w)
    print(f"{'run':<24}{'mode':<22}{'SR':>8}{'PSR':>8}{'dSR':>8}{'dPSR':>8}{'turns':>8}{'calls':>8}{'coverage':>12}")
    for r in results:
        s = r["scenarios"]["Overall"]
        fmt = lambda v: "-" if v is None else f"{v:.2f}"
        cov = f"{r['coverage']['evaluated']}/{r['coverage']['expected']}"
        print(f"{r['name']:<24}{r['mode']:<22}{fmt(s['SR']):>8}{fmt(s['PSR']):>8}{fmt(s['delta_SR']):>8}"
              f"{fmt(s['delta_PSR']):>8}{fmt(s['avg_turns']):>8}{fmt(s['avg_tool_calls']):>8}{cov:>12}")
    print(f"Wrote {args.output}.json and {args.output}.csv")


if __name__ == "__main__":
    main()
