set -e

thinking=false
overload=false
detail=false
verbose=false
constraint_reminders=false
tool_planning=false
recovery=false
all_modes=false

while [[ "$1" != "" ]]; do
    case $1 in
        --model )
            shift
            model=$1
            ;;
        --served_model )
            shift
            served_model=$1
            ;;
        --user )
            shift
            user=$1
            ;;
        --api_key )
            shift
            api_key=$1
            ;;
        --base_url )
            shift
            base_url=$1
            ;;
        --input_dir )
            shift
            input_dir=$1
            ;;
        --output_dir )
            shift
            output_dir=$1
            ;;
        --experiment_dir )
            shift
            experiment_dir=$1
            ;;
        --case_ids )
            shift
            case_ids=$1
            ;;
        --modes )
            shift
            modes=$1
            ;;
        --repeat )
            shift
            repeat=$1
            ;;
        --max_workers )
            shift
            max_workers=$1
            ;;
        --max_retries | --max_retiries )
            shift
            max_retries=$1
            ;;
        --request_timeout )
            shift
            request_timeout=$1
            ;;
        --start_id )
            shift
            start_id=$1
            ;;
        --end_id )
            shift
            end_id=$1
            ;;
        # -------- bool flags --------
        --thinking )
            thinking=true
            ;;
        --constraint_reminders )
            constraint_reminders=true
            ;;
        --tool_planning )
            tool_planning=true
            ;;
        --recovery )
            recovery=true
            ;;
        --all_modes )
            all_modes=true
            ;;
        --verbose )
            verbose=true
            ;;
        --overload )
            overload=true
            ;;
        --detail )
            detail=true
            ;;
        * )
            echo "Unknown argument $1"
            exit 1
            ;;
    esac
    shift
done

if [[ -n "$output_dir" && -n "$experiment_dir" ]]; then
    echo "Give either --output_dir or --experiment_dir, not both"
    exit 1
fi
if $all_modes && [[ -n "$modes" ]]; then
    echo "Give either --all_modes or --modes, not both"
    exit 1
fi
$all_modes && modes="baseline,reminders,planning,recovery,combined"
if [[ -n "$modes" && -z "$experiment_dir" ]]; then
    echo "--all_modes/--modes need --experiment_dir"
    exit 1
fi

# Mode name -> "reminders planning recovery" flags (same names as experiment.py).
mode_flags() {
    local r=false p=false v=false part
    case $1 in
        baseline ) ;;
        combined ) r=true; p=true; v=true ;;
        * )
            IFS='+' read -ra parts <<< "$1"
            for part in "${parts[@]}"; do
                case $part in
                    reminders ) r=true ;;
                    planning ) p=true ;;
                    recovery ) v=true ;;
                    * ) echo "Unknown mode '$1' (use baseline, reminders, planning, recovery, combined or a+b)" >&2; return 1 ;;
                esac
            done
            ;;
    esac
    echo "$r $p $v"
}

# Check every requested mode before spending any API calls.
selected_flags=()
failed_modes=()
if [[ -n "$modes" ]]; then
    IFS=',' read -ra mode_list <<< "$modes"
    for m in "${mode_list[@]}"; do
        selected_flags+=("$(mode_flags "$m")")
    done
else
    selected_flags+=("$constraint_reminders $tool_planning $recovery")
fi
for flags in "${selected_flags[@]}"; do
    read -r _r _p _v <<< "$flags"
    if $_p && [[ ! -f utils/agent_extensions/planner.py ]]; then
        echo "Planning mode requested but utils/agent_extensions/planner.py does not exist"
        exit 1
    fi
    if $_v && [[ ! -f utils/agent_extensions/recovery.py ]]; then
        echo "Recovery mode requested but utils/agent_extensions/recovery.py does not exist yet"
        exit 1
    fi
done

# Same naming rule as utils/agent_extensions/experiment.py:mode_name.
mode_name() {
    local parts=()
    $constraint_reminders && parts+=(reminders)
    $tool_planning && parts+=(planning)
    $recovery && parts+=(recovery)
    if (( ${#parts[@]} == 0 )); then echo baseline
    elif (( ${#parts[@]} == 3 )); then echo combined
    else (IFS=+; echo "${parts[*]}")
    fi
}

run_one() {
    local run_dir=$output_dir
    [[ -n "$experiment_dir" ]] && run_dir="$experiment_dir/$(mode_name)"

    PY_ARGS=()

    [[ -n "$model" ]] && PY_ARGS+=(--model "$model")
    [[ -n "$served_model" ]] && PY_ARGS+=(--served_model "$served_model")
    [[ -n "$user" ]] && PY_ARGS+=(--user "$user")
    [[ -n "$api_key" ]] && PY_ARGS+=(--api_key "$api_key")
    [[ -n "$base_url" ]] && PY_ARGS+=(--base_url "$base_url")
    [[ -n "$input_dir" ]] && PY_ARGS+=(--input_dir "$input_dir")
    [[ -n "$run_dir" ]] && PY_ARGS+=(--output_dir "$run_dir")
    [[ -n "$case_ids" ]] && PY_ARGS+=(--case_ids "$case_ids")
    [[ -n "$repeat" ]] && PY_ARGS+=(--repeat "$repeat")
    [[ -n "$max_workers" ]] && PY_ARGS+=(--max_workers "$max_workers")
    [[ -n "$max_retries" ]] && PY_ARGS+=(--max_retries "$max_retries")
    [[ -n "$request_timeout" ]] && PY_ARGS+=(--request_timeout "$request_timeout")

    $thinking && PY_ARGS+=(--thinking)
    $constraint_reminders && PY_ARGS+=(--constraint_reminders)
    $tool_planning && PY_ARGS+=(--tool_planning)
    $recovery && PY_ARGS+=(--recovery)
    $verbose && PY_ARGS+=(--verbose)

    printf 'Running: python response_generator.py'
    # Do not echo API keys into terminal logs.
    local hide_next=false
    for arg in "${PY_ARGS[@]}"; do
        if $hide_next; then
            printf ' %s' '[REDACTED]'
            hide_next=false
        else
            printf ' %q' "$arg"
            [[ "$arg" == "--api_key" ]] && hide_next=true
        fi
    done
    printf '\n'

    local status=0
    python response_generator.py "${PY_ARGS[@]}" || status=$?

    EVAL_ARGS=()

    [[ -n "$input_dir" ]] && EVAL_ARGS+=(--input_dir "$input_dir")
    [[ -n "$run_dir" ]] && EVAL_ARGS+=(--input_response_data "$run_dir/response.jsonl")
    [[ -n "$run_dir" ]] && EVAL_ARGS+=(--output_file "$run_dir/eval_result.json")
    [[ -n "$repeat" ]] && EVAL_ARGS+=(--repeat "$repeat")
    [[ -n "$case_ids" ]] && EVAL_ARGS+=(--case_ids "$case_ids")

    $overload && EVAL_ARGS+=(--overload)
    $detail && EVAL_ARGS+=(--detail)

    python evaluation.py "${EVAL_ARGS[@]}" || status=$?
    return $status
}

if [[ -n "$modes" ]]; then
    for flags in "${selected_flags[@]}"; do
        read -r constraint_reminders tool_planning recovery <<< "$flags"
        echo "=== Mode: $(mode_name) ==="
        run_one || failed_modes+=("$(mode_name)")
    done
else
    run_one || failed_modes+=("$(mode_name)")
fi

if [[ -n "$experiment_dir" ]]; then
    COMPARE_ARGS=(--experiment_dir "$experiment_dir")
    [[ -n "$input_dir" ]] && COMPARE_ARGS+=(--input_dir "$input_dir")
    [[ -n "$case_ids" ]] && COMPARE_ARGS+=(--case_ids "$case_ids")
    python compare_results.py "${COMPARE_ARGS[@]}"
fi

# A failed mode does not hide the others: the comparison above lists its missing runs.
if (( ${#failed_modes[@]} > 0 )); then
    echo "Failed or incomplete modes: ${failed_modes[*]} (restart to retry; saved cases are skipped)"
    exit 1
fi
