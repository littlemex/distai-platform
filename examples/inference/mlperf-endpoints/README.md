# MLPerf Endpoints harness against this platform's serving charts

This directory runs MLCommons' own MLPerf Endpoints v1.0 harness, [`mlcommons/endpoints`](https://github.com/mlcommons/endpoints) at tag `v1.0.0-launch` (Apache-2.0), against this platform's [`vllm/agg-baseline`](../vllm/agg-baseline/) chart, and writes one provisional run record per run. It is the first phase of [#119](https://github.com/littlemex/distai-platform/issues/119), the first inference-side plug-in of the run-record contract in [#118](https://github.com/littlemex/distai-platform/issues/118): prove that the official CLI, unmodified, completes a run against this platform's own chart with no server-side code change, and keep the CLI's own metrics output as it is.

**This is not an MLPerf submission and not comparable to one.** The run uses a small stand-in model, the harness's own smoke-test dataset, a concurrency of 4 and a few dozen samples on one light-tier GPU, none of which an official run allows. The record makes no accuracy claim (`"accuracy": "not_measured"`) and no compliance claim of any kind; `enable_salt` and every other compliance flag are left unset. A number from this directory is evidence that the wiring works on this platform, nothing more.

| Piece | What it does |
| --- | --- |
| [`run-benchmark.sh`](run-benchmark.sh) | Validates the environment, renders and applies `benchmark-job.yaml` in the target's namespace, waits for the run, copies `/results` out and writes `run.json` |
| [`benchmark-job.yaml`](benchmark-job.yaml) | A `batch/v1` Job: one CPU-only `python:3.12` container that installs the pinned harness and runs `inference-endpoint benchmark online --load-pattern concurrency` |
| [`cost_estimate.py`](cost_estimate.py) | A coarse cost estimate: a caller-supplied on-demand hourly price x the run's wall-clock duration |
| [`record.py`](record.py) | Assembles the run record from the harness's own `result_summary.json`, the run metadata, the cost estimate and an optional profile address |
| [`profile-env.sh`](profile-env.sh) | Prints the Helm arguments that turn on vLLM's own PyTorch profiler, for a run flagged as a baseline before it starts |

The pieces are separate on purpose, as `run-load.sh` and `score.py` are in [`../_shared/`](../_shared/): the run, the cost and the record are each testable on their own, and a record can be rebuilt from saved results without re-running the benchmark.

`vllm/neuron` is out of scope for this phase, as #119 states: Neuron serving generally needs a compiled, fixed-shape model, and this phase does not attempt to resolve how that fits the benchmark's workloads.

## Prerequisites

| Requirement | Why |
| --- | --- |
| Everything [`vllm/agg-baseline`](../vllm/agg-baseline/README.md#prerequisites) needs: an EKS cluster with NVIDIA GPU nodes and the NVIDIA device plugin, nodes that can pull images from Docker Hub and weights from Hugging Face | The server under test |
| One light-tier GPU node, for example a `g6.xlarge` (one NVIDIA L4, 24 GB) | The stand-in model and its KV cache fit one such GPU |
| Nodes that can pull `python:3.12.8-slim-bookworm` from Docker Hub and reach `github.com` and the Python Package Index | The benchmark Job downloads the harness's source archive at the pinned tag and installs it at run time; no image is built |
| `kubectl`, Helm 3.8 or later, `envsubst` (GNU gettext) and Python 3.9 or later on your workstation | Installing the chart, rendering the Job, `cost_estimate.py` and `record.py` (standard library only) |

The benchmark pod carries the label `app.kubernetes.io/name: load-replay`, because the serving charts' NetworkPolicy admits only pods with that label to the engine port; it is told apart from the shared load-replay Job by `app.kubernetes.io/component: mlperf-endpoints`. No chart value changes for this.

## Deploy

Deploy the chart with a small, ungated model. `Qwen/Qwen2.5-0.5B-Instruct` is the proposed stand-in: it fits one light-tier GPU and needs no Hugging Face token. It is only a parameter; any small chat model the chart can serve works, and the dataset needs no tool calling, so no tool-call parser is set.

```bash
git clone https://github.com/littlemex/distai-platform.git
cd distai-platform
export NAMESPACE=mlperf-demo
export RELEASE=agg
export MODEL_ID=Qwen/Qwen2.5-0.5B-Instruct
export MODEL_REVISION=main
helm install "$RELEASE" examples/inference/vllm/agg-baseline \
  --namespace "$NAMESPACE" --create-namespace \
  --set model.name="$MODEL_ID" \
  --set model.revision="$MODEL_REVISION"
kubectl rollout status deployment -n "$NAMESPACE" -l app.kubernetes.io/instance="$RELEASE" --timeout=40m
```

Pin `MODEL_REVISION` to a commit of the model repository for any run whose record you keep; `main` moves.

## Run

One copy-paste sequence: the benchmark, then the cost estimate, then the record. The instance values and the hourly price are inputs you supply; nothing here looks up a price. The price below is an example; use the current on-demand price of your instance type in your Region.

```bash
export TARGET_URL="http://$RELEASE-vllm-agg-baseline:8000"
export RUN_ID=mlperf-endpoints-phase1-run1
export CONCURRENCY=4
export NUM_SAMPLES=32
export INSTANCE_TYPE=g6.xlarge
export INSTANCE_COUNT=1
export ACCELERATOR=nvidia-l4
export IMAGE_TAG=v0.34.0-efa
export HOURLY_USD=0.8048
examples/inference/mlperf-endpoints/run-benchmark.sh
export OUT_DIR="results-$RUN_ID"
python3 examples/inference/mlperf-endpoints/cost_estimate.py \
  --hourly-usd "$HOURLY_USD" --instance-count "$INSTANCE_COUNT" \
  --started-at "$(cat "$OUT_DIR/started_at")" --ended-at "$(cat "$OUT_DIR/ended_at")" \
  --out "$OUT_DIR/cost.json"
cat >"$OUT_DIR/deploy.json" <<EOF
{
  "instance": {"type": "$INSTANCE_TYPE", "count": $INSTANCE_COUNT, "accelerator": "$ACCELERATOR"},
  "software": {
    "chart": "examples/inference/vllm/agg-baseline",
    "image_tag": "$IMAGE_TAG",
    "model_revision": "$MODEL_REVISION"
  }
}
EOF
python3 examples/inference/mlperf-endpoints/record.py \
  --summary "$OUT_DIR/result_summary.json" \
  --meta "$OUT_DIR/run.json" --meta "$OUT_DIR/deploy.json" \
  --cost "$OUT_DIR/cost.json" \
  --out "$OUT_DIR/record.json"
cat "$OUT_DIR/record.json"
```

`run-benchmark.sh` reads `NAMESPACE`, `TARGET_URL`, `MODEL_ID` and `RUN_ID` (required), `CONCURRENCY` (default 4), `NUM_SAMPLES` (default 32), `PROFILE` (default 0, see below) and `OUT_DIR` (default `results-$RUN_ID`). It does not deploy the chart. It exits with the benchmark's own exit code, so a failed run stops the sequence before a record is written. Delete the Job with `kubectl delete job mlperf-endpoints -n "$NAMESPACE"` before the next run; the script refuses to start while it exists.

What lands in `results-$RUN_ID/`:

| File | Content |
| --- | --- |
| `result_summary.json` | The harness's own summary, as it wrote it (copied from `report/`) |
| `report/` | The harness's whole `--report-dir`, unmodified |
| `command.txt`, `harness.log`, `pod.log` | The exact CLI invocation and its output |
| `harness-source.txt`, `pip-freeze.txt`, `pip-install.log` | The source archive URL and its sha256, and the installed package versions |
| `started_at`, `ended_at` | UTC timestamps of the benchmark itself, installation excluded; the cost estimate uses this span |
| `exit-code` | The benchmark's exit code |
| `run.json` | The part of the record's metadata `run-benchmark.sh` knows: run id, concurrency, samples, model id, timestamps |
| `cost.json`, `deploy.json`, `record.json` | Written by the sequence above |

## Verify

The run worked when `run-benchmark.sh` exited 0 and the record exists with the harness's own metrics under `performance`:

```bash
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["accuracy"]); print(sorted(r["performance"]))' "$OUT_DIR/record.json"
```

The first line is `not_measured`. The second lists the harness's own top-level summary keys, for example its TTFT and whichever of TPOT and token throughput it reports for Concurrency mode at this version. This directory does not rename, recompute or add to them: a metric the harness does not report is absent, not zero.

## The run record

`record.py` writes one JSON object, a provisional ledger entry in the shape #118 fixes until its run store exists:

```json
{
  "run_id": "mlperf-endpoints-phase1-run1",
  "issue": 119,
  "phase": 1,
  "workload": {
    "benchmark": "mlperf-endpoints-v1.0",
    "harness": "mlcommons/endpoints",
    "harness_ref": "v1.0.0-launch",
    "mode": "online",
    "load_pattern": "concurrency",
    "concurrency": 4,
    "dataset": "tests/assets/datasets/dummy_1k.jsonl",
    "num_samples": 32
  },
  "instance": {"type": "g6.xlarge", "count": 1, "accelerator": "nvidia-l4"},
  "software": {
    "chart": "examples/inference/vllm/agg-baseline",
    "image_tag": "v0.34.0-efa",
    "model_id": "Qwen/Qwen2.5-0.5B-Instruct",
    "model_revision": "main"
  },
  "performance": {"...": "the harness's own result_summary.json keys, verbatim"},
  "accuracy": "not_measured",
  "cost": {
    "granularity": "cell_day_coarse_estimate",
    "estimate_usd": 0.067067,
    "basis": "on-demand hourly price 0.8048 USD (caller-supplied, not fetched) x 1 instance(s) x 300 s wall-clock run duration; excludes idle time, storage, data transfer and any discount"
  },
  "profile": null,
  "flagged_as": null,
  "started_at": "2026-11-29T01:00:00Z",
  "ended_at": "2026-11-29T01:05:00Z"
}
```

| Field | Source |
| --- | --- |
| `run_id`, `workload.concurrency`, `workload.num_samples`, `software.model_id`, `started_at`, `ended_at` | `run.json`, written by `run-benchmark.sh` |
| `instance.*`, `software.chart`, `software.image_tag`, `software.model_revision` | Supplied by the caller (`deploy.json` above) |
| `issue`, `phase`, the rest of `workload`, `accuracy` | Fixed by this example |
| `performance` | The harness's own `result_summary.json`, every top-level key copied as is |
| `cost` | `cost_estimate.py` |
| `profile` | `--profile`, the address of a captured trace; null when omitted |
| `flagged_as` | Optional `flagged_as` in a `--meta` file, for example `"baseline"`; null otherwise |

`--meta` can be given several times; the files are merged in order, a later one winning on the same key. A missing or malformed required input (`run_id`, `workload`, `instance`, `software`, the summary, `cost`, `started_at`, `ended_at`) makes `record.py` exit 1 with one message naming every problem it found, and nothing is written.

The cost is deliberately coarse: the serving instances' on-demand price over the benchmark's own wall-clock span, nothing else (no idle time before or after, storage, data transfer or discount). `cost_estimate.py` also takes `--duration-seconds` instead of the two timestamps.

## Deep-dive profile (optional, off by default)

A profile is captured only on a run that is flagged as a baseline before it starts, never added to a run that already finished (#118). Nothing in the chart's own `values.yaml` changes: `profile-env.sh` prints the Helm arguments that set `VLLM_TORCH_PROFILER_DIR` on the engine container, which makes vLLM expose `POST /start_profile` and `POST /stop_profile`, and `PROFILE=1` makes the benchmark Job call them around the run. Use one engine replica (the chart's default), so both calls reach the engine that serves the run. Install the chart this way instead of the [Deploy](#deploy) step (after `helm uninstall` if it is already installed).

```bash
export PROFILER_DIR=/cache/profiler-output
helm install "$RELEASE" examples/inference/vllm/agg-baseline \
  --namespace "$NAMESPACE" --create-namespace \
  --set model.name="$MODEL_ID" \
  --set model.revision="$MODEL_REVISION" \
  $(examples/inference/mlperf-endpoints/profile-env.sh)
kubectl rollout status deployment -n "$NAMESPACE" -l app.kubernetes.io/instance="$RELEASE" --timeout=40m
export RUN_ID=mlperf-endpoints-phase1-baseline1
export PROFILE=1
examples/inference/mlperf-endpoints/run-benchmark.sh
export OUT_DIR="results-$RUN_ID"
export ENGINE_POD="$(kubectl get pods -n "$NAMESPACE" -l app.kubernetes.io/instance="$RELEASE" -o jsonpath='{.items[0].metadata.name}')"
kubectl cp -n "$NAMESPACE" "$ENGINE_POD:$PROFILER_DIR" "$OUT_DIR/profile"
printf '{"flagged_as": "baseline"}\n' >"$OUT_DIR/flag.json"
```

Then run the `cost_estimate.py` and `record.py` steps of [Run](#run) with `--meta "$OUT_DIR/flag.json" --profile "$OUT_DIR/profile"` added to `record.py`. The `profile` field holds the trace directory's address as given, for example `results-mlperf-endpoints-phase1-baseline1/profile` for the local copy, or an object-store location such as `s3://example-bucket/profiles/mlperf-endpoints-phase1-baseline1/` once the trace is uploaded. `record.py` warns when a profile is recorded without `flagged_as`.

The trace directory is on the engine's cache volume (`/cache`, an `emptyDir` by default): copy it out before the engine pod is replaced. The profiler adds overhead to the server, so a profiled run's `performance` numbers are not comparable with an unprofiled run's.

## Known issues

- The benchmark Job installs the harness from the GitHub source archive of tag `v1.0.0-launch`, not from a built image, so a run needs outbound access to `github.com` and the Python Package Index, and the harness's own Python dependencies resolve at install time. `pip-freeze.txt` records what was installed. Set `HARNESS_SHA256` in `benchmark-job.yaml` to require a known archive digest.
- `TARGET_URL` is passed to `--endpoints` as the chart's base URL. The harness, not this directory, decides which OpenAI-compatible path it calls under it.
- At the pinned vLLM image, `VLLM_TORCH_PROFILER_DIR` is the profiler switch this directory relies on; a later vLLM release may replace the environment variable with a command-line profiler configuration, which `profile-env.sh` would then have to follow.
- The client and the server share no clock: `started_at` and `ended_at` are taken in the benchmark pod around the CLI invocation.

## Clean up

```bash
kubectl delete job mlperf-endpoints -n "$NAMESPACE"
helm uninstall "$RELEASE" -n "$NAMESPACE"
```
