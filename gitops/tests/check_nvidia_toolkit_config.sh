#!/bin/bash
# issue #162 (see charts/capacity-pool's own README): exercises charts/capacity-pool/files/
# nvidia-toolkit-config.sh -- the real script, not a re-implementation of
# its logic -- against fixture files covering: an active key, a commented
# placeholder key (the real shape confirmed on a live node), a file with
# neither form present but a trailing [table] header, a file where the
# key's own name appears only inside a later [table] (never at the top
# level), a missing config file while the node is not NVIDIA-capable
# (no-op), a missing config file while the node IS NVIDIA-capable via
# nvidia-ctk alone, the same via a PCI device alone, a systemctl mask
# escalation (mask itself fails, forcing fail_closed() to still reach
# shutdown/poweroff), four injected command failures (mktemp, awk, the
# final mv, and set_bool()'s own HEAD_FILE.new rename), and a second run
# of the commented fixture (idempotency). Exits non-zero if any scenario's
# result is wrong, run standalone via `bash
# gitops/tests/check_nvidia_toolkit_config.sh` (0.static.sh's own
# run_check wraps this and only reads the exit code).
#
# Safety: the real script's own nvidia_capable() can return true on a
# genuine GPU host, and fail_closed() calls the real `shutdown`/
# `poweroff` -- if this suite ever let that reach the real binaries, a
# run on an actual GPU-bearing host (or any future edit regression that
# made nvidia_capable() return a false positive on a non-GPU host) would
# power off the machine running the test. Every invocation of the real
# script below runs with a STUB bin directory placed first on PATH,
# shadowing shutdown/poweroff/systemctl/nvidia-ctk; the stubs only log
# their own invocation to STUB_LOG, never actually shut anything down,
# mask any unit, or require a real NVIDIA device. SYS_PCI_DEVICES_DIR is
# also always pointed at a fixture directory this suite controls (never
# the host's own /sys/bus/pci/devices), and NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD
# is always pointed at either this suite's own stub (by absolute path) or
# a path guaranteed not to exist, never the bare name "nvidia-ctk" --
# "NVIDIA-capable or not" is decided entirely by the scenario, not by
# whatever GPU or nvidia-ctk install happens to be on the machine this
# suite runs on.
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
# nvidia-ctk stub, used only by the scenario that needs the
# nvidia-ctk-present branch of nvidia_capable() to fire. Every
# invocation of the real script below sets
# NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD explicitly (never leaves it at the
# bare-name default, which would search the real PATH and could find a
# genuine nvidia-ctk on a host that has one installed): most scenarios
# point it at NO_SUCH_NVIDIA_CTK below (always absent, host-independent);
# the one scenario testing the nvidia-ctk-present branch points it at
# this stub's own absolute path instead.
NVIDIA_CTK_STUB="${STUB_BIN}/nvidia-ctk"
cat >"${NVIDIA_CTK_STUB}" <<'EOF'
#!/bin/bash
exit 0
EOF
chmod +x "${NVIDIA_CTK_STUB}"
NO_SUCH_NVIDIA_CTK="${WORK_DIR}/no-such-nvidia-ctk"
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
  : >"${STUB_LOG}"
  CFG="${cfg}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" \
    NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NO_SUCH_NVIDIA_CTK}" \
    PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"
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

# --- Scenario 3b: the target key's own name exists, but only inside a
# later [table], never at the top level -------------------------------
# key-inside-table.toml carries both target keys' own names once each,
# inside [nvidia-container-runtime], and neither at the top level.
# set_bool() must treat the top level as empty (neither active nor
# commented form present there) and append both as new top-level keys,
# leaving the in-table lines completely untouched -- if set_bool() ever
# matched a key by name regardless of position, this fixture would catch
# it by finding the table's own (wrong) values changed instead of a new
# top-level pair inserted.
CFG3B="${WORK_DIR}/key-inside-table.toml"
cp "${FIXTURES}/key-inside-table.toml" "${CFG3B}"
# Not run_one(): its own assert_key/assert_no_commented_duplicate are not
# table-aware (they grep the whole file, column-0-anchored, for the key's
# own name) and this fixture deliberately leaves the in-table occurrence
# at column 0 too (TOML does not require table members to be indented),
# so a naive "exactly one active occurrence" check would see both the
# untouched in-table line and the new top-level line and fail on a result
# that is actually correct. The checks below are this scenario's own,
# position-aware replacement for what run_one would otherwise assert.
: >"${STUB_LOG}"
CFG="${CFG3B}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" \
  NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NO_SUCH_NVIDIA_CTK}" \
  PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"
if [[ "$(stub_call_count 'shutdown\|poweroff')" -eq 0 ]]; then
  echo "PASS key-inside-table: shutdown/poweroff were never invoked"
else
  echo "FAIL key-inside-table: shutdown or poweroff was invoked while editing a config that exists -- fail_closed fired when it must not have"
  failures=$((failures + 1))
fi
TABLE_LINE_VOLUME_MOUNTS="$(grep -n '^accept-nvidia-visible-devices-as-volume-mounts' "${CFG3B}" | tail -1 | cut -d: -f1)"
TABLE_LINE_ENVVAR="$(grep -n '^accept-nvidia-visible-devices-envvar-when-unprivileged' "${CFG3B}" | tail -1 | cut -d: -f1)"
FIRST_TABLE_LINE_3B="$(grep -n '^\[' "${CFG3B}" | head -1 | cut -d: -f1)"
# Exactly two occurrences of each key's own name must exist afterward:
# the original, untouched in-table line, and the newly inserted
# top-level line -- never a single line that got edited in place
# (which would mean set_bool() matched the in-table occurrence).
VOLUME_MOUNTS_COUNT="$(grep -c '^accept-nvidia-visible-devices-as-volume-mounts' "${CFG3B}" || true)"
ENVVAR_COUNT="$(grep -c '^accept-nvidia-visible-devices-envvar-when-unprivileged' "${CFG3B}" || true)"
if [[ "${VOLUME_MOUNTS_COUNT}" -eq 2 && "${ENVVAR_COUNT}" -eq 2 ]]; then
  echo "PASS key-inside-table: both keys appear exactly twice afterward (the untouched in-table line plus one new top-level line)"
else
  echo "FAIL key-inside-table: expected each key to appear exactly twice afterward (in-table + new top-level), got volume-mounts=${VOLUME_MOUNTS_COUNT} envvar=${ENVVAR_COUNT}"
  failures=$((failures + 1))
fi
if [[ "${TABLE_LINE_VOLUME_MOUNTS}" -gt "${FIRST_TABLE_LINE_3B}" && "${TABLE_LINE_ENVVAR}" -gt "${FIRST_TABLE_LINE_3B}" ]]; then
  echo "PASS key-inside-table: the in-table occurrence of each key is still after the first [table] header"
else
  echo "FAIL key-inside-table: an in-table occurrence ended up before the first [table] header -- set_bool() likely edited it in place instead of leaving it alone"
  failures=$((failures + 1))
fi
if grep -qE '^accept-nvidia-visible-devices-as-volume-mounts[[:space:]]*=[[:space:]]*false[[:space:]]*$' "${CFG3B}" \
    && [[ "$(grep -nE '^accept-nvidia-visible-devices-as-volume-mounts[[:space:]]*=[[:space:]]*false[[:space:]]*$' "${CFG3B}" | cut -d: -f1)" -gt "${FIRST_TABLE_LINE_3B}" ]]; then
  echo "PASS key-inside-table: the original, wrong in-table value (false) survives untouched"
else
  echo "FAIL key-inside-table: the in-table occurrence's own original value did not survive untouched"
  failures=$((failures + 1))
fi
# The new top-level line (necessarily before the first [table] header,
# since the in-table occurrence of each key's own name is confirmed above
# to sit after it) must carry the required, corrected value -- not the
# table's own wrong one.
NEW_LINE_VOLUME_MOUNTS="$(grep -n '^accept-nvidia-visible-devices-as-volume-mounts' "${CFG3B}" | head -1 | cut -d: -f1)"
NEW_LINE_ENVVAR="$(grep -n '^accept-nvidia-visible-devices-envvar-when-unprivileged' "${CFG3B}" | head -1 | cut -d: -f1)"
if [[ "${NEW_LINE_VOLUME_MOUNTS}" -lt "${FIRST_TABLE_LINE_3B}" ]] \
    && sed -n "${NEW_LINE_VOLUME_MOUNTS}p" "${CFG3B}" | grep -qE '^accept-nvidia-visible-devices-as-volume-mounts[[:space:]]*=[[:space:]]*true[[:space:]]*$' \
    && [[ "${NEW_LINE_ENVVAR}" -lt "${FIRST_TABLE_LINE_3B}" ]] \
    && sed -n "${NEW_LINE_ENVVAR}p" "${CFG3B}" | grep -qE '^accept-nvidia-visible-devices-envvar-when-unprivileged[[:space:]]*=[[:space:]]*false[[:space:]]*$'; then
  echo "PASS key-inside-table: the new top-level line for each key carries the required, corrected value"
else
  echo "FAIL key-inside-table: the new top-level line does not carry the required value (volume-mounts line ${NEW_LINE_VOLUME_MOUNTS}, envvar line ${NEW_LINE_ENVVAR}, first table header ${FIRST_TABLE_LINE_3B})"
  failures=$((failures + 1))
fi

# --- Scenario 4: missing file, node is NOT NVIDIA-capable (no-op) -------
CFG4="${WORK_DIR}/does-not-exist.toml"
: >"${STUB_LOG}"
if CFG="${CFG4}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" \
    NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NO_SUCH_NVIDIA_CTK}" \
    PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"; then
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
# Run twice, each isolating one branch of nvidia_capable() alone: 5a
# forces nvidia-ctk present (by pointing NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD
# at this suite's own stub, by absolute path) while the PCI fixture is the
# empty one, so the PCI branch cannot also be contributing; 5b forces an
# NVIDIA PCI device present while nvidia-ctk is pointed at a path
# guaranteed not to exist, so the nvidia-ctk branch cannot also be
# contributing. Combining both into one scenario cannot tell which
# branch actually made nvidia_capable() return true, since nvidia-ctk's
# own check always runs first and short-circuits -- splitting them is
# the only way to prove the PCI-only branch is reachable and correct at
# all. Scenarios 5a/5b are two of several scenarios in this suite that
# are supposed to shut the node down (5c and Scenarios 7-10 also are),
# and each is one a no-op fail_closed() (or a fail_closed() that forgot
# to mask kubelet first, or masked it only after attempting shutdown)
# would silently pass through undetected if nothing exercised it.
run_missing_but_capable() {
  local label="$1" ctk_cmd="$2" pci_dir="$3"
  local cfg="${WORK_DIR}/missing-but-capable-${label}.toml"
  : >"${STUB_LOG}"
  if CFG="${cfg}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${pci_dir}" \
      NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${ctk_cmd}" \
      PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"; then
    echo "FAIL missing-but-capable-${label}: script exited 0 when the config is missing on an NVIDIA-capable node -- it must fail closed (non-zero), not join the node"
    failures=$((failures + 1))
  else
    echo "PASS missing-but-capable-${label}: script exited non-zero (fail-closed) as required"
  fi
  if [[ -e "${cfg}" ]]; then
    echo "FAIL missing-but-capable-${label}: script created ${cfg} while failing closed -- it must not fabricate a config file"
    failures=$((failures + 1))
  fi
  if [[ "$(stub_call_count 'shutdown\|poweroff')" -ge 1 ]]; then
    echo "PASS missing-but-capable-${label}: fail_closed invoked shutdown or poweroff"
  else
    echo "FAIL missing-but-capable-${label}: fail_closed did not invoke shutdown or poweroff at all -- a no-op fail_closed() would look exactly like this"
    failures=$((failures + 1))
  fi
  local mask_line shutdown_line
  mask_line="$(grep -n 'systemctl mask kubelet' "${STUB_LOG}" | head -1 | cut -d: -f1 || true)"
  shutdown_line="$(grep -nE '^(shutdown|poweroff) ' "${STUB_LOG}" | head -1 | cut -d: -f1 || true)"
  if [[ -n "${mask_line}" && -n "${shutdown_line}" && "${mask_line}" -lt "${shutdown_line}" ]]; then
    echo "PASS missing-but-capable-${label}: fail_closed masked kubelet BEFORE attempting shutdown (log line ${mask_line} < ${shutdown_line})"
  else
    echo "FAIL missing-but-capable-${label}: fail_closed did not mask kubelet strictly before attempting shutdown (mask line ${mask_line:-none}, shutdown/poweroff line ${shutdown_line:-none}) -- if shutdown itself ever fails or the instance restarts instead of powering off, kubelet could still start and join unverified"
    failures=$((failures + 1))
  fi
}
run_missing_but_capable "nvidia-ctk-alone" "${NVIDIA_CTK_STUB}" "${SYS_PCI_EMPTY}"
run_missing_but_capable "pci-alone" "${NO_SUCH_NVIDIA_CTK}" "${SYS_PCI_NVIDIA}"

# --- Scenario 5c: systemctl mask kubelet fails exactly the way it does on
# the pinned AMI, confirmed on real hardware -- kubelet.service
# installed as a real (non-symlink) file directly at
# /etc/systemd/system/kubelet.service, which `systemctl mask` (including
# `mask --force`) refuses to overwrite. fail_closed() must escalate to a
# direct /dev/null symlink over that same path, and the escalation must
# actually have happened afterward, not merely have been attempted and
# silently failed too.
MASK_FAIL_BIN="${WORK_DIR}/mask-fail-bin"
mkdir -p "${MASK_FAIL_BIN}"
cat >"${MASK_FAIL_BIN}/systemctl" <<'EOF'
#!/bin/bash
echo "systemctl $*" >>"${STUB_LOG}"
if [[ "$1" == "mask" && "$2" == "kubelet" ]]; then
  echo "Failed to mask unit: File ${NVIDIA_TOOLKIT_CONFIG_KUBELET_UNIT_PATH} already exists." >&2
  exit 1
fi
if [[ "$1" == "is-enabled" && "$2" == "kubelet" ]]; then
  if [[ -L "${NVIDIA_TOOLKIT_CONFIG_KUBELET_UNIT_PATH}" ]] \
      && [[ "$(readlink "${NVIDIA_TOOLKIT_CONFIG_KUBELET_UNIT_PATH}")" == "/dev/null" ]]; then
    echo "masked"
    exit 1
  fi
  echo "disabled"
  exit 1
fi
exit 0
EOF
chmod +x "${MASK_FAIL_BIN}/systemctl"
KUBELET_UNIT_FIXTURE="${WORK_DIR}/kubelet.service"
printf '[Unit]\nDescription=fake kubelet unit, same shape as the real file on the pinned AMI\n' >"${KUBELET_UNIT_FIXTURE}"
: >"${STUB_LOG}"
CFG5C="${WORK_DIR}/mask-escalation-missing.toml"
if CFG="${CFG5C}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" \
    NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NVIDIA_CTK_STUB}" \
    NVIDIA_TOOLKIT_CONFIG_KUBELET_UNIT_PATH="${KUBELET_UNIT_FIXTURE}" \
    STUB_LOG="${STUB_LOG}" \
    PATH="${MASK_FAIL_BIN}:${PATH_WITH_STUBS}" bash "${SCRIPT}"; then
  echo "FAIL mask-escalation: script exited 0 when the config is missing on an NVIDIA-capable node"
  failures=$((failures + 1))
else
  echo "PASS mask-escalation: script exited non-zero (fail-closed) as required"
fi
if [[ -L "${KUBELET_UNIT_FIXTURE}" && "$(readlink "${KUBELET_UNIT_FIXTURE}")" == "/dev/null" ]]; then
  echo "PASS mask-escalation: fail_closed()'s own escalation replaced the real unit file with a /dev/null symlink after systemctl mask kubelet failed -- the exact real failure confirmed on the pinned AMI is actually recovered, not merely logged"
else
  echo "FAIL mask-escalation: the real unit file was not replaced with a /dev/null symlink after systemctl mask kubelet failed"
  failures=$((failures + 1))
fi
if [[ "$(stub_call_count 'shutdown\|poweroff')" -ge 1 ]]; then
  echo "PASS mask-escalation: fail_closed invoked shutdown or poweroff after the escalation"
else
  echo "FAIL mask-escalation: fail_closed did not invoke shutdown or poweroff"
  failures=$((failures + 1))
fi
# A masked unit makes `systemctl is-enabled` itself report non-zero --
# its own normal, documented behavior, not a new failure. If that status
# is not swallowed, the ERR trap re-enters fail_closed() a second time
# from inside its own still-running call: caught here, not only by
# visual inspection of the log, by requiring exactly one mask attempt.
if [[ "$(stub_call_count 'systemctl mask kubelet')" -eq 1 ]]; then
  echo "PASS mask-escalation: fail_closed ran exactly once -- its own is-enabled diagnostic did not re-enter fail_closed() through the ERR trap"
else
  echo "FAIL mask-escalation: systemctl mask kubelet was attempted $(stub_call_count 'systemctl mask kubelet') time(s), not exactly once -- fail_closed() re-entered itself (likely via its own is-enabled diagnostic tripping the ERR trap)"
  failures=$((failures + 1))
fi

# --- Scenario 6: second run (idempotency) --------------------------------
CFG6="${WORK_DIR}/second-run.toml"
cp "${FIXTURES}/commented.toml" "${CFG6}"
: >"${STUB_LOG}"
CFG="${CFG6}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NO_SUCH_NVIDIA_CTK}" PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"
SUM_AFTER_FIRST="$(sha256sum "${CFG6}" | cut -d' ' -f1)"
CFG="${CFG6}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NO_SUCH_NVIDIA_CTK}" PATH="${PATH_WITH_STUBS}" bash "${SCRIPT}"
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

# --- Scenarios 7-8 and 10: a real command the edit path depends on fails
#
# Each isolates one failing command via a one-command stub directory
# placed BEFORE PATH_WITH_STUBS (so it shadows even the real binary, not
# only the shutdown/poweroff/systemctl stubs), runs the real script
# against a fresh copy of active.toml (which already has both keys
# active, so set_bool() takes the awk+mv branch and the file-existence
# check never triggers nvidia_capable() at all), and asserts three
# things together: the script exits non-zero, fail_closed actually fired
# (mask + shutdown/poweroff stub calls observed, not merely "exited
# non-zero" from some other cause), and the original CFG is byte-for-byte
# unchanged -- the atomic-replace guarantee (stage on a copy, single mv
# at the end) must hold even when the edit itself cannot complete.
run_failing_cmd_scenario() {
  local label="$1" failing_cmd="$2" fail_bin="$3"
  local cfg="${WORK_DIR}/${label}.toml"
  cp "${FIXTURES}/active.toml" "${cfg}"
  local before_sum
  before_sum="$(sha256sum "${cfg}" | cut -d' ' -f1)"
  : >"${STUB_LOG}"
  if CFG="${cfg}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" \
      NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NO_SUCH_NVIDIA_CTK}" \
      PATH="${fail_bin}:${PATH_WITH_STUBS}" bash "${SCRIPT}"; then
    echo "FAIL ${label}: script exited 0 even though ${failing_cmd} was made to fail -- it must fail closed"
    failures=$((failures + 1))
  else
    echo "PASS ${label}: script exited non-zero when ${failing_cmd} failed"
  fi
  local after_sum
  after_sum="$(sha256sum "${cfg}" | cut -d' ' -f1)"
  if [[ "${before_sum}" == "${after_sum}" ]]; then
    echo "PASS ${label}: ${cfg} is byte-identical to before the run -- the atomic mv guarantee held even though ${failing_cmd} failed"
  else
    echo "FAIL ${label}: ${cfg} changed even though ${failing_cmd} failed -- the atomic mv guarantee did not hold"
    failures=$((failures + 1))
  fi
  if [[ "$(stub_call_count 'shutdown\|poweroff')" -ge 1 ]]; then
    echo "PASS ${label}: fail_closed invoked shutdown or poweroff"
  else
    echo "FAIL ${label}: fail_closed did not invoke shutdown or poweroff -- the ERR trap may not have reached fail_closed at all when ${failing_cmd} failed"
    failures=$((failures + 1))
  fi
  if [[ "$(stub_call_count 'systemctl mask kubelet')" -ge 1 ]]; then
    echo "PASS ${label}: fail_closed masked kubelet"
  else
    echo "FAIL ${label}: fail_closed did not mask kubelet when ${failing_cmd} failed"
    failures=$((failures + 1))
  fi
}

# Scenario 7: mktemp fails -- the very first step of staging, before
# anything is copied from CFG at all.
MKTEMP_FAIL_BIN="${WORK_DIR}/fail-mktemp-bin"
mkdir -p "${MKTEMP_FAIL_BIN}"
cat >"${MKTEMP_FAIL_BIN}/mktemp" <<'EOF'
#!/bin/bash
exit 1
EOF
chmod +x "${MKTEMP_FAIL_BIN}/mktemp"
run_failing_cmd_scenario "mktemp-fails" "mktemp" "${MKTEMP_FAIL_BIN}"

# Scenario 8: awk fails -- inside set_bool()'s rewrite-in-place branch
# (active.toml's own keys are already active, so both set_bool() calls
# take that branch).
AWK_FAIL_BIN="${WORK_DIR}/fail-awk-bin"
mkdir -p "${AWK_FAIL_BIN}"
cat >"${AWK_FAIL_BIN}/awk" <<'EOF'
#!/bin/bash
exit 1
EOF
chmod +x "${AWK_FAIL_BIN}/awk"
run_failing_cmd_scenario "awk-fails" "awk" "${AWK_FAIL_BIN}"

# Scenario 9: the final mv (the one atomic rename onto the real CFG path)
# fails. Only that one invocation fails -- every other mv (set_bool()'s
# own HEAD_FILE.new rename) delegates to the real binary -- so this
# isolates the specific, explicitly-guarded "final mv ... failed" path
# from set_bool()'s own internal rename, rather than both failing
# together the moment any mv fails.
MV_FAIL_BIN="${WORK_DIR}/fail-mv-bin"
mkdir -p "${MV_FAIL_BIN}"
REAL_MV="$(command -v mv)"
CFG9="${WORK_DIR}/mv-fails.toml"
cat >"${MV_FAIL_BIN}/mv" <<EOF
#!/bin/bash
if [[ "\${@: -1}" == "${CFG9}" ]]; then
  exit 1
fi
exec "${REAL_MV}" "\$@"
EOF
chmod +x "${MV_FAIL_BIN}/mv"
cp "${FIXTURES}/active.toml" "${CFG9}"
BEFORE_SUM_9="$(sha256sum "${CFG9}" | cut -d' ' -f1)"
: >"${STUB_LOG}"
if CFG="${CFG9}" NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR="${SYS_PCI_EMPTY}" \
    NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD="${NO_SUCH_NVIDIA_CTK}" \
    PATH="${MV_FAIL_BIN}:${PATH_WITH_STUBS}" bash "${SCRIPT}" 2>"${WORK_DIR}/mv-fails.err"; then
  echo "FAIL mv-fails: script exited 0 even though the final mv onto CFG was made to fail"
  failures=$((failures + 1))
else
  echo "PASS mv-fails: script exited non-zero when the final mv onto CFG failed"
fi
if grep -q "final mv of the edited config over .* failed" "${WORK_DIR}/mv-fails.err"; then
  echo "PASS mv-fails: fail_closed's own explicit 'final mv ... failed' message fired (the final-mv guard, not just the generic ERR trap)"
else
  echo "FAIL mv-fails: the explicit 'final mv ... failed' message did not appear -- got: $(cat "${WORK_DIR}/mv-fails.err")"
  failures=$((failures + 1))
fi
AFTER_SUM_9="$(sha256sum "${CFG9}" | cut -d' ' -f1)"
if [[ "${BEFORE_SUM_9}" == "${AFTER_SUM_9}" ]]; then
  echo "PASS mv-fails: ${CFG9} is byte-identical to before the run"
else
  echo "FAIL mv-fails: ${CFG9} changed even though the final mv failed"
  failures=$((failures + 1))
fi
if [[ "$(stub_call_count 'shutdown\|poweroff')" -ge 1 && "$(stub_call_count 'systemctl mask kubelet')" -ge 1 ]]; then
  echo "PASS mv-fails: fail_closed masked kubelet and invoked shutdown/poweroff"
else
  echo "FAIL mv-fails: fail_closed did not both mask kubelet and invoke shutdown/poweroff"
  failures=$((failures + 1))
fi

# Scenario 10: the rename that set_bool() performs on its own
# (HEAD_FILE.new -> HEAD_FILE), not the top-level final mv onto CFG,
# fails, while awk itself still succeeds. This is the one failure mode
# that actually needs set -E (errtrace). When awk itself fails
# (Scenario 8), set_bool()'s return value already comes from a plain
# top-level "set_bool ..." statement, so plain set -e unwinds the
# script and reaches the ERR trap with no need for -E at all. Here awk
# succeeds and only the mv on the right-hand side of "&&" fails, still
# strictly inside set_bool(); bash only re-raises an ERR trap out of a
# function body for a failure like this one when -E is set. Without -E
# this scenario would still "exit non-zero" from plain set -e alone, so
# the exit-code assertion inside run_failing_cmd_scenario cannot tell
# the difference by itself -- it is the mask/shutdown call-count
# assertions below that catch fail_closed() never having run.
HEAD_MV_FAIL_BIN="${WORK_DIR}/fail-head-mv-bin"
mkdir -p "${HEAD_MV_FAIL_BIN}"
cat >"${HEAD_MV_FAIL_BIN}/mv" <<EOF
#!/bin/bash
if [[ "\${@: -1}" == *.head ]]; then
  exit 1
fi
exec "${REAL_MV}" "\$@"
EOF
chmod +x "${HEAD_MV_FAIL_BIN}/mv"
run_failing_cmd_scenario "head-rename-fails" "mv (set_bool's own HEAD_FILE.new -> HEAD_FILE rename)" "${HEAD_MV_FAIL_BIN}"

if [[ "${failures}" -eq 0 ]]; then
  echo "=== check_nvidia_toolkit_config.sh: ALL PASS ==="
  exit 0
else
  echo "=== check_nvidia_toolkit_config.sh: ${failures} FAILURE(S) ==="
  exit 1
fi
