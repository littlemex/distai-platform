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
# pool's own values set accelerator.nvidiaToolkitConfig: true
# (templates/ec2nodeclass.yaml) -- today the two real NVIDIA
# device-plugin cells (gitops/cells/dp-a19-gpu-r3,
# gitops/cells/dp-34-jobset-r1), not every pool this chart renders: a
# CPU, Neuron or DRA-method pool that never opts in gets no userData
# from this chart at all, so it cannot drift or have running jobs
# evicted because of a later edit to this script.
# The file-existence check below is a second, independent guard for an
# opted-in pool whose own node turns out not to have the toolkit
# installed; nvidia_capable() additionally fails this node's own boot
# if the config file is missing but the node otherwise looks
# NVIDIA-capable, rather than quietly treating a moved or missing
# config path as "nothing to do".
#
# Not applied to a DRA-method pool in this PR: the DRA GPU driver's own
# CDI allocation path does not read the two keys this script sets, so
# there is no known mechanism for this edit to help a DRA node, and no
# real-hardware test has looked for a different leak there -- left for
# a follow-up that can actually test a DRA-method node.
#
# Fails closed, not open: if this node looks NVIDIA-capable but the config
# file is missing, or the edit below cannot be verified to have taken
# effect afterward, this script shuts the instance down rather than let it
# join the cluster in an unverified state. A userData script's own failure
# does not, by itself, stop kubelet from starting on this platform's AMI
# (cloud-init logs a failed user-data script and continues the rest of
# boot) -- shutting the instance down is this script's own, explicit
# enforcement of "never joins at all", not a property of userData failure
# on its own.
set -euo pipefail

CFG="${CFG:-/etc/nvidia-container-runtime/config.toml}"

nvidia_capable() {
    command -v nvidia-ctk >/dev/null 2>&1 && return 0
    command -v lspci >/dev/null 2>&1 && lspci 2>/dev/null | grep -qi nvidia && return 0
    return 1
}

fail_closed() {
    echo "[nvidia-toolkit-config] FATAL: $1 -- this node must not join with an unverified GPU-visibility setting" >&2
    shutdown -h now >/dev/null 2>&1 || poweroff >/dev/null 2>&1 || true
    exit 1
}

# Any command that fails without being explicitly checked below (not only
# the ones this script anticipates) still reaches fail_closed, not a bare
# `set -e` exit that would leave kubelet free to start anyway.
trap 'fail_closed "unexpected failure at line ${LINENO}"' ERR

if [ ! -f "${CFG}" ]; then
    if nvidia_capable; then
        fail_closed "${CFG} does not exist, but this node looks NVIDIA-capable (nvidia-ctk or an NVIDIA PCI device is present)"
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

cat "${HEAD_FILE}" "${TAIL_FILE}" >"${STAGE}.merged" || fail_closed "could not reassemble the edited config"
chmod --reference="${CFG}" "${STAGE}.merged" 2>/dev/null || chmod 0644 "${STAGE}.merged"
mv "${STAGE}.merged" "${CFG}" || fail_closed "final mv of the edited config over ${CFG} failed"

if ! grep -qE '^[[:space:]]*accept-nvidia-visible-devices-envvar-when-unprivileged[[:space:]]*=[[:space:]]*false[[:space:]]*$' "${CFG}" \
        || ! grep -qE '^[[:space:]]*accept-nvidia-visible-devices-as-volume-mounts[[:space:]]*=[[:space:]]*true[[:space:]]*$' "${CFG}"; then
    fail_closed "verification failed: both keys are not active with the required values in ${CFG} after the edit"
fi

echo "[nvidia-toolkit-config] ${CFG} now reads:"
grep -nE '^[[:space:]]*(accept-nvidia-visible-devices-envvar-when-unprivileged|accept-nvidia-visible-devices-as-volume-mounts)[[:space:]]*=' "${CFG}"
