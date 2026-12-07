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
from utils.client import client
from utils.utils import get_feedback_tools, iter_jsonl
from utils.constraint_checker import DialogueConstraintChecker
from utils.agent_extensions.reminders import build_reminder
from utils.agent_extensions.planner import build_plan
from utils.agent_extensions.recovery import RecoveryTracker
from tqdm import tqdm
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import time
import random
from copy import deepcopy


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


def build_guidance(checker, args, recovery=None):
    """Return this turn's optional guidance text, or None when it is disabled.

    All builders only read the checker or the already-recorded feedback (the
    planner previews on deep copies), so guidance never changes validation,
    counters, tool execution, or the original tool/validation messages.
    """
    parts = []
    if getattr(args, 'constraint_reminders', False):
        parts.append(build_reminder(checker))
    if getattr(args, 'tool_planning', False):
        parts.append(build_plan(checker))
    if recovery is not None:
        recovery_text = recovery.guidance()
        if recovery_text:
            parts.append(recovery_text)
    return "\n\n".join(parts) if parts else None


def sample_process(sample, args):
    id = sample['id']
    messages = deepcopy(sample['messages'])
    tools = json.loads(sample['tools'])
    checker = DialogueConstraintChecker(
        sample=sample,
        max_turns=20,
        validators_dir=args.input_dir,
    )

    # Recovery guidance only reacts to recorded feedback; corrections still go
    # through normal, counted assistant turns.
    recovery = RecoveryTracker() if getattr(args, 'recovery_guidance', False) else None
    guidance_indices = set()
    finish = False
    while not finish:
        guidance_text = build_guidance(checker, args, recovery)
        # Keep guidance in the saved transcript, but send only the latest
        # message so obsolete budgets, plans and recovery notes do not
        # accumulate in context (recovery may have nothing to say this turn).
        request_messages = [m for i, m in enumerate(messages) if i not in guidance_indices]
        if guidance_text is not None:
            guidance = {"role": "user", "content": guidance_text}
            guidance_indices.add(len(messages))
            messages.append(guidance)
            request_messages.append(guidance)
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
                        if recovery is not None:
                            recovery.observe(tmp_message, feedback)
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
    parser.add_argument('--recovery_guidance', action='store_true',
                        help='Add targeted next-step guidance after failed calls or rejected answers (disabled by default)')

    parser.add_argument('--input_dir', type=str, default='data')
    parser.add_argument('--output_dir', type=str, required=True)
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
    return args


def main():
    args = parse_args()

    with open(os.path.join(args.input_dir, 'input_data.jsonl'), 'r', encoding='utf-8') as f:
        input_data = [json.loads(line) for line in f]

    data = [
        {**deepcopy(input_sample), "id": f"{input_sample['id']}_{i}"}
        for i in range(args.repeat)
        for input_sample in input_data
    ]

    if args.end_id == -1:
        args.end_id = len(data)
    data = data[min(args.start_id, args.end_id): min(args.end_id, len(data))]
    print(f"Total number of data: {len(data)}")

    os.makedirs(args.output_dir, exist_ok=True)
    args.output_file = os.path.join(args.output_dir, "response.jsonl")
    ids = []
    if os.path.exists(args.output_file):
        for row in iter_jsonl(args.output_file, fallback_encoding="cp1252"):
            if bool(row.get("constraint_reminders", False)) != args.constraint_reminders:
                raise SystemExit("Output contains a different constraint-reminder mode. Use a separate --output_dir for baseline and reminder runs.")
            if bool(row.get("tool_planning", False)) != args.tool_planning:
                raise SystemExit("Output contains a different tool-planning mode. Use a separate --output_dir for baseline and planning runs.")
            if bool(row.get("recovery_guidance", False)) != args.recovery_guidance:
                raise SystemExit("Output contains a different recovery-guidance mode. Use a separate --output_dir for baseline and recovery runs.")
            ids.append(row["id"])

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
        f"Generating responses for {args.model}, length={len(process_data)}!")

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
                        record = {"id": id, "messages": messages}
                        if args.constraint_reminders:
                            record["constraint_reminders"] = True
                        if args.tool_planning:
                            record["tool_planning"] = True
                        if args.recovery_guidance:
                            record["recovery_guidance"] = True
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
