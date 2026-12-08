# CCTU
## CCTU: A Benchmark for Tool Use under Complex Constraints

> Code for the paper [CCTU: A Benchmark for Tool Use under Complex Constraints](https://arxiv.org/abs/2603.15309)

Junjie Ye

jjye23@m.fudan.edu.cn

Mar. 17, 2026

## Introduction

<div>
<center>
<img src=assets/ctu.png>
</div>

<div style="text-align: justify;">
Solving problems through tool use under explicit constraints constitutes a highly challenging yet unavoidable scenario for large language models (LLMs), requiring capabilities such as function calling, instruction following, and self-refinement. However, progress has been hindered by the absence of dedicated evaluations. To address this, we introduce CCTU, a benchmark for evaluating LLM tool use under complex constraints. CCTU is grounded in a taxonomy of 12 constraint categories spanning four dimensions (i.e., resource, behavior, toolset, and response). The benchmark comprises 200 carefully curated and challenging test cases across diverse tool-use scenarios, each involving an average of seven constraint types and an average prompt length exceeding 4,700 tokens. To enable reliable evaluation, we develop an executable constraint validation module that performs step-level validation and enforces compliance during multi-turn interactions between models and their environments. We evaluate nine state-of-the-art LLMs in both thinking and non-thinking modes. Results indicate that when strict adherence to all constraints is required, no model achieves a task completion rate above 20%. Further analysis reveals that models violate constraints in over 50% of cases, particularly in the resource and response dimensions. Moreover, LLMs demonstrate limited capacity for self-refinement even after receiving detailed feedback on constraint violations, highlighting a critical bottleneck in the development of robust tool-use agents.
</div>

## What's New

- **[2026/03/17]** Release the [data](https://huggingface.co/datasets/Junjie-Ye/CCTU/) and code for CCTU.
- **[2026/03/17]** Paper available on [Arxiv](https://arxiv.org/abs/2603.15309).

## Leaderboard

### Thinking Mode

|Models| Single-Hop | Single-Hop| Parallel Single-Hop | Parallel Single-Hop | Multi-Hop| Multi-Hop | Parallel Multi-Hop| Parallel Multi-Hop | Overall | Overall |
|---|---|---|---|---|---|---|---|---|---|---|
||*SR* |*PSR*|*SR* |*PSR*|*SR* |*PSR*|*SR* |*PSR*|*SR* |*PSR*|
| GPT-5.2 | 32.67 | **24.67** | 24.67 | **17.33** | 25.33 | 20.67 | 15.33 | 10.00 | 24.50 | **18.17** |
| GPT-5.1 | 25.33 | 20.00 | 20.67 | 16.00 | 22.67 | 20.67 | 22.67 | 9.33 | 22.83 | 16.50 |
| Claude Opus 4.6 | **34.67** | 10.00 | **30.67** | 13.33 | **38.67** | **23.33** | **32.67** | **12.67** | **34.17** | 14.83 |
| Seed-2.0-Pro | 22.67 | 19.33 | 20.67 | 12.67 | 22.67 | 18.67 | 15.33 | 8.67 | 20.33 | 14.83 |
| Qwen3.5-Plus | 20.67 | 5.33 | 23.33 | 8.00 | 32.00 | 21.33 | 23.33 | 8.00 | 24.83 | 10.67 |
| Gemini 3 Pro | 23.33 | 12.00 | 28.00 | 16.00 | 14.67 | 11.33 | 11.33 | 2.67 | 19.33 | 10.50 |
| DeepSeek-V3.2 | 15.33 | 6.67 | 22.67 | 12.00 | 26.00 | 16.67 | 8.00 | 0.67 | 18.00 | 9.00 |
| OpenAI o3 | 22.67 | 17.33 | 7.33 | 4.00 | 13.33 | 10.00 | 4.00 | 1.33 | 11.83 | 8.17 |
| Kimi K2.5 | 22.67 | 4.67 | 26.00 | 10.67 | 20.00 | 10.67 | 16.67 | 4.67 | 21.33 | 7.67 |

### Non-Thinking Mode

|Models| Single-Hop | Single-Hop| Parallel Single-Hop | Parallel Single-Hop | Multi-Hop| Multi-Hop | Parallel Multi-Hop| Parallel Multi-Hop | Overall | Overall |
|---|---|---|---|---|---|---|---|---|---|---|
||*SR* |*PSR*|*SR* |*PSR*|*SR* |*PSR*|*SR* |*PSR*|*SR* |*PSR*|
| GPT-5.2 | 28.00 | **24.00** | 19.33 | 15.33 | 17.33 | 14.00 | 16.67 | 10.67 | 20.33 | **16.00** |
| Claude Opus 4.6 | **38.00** | 12.00 | **29.33** | 13.33 | **38.00** | **23.33** | **32.67** | **13.33** | **34.50** | 15.50 |
| GPT-5.1 | 22.67 | 19.33 | 19.33 | **16.67** | 16.67 | 14.00 | 14.00 | 6.67 | 18.17 | 14.17 |
| Kimi K2.5 | 19.33 | 6.67 | 29.33 | 14.00 | 25.33 | 15.33 | 16.67 | 6.67 | 22.67 | 10.67 |
| Gemini 3 Pro | 22.67 | 12.67 | 26.67 | 14.67 | 16.00 | 11.33 | 10.67 | 2.00 | 19.00 | 10.17 |
| Seed-2.0-Pro | 20.00 | 13.33 | 20.00 | 10.00 | 20.00 | 13.33 | 12.67 | 3.33 | 18.17 | 10.00 |
| OpenAI o3 | 24.00 | 18.67 | 9.33 | 4.67 | 10.67 | 7.33 | 2.00 | 1.33 | 11.50 | 8.00 |
| Qwen3.5-Plus | 20.67 | 4.00 | 20.00 | 6.67 | 28.67 | 14.67 | 16.00 | 6.67 | 21.33 | 7.00 |
| DeepSeek-V3.2 | 20.00 | 6.67 | 17.33 | 6.00 | 20.67 | 12.00 | 10.00 | 1.33 | 17.00 | 6.50 |

## Usage

### Requirement

- Python 3.11+

- Run the command to install the packages required.
  ```bash
  pip install -r requirements.txt
  ```

### Evaluation for LLMs

- Download [input_data.jsonl](https://huggingface.co/datasets/Junjie-Ye/CCTU) and put it under the `data` folder.

- Run the command to evaluate various LLMs.
    ```bash
    bash evaluation.sh --model $MODEL --user $USER --api_key $API_KEY --base_url $BASE_URL --output_dir $OUTPUT_DIR [--thinking]
    ```

### Qwen3.8-27B

Use an OpenAI-compatible Chat Completions server that returns structured
`tool_calls` and accepts the Qwen/vLLM `chat_template_kwargs.enable_thinking`
option. The server must have tool-call parsing configured for the model.
See the [Qwen vLLM deployment guide](https://qwen.readthedocs.io/en/stable/deployment/vllm.html)
for the API conventions.

After installing the requirements and placing `input_data.jsonl` in `data/`,
run a single-case smoke test from PowerShell:

```powershell
python response_generator.py `
  --model "Qwen3.8-27B" `
  --base_url $ENDPOINT `
  --output_dir "evaluation_results/qwen38" `
  --repeat 1 `
  --max_workers 1 `
  --max_retries 2 `
  --api_key $KEY`
  --request_timeout 120 `
  --verbose
```

Replace the URL with your server's API base URL. By default, the request uses
the exact model ID `Qwen3.8-27B`. If your server exposes a different ID, add
`--served_model "your-server-model-id"` (use the ID returned by its `/v1/models`
endpoint). Add `--api_key` if authentication is required; the key is sent
unchanged and `--user` is not needed. Without a key, the client uses `EMPTY`.
Add `--thinking` to send `enable_thinking: true`; otherwise it sends `false`.
This setting requires support in both the server and the model's chat template.

Remove `--end_id 1` to run the full dataset, resuming from the saved case.
Use a different output directory when changing the model or thinking mode,
because existing responses are skipped. Once the full run finishes, score it:

```powershell
python evaluation.py `
  --input_response_data "evaluation_results/qwen38/response.jsonl" `
  --output_file "evaluation_results/qwen38/eval_result.json" `
  --repeat 1 `
  --detail
```

The evaluator requires a complete dataset run and the same `--repeat` value
as generation. The Bash wrapper also supports `--model Qwen3.8-27B`,
`--base_url`, and `--served_model` for full runs.

### Dynamic constraint reminders (optional)

Add `--constraint_reminders` to enable reminders of remaining turns, total and
per-tool call allowances, unmet minimums, and final-answer length/format/content
requirements. Limits come from the existing checker; reminders do not execute
validators, consume turns, change counters, or access reference answers. Unlimited
allowances are stated explicitly. Each reminder is capped at 2,400 characters;
the original task instructions remain authoritative when a reminder is shortened.

Example using a separate output directory for the experiment:

```powershell
.\.venv\Scripts\python.exe response_generator.py `
  --model "Qwen3.8-27B" `
  --base_url "https://api.llm.acc.unibuc.ro/v1" `
  --api_key $env:LLM_API_KEY `
  --output_dir "evaluation_results/qwen38-reminders" `
  --repeat 1 `
  --max_workers 1 `
  --constraint_reminders
```

Only the latest reminder is sent with each request, after all preceding tool
results. The saved transcript retains earlier reminders for inspection; API
retries reuse the same reminder. Enabled records also contain
`"constraint_reminders": true`. The runner refuses to mix baseline and enabled
records in one output directory. Without the flag, baseline behavior and the
original record format remain unchanged. The Bash wrapper supports the flag too.

Score the complete run with the existing evaluator:

```powershell
.\.venv\Scripts\python.exe evaluation.py `
  --input_response_data "evaluation_results/qwen38-reminders/response.jsonl" `
  --output_file "evaluation_results/qwen38-reminders/eval_result.json" `
  --repeat 1 `
  --detail
```

Compare SR and PSR against a baseline generated with identical model, thinking,
and repetition settings. Reminder generation makes no extra model requests;
the guidance does add input tokens. Constraints, tool execution, and scoring are
unchanged. Reminders do not preview actions or recover from violations; for
previews, see the planning option below.

### Anticipatory tool-call planning (optional)

Add `--tool_planning` to show the model the consequences of possible next
actions before it chooses one. Before each turn, the planner
(`utils/agent_extensions/planner.py`) previews every tool called alone and every
parallel group declared by the constraints. Each preview runs the checker's
existing constraint checks on a deep copy of the checker, with placeholder
arguments. Tool implementations and answer validators never run, and the live
checker, its counters, and the transcript are not changed. The guidance lists:

- single calls that are structurally feasible now, and those to avoid with the
  reason (for example, a tool that requires another tool in an earlier turn, a
  tool that may only be called with its parallel group, or a used-up per-tool
  allowance);
- each required parallel group and whether it is feasible now;
- projected total and per-tool call budgets;
- whether a turn would remain for the final answer, and whether a final answer
  now would miss a turn, call-count, or parallel minimum.

"Structurally feasible" means that no ordering, parallel, or call-budget rule
would be broken. It does not mean the call solves the task: argument
correctness and tool outcomes remain unknown until the model makes a real
proposal, which is validated and executed exactly as before. Each preview is
capped at 2,400 characters.

```powershell
.\.venv\Scripts\python.exe response_generator.py `
  --model "Qwen3.8-27B" `
  --base_url "https://api.llm.acc.unibuc.ro/v1" `
  --api_key $env:LLM_API_KEY `
  --output_dir "evaluation_results/qwen38-planning" `
  --repeat 1 `
  --max_workers 1 `
  --tool_planning
```

Planning messages follow the same transcript rules as reminders: only the
latest one is sent, earlier ones stay in the saved transcript, and records
contain `"tool_planning": true`. With both `--constraint_reminders` and
`--tool_planning`, a single message carries the reminder followed by the plan.
The runner refuses to mix planning and non-planning records in one output
directory. The Bash wrapper supports the flag too.

Score the run with `evaluation.py` as above. To check the intended effect,
count violations against a baseline generated with identical model, thinking,
and repetition settings:

```powershell
.\.venv\Scripts\python.exe violation_report.py `
  "evaluation_results/qwen38/response.jsonl" `
  "evaluation_results/qwen38-planning/response.jsonl"
```

The report counts the checker feedback that the evaluator scores, per category
(`TOOL ORDER` and `TOOL PARALLEL` first), as messages and affected samples.
Because planning aims to prevent violations rather than repair them, gains
should appear mainly in PSR. Planning makes no extra model requests; the
guidance does add input tokens.

### Targeted recovery guidance (optional)

Add `--recovery` to follow a failed turn with a short, concrete next
step. The tracker (`utils/agent_extensions/recovery.py`) reads the feedback the
loop already produced and recognizes:

- missing, extra or invalid tool arguments and malformed JSON arguments;
- exhausted total or per-tool call limits, and too many parallel calls;
- tool-order / parallel-group violations;
- tool errors and clearly identified "no result" responses (for example
  `No data available...`, `not found`, or an empty `[]` / `{}`);
- rejected final answers: format (e.g. JSON wrapped in code fences), length,
  punctuation, identifiers, and answers given before the minimum turns/calls.

Unsuccessful calls are tracked by tool name plus normalized JSON arguments
(key order and spacing ignored). When the same failing call is repeated, the
guidance says `Do not repeat these unchanged arguments`; a fenced JSON answer
gets `Return raw JSON without code fences.`

The guidance is a separate user message starting with `[Recovery guidance]`;
tool results, validation messages and their call IDs are kept unchanged, so the
original errors stay in the transcript and a case corrected after a violation
still fails PSR. Corrections happen through the model's own next turn, which
counts like any other turn: no answer is rewritten and no extra request is made.
The module plugs into the experiment modes below through
`build_recovery(checker, messages)`: it rebuilds its state from the transcript
copy, never reads reference data, and never mutates the checker. Gains are
expected mainly in SR.

### Controlled experiment modes and comparison reports

Three extensions can be switched on independently; all are disabled by default,
and with none enabled the generator sends exactly the baseline requests and saves
the baseline record format.

| Flag | Mode name | Module |
|---|---|---|
| `--constraint_reminders` | `reminders` | `utils/agent_extensions/reminders.py` |
| `--tool_planning` | `planning` | `utils/agent_extensions/planner.py` |
| `--recovery` | `recovery` | `utils/agent_extensions/recovery.py`, function `build_recovery(checker, messages)` |

All three flags together form the `combined` mode. Reminders and planning share
one per-turn guidance message, as described above. The recovery hook is called
once per assistant turn, before the request, with a copy of the transcript. It
returns `None` or guidance text, which is saved as one user message prefixed with
`[Recovery guidance]` and kept in later requests. It must not mutate the checker
or read reference answers. The integration contract is documented in
`utils/agent_extensions/experiment.py`. If `--recovery` is given before its module
exists, the run stops before any request.

Use `--experiment_dir` instead of `--output_dir` to write each mode to its own
sub-directory (`baseline`, `reminders`, `planning`, `recovery`, `combined`). Every
run directory gets a `run_config.json` with the mode, extension flags, model,
thinking, repeat, turn limit, dataset hash, case selection and git commit (API keys
and users are never saved). A directory created for one mode or setting refuses
records from another.

Run a subset with `--case_ids "1,4,150"` (all repeats of each case) in
`response_generator.py`, `evaluation.py` and `compare_results.py`. Subset scores
use the unchanged `judge()`. Missing runs are listed under `Coverage` and scored as
failures, never dropped. Full runs without `--case_ids` behave exactly as before.

Recommended order: verify a three-case subset for all modes, then the full run.

```bash
bash evaluation.sh --model Qwen3.8-27B --base_url $ENDPOINT --api_key $KEY \
  --experiment_dir evaluation_results/qwen38-exp --repeat 1 --detail \
  --case_ids "1,4,150" --all_modes
```

`--all_modes` runs baseline, each extension alone and the combined version, scores
each one, then writes `comparison.json` and `comparison.csv` into the experiment
directory. `--modes "baseline,reminders"` runs only the listed modes (useful while
recovery is unfinished). Requested modes are checked before any API
call. If a mode fails, the others still run and the comparison is still written,
listing its missing runs, then the script exits with an error. A mode that saved no
cases appears with 0% coverage rather than being left out. Without `--all_modes` or
`--modes`, the wrapper runs the mode selected by the flags.
Drop `--case_ids` and use a new `--experiment_dir` for the full comparison. To
compare existing runs directly:

```powershell
.\.venv\Scripts\python.exe compare_results.py --experiment_dir "evaluation_results/qwen38-exp"
.\.venv\Scripts\python.exe compare_results.py `
  --runs "evaluation_results/qwen38" "evaluation_results/qwen38-reminders" `
  --output "evaluation_results/qwen38-comparison"
```

The report gives overall and per-scenario SR/PSR (mean ± std over repeats), average
assistant turns and tool calls per evaluated run, coverage, failed run IDs and
deltas against the baseline mode. It warns when runs differ in model, thinking,
repeat, turn limit or dataset. For violation counts per category, use
`violation_report.py` on the same run directories.

Tests use mocked model responses, including a replay of the recorded Qwen3.8-27B
transcripts, which must reproduce them exactly with all extensions disabled:

```bash
python -m unittest tests.test_experiment_modes tests.test_tool_planning tests.test_constraint_reminders tests.test_qwen_inference
```

## License

The code is licensed under the [Apache License 2.0](LICENSE).

## Citation

If you find this project useful in your research, please cite:

```bibtex
@article{CCTU,
  title        = {CCTU: A Benchmark for Tool Use under Complex Constraints}, 
  author       = {Junjie Ye and Guoqiang Zhang and Wenjie Fu and Tao Gui and Qi Zhang and Xuanjing Huang},
  journal      = {CoRR},
  volume       = {abs/2603.15309},
  year         = {2026},
  url          = {https://doi.org/10.48550/arXiv.2603.15309},
  doi          = {10.48550/ARXIV.2603.15309},
  eprinttype    = {arXiv},
  eprint       = {2603.15309}
}
```
