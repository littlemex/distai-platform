#!/bin/bash
# issue #162 (see charts/capacity-pool's own README): exercises charts/capacity-pool/files/
# nvidia-toolkit-config.sh -- the real script, not a re-implementation of
# its logic -- against six scenarios across three fixture files: an active
# key, a commented placeholder key (the real shape confirmed on a live
# node), a file with neither form present but a trailing [table] header, a
# missing config file while the node is not NVIDIA-capable (no-op), a
# missing config file while the node IS NVIDIA-capable (must fail closed),
# and a second run of the commented fixture (idempotency). Exits non-zero
# if any scenario's result is wrong, run standalone via `bash
# gitops/tests/check_nvidia_toolkit_config.sh` (0.static.sh's own
# run_check wraps this and only reads the exit code).
#
# Safety (issue #162 third review, finding "the fixture test can power off
# the machine running it"): the real script's own nvidia_capable() can
# return true on a genuine GPU host, and fail_closed() calls the real
# `shutdown`/`poweroff` -- if this suite ever let that reach the real
# binaries, a run on an actual GPU-bearing host (or any future edit
# regression that made nvidia_capable() return a false positive on a
# non-GPU host) would power off the machine running the test. Every
# invocation of the real script below runs with a STUB bin directory
# placed first on PATH, shadowing shutdown/poweroff/systemctl/nvidia-ctk;
# the stubs only log their own invocation to STUB_LOG, never actually
# shut anything down, mask any unit, or require a real NVIDIA device.
# SYS_PCI_DEVICES_DIR is also always pointed at a fixture directory this
# suite controls (never the host's own /sys/bus/pci/devices), so
# "NVIDIA-capable or not" is decided by the scenario, not by whatever GPU
# happens to be in the machine this suite runs on.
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

# --- Stub bin directory: shadows every real command this script could
# otherwise call to do something irreversible to the real machine. -------
STUB_BIN="${WORK_DIR}/stub-bin"
mkdir -p "${STUB_BIN}"
STUB_LOG="${WORK_DIR}/stub-calls.log"
: >"${STUB_LOG}"
for cmd in shutdown poweroff systemctl; do
  cat >"${STUB_BIN}/${cmd}" <<EOF
#!/bin/bash
echo "${cmd} \$*" >>"${STUB_LOG}"
exit 0
EOF
  chmod +x "${STUB_BIN}/${cmd}"
done
# nvidia-ctk is a stub too, but absent by default (removed before each
# scenario) so "NVIDIA-capable" is decided by SYS_PCI_DEVICES_DIR unless a
# scenario explicitly drops this stub in to force the nvidia-ctk-present
# branch of nvidia_capable() instead.
NVIDIA_CTK_STUB="${STUB_BIN}/nvidia-ctk"
PATH_WITH_STUBS="${STUB_BIN}:${PATH}"

# Two fixed /sys/bus/pci/devices-shaped fixture directories, never the
# real host path: one with an NVIDIA (vendor 0x10de) device, one empty.
SYS_PCI_NVIDIA="${WORK_DIR}/sys-pci-nvidia"
mkdir -p "${SYS_PCI_NVIDIA}/0000:00:1e.0"
echo "0x10de" >"${SYS_PCI_NVIDIA}/0000:00:1e.0/vendor"
SYS_PCI_EMPTY="${WORK_DIR}/sys-pci-empty"
mkdir -p "${SYS_PCI_EMPTY}"

stub_call_count() {
  local pattern="$1"
  grep -c "${pattern}" "${STUB_LOG}" 2>/dev/null || true
}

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

# Runs the real script with the stub PATH and the empty (not NVIDIA)
# /sys fixture by default -- every scenario that expects the script to
# succeed and edit a real CFG uses this, since none of them are testing
# nvidia_capable() itself.
run_one() {
  local label="$1" cfg="$2"
  rm -f "${NVIDIA_CTK_STUB}"
  : >"${STUB_LOG}"
  CFG="${cfg}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"
  assert_key "${cfg}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "false" "${label}"
  assert_key "${cfg}" "accept-nvidia-visible-devices-as-volume-mounts" "true" "${label}"
  assert_no_commented_duplicate "${cfg}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "${label}"
  assert_no_commented_duplicate "${cfg}" "accept-nvidia-visible-devices-as-volume-mounts" "${label}"
  if [[ "$(stub_call_count 'shutdown\|poweroff')" -eq 0 ]]; then
    echo "PASS ${label}: shutdown/poweroff were never invoked"
  else
    echo "FAIL ${label}: shutdown or poweroff was invoked while editing a config that exists -- fail_closed fired when it must not have"
    failures=$((failures + 1))
  fi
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

# --- Scenario 4: missing file, node is NOT NVIDIA-capable (no-op) -------
CFG4="${WORK_DIR}/does-not-exist.toml"
rm -f "${NVIDIA_CTK_STUB}"
: >"${STUB_LOG}"
if CFG="${CFG4}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"; then
  if [[ ! -e "${CFG4}" ]]; then
    echo "PASS missing-file-not-capable: script exited 0 and created nothing at ${CFG4}"
  else
    echo "FAIL missing-file-not-capable: script created ${CFG4}, which must stay absent (no toolkit installed on this node)"
    failures=$((failures + 1))
  fi
else
  echo "FAIL missing-file-not-capable: script exited non-zero when CFG does not exist and the node is not NVIDIA-capable -- it must no-op (exit 0), not fail the node's boot"
  failures=$((failures + 1))
fi
if [[ "$(stub_call_count 'shutdown\|poweroff')" -eq 0 ]]; then
  echo "PASS missing-file-not-capable: shutdown/poweroff were never invoked"
else
  echo "FAIL missing-file-not-capable: shutdown or poweroff was invoked for a node this suite marked as not NVIDIA-capable"
  failures=$((failures + 1))
fi

# --- Scenario 5: missing file, node IS NVIDIA-capable (must fail closed) -
# Forces the nvidia-ctk-present branch of nvidia_capable() via the stub,
# regardless of the real host's own hardware. This is the scenario the
# second review round never had at all: the only branch that is supposed
# to shut the node down, and the one a no-op fail_closed() (or a
# fail_closed() that forgot to mask kubelet first) would silently pass
# through undetected if this suite never exercised it.
CFG5="${WORK_DIR}/missing-but-capable.toml"
cat >"${NVIDIA_CTK_STUB}" <<'EOF'
#!/bin/bash
exit 0
EOF
chmod +x "${NVIDIA_CTK_STUB}"
: >"${STUB_LOG}"
if CFG="${CFG5}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_NVIDIA}" PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"; then
  echo "FAIL missing-but-capable: script exited 0 when the config is missing on an NVIDIA-capable node -- it must fail closed (non-zero), not join the node"
  failures=$((failures + 1))
else
  echo "PASS missing-but-capable: script exited non-zero (fail-closed) as required"
fi
if [[ -e "${CFG5}" ]]; then
  echo "FAIL missing-but-capable: script created ${CFG5} while failing closed -- it must not fabricate a config file"
  failures=$((failures + 1))
fi
if [[ "$(stub_call_count 'shutdown\|poweroff')" -ge 1 ]]; then
  echo "PASS missing-but-capable: fail_closed invoked shutdown or poweroff"
else
  echo "FAIL missing-but-capable: fail_closed did not invoke shutdown or poweroff at all -- a no-op fail_closed() would look exactly like this"
  failures=$((failures + 1))
fi
if [[ "$(stub_call_count 'systemctl mask kubelet')" -ge 1 ]]; then
  echo "PASS missing-but-capable: fail_closed masked kubelet before attempting shutdown"
else
  echo "FAIL missing-but-capable: fail_closed did not run 'systemctl mask kubelet' -- if shutdown itself ever fails or the instance restarts instead of powering off, kubelet could still start and join unverified"
  failures=$((failures + 1))
fi
rm -f "${NVIDIA_CTK_STUB}"

# --- Scenario 6: second run (idempotency) --------------------------------
CFG6="${WORK_DIR}/second-run.toml"
cp "${FIXTURES}/commented.toml" "${CFG6}"
: >"${STUB_LOG}"
CFG="${CFG6}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"
SUM_AFTER_FIRST="$(sha256sum "${CFG6}" | cut -d' ' -f1)"
CFG="${CFG6}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"
SUM_AFTER_SECOND="$(sha256sum "${CFG6}" | cut -d' ' -f1)"
if [[ "${SUM_AFTER_FIRST}" == "${SUM_AFTER_SECOND}" ]]; then
  echo "PASS second-run: running the script twice on the same file is a no-op the second time (identical sha256sum)"
else
  echo "FAIL second-run: running the script a second time changed the file (not idempotent) -- sha256sum ${SUM_AFTER_FIRST} -> ${SUM_AFTER_SECOND}"
  failures=$((failures + 1))
fi
assert_key "${CFG6}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "false" "second-run"
assert_key "${CFG6}" "accept-nvidia-visible-devices-as-volume-mounts" "true" "second-run"
assert_no_commented_duplicate "${CFG6}" "accept-nvidia-visible-devices-envvar-when-unprivileged" "second-run"
assert_no_commented_duplicate "${CFG6}" "accept-nvidia-visible-devices-as-volume-mounts" "second-run"
if [[ "$(stub_call_count 'shutdown\|poweroff')" -eq 0 ]]; then
  echo "PASS second-run: shutdown/poweroff were never invoked"
else
  echo "FAIL second-run: shutdown or poweroff was invoked on a second, idempotent run"
  failures=$((failures + 1))
fi

if [[ "${failures}" -eq 0 ]]; then
  echo "=== check_nvidia_toolkit_config.sh: ALL PASS ==="
  exit 0
else
  echo "=== check_nvidia_toolkit_config.sh: ${failures} FAILURE(S) ==="
  exit 1
fi
