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


import argparse
import json
import os
import platform
import subprocess
from utils.client import client
from utils.utils import get_feedback_tools, iter_jsonl
from utils.constraint_checker import DialogueConstraintChecker
from utils.agent_extensions.experiment import (
    ExtensionSet, FLAG_LABELS, flags_from, mode_name, parse_case_ids, check_case_ids, dataset_fingerprint,
)
from tqdm import tqdm
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import time
import random
from copy import deepcopy


MAX_TURNS = 20
RUN_CONFIG = "run_config.json"


def get_feedback(message, sample, checker: DialogueConstraintChecker):
    content = message.get("content") or ""
    tool_calls = message.get("tool_calls") or []
    is_final = (len(tool_calls) == 0)

    if_fb = checker.get_feedback_if(
        is_final=is_final,
        content=content,
        tool_calls=tool_calls,
    )

    if tool_calls:
        codes = json.loads(sample['codes'])
        if_args_fb = checker.get_feedback_tool_arguments(
            if_feedback=if_fb,
            tool_calls=tool_calls,
        )
        feedback = get_feedback_tools(if_args_fb, tool_calls, codes)
    else:
        feedback = list(if_fb)

    finish = (is_final and (len(feedback) == 0)) or (
        checker.round >= checker.max_round)
    return finish, feedback


def sample_process(sample, args):
    id = sample['id']
    messages = deepcopy(sample['messages'])
    tools = json.loads(sample['tools'])
    checker = DialogueConstraintChecker(
        sample=sample,
        max_turns=MAX_TURNS,
        validators_dir=args.input_dir,
    )

    # All extensions are opt-in; with none enabled the request is the transcript itself.
    extensions = ExtensionSet.from_args(args)
    transient_indices = set()
    finish = False
    while not finish:
        # Guidance is built once per turn, so API retries resend the identical request.
        request_messages = extensions.prepare_request(messages, checker, transient_indices)
        times = 0
        while times < args.max_retries:
            try:
                responses = None
                started = time.monotonic()
                if args.verbose:
                    tqdm.write(f"[{id}] turn {checker.round + 1}: requesting, attempt {times + 1}/{args.max_retries}")
                responses = args.client.chat(messages=request_messages, tools=tools)
                if args.verbose:
                    tqdm.write(f"[{id}] response received after {time.monotonic() - started:.1f}s")
                if responses.get("choices", None) and len(responses["choices"]) > 0:
                    if responses["choices"][0].get("message", None):
                        tmp_message = responses["choices"][0]["message"]
                        messages.append(tmp_message.copy())

                        finish, feedback = get_feedback(
                            tmp_message, sample, checker)
                        messages.extend(deepcopy(feedback))
                        if finish:
                            return id, messages
                        break
                raise ValueError("Server returned no choices/message")
            except Exception as e:
                status = getattr(e, 'status_code', None)
                if status in (401, 403):
                    raise RuntimeError(f"Authentication/permission failure (HTTP {status}); check --api_key and model access") from None
                if any(i in str(e) for i in ["contain inappropriate content", "The response was filtered due to the prompt triggering", "The request was rejected because it was considered high risk", "The text field in the ContentBlock object at messages.1.content.0 is blank"]):
                    return id, messages
                times += 1
                error = f"{type(e).__name__}" + (f" (HTTP {status})" if status else "")
                tqdm.write(f"[{id}] attempt {times}/{args.max_retries} failed after {time.monotonic() - started:.1f}s: {error}")
                if times == args.max_retries:
                    tqdm.write(f"[{id}] attempts exhausted; case not saved and will be retried on restart")
                    finish = True
                else:
                    time.sleep(1 + random.random())

    return id, None


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', type=str, required=True, choices=["GPT-5.2", "GPT-5.1", "OpenAI o3",
                        "Claude Opus 4.6", "Gemini 3 Pro", "Seed-2.0-Pro", "Qwen3.5-Plus", "Qwen3.8-27B", "DeepSeek-V3.2", "Kimi K2.5"])
    parser.add_argument('--served_model', type=str, default=None,
                        help='Model ID exposed by your inference server (Qwen3.8-27B only; defaults to --model)')
    parser.add_argument('--user', type=str, default=None)
    parser.add_argument('--api_key', type=str, default=None)
    parser.add_argument('--base_url', type=str, default=None)
    parser.add_argument('--thinking', action='store_true')
    parser.add_argument('--constraint_reminders', action='store_true',
                        help='Add dynamic budget and response-constraint reminders (disabled by default)')
    parser.add_argument('--tool_planning', action='store_true',
                        help='Preview candidate tool calls against the constraints before each turn (disabled by default)')
    parser.add_argument('--recovery', action='store_true',
                        help='Add recovery guidance from utils/agent_extensions/recovery.py (disabled by default)')

    parser.add_argument('--input_dir', type=str, default='data')
    parser.add_argument('--output_dir', type=str, default=None,
                        help='Directory for response.jsonl and run_config.json')
    parser.add_argument('--experiment_dir', type=str, default=None,
                        help='Alternative to --output_dir: write to <experiment_dir>/<mode>, '
                             'e.g. baseline, reminders, planning, recovery, combined')
    parser.add_argument('--case_ids', type=str, default=None,
                        help='Comma-separated dataset case IDs to run (all repeats of each), e.g. "0,4,17"')
    parser.add_argument('--repeat', type=int, default=3)

    parser.add_argument('--max_workers', type=int, default=4)
    parser.add_argument('--max_retries', type=int, default=15)
    parser.add_argument('--request_timeout', type=float, default=120,
                        help='Network timeout per API attempt in seconds (default: 120)')
    parser.add_argument('--verbose', action='store_true',
                        help='Print each case/turn request and response timing')
    parser.add_argument('--start_id', type=int, default=0)
    parser.add_argument('--end_id', type=int, default=-1)

    args = parser.parse_args()
    if args.request_timeout <= 0 or args.max_retries <= 0:
        parser.error("--request_timeout and --max_retries must be positive")
    if args.model == "Qwen3.8-27B" and not args.base_url:
        parser.error("--base_url is required for Qwen3.8-27B")
    if args.served_model is not None and args.model != "Qwen3.8-27B":
        parser.error("--served_model is only supported with --model Qwen3.8-27B")
    if (args.output_dir is None) == (args.experiment_dir is None):
        parser.error("give exactly one of --output_dir or --experiment_dir")
    try:
        args.case_ids = parse_case_ids(args.case_ids)
    except ValueError as e:
        parser.error(str(e))
    args.mode = mode_name(flags_from(args))
    if args.experiment_dir is not None:
        args.output_dir = os.path.join(args.experiment_dir, args.mode)
    return args


def _git_commit():
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5,
                             cwd=os.path.dirname(os.path.abspath(__file__)))
        return (out.stdout.strip() or None) if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def build_run_config(args, input_data):
    """Settings that define the experiment; secrets (--api_key, --user) are never saved."""
    return {
        "experiment": {
            "mode": args.mode,
            "extensions": flags_from(args),
            "model": args.model,
            "served_model": args.served_model,
            "thinking": args.thinking,
            "repeat": args.repeat,
            "max_turns": MAX_TURNS,
            "dataset_cases": len(input_data),
            "dataset_sha256": dataset_fingerprint(input_data),
        },
        "selection": {
            "case_ids": args.case_ids,
            "start_id": args.start_id,
            "end_id": args.end_id,
        },
        "runtime": {
            "base_url": args.base_url,
            "git_commit": _git_commit(),
            "python": platform.python_version(),
            "max_workers": args.max_workers,
            "max_retries": args.max_retries,
            "request_timeout": args.request_timeout,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        },
    }


def write_run_config(path, config):
    """Refuse to mix experiments in one directory; record the latest case selection."""
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            saved = json.load(f)
        if saved.get("experiment") != config["experiment"]:
            changed = sorted(k for k in set(saved.get("experiment", {})) | set(config["experiment"])
                             if saved.get("experiment", {}).get(k) != config["experiment"].get(k))
            raise SystemExit(f"{path} was created by a different experiment (changed: {', '.join(changed)}). "
                             f"Use a separate --output_dir for each mode and setting.")
    tmp = path + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def main():
    args = parse_args()

    with open(os.path.join(args.input_dir, 'input_data.jsonl'), 'r', encoding='utf-8') as f:
        input_data = [json.loads(line) for line in f]

    if args.case_ids is not None:
        try:
            check_case_ids(args.case_ids, input_data)
        except ValueError as e:
            raise SystemExit(str(e))
        selected = set(args.case_ids)
        selected_data = [row for row in input_data if str(row['id']) in selected]
    else:
        selected_data = input_data

    data = [
        {**deepcopy(input_sample), "id": f"{input_sample['id']}_{i}"}
        for i in range(args.repeat)
        for input_sample in selected_data
    ]

    if args.end_id == -1:
        args.end_id = len(data)
    data = data[min(args.start_id, args.end_id): min(args.end_id, len(data))]
    print(f"Total number of data: {len(data)}")

    # Fail before any network request if an enabled extension is unavailable.
    args.extensions = ExtensionSet(flags_from(args))
    record_flags = {flag: True for flag, on in flags_from(args).items() if on}

    os.makedirs(args.output_dir, exist_ok=True)
    args.output_file = os.path.join(args.output_dir, "response.jsonl")
    ids = []
    if os.path.exists(args.output_file):
        for row in iter_jsonl(args.output_file, fallback_encoding="cp1252"):
            saved, requested = flags_from(row), flags_from(args)
            if saved != requested:
                label = next(FLAG_LABELS[f] for f in saved if saved[f] != requested[f])
                raise SystemExit(f"Output contains a different {label} mode (saved {mode_name(saved)}, "
                                 f"requested {args.mode}). Use a separate --output_dir for each mode.")
            ids.append(row["id"])
    write_run_config(os.path.join(args.output_dir, RUN_CONFIG), build_run_config(args, input_data))

    process_data = [item for item in data if item["id"] not in ids]
    if len(process_data) == 0:
        print(f"Done for Generation!")
        return

    if args.max_workers == -1:
        args.max_workers = len(process_data)

    args.client = client(model=args.model, user=args.user,
                         api_key=args.api_key, base_url=args.base_url, thinking=args.thinking,
                         served_model=args.served_model, request_timeout=args.request_timeout)
    # The outer loop owns retries; avoid silently multiplying attempts in the SDK.
    args.client.client.max_retries = 0
    print(
        f"Generating responses for {args.model} [{args.mode}], length={len(process_data)}!")

    executor = ThreadPoolExecutor(max_workers=args.max_workers)
    failed = 0
    try:
        pending = {executor.submit(sample_process, sample, args) for sample in process_data}
        with tqdm(total=len(pending), unit="case") as progress:
            while pending:
                done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
                for future in done:
                    id, messages = future.result()
                    if messages:
                        # Baseline records keep the original format; enabled flags are recorded.
                        record = {"id": id, "messages": messages, **record_flags}
                        with open(args.output_file, "a", encoding="utf-8") as f:
                            f.write(json.dumps(record, ensure_ascii=False) + "\n")
                    else:
                        failed += 1
                    progress.update(1)
                progress.set_postfix(pending=len(pending), failed=failed, refresh=False)
                progress.refresh()
    except BaseException:
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)
    if failed:
        raise SystemExit(f"{failed} case(s) failed to generate. Restart to retry them; saved cases will be skipped.")
    print(f"Done for Generation!")


if __name__ == '__main__':
    main()
