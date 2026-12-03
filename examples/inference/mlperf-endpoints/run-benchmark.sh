#!/usr/bin/env bash
# Run one MLPerf Endpoints benchmark (mlcommons/endpoints v1.0.0-launch,
# Concurrency mode) in the cluster against a serving chart that is already
# deployed, and copy its results out. Deploying the chart is the caller's
# job, as with examples/inference/_shared/load-replay.
#
# 1. Validates the environment below and refuses to start if a previous
#    mlperf-endpoints Job is still in the namespace.
# 2. Renders benchmark-job.yaml with envsubst and applies it.
# 3. Waits for the pod, then for /results/exit-code, copies /results to
#    OUT_DIR with kubectl cp, and releases the pod.
# 4. Writes OUT_DIR/run.json: the part of record.py's --meta this script
#    knows (run id, workload, model id, the benchmark's start and end).
# 5. Exits with the benchmark's own exit code.
#
# Required environment:
#   NAMESPACE    namespace of the target Service; the Job runs there
#   TARGET_URL   endpoint of the serving chart, for example
#                http://agg-vllm-agg-baseline:8000
#   MODEL_ID     model the target serves (the name clients send as "model")
#   RUN_ID       caller-chosen run identifier
# Optional environment:
#   CONCURRENCY  concurrent requests (default 4)
#   NUM_SAMPLES  samples drawn from the dataset (default 32)
#   PROFILE      1 to start/stop vLLM's torch profiler around the run
#                (default 0; see profile-env.sh)
#   OUT_DIR      where results are copied (default results-$RUN_ID)
#   POD_TIMEOUT  wait for the pod to be Ready (default 15m)
#   RUN_TIMEOUT_SECONDS  wait for the benchmark to finish (default 3600)
set -euo pipefail

die() {
  echo "run-benchmark.sh: $*" >&2
  exit 1
}

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

: "${CONCURRENCY:=4}" "${NUM_SAMPLES:=32}" "${PROFILE:=0}"
: "${POD_TIMEOUT:=15m}" "${RUN_TIMEOUT_SECONDS:=3600}"

for name in NAMESPACE TARGET_URL MODEL_ID RUN_ID; do
  [ -n "${!name:-}" ] || die "set $name (see the header of this script)"
done
: "${OUT_DIR:=results-$RUN_ID}"

# The values are substituted into the Job manifest: allow only characters
# that cannot break out of a quoted YAML string or a shell word.
[[ "$TARGET_URL" =~ ^https?://[A-Za-z0-9.:/_-]+$ ]] || die "TARGET_URL must be an http(s) URL without quotes or spaces: $TARGET_URL"
[[ "$MODEL_ID" =~ ^[A-Za-z0-9._/-]+$ ]] || die "MODEL_ID may contain only letters, digits and . _ / -: $MODEL_ID"
[[ "$RUN_ID" =~ ^[A-Za-z0-9._-]+$ ]] || die "RUN_ID may contain only letters, digits and . _ -: $RUN_ID"
[[ "$CONCURRENCY" =~ ^[1-9][0-9]*$ ]] || die "CONCURRENCY must be a positive integer: $CONCURRENCY"
[[ "$NUM_SAMPLES" =~ ^[1-9][0-9]*$ ]] || die "NUM_SAMPLES must be a positive integer: $NUM_SAMPLES"
[[ "$PROFILE" =~ ^[01]$ ]] || die "PROFILE must be 0 or 1: $PROFILE"
[[ "$RUN_TIMEOUT_SECONDS" =~ ^[1-9][0-9]*$ ]] || die "RUN_TIMEOUT_SECONDS must be a positive integer: $RUN_TIMEOUT_SECONDS"

for tool in kubectl envsubst python3; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
done
[ ! -e "$OUT_DIR" ] || die "$OUT_DIR already exists; choose another RUN_ID or OUT_DIR"

if kubectl get job mlperf-endpoints -n "$NAMESPACE" >/dev/null 2>&1; then
  die "job mlperf-endpoints already exists in $NAMESPACE; delete it first: kubectl delete job mlperf-endpoints -n $NAMESPACE"
fi

export TARGET_URL MODEL_ID CONCURRENCY NUM_SAMPLES PROFILE
# shellcheck disable=SC2016 # the variable list is for envsubst, not the shell
envsubst '${TARGET_URL} ${MODEL_ID} ${CONCURRENCY} ${NUM_SAMPLES} ${PROFILE}' \
  <"$here/benchmark-job.yaml" | kubectl apply -n "$NAMESPACE" -f -

echo "run-benchmark.sh: waiting for the Job controller to create the pod"
# `kubectl wait -l ...` exits immediately with "no matching resources found"
# if zero pods match the selector yet, which is true for a few moments right
# after `kubectl apply` -- poll for existence first, then wait for Ready.
pod_exist_waited=0
until [ -n "$(kubectl get pods -n "$NAMESPACE" -l job-name=mlperf-endpoints -o name 2>/dev/null)" ]; do
  [ "$pod_exist_waited" -lt 120 ] || die "no pod appeared for job mlperf-endpoints within 120s of kubectl apply"
  sleep 2
  pod_exist_waited=$((pod_exist_waited + 2))
done
pod="$(kubectl get pods -n "$NAMESPACE" -l job-name=mlperf-endpoints -o jsonpath='{.items[0].metadata.name}')"

echo "run-benchmark.sh: waiting for $pod to be Ready"
kubectl wait -n "$NAMESPACE" --for=condition=Ready "pod/$pod" --timeout="$POD_TIMEOUT"

echo "run-benchmark.sh: waiting for $pod to finish (up to ${RUN_TIMEOUT_SECONDS}s)"
waited=0
until kubectl exec -n "$NAMESPACE" "$pod" -- test -e /results/exit-code 2>/dev/null; do
  phase="$(kubectl get pod -n "$NAMESPACE" "$pod" -o jsonpath='{.status.phase}' 2>/dev/null || echo "")"
  case "$phase" in
    Failed|Unknown|"")
      [ -n "$phase" ] || phase="(pod not found)"
      die "pod $pod is $phase, not waiting out the full ${RUN_TIMEOUT_SECONDS}s; inspect with: kubectl describe pod -n $NAMESPACE $pod"
      ;;
  esac
  [ "$waited" -lt "$RUN_TIMEOUT_SECONDS" ] || die "the benchmark did not finish within ${RUN_TIMEOUT_SECONDS}s; inspect with: kubectl logs -n $NAMESPACE $pod"
  sleep 15
  waited=$((waited + 15))
done

kubectl cp -n "$NAMESPACE" "$pod:/results" "$OUT_DIR"
kubectl exec -n "$NAMESPACE" "$pod" -- touch /results/.collected
kubectl logs -n "$NAMESPACE" "$pod" >"$OUT_DIR/pod.log" 2>&1 || true

bench_rc="$(tr -d '[:space:]' <"$OUT_DIR/exit-code")"
[[ "$bench_rc" =~ ^(0|[1-9][0-9]*)$ ]] || die "unreadable exit code in $OUT_DIR/exit-code"

python3 -I - "$OUT_DIR" "$RUN_ID" "$CONCURRENCY" "$NUM_SAMPLES" "$MODEL_ID" <<'EOF'
import json, os, sys
out_dir, run_id, concurrency, num_samples, model_id = sys.argv[1:]
meta = {
    "run_id": run_id,
    "workload": {"concurrency": int(concurrency), "num_samples": int(num_samples)},
    "software": {"model_id": model_id},
}
for key in ("started_at", "ended_at"):
    path = os.path.join(out_dir, key)
    if os.path.exists(path):
        with open(path) as f:
            meta[key] = f.read().strip()
with open(os.path.join(out_dir, "run.json"), "w") as f:
    json.dump(meta, f, indent=2)
    f.write("\n")
EOF

if [ "$bench_rc" -ne 0 ]; then
  echo "run-benchmark.sh: benchmark failed with exit code $bench_rc; see $OUT_DIR/harness.log and $OUT_DIR/pod.log" >&2
  exit "$bench_rc"
fi
echo "run-benchmark.sh: results in $OUT_DIR (result_summary.json, run.json)"
