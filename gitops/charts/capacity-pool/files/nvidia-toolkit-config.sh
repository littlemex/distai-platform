#!/bin/bash
# issue #162: close the NVIDIA GPU-visibility leak in
# /etc/nvidia-container-runtime/config.toml at node boot, before kubelet or
# containerd ever start -- checked on a real g4dn.xlarge node, not assumed
# (see this chart's own README "NVIDIA GPU visibility leak" section): at
# the moment a plain-bash spec.userData script like this one runs, both
# `systemctl is-active containerd` and `...kubelet` report "inactive" with
# an empty ActiveEnterTimestamp, so no container can exist and no Pod can
# be scheduled on this node before this script has already finished.
# Embedded verbatim into EC2NodeClass.spec.userData by
# templates/ec2nodeclass.yaml's own {{ .Files.Get }} call -- this file is
# the one copy of the logic; the rendered userData is not a second, hand
# re-typed copy.
#
# Rendered only into a pool's own EC2NodeClass.spec.userData when that
# pool's own effective accelerator.nvidiaVisibility resolves to "fixed"
# (templates/ec2nodeclass.yaml and _helpers.tpl's own
# capacity-pool.nvidiaVisibility) -- not every pool this chart renders: a
# CPU, Neuron, DRA-method, or opted-out device-plugin pool gets no userData
# from this chart at all, so it cannot drift or have running jobs evicted
# because of a later edit to this script.
# The file-existence check below is a second, independent guard for an
# opted-in pool whose own node turns out not to have the toolkit
# installed; nvidia_capable() additionally fails this node's own boot
# if the config file is missing but the node otherwise looks
# NVIDIA-capable, rather than quietly treating a moved or missing
# config path as "nothing to do".
#
# Not applied to a DRA-method pool in this PR: DRA nodes install the same
# nvidia-container-toolkit package, and that toolkit's own prestart hook
# does not distinguish DRA-allocated devices from device-plugin-allocated
# ones -- it only looks at whether the container itself is "privileged"
# under its own definition. An unprivileged container's
# NVIDIA_VISIBLE_DEVICES=all is read through the same legacy envvar path
# this script disables, so a DRA node is likely still exposed to the same
# leak this script closes here -- untested on a real DRA node, left for a
# follow-up Issue, not assumed safe by omission.
#
# Fails closed, not open: if this node looks NVIDIA-capable but the config
# file is missing, or the edit below cannot be verified to have taken
# effect afterward, this script masks kubelet and shuts the instance down
# rather than let it join the cluster in an unverified state. A userData
# script's own failure does not, by itself, stop kubelet from starting on
# this platform's AMI (cloud-init logs a failed user-data script and
# continues the rest of boot) -- masking kubelet and shutting the instance
# down are this script's own, explicit enforcement of "never joins at
# all", not a property of userData failure on its own. kubelet is masked
# BEFORE the shutdown attempt, not after: if shutdown itself fails, or the
# instance is restarted by something outside this script's control instead
# of actually powering off, kubelet still cannot start and join the
# cluster in an unverified state.
#
# set -E (errtrace): the ERR trap below is not inherited into a function
# call, a subshell, or a command substitution unless this is set -- without
# it, a failure inside set_bool() (for example mv failing on a full disk)
# would exit this script under plain set -e without ever running
# fail_closed, silently leaving kubelet free to start anyway.
set -Eeuo pipefail

CFG="${CFG:-/etc/nvidia-container-runtime/config.toml}"

# NVIDIA's PCI vendor ID, read directly from /sys -- not `lspci | grep`.
# lspci piped into `grep -q` is a SIGPIPE hazard under pipefail: grep -q
# exits as soon as it finds a match, which can send SIGPIPE to a
# still-writing lspci; with pipefail set, that SIGPIPE-killed lspci makes
# the whole pipeline register as "failed", which this script would
# otherwise read as "lspci itself failed" and fall through to "not
# NVIDIA-capable" -- a false negative most likely on a multi-GPU instance
# with long lspci output (more text for grep to match early), and one this
# script's own earlier g4dn.xlarge test (one GPU, short output) would
# never have triggered or caught. Reading /sys directly also removes the
# dependency on the lspci binary existing on PATH at all -- a second,
# independent false-negative path the pipe version also fell into.
NVIDIA_PCI_VENDOR_ID="0x10de"
# Overridable only so the fixture test suite (check_nvidia_toolkit_config.sh)
# can point this at an empty directory and get a deterministic "not
# NVIDIA-capable" result on any host, including one that actually has an
# NVIDIA GPU -- never set on a real node, where the default
# /sys/bus/pci/devices is always what is read.
SYS_PCI_DEVICES_DIR="${NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR:-/sys/bus/pci/devices}"

nvidia_capable() {
    command -v nvidia-ctk >/dev/null 2>&1 && return 0
    local vendor_file vendor
    for vendor_file in "${SYS_PCI_DEVICES_DIR}"/*/vendor; do
        [ -e "${vendor_file}" ] || continue
        vendor="$(cat "${vendor_file}" 2>/dev/null || true)"
        if [ "${vendor}" = "${NVIDIA_PCI_VENDOR_ID}" ]; then
            return 0
        fi
    done
    return 1
}

fail_closed() {
    echo "[nvidia-toolkit-config] FATAL: $1 -- this node must not join with an unverified GPU-visibility setting" >&2
    # Mask kubelet first, before attempting shutdown: even if shutdown
    # fails, is delayed, or the instance comes back up instead of powering
    # off, kubelet still cannot start and join the cluster in an
    # unverified state. systemctl mask (not just stop) also survives any
    # later `systemctl start kubelet` that does not first unmask it.
    systemctl mask kubelet >/dev/null 2>&1 || true
    shutdown -h now >/dev/null 2>&1 || poweroff >/dev/null 2>&1 || true
    exit 1
}

# Any command that fails without being explicitly checked below (not only
# the ones this script anticipates) still reaches fail_closed, not a bare
# `set -e` exit that would leave kubelet free to start anyway. Requires
# set -E above to also fire inside set_bool() and nvidia_capable().
trap 'fail_closed "unexpected failure at line ${LINENO}"' ERR

if [ ! -f "${CFG}" ]; then
    if nvidia_capable; then
        fail_closed "${CFG} does not exist, but this node looks NVIDIA-capable (nvidia-ctk present, or an NVIDIA PCI device at vendor ${NVIDIA_PCI_VENDOR_ID})"
    fi
    echo "[nvidia-toolkit-config] ${CFG} does not exist on this node -- not an NVIDIA node, or the toolkit is not installed here -- nothing to do" >&2
    exit 0
fi

# Everything happens on one staging copy, never on CFG itself, until the
# single atomic rename at the end: any container-create that races this
# script's own run sees either the fully old or the fully new file, never
# a half-applied one. Mode is copied from CFG at every stage so the final
# file is never left with mktemp's own default (more restrictive) mode.
STAGE="$(mktemp "${CFG}.XXXXXX")" || fail_closed "mktemp failed while staging ${CFG}"
HEAD_FILE="${STAGE}.head"
TAIL_FILE="${STAGE}.tail"
trap 'rm -f "${STAGE}" "${HEAD_FILE}" "${HEAD_FILE}.new" "${TAIL_FILE}"' EXIT
cp -p "${CFG}" "${STAGE}" || fail_closed "cp -p ${CFG} failed while staging the edit"

# Top-level keys only, never a key that happens to also exist inside a
# [table]: everything before the first table header (allowing leading
# whitespace on the header line) is the top-level region this script may
# edit; everything from there on is copied through untouched.
FIRST_HEADER_LINE="$(grep -nE '^[[:space:]]*\[' "${STAGE}" | head -1 | cut -d: -f1 || true)"
if [ -n "${FIRST_HEADER_LINE}" ]; then
    head -n "$((FIRST_HEADER_LINE - 1))" "${STAGE}" >"${HEAD_FILE}"
    tail -n "+${FIRST_HEADER_LINE}" "${STAGE}" >"${TAIL_FILE}"
else
    cp "${STAGE}" "${HEAD_FILE}"
    : >"${TAIL_FILE}"
fi

set_bool() {
    key="$1"
    val="$2"
    if grep -qE "^[[:space:]]*${key}[[:space:]]*=" "${HEAD_FILE}"; then
        # One or more active top-level occurrences: set the first to val,
        # drop every other active or commented duplicate of this same key
        # so the file never ends up with it twice (a second active line
        # would make the TOML invalid; a leftover commented one is just
        # confusing).
        awk -v k="${key}" -v v="${val}" '
            $0 ~ "^[[:space:]]*" k "[[:space:]]*=" { if (!done) { print k " = " v; done = 1 }; next }
            $0 ~ "^[[:space:]]*#[[:space:]]*" k "[[:space:]]*=" { next }
            { print }
        ' "${HEAD_FILE}" >"${HEAD_FILE}.new" && mv "${HEAD_FILE}.new" "${HEAD_FILE}"
    elif grep -qE "^[[:space:]]*#[[:space:]]*${key}[[:space:]]*=" "${HEAD_FILE}"; then
        # No active occurrence; one or more commented placeholders (this is
        # the real shape on this platform's own AMI today, confirmed on a
        # real node): activate the first at its own existing, correct
        # table position, drop any further commented duplicate.
        awk -v k="${key}" -v v="${val}" '
            $0 ~ "^[[:space:]]*#[[:space:]]*" k "[[:space:]]*=" { if (!done) { print k " = " v; done = 1 }; next }
            { print }
        ' "${HEAD_FILE}" >"${HEAD_FILE}.new" && mv "${HEAD_FILE}.new" "${HEAD_FILE}"
    else
        # Neither form exists at the top level (whether or not the key
        # exists inside a later [table] -- that occurrence is not this
        # key, and is left alone): append as a new top-level key, which is
        # always safe here because HEAD_FILE never contains a [table]
        # header by construction.
        printf '%s = %s\n' "${key}" "${val}" >>"${HEAD_FILE}"
    fi
}

set_bool accept-nvidia-visible-devices-envvar-when-unprivileged false
set_bool accept-nvidia-visible-devices-as-volume-mounts true

# Verify the staged top-level region before it is ever written over CFG:
# if this does not already hold both required keys in memory, nothing has
# touched the real file yet.
if ! grep -qE '^[[:space:]]*accept-nvidia-visible-devices-envvar-when-unprivileged[[:space:]]*=[[:space:]]*false[[:space:]]*$' "${HEAD_FILE}" \
        || ! grep -qE '^[[:space:]]*accept-nvidia-visible-devices-as-volume-mounts[[:space:]]*=[[:space:]]*true[[:space:]]*$' "${HEAD_FILE}"; then
    fail_closed "staged edit is missing one or both required keys before it was ever written to ${CFG}"
fi

cat "${HEAD_FILE}" "${TAIL_FILE}" >"${STAGE}.merged" || fail_closed "could not reassemble the edited config"
chmod --reference="${CFG}" "${STAGE}.merged" 2>/dev/null || chmod 0644 "${STAGE}.merged"
mv "${STAGE}.merged" "${CFG}" || fail_closed "final mv of the edited config over ${CFG} failed"

# Read CFG back and re-split it the same way set_bool() does, so this
# check can only be satisfied by a top-level occurrence -- not one that
# happens to live inside a later [table], which the pre-edit staged check
# above already ruled out but a filesystem-level surprise during mv (for
# example a different inode re-appearing with old content) would not.
VERIFY_HEADER_LINE="$(grep -nE '^[[:space:]]*\[' "${CFG}" | head -1 | cut -d: -f1 || true)"
if [ -n "${VERIFY_HEADER_LINE}" ]; then
    VERIFY_HEAD="$(head -n "$((VERIFY_HEADER_LINE - 1))" "${CFG}")"
else
    VERIFY_HEAD="$(cat "${CFG}")"
fi
if ! printf '%s\n' "${VERIFY_HEAD}" | grep -qE '^[[:space:]]*accept-nvidia-visible-devices-envvar-when-unprivileged[[:space:]]*=[[:space:]]*false[[:space:]]*$' \
        || ! printf '%s\n' "${VERIFY_HEAD}" | grep -qE '^[[:space:]]*accept-nvidia-visible-devices-as-volume-mounts[[:space:]]*=[[:space:]]*true[[:space:]]*$'; then
    fail_closed "verification failed: both keys are not active with the required values in the top-level region of ${CFG} after the edit"
fi

echo "[nvidia-toolkit-config] ${CFG} now reads:"
printf '%s\n' "${VERIFY_HEAD}" | grep -nE '^[[:space:]]*(accept-nvidia-visible-devices-envvar-when-unprivileged|accept-nvidia-visible-devices-as-volume-mounts)[[:space:]]*='
