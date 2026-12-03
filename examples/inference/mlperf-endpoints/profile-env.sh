#!/usr/bin/env bash
# Print the Helm arguments that turn on vLLM's own built-in profiler on the
# vllm/agg-baseline chart's engine container, for a run flagged as a
# baseline before it starts. Off by default: nothing in the chart's own
# values.yaml changes; these arguments are added only at install time.
#
#   helm install "$RELEASE" examples/inference/vllm/agg-baseline ... \
#     $(examples/inference/mlperf-endpoints/profile-env.sh)
#
# Real-hardware correction (2026-12-02, issue #119 real-cluster
# verification, pinned image v0.34.0-efa, vllm-project/vllm commit
# 0c57b4195da4a6b69a7725908e428053e51e51b8, the commit tag v0.34.0
# points to): an earlier version of this script set the environment
# variable VLLM_TORCH_PROFILER_DIR, which was this platform's own
# unconfirmed guess at how to turn the profiler on (profile-env.sh's own
# prior comment said so explicitly). On a real cluster this made
# POST /start_profile return HTTP 404, confirmed from inside the engine
# pod itself and by reading vLLM's own source at the pinned commit:
#   - vllm/envs.py has no VLLM_TORCH_PROFILER_DIR entry at all
#     (https://github.com/vllm-project/vllm/blob/0c57b4195da4a6b69a7725908e428053e51e51b8/vllm/envs.py)
#   - the /start_profile and /stop_profile routes are attached only when
#     app.state.args.profiler_config is set and its own .profiler field is
#     not None (vllm/entrypoints/serve/profile/api_router.py's own
#     attach_router: https://github.com/vllm-project/vllm/blob/0c57b4195da4a6b69a7725908e428053e51e51b8/vllm/entrypoints/serve/profile/api_router.py#L59-L68)
#   - profiler_config is the CLI-argument-backed ProfilerConfig dataclass,
#     its "profiler" and "torch_profiler_dir" fields here:
#     https://github.com/vllm-project/vllm/blob/0c57b4195da4a6b69a7725908e428053e51e51b8/vllm/config/profiler.py#L69-L79
#     set per field with --profiler-config.<field>=<value>, the exact
#     pattern this same file's torch_profiler_with_stack docstring
#     documents on its own CLI flag:
#     https://github.com/vllm-project/vllm/blob/0c57b4195da4a6b69a7725908e428053e51e51b8/vllm/config/profiler.py#L119
#     -- never an environment variable; torch_profiler_dir is required
#     once profiler=torch is set (same file's _validate_profiler_config).
# This version switches the profiler on with engine.extraArgs (two CLI
# flags passed to `vllm serve`), never engine.extraEnv.
#
# Optional environment:
#   PROFILER_DIR     trace directory inside the engine container
#                    (default /cache/profiler-output: /cache is the chart's
#                    own writable cache volume; the engine runs as a
#                    non-root user and cannot create a directory at the
#                    filesystem root)
#   EXTRA_ARGS_INDEX index in engine.extraArgs to start at (default 0);
#                    this prints two consecutive indices (INDEX and
#                    INDEX+1) -- raise it if the install already sets
#                    engine.extraArgs[0] or [1]
#   FORMAT           "helm" (default): --set-string arguments, one per line
#                    "args": the two --profiler-config.* flags themselves,
#                    one per line (for a caller that appends to its own
#                    argument list instead of going through Helm)
set -euo pipefail

die() {
  echo "profile-env.sh: $*" >&2
  exit 1
}

: "${PROFILER_DIR:=/cache/profiler-output}" "${EXTRA_ARGS_INDEX:=0}" "${FORMAT:=helm}"

[[ "$PROFILER_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "PROFILER_DIR must be an absolute path of letters, digits and . _ / -: $PROFILER_DIR"
[[ "$EXTRA_ARGS_INDEX" =~ ^(0|[1-9][0-9]*)$ ]] || die "EXTRA_ARGS_INDEX must be a non-negative integer: $EXTRA_ARGS_INDEX"

NEXT_INDEX=$((EXTRA_ARGS_INDEX + 1))

case "$FORMAT" in
  helm)
    echo "--set-string engine.extraArgs[$EXTRA_ARGS_INDEX]=--profiler-config.profiler=torch"
    echo "--set-string engine.extraArgs[$NEXT_INDEX]=--profiler-config.torch_profiler_dir=$PROFILER_DIR"
    ;;
  args)
    echo "--profiler-config.profiler=torch"
    echo "--profiler-config.torch_profiler_dir=$PROFILER_DIR"
    ;;
  *)
    die "FORMAT must be helm or args: $FORMAT"
    ;;
esac
