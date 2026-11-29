#!/usr/bin/env bash
# Print the Helm arguments that turn on vLLM's own built-in PyTorch profiler
# on the vllm/agg-baseline chart's engine container, for a run flagged as a
# baseline before it starts. Off by default: nothing in the chart's own
# values.yaml changes; these arguments are added only at install time.
#
#   helm install "$RELEASE" examples/inference/vllm/agg-baseline ... \
#     $(examples/inference/mlperf-endpoints/profile-env.sh)
#
# Setting VLLM_TORCH_PROFILER_DIR makes the engine expose POST /start_profile
# and POST /stop_profile and write the trace into that directory;
# run-benchmark.sh calls the two endpoints around the benchmark when
# PROFILE=1. VLLM_RPC_TIMEOUT is left as it is.
#
# Optional environment:
#   PROFILER_DIR    trace directory inside the engine container
#                   (default /cache/profiler-output: /cache is the chart's
#                   own writable cache volume; the engine runs as a non-root
#                   user and cannot create a directory at the filesystem root)
#   EXTRA_ENV_INDEX index in engine.extraEnv to use (default 0); raise it if
#                   the install already sets engine.extraEnv[0]
#   FORMAT          "helm" (default): --set arguments, one per line
#                   "env": NAME=VALUE lines
set -euo pipefail

die() {
  echo "profile-env.sh: $*" >&2
  exit 1
}

: "${PROFILER_DIR:=/cache/profiler-output}" "${EXTRA_ENV_INDEX:=0}" "${FORMAT:=helm}"

[[ "$PROFILER_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "PROFILER_DIR must be an absolute path of letters, digits and . _ / -: $PROFILER_DIR"
[[ "$EXTRA_ENV_INDEX" =~ ^(0|[1-9][0-9]*)$ ]] || die "EXTRA_ENV_INDEX must be a non-negative integer: $EXTRA_ENV_INDEX"

case "$FORMAT" in
  helm)
    echo "--set engine.extraEnv[$EXTRA_ENV_INDEX].name=VLLM_TORCH_PROFILER_DIR"
    echo "--set-string engine.extraEnv[$EXTRA_ENV_INDEX].value=$PROFILER_DIR"
    ;;
  env)
    echo "VLLM_TORCH_PROFILER_DIR=$PROFILER_DIR"
    ;;
  *)
    die "FORMAT must be helm or env: $FORMAT"
    ;;
esac
