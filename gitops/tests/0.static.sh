#!/usr/bin/env bash
# Static checks for the gitops/ delivery layer (issue #25): no AWS
# credentials needed, no cluster needed.
#
#   1. required files and directories exist, scoped to this PR's first-PR
#      content (decision 9: no accelerators/, no teams/*);
#   2. shellcheck and `bash -n` on every *.sh under gitops/;
#   3. yamllint on every literal (non-templated) tracked YAML file;
#   4. the structural contract of every addon.yaml / cells parameter file,
#      the three ApplicationSets and the root Application, against decisions
#      1, 2, 3, 4, 6 and 8 of the issue (check_gitops_contract.py); every
#      gitops/addons/ entry is tier core and every gitops/addon-catalog/
#      entry platform-optional or workload, with the directory naming
#      rules of issue #41 Decision 2 (check_addon_tiers.py); every
#      cells/*/addons/*.yaml marker against its catalog entry, issue #41
#      Decision 3's checks (0)-(4) (check_addon_catalog_sync.py; its
#      overridableKeys sub-check runs `helm dependency build` on a
#      temporary copy of each wrapper chart, so it needs network access to
#      that chart's upstream repository);
#   4a. issue #96: every gitops/cells/*/capacity-pool/*.yaml's own
#      pool.startupTaints entry, and every one of the four device-plugin
#      add-ons' own tolerations, names the same key and effect
#      gitops/addons/vigil-controller/addon.yaml is configured to watch --
#      this check catches the drift (a typo, a second unwatched key, a
#      device-plugin add-on that stopped tolerating the key) before it
#      wedges a real node with no automatic recovery
#      (check_startup_taint_keys.py; --selftest first, same reason as
#      check_addon_tiers.py below);
#   5. `helm lint` and `helm template` of charts/capacity-pool and
#      charts/smoke, each against one real cells/*/{capacity-pool,smoke}/*.yaml
#      parameter file's own `values:`; charts/accel-device-classes (#28)
#      against its own chart defaults, since nothing in it varies per cell;
#      of charts/optional-pool against addons/optional-pool/addon.yaml's
#      own `values:`; and of charts/dcgm-exporter (after `helm dependency
#      build`) against the cells/*/addons/*.yaml marker that points at it;
#   5b. issue #27's values shapes, from tests/fixtures/<chart>/*.yaml:
#      `helm lint` and `helm template` of each fixture; the fixtures
#      that must be refused (a reserved pool with no reservation tags, an
#      unknown pool.capacityType, a capacity-type entry inside
#      pool.requirements, an invalid instanceMatchCriteria, an invalid
#      taint effect, a duplicate taint key+effect, an empty tag value, a
#      team taint with no value, and issue #96's invalid
#      pool.startupTaints effect and duplicate pool.startupTaints
#      key+effect) fail `helm template`; and the rendered objects' own
#      fields checked by check_chart_renders.py, including the unchanged
#      `on-demand` default pool and default smoke queue, whose fields must be
#      identical to this chart's pre-#27 shape at the field level (not a
#      byte-level comparison: a checked-in golden file breaks on an
#      unrelated base-branch rebase or a different Helm version, neither
#      of which is a field regression, with no way to tell the two apart
#      from a byte diff alone; the field-level check below asserts what
#      the acceptance criterion actually cares about instead);
#   6. kubeconform of the rendered chart output (including every 5b
#      fixture), the three ApplicationSets and the root Application,
#      against pinned upstream + CRD-catalog schemas;
#   7. every pinned add-on's own exact chart version (never a generic,
#      multi-version schema catalog) is `helm template`-d fresh and its
#      real CustomResourceDefinitions extracted, to check that the
#      rendered charts/{capacity-pool,smoke,optional-pool,dcgm-exporter}
#      output only uses an apiVersion that pinned chart version actually
#      serves
#      (check_pinned_crds.py; needs network access to each add-on's own
#      OCI registry, the same one Argo CD itself pulls from).
#   8a. issue #96: the pinned chart version each of the four device-plugin
#      add-ons and vigil-controller name is `helm template`-d fresh, with
#      and without that add-on's own declared values, and the rendered
#      output checked directly (check_startup_taint_renders.py; same
#      network requirement as 7 above).
#   8b. issue #110: the three gitops/appsets/*.ApplicationSet.yaml files
#      are checked to actually carry the releaseName template this issue's
#      fix depends on, then every add-on is `helm template`-d fresh with
#      the exact release name that gives Helm for it and the longest cell
#      name infra/foundation/variables.tf allows, and every rendered
#      Service/Namespace name (the two kinds Kubernetes itself caps at 63
#      characters) checked against that limit (check_object_name_length.py;
#      same network requirement as 7 above).
#   4c. issue #34: the jobset-crd/jobset add-on pair's own shape
#      (check_jobset_addon.py; --network for the upstream-CRD drift check,
#      the wrapper render and the pinned Kueue integrations list), and
#      team-rbac-guard.yaml's CEL rules plus team-onboard.sh step 3's Role,
#      evaluated offline (check_team_rbac_guard.py);
#   9. issue #50's pool.networkInterfaces generator, from committed
#      fixtures only (check_nic_layout.py): re-run against every
#      charts/capacity-pool/tools/fixtures/*.describe.json and byte-compared
#      with the committed *.networkInterfaces.yaml; each committed layout
#      checked against the issue's own algorithm and per-instance-type table;
#      its refusals on synthetic inputs; and exceptions.json's p6-b300 entry.
#
# Every check prints PASS or FAIL. Exits non-zero if any failed.
#
# Required: none (uses whatever NAME-independent fixtures are checked in).
# Optional environment:
#   HELM (helm), UV (uv), PYTHON_YAML_VERSION (6.0.2), YAMLLINT_VERSION (1.38.0),
#   CEL_PYTHON_VERSION (0.5.0),
#   KUBECONFORM_VERSION (0.8.0), K8S_SCHEMA_COMMIT, CRD_CATALOG_COMMIT
#   (both default to the commits pinned below; override only to re-pin).
set -euo pipefail
# mapfile/readarray needs bash >=4 (gitops/tests/README.md's own
# Prerequisites) -- never run this on macOS's shipped bash 3.2.
[[ "${BASH_VERSINFO[0]}" -ge 4 ]] || { echo "FAIL this script needs bash >= 4 (mapfile/readarray); got ${BASH_VERSION}" >&2; exit 1; }

HELM="${HELM:-helm}"
UV="${UV:-uv}"
PYTHON_YAML_VERSION="${PYTHON_YAML_VERSION:-6.0.2}"
YAMLLINT_VERSION="${YAMLLINT_VERSION:-1.38.0}"
CEL_PYTHON_VERSION="${CEL_PYTHON_VERSION:-0.5.0}"
KUBECONFORM_VERSION="${KUBECONFORM_VERSION:-0.8.0}"
# yannh/kubernetes-json-schema@master, resolved 2026-11-19: the directory
# layout for Kubernetes 1.37.0's standard schemas.
K8S_SCHEMA_COMMIT="${K8S_SCHEMA_COMMIT:-11639286f15b208b6c7f1f93bc2c1a70f42cfbcb}"
# datreeio/CRDs-catalog@main, resolved 2026-11-19: Argo CD (Application,
# ApplicationSet, AppProject), Karpenter (NodePool, EC2NodeClass) and Kueue
# (ClusterQueue, ResourceFlavor, LocalQueue) schemas this PR's charts and
# manifests need and no other source bundles.
CRD_CATALOG_COMMIT="${CRD_CATALOG_COMMIT:-784ec895547a36e548e6810b41f27baade3a0890}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GITOPS_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${GITOPS_ROOT}/.." && pwd)"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR}"' EXIT

failures=0
# Populated by the capacity-pool render loop below (issue #162) with
# every device-plugin cell's own rendered nvidia.com/device-plugin.config
# label value; declared here (not only inside that loop's own `if`) so
# `set -u` does not fail when no cells/*/capacity-pool/*.yaml exists at
# all and the loop below never runs.
cp_device_plugin_labels=()
# Accumulates every failure and keeps going -- right for independent,
# stateless static checks, where one bad chart should not hide a problem
# in an unrelated one (#63, filed as #61 item 4; see 1.e2e.sh's own
# fail() for the opposite, stop-immediately contract this repository's
# stateful e2e scripts use under a different name, and why it is a
# different name here on purpose).
run_check() {
  local label="$1"
  shift
  echo "--- ${label}: $*"
  if "$@"; then
    echo "PASS ${label}"
  else
    echo "FAIL ${label}"
    failures=$((failures + 1))
  fi
}
require_bin() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "FAIL $1 not found (set $2 to its path)"
    exit 1
  }
}

require_bin "${HELM}" HELM
require_bin "${UV}" UV
require_bin curl CURL
require_bin sha256sum SHA256SUM
require_bin shellcheck SHELLCHECK

# ---------------------------------------------------- 1. required files

required_files=(
  "bootstrap/bootstrap.sh"
  "bootstrap/root-application.yaml"
  "appsets/platform.ApplicationSet.yaml"
  "appsets/cells.ApplicationSet.yaml"
  "addons/karpenter-crd/addon.yaml"
  "addons/karpenter/addon.yaml"
  "addons/kueue/addon.yaml"
  "addons/accel-nvidia-device-plugin/addon.yaml"
  "addons/accel-nvidia-dra/addon.yaml"
  "addons/accel-neuron-device-plugin/addon.yaml"
  "addons/accel-neuron-dra/addon.yaml"
  "addons/accel-device-classes/addon.yaml"
  "addons/accel-efa-device-plugin-nvidia/addon.yaml"
  "addons/accel-efa-device-plugin-neuron/addon.yaml"
  # Issue #162: closes the GPU-visibility leak at node boot, via
  # charts/capacity-pool's own EC2NodeClass.spec.userData (see that chart's own README) --
  # not a separate add-on or chart.
  "charts/capacity-pool/files/nvidia-toolkit-config.sh"
  "charts/capacity-pool/Chart.yaml"
  "charts/accel-device-classes/Chart.yaml"
  "charts/smoke/Chart.yaml"
  "appsets/addons-optional.ApplicationSet.yaml"
  "addons/optional-pool/addon.yaml"
  "charts/optional-pool/Chart.yaml"
  # Issue #34: the JobSet CRD (core, crds wave) and controller
  # (platform-optional catalog entry), see check_jobset_addon.py below.
  "addons/jobset-crd/addon.yaml"
  "charts/jobset-crd/Chart.yaml"
  "addon-catalog/jobset/addon.yaml"
  "charts/jobset/Chart.yaml"
)
missing=()
for f in "${required_files[@]}"; do
  [[ -f "${GITOPS_ROOT}/${f}" ]] || missing+=("${f}")
done
if [[ "${#missing[@]}" -eq 0 ]]; then
  echo "PASS required files present"
else
  echo "FAIL required files missing: ${missing[*]}"
  failures=$((failures + 1))
fi

# At least one platform-optional catalog entry (issue #41 Decision 2(b))
# must exist for this PR's own mechanism to have anything to check below
# -- named nowhere here, so a future catalog entry for a non-NVIDIA
# component (a Neuron metrics agent, for example) needs no copied block
# (AGENTS.md section 0/5: no GPU-only assumption in a shared mechanism).
mapfile -t catalog_entries < <(find "${GITOPS_ROOT}/addon-catalog" -mindepth 2 -maxdepth 2 -name 'addon.yaml' 2>/dev/null | sort)
if [[ "${#catalog_entries[@]}" -ge 1 ]]; then
  echo "PASS at least one gitops/addon-catalog/*/addon.yaml exists (${#catalog_entries[@]} found)"
else
  echo "FAIL no gitops/addon-catalog/*/addon.yaml found"
  failures=$((failures + 1))
fi

mapfile -t cell_capacity_pool_files < <(find "${GITOPS_ROOT}/cells" -path '*/capacity-pool/*.yaml' 2>/dev/null | sort)
mapfile -t cell_smoke_files < <(find "${GITOPS_ROOT}/cells" -path '*/smoke/*.yaml' 2>/dev/null | sort)
# #18: cells/*/sharedfs/*.yaml, the new glob cells.ApplicationSet.yaml's own
# sharedfs wave reads.
mapfile -t cell_sharedfs_files < <(find "${GITOPS_ROOT}/cells" -path '*/sharedfs/*.yaml' 2>/dev/null | sort)
if [[ "${#cell_capacity_pool_files[@]}" -ge 1 ]]; then
  echo "PASS at least one cells/*/capacity-pool/*.yaml exists"
else
  echo "FAIL no cells/*/capacity-pool/*.yaml found"
  failures=$((failures + 1))
fi
if [[ "${#cell_smoke_files[@]}" -ge 1 ]]; then
  echo "PASS at least one cells/*/smoke/*.yaml exists"
else
  echo "FAIL no cells/*/smoke/*.yaml found"
  failures=$((failures + 1))
fi
# Not a FAIL like capacity-pool/smoke above: every cell has those two, but
# sharedfs (#18) is optional per cell - only a cell whose
# infra/foundation was applied with var.shared_fsx_lustre set has one.
# This PR's own fixture (cells/dp-18-sharedfs-r1/sharedfs/) is why at
# least one exists today, not a platform-wide requirement; a later PR
# removing that fixture (or any cell's own sharedfs/*.yaml) with no
# replacement must not fail every unrelated PR's static check.
if [[ "${#cell_sharedfs_files[@]}" -ge 1 ]]; then
  echo "INFO ${#cell_sharedfs_files[@]} cells/*/sharedfs/*.yaml file(s) found"
else
  echo "INFO no cells/*/sharedfs/*.yaml found (sharedfs is optional per cell - not a failure)"
fi

# ------------------------------------------------- 2. shellcheck, bash -n

mapfile -t shell_scripts < <(find "${GITOPS_ROOT}" -name '*.sh' | sort)
if [[ "${#shell_scripts[@]}" -eq 0 ]]; then
  echo "FAIL no shell scripts found under gitops/ (expected at least bootstrap/bootstrap.sh)"
  failures=$((failures + 1))
else
  for s in "${shell_scripts[@]}"; do
    run_check "bash -n $(basename "${s}")" bash -n "${s}"
  done
  run_check "shellcheck every *.sh under gitops/" shellcheck -x "${shell_scripts[@]}"
fi

# ---------------------------------------------------------- 3. yamllint

mapfile -t literal_yaml_files < <(
  {
    find "${GITOPS_ROOT}/addons" -name 'addon.yaml'
    find "${GITOPS_ROOT}/addon-catalog" -mindepth 2 -maxdepth 2 -name 'addon.yaml'
    find "${GITOPS_ROOT}/cells" -path '*/capacity-pool/*.yaml' -o -path '*/smoke/*.yaml' -o -path '*/teams/*.yaml' -o -path '*/addons/*.yaml'
    find "${GITOPS_ROOT}/appsets" -name '*.yaml'
    find "${GITOPS_ROOT}/bootstrap" -name '*.yaml'
    find "${GITOPS_ROOT}/charts" -maxdepth 2 -name 'Chart.yaml' -o -maxdepth 2 -name 'values.yaml'
    find "${SCRIPT_DIR}/fixtures" -name '*.yaml'
  } 2>/dev/null | sort -u
)
if [[ "${#literal_yaml_files[@]}" -eq 0 ]]; then
  echo "FAIL no literal YAML files found to lint"
  failures=$((failures + 1))
else
  # yamllint>=1.38.0 requires Python>=3.10 (its own packaging metadata);
  # the runner image's own system Python (AL2023's dnf-provided 3.9) does
  # not satisfy that, so `uv run` must ask for a newer interpreter
  # explicitly - uv then downloads and caches a standalone build itself,
  # the same way it resolves any other `--with` dependency, rather than
  # failing resolution against whichever Python happened to be on PATH.
  run_check "yamllint ${#literal_yaml_files[@]} file(s)" \
    "${UV}" run --no-project -q --python 3.12 --with "yamllint==${YAMLLINT_VERSION}" \
    yamllint -c "${SCRIPT_DIR}/.yamllint.yaml" --strict "${literal_yaml_files[@]}"
fi

# ---------------------------------------------- 4. gitops contract checks

run_check "gitops contract (check_gitops_contract.py)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_gitops_contract.py" "${REPO_ROOT}"

# -------------------------------------------- 4a. startup-taint key cross-check (#96)
#
# capacity-pool's own pool.startupTaints, and each of the four
# device-plugin add-ons' own tolerations, are generic values on purpose
# (none of them knows vigil-controller exists); this is the one place
# that keeps every cell's startupTaints entry and every device-plugin
# add-on's tolerations pointed at the key/effect vigil-controller
# actually watches, so a typo or a drifted key fails here instead of
# wedging a real node with no automatic recovery. --selftest first, same
# reason as check_addon_tiers.py above: this check had never actually
# failed before the selftest existed (no tracked file gave it anything to
# reject).
run_check "startup-taint keys self-test (check_startup_taint_keys.py --selftest, #96)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_startup_taint_keys.py" --selftest

run_check "startup-taint keys match vigil-controller (check_startup_taint_keys.py, #96)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_startup_taint_keys.py" "${REPO_ROOT}"

# -------------------------------------- 4b. issue #27's contract checks
#
# The tracked tree ships no reserved pool and no cell with two queues, so
# the reserved/duplicate-addon checks added for issue #27 never run against
# real content above (confirmed: a dead check still prints PASS on an empty
# input). Each case below copies the real repo into a throwaway directory,
# adds exactly one cell parameter file exercising one rule, and runs
# check_gitops_contract.py against the copy -- never against the tracked
# tree, so nothing here is committed.

contract_copy_with() {
  # contract_copy_with DEST REL_PATH CONTENT: copies REPO_ROOT into DEST,
  # writes CONTENT to DEST/REL_PATH (parent directories created).
  local dest="$1" rel="$2" content="$3"
  rm -rf "${dest}"
  mkdir -p "${dest}"
  cp -r "${REPO_ROOT}/gitops" "${dest}/gitops"
  mkdir -p "$(dirname "${dest}/${rel}")"
  printf '%s' "${content}" >"${dest}/${rel}"
}
run_contract_check_on() {
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
    python3 "${SCRIPT_DIR}/check_gitops_contract.py" "$1"
}

RESERVED_OK_DIR="${WORK_DIR}/contract-reserved-ok"
contract_copy_with "${RESERVED_OK_DIR}" "gitops/cells/contract-check/capacity-pool/cpu-rsv.yaml" \
'addon: capacity-pool-cpu-rsv
wave: capacity
dir: gitops/charts/capacity-pool
namespace: kube-system
values:
  pool:
    name: cpu-rsv
    capacityType: reserved
  reservation:
    tags:
      distai-platform-contract-check: "1"
'
if run_contract_check_on "${RESERVED_OK_DIR}" >"${WORK_DIR}/contract-reserved-ok.log" 2>&1; then
  if grep -q "values.pool.capacityType is one of" "${WORK_DIR}/contract-reserved-ok.log" \
    && grep -q "sets a non-empty values.reservation.tags" "${WORK_DIR}/contract-reserved-ok.log" \
    && grep -q "instanceMatchCriteria is 'targeted'" "${WORK_DIR}/contract-reserved-ok.log"; then
    echo "PASS check_gitops_contract.py's reserved-pool checks ran and passed against a valid -rsv cell file"
  else
    echo "FAIL check_gitops_contract.py passed but did not print the issue #27 reserved-pool checks (still dead code)"
    failures=$((failures + 1))
  fi
else
  echo "FAIL check_gitops_contract.py rejected a valid reserved pool: $(cat "${WORK_DIR}/contract-reserved-ok.log")"
  failures=$((failures + 1))
fi

contract_bad_cases=(
  "empty-tags|values:\n  pool:\n    name: cpu-rsv\n    capacityType: reserved\n  reservation:\n    tags: {}\n|sets a non-empty values.reservation.tags"
  "open-match|values:\n  pool:\n    name: cpu-rsv\n    capacityType: reserved\n  reservation:\n    tags: {k: v}\n    instanceMatchCriteria: open\n|instanceMatchCriteria is .targeted."
  "bad-enum|values:\n  pool:\n    name: cpu-rsv\n    capacityType: spot\n|values.pool.capacityType is one of"
)
for case in "${contract_bad_cases[@]}"; do
  IFS='|' read -r case_name case_values case_pattern <<<"${case}"
  dest="${WORK_DIR}/contract-${case_name}"
  contract_copy_with "${dest}" "gitops/cells/contract-check/capacity-pool/cpu-rsv.yaml" \
    "$(printf 'addon: capacity-pool-cpu-rsv\nwave: capacity\ndir: gitops/charts/capacity-pool\nnamespace: kube-system\n%b' "${case_values}")"
  if run_contract_check_on "${dest}" >"${WORK_DIR}/contract-${case_name}.log" 2>&1; then
    echo "FAIL check_gitops_contract.py passed a cell file that must fail (${case_name})"
    failures=$((failures + 1))
  elif grep -qE "^FAIL gitops/cells/contract-check/capacity-pool/cpu-rsv\.yaml.*${case_pattern}" "${WORK_DIR}/contract-${case_name}.log"; then
    echo "PASS check_gitops_contract.py rejected the ${case_name} cell file on the expected check"
  else
    echo "FAIL check_gitops_contract.py rejected the ${case_name} cell file, but not on the expected check (pattern: ${case_pattern}): $(cat "${WORK_DIR}/contract-${case_name}.log")"
    failures=$((failures + 1))
  fi
done

DUP_ADDON_DIR="${WORK_DIR}/contract-dup-addon"
contract_copy_with "${DUP_ADDON_DIR}" "gitops/cells/example-cell/smoke/second.yaml" \
'addon: smoke
wave: capacity
dir: gitops/charts/smoke
namespace: distai-smoke
values:
  clusterQueue:
    resourceFlavor: cpu
'
if run_contract_check_on "${DUP_ADDON_DIR}" >"${WORK_DIR}/contract-dup-addon.log" 2>&1; then
  echo "FAIL check_gitops_contract.py passed two parameter files with the same addon value in one cell"
  failures=$((failures + 1))
elif grep -q "unique addon values" "${WORK_DIR}/contract-dup-addon.log"; then
  echo "PASS check_gitops_contract.py rejected two parameter files with the same addon value in one cell"
else
  echo "FAIL check_gitops_contract.py rejected the duplicate-addon cell, but not on the expected check: $(cat "${WORK_DIR}/contract-dup-addon.log")"
  failures=$((failures + 1))
fi
# A checker that has only ever been run against a
# passing repository is not evidence it would fail on a broken one.
# --selftest builds its own mutated, throwaway fixtures (never this
# checkout) and asserts each mutation fails only the rule it broke, run
# before the real check below so a broken checker fails loudly here
# rather than silently passing everything downstream.
run_check "add-on tiers and naming self-test (check_addon_tiers.py --selftest)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_addon_tiers.py" --selftest

run_check "add-on tiers and naming (check_addon_tiers.py)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_addon_tiers.py" "${REPO_ROOT}"

run_check "add-on catalog vs. cell markers self-test (check_addon_catalog_sync.py --selftest)" \
  env HELM="${HELM}" "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_addon_catalog_sync.py" --selftest

# HELM is passed explicitly: the overridableKeys sub-check calls helm
# itself (on a temporary copy of each wrapper chart, never this checkout).
run_check "add-on catalog vs. cell markers (check_addon_catalog_sync.py)" \
  env HELM="${HELM}" "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_addon_catalog_sync.py" "${REPO_ROOT}"

# Issue #34: the jobset-crd/jobset pair's own shape (CRD-only core
# chart in the crds wave, one vendored CRD document checked against its
# cited digest and against the pinned upstream chart's own copy, the
# version pair, the catalog entry's skipCrds/dependsOn, the wrapper's
# rendered controller/webhook/NetworkPolicy, and the pinned Kueue chart
# still integrating JobSet). --selftest first, offline, as above.
run_check "JobSet add-on self-test (check_jobset_addon.py --selftest)" \
  env HELM="${HELM}" "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_jobset_addon.py" --selftest

run_check "JobSet add-on (check_jobset_addon.py --network)" \
  env HELM="${HELM}" "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_jobset_addon.py" "${REPO_ROOT}" --network

# Issue #34 (on top of RFC #22 Decision 10 H11): team-rbac-guard.yaml's own
# CEL rules evaluated offline against the jobsets widening and the
# close-but-wrong shapes around it (jobsets/status, verb "*",
# deletecollection, Kueue's own group), plus team-onboard.sh step 3's own
# Role. cel-python needs Python >= 3.10, hence --python 3.12 (same reason
# as yamllint above).
run_check "team-rbac-guard CEL unit test self-test (check_team_rbac_guard.py --selftest)" \
  "${UV}" run --no-project -q --python 3.12 --with "pyyaml==${PYTHON_YAML_VERSION}" --with "cel-python==${CEL_PYTHON_VERSION}" \
  python3 "${SCRIPT_DIR}/check_team_rbac_guard.py" --selftest

run_check "team-rbac-guard CEL unit test (check_team_rbac_guard.py)" \
  "${UV}" run --no-project -q --python 3.12 --with "pyyaml==${PYTHON_YAML_VERSION}" --with "cel-python==${CEL_PYTHON_VERSION}" \
  python3 "${SCRIPT_DIR}/check_team_rbac_guard.py" "${REPO_ROOT}"

# ----------------------------------------------- 5. helm lint and template

RENDERED_DIR="${WORK_DIR}/rendered"
mkdir -p "${RENDERED_DIR}"

# A real cells/*/capacity-pool/*.yaml and cells/*/smoke/*.yaml parameter
# file's own `values:` block is the only place this PR's actual, checked-in
# input to each chart lives (decision 2: "static values: for anything not
# cell-specific"); extracting it keeps this test from inventing a second,
# untracked set of example values that could drift from what a real cell
# renders. A parameter file's `valuesFrom:` entries (decision 2) are
# resolved only by cells.ApplicationSet.yaml's templatePatch, from the
# Cluster generator's own params or the registration Secret's annotations
# - neither exists outside a real cluster, so this check cannot supply the
# real value. It fills each entry's own `helmKey` path with an inert
# placeholder instead of leaving it unset, so `helm template` still
# exercises the chart's structure (its `required()` guards, selectors and
# so on) rather than this check silently skipping every chart that happens
# to need a cell-specific input.
extract_values() {
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" python3 - "$1" "$2" <<'PY'
import sys
import yaml
path, out = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as f:
    doc = yaml.safe_load(f)
doc = doc or {}
values = doc.get("values", {}) or {}

def set_path(d, dotted_key, value):
    parts = dotted_key.split(".")
    cur = d
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value

for entry in doc.get("valuesFrom", []) or []:
    set_path(values, entry["helmKey"], "static-check-placeholder")

with open(out, "w", encoding="utf-8") as f:
    yaml.safe_dump(values, f)
PY
}

# #28: loop over every cells/*/capacity-pool/*.yaml and cells/*/smoke/*.yaml
# parameter file, not only the first in sorted order -- issue #28 added a
# second and third pair (dp-a19-gpu-r3, dp-a19-trn-r3) whose own values
# (accelerator.methodLabel, a widened pool.requirements) are exactly the
# content a single-file check would never render or kubeconform. Each file's own
# cell/pool name keeps its rendered output from colliding with another's
# in RENDERED_DIR.
if [[ "${#cell_capacity_pool_files[@]}" -ge 1 ]]; then
  run_check "helm lint charts/capacity-pool" "${HELM}" lint "${GITOPS_ROOT}/charts/capacity-pool"
  for cp_file in "${cell_capacity_pool_files[@]}"; do
    cp_label="$(basename "$(dirname "$(dirname "${cp_file}")")")-$(basename "${cp_file}" .yaml)"
    CP_VALUES="${WORK_DIR}/capacity-pool-values-${cp_label}.yaml"
    extract_values "${cp_file}" "${CP_VALUES}"
    run_check "helm template charts/capacity-pool (values from ${cp_label}/$(basename "${cp_file}"))" \
      bash -c "'${HELM}' template capacity-pool-e2e '${GITOPS_ROOT}/charts/capacity-pool' -f '${CP_VALUES}' > '${RENDERED_DIR}/capacity-pool-${cp_label}.yaml'"
  done
  # A cell's own accelerator.methodLabel.key == "distai.dev/nvidia-gpu-method"
  # and .value == "device-plugin" together are the ONLY trigger (secure by
  # default, templates/_helpers.tpl's own "capacity-pool.nvidia162") -- a
  # Neuron-method cell carries the same value under a different key and
  # must not trigger it; there is no separate opt-in field a
  # real NVIDIA cell can lose while still being a device-plugin pool, so this
  # check cannot pass vacuously just because both real cells stopped
  # setting some flag: it demands the "-fixed"/"-nvfixed" resolution for
  # EVERY device-plugin cell unless that cell explicitly spells
  # nvidiaVisibility: legacy, checked per cell, not only "at least one
  # cell still opts in". One rule covers every device-plugin cell, the
  # same one templates/ec2nodeclass.yaml and check_chart_renders.py's own
  # want_fixed_nc_rendered apply, computed below by cp_want_two_nc():
  # on a supported amiFamily, both EC2NodeClass documents (the
  # "-nvfixed" one included, with its own set_bool lines) render
  # regardless of the pool's own resolved visibility; on an amiFamily the
  # toolkit script is not verified for, a legacy pool renders only the
  # plain object with no userData at all, and a fixed pool fails the
  # render outright -- never reaching this per-cell loop at all, since a
  # failed `helm template` leaves no ${cp_rendered} file for that cell
  # (no real committed cell is in this combination; the dedicated
  # must-fail fixture nvidia162-custom-ami-rejected.yaml pins it
  # separately, in section 5b below, not here). When two documents are wanted,
  # the NodePool's nodeClassRef must end in "-nvfixed" unless that cell
  # explicitly opted out. A non-device-plugin cell is unaffected, exactly
  # as before issue #162 existed: one EC2NodeClass, no userData.
  #
  # cp_want_two_nc is exercised directly below, against all eight
  # combinations of its three boolean-ish inputs, compared with a
  # hand-written table of what templates/ec2nodeclass.yaml's own
  # condition should produce for each -- not against the template
  # itself, before the real per-cell loop ever calls it: no committed
  # cell today is both legacy and on an unsupported amiFamily, so that
  # combination would otherwise go untested by this loop.
  cp_want_two_nc() {
    local dp="$1" ami_supported="$2" vis="$3"
    if [[ "${dp}" -eq 1 ]] && { [[ "${ami_supported}" -eq 1 ]] || [[ "${vis}" == "fixed" ]]; }; then
      echo 1
    else
      echo 0
    fi
  }
  cp_want_two_nc_failures=0
  while read -r cp_case_dp cp_case_ami cp_case_vis cp_case_want; do
    cp_case_got="$(cp_want_two_nc "${cp_case_dp}" "${cp_case_ami}" "${cp_case_vis}")"
    if [[ "${cp_case_got}" == "${cp_case_want}" ]]; then
      echo "PASS cp_want_two_nc(is_device_plugin=${cp_case_dp}, ami_family_supported=${cp_case_ami}, resolved_visibility=${cp_case_vis}) == ${cp_case_want}"
    else
      echo "FAIL cp_want_two_nc(is_device_plugin=${cp_case_dp}, ami_family_supported=${cp_case_ami}, resolved_visibility=${cp_case_vis}): want ${cp_case_want}, got ${cp_case_got}"
      cp_want_two_nc_failures=$((cp_want_two_nc_failures + 1))
    fi
  done <<'CP_WANT_TWO_NC_CASES'
1 1 fixed 1
1 1 legacy 1
1 0 fixed 1
1 0 legacy 0
0 1 fixed 0
0 1 legacy 0
0 0 fixed 0
0 0 legacy 0
CP_WANT_TWO_NC_CASES
  if [[ "${cp_want_two_nc_failures}" -eq 0 ]]; then
    echo "PASS cp_want_two_nc() matches the hand-written table above, on all 8 combinations of its 3 inputs"
  else
    echo "FAIL cp_want_two_nc() diverges from the hand-written table above on ${cp_want_two_nc_failures} input combination(s)"
    failures=$((failures + cp_want_two_nc_failures))
  fi
  #
  # cp_device_plugin_labels collects every device-plugin cell's own
  # rendered nvidia.com/device-plugin.config label value, so it can be
  # checked below (Half 2) against the actual keys in
  # accel-nvidia-device-plugin's own config.map -- a cell
  # whose label resolves to a name config.map no longer has must fail
  # there, not only pass this per-cell structural check.
  cp_userdata_mismatch=0
  cp_device_plugin_labels=()
  for cp_file in "${cell_capacity_pool_files[@]}"; do
    cp_label="$(basename "$(dirname "$(dirname "${cp_file}")")")-$(basename "${cp_file}" .yaml)"
    cp_rendered="${RENDERED_DIR}/capacity-pool-${cp_label}.yaml"
    # Both the key and the value, never the value alone: a Neuron-method
    # pool's own methodLabel also carries value: device-plugin (#19
    # Decision 2's own shared opt-in value), so matching value alone
    # would wrongly scope a Neuron cell like dp-a19-trn-r3 into this
    # NVIDIA-only check.
    if grep -qE '^\s*key:\s*distai\.dev/nvidia-gpu-method\s*$' "${cp_file}" \
        && grep -qE '^\s*value:\s*device-plugin\s*$' "${cp_file}"; then
      cp_is_device_plugin=1
    else
      cp_is_device_plugin=0
    fi
    if [[ "${cp_is_device_plugin}" -eq 1 ]]; then
      # Mirrors check_chart_renders.py's own ami_family_supported: the
      # chart's values.yaml defaults amiFamily to AL2023, so a cell that
      # omits the field entirely still renders against that default, not
      # against an empty string that would never match.
      cp_ami_family="$(grep -E '^\s*amiFamily:' "${cp_file}" | head -1 | sed -E 's/^[[:space:]]*amiFamily:[[:space:]]*//; s/[[:space:]]*$//; s/^"//; s/"$//' || true)"
      if [[ -z "${cp_ami_family}" || "${cp_ami_family}" == "AL2023" ]]; then
        cp_ami_supported=1
      else
        cp_ami_supported=0
      fi
      if grep -qE '^\s*nvidiaVisibility:\s*legacy\s*$' "${cp_file}"; then
        cp_resolved_visibility="legacy"
        cp_want_suffix=""
      else
        cp_resolved_visibility="fixed"
        cp_want_suffix="-nvfixed"
      fi
      if [[ "$(cp_want_two_nc "${cp_is_device_plugin}" "${cp_ami_supported}" "${cp_resolved_visibility}")" -eq 1 ]]; then
        cp_want_nc_count=2
      else
        cp_want_nc_count=1
      fi
      if [[ -f "${cp_rendered}" ]]; then
        cp_nc_count="$(grep -c '^kind: EC2NodeClass' "${cp_rendered}" || true)"
      else
        cp_nc_count=0
      fi
      if [[ "${cp_nc_count}" -ne "${cp_want_nc_count}" ]]; then
        echo "FAIL ${cp_label} is a device-plugin pool but its render has ${cp_nc_count} EC2NodeClass document(s), want ${cp_want_nc_count} (is_device_plugin=1, ami_family_supported=${cp_ami_supported}, resolved_visibility=${cp_resolved_visibility})"
        cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
      fi
      if [[ "${cp_want_nc_count}" -eq 2 ]]; then
        if [[ -f "${cp_rendered}" ]] && grep -q 'set_bool accept-nvidia-visible-devices-envvar-when-unprivileged false' "${cp_rendered}" \
            && grep -q 'set_bool accept-nvidia-visible-devices-as-volume-mounts true' "${cp_rendered}"; then
          :
        else
          echo "FAIL ${cp_label} is a device-plugin pool but its render is missing issue #162's config.toml edits"
          cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
        fi
      else
        if [[ -f "${cp_rendered}" ]] && grep -q '^\s*userData:' "${cp_rendered}"; then
          echo "FAIL ${cp_label} is a legacy pool on an amiFamily the toolkit script is not verified for, but its render still has a spec.userData"
          cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
        fi
      fi
      cp_nodeclassref_name="$( [[ -f "${cp_rendered}" ]] && awk '
        /nodeClassRef:/ { f=1; next }
        f && /^[[:space:]]*#/ { next }
        f && /^[[:space:]]*name:/ { sub(/^[[:space:]]*name:[[:space:]]*/, ""); print; exit }
        f && /^[[:space:]]*requirements:/ { exit }
      ' "${cp_rendered}" || true)"
      if [[ -n "${cp_want_suffix}" ]]; then
        if [[ "${cp_nodeclassref_name}" == *"-nvfixed"* ]]; then
          :
        else
          echo "FAIL ${cp_label} is a device-plugin pool not opted out, but its NodePool's nodeClassRef (${cp_nodeclassref_name}) does not reference the -nvfixed EC2NodeClass"
          cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
        fi
      else
        if [[ "${cp_nodeclassref_name}" == *"-nvfixed"* ]]; then
          echo "FAIL ${cp_label} sets nvidiaVisibility: legacy, but its NodePool's nodeClassRef (${cp_nodeclassref_name}) still references the -nvfixed EC2NodeClass"
          cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
        fi
      fi
      # Collect this cell's own rendered nvidia.com/device-plugin.config
      # label value: checked below, after the device-plugin addon's own
      # config.map is parsed, to confirm every real cell's resolved
      # label actually names a key that exists there -- not only that
      # this cell's own render is internally consistent.
      # templates/nodepool.yaml renders this key itself quoted
      # ("nvidia.com/device-plugin.config": "whole-fixed"), so the match
      # and strip below both account for the quote landing between the
      # key and the colon, not only around the value.
      cp_dp_label_value="$( [[ -f "${cp_rendered}" ]] && awk '
        /"nvidia\.com\/device-plugin\.config"[[:space:]]*:/ {
          sub(/^.*"nvidia\.com\/device-plugin\.config"[[:space:]]*:[[:space:]]*/, "")
          gsub(/"/, "")
          print
          exit
        }
      ' "${cp_rendered}" || true)"
      if [[ -n "${cp_dp_label_value}" ]]; then
        cp_device_plugin_labels+=("${cp_dp_label_value}")
      else
        echo "FAIL ${cp_label} is a device-plugin pool but no nvidia.com/device-plugin.config label value could be read from its render"
        cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
      fi
    else
      if [[ -f "${cp_rendered}" ]]; then
        cp_nc_count="$(grep -c '^kind: EC2NodeClass' "${cp_rendered}" || true)"
      else
        cp_nc_count=0
      fi
      if [[ "${cp_nc_count}" -ne 1 ]]; then
        echo "FAIL ${cp_label} is not a device-plugin pool but its render has ${cp_nc_count} EC2NodeClass document(s), want 1"
        cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
      fi
      if [[ -f "${cp_rendered}" ]] && grep -q '^\s*userData:' "${cp_rendered}"; then
        echo "FAIL ${cp_label} is not a device-plugin pool but its rendered EC2NodeClass still has a spec.userData"
        cp_userdata_mismatch=$((cp_userdata_mismatch + 1))
      fi
    fi
  done
  if [[ "${cp_userdata_mismatch}" -eq 0 ]]; then
    echo "PASS every cells/*/capacity-pool/*.yaml's rendered EC2NodeClass pairing matches its own resolved accelerator.nvidiaVisibility (issue #162, ${#cell_capacity_pool_files[@]} file(s))"
  else
    failures=$((failures + cp_userdata_mismatch))
  fi
fi
if [[ "${#cell_smoke_files[@]}" -ge 1 ]]; then
  run_check "helm lint charts/smoke" "${HELM}" lint "${GITOPS_ROOT}/charts/smoke"
  for smoke_file in "${cell_smoke_files[@]}"; do
    smoke_label="$(basename "$(dirname "$(dirname "${smoke_file}")")")-$(basename "${smoke_file}" .yaml)"
    SMOKE_VALUES="${WORK_DIR}/smoke-values-${smoke_label}.yaml"
    extract_values "${smoke_file}" "${SMOKE_VALUES}"
    run_check "helm template charts/smoke (values from ${smoke_label}/$(basename "${smoke_file}"))" \
      bash -c "'${HELM}' template smoke-e2e '${GITOPS_ROOT}/charts/smoke' -f '${SMOKE_VALUES}' > '${RENDERED_DIR}/smoke-${smoke_label}.yaml'"
  done
fi
if [[ "${#cell_sharedfs_files[@]}" -ge 1 ]]; then
  run_check "helm lint charts/sharedfs-shares" "${HELM}" lint "${GITOPS_ROOT}/charts/sharedfs-shares"
  for sfs_file in "${cell_sharedfs_files[@]}"; do
    sfs_label="$(basename "$(dirname "$(dirname "${sfs_file}")")")-$(basename "${sfs_file}" .yaml)"
    SFS_VALUES="${WORK_DIR}/sharedfs-shares-values-${sfs_label}.yaml"
    extract_values "${sfs_file}" "${SFS_VALUES}"
    # extract_values's own placeholder ("static-check-placeholder") is a
    # plain string, correct for fsx.fileSystemId/dnsName/mountName (all
    # quoted strings in gitops/charts/sharedfs-shares' own templates) but
    # wrong for fsx.storageCapacityGib, which that chart's own
    # templates/pv-pvc.yaml concatenates directly into a Kubernetes
    # resource.Quantity ("{{ .Values.fsx.storageCapacityGib }}Gi") -
    # "static-check-placeholderGi" is not a valid quantity and would fail
    # kubeconform, not this chart's own helm template (Helm does no type
    # checking). Every other extract_values() consumer in this script only
    # ever feeds its placeholder into a plain string field, so this
    # override is local to this one loop, not a change to extract_values()
    # itself.
    sed -i 's/storageCapacityGib: static-check-placeholder/storageCapacityGib: "1200"/' "${SFS_VALUES}"
    run_check "helm template charts/sharedfs-shares (values from ${sfs_label}/$(basename "${sfs_file}"))" \
      bash -c "'${HELM}' template sharedfs-shares-e2e '${GITOPS_ROOT}/charts/sharedfs-shares' -f '${SFS_VALUES}' > '${RENDERED_DIR}/sharedfs-shares-${sfs_label}.yaml'"
  done
fi

# charts/accel-device-classes (#28) has no cell-specific values (one
# cluster-scoped DeviceClass, nothing varies per cell) and no
# cells/*/*.yaml parameter file to extract values from -- helm lint/
# template run against the chart's own defaults only.
if [[ -f "${GITOPS_ROOT}/charts/accel-device-classes/Chart.yaml" ]]; then
  run_check "helm lint charts/accel-device-classes" "${HELM}" lint "${GITOPS_ROOT}/charts/accel-device-classes"
  run_check "helm template charts/accel-device-classes" \
    bash -c "'${HELM}' template accel-device-classes-e2e '${GITOPS_ROOT}/charts/accel-device-classes' > '${RENDERED_DIR}/accel-device-classes.yaml'"
fi

# charts/optional-pool is delivered by platform.ApplicationSet.yaml from
# addons/optional-pool/addon.yaml (issue #41: a core add-on with a local
# dir, not a registry chart), so that file's own values:/valuesFrom: are
# its real, checked-in input -- the same extract_values() technique as the
# cells parameter files above.
OPTIONAL_POOL_ADDON="${GITOPS_ROOT}/addons/optional-pool/addon.yaml"
if [[ -f "${OPTIONAL_POOL_ADDON}" ]]; then
  run_check "helm lint charts/optional-pool" "${HELM}" lint "${GITOPS_ROOT}/charts/optional-pool"
  OPTIONAL_POOL_VALUES="${WORK_DIR}/optional-pool-values.yaml"
  extract_values "${OPTIONAL_POOL_ADDON}" "${OPTIONAL_POOL_VALUES}"
  run_check "helm template charts/optional-pool (values from addons/optional-pool/addon.yaml)" \
    bash -c "'${HELM}' template optional-pool-e2e '${GITOPS_ROOT}/charts/optional-pool' -f '${OPTIONAL_POOL_VALUES}' > '${RENDERED_DIR}/optional-pool.yaml'"
  # Issue #41 Decision 4 Finding 1's option (a) (values.enabled: false,
  # the maintainer-undecided alternative to this chart's own default)
  # renders nothing at all -- exercised here since e2e only ever runs
  # with the default (true); a chart that silently rendered an object
  # anyway when disabled would mean a cell cannot actually pick option
  # (a), the exact switch this PR's own open question relies on.
  DISABLED_VALUES="${WORK_DIR}/optional-pool-disabled-values.yaml"
  cat "${OPTIONAL_POOL_VALUES}" | sed 's/^enabled: .*/enabled: false/' >"${DISABLED_VALUES}"
  grep -q '^enabled: false$' "${DISABLED_VALUES}" || echo 'enabled: false' >>"${DISABLED_VALUES}"
  DISABLED_RENDERED="${WORK_DIR}/optional-pool-disabled.yaml"
  if ! "${HELM}" template optional-pool-disabled-e2e "${GITOPS_ROOT}/charts/optional-pool" -f "${DISABLED_VALUES}" >"${DISABLED_RENDERED}" 2>"${WORK_DIR}/optional-pool-disabled.err"; then
    echo "FAIL helm template charts/optional-pool with enabled: false exited non-zero: $(cat "${WORK_DIR}/optional-pool-disabled.err")"
    failures=$((failures + 1))
  else
    # -s tests size > 0, which a file holding only "helm template"'s own
    # single trailing newline still satisfies (1 byte) -- not what
    # "renders nothing" means here. Command substitution strips trailing
    # newlines, so comparing that against an empty string is the actual
    # "no content at all" check. Only reached when helm itself exited 0:
    # an empty DISABLED_RENDERED from a helm error above must never read
    # as "renders nothing" (the opposite of what happened).
    if [[ -n "$(cat "${DISABLED_RENDERED}")" ]]; then
      echo "FAIL charts/optional-pool with enabled: false renders a non-empty manifest (option (a) would not actually disable it)"
      failures=$((failures + 1))
    else
      echo "PASS charts/optional-pool with enabled: false renders nothing"
    fi
  fi
fi

# issue #162 (see charts/capacity-pool's own README): the fix is two coupled halves, and this
# block must fail if either one is missing from the tree, not merely
# "render successfully when present" -- removing one half by accident
# (or a future edit silently dropping it) must turn this test red.
#
# Half 1: charts/capacity-pool's EC2NodeClass.spec.userData embeds
# files/nvidia-toolkit-config.sh (with every full-line comment stripped
# at render time, not a second, hand re-typed copy of the edit logic),
# rendered for the "-nvfixed" EC2NodeClass of a device-plugin pool on a
# supported amiFamily (AL2023 today), regardless of that pool's own
# resolved accelerator.nvidiaVisibility -- on an unsupported amiFamily,
# a "legacy" pool never gets a "-nvfixed" object at all, and a "fixed"
# pool fails the render outright instead of getting one. The script's
# own two set_bool calls are checked here; every real cell's
# actual rendered output, checked against that same cell's own resolved
# visibility, is checked above, immediately after the existing per-cell
# capacity-pool render loop (not duplicated here against a synthetic
# minimal-values render).
TOOLKIT_SCRIPT="${GITOPS_ROOT}/charts/capacity-pool/files/nvidia-toolkit-config.sh"
if [[ -f "${TOOLKIT_SCRIPT}" ]]; then
  if grep -q 'set_bool accept-nvidia-visible-devices-envvar-when-unprivileged false' "${TOOLKIT_SCRIPT}" \
      && grep -q 'set_bool accept-nvidia-visible-devices-as-volume-mounts true' "${TOOLKIT_SCRIPT}"; then
    echo "PASS charts/capacity-pool/files/nvidia-toolkit-config.sh sets both config.toml keys issue #162 requires"
  else
    echo "FAIL charts/capacity-pool/files/nvidia-toolkit-config.sh is missing one or both of the two config.toml key edits issue #162 requires"
    failures=$((failures + 1))
  fi
  # A plain `set -euo pipefail` does not propagate the ERR trap into a
  # function (set_bool, nvidia_capable) -- `set -E` (errtrace) is
  # required for fail_closed to actually fire on a failure inside one of
  # those functions. Checked statically here so deleting -E regresses
  # this even if nobody runs check_nvidia_toolkit_config.sh's own
  # mktemp/mv-failure-style scenarios by hand.
  if grep -qE '^set -Eeuo pipefail' "${TOOLKIT_SCRIPT}"; then
    echo "PASS charts/capacity-pool/files/nvidia-toolkit-config.sh sets -E (errtrace) so its ERR trap reaches failures inside a function"
  else
    echo "FAIL charts/capacity-pool/files/nvidia-toolkit-config.sh does not set -E (errtrace) -- a failure inside set_bool() or nvidia_capable() would not reach fail_closed"
    failures=$((failures + 1))
  fi
  # Whether fail_closed actually masks kubelet before attempting
  # shutdown, in the order that matters, is exercised on a real run by
  # check_nvidia_toolkit_config.sh's own scenarios (stub call order,
  # not a grep against this file, which would also match a comment that
  # merely mentions the command without the code actually calling it);
  # not repeated here.
  # nvidia_capable() must not shell out to lspci through a pipe into
  # grep -q: that pipeline is a SIGPIPE/pipefail false-negative hazard
  # (see the script's own comment); it reads /sys/bus/pci/devices
  # directly instead.
  if grep -vE '^[[:space:]]*#' "${TOOLKIT_SCRIPT}" | grep -q 'lspci'; then
    echo "FAIL charts/capacity-pool/files/nvidia-toolkit-config.sh shells out to lspci -- nvidia_capable() must read /sys/bus/pci/devices/*/vendor directly instead"
    failures=$((failures + 1))
  else
    echo "PASS charts/capacity-pool/files/nvidia-toolkit-config.sh does not depend on lspci"
  fi
else
  echo "FAIL charts/capacity-pool/files/nvidia-toolkit-config.sh does not exist (issue #162's userData half is missing)"
  failures=$((failures + 1))
fi

# Half 1b: the edit logic itself is exercised against four fixture FILES
# (active key, commented key, missing key with a trailing table, key
# present only inside a later table), reused and combined across this
# script's own SCENARIOS -- key already set, key commented out, key
# absent with a trailing table, key hidden inside a later table, a
# missing config file both while NVIDIA-capable (must fail closed) and
# while not (a no-op), the mask-escalation path on a kubelet.service
# that cannot be masked, second-run idempotency, and an injected
# failure of each of mktemp/awk/the final mv/set_bool's own internal
# rename -- see tests/fixtures/capacity-pool/nvidia-toolkit-config/ and
# tests/check_nvidia_toolkit_config.sh for the exact, current list.
TOOLKIT_CONFIG_FIXTURE_TEST="${GITOPS_ROOT}/tests/check_nvidia_toolkit_config.sh"
if [[ -f "${TOOLKIT_CONFIG_FIXTURE_TEST}" ]]; then
  run_check "tests/check_nvidia_toolkit_config.sh (issue #162 fixtures)" bash "${TOOLKIT_CONFIG_FIXTURE_TEST}"
else
  echo "FAIL gitops/tests/check_nvidia_toolkit_config.sh does not exist (issue #162's fixture-based edit-logic test is missing)"
  failures=$((failures + 1))
fi

# Half 2: addons/accel-nvidia-device-plugin/addon.yaml's own
# values.config.map sets flags.plugin.deviceListStrategy: volume-mounts
# on every "-fixed" named config and not on any other -- the device
# plugin's own half of issue #162, independent of half 1 above.
# check_device_plugin_config_map.py parses values.config.map (and each
# entry's own embedded YAML document) for real, by name, rather than
# grepping the raw file text for the setting string anywhere at all: a
# grep that only counts occurrences stays green after deleting the
# setting from one real entry as long as a sibling entry (or a comment)
# still mentions the same string.
DEVICE_PLUGIN_ADDON="${GITOPS_ROOT}/addons/accel-nvidia-device-plugin/addon.yaml"
if [[ -f "${DEVICE_PLUGIN_ADDON}" ]]; then
  run_check "device-plugin config.map self-test (check_device_plugin_config_map.py --selftest)" \
    "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
    python3 "${SCRIPT_DIR}/check_device_plugin_config_map.py" --selftest
  run_check "device-plugin config.map (check_device_plugin_config_map.py)" \
    "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
    python3 "${SCRIPT_DIR}/check_device_plugin_config_map.py" "${DEVICE_PLUGIN_ADDON}"
  # Cross-check every real device-plugin cell's own rendered label
  # (collected above, in the capacity-pool render loop) against the
  # config.map keys that actually exist -- a label resolving to a name
  # that was deleted from config.map must fail here, not only pass the
  # per-cell structural check above.
  if [[ "${#cp_device_plugin_labels[@]}" -ge 1 ]]; then
    run_check "device-plugin config.map covers every real cell's rendered label (check_device_plugin_config_map.py --labels)" \
      "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
      python3 "${SCRIPT_DIR}/check_device_plugin_config_map.py" "${DEVICE_PLUGIN_ADDON}" --labels "${cp_device_plugin_labels[@]}"
  else
    echo "INFO no device-plugin cell labels were collected above (no cells/*/capacity-pool/*.yaml is a device-plugin pool) -- skipping the label cross-check"
  fi
else
  echo "FAIL addons/accel-nvidia-device-plugin/addon.yaml does not exist"
  failures=$((failures + 1))
fi

# Every gitops/addon-catalog/<name>/addon.yaml's own dir chart is linted
# and rendered the same way, by name derived from the catalog entry
# itself -- not a per-component copied block (AGENTS.md section 0/5). A
# chart with a Helm `dependencies:` entry (issue #41 Decision 3's wrapper
# shape) needs `helm dependency build` first; that writes the fetched
# tarball into <chart>/charts/ of this checkout (.gitignore'd, never
# committed): harmless on an ephemeral CI runner, but on a developer
# checkout it leaves that tarball behind after this script exits.
# check_addon_catalog_sync.py does its own dependency build on a temporary
# copy instead, so it never depends on this one having run. Values come
# from the first cells/*/addons/*.yaml marker whose own fromCatalog names
# this entry, the same way capacity-pool/smoke above take theirs from a
# real parameter file; with no such marker, the chart's defaults alone.
for catalog_entry in "${catalog_entries[@]}"; do
  entry_name="$(basename "$(dirname "${catalog_entry}")")"
  entry_dir_rel="$(sed -n 's/^dir:[[:space:]]*"\{0,1\}\([^"[:space:]]*\)"\{0,1\}[[:space:]]*$/\1/p' "${catalog_entry}" | head -n1)"
  [[ -n "${entry_dir_rel}" ]] || { echo "INFO ${entry_name}: no 'dir' in catalog entry (not platform-optional, or malformed -- check_addon_catalog_sync.py reports the latter), skipping render"; continue; }
  ENTRY_CHART="${REPO_ROOT}/${entry_dir_rel}"
  [[ -f "${ENTRY_CHART}/Chart.yaml" ]] || { echo "FAIL ${entry_name}: dir ${entry_dir_rel} has no Chart.yaml"; failures=$((failures + 1)); continue; }
  if grep -q '^dependencies:' "${ENTRY_CHART}/Chart.yaml" 2>/dev/null; then
    run_check "helm dependency build charts/${entry_name}" "${HELM}" dependency build "${ENTRY_CHART}"
  fi
  mapfile -t entry_markers < <(grep -lE "^fromCatalog:[[:space:]]*\"?${entry_name}\"?[[:space:]]*\$" "${GITOPS_ROOT}"/cells/*/addons/*.yaml 2>/dev/null | sort)
  ENTRY_VALUES="${WORK_DIR}/${entry_name}-values.yaml"
  ENTRY_NAMESPACE="default"
  if [[ "${#entry_markers[@]}" -ge 1 ]]; then
    extract_values "${entry_markers[0]}" "${ENTRY_VALUES}"
    ENTRY_NAMESPACE="$(sed -n 's/^namespace:[[:space:]]*//p' "${entry_markers[0]}" | tr -d '"' | head -n1)"
    ENTRY_VALUES_FROM="$(basename "${entry_markers[0]}")"
  else
    printf '{}\n' >"${ENTRY_VALUES}"
    ENTRY_VALUES_FROM="chart defaults, no cells/*/addons/ marker points at it"
  fi
  run_check "helm lint charts/${entry_name}" "${HELM}" lint "${ENTRY_CHART}"
  run_check "helm template charts/${entry_name} (values from ${ENTRY_VALUES_FROM})" \
    bash -c "'${HELM}' template '${entry_name}-e2e' '${ENTRY_CHART}' --namespace '${ENTRY_NAMESPACE:-default}' -f '${ENTRY_VALUES}' > '${RENDERED_DIR}/${entry_name}.yaml'"
done

# --------------------------------- 5b. issue #27 values shapes (fixtures)
#
# tests/fixtures/<chart>/<name>.yaml are plain Helm values files, one per
# values shape issue #27 adds (pool.capacityType on-demand/reserved/flex,
# reservation.*, accelerator.*, tenancy.teamTaint, clusterQueue.memQuota),
# plus issue #96's pool.startupTaints.
# Each is linted and rendered to RENDERED_DIR/fixture-<chart>-<name>.yaml,
# so section 6's kubeconform and section 7's pinned-CRD check see every new
# shape too, then check_chart_renders.py checks the rendered fields.

FIXTURES_DIR="${SCRIPT_DIR}/fixtures"

# Fixtures `helm template` must refuse. Each differs from a fixture that
# renders (reserved.yaml, flex.yaml) in exactly the one value under test,
# so a failure can only come from that value.
expect_render_failure=(
  "capacity-pool/reserved-no-tags"
  "capacity-pool/unknown-capacity-type"
  "capacity-pool/capacity-type-in-requirements"
  "capacity-pool/invalid-instance-match-criteria"
  "capacity-pool/invalid-taint-effect"
  "capacity-pool/duplicate-taint"
  "capacity-pool/empty-tag-value"
  "capacity-pool/team-taint-no-value"
  "capacity-pool/invalid-startup-taint-effect"
  "capacity-pool/duplicate-startup-taint"
  "capacity-pool/placement-group-name-and-id"
  "capacity-pool/placement-group-whitespace-name"
  "capacity-pool/invalid-expire-after"
  # The chart fails the render, rather than guessing, for every
  # nvidiaVisibility/sharingLabel combination it cannot derive.
  "capacity-pool/nvidia162-visibility-without-device-plugin"
  "capacity-pool/nvidia162-invalid-visibility-value"
  "capacity-pool/nvidia162-wrong-sharing-label-key"
  "capacity-pool/nvidia162-custom-ami-rejected"
  "capacity-pool/nvidia162-sharing-label-ends-fixed-legacy"
  "capacity-pool/nvidia162-sharing-label-ends-fixed-default"
  # The 63-character label-value cap: fails strictly above it, not at it
  # (paired with the passing nvidia162-fixed-name-exactly-63 fixture).
  "capacity-pool/nvidia162-fixed-name-over-63"
)
must_fail() {
  local key="$1" f
  for f in "${expect_render_failure[@]}"; do
    [[ "${f}" == "${key}" ]] && return 0
  done
  return 1
}

# Which charts get fixture-based render checks is derived from
# tests/fixtures/ itself, not a hand-typed chart list (#63, filed as #55
# item 3): a hardcoded "capacity-pool smoke" here would need a matching
# edit on any PR adding tests/fixtures/<new-chart>/, the same hardcoded-
# set problem check_gitops_contract.py's own addon_dirs already hit once
# independently.
mapfile -t fixture_charts < <(find "${FIXTURES_DIR}" -mindepth 1 -maxdepth 1 -type d -exec basename {} \; | sort)
# A review found the derive-from-filesystem change above
# silently inverted a guarantee: the old hardcoded "for chart in
# capacity-pool smoke" meant a missing tests/fixtures/smoke/ directory
# (Git does not track empty directories) produced no failure here at
# all - this script, run on a checkout missing that directory, would
# simply iterate zero charts and report success, where the loop body's
# own "no fixtures found" FAIL was unreachable. Failing on zero charts
# here, before the loop, restores the original fail-closed guarantee
# without reintroducing a hand-typed chart list.
[[ "${#fixture_charts[@]}" -ge 1 ]] || { echo "FAIL no chart directories found under tests/fixtures/"; failures=$((failures + 1)); }
for chart in "${fixture_charts[@]}"; do
  mapfile -t chart_fixtures < <(find "${FIXTURES_DIR}/${chart}" -name '*.yaml' 2>/dev/null | sort)
  if [[ "${#chart_fixtures[@]}" -eq 0 ]]; then
    echo "FAIL no fixtures found under tests/fixtures/${chart}/"
    failures=$((failures + 1))
    continue
  fi
  for fixture in "${chart_fixtures[@]}"; do
    name="$(basename "${fixture}" .yaml)"
    if must_fail "${chart}/${name}"; then
      if "${HELM}" template "fixture-${name}" "${GITOPS_ROOT}/charts/${chart}" -f "${fixture}" \
        >"${WORK_DIR}/must-fail-${chart}-${name}.out" 2>"${WORK_DIR}/must-fail-${chart}-${name}.err"; then
        echo "FAIL helm template charts/${chart} -f fixtures/${chart}/${name}.yaml rendered, but must be refused"
        failures=$((failures + 1))
      else
        echo "PASS helm template charts/${chart} -f fixtures/${chart}/${name}.yaml is refused: $(tr '\n' ' ' <"${WORK_DIR}/must-fail-${chart}-${name}.err")"
      fi
      continue
    fi
    run_check "helm lint charts/${chart} (fixtures/${chart}/${name}.yaml)" \
      "${HELM}" lint "${GITOPS_ROOT}/charts/${chart}" -f "${fixture}"
    run_check "helm template charts/${chart} (fixtures/${chart}/${name}.yaml)" \
      bash -c "'${HELM}' template 'fixture-${name}' '${GITOPS_ROOT}/charts/${chart}' -f '${fixture}' > '${RENDERED_DIR}/fixture-${chart}-${name}.yaml'"
  done
done

run_check "chart render fields (check_chart_renders.py)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_chart_renders.py" "${FIXTURES_DIR}" "${RENDERED_DIR}"
# ------------------------------------------------------- 6. kubeconform

KUBECONFORM_BIN="${WORK_DIR}/kubeconform"
if command -v kubeconform >/dev/null 2>&1; then
  KUBECONFORM_BIN="$(command -v kubeconform)"
else
  # kubeconform is a single static binary with no package manager entry
  # on most machines this runs on; download and checksum-verify it here
  # rather than assuming it is preinstalled.
  KUBECONFORM_SHA256="9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883"
  curl -fsSL -o "${WORK_DIR}/kubeconform.tar.gz" \
    "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz"
  got_sha256="$(sha256sum "${WORK_DIR}/kubeconform.tar.gz" | awk '{print $1}')"
  if [[ "${got_sha256}" != "${KUBECONFORM_SHA256}" ]]; then
    echo "FAIL kubeconform v${KUBECONFORM_VERSION} checksum mismatch: got ${got_sha256}, want ${KUBECONFORM_SHA256}"
    exit 1
  fi
  tar -xzf "${WORK_DIR}/kubeconform.tar.gz" -C "${WORK_DIR}" kubeconform
  chmod 0755 "${KUBECONFORM_BIN}"
fi

KUBECONFORM_ARGS=(
  -kubernetes-version 1.37.0
  -schema-location "https://raw.githubusercontent.com/yannh/kubernetes-json-schema/${K8S_SCHEMA_COMMIT}/{{ .NormalizedKubernetesVersion }}-standalone{{ .StrictSuffix }}/{{ .ResourceKind }}{{ .KindSuffix }}.json"
  -schema-location "https://raw.githubusercontent.com/datreeio/CRDs-catalog/${CRD_CATALOG_COMMIT}/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
  -summary
)

# The two ApplicationSets and the root Application, plus every *.yaml this
# script itself rendered into RENDERED_DIR above - a glob, not an
# enumerate-by-name list of the charts this PR happens to ship (#63, filed
# as #55 item 2): a hand-typed list here is exactly the same hardcoded-set
# problem check_gitops_contract.py's own addon_dirs already hit once a
# sibling branch added its own chart and its own entry here independently
# (RENDERED_DIR is this script's own dedicated temp directory - nothing
# else ever writes into it, so the glob cannot pick up anything this
# script did not itself render).
kubeconform_targets=("${GITOPS_ROOT}/appsets/platform.ApplicationSet.yaml" "${GITOPS_ROOT}/appsets/cells.ApplicationSet.yaml" "${GITOPS_ROOT}/bootstrap/root-application.yaml")
# addons-optional.ApplicationSet.yaml is a source file under appsets/, not
# something this script renders into RENDERED_DIR, so the glob below
# cannot pick it up on its own -- it still needs naming here, same as the
# other two ApplicationSets/root Application above.
[[ -f "${GITOPS_ROOT}/appsets/addons-optional.ApplicationSet.yaml" ]] && kubeconform_targets+=("${GITOPS_ROOT}/appsets/addons-optional.ApplicationSet.yaml")
# Every chart this script rendered into RENDERED_DIR above -- including
# capacity-pool/smoke (one file per cell), #27's own fixture loop (one
# file per fixture), and every gitops/addon-catalog/*/ entry -- is
# already covered by the glob below; no addon-catalog-specific or
# fixture-specific loop is needed on top of it (#28, #63/#55 item 2's
# own point: a hardcoded or re-derived-but-still-enumerated list here
# drifts the moment a sibling branch adds its own chart, exactly what
# this merge itself would have done by naming each one twice).
while IFS= read -r -d '' rendered_file; do
  kubeconform_targets+=("${rendered_file}")
done < <(find "${RENDERED_DIR}" -maxdepth 1 -name '*.yaml' -print0 | sort -z)

# #18: kubeconform has no usable schema for anything in the sharedfs.io
# group, for two different reasons that happen to produce the identical
# "could not find schema for <Kind>" message:
#   - the two CustomResourceDefinition *documents* themselves
#     (filesystemsharedirectories.sharedfs.io, filesystemshares.sharedfs.io):
#     kubeconform's own documented CRD handling (Readme.md,
#     "CustomResourceDefinition (CRD) Support") tries to derive a usable
#     schema from a CRD's own embedded openAPIV3Schema rather than
#     validating the wrapping document against a generic
#     apiextensions.k8s.io schema at all, and this conversion fails for
#     these two specifically (confirmed on the runner, 2026-11-26: the
#     only CRDs in this repository using x-kubernetes-validations this
#     extensively, including a literal `self.__namespace__` field
#     reference; every other CRD this repository renders - karpenter.sh,
#     kueue.x-k8s.io - converts and validates cleanly, unchanged);
#   - the FilesystemShare *instances* this platform's own
#     gitops/charts/sharedfs-shares renders (checkpoints, datasets): a
#     plain "no catalog entry for this group" case, the ordinary reason
#     -skip exists at all - but every other CRD instance this repository
#     renders (EC2NodeClass, NodePool, ResourceFlavor, ClusterQueue, ...)
#     already is in datreeio/CRDs-catalog, so narrowing by the document's
#     own Kind would still work for this one case alone.
# kubeconform's own -skip flag matches a document's own wrapping Kind
# (CustomResourceDefinition for every CRD *definition* this repository
# renders, confirmed on the runner), not the kind a CRD itself defines, so
# -skip CustomResourceDefinition would also skip every other CRD
# definition this repository already renders successfully, silently
# hiding a future regression in one this repository does not even author
# (karpenter-crd, kueue) the day its own schema stops resolving - -skip
# FilesystemShare alone would be precise (no other addon in this
# repository ever renders that Kind), but using two different mechanisms
# for what is really one fact ("sharedfs.io has no usable schema
# anywhere") is harder to audit than filtering both cases the same way.
# This loop removes exactly four documents (two CRD definitions, two
# FilesystemShare instances) from whichever RENDERED_DIR files carry them,
# by apiVersion/group rather than by filename, so it also covers any
# future cell's own sharedfs-shares-<cell>.yaml - every other CRD and
# instance's coverage is untouched. The four excluded documents are still
# checked by `helm lint`/`helm template` (both already ran above) and,
# authoritatively, by the Kubernetes API server accepting them on a real
# cluster (AGENTS.md section 1: "terraform plan, unit tests and mocks are
# supporting checks, not a real run" - this applies to kubeconform too).
for i in "${!kubeconform_targets[@]}"; do
  target="${kubeconform_targets[$i]}"
  [[ "${target}" == "${RENDERED_DIR}"/*.yaml ]] || continue
  FILTERED="${WORK_DIR}/kubeconform-filtered-$(basename "${target}")"
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" python3 - "${target}" "${FILTERED}" <<'PY'
import sys
import yaml
src, dst = sys.argv[1], sys.argv[2]
with open(src, encoding="utf-8") as f:
    docs = [d for d in yaml.safe_load_all(f) if d is not None]
def is_sharedfs_io_crd_definition(d):
    return d.get("kind") == "CustomResourceDefinition" and str(d.get("metadata", {}).get("name", "")).endswith(".sharedfs.io")
def is_sharedfs_io_instance(d):
    return str(d.get("apiVersion", "")).startswith("sharedfs.io/")
kept = [d for d in docs if not (is_sharedfs_io_crd_definition(d) or is_sharedfs_io_instance(d))]
if len(kept) == len(docs):
    sys.exit(0)  # nothing to filter in this file; leave the original target in place
with open(dst, "w", encoding="utf-8") as f:
    yaml.safe_dump_all(kept, f)
PY
  [[ -f "${FILTERED}" ]] && kubeconform_targets[i]="${FILTERED}"
done

run_check "kubeconform (${#kubeconform_targets[@]} file(s), k8s 1.37.0 + pinned CRD schemas)" \
  "${KUBECONFORM_BIN}" "${KUBECONFORM_ARGS[@]}" "${kubeconform_targets[@]}"

# -------------------------------------- 7. pinned-chart-version CRD check
#
# kubeconform above validates against a generic, multi-version schema
# catalog: it answers "is this a valid shape for *some* version of this
# CRD", never "is this the version the chart version we actually pinned
# serves". check_pinned_crds.py helm-templates each addons/*/addon.yaml's
# own exact pinned chart version fresh and checks gitops/charts' already-
# rendered output (this section's own RENDERED_DIR) against the real
# CRDs that version ships -- the gap that let gitops/charts/{capacity-pool,
# smoke}'s templates hardcode kueue.x-k8s.io/v1beta1 straight through this
# script while Kueue 0.20.6 (the pinned version) serves only v1beta2.
# It reads every file in RENDERED_DIR, so charts/optional-pool's NodePool/
# EC2NodeClass are checked against karpenter-crd's pinned CRDs here too,
# with no change to the script; charts/dcgm-exporter renders no kind any
# pinned add-on's CRD covers. The wrapper chart's own dependency pin
# (Chart.yaml dependencies[].version) is not a CRD question and is not
# checked here.
run_check "pinned-chart-version CRDs (check_pinned_crds.py)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_pinned_crds.py" "${REPO_ROOT}" "${RENDERED_DIR}"

# -------------------------------------- 8. AppProject whitelist cross-check
#
# #63, filed as "SA1" item 1: gitops/bootstrap/appproject-whitelist.yaml
# (the platform AppProject's own clusterResourceWhitelist/
# namespaceResourceWhitelist) is a hand-maintained list, not derived live
# at bootstrap time. check_appproject_whitelist.py is what keeps it honest:
# it helm-templates every gitops/addons/*/addon.yaml and gitops/
# addon-catalog/*/addon.yaml fresh (needs network access to each add-on's
# own registry, like check_pinned_crds.py above) and fails if any rendered
# (group, kind) pair is missing from that file - the drift this script
# exists to catch before it reaches a real cluster as a refused sync.
run_check "platform AppProject whitelist (check_appproject_whitelist.py)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_appproject_whitelist.py" "${REPO_ROOT}"

# ------------------------------------ 8a. startup-taint render check (#96)
#
# check_startup_taint_keys.py (section 4a) only reads each addon.yaml's
# own declared values: -- a chart bump that silently stops reading a
# values key, or a typo in vigil-controller's config.* name, passes that
# check while the real chart falls back to its own default. This section
# actually helm-templates the pinned chart version each of the four
# device-plugin add-ons and vigil-controller name (network access
# required, same as check_pinned_crds.py/check_appproject_whitelist.py
# above), once with that add-on's own declared values and once with the
# chart's bare defaults, and checks the rendered output directly: the
# four add-ons each gain exactly the one shared toleration with nothing
# dropped, and vigil-controller's own rendered ConfigMap/Deployment carry
# what its addon.yaml declares. A hand-run, one-time `helm template`
# diff is not committed anywhere else in this repository and goes stale
# at the next chart version bump; this is the committed, repeatable form
# of it.
run_check "startup-taint renders (check_startup_taint_renders.py, #96)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_startup_taint_renders.py" "${REPO_ROOT}"

# --------------------------------------- 8b. object-name length (#110)
#
# #110/PR #116: regression guard for the Helm release-name fix (full
# mechanism and real-cluster breakpoints in the PR's own "## Changes").
# Checks the three ApplicationSet files carry the releaseName template
# the fix depends on, then renders every add-on at the longest allowed
# cell name and fails on any Service/Namespace past 63 characters.
# --selftest runs first against synthetic fixtures, never this
# repository's own charts.
run_check "object-name length self-test (check_object_name_length.py --selftest, #110)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_object_name_length.py" --selftest

run_check "object-name length (check_object_name_length.py, #110)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_object_name_length.py" "${REPO_ROOT}"

# --------------------------------------- 8c. release-name object identity (#110)
#
# #110/PR #116: the selector-safety half of the same regression guard.
# check_object_name_length.py (8b above) and the classification table
# posted to issue #110 only compare rendered object names; neither can
# catch a fixed name sitting next to a release-derived selector (an
# immutable field Argo CD cannot patch). This renders every add-on twice
# -- the legacy, unconditionally cell-prefixed release name every cell
# actually had before #110, and this fix's own keepLegacyReleaseNames=true
# release name computed from the real expected_release_name() -- and
# fails on that one pattern. For the three add-ons that set
# selectorDerivesFromReleaseName, both sides are the identical
# cell-prefixed name (zero churn on a cell that opts in, by design); for
# the other eight, this models a cell with no cell.yaml, since
# expected_release_name() gives those eight the same short name whether
# or not keepLegacyReleaseNames is set. --selftest runs first against
# synthetic fixtures.
run_check "release-name object identity self-test (check_release_name_object_identity.py --selftest, #110)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_release_name_object_identity.py" --selftest

run_check "release-name object identity (check_release_name_object_identity.py, #110)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_release_name_object_identity.py" "${REPO_ROOT}"

# --------------------------------------- 9. EFA network-interface layout
#
# Issue #50: gitops/charts/capacity-pool/tools/render-network-interfaces.py
# turns a committed, trimmed DescribeInstanceTypes NetworkInfo block into a
# pool.networkInterfaces value. This section needs no AWS credentials and
# no network: it reads only committed fixtures. check_nic_layout.py re-runs
# the generator against every fixtures/*.describe.json and fails on any
# byte difference from the committed *.networkInterfaces.yaml (the
# "generate, diff, fail on drift" check), and separately checks each
# committed layout against the issue's own algorithm and per-instance-type
# table, so a fixture regenerated to match a generator bug (p5en.48xlarge's
# secondary cards at deviceIndex 0, the defect the issue exists to prevent)
# still fails. It also checks the generator refuses EFA-unsupported input,
# E == C - 1 for a family with no exceptions.json entry, and E neither C nor
# C - 1, and that exceptions.json's p6-b300 entry stays confirmed: false
# with a source. --selftest runs first, against stub generators and
# throwaway fixtures, so a broken checker fails here loudly.
run_check "EFA network-interface layout self-test (check_nic_layout.py --selftest)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_nic_layout.py" --selftest

run_check "EFA network-interface layout (check_nic_layout.py)" \
  "${UV}" run --no-project -q --with "pyyaml==${PYTHON_YAML_VERSION}" \
  python3 "${SCRIPT_DIR}/check_nic_layout.py" "${REPO_ROOT}"

echo
if [[ "${failures}" -eq 0 ]]; then
  echo "RESULT PASS: all static checks passed"
else
  echo "RESULT FAIL: ${failures} check(s) failed"
  exit 1
fi
