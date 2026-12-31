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
# Runs unconditionally, on every EC2NodeClass this chart renders, for every
# pool -- not only pools that opted into the NVIDIA device-plugin method.
# The guard below, not a nodeSelector or a method label, is the entire
# scoping mechanism: a node that never installed nvidia-container-toolkit
# at all (the file does not exist) is always a no-op, and a node that did
# install it gets the same two settings regardless of whether that node
# uses the device-plugin method or the DRA method (gitops/addons/
# accel-nvidia-dra/addon.yaml) -- both run the identical toolkit package
# from the identical AMI base; disabling the legacy envvar-acceptance path
# has no effect on DRA's own CDI-based allocation path, which never reads
# that envvar in the first place.
set -euo pipefail

CFG="${CFG:-/etc/nvidia-container-runtime/config.toml}"

if [ ! -f "${CFG}" ]; then
    echo "[nvidia-toolkit-config] ${CFG} does not exist on this node -- not an NVIDIA node, or the toolkit is not installed here -- nothing to do" >&2
    exit 0
fi

# Everything happens on one staging copy, never on CFG itself, until the
# single atomic rename at the end: any container-create that races this
# script's own run sees either the fully old or the fully new file, never
# a half-applied one (review finding 13).
STAGE="$(mktemp "${CFG}.XXXXXX")"
cp -p "${CFG}" "${STAGE}"

set_bool() {
    key="$1"
    val="$2"
    if grep -qE "^[[:space:]]*${key}[[:space:]]*=" "${STAGE}"; then
        # Active key already present: set its value, wherever it is.
        sed -i -E "s|^[[:space:]]*${key}[[:space:]]*=.*|${key} = ${val}|" "${STAGE}"
    elif grep -qE "^[[:space:]]*#[[:space:]]*${key}[[:space:]]*=" "${STAGE}"; then
        # Commented placeholder present (this is the real shape on this
        # platform's own AMI today, confirmed in DESIGN-162.md): uncomment
        # and set it in place, at its own existing, correct table position.
        sed -i -E "s|^[[:space:]]*#[[:space:]]*${key}[[:space:]]*=.*|${key} = ${val}|" "${STAGE}"
    else
        # Neither form exists: insert as a new top-level key, before the
        # file's first [table] header. Never append to end-of-file, which
        # would land the line inside the LAST table if the file has one --
        # this platform's own real config.toml does (review finding 6).
        AWK_TMP="$(mktemp "${STAGE}.XXXXXX")"
        awk -v k="${key}" -v v="${val}" '
            !ins && /^\[/ { print k " = " v; ins = 1 }
            { print }
            END { if (!ins) print k " = " v }
        ' "${STAGE}" >"${AWK_TMP}"
        mv "${AWK_TMP}" "${STAGE}"
    fi
}

set_bool accept-nvidia-visible-devices-envvar-when-unprivileged false
set_bool accept-nvidia-visible-devices-as-volume-mounts true

mv "${STAGE}" "${CFG}"

echo "[nvidia-toolkit-config] ${CFG} now reads:"
grep -nE "^(accept-nvidia-visible-devices-envvar-when-unprivileged|accept-nvidia-visible-devices-as-volume-mounts)[[:space:]]*=" "${CFG}" || true
