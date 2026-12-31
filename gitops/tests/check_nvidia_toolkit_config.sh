#!/bin/bash
# issue #162 (see charts/capacity-pool's own README): exercises charts/capacity-pool/files/
# nvidia-toolkit-config.sh -- the real script, not a re-implementation of
# its logic -- against five scenarios: an active key, a commented
# placeholder key (the real shape confirmed on a live node), a file with
# neither form present but a trailing [table] header, a missing file
# entirely, and a second run (idempotency). Exits non-zero if any
# scenario's result is wrong, run standalone via `bash
# gitops/tests/check_nvidia_toolkit_config.sh` (0.static.sh's own
# run_check wraps this and only reads the exit code).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="${HERE}/../charts/capacity-pool/files/nvidia-toolkit-config.sh"
# Nested under fixtures/capacity-pool/ (not a sibling top-level
# fixtures/<name>/ directory) so 0.static.sh's own "every directory
# under tests/fixtures/ is a chart's own *.yaml helm-template fixture
# set" loop does not sweep these .toml fixtures in as if they were one.
FIXTURES="${HERE}/fixtures/capacity-pool/nvidia-toolkit-config"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR}"' EXIT

failures=0

assert_key() {
  local file="$1" key="$2" want="$3" label="$4"
  local line
  line="$(grep -E "^${key}[[:space:]]*=" "${file}" || true)"
  if [[ -z "${line}" ]]; then
    echo "FAIL ${label}: ${key} is not an active top-level key in ${file} at all"
    failures=$((failures + 1))
    return
  fi
  local got
  got="$(echo "${line}" | sed -E "s/^${key}[[:space:]]*=[[:space:]]*//")"
  if [[ "${got}" == "${want}" ]]; then
    echo "PASS ${label}: ${key} = ${got}"
  else
    echo "FAIL ${label}: ${key} = ${got} (want ${want})"
    failures=$((failures + 1))
  fi
}

assert_no_commented_duplicate() {
  local file="$1" key="$2" label="$3"
  local active_count commented_count
  active_count="$(grep -cE "^${key}[[:space:]]*=" "${file}" || true)"
  commented_count="$(grep -cE "^#[[:space:]]*${key}[[:space:]]*=" "${file}" || true)"
  if [[ "${active_count}" -eq 1 && "${commented_count}" -eq 0 ]]; then
    echo "PASS ${label}: exactly one active ${key}, no leftover commented duplicate"
  else
    echo "FAIL ${label}: ${key} appears active ${active_count} time(s) and commented ${commented_count} time(s) (want 1 active, 0 commented)"
    failures=$((failures + 1))
  fi
}

run_one() {
  local label="$1" cfg="$2"
  CFG="${cfg}" bash "${SCRIPT}"
  assert_key "${cfg}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "false" "${label}"
  assert_key "${cfg}" "accept-nvidia-visible-devices-as-volume-mounts" "true" "${label}"
  assert_no_commented_duplicate "${cfg}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "${label}"
  assert_no_commented_duplicate "${cfg}" "accept-nvidia-visible-devices-as-volume-mounts" "${label}"
}

# --- Scenario 1: active key, wrong value -------------------------------
CFG1="${WORK_DIR}/active.toml"
cp "${FIXTURES}/active.toml" "${CFG1}"
run_one "active" "${CFG1}"

# --- Scenario 2: commented placeholder, real-node shape -----------------
CFG2="${WORK_DIR}/commented.toml"
cp "${FIXTURES}/commented.toml" "${CFG2}"
run_one "commented" "${CFG2}"
# This fixture's own comment records the two keys sit BEFORE the first
# [table] header in the real file; confirm the fix preserved that
# position rather than relocating the keys to end-of-file.
if [[ "$(grep -n '^\[' "${CFG2}" | head -1 | cut -d: -f1)" -gt "$(grep -n '^accept-nvidia-visible-devices-as-volume-mounts' "${CFG2}" | head -1 | cut -d: -f1)" ]]; then
  echo "PASS commented: both keys stayed before the first [table] header"
else
  echo "FAIL commented: a key ended up at or after the first [table] header"
  failures=$((failures + 1))
fi

# --- Scenario 3: neither form present, trailing [table] headers ---------
CFG3="${WORK_DIR}/missing-key-with-trailing-table.toml"
cp "${FIXTURES}/missing-key-with-trailing-table.toml" "${CFG3}"
run_one "missing-key-with-trailing-table" "${CFG3}"
# The insert must land BEFORE the file's (post-edit) first [table]
# header, never inside the LAST table (what a naive end-of-file append
# would do) -- this is the one scenario built specifically to catch that
# bug. Compared against the header's position AFTER both keys were
# inserted (not its original position): each insertion is its own line
# printed immediately above the matched header, so inserting two keys
# pushes the header down by two lines from where it started.
FIRST_TABLE_LINE_AFTER="$(grep -n '^\[' "${CFG3}" | head -1 | cut -d: -f1)"
INSERTED_LINE_1="$(grep -n '^accept-nvidia-visible-devices-envvar-when-unprivileged' "${CFG3}" | head -1 | cut -d: -f1)"
INSERTED_LINE_2="$(grep -n '^accept-nvidia-visible-devices-as-volume-mounts' "${CFG3}" | head -1 | cut -d: -f1)"
if [[ "${INSERTED_LINE_1}" -lt "${FIRST_TABLE_LINE_AFTER}" && "${INSERTED_LINE_2}" -lt "${FIRST_TABLE_LINE_AFTER}" ]]; then
  echo "PASS missing-key-with-trailing-table: both inserted keys (lines ${INSERTED_LINE_1}, ${INSERTED_LINE_2}) are before the first [table] header (line ${FIRST_TABLE_LINE_AFTER})"
else
  echo "FAIL missing-key-with-trailing-table: an inserted key (lines ${INSERTED_LINE_1}, ${INSERTED_LINE_2}) landed at or after the first [table] header (line ${FIRST_TABLE_LINE_AFTER}) -- it was appended into a table instead of inserted at the top level"
  failures=$((failures + 1))
fi
# [nvidia-ctk] (the LAST table in this fixture) must not have gained the
# inserted keys as its own members.
LAST_TABLE_LINE="$(grep -n '^\[nvidia-ctk\]' "${CFG3}" | head -1 | cut -d: -f1)"
if [[ "${INSERTED_LINE_1}" -lt "${LAST_TABLE_LINE}" && "${INSERTED_LINE_2}" -lt "${LAST_TABLE_LINE}" ]]; then
  echo "PASS missing-key-with-trailing-table: neither inserted key is inside [nvidia-ctk] (the last table)"
else
  echo "FAIL missing-key-with-trailing-table: an inserted key landed inside or after [nvidia-ctk], the last table"
  failures=$((failures + 1))
fi

# --- Scenario 4: missing file entirely (no-op, not an error) ------------
CFG4="${WORK_DIR}/does-not-exist.toml"
if CFG="${CFG4}" bash "${SCRIPT}"; then
  if [[ ! -e "${CFG4}" ]]; then
    echo "PASS missing-file: script exited 0 and created nothing at ${CFG4}"
  else
    echo "FAIL missing-file: script created ${CFG4}, which must stay absent (no toolkit installed on this node)"
    failures=$((failures + 1))
  fi
else
  echo "FAIL missing-file: script exited non-zero when CFG does not exist -- it must no-op (exit 0), not fail the node's boot"
  failures=$((failures + 1))
fi

# --- Scenario 5: second run (idempotency) --------------------------------
CFG5="${WORK_DIR}/second-run.toml"
cp "${FIXTURES}/commented.toml" "${CFG5}"
CFG="${CFG5}" bash "${SCRIPT}"
SUM_AFTER_FIRST="$(sha256sum "${CFG5}" | cut -d' ' -f1)"
CFG="${CFG5}" bash "${SCRIPT}"
SUM_AFTER_SECOND="$(sha256sum "${CFG5}" | cut -d' ' -f1)"
if [[ "${SUM_AFTER_FIRST}" == "${SUM_AFTER_SECOND}" ]]; then
  echo "PASS second-run: running the script twice on the same file is a no-op the second time (identical sha256sum)"
else
  echo "FAIL second-run: running the script a second time changed the file (not idempotent) -- sha256sum ${SUM_AFTER_FIRST} -> ${SUM_AFTER_SECOND}"
  failures=$((failures + 1))
fi
assert_key "${CFG5}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "false" "second-run"
assert_key "${CFG5}" "accept-nvidia-visible-devices-as-volume-mounts" "true" "second-run"
assert_no_commented_duplicate "${CFG5}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "second-run"
assert_no_commented_duplicate "${CFG5}" "accept-nvidia-visible-devices-as-volume-mounts" "second-run"

if [[ "${failures}" -eq 0 ]]; then
  echo "=== check_nvidia_toolkit_config.sh: ALL PASS ==="
  exit 0
else
  echo "=== check_nvidia_toolkit_config.sh: ${failures} FAILURE(S) ==="
  exit 1
fi
