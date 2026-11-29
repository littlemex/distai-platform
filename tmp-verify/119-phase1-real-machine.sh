#!/usr/bin/env bash
# Real-machine verification, Issue #119 Phase 1 (MLPerf Endpoints wiring, inference).
# Runs entirely on the distai-platform EC2 runner. NOT part of the PR diff -- lives
# only on a throwaway verification branch (never merged into feat/119-...).
#
# Builds one new cell via infra/foundation (terraform apply, not the
# auto-destroying infra/foundation/tests/1.e2e.sh), a stand-in Karpenter + GPU
# NodePool + NVIDIA device plugin install (same chart/version/values as
# gitops/addons/karpenter, gitops/charts/capacity-pool and
# gitops/addons/accel-nvidia-device-plugin, installed directly with helm instead of
# through the Argo CD delivery layer -- this verification's scope is the
# examples/inference/mlperf-endpoints/ wiring, not re-verifying the delivery layer,
# which #19/#25 already own and verify separately). Then follows
# examples/inference/mlperf-endpoints/README.md's own Deploy / Run / Deep-dive
# profile sections verbatim (one run, flagged as a baseline from the start so the
# profiler is attached to the same run_id, per #118's design), computes the real
# cost, writes the run record, tears every resource down and runs a read-only
# leftover sweep.
set -euo pipefail

: "${AWS_PROFILE:?export AWS_PROFILE}"
: "${AWS_REGION:?export AWS_REGION}"
: "${NAME:?export NAME (cell and cluster name)}"
: "${STATE_BUCKET:?export STATE_BUCKET}"
: "${STATE_REGION:?export STATE_REGION}"
: "${ADMIN_PRINCIPAL_ARN:?export ADMIN_PRINCIPAL_ARN}"
: "${MY_CIDR:?export MY_CIDR}"
export AWS_PROFILE AWS_REGION

TERRAFORM="${TERRAFORM:-terraform}"
RUN_ID="${RUN_ID:-bench119-$(date -u +%Y%m%d%H%M%S)}"
WORK_DIR="$(mktemp -d)"
export TF_DATA_DIR="${WORK_DIR}/.terraform"
export KUBECONFIG="${WORK_DIR}/kubeconfig"
export TF_IN_AUTOMATION=1
ROOT="$(pwd)/infra/foundation"
STATE_KEY="distai-platform/${AWS_REGION}/${NAME}/foundation"
NS="bench119"
RELEASE="bench"
MODEL_ID="Qwen/Qwen2.5-0.5B-Instruct"
MODEL_REVISION="main"
GPU_START_EPOCH=0
GPU_END_EPOCH=0
DESTROYED=0
VPC_ID=""
FAILED_STEP=""
STOP_REASON="completed"

# shellcheck source=../infra/foundation/tests/e2e-lib.sh
source "infra/foundation/tests/e2e-lib.sh"

TEST_TAG_KEY="distai-platform-bench119"

cleanup() {
  local rc=$?
  set +e
  if [[ "${rc}" -ne 0 && "${STOP_REASON}" == "completed" ]]; then
    STOP_REASON="${FAILED_STEP:-exit ${rc}}"
  fi
  if [[ "${GPU_END_EPOCH}" -eq 0 && "${GPU_START_EPOCH}" -ne 0 ]]; then
    GPU_END_EPOCH="$(date +%s)"
  fi
  info "GPU node wall-clock seconds this attempt: $(( GPU_END_EPOCH - GPU_START_EPOCH > 0 ? GPU_END_EPOCH - GPU_START_EPOCH : 0 ))"
  info "STOP_REASON=${STOP_REASON}"
  info "RUN_ID=${RUN_ID}"
  if [[ "${DESTROYED}" -eq 0 ]]; then
    info "cleanup: destroying the cell"
    tf destroy -auto-approve -input=false -var-file="${TFVARS}" || log "FAIL cleanup: terraform destroy exited non-zero; manual removal needed for ${NAME}"
    report_leftovers 60 || true
    DESTROYED=1
  fi
  if [[ "${rc}" -eq 0 ]]; then
    log "RESULT PASS (run ${RUN_ID}, work dir ${WORK_DIR})"
  else
    log "RESULT FAIL: ${STOP_REASON} (run ${RUN_ID}, work dir ${WORK_DIR})"
  fi
  exit "${rc}"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

TFVARS="${WORK_DIR}/bench.tfvars.json"
cat >"${TFVARS}" <<JSON
{
  "name": "${NAME}",
  "region": "${AWS_REGION}",
  "endpoint_public_access_cidrs": ["${MY_CIDR}"],
  "admin_principal_arns": ["${ADMIN_PRINCIPAL_ARN}"],
  "tags": {"${TEST_TAG_KEY}": "${RUN_ID}", "distai-platform/cell": "${NAME}"}
}
JSON

tf init -input=false -reconfigure \
  -backend-config="bucket=${STATE_BUCKET}" \
  -backend-config="key=${STATE_KEY}" \
  -backend-config="region=${STATE_REGION}" \
  -backend-config="use_lockfile=true" \
  || fail "terraform init"
pass "terraform init, key ${STATE_KEY}"

existing_state="$(tf state list 2>&1 || true)"
[[ -z "${existing_state}" || "${existing_state}" == *"No state file"* ]] \
  || fail "state at ${STATE_KEY} already has resources"
pass "state empty before apply"

apply_start="$(date +%s)"
tf apply -auto-approve -input=false -var-file="${TFVARS}" || fail "terraform apply"
pass "terraform apply ($(($(date +%s) - apply_start))s)"

CLUSTER_NAME="$(tf_out cluster_name)"
NODE_ROLE="$(tf_out karpenter_node_role_name)"
INTERRUPTION_QUEUE="$(tf_out karpenter_interruption_queue_name)"
VPC_ID="$(tf_out vpc_id)"
aws eks update-kubeconfig --name "${CLUSTER_NAME}" --region "${AWS_REGION}" >/dev/null || fail "update-kubeconfig"
kubectl get nodes >/dev/null || fail "kubectl reach the cluster"
pass "kubeconfig, cluster reachable"

helm upgrade --install karpenter-crd oci://public.ecr.aws/karpenter/karpenter-crd \
  --version 1.15.2 -n kube-system --wait --timeout 5m || fail "install karpenter-crd"
helm upgrade --install karpenter oci://public.ecr.aws/karpenter/karpenter \
  --version 1.15.2 -n kube-system --skip-crds --wait --timeout 5m \
  --set serviceAccount.name=karpenter \
  --set "tolerations[0].key=CriticalAddonsOnly" \
  --set "tolerations[0].operator=Exists" \
  --set settings.clusterName="${CLUSTER_NAME}" \
  --set settings.interruptionQueue="${INTERRUPTION_QUEUE}" \
  --set controller.env[0].name=AWS_REGION \
  --set controller.env[0].value="${AWS_REGION}" \
  || fail "install karpenter"
kubectl -n kube-system rollout status deploy/karpenter --timeout=3m || fail "karpenter Ready"
pass "karpenter installed and Ready"

# capacity-pool's own templates render a Kueue ResourceFlavor unconditionally
# (gitops/charts/capacity-pool/templates/resourceflavor.yaml); without Kueue's
# CRDs installed, that object's apiVersion has no matching kind and the whole
# release fails (found on attempt 1 of this verification). Kueue is not
# otherwise needed here (the vllm/agg-baseline chart is a plain Deployment,
# never admitted through a Kueue LocalQueue), but its CRDs are a real
# dependency of this chart regardless -- same chart/version as
# gitops/addons/kueue, controller left at its own defaults (no values).
helm upgrade --install kueue oci://registry.k8s.io/kueue/charts/kueue \
  --version 0.20.6 -n kueue-system --create-namespace --wait --timeout 5m \
  || fail "install kueue"
kubectl -n kueue-system rollout status deploy/kueue-controller-manager --timeout=3m || fail "kueue Ready"
pass "kueue installed and Ready (for its CRDs; no ClusterQueue/LocalQueue used)"

helm upgrade --install bench-gpu-pool gitops/charts/capacity-pool -n kube-system \
  --set clusterName="${CLUSTER_NAME}" \
  --set nodeRole="${NODE_ROLE}" \
  --set pool.name=bench-gpu \
  --set pool.capacityType=flex \
  --set-json 'pool.requirements=[{"key":"kubernetes.io/arch","operator":"In","values":["amd64"]},{"key":"karpenter.k8s.aws/instance-family","operator":"In","values":["g5","g6e"]}]' \
  --set pool.disruption.consolidationPolicy=WhenEmptyOrUnderutilized \
  --set pool.disruption.consolidateAfter=15m \
  --set pool.rootVolumeSizeGi=100Gi \
  --set accelerator.resourceName=nvidia.com/gpu \
  --set accelerator.taint.key=nvidia.com/gpu \
  --set accelerator.taint.value=true \
  --set accelerator.taint.effect=NoSchedule \
  --set accelerator.methodLabel.key=distai.dev/nvidia-gpu-method \
  --set accelerator.methodLabel.value=device-plugin \
  || fail "install capacity-pool bench-gpu"
pass "GPU NodePool bench-gpu installed"

helm repo add nvdp https://nvidia.github.io/k8s-device-plugin >/dev/null
helm repo update nvdp >/dev/null
helm upgrade --install nvidia-device-plugin nvdp/nvidia-device-plugin \
  --version 0.20.2 -n nvidia-device-plugin --create-namespace \
  --set nodeSelector."distai\.dev/nvidia-gpu-method"=device-plugin \
  --set "tolerations[0].key=CriticalAddonsOnly" --set "tolerations[0].operator=Exists" \
  --set "tolerations[1].key=nvidia.com/gpu" --set "tolerations[1].operator=Exists" --set "tolerations[1].effect=NoSchedule" \
  --set affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution.nodeSelectorTerms[0].matchExpressions[0].key="distai.dev/nvidia-gpu-method" \
  --set affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution.nodeSelectorTerms[0].matchExpressions[0].operator=In \
  --set affinity.nodeAffinity.requiredDuringSchedulingIgnoredDuringExecution.nodeSelectorTerms[0].matchExpressions[0].values[0]=device-plugin \
  || fail "install nvidia-device-plugin"
pass "nvidia-device-plugin installed"

# ---- Deploy (README.md "Deep-dive profile" variant: profiler on from the start) ----
GPU_START_EPOCH="$(date +%s)"
kubectl create namespace "${NS}" --dry-run=client -o yaml | kubectl apply -f -
PROFILER_DIR=/cache/profiler-output
mapfile -t PROFILE_HELM_ARGS < <(PROFILER_DIR="${PROFILER_DIR}" bash examples/inference/mlperf-endpoints/profile-env.sh)
helm upgrade --install "${RELEASE}" examples/inference/vllm/agg-baseline -n "${NS}" \
  --set model.name="${MODEL_ID}" \
  --set model.revision="${MODEL_REVISION}" \
  --set engine.nodeSelector."distai\.dev/nvidia-gpu-method"=device-plugin \
  --set "engine.tolerations[0].key=nvidia.com/gpu" --set "engine.tolerations[0].operator=Exists" --set "engine.tolerations[0].effect=NoSchedule" \
  "${PROFILE_HELM_ARGS[@]}" \
  || fail "install vllm agg-baseline"
kubectl rollout status deployment -n "${NS}" -l app.kubernetes.io/instance="${RELEASE}" --timeout=20m || fail "vllm agg-baseline Ready"
pass "vllm agg-baseline Ready, GPU node launched"

INSTANCE_ID="$(kubectl get nodes -l distai.dev/nvidia-gpu-method=device-plugin -o jsonpath='{.items[0].spec.providerID}' | awk -F/ '{print $NF}')"
INSTANCE_TYPE="$(aws ec2 describe-instances --instance-ids "${INSTANCE_ID}" --query 'Reservations[0].Instances[0].InstanceType' --output text)"
LIFECYCLE_RAW="$(aws ec2 describe-instances --instance-ids "${INSTANCE_ID}" --query 'Reservations[0].Instances[0].InstanceLifecycle' --output text)"
AZ="$(aws ec2 describe-instances --instance-ids "${INSTANCE_ID}" --query 'Reservations[0].Instances[0].Placement.AvailabilityZone' --output text)"
LIFECYCLE="on-demand"; [[ "${LIFECYCLE_RAW}" != "None" ]] && LIFECYCLE="spot"
ENGINE_POD="$(kubectl get pods -n "${NS}" -l app.kubernetes.io/instance="${RELEASE}" -o jsonpath='{.items[0].metadata.name}')"
ACCELERATOR_RAW="$(kubectl exec -n "${NS}" "${ENGINE_POD}" -- nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n1 || echo unknown)"
ACCELERATOR="nvidia.com/gpu:${ACCELERATOR_RAW// /_}"
info "GPU node: ${INSTANCE_ID} ${INSTANCE_TYPE} ${LIFECYCLE} ${AZ} accelerator=${ACCELERATOR_RAW}"

if [[ "${LIFECYCLE}" == "spot" ]]; then
  HOURLY_USD="$(aws ec2 describe-spot-price-history --instance-types "${INSTANCE_TYPE}" \
    --availability-zone "${AZ}" --product-descriptions Linux/UNIX --max-results 1 \
    --query 'SpotPriceHistory[0].SpotPrice' --output text)"
  PRICE_SOURCE="aws ec2 describe-spot-price-history, instance-type=${INSTANCE_TYPE} az=${AZ}, at run time"
else
  HOURLY_USD="$(aws pricing get-products --region us-east-1 --service-code AmazonEC2 \
    --filters "Type=TERM_MATCH,Field=instanceType,Value=${INSTANCE_TYPE}" \
              "Type=TERM_MATCH,Field=location,Value=US East (N. Virginia)" \
              "Type=TERM_MATCH,Field=operatingSystem,Value=Linux" \
              "Type=TERM_MATCH,Field=tenancy,Value=Shared" \
              "Type=TERM_MATCH,Field=preInstalledSw,Value=NA" \
              "Type=TERM_MATCH,Field=capacitystatus,Value=Used" \
    --query 'PriceList[0]' --output text 2>/dev/null | python3 -I -c '
import json,sys
d=json.loads(sys.stdin.read())
od=list(d["terms"]["OnDemand"].values())[0]
pd=list(od["priceDimensions"].values())[0]
print(pd["pricePerUnit"]["USD"])
' || echo "")"
  PRICE_SOURCE="aws pricing get-products, instanceType=${INSTANCE_TYPE}, us-east-1 On-Demand, at run time"
fi
[[ -n "${HOURLY_USD}" && "${HOURLY_USD}" != "None" ]] || fail "could not determine ${LIFECYCLE} hourly price for ${INSTANCE_TYPE}"
info "HOURLY_USD=${HOURLY_USD} source: ${PRICE_SOURCE}"

# ---- Run (README.md "Run" section, PROFILE=1) ----
export TARGET_URL="http://${RELEASE}-vllm-agg-baseline:8000"
export MODEL_ID
export RUN_ID
export NAMESPACE="${NS}"
export CONCURRENCY=4
export NUM_SAMPLES=32
export PROFILE=1
examples/inference/mlperf-endpoints/run-benchmark.sh || fail "run-benchmark.sh"
OUT_DIR="results-${RUN_ID}"
pass "mlcommons/endpoints harness completed, results in ${OUT_DIR}"

kubectl cp -n "${NS}" "${ENGINE_POD}:${PROFILER_DIR}" "${OUT_DIR}/profile" || info "profile copy failed; continuing without it"
printf '{"flagged_as": "baseline"}\n' >"${OUT_DIR}/flag.json"

GPU_END_EPOCH="$(date +%s)"
python3 examples/inference/mlperf-endpoints/cost_estimate.py \
  --hourly-usd "${HOURLY_USD}" --instance-count 1 \
  --started-at "$(cat "${OUT_DIR}/started_at")" --ended-at "$(cat "${OUT_DIR}/ended_at")" \
  --out "${OUT_DIR}/cost.json" || fail "cost_estimate.py"

cat >"${OUT_DIR}/deploy.json" <<JSON
{
  "instance": {"type": "${INSTANCE_TYPE}", "count": 1, "accelerator": "${ACCELERATOR}"},
  "software": {
    "chart": "examples/inference/vllm/agg-baseline",
    "image_tag": "v0.34.0-efa",
    "model_revision": "${MODEL_REVISION}"
  }
}
JSON

python3 examples/inference/mlperf-endpoints/record.py \
  --summary "${OUT_DIR}/result_summary.json" \
  --meta "${OUT_DIR}/run.json" --meta "${OUT_DIR}/deploy.json" --meta "${OUT_DIR}/flag.json" \
  --cost "${OUT_DIR}/cost.json" \
  --profile "${OUT_DIR}/profile" \
  --out "${OUT_DIR}/record.json" || fail "record.py"
pass "run record written"

echo "===== RECORD (${OUT_DIR}/record.json) ====="
cat "${OUT_DIR}/record.json"
echo "===== lifecycle=${LIFECYCLE} az=${AZ} hourly_usd=${HOURLY_USD} ====="
tar -czf "${WORK_DIR}/results-${RUN_ID}.tar.gz" "${OUT_DIR}"
aws s3 cp "${WORK_DIR}/results-${RUN_ID}.tar.gz" "s3://${STATE_BUCKET}/distai-platform-bench119/${RUN_ID}/results.tar.gz" \
  || info "could not upload results tarball to S3; results remain only in ${OUT_DIR} on the runner"

destroy_start="$(date +%s)"
tf destroy -auto-approve -input=false -var-file="${TFVARS}" || fail "terraform destroy"
DESTROYED=1
pass "terraform destroy ($(($(date +%s) - destroy_start))s)"
report_leftovers 60 || fail "leftovers remain after destroy"
pass "leftover sweep clean"
