#!/usr/bin/env bash
# THROWAWAY, NOT FOR MERGE. Exercises exactly the GITOPS_RUN_SHAREDFS_E2E
# block of 1.e2e.sh (extracted at run time from that same file, by line
# range, so this never drifts from what the PR ships) without paying for
# the base suite's own karpenter/kueue/capacity-type steps (which include
# step 11b's real On-Demand Capacity Reservation -- out of scope for issue
# #113, which only touches the sharedfs step). Lives only on this
# disposable branch; deleted after use, like PRs #83-86's own
# "verify (throwaway, not for merge)" scripts in this repository's history.
set -euo pipefail

: "${AWS_PROFILE:?}"
: "${AWS_REGION:?}"
: "${STATE_BUCKET:?}"
: "${STATE_REGION:?}"
: "${ARGOCD_IDC_INSTANCE_ARN:?}"
: "${ARGOCD_IDC_REGION:?}"
: "${ARGOCD_IDC_IDENTITY_STORE_ID:?}"
: "${GITOPS_REVISION:?}"
export AWS_PROFILE AWS_REGION

TERRAFORM="${TERRAFORM:-terraform}"
KUBECTL="${KUBECTL:-kubectl}"
GITOPS_TEST_REPO_URL="${GITOPS_TEST_REPO_URL:-https://github.com/littlemex/distai-platform.git}"
SHAREDFS_CELL_NAME="${SHAREDFS_CELL_NAME:-dp-18-sharedfs-r1}"
E2E_LEFTOVER_GRACE_SECONDS="${E2E_LEFTOVER_GRACE_SECONDS:-600}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GITOPS_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${GITOPS_ROOT}/.." && pwd)"
FOUNDATION_ROOT="${REPO_ROOT}/infra/foundation"
E2E_SCRIPT="${SCRIPT_DIR}/1.e2e.sh"

CALLER_ARN="$(aws sts get-caller-identity --query Arn --output text)"
if [[ "${CALLER_ARN}" == arn:aws:sts::*:assumed-role/* ]]; then
  CALLER_ROLE_NAME="$(echo "${CALLER_ARN}" | sed -E 's#^arn:aws:sts::[0-9]+:assumed-role/([^/]+)/.*#\1#')"
  ADMIN_PRINCIPAL_ARN="${ADMIN_PRINCIPAL_ARN:-$(aws iam get-role --role-name "${CALLER_ROLE_NAME}" --query Role.Arn --output text)}"
else
  ADMIN_PRINCIPAL_ARN="${ADMIN_PRINCIPAL_ARN:-${CALLER_ARN}}"
fi
: "${ADMIN_PRINCIPAL_ARN:?could not resolve}"
MY_CIDR="${MY_CIDR:-$(curl -fsS https://checkip.amazonaws.com)/32}"

WORK_DIR="$(mktemp -d)"
mkdir -p "${WORK_DIR}"
TEST_TAG_KEY="distai-platform-e2e"
RUN_ID="sharedfs-only-$(date -u +%Y%m%d%H%M%S)-${RANDOM}"

SF_STATE_KEY="distai-platform/${AWS_REGION}/${SHAREDFS_CELL_NAME}/foundation"
SF_TF_DATA_DIR="${WORK_DIR}/.terraform-sharedfs"
SF_KUBECONFIG="${WORK_DIR}/kubeconfig-sharedfs"
SF_TFVARS="${WORK_DIR}/e2e-sharedfs.tfvars.json"
SF_APPLY_ATTEMPTED=0
SF_DESTROYED=0
SF_BOOTSTRAP_RAN=0
SF_VPC_ID=""
SF_ARGOCD_NS=""
SF_IMAGE="public.ecr.aws/docker/library/busybox:1.37"
FAILED_STEP=""
IDC_GROUP_ID=""

# Extract the exact helper functions the step 20 block below needs
# (log/pass/fail/info/wait_until/tf/k/require_bin/aws_text/app_field/
# app_exists/app_health/app_sync/app_healthy_synced/argocd_active/
# tag_filters/list_leftover/no_leftover/report_leftovers) from 1.e2e.sh on
# this same checkout, by name with brace-matching, never a hand-copied
# duplicate that could drift from what the PR ships.
HELPERS_FILE="${WORK_DIR}/sf-helpers.sh"
python3 - "${E2E_SCRIPT}" "${HELPERS_FILE}" <<'PYEOF'
import sys
src_path, out_path = sys.argv[1], sys.argv[2]
src = open(src_path).read().splitlines(keepends=True)
names = ["log", "pass", "fail", "info", "wait_until", "tf", "k", "require_bin",
          "aws_text", "app_field", "app_exists", "app_health", "app_sync",
          "app_healthy_synced", "argocd_active", "tag_filters", "list_leftover",
          "no_leftover", "report_leftovers"]
def extract(name):
    for i, line in enumerate(src):
        if line.startswith(name + "() {"):
            if line.rstrip().endswith("}"):
                return "".join(src[i:i + 1])
            depth = line.count("{") - line.count("}")
            j = i + 1
            while depth > 0 and j < len(src):
                depth += src[j].count("{") - src[j].count("}")
                j += 1
            return "".join(src[i:j])
    raise SystemExit(f"not found: {name}")
with open(out_path, "w") as f:
    f.write("\n".join(extract(n) for n in names))
PYEOF
[[ -s "${HELPERS_FILE}" ]] || { echo "could not extract helper functions from ${E2E_SCRIPT}" >&2; exit 1; }
# shellcheck source=/dev/null
source "${HELPERS_FILE}"

cleanup() {
  local rc=$?
  set +e
  if [[ "${SF_APPLY_ATTEMPTED}" -eq 1 && "${SF_DESTROYED}" -eq 0 ]]; then
    info "cleanup: destroying the sharedfs cell ${SHAREDFS_CELL_NAME}"
    TF_DATA_DIR="${SF_TF_DATA_DIR}" tf "${FOUNDATION_ROOT}" destroy -auto-approve -input=false -var-file="${SF_TFVARS}"
    info "cleanup: terraform destroy exit=$?"
  fi
  if [[ -n "${IDC_GROUP_ID}" ]]; then
    aws identitystore delete-group --identity-store-id "${ARGOCD_IDC_IDENTITY_STORE_ID}" \
      --region "${ARGOCD_IDC_REGION}" --group-id "${IDC_GROUP_ID}" >/dev/null 2>&1 \
      && info "cleanup: deleted temporary Identity Center group ${IDC_GROUP_ID}" \
      || info "cleanup: could not delete Identity Center group ${IDC_GROUP_ID} (remove it by hand)"
  fi
  echo
  if [[ "${rc}" -eq 0 ]]; then
    log "RESULT PASS (sharedfs-only verification, run ${RUN_ID}, work dir ${WORK_DIR})"
  else
    log "RESULT FAIL: ${FAILED_STEP:-exit ${rc}} (run ${RUN_ID}, work dir ${WORK_DIR})"
  fi
  exit "${rc}"
}
trap cleanup EXIT

IDC_GROUP_ID="$(aws identitystore create-group --identity-store-id "${ARGOCD_IDC_IDENTITY_STORE_ID}" \
  --region "${ARGOCD_IDC_REGION}" --display-name "${RUN_ID}" \
  --description "distai-platform sharedfs-only verification (#113), deleted at the end of the run" \
  --query GroupId --output text)" || fail "aws identitystore create-group"
pass "created temporary Identity Center group ${RUN_ID}"

# Extract the exact GITOPS_RUN_SHAREDFS_E2E block (step 20) from 1.e2e.sh
# on this same checkout, between its own start/end markers, and run it
# with that flag forced on -- never a hand-copied duplicate.
SF_BLOCK="${WORK_DIR}/sharedfs-block.sh"
awk '
  /^# ------------------- 20\. sharedfs cell: per-team isolation/ { grab=1 }
  grab { print }
  grab && /^git -C "\$\{REPO_ROOT\}" worktree remove/ { exit }
' "${E2E_SCRIPT}" | sed '$d' > "${SF_BLOCK}"
[[ -s "${SF_BLOCK}" ]] || fail "could not extract the GITOPS_RUN_SHAREDFS_E2E block from ${E2E_SCRIPT}"
wc -l "${SF_BLOCK}"

GITOPS_RUN_SHAREDFS_E2E=1
# shellcheck source=/dev/null
source "${SF_BLOCK}"
