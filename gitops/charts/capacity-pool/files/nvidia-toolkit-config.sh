#!/bin/bash
# issue #162: close the NVIDIA GPU-visibility leak in
# /etc/nvidia-container-runtime/config.toml at node boot, before kubelet or
# containerd ever start -- checked on a real g4dn.xlarge node, not assumed
# (see this chart's own README "NVIDIA GPU visibility leak" section): at
# the moment a plain-bash spec.userData script like this one runs, both
# `systemctl is-active containerd` and `...kubelet` report "inactive" with
# an empty ActiveEnterTimestamp, so no container can exist and no Pod can
# be scheduled on this node before this script has already finished.
# Embedded into EC2NodeClass.spec.userData by templates/ec2nodeclass.yaml's
# own {{ .Files.Get }} call, with every full-line comment stripped at
# render time (see below) -- this file is still the one copy of the
# logic; the rendered userData is not a second, hand re-typed copy.
#
# Rendered, every full-line comment stripped, into the userData of the
# "-nvfixed" EC2NodeClass object templates/ec2nodeclass.yaml renders for
# a device-plugin-method pool (templates/_helpers.tpl's own
# capacity-pool.nvidia162) on an amiFamily this chart has verified this
# script for, regardless of that pool's own resolved
# accelerator.nvidiaVisibility; what the resolved value actually changes
# is only which of the two EC2NodeClass objects the pool's own
# NodePool.spec.template.spec.nodeClassRef points at. A CPU, Neuron, or
# DRA-method pool gets no userData from this chart at all, so it cannot
# drift or have running jobs evicted because of a later edit to this
# script; on a supported amiFamily, a device-plugin-method pool that
# opts out with nvidiaVisibility: legacy still has this script rendered
# into its own "-nvfixed" object, just not referenced by its NodePool
# today -- on an amiFamily this chart has not verified this script for,
# that object (and this script) does not render at all for a pool that
# opts out.
# The file-existence check below is a second, independent guard for an
# opted-in pool whose own node turns out not to have the toolkit
# installed; nvidia_capable() additionally fails this node's own boot
# if the config file is missing but the node otherwise looks
# NVIDIA-capable, rather than quietly treating a moved or missing
# config path as "nothing to do".
#
# Not applied to a DRA-method pool: DRA nodes install the same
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
# with long lspci output (more text for grep to match early), a risk a
# single-GPU instance's short lspci output would never surface. Reading
# /sys directly also removes the dependency on the lspci binary existing
# on PATH at all -- a second, independent false-negative path an
# `lspci | grep` approach would also be exposed to.
NVIDIA_PCI_VENDOR_ID="0x10de"
# Overridable only so the fixture test suite (check_nvidia_toolkit_config.sh)
# can point this at an empty directory and get a deterministic "not
# NVIDIA-capable" result on any host, including one that actually has an
# NVIDIA GPU -- never set on a real node, where the default
# /sys/bus/pci/devices is always what is read.
SYS_PCI_DEVICES_DIR="${NVIDIA_TOOLKIT_CONFIG_SYS_PCI_DEVICES_DIR:-/sys/bus/pci/devices}"
# Overridable for the same reason as SYS_PCI_DEVICES_DIR above: a real
# node always masks the literal path /etc/systemd/system/kubelet.service
# (the default), but the fixture test suite needs fail_closed()'s own
# mask-escalation branch to operate on a disposable scratch path instead
# of ever touching anything under the real test-running host's own
# /etc/systemd/system.
KUBELET_UNIT_PATH="${NVIDIA_TOOLKIT_CONFIG_KUBELET_UNIT_PATH:-/etc/systemd/system/kubelet.service}"
# Overridable for the same reason as SYS_PCI_DEVICES_DIR above: a real
# node always searches PATH for the literal name "nvidia-ctk" (the
# default), but the fixture test suite needs to force this check to
# "present" or "absent" independently of whatever the host actually
# running the test happens to have installed -- pointing this at an
# absolute path makes `command -v` check that exact path instead of
# searching PATH, so the suite can point it at its own stub's absolute
# path (present) or a path guaranteed not to exist (absent), including
# on a host that has a real nvidia-ctk on PATH.
NVIDIA_CTK_CMD="${NVIDIA_TOOLKIT_CONFIG_NVIDIA_CTK_CMD:-nvidia-ctk}"

nvidia_capable() {
    command -v "${NVIDIA_CTK_CMD}" >/dev/null 2>&1 && return 0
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
    #
    # Confirmed on real hardware: on the pinned AMI, kubelet.service is
    # installed as a real (non-symlink) file directly at
    # /etc/systemd/system/kubelet.service, not the usual
    # /usr/lib/systemd/system/ path an /etc override would shadow --
    # `systemctl mask kubelet` (this systemd version's `mask --force`
    # included) always refuses with "File ... already exists" here and
    # masks nothing. Escalate by hand to the same end state `mask` would
    # have reached (a symlink to /dev/null at that exact path) whenever
    # the plain command fails this way, and log clearly whether that
    # escalation itself succeeded -- it must never look like success if
    # it silently did nothing either. The `if cmd; then :; else ...; fi`
    # shape (rather than `if ! cmd; then`) is deliberate: with `!`, `$?`
    # inside the branch reports the negated status, not systemctl's own,
    # so an actual failure would always have printed "(exit 0)".
    if systemctl mask kubelet >/dev/null 2>&1; then
        :
    else
        mask_rc=$?
        echo "[nvidia-toolkit-config] WARNING: systemctl mask kubelet failed (exit ${mask_rc}) -- escalating to a direct /dev/null symlink over its real unit file" >&2
        if rm -f "${KUBELET_UNIT_PATH}" \
            && ln -s /dev/null "${KUBELET_UNIT_PATH}" \
            && systemctl daemon-reload >/dev/null 2>&1; then
            # `systemctl is-enabled` itself exits non-zero for a masked
            # unit (that is its own normal, documented behavior, not a
            # failure of this escalation) -- `|| true` on the assignment
            # keeps that expected non-zero status from tripping the ERR
            # trap above and re-entering fail_closed() a second time from
            # inside its own still-running call.
            mask_state="$(systemctl is-enabled kubelet 2>&1)" || true
            echo "[nvidia-toolkit-config] kubelet.service replaced with a direct /dev/null symlink; systemctl now reports: ${mask_state}" >&2
        else
            echo "[nvidia-toolkit-config] WARNING: the direct /dev/null symlink escalation itself failed -- kubelet is not guaranteed masked if shutdown also fails or the instance restarts" >&2
        fi
    fi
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
MERGED_FILE="${STAGE}.merged"
VERIFY_HEAD_FILE="${STAGE}.verify"
trap 'rm -f "${STAGE}" "${HEAD_FILE}" "${HEAD_FILE}.new" "${TAIL_FILE}" "${MERGED_FILE}" "${VERIFY_HEAD_FILE}"' EXIT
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

cat "${HEAD_FILE}" "${TAIL_FILE}" >"${MERGED_FILE}" || fail_closed "could not reassemble the edited config"
chmod --reference="${CFG}" "${MERGED_FILE}" 2>/dev/null || chmod 0644 "${MERGED_FILE}"
mv "${MERGED_FILE}" "${CFG}" || fail_closed "final mv of the edited config over ${CFG} failed"

# Read CFG back and re-split it the same way set_bool() does, so this
# check can only be satisfied by a top-level occurrence -- not one that
# happens to live inside a later [table], which the pre-edit staged check
# above already ruled out but a filesystem-level surprise during mv (for
# example a different inode re-appearing with old content) would not.
# Written to a real file (VERIFY_HEAD_FILE), never piped out of a shell
# variable: `printf '%s\n' "${VAR}" | grep -q ...` is a SIGPIPE hazard
# under `pipefail` -- grep -q can close its stdin as soon as it finds a
# match, and a still-writing printf on the other end of that pipe can be
# killed by the resulting SIGPIPE, which pipefail then reports as the
# whole pipeline having failed. That would reach the ERR trap below and
# call fail_closed on a successful edit, for no reason related to the
# edit itself. Grepping a file directly has no pipe for that signal to
# travel across.
VERIFY_HEADER_LINE="$(grep -nE '^[[:space:]]*\[' "${CFG}" | head -1 | cut -d: -f1 || true)"
if [ -n "${VERIFY_HEADER_LINE}" ]; then
    head -n "$((VERIFY_HEADER_LINE - 1))" "${CFG}" >"${VERIFY_HEAD_FILE}"
else
    cp "${CFG}" "${VERIFY_HEAD_FILE}"
fi
if ! grep -qE '^[[:space:]]*accept-nvidia-visible-devices-envvar-when-unprivileged[[:space:]]*=[[:space:]]*false[[:space:]]*$' "${VERIFY_HEAD_FILE}" \
        || ! grep -qE '^[[:space:]]*accept-nvidia-visible-devices-as-volume-mounts[[:space:]]*=[[:space:]]*true[[:space:]]*$' "${VERIFY_HEAD_FILE}"; then
    fail_closed "verification failed: both keys are not active with the required values in the top-level region of ${CFG} after the edit"
fi

echo "[nvidia-toolkit-config] ${CFG} now reads:"
grep -nE '^[[:space:]]*(accept-nvidia-visible-devices-envvar-when-unprivileged|accept-nvidia-visible-devices-as-volume-mounts)[[:space:]]*=' "${VERIFY_HEAD_FILE}"
