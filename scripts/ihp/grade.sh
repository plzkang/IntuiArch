#!/usr/bin/env bash
# Resume safely after a solver cohort is sealed. Keep private logs in the batch.
set -euo pipefail
umask 077
batch=${1:?batch directory}
tech=${2:?technology directory}
cohort=${3:?calibration or trials}
case "$cohort" in
    calibration|trials) ;;
    *) exit 2 ;;
esac
until test -s "$batch/$cohort-seal.json"; do sleep 60; done
args=(--batch "$batch" --tech "$tech" --cohort "$cohort" --jobs 2 --physical-jobs 1)
python3 -m intuiarch model adjudicate "${args[@]}"
python3 -m intuiarch model verify "${args[@]}"
if test "$cohort" = calibration; then
    python3 -m intuiarch model admit --batch "$batch" > "$batch/solver-diagnostics.pending"
    mv "$batch/solver-diagnostics.pending" "$batch/solver-diagnostics.json"
else
    python3 -m intuiarch model score --batch "$batch" --tech "$tech" > "$batch/public.pending"
    mv "$batch/public.pending" "$batch/diagnostics.json"
    python3 -m intuiarch model score --batch "$batch" --tech "$tech" --private > "$batch/private.pending"
    mv "$batch/private.pending" "$batch/private.json"
    python3 -m intuiarch model predictions --batch "$batch" --tech "$tech" > "$batch/predictions.pending"
    mv "$batch/predictions.pending" "$batch/predictions.json"
fi
