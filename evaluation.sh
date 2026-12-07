set -e

thinking=false
overload=false
detail=false
verbose=false
constraint_reminders=false
tool_planning=false
recovery_guidance=false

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
        --recovery_guidance )
            recovery_guidance=true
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

PY_ARGS=()

[[ -n "$model" ]] && PY_ARGS+=(--model "$model")
[[ -n "$served_model" ]] && PY_ARGS+=(--served_model "$served_model")
[[ -n "$user" ]] && PY_ARGS+=(--user "$user")
[[ -n "$api_key" ]] && PY_ARGS+=(--api_key "$api_key")
[[ -n "$base_url" ]] && PY_ARGS+=(--base_url "$base_url")
[[ -n "$input_dir" ]] && PY_ARGS+=(--input_dir "$input_dir")
[[ -n "$output_dir" ]] && PY_ARGS+=(--output_dir "$output_dir")
[[ -n "$repeat" ]] && PY_ARGS+=(--repeat "$repeat")
[[ -n "$max_workers" ]] && PY_ARGS+=(--max_workers "$max_workers")
[[ -n "$max_retries" ]] && PY_ARGS+=(--max_retries "$max_retries")
[[ -n "$request_timeout" ]] && PY_ARGS+=(--request_timeout "$request_timeout")

$thinking && PY_ARGS+=(--thinking)
$constraint_reminders && PY_ARGS+=(--constraint_reminders)
$tool_planning && PY_ARGS+=(--tool_planning)
$recovery_guidance && PY_ARGS+=(--recovery_guidance)
$verbose && PY_ARGS+=(--verbose)

printf 'Running: python response_generator.py'
# Do not echo API keys into terminal logs.
hide_next=false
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

python response_generator.py "${PY_ARGS[@]}"

EVAL_ARGS=()

[[ -n "$input_dir" ]] && EVAL_ARGS+=(--input_dir "$input_dir")
[[ -n "$output_dir" ]] && EVAL_ARGS+=(--input_response_data "$output_dir/response.jsonl")
[[ -n "$output_dir" ]] && EVAL_ARGS+=(--output_file "$output_dir/eval_result.json")
[[ -n "$repeat" ]] && EVAL_ARGS+=(--repeat "$repeat")

$overload && EVAL_ARGS+=(--overload)
$detail && EVAL_ARGS+=(--detail)

python evaluation.py "${EVAL_ARGS[@]}"
