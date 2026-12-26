#!/usr/bin/env bash
# Independent RTL only. No participant submissions, hidden inputs or model calls.
# Give a directory containing one subdirectory per task, e.g. T01/design.sv.
set -euo pipefail
umask 077
inputs=${1:?directory with independent RTL}
tech=${2:?technology directory}
batch=${3:?private output directory}
mkdir -p "$batch"
shift 3
tasks=("$@")
if ! ((${#tasks[@]})); then
    tasks=(T02 T05 T08 T10 T04 T01 T11 T06 T12 T03 T07 T09)
fi
for route in 1 2 3; do
    for task in "${tasks[@]}"; do
        rtl=$inputs/$task/design.sv
        if [[ ! -f "$rtl" ]]; then
            echo "Missing $task independent design" >&2
            continue
        fi
        args=("$task" --tech "$tech" --batch "$batch" --rtl "$rtl" --route "$route")
        if [[ -n "${INTUIARCH_REGISTRY:-}" ]]; then
            args+=(--registry "$INTUIARCH_REGISTRY")
        fi
        out=$batch/$task-$route
        echo "$(date -u +%FT%TZ) $task route $route"
        if python3 -m intuiarch model sample "${args[@]}" > "$out.pending" &&
            python3 -m intuiarch model sample "${args[@]}" --offline > "$out.replay" &&
            cmp "$out.pending" "$out.replay"; then
            mv "$out.pending" "$out.json"
            cat "$out.json"
        else
            echo "Review required for $task route $route" >&2
        fi
    done
done
