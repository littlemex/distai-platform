# accel-nvidia-toolkit-config

Closes [issue #162](https://github.com/littlemex/distai-platform/issues/162):
on a node using the NVIDIA device-plugin method, a Pod that requests zero
`nvidia.com/gpu` still gets every GPU device node on the host injected
into its container, when the container's own image sets
`NVIDIA_VISIBLE_DEVICES` itself. Every image built `FROM` an
`nvidia/cuda` base carries `NVIDIA_VISIBLE_DEVICES=all` in its own image
config, so this is not a rare or adversarial image: it is the default for
most GPU-framework images (the issue's own reproduction used
`lmsysorg/sglang:dev`).

## Root cause

The issue's own follow-up comment pinned this down outside Kubernetes
first, with Docker and `nvidia-container-toolkit` 1.20.3: the runtime's
own `accept-nvidia-visible-devices-envvar-when-unprivileged` setting
defaults to `true`
([`api/config/v1/config.go`](https://github.com/NVIDIA/nvidia-container-toolkit/blob/v1.20.3/api/config/v1/config.go#L95),
tag `v1.20.3`, confirmed 2026-12-31 against the same version the issue's
own repro used), so **any** unprivileged container's own
`NVIDIA_VISIBLE_DEVICES` is honored by the NVIDIA Container Runtime --
independent of whether that container ever went through Kubernetes'
`nvidia.com/gpu` device-plugin allocation at all. This is a node-level
container-runtime setting, not a Kubernetes resource-accounting bug: the
device plugin's own `nvidia.com/gpu` count was correct the whole time.

## The fix: two settings, not one, and they must travel together

NVIDIA's own `nvidia-container-toolkit` documents the mitigation as three
settings together
([`config.toml` reference](https://github.com/NVIDIA/nvidia-container-toolkit/blob/v1.20.3/api/config/v1/toml.go#L252-L253),
tag `v1.20.3`; the plugin-side option is documented in the
[`k8s-device-plugin` README](https://github.com/NVIDIA/k8s-device-plugin/blob/v0.20.2/README.md#configuration-option-details),
tag `v0.20.2`, the version `gitops/addons/accel-nvidia-device-plugin/addon.yaml`
already pins):

| Setting | Where it lives | New value | Why |
| --- | --- | --- | --- |
| `accept-nvidia-visible-devices-envvar-when-unprivileged` | node, `/etc/nvidia-container-runtime/config.toml` | `false` (default `true`) | Stops the runtime from trusting an image-set `NVIDIA_VISIBLE_DEVICES` from a container that never went through Kubernetes' own device-plugin allocation. This is the one setting that actually closes the leak. |
| `accept-nvidia-visible-devices-as-volume-mounts` | node, same file | `true` (default `false`) | Without this, disabling the envvar path above also breaks every **legitimate** GPU allocation: the device plugin's own injection (below) switches to passing the device list as volume mounts, and the runtime must be told to honor that form. |
| `deviceListStrategy` | device plugin's own config (`gitops/addons/accel-nvidia-device-plugin/addon.yaml`'s `values.config.map`) | `volume-mounts` (default `envvar`) | The device plugin itself must stop advertising an allocated Pod's GPUs through `NVIDIA_VISIBLE_DEVICES` too, for the same reason: with the runtime no longer honoring that env var from any unprivileged container, the plugin's own env-var-based advertisement would also go unhonored, and a Pod that correctly requested `nvidia.com/gpu: 1` would get nothing. |

These three settings are deployed in the same wave (`accelerators`) so
they always land together -- shipping the device-plugin change in
`accel-nvidia-device-plugin/addon.yaml` without this chart, or vice
versa, would break every real GPU allocation on an affected node, not
merely leave the leak open.

## Why a DaemonSet, not an `EC2NodeClass.spec.userData` boot script

Patching `config.toml` at node boot (Karpenter's `EC2NodeClass.spec.userData`,
merged into the AL2023 AMI's own `nodeadm` bootstrap -- see
[Karpenter's `NodeClasses` doc](https://github.com/aws/karpenter-provider-aws/blob/v1.15.2/website/content/en/docs/concepts/nodeclasses.md#al2023),
the pinned Karpenter version this platform's `karpenter`/`karpenter-crd`
add-ons already use) was considered and rejected for this PR: it would
be race-free (the file is correct before kubelet ever registers the
node, closing the one window a DaemonSet-based fix leaves open -- see
"Known gap" below), but `EC2NodeClass` is shared by every pool on a
cell that targets it (`gitops/charts/capacity-pool`'s own
`amiFamily`/`userData` fields are not per-accelerator-method), so a
`userData` script belongs to the EC2NodeClass as a whole, not to "nodes
using the device-plugin method" -- the one population this fix must
apply to and no other (a Neuron-only or CPU-only pool sharing the same
EC2NodeClass has no `nvidia-container-runtime` to patch at all). Scoping
this fix the same way every other accelerator add-on already scopes
itself -- a DaemonSet selected by `distai.dev/nvidia-gpu-method:
device-plugin`, the exact label `accel-nvidia-device-plugin` and
`accel-efa-device-plugin-nvidia` already select by (`gitops/README.md`'s
own "Accelerators" section) -- keeps the fix out of `EC2NodeClass`
entirely and out of every pool that is not NVIDIA device-plugin GPU.

## Why `busybox`, not `nvidia-ctk`

NVIDIA's own CLI for this exact edit is `nvidia-ctk config --in-place
--set <key>=<value>`
([`cmd/nvidia-ctk/config/config.go`](https://github.com/NVIDIA/nvidia-container-toolkit/blob/v1.20.3/cmd/nvidia-ctk/config/config.go#L73-L96),
tag `v1.20.3`) and was the first choice. It was rejected because no
NVIDIA-published image ships that binary on its own: the only
NVIDIA-published image for this purpose,
`nvcr.io/nvidia/k8s/container-toolkit` (the image GPU Operator's own
`toolkit` component uses, `deployments/gpu-operator/values.yaml`'s own
`toolkit.repository`/`.image`, tag `v26.7.3`), ships only
`nvidia-ctk-installer` (confirmed 2026-12-31 by reading that image's own
container config: `Entrypoint: ["/work/nvidia-ctk-installer"]`, no
`nvidia-ctk` binary in `/work`) -- a full driven (re)install of the
toolkit itself, not a narrow two-key edit, and a much larger and riskier
surface to run against a node whose toolkit this platform's own AMI
already installed and configured. This platform does not run GPU
Operator at all (section 11 of the maintainer's own operating notes:
"GPU Operator is unnecessary (the AMI's own driver and individual chart
suffice)"), so adopting its toolkit-installer image here would be a step
backward from that decision, not a narrow fix. `busybox` edits exactly
two well-known, flat boolean keys with `grep`/`sed` (no TOML parser
needed for that shape) and is the same base image NVIDIA's own
`nvidia-container-toolkit` repository already vendors for its shell
layer (see `values.yaml`'s own comment for the exact Dockerfile line).

## Known gap: a short race window, same shape as every device-plugin add-on

This chart gives the same guarantee `accel-nvidia-device-plugin` itself
already gives, no stronger: a Pod on this node is guaranteed the fix only
once `vigil-controller` has removed `distai.dev/startup-not-ready`,
which happens once this DaemonSet's own Pod (selected by the same
`distai.dev/nvidia-gpu-method: device-plugin` label, auto-discovered by
`vigil-controller`'s own scheduling-predicate match, `gitops/addons/
vigil-controller/addon.yaml`'s own comment) reaches `Ready: True`. A pool
that never sets `pool.startupTaints` for this key (the "Node readiness
(startupTaints)" section of `gitops/README.md` already documents this as
opt-in per pool) carries the same gap every other device-plugin add-on
already carries today, not a new one this PR introduces: a Pod can land
on the node before this DaemonSet's edit lands. `gitops/tests/
check_startup_taint_keys.py`'s own cross-check (vigil-controller's
configured taint key/effect against every device-plugin add-on's
tolerations) is scoped to the four existing device-plugin add-ons by its
own docstring and does not yet enumerate this fifth one; extending it is
left to a follow-up, not silently done here.

## The Neuron question

Checked, not assumed: no, `accel-neuron-device-plugin` (chart
`oci://public.ecr.aws/neuron/neuron-helm-chart:1.11.2`, see that add-on's
own `addon.yaml`) does not have this class of leak. Two things were
confirmed, the first by reading the chart's own rendered manifest, the
second on one real `inf2.xlarge` node:

- The device-plugin container (`public.ecr.aws/neuron/neuron-device-plugin`)
  renders with `allowPrivilegeEscalation: false`, `capabilities: {drop:
  [ALL]}`, no `privileged: true`, and no `runtimeClassName` -- there is no
  Neuron equivalent of `nvidia-container-runtime` registered as this
  cluster's (or any container's) OCI runtime. NVIDIA's leak exists because
  that runtime's own prestart hook reads `NVIDIA_VISIBLE_DEVICES` off
  every container it runs, regardless of whether kubelet's device-plugin
  `Allocate()` RPC was ever called for it. Nothing in this path reads any
  environment variable for Neuron: device access depends entirely on
  kubelet's own device-manager calling the plugin's `Allocate()`, which it
  only ever does for a container that actually requests
  `aws.amazon.com/neuron` (or `neuroncore`).
- On one disposable `inf2.xlarge` node (device plugin installed from the
  same pinned chart/version this add-on ships), a Pod requesting zero
  `aws.amazon.com/neuron` saw no `/dev/neuron*` or `/dev/infa*` device node
  at all (`ls -la /dev | grep -i neuron` -> nothing). A second Pod on the
  same node that correctly requested `aws.amazon.com/neuron: 1` did get
  `/dev/neuron0` (`crw-rw-rw-. 1 root root 243, 0 ... neuron0`), confirming
  the first result was correct gating, not a broken plugin. See the PR's
  own Test Results for the exact commands and output.
