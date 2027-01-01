# capacity-pool

One Karpenter `NodePool`, its `EC2NodeClass` and the matching Kueue
`ResourceFlavor`, as a single release. The `ResourceFlavor` matches nodes by
the `karpenter.sh/nodepool` label Karpenter sets on every node it launches.
Each release declares exactly one capacity type, so the `-rsv`, `-od` and
`-flex` pools of [#17](https://github.com/littlemex/distai-platform/issues/17)
are three releases of this chart:

| `pool.capacityType` | `karpenter.sh/capacity-type` requirement | `EC2NodeClass.spec.capacityReservationSelectorTerms` |
| --- | --- | --- |
| `on-demand` (default) | `["on-demand"]` | not rendered |
| `reserved` | `["reserved"]` | `[{tags: reservation.tags, instanceMatchCriteria: reservation.instanceMatchCriteria}]` |
| `flex` | `["spot", "on-demand"]` | not rendered |

`reserved` never falls back to on-demand within the same `NodePool`: a pool
mixing reserved and on-demand capacity would let Karpenter launch on-demand
nodes while Kueue's quota on the flavor still describes the reservation.

## Values

| Key | Required | Default | Description |
| --- | --- | --- | --- |
| `clusterName` | yes | `""` | Matches the `karpenter.sh/discovery` tag the foundation layer puts on the cell's subnets and security group |
| `nodeRole` | yes | `""` | IAM role name for nodes launched by Karpenter (`infra/foundation` output `karpenter_node_role_name`) |
| `pool.name` | yes | `""` | Name shared by the `NodePool`, its `EC2NodeClass` and the `ResourceFlavor` |
| `pool.capacityType` | yes | `on-demand` | One of `on-demand`, `reserved`, `flex` (table above); any other value fails the render. The chart generates the `karpenter.sh/capacity-type` requirement from it |
| `pool.requirements` | no | amd64, `c`/`m`/`r` instance categories, generation > 5 | Every other Karpenter `NodePool` requirement, rendered after the generated capacity-type entry. An entry with key `karpenter.sh/capacity-type` fails the render |
| `pool.limits` | no | `cpu: "32"` | Karpenter `NodePool` resource limits (see Quotas below) |
| `pool.disruption` | no | `WhenEmptyOrUnderutilized`, `60s` | Karpenter `NodePool` disruption settings |
| `pool.expireAfter` | no | `""` | `NodePool.spec.template.spec.expireAfter`, rendered as given, but only after this chart's own regex check (`^(([0-9]+(s|m|h))+|Never)$`) passes -- an invalid value fails the render rather than reaching Karpenter's own CEL validation. Empty renders no key at all, so Karpenter's own CRD default (`"720h"`) applies, same behavior as before this field existed. Set to `"Never"` for a pool whose nodes must not be replaced on a timer (for example a reserved pool backing a capacity reservation held indefinitely) -- on its own this does not keep a pool's instance IDs stable; it must be paired with a `pool.disruption` policy (and a do-not-disrupt Pod) that does not retire an idle node either, see `pool.disruption`'s own default above |
| `pool.rootVolumeSizeGi` | no | `""` | `EC2NodeClass` root volume size (e.g. `"100Gi"`); default renders no `blockDeviceMappings` at all, so the node's root volume stays the AMI's own default size |
| `pool.networkInterfaces` | no | `[]` | `EC2NodeClass.spec.networkInterfaces`; empty by default (no extra ENI). Set this to request an EFA device on an EFA-capable instance type - Karpenter does not attach one on its own just because the instance type supports it (confirmed against upstream's NodeClasses doc, 2026-11-20). For a single-network-card type (one EFA interface, for example the `g7`/`g7e` sizes below `.24xlarge`): `[{networkCardIndex: 0, deviceIndex: 0, interfaceType: interface}, {networkCardIndex: 0, deviceIndex: 1, interfaceType: efa-only}]`. For a multi-card type, generate the list with [`tools/`](./tools/README.md) |
| `reservation.tags` | when `reserved` | `{}` | Tags selecting the Capacity Reservation(s) or Capacity Block(s) backing a `reserved` pool. Must be non-empty, with no empty key or value, when `pool.capacityType` is `reserved`; ignored otherwise |
| `reservation.instanceMatchCriteria` | no | `targeted` | `targeted` or `open`; any other value fails the render. Used only when `pool.capacityType` is `reserved` |
| `placementGroup.name`, `.id` | no | `""`, `""` | Selects an existing EC2 placement group for `EC2NodeClass.spec.placementGroupSelector` by name or by id; never created by this chart. Rendered only when one of the two is non-empty; whitespace-only counts as non-empty and fails the render (same rule as `reservation.tags`' own empty-value check); setting both fails the render too (Karpenter's own `PlacementGroupSelector` accepts only one). See the Placement groups section below |
| `accelerator.resourceName` | no | `""` | When set, rendered as the annotation `distai.dev/accelerator-resource-name` on the `NodePool` and the `ResourceFlavor` (for example `nvidia.com/gpu`, `aws.amazon.com/neuron`). Provenance only: no template branches on its value |
| `pool.startupTaints` | no | `[]` | A plain list of `{key, value, effect}`, rendered as `NodePool.spec.template.spec.startupTaints` exactly as given ([#96](https://github.com/littlemex/distai-platform/issues/96)). Never mirrored as a `ResourceFlavor` toleration, unlike `accelerator.taint`/`tenancy.teamTaint` below |
| `accelerator.taint.key`, `.value`, `.effect` | no | `""` | When `key` is set, a `NodePool` taint, mirrored as a `ResourceFlavor` toleration |
| `accelerator.methodLabel.key`, `.value` | no | `""` | When `key` is set, a label on the `NodePool`'s node template (`spec.template.metadata.labels`) -- the accelerator method label a matching `gitops/addons/accel-*` advertiser selects nodes by ([#19](https://github.com/littlemex/distai-platform/issues/19) Decision 2) |
| `accelerator.nvidiaVisibility` | no | `""` | `""`, `fixed` or `legacy`. Meaningful only on a pool whose `accelerator.methodLabel` is `distai.dev/nvidia-gpu-method: device-plugin`, where unset resolves to `fixed`; any other pool must leave it unset or the render fails. See the NVIDIA GPU visibility leak section below |
| `tenancy.teamTaint.key`, `.value`, `.effect` | no | `""` | When `key` is set, a team-exclusive `NodePool` taint, mirrored as a `ResourceFlavor` toleration, rendered exactly like `accelerator.taint` |
| `amiFamily`, `amiSelectorTerms` | no | `AL2023`, a pinned AL2023 alias (`al2023@v20261112`) | `EC2NodeClass` AMI selection; the pin is bumped only by a reviewed diff, never `latest` |

This chart is never installed from an upstream chart registry: a cell's own
`gitops/cells/<cluster-name>/capacity-pool/*.yaml` parameter file points
`cells.ApplicationSet.yaml`'s Git file generator at this chart's own `dir`
(RFC #25 Decision 2/3), sets `clusterName`/`nodeRole` through `valuesFrom`
(cell-specific, never a static value in that file - `clusterName` from the
Cluster generator's own `name` param, `nodeRole` from the registration
Secret's annotation), and sets `pool.name` as a static value under its own
`values:` block instead (not cell-specific - the same pool name, `cpu`, is
reused across every cell by this PR's own fixture).

### Reserved pools

A `reserved` pool selects its reservation by tag, never by reservation ID:
a replacement reservation (every Capacity Block purchase is one) is picked
up without editing this release, as long as it carries the same tags.
`instanceMatchCriteria` defaults to `targeted`, because an `open`
reservation can be consumed by any On-Demand launch of the same instance
type in the same Availability Zone anywhere in the account, not only by
this pool. Create the reservation itself as `targeted` too. Karpenter's
`ReservedCapacity` feature gate, which `reserved` relies on, is on by
default in the pinned Karpenter version.

### Placement groups

`placementGroup.name`/`.id` render `EC2NodeClass.spec.placementGroupSelector`,
a single object (not a list, unlike `capacityReservationSelectorTerms`
above): Karpenter's own `PlacementGroupSelector`
(`pkg/apis/v1/ec2nodeclass.go`, confirmed against the pinned v1.15.2
source) takes exactly one `name` or one `id`; setting both fails this
chart's render rather than silently preferring one. The placement group
itself is created the same way as a `reserved` pool's own Capacity
Reservation -- by hand or by another tool, never by this chart.

A cluster-strategy placement group matters most for a `reserved` pool
backed by a user-procured On-Demand Capacity Reservation, as opposed to
an AWS-provided Capacity Block, which already carries its own placement
guarantees: [awslabs/awsome-distributed-ai's own ParallelCluster
documentation](https://github.com/awslabs/awsome-distributed-ai/blob/f29a252a946b35f0f51343d22a18b753ad58e25d/architectures/aws-parallelcluster/README.md#L378-L390)
recommends a cluster placement group specifically for a user-procured
ODCR, and recommends leaving placement groups off for an AWS-provided
Capacity Block (enabling one there can conflict with the Capacity
Block's own placement and cause an Insufficient Capacity Error). The
same documentation also notes that a Capacity Reservation only reserves
capacity inside the placement group it was itself created in ("create a
cluster placement group first and use its name when reserving
capacity") -- setting this chart's `placementGroup.name`/`.id` after the
Capacity Reservation was already created elsewhere, or with no placement
group at all, does not retroactively move the reservation into one; the
reservation itself must be created inside the group `placementGroup`
selects, before this chart's release ever exists.
This chart does not itself choose whether a pool should use one; it
only lets a pool that wants a placement group ask for one.

### Taints and tolerations

`accelerator.taint` and `tenancy.teamTaint` are collected into one list
(the `capacity-pool.taints` helper; an entry with an empty `key` is
skipped). The list is rendered as `NodePool.spec.template.spec.taints` and
mirrored as `ResourceFlavor.spec.tolerations`, so a pod Kueue admits
through this flavor tolerates the pool's taints without a hand-written
toleration. Each toleration uses `operator: Equal` with the taint's
`value` when one is set, and `operator: Exists` otherwise. When a `key` is
set, `effect` must be `NoSchedule`, `PreferNoSchedule` or `NoExecute`, and
the two entries must not share the same key and effect; either mistake
fails the render.

`pool.startupTaints` ([#96](https://github.com/littlemex/distai-platform/issues/96))
is a separate, plain pass-through list, validated the same way (`effect`
must be one of the three Kubernetes values; no two entries may share the
same key and effect) but **never mirrored as a `ResourceFlavor`
toleration** - `resourceflavor.yaml` only ever reads `capacity-pool.taints`,
not this value. A `NodePool.spec.template.spec.startupTaints` entry is
Karpenter's own mechanism for a taint "some other system" (Karpenter's own
docs' words) removes once the node is actually usable, not a tenancy or
accelerator-class boundary Kueue needs to admit against; mirroring it would
let a Kueue-admitted Pod tolerate a taint still meant to block it. This
chart renders whatever key the value gives it - it does not know about
`gitops/addons/vigil-controller`, the one controller this platform actually
runs to remove it (`gitops/README.md`, "Node readiness (startupTaints)").

### GPU sub-device sharing (MPS), real-hardware result (2026-11-22)

`accelerator.sharingLabel` is a second, independent label on the NodePool's node
template, additive to `accelerator.methodLabel` (both can be set at once — two
separate keys in the same `metadata.labels` map). It exists for GPU sub-device
sharing opt-in: NVIDIA's own `k8s-device-plugin` chart (the chart behind this
platform's `accel-nvidia-device-plugin` addon) reads a node label named
`nvidia.com/device-plugin.config` to pick a named entry from its own
`config.map`, and splits one physical GPU into `N` MPS replicas when that entry
has a `sharing.mps` block — `sharingLabel.key = "nvidia.com/device-plugin.config"`,
`sharingLabel.value` = the chosen config name (for example `mps-2`). On a
non-device-plugin pool (CPU, Neuron, DRA), a pool that never sets this gets no
label. A device-plugin-method pool always gets this label: an unset
`sharingLabel` means the base name `whole`, and the chart appends `-fixed`
when `accelerator.nvidiaVisibility` resolves to `fixed` (the default), so such
a pool is labelled `whole-fixed`, or plain `whole` with `nvidiaVisibility:
legacy` (see "NVIDIA GPU visibility leak (issue #162)" below).

**`nvidia.com/mps.capable=true` is `accelerator.mpsLabel`, baked into the
NodePool's own node template, not a manual `kubectl label` step.** NVIDIA's
`mps-control-daemon` DaemonSet's own node selector needs this label, separate
from the `nvidia.com/device-plugin.config` label `sharingLabel` sets. Setting
it by hand with `kubectl label node` after the node joined does not survive
this chart's own disruption model: any later edit to the same pool's
`requirements` (or, as this chart's own `ec2nodeclass.yaml` renders it,
anything that changes the EC2NodeClass) reads as drift to Karpenter, which
replaces the node — destroying the hand-applied label before the replacement
node's own device-plugin Pod could come up and be relabeled. Every
MPS-opted-in node reached for a test this way showed `nvidia.com/gpu: 0`
allocatable at the moment of use, because the node had just been replaced and
the label was gone (confirmed on real hardware, 2026-11-22). `accelerator.mpsLabel`
closes this by rendering the label in `NodePool.spec.template.metadata.labels`
instead (the same place `methodLabel`/`sharingLabel`/`distai.dev/efa-attached`
already render theirs): Karpenter copies `spec.template.metadata.labels` onto
every node this pool ever launches, including a drift-driven replacement, so
the label is never lost — nothing to reapply, no window where a replaced node
is briefly unlabeled.

**Compared with installing NFD/GPU Feature Discovery (chosen: the
`capacity-pool`-chart label, not NFD/GFD).** NVIDIA's own GPU Operator stack
normally sets `nvidia.com/mps.capable` (and `nvidia.com/gpu.product`,
`nvidia.com/gpu.memory`, etc.) automatically via Node Feature Discovery (NFD)
and the GPU Feature Discovery (GFD) sidecar, reading them off the hardware at
boot. This platform runs neither (device-plugin selection already uses this
chart's own `methodLabel`/`sharingLabel`, not NFD-discovered labels, per #19's
own device-plugin-vs-DRA decision). Installing NFD/GFD only for this one label
was rejected: it adds a second, independent label-setting mechanism (its own
DaemonSet, its own upstream release cadence, its own RBAC) for a value this
platform's own NodePool already knows statically at authoring time — a pool
author who sets `sharingLabel` to an MPS config name already knows, by
construction, that the same pool must be MPS-capable; nothing about this label
needs hardware probing to discover. A static chart value, rendered once at
`helm install`/`upgrade` time and copied onto every node `spec.template`
produces, is strictly less moving infrastructure for the same outcome, and
fails closed the same way every other opt-in field in this chart does — a pool
that never sets `mpsLabel` renders no label and is never selected by
`mps-control-daemon`.

**Confirmed on real hardware, pre-`mpsLabel` baseline** (`g7.8xlarge`,
`us-east-1`, 2026-11-22, manual `kubectl label`): labeling one node
`nvidia.com/device-plugin.config=mps-2` plus (by hand) `nvidia.com/mps.capable=true`
made that node advertise `nvidia.com/gpu: 2` instead of `1` in both `Capacity`
and `Allocatable`, and the real MPS control daemon split the device 50/50
(`set_default_device_pinned_mem_limit 0 16311M`, `set_default_active_thread_percentage 50`
in its own log — both numbers are exactly 100%/`replicas` and the daemon's own
reading of the device's total memory/`replicas` (`16311M`, close to but not
identical to the `31.38 GiB` vLLM itself reports as the device total in
`examples/inference/README.md`'s own "MPS" section — which of the two
readings is more precise was not checked),
confirmed from the daemon's own log, not computed by this
chart). Two `vllm/agg-baseline` replicas (`engine.replicas=2`, no chart change
needed — each still just requests `nvidia.com/gpu: 1`) both scheduled onto
that one node/GPU, reached `Running`/`Ready` with `RESTARTS=0`, and both
served a real completion independently and concurrently.

**`mpsLabel` itself and its drift-survival proof, confirmed on real hardware**
(`g7.8xlarge`, `us-east-1`): forced an actual Karpenter-driven node replacement
on an MPS-opted-in pool (bumped `pool.rootVolumeSizeGi`, a real EC2NodeClass
hash change, not a simulated drift). The replacement node (confirmed a
genuinely different instance by node name) carried both `nvidia.com/mps.capable=true`
and `nvidia.com/device-plugin.config=mps-2` with zero manual steps, and
`Allocatable`'s `nvidia.com/gpu` read `2` on it immediately — the acceptance
bar this field exists to clear, not merely that Karpenter stamped
`spec.template.metadata.labels` (which it always does, and which alone would
be close to tautological). What is, and is not, independently re-confirmed
here: the node's own labels and allocatable count were read directly after
the replacement; the `mps-control-daemon` Pod's own health was NOT re-observed
at that same moment (`kubectl get pods` showed `1/2 Ready`, `Error`, 2 restarts,
44s after the replacement — Pod-level status; which of its two containers
reported `Error` was not captured, so whether this is the same "config-watcher
sidecar restarts after relabel, main container stays healthy" oddity this
section's own baseline cites is not established either way — no relabel
happened here, which argues against it, but a Pod-level `1/2 Ready` is also
consistent with one container, sidecar included, failing). A real workload
was served from this same node a few minutes later
with `RESTARTS=0` (see `examples/inference/README.md`'s own "MPS" section,
form (a)), which is evidence the daemon had become healthy by then, but that
inference stands in place of a direct re-read of the daemon Pod's own status
at a later timestamp — not yet done.

**Checked on a `Running`/`RESTARTS=0` result, not assumed from it (found by
a review, 2026-11-22)**: Karpenter's own scheduling simulation decides
whether to launch a node from a pending Pod's request using the instance
type's *physical* resource count, not the device plugin's own future,
MPS-split count (which only exists once the node is `Ready` and the device
plugin has reported it) — so `N` pending replicas, each requesting
`nvidia.com/gpu: 1`, launched close together can in principle land on `N`
separate single-GPU nodes instead of sharing one MPS-split GPU, and still
reach `Running`/`Ready` with `RESTARTS=0` without ever exercising MPS at all.
The real-hardware results in `examples/inference/README.md`'s own "MPS" section name each
replica's own node where that distinction matters most (forms (a) and (b), where both roles are
meant to land on the SAME node) rather than relying on rollout status alone; form (c)'s own rows
name instance types, not node identity, because the open question there is a different one (same
node but possibly different physical GPUs of the 8 — see that section's own stated gap), not
whether Karpenter launched extra nodes.

**Security, reviewed and found incomplete (2026-11-22; recorded as an open
finding, not resolved here)**: NVIDIA's own `mps-control-daemon` DaemonSet — the
process that actually performs the split above, deployed automatically by the
upstream chart whenever any `sharing.mps` config exists, selecting nodes by
`nvidia.com/mps.capable=true` — renders with `hostPID: true`, `privileged: true`
containers, and a `hostPath`-backed `/dev/shm` mount (confirmed by rendering the
upstream chart's own `templates/daemonset-mps-control-daemon.yml`, tag v0.20.2,
default `mps.enableHostPID: true`). This is NVIDIA's own upstream design, not
something this platform's `accelerator.sharingLabel`/`mpsLabel` fields add —
but it means **every MPS-opted-in NodePool already carries a
host-process-namespace-sharing daemon**, independent of and in addition to the
separate `hostIPC` question an earlier round of this same investigation raised
and reverted for the LMCache mp server (see `vllm/disagg-pd/README.md`'s own
"KV cache tiers" section). Four items this round leaves open, not closed:
1. This platform has no admission control (Pod Security Admission, Kyverno, or
   equivalent) rejecting `hostPID`/`privileged`/`hostIPC`/`hostPath` in any
   namespace today. A future fix must add this gate, not rely on README prose
   alone.
2. Nothing in `accelerator.sharingLabel`/`mpsLabel`/this NodePool's own
   requirements restricts *which team's* Pods can request the shared GPU once
   a NodePool carries these labels — two mutually-untrusting teams' Pods could
   both land on one MPS-split GPU unless a separate taint/toleration
   (`tenancy.teamTaint`, already in this chart) also scopes the pool to one
   team. MPS's own per-client limits
   (`CUDA_MPS_ACTIVE_THREAD_PERCENTAGE` and similar) are client-side
   environment variables, not something this platform enforces against a
   hostile tenant; a fatal fault from one MPS client can take down every other
   client sharing that GPU (a cross-tenant denial of service); and GPU memory
   is not zeroed between tenants by MPS or by this platform. Issue #22's own
   existing research already states MPS gives weaker isolation than MIG for
   exactly these reasons — this field's own real deployment shape confirms,
   rather than changes, that guidance: **treat an MPS-opted-in pool as
   single-team/mutually-trusting-workloads only**, never as a way to share one
   GPU across teams that do not trust each other.
3. The blast radius of a shared host namespace (whether via `hostIPC` or
   NVIDIA's own `hostPID`) is the WHOLE host namespace, not narrowly "the two
   Pods that need to talk to each other."
4. **`tenancy.teamTaint` is necessary but not sufficient to actually isolate an
   MPS-opted-in pool to one team, found by review, 2026-11-22.** A
   taint only keeps the OTHER team's *workload* Pods off the node; it does not
   by itself keep `nvidia-device-plugin`'s own DaemonSets (the device plugin
   and `mps-control-daemon`) scheduled there either, unless that DaemonSet's
   own `tolerations` already cover the taint's key. This platform's
   `accel-nvidia-device-plugin` addon tolerates only the chart's own defaults
   (`CriticalAddonsOnly`, `nvidia.com/gpu:NoSchedule`) — a `teamTaint` using
   any other key means neither DaemonSet schedules onto that node at all, the
   device plugin never advertises `nvidia.com/gpu`, and the node is unusable
   regardless of `mpsLabel`/`sharingLabel`. This is a pre-existing gap (the
   same interaction already existed for `accelerator.taint` alone, before
   `sharingLabel`/`mpsLabel` existed), not introduced by this round, but
   `teamTaint` is not yet a working *tenancy* control for an MPS pool until
   the addon's own tolerations are made configurable per pool (or `teamTaint`
   is restricted to keys the addon already tolerates) — tracked, not fixed,
   here.

**What this mechanism actually exposes, stated precisely rather than
overclaimed** (confirmed against the upstream chart's own README, `NVIDIA/k8s-device-plugin`
tag v0.20.2): the only tunable `sharing.mps.resources[].replicas` gives is the
replica *count* — compute and memory are always split into **equal** shares
across however many replicas a config names. There is no separate,
independently settable `CUDA_MPS_ACTIVE_THREAD_PERCENTAGE` or per-client
memory-limit value in this config schema; an unequal split is not expressible
through `accelerator.sharingLabel`/`mpsLabel` at all. A minor, non-blocking
rough edge observed on real hardware: the `mps-control-daemon` DaemonSet's own
config-watcher *sidecar* container restarts repeatedly after a node relabel
(`error finding pid: no process found`), while the daemon's own main container
stays `Running` and healthy throughout and the capacity/split above were both
confirmed correct regardless — tracked as an upstream oddity, not a defect in
this chart's own rendering.

### NVIDIA GPU visibility leak (issue #162)

Every device-plugin-method pool (`accelerator.methodLabel.key:
distai.dev/nvidia-gpu-method`, `.value: device-plugin` -- the key, not
the value alone, since a Neuron-method pool's own `methodLabel` also
carries `value: device-plugin`) renders **two** `EC2NodeClass` objects
on an `amiFamily` this chart has verified `files/nvidia-toolkit-config.sh`
for (today, `AL2023` only; see the paragraph below for a pool on any
other family): the pool's own plain name (no `userData`, identical to every pool
before issue #162) and a second object named `<pool>-nvfixed`, whose
`spec.userData` (`files/nvidia-toolkit-config.sh`, embedded with every
full-line comment stripped) edits
`/etc/nvidia-container-runtime/config.toml` at node boot. Which of the
two a pool's own `NodePool.spec.template.spec.nodeClassRef` currently
points at -- together with the matching
`nvidia.com/device-plugin.config` label, in that same `NodePool` object
-- is the one thing a pool's own `accelerator.nvidiaVisibility` field
controls (`""`/`"fixed"`/`"legacy"`; see `templates/_helpers.tpl`'s own
`capacity-pool.nvidia162`). Unset resolves to `"fixed"`: **every
device-plugin-method pool gets the fix by default**, and a pool has to
set `nvidiaVisibility: legacy` explicitly to opt out. A non-device-plugin
pool (CPU, Neuron, DRA) is unaffected either way -- the field has no
meaning there, and the chart fails the render if one is set on one
anyway. The script's own file-existence check (`[ -f "${CFG}" ]`) is a
second, independent guard for a node that turns out not to have the
toolkit installed; `nvidia_capable()` fails that node's own boot closed
instead of treating a missing file as always safe to ignore (see "Fails
closed" below).

**On an `amiFamily` this chart has not verified the script for** (any
value other than `AL2023` today -- see `templates/ec2nodeclass.yaml`'s
own `$amiFamiliesThisScriptSupports` check), a device-plugin-method pool
must set `nvidiaVisibility: legacy` to render at all: the render fails
loudly otherwise, rather than ship an unverified `userData` script for
an `amiFamily` it was never checked against. A `legacy` pool on such a
family renders only the plain `EC2NodeClass`, with no `userData` at
all -- the `-nvfixed` object is not rendered for it, since there is no
value this pool's own `nvidiaVisibility` could resolve to on this family
that would ever reference it.

**The two `EC2NodeClass` objects are never shared outside this chart's
own release.** Nothing in Karpenter itself enforces this: a different
`NodePool`, anywhere in the cluster, pointing its own `nodeClassRef` at
one of these two names would silently inherit this pool's own userData
fix (or its absence) on nodes that never got the matching
`nvidia.com/device-plugin.config` label from *this* pool's own
`NodePool`, reopening the exact pairing gap this design closes. Both
names are this release's own, scoped by the pool's own name
(`<pool>` and `<pool>-nvfixed`), not a shared or public naming
convention; a second `NodePool` that needs the same fix gets it by being
its own device-plugin-method pool, not by referencing another pool's
`EC2NodeClass`.

This closes a real GPU-visibility leak: NVIDIA's own container runtime
hook honors a container's own `NVIDIA_VISIBLE_DEVICES=all` (baked into
every `nvidia/cuda`-based image) for **any** container, regardless of
whether kubelet's device-plugin `Allocate()` RPC was ever invoked for it
-- a Pod that requested zero `nvidia.com/gpu` could still see every GPU on
the node. The two settings this script sets
(`accept-nvidia-visible-devices-envvar-when-unprivileged = false`,
`accept-nvidia-visible-devices-as-volume-mounts = true`) stop an
unprivileged container's own `NVIDIA_VISIBLE_DEVICES=all` from being
honored, which is what the leak above depends on -- not a general
guarantee that the toolkit only ever trusts a device list kubelet
itself mounted in; see "What this does not close" below for the two
ways a container can still reach a device this way.

A plain-bash `spec.userData` script on this chart's pinned `AL2023`
`amiFamily` runs before either `containerd` or `kubelet` starts --
confirmed on a real node, not assumed: at the exact moment the script
runs, `systemctl is-active containerd` and `...kubelet` both report
`inactive` with an empty `ActiveEnterTimestamp`, so no container can
exist and no Pod can be scheduled on the node before the edit has
already landed. This is also why the edit is a boot-time file script
rather than a DaemonSet: a DaemonSet's own Pod can only run after
kubelet is already up, which is exactly the window a Pod that starts
before the DaemonSet's Pod does would race. The edit itself
(`files/nvidia-toolkit-config.sh`'s `set_bool()`) only ever matches a
key at the top level of the file -- before the first `[table]` header,
never inside one -- and never appends blindly to end-of-file (this
platform's real `config.toml` already has both keys as commented
placeholders at the top level, followed by one or more `[table]`
headers), and never edits `config.toml` in place: everything happens on
one `mktemp` staging copy, replaced over the real file with a single
atomic `mv` at the end, so a process racing this script's own run sees
either the fully old or the fully new file, never a half-written one.

**Fails closed, not open.** A userData script's own failure does not,
by itself, stop kubelet from starting on this platform's AMI; this
script enforces "never joins at all" explicitly, by masking kubelet so
it cannot start even if the shutdown below fails or the instance
restarts, and then shutting the instance down (`shutdown -h now`,
falling back to `poweroff`), in three cases. Masking kubelet is
attempted with `systemctl mask kubelet` first, but on the pinned AMI
`kubelet.service` is a real, non-symlink file directly at
`/etc/systemd/system/kubelet.service`, so `mask` always refuses there
with "File ... already exists" and masks nothing; the script detects
that exact failure and escalates by hand to the same end state `mask`
would have reached, a `/dev/null` symlink over that same path,
confirmed on real hardware (see the PR's own Test Results). The three
cases this covers: the config file is missing but the node looks NVIDIA-capable
(`nvidia-ctk` on `PATH`, or an NVIDIA PCI device found by reading
`/sys/bus/pci/devices/*/vendor` directly -- not by piping `lspci` into
`grep`, which can false-negative on a `SIGPIPE` or a missing `lspci`
binary); any step of the edit itself fails, caught by an `ERR` trap that
also fires inside a function (`set -Eeuo pipefail`, not only
`set -euo pipefail`), not only the steps this script anticipates; or
the two keys cannot both be confirmed active with their required
values, checked twice -- once on the staged, in-memory edit before it
is ever written over the real file, and again by reading the real file
back afterward, both times restricted to the file's own top-level
region, before its first `[table]` header, never searched whole-file.
Real-hardware evidence for this is in "Confirmed on real hardware"
below, including the replacement loop Karpenter runs when every launch
attempt fails closed the same way.

**One field, one object, nothing to sequence.** A device-plugin-method
pool's own single `accelerator.nvidiaVisibility` write changes exactly
one `NodePool` object -- its `nodeClassRef.name` and its
`nvidia.com/device-plugin.config` label, together, in that one API
write -- and nothing else; on a supported `amiFamily`, both
`EC2NodeClass` objects this chart renders for that pool already exist
before and after the change, so flipping the field can never point at
an object Helm has pruned (on an unsupported `amiFamily`, only `legacy`
ever renders a valid object at all, so there is no second object to
point at either way). A node that already existed when a pool's own field changes
keeps whatever `EC2NodeClass`/label it actually launched with (Karpenter
does not rewrite `userData` or a running node's own labels) -- but the
*template* that field edits is exactly what Karpenter's own drift
detection compares a running node's launch-time spec against, the same
mechanism that makes turning this fix on for a pool with running nodes
replace them (see "One real, one-time consequence" further below).
Opting a pool back out is not exempt: it is the same kind of `NodePool`
spec change, in the same direction of risk, subject to the same
disruption-budget guidance (that pool's own `disruption.budgets` and any
`do-not-disrupt` annotation) -- not a change that leaves running nodes
alone by nature, only one that can be bounded the same way the rollout
can. Reverting a pool means **setting `accelerator.nvidiaVisibility:
legacy` explicitly** -- removing the field is not equivalent and does the
opposite: unset resolves to `"fixed"`, the secure-by-default value, so
deleting the field re-opts a pool back in rather than out. Reverting one
pool is exactly this one step, provable independently, and nothing more:

1. **Field change.** Set `nvidiaVisibility: legacy` on the pool(s) being
   reverted. Karpenter may mark every node already running in that pool
   as drifted and eligible for replacement, the same as the rollout
   itself; a node Karpenter has not yet replaced keeps whatever
   `EC2NodeClass`/label it already had until it is.

That is the whole per-pool revert. The four `-fixed` named configs in
`accel-nvidia-device-plugin/addon.yaml`'s own `config.map` are **not**
removed as part of reverting any one pool: they stay in place,
unreferenced by this pool once its own label no longer resolves to a
`-fixed` suffix, and harmless there for exactly that reason -- nothing
reads a `config.map` entry no `NodePool`'s own rendered label names, and
the chart still resolves an unset `nvidiaVisibility` to `"fixed"` by
default, so a pool added later, or this same pool with the field
dropped again rather than set to `"legacy"`, still needs those entries
to exist. Removing them -- together with the checker that reads them
and the test suite's own calls into it -- is covered below, under
"Reverting this whole mechanism", and only once **every** device-plugin
pool on the platform is `legacy` and drained, never as a second step of
reverting any single pool.

**Reverting this whole mechanism** (not only opting one pool out) is two
steps at platform scope, in order, never the other way:

1. Set every device-plugin-method pool to `nvidiaVisibility: legacy` and
   wait for every `-fixed`-labeled node (and `NodeClaim`) anywhere to
   drain or be replaced, confirmed clear of a `-fixed`-suffixed
   `nvidia.com/device-plugin.config` reference, not only running `Node`
   objects -- `-L`, not `-l`, so the actual label *value* is printed in a
   column, not only whether the label key exists at all (a selector
   alone cannot tell a `whole` node from a `whole-fixed` one): `kubectl
   get nodes -l 'nvidia.com/device-plugin.config' -L
   nvidia.com/device-plugin.config` across every pool, `kubectl get
   nodeclaims -l 'nvidia.com/device-plugin.config' -L
   nvidia.com/device-plugin.config` (a `NodeClaim` can be mid-launch,
   with a label already written but no `Node` object yet), and every
   `NodePool` template this platform's own gitops tree still renders
   with a `-fixed`/`-nvfixed` resolution (a pool whose `NodeClaim`s have
   all drained but whose own values still resolve to `fixed` would
   immediately re-create one on its very next scale-up).
2. Only once every value column above shows no `-fixed` suffix anywhere,
   revert these together, in one commit, rather than leaving any one of
   them behind: `gitops/addons/accel-nvidia-device-plugin/addon.yaml`
   (drop the four `-fixed` named configs from `values.config.map`),
   `gitops/tests/check_device_plugin_config_map.py` (delete it -- its own
   plain/`-fixed` pairing rule has nothing left to pair once no `-fixed`
   entry exists), and `gitops/tests/0.static.sh`'s own entire "Half 2"
   block (its `--selftest` call, its plain call, and its `--labels`
   call into that script -- three calls, not two; leaving even one
   behind calls a file that no longer exists and fails the suite, and
   deleting only the calls while leaving their enclosing `if`/`then`
   empty is itself a bash syntax error, so the whole block goes, not
   only the calls inside it). Reverting all three together in one commit
   is what keeps `0.static.sh` green throughout: nothing in it tolerates
   a `config.map` with no `-fixed` entries while the checker or its
   calls are still present, so they must leave with the entries they
   exist to check, not stay behind to fail against them -- confirmed by
   running `0.static.sh` against exactly this change on a scratch
   commit.

Doing step 2 before step 1 is complete, while a node somewhere still
carries a `-fixed` label or references the `-nvfixed` object, leaves
that node's own device-plugin Pod pointed at a `config.map` entry and an
`EC2NodeClass` that no longer exist. Reverting the commits that
introduced `capacity-pool.nvidia162` itself (the `-nvfixed` `EC2NodeClass`
template, not only the `config.map` side above) causes a second round
of drift of its own, disclosed here rather than left implicit: once
that mechanism is gone, `templates/nodepool.yaml` goes back to its
pre-#162 shape, which writes `nvidia.com/device-plugin.config` only
when a pool sets `accelerator.sharingLabel.key` itself -- neither real
cell does, so the plain, un-suffixed label (`"whole"`) that step 1 above
left on every node in those pools disappears from the rendered
`NodePool` template entirely, a second `NodePool` spec change and a
second round of Karpenter drift-eligibility for the same nodes, not a
side effect of only the first step. Real-hardware evidence for both
steps, including a GPU-requesting Pod confirmed at each step, is in
"Confirmed on real hardware" below.

This also changes how much the device plugin's own `config.map` sync
order matters, verified against the pinned chart's own source
(`cmd/config-manager/main.go`, `nvdp/nvidia-device-plugin` v0.20.2): the
toolkit edit that actually closes the leak lives entirely in
`EC2NodeClass.spec.userData`, applied at node boot independently of the
device plugin's own `ConfigMap`, so even a node that launched before
`config.map`'s own `-fixed` entries existed still gets the toolkit fix
-- the leak stays closed regardless of sync order. What an out-of-order
sync *can* affect is whether a correctly GPU-requesting Pod gets a GPU
on that node at all: the chart's own `nvidia-device-plugin-init`
container (an `initContainer`, `ONESHOT=true`) calls
`updateConfigName()`, which returns the error `"specified config %v
does not exist"` -- and only falls back to `config.default` when the
node's own label is *empty*, never when it names a key that is simply
missing from `config.map` yet. That error makes the init container
exit non-zero and `CrashLoopBackOff`, which blocks
`nvidia-device-plugin-ctr` (the container that actually advertises
`nvidia.com/gpu` to kubelet) from ever starting on that node -- so
`nvidia.com/gpu` is not advertised allocatable there at all, and a
correctly-requesting Pod cannot be scheduled onto that node, until the
`ConfigMap` catches up and the init container is retried. This
platform's own existing wave contract (`gitops/README.md`'s own "wave"
documentation: `accelerators` syncs strictly before `capacity` on every
sync) keeps this from happening in practice; the point of the design is
that the *security* property -- the leak staying closed -- does not
depend on that contract holding, even though the *availability* of a
correctly-requesting Pod's GPU still benefits from it.

One real, one-time consequence of turning this on for a pool that
already has running nodes: `accelerator.nvidiaVisibility` changes that
pool's own rendered `NodePool` -- every device-plugin-method pool
starts writing a `nvidia.com/device-plugin.config` label it either
never wrote before, or writes with a different value, including a pool
that opts out with `nvidiaVisibility: legacy` (that pool's own node
template still gains a plain, un-suffixed label, for example `"whole"`,
it did not carry before) -- and Karpenter's own drift detection reads
that as a spec change on every already-running node in the pool, direct
and immediate, not a separate or unrelated mechanism: expect those
nodes to be replaced on merge, subject to that pool's own disruption
budget and any `do-not-disrupt` annotation on a Pod that should not be
evicted, the same as any other change to that pool's own values would
cause. The same mechanism runs in the other direction too: a pool that
was `"fixed"` and is later set to `nvidiaVisibility: legacy` to revert
(see "One field, one object, nothing to sequence" above) writes a
different label value yet again (`"whole"` instead of `"whole-fixed"`),
which is the same kind of `NodePool` spec change and makes that pool's
own already-running nodes eligible for drift-based replacement a second
time, not a revert that leaves them alone. Operators rolling this out,
or reverting it, fleet-wide should set or check each pool's own
Karpenter `disruption` budget first, not after nodes have already
started cycling. A later edit to
`files/nvidia-toolkit-config.sh`'s own comments, with no functional
change, does not drift any pool's nodes, because the embedded copy has
every full-line comment stripped before rendering, and on a supported
`amiFamily` both `EC2NodeClass` objects already exist regardless of
which one changed (on an unsupported `amiFamily` there is no
`-nvfixed` object to drift in the first place).

**What this does not close.** Two residual bypasses exist. A privileged
container (`CAP_SYS_ADMIN`, which is exactly what makes a container not
"unprivileged" under the toolkit's own definition) can still set
`NVIDIA_VISIBLE_DEVICES` and be honored regardless of these settings --
that route already existed before this fix and is unchanged by it. A
Pod permitted to mount its own `hostPath` volume can bind-mount over
the runtime's own per-container device-staging path and defeat the
`volume-mounts` strategy this way, and this fix is itself what makes
that route meaningful: before this fix,
`accept-nvidia-visible-devices-as-volume-mounts` defaulted to `false`,
so the toolkit did not honor a `volume-mounts`-staged device at all;
enabling it here (required for the device plugin's own `volume-mounts`
strategy to work) also enables the toolkit to honor a device staged by
any other means that lands in the same path, including a Pod's own
`hostPath` mount, through the very prestart hook this setting governs
-- the hostPath route does not bypass that hook, it rides on what this
fix just turned on. This is still a net improvement: the `hostPath`
route requires an actual `hostPath` mount permission on the Pod, a
materially higher bar than the leak this closes, which needed nothing
beyond a container image that happened to set an environment variable.
This platform has no admission control (Pod Security Admission,
Kyverno, or equivalent) rejecting `hostPath` in any namespace today, and
closing that is a separate PR, not part of this one. A `hostPath`
volume naming a GPU device node directly (for example `/dev/nvidia0`)
is a narrower concern than it first appears: the kernel's own device
cgroup, not anything these settings govern, is what normally decides
whether an unprivileged container's `hostPath` mount of a character
device node is actually usable, independent of these settings either
way -- that boundary is not verified here either way, only noted as a
different mechanism than the one these settings change. This closes
the leak a Pod's own **container image** causes by declaring
`NVIDIA_VISIBLE_DEVICES=all`, which is the shape issue #162 itself
reports and reproduces, not the broader, separately-tracked `hostPath`
gap -- and it enables, as a side effect, a narrower route that needs
its own follow-up.

#### The Neuron question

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
  the first result was correct gating, not a broken plugin.

### Quotas

`pool.limits` is the only quota-shaped field this chart renders; the
`ResourceFlavor` carries no quota. For an `on-demand` or `flex` pool it is
the budget the admin chooses. For a `reserved` pool, `pool.limits` is a
Karpenter-side ceiling Karpenter itself accounts in instance-type
capacity, not in Kubernetes allocatable: set it to the reservation's
instance count times each instance type's own full, advertised resources
(this PR's own real-cluster verification sets `pool.limits` this way --
the reservation's own vCPU and memory, read from `DescribeInstanceTypes` --
and a single reserved node launched and admitted a workload under it). A
smaller, allocatable-based number here would already be below one
instance's own full capacity, so Karpenter would refuse to launch that
instance type for this pool at all, before any pod is even scheduled --
not after the fact, but as a precondition it never clears.
The `nominalQuota` of the `ClusterQueue` naming this flavor (for example
the smoke chart's `clusterQueue.cpuQuota` and `clusterQueue.memQuota`) is
a separate number for a separate purpose: Kueue admits against pod
requests, so a pod's own request must still fit in a node's real
Kubernetes allocatable capacity regardless of what `nominalQuota` says;
sizing `nominalQuota` to the same full-capacity number as `pool.limits`
(as tested here) is a workable budget as long as individual pod requests
stay below the node's actual allocatable, with no safety margin if a
request approaches the full number; a more conservative, smaller
`nominalQuota` trades some admittable capacity for that margin. Nothing
links `pool.limits` and the `ClusterQueue`'s `nominalQuota`: keep them in
step by hand, as with the smoke chart's `clusterQueue.resourceFlavor`.

## Known limits

- One `NodePool` per release and one capacity type per `NodePool`; a
  fallback from reserved to on-demand capacity is a second release, not a
  value of this one.
- `reservation.instanceMatchCriteria: open` renders (Karpenter accepts
  both values), but `gitops/tests/check_gitops_contract.py` rejects it for
  every tracked `cells/*/capacity-pool/*.yaml` file in this repository --
  the chart stays generic, the repository's own house rule (never `open`,
  per #22 Decision 10 H9) is enforced once, at the content-contract layer,
  not duplicated into the template as a second, chart-level restriction.
- This PR's own real-cluster verification exercised an On-Demand Capacity
  Reservation, not a Capacity Block; `capacityReservationSelectorTerms`
  does not distinguish the two (Karpenter's own docs: both are selected
  the same way), but their own ending is not the same event. An On-Demand
  Capacity Reservation's own `EndDate` only ends the reservation itself:
  any instance already running in it keeps running, billed as an
  ordinary On-Demand instance from then on, with nothing forcibly
  stopped. A Capacity Block for ML has a hard end AWS enforces by
  reclaiming the capacity, which is why the foundation layer wires its
  own `capacity-reservation` EventBridge rule to Karpenter's
  interruption queue (per #20/#21): without it, Karpenter has no warning
  before a Capacity Block's instances are taken back. This PR's own
  verification exercised neither a Capacity Block nor that interruption
  path. Before a Capacity Block's own start time (or an ODCR not yet
  active), `capacityReservationSelectorTerms` resolves nothing yet, so a
  `-rsv` pool with no other capacity type behaves as if no capacity
  exists at all (Kueue admits, Karpenter cannot launch) -- not solved
  here.
- If `pool.limits` or the matching `ClusterQueue`'s `nominalQuota`
  (Quotas, above) is set larger than the reservation can actually hold --
  more instances' worth than the reservation's own instance count --
  Kueue can admit a workload the reservation has no room for; it is then
  stuck `Pending` after admission, the exact "admission does not always
  mean capacity" failure #17 describes for `-od`/`-flex`, now possible on
  a misconfigured `-rsv` pool too.
- `accelerator` and `tenancy` are values only and enforce nothing by
  themselves. No device plugin selects `accelerator.methodLabel` until the
  accelerator advertisers ship
  ([#19](https://github.com/littlemex/distai-platform/issues/19)), and
  nothing stops another team's `ClusterQueue` from listing a flavor that
  carries `tenancy.teamTaint` until the tenancy admission rules ship
  ([#22](https://github.com/littlemex/distai-platform/issues/22)). Because
  the `ResourceFlavor` tolerates its own taints, any `ClusterQueue` that
  lists the flavor admits pods onto those nodes.
- Not validated by this chart: label and taint key syntax, whether
  `reservation.tags` matches an existing reservation, and whether
  `pool.limits` matches the reservation or the `ClusterQueue`'s quota.
  Karpenter and Kueue reject invalid keys at apply time; a tag that matches
  nothing shows up as a `reserved` pool that never launches a node.
- `EC2NodeClass.spec.role` and the subnet/security-group discovery tags
  assume the foundation layer (`infra/foundation`) created this cell.
- **Root caused on real hardware: a node's own root volume can be too
  small for a realistic container image, and the failure this produces
  reads as an unrelated scheduling or consolidation problem until traced
  end to end.** Before this chart took `pool.rootVolumeSizeGi`, a
  `trn2.3xlarge` node's `EC2NodeClass` rendered no `blockDeviceMappings`
  at all, so its root volume stayed the AMI's own default. A `kubectl get
  events` trace during a real failure showed a verification pod
  genuinely `Scheduled` and bound to that node, then evicted twice by
  kubelet as a 7.5 GiB container image's pull consumed the root volume
  (`"The node was low on resource: ephemeral-storage"`), with the pull
  itself failing (`"no space left on device"` while extracting a layer).
  Only once the pod was evicted and gone did the node look idle to
  Karpenter's own disruption controller, which reclaimed it as `Empty`
  (`"pod-count":0`) a short time later -- read in isolation, this last
  log line alone is indistinguishable from "the pod was never bound",
  and two earlier, less complete investigations of the same failure each
  concluded exactly that before this full trace corrected them. Any
  consumer of this chart running a realistically-sized image on any pool
  it creates, reserved/on-demand/flex alike, is exposed to the identical
  failure until `pool.rootVolumeSizeGi` is set large enough for that
  image.
- **A `flex` pool (`pool.capacityType: flex`, `karpenter.sh/capacity-type In
  [spot, on-demand]`) whose `pool.requirements` name exactly one instance
  type can retry spot forever and never actually launch on-demand, even
  while on-demand capacity is confirmed available.** Root caused on a real
  run ([#28](https://github.com/littlemex/distai-platform/issues/28)
  section H), a `trn` `NodePool` whose only instance-type requirement is
  `karpenter.k8s.aws/instance-family In [trn2]` (`trn2.3xlarge` is the only
  Trainium2 size, so this is a single-offering `NodePool`, not a chart
  defect specific to this fixture -- any consumer naming exactly one
  instance type on a `flex` pool is exposed the same way). Over a 30-minute
  wait for one pending pod:
  - 9 real `CreateFleet` calls (confirmed via CloudTrail, filtered by the
    cell's own `eks:eks-cluster-name` resource tag), roughly one every
    `3m10s`, every one `TargetCapacitySpecification.DefaultTargetCapacityType:
    spot`, every one returning `aws-status-code: 200` with a per-instance-type
    fleet error `UnfulfillableCapacity` -- never a single real `on-demand`
    attempt.
  - A separate *dry-run* `CreateFleet` for the same instance type, issued at
    the very start, set `DefaultTargetCapacityType: on-demand` and returned
    `"errorCode":"Client.DryRunOperation"`,
    `"errorMessage":"Request would have succeeded, but DryRun flag is set."`
    -- on-demand capacity was confirmed available the whole time this
    NodePool kept retrying spot only.
  - The `~3m10s` cadence between retries is consistent with the AWS cloud
    provider's own unavailable-offerings cache TTL (3 minutes), which is
    directly cited, with its exact source line, in a closed upstream report
    of the same cache behavior
    ([kubernetes-sigs/karpenter#2275](https://github.com/kubernetes-sigs/karpenter/issues/2275)).
    *What is directly observed is the three bullets above (timing, request
    parameters, response codes); the explanation of **why** Karpenter
    re-selects spot every time that cache entry expires -- its own
    price-based offering ranking has no second instance type to diversify
    across once the sole offering's cache entry clears, so the cheaper
    (spot) option looks viable again and is re-tried -- is this
    repository's own inference from the evidence and from the cited
    upstream issues, not something confirmed by reading Karpenter's own
    scheduling source directly.*
  - This matches the top-level symptom of
    [aws/karpenter-provider-aws#9616](https://github.com/aws/karpenter-provider-aws/issues/9616)
    ("a NodePool with `capacity-type In [spot, on-demand]` keeps retrying
    the same (spot) capacity type and never falls back to on-demand"), but
    that report's own root cause is a *different* code path -- an
    API-level `CreateFleet` error (e.g. `InternalError`) that bypasses the
    unavailable-offerings cache entirely, so no offering is ever marked
    unavailable at all. Every real attempt observed here returned a normal
    `200` status with a per-instance-type fleet error, which the AWS
    provider's own cache-update path does walk (consistent with the
    observed `~3m10s` cache-driven cadence) -- the opposite starting
    condition from #9616's bypassed-cache case, arriving at the same
    "fallback never engages" outcome by a different route. No upstream
    report matching this exact route (cache populated and expiring
    normally, capacity-type fallback still never taken for a
    single-instance-type pool) was found; see #28 for whether one is
    worth filing.
  - `pool.capacityType: on-demand` instead of `flex` was tried next as a
    workaround, once a `NodePool`'s own `pool.requirements` narrow it to a
    single instance type and the verification does not need spot
    specifically. On a real run it failed a different way, now root
    caused: `aws pricing get-products` for `trn2.3xlarge` returns an
    **empty `PriceList` in every region checked**, including `us-east-1` --
    AWS has not published an on-demand price for this instance type at
    all yet. This matches
    [aws/karpenter-provider-aws#3585](https://github.com/aws/karpenter-provider-aws/issues/3585)
    ("Support Preview Instance Types"): a new instance type can show up in
    `DescribeInstanceTypes`/`DescribeInstanceTypeOfferings` and pass a
    dry-run `CreateFleet`, but with no `pricing.GetProducts` entry,
    Karpenter's own price-based allocation strategy (`lowest-price` for
    on-demand, confirmed in this chart's own `CreateFleet` request
    parameters) can never select it for a real launch -- Karpenter issued
    only `DryRunOperation` `CreateFleet` calls (every one reporting it
    would have succeeded) and zero real ones for the full 30-minute wait.
    Spot uses a different data source (EC2's own live Spot Price History,
    not the centralized Price List API), which does have data for
    `trn2.3xlarge`, so spot is the *only* capacity type Karpenter can
    actually launch this instance type through right now -- `flex`'s own
    "sticks to spot" behavior (above) is therefore not a preference
    artifact to route around for this instance type, it is the only
    structurally available path, until AWS publishes the missing price.
    This chart renders either `capacityType` value; whether a given
    instance type has a usable on-demand path at all is outside this
    chart's own control.

## Confirmed on real hardware

- **2026-12-31, `g4dn.xlarge`, NVIDIA GPU visibility leak (issue #162), the
  one-field/two-`EC2NodeClass` design.** A secure-by-default pool
  (`nvidiaVisibility` left unset) launched a real node whose
  `EC2NodeClass` resolved to the `-nvfixed` object as designed, and
  whose on-disk `config.toml` read back both required keys active, not
  commented out. A Pod correctly requesting `nvidia.com/gpu: "1"` got
  its GPU; a second Pod on the *same* node, image
  `nvidia/cuda:12.6.3-base-ubuntu22.04`, requesting zero
  `nvidia.com/gpu` and setting `NVIDIA_VISIBLE_DEVICES=all` explicitly
  (equivalent to the Issue's own reproduction, whose image sets the same
  variable through its own base image rather than this Pod's own spec),
  had no `nvidia-smi` binary and no `/dev/nvidia*` device node inside its
  container at all -- the leak does not reproduce once the fix is
  active, side by side with a legitimately GPU-requesting Pod on the
  identical node.
  - **The explicit branch, not only the default.** The `dp-34-jobset-r1`
    cell's own pool, separate from the one above, set
    `nvidiaVisibility: fixed` explicitly rather than leaving it unset.
    Its `EC2NodeClass` resolved to its own `-nvfixed` object, its own
    label read `whole-fixed`, and its `config.toml` read back the same
    two required keys active. A Pod correctly requesting
    `nvidia.com/gpu: "1"` got its GPU; a second Pod on the same node,
    same image, same explicit `NVIDIA_VISIBLE_DEVICES=all`, again had
    no `nvidia-smi` binary and no `/dev/nvidia*` device node -- the
    explicit value behaves identically to the default, not merely by
    reading the template.
  - **Full mechanism revert, continuing on `dp-34-jobset-r1`'s own pool
    (the explicit-`fixed` cell above; this single pool was the only
    device-plugin pool on the test cluster, so reverting it alone
    already satisfied "every pool is legacy and drained"), GPU-requesting
    Pod confirmed at each step -- the replacement itself forced by hand,
    not observed from Karpenter's own drift detection.** The
    already-running node's
    own label, re-read immediately after patching the `NodePool` to the
    legacy values, was still unchanged (`whole-fixed`), with its GPU Pod
    still working; that only shows the node had not been replaced *yet*
    at that one moment, not that Karpenter leaves it alone, since the
    same patch is exactly the kind of `NodePool` spec change that makes
    Karpenter mark a pool's running nodes as drifted (see "One real,
    one-time consequence" above). The `NodeClaim` was then deleted by hand
    to force a replacement rather than waiting for Karpenter's own
    drift-driven disruption to act on its own schedule -- a stand-in for
    that mechanism, not a live capture of it. The forced replacement
    landed under the plain (no-`userData`) object, labeled `whole` (no
    `-fixed` suffix), whose own `config.toml` read back the AMI's
    untouched, commented-out defaults, and which still ran a
    GPU-requesting Pod correctly. Removing the addon's own `-fixed`
    `config.map` entries afterward (once no node referenced them) left
    that *already-running* Pod's GPU access working, unchanged -- a
    running Pod keeps the device it already has regardless of the
    `config.map` edit, so this does not by itself show a *newly
    scheduled* Pod would still get a GPU after this step; the config-map
    edit changes only the device plugin's own sharing-strategy
    advertisement, not the per-node toolkit fix this issue is actually
    about (unaffected by `config.map` sync order either way, as noted
    above), but a fresh Pod was not separately scheduled to confirm this
    directly.
  - **Injected real edit failure, replacement loop.** A read-only bind
    mount of `/etc/nvidia-container-runtime` onto itself (enforced by
    the kernel's own mount flags, which root cannot bypass -- the real,
    otherwise-unmodified script still ran as root under `cloud-init`)
    made the edit fail on every launch attempt: every launched
    `NodeClaim` stayed `Unknown`/never-`Ready` and was replaced by
    Karpenter, observed directly as four short-lived `NodeClaim`s in
    quick succession, none ever becoming a real `Node`, before the pool
    was deleted to stop the loop.
  - Every EC2 instance, `NodePool`, `EC2NodeClass`, `ResourceFlavor`,
    namespace and Helm release this verification created was deleted
    and confirmed gone afterward (`aws ec2 describe-instances` showing
    every instance `terminated`; `kubectl get` returning `NotFound` for
    every object name used).
  - **`systemctl mask kubelet` itself fails on the pinned AMI, confirmed,
    and the escalation it triggers is confirmed too.** A manual run of
    `systemctl mask kubelet` directly on this same AMI, outside the
    script, reported "File ... already exists" and exit 1 --
    `kubelet.service` on this AMI is a real, non-symlink file directly
    at `/etc/systemd/system/kubelet.service`, not the usual path an
    `/etc` override would shadow. A standalone instance on this same
    AMI, never joined to Kubernetes, then hit `fail_closed()` for real (a
    read-only bind mount made its own `mktemp` staging step fail); the
    script's own call to `systemctl mask kubelet` redirects that
    command's stdout and stderr to `/dev/null` and logs only its own
    line, captured in this boot's log: `[nvidia-toolkit-config] WARNING:
    systemctl mask kubelet failed (exit 1) -- escalating to a direct
    /dev/null symlink over its real unit file`. The script's own
    escalation ran next: after `shutdown -h now` stopped the instance, it
    was restarted (cloud-init does not rerun) and read back directly:
    `/etc/systemd/system/kubelet.service` is now a symlink to
    `/dev/null`, `systemctl is-enabled kubelet` reports `masked`, and
    `systemctl start kubelet` is refused ("Unit kubelet.service is
    masked"). The log carried exactly one `FATAL` line, not two --
    `fail_closed()`'s own diagnostic read of `systemctl is-enabled
    kubelet` (itself exit 1 for a masked unit, by systemd's own design)
    does not re-enter `fail_closed()` through the `ERR` trap a second
    time.

- **2026-11-22, `p4d.24xlarge` x2, `pool.networkInterfaces` multi-card EFA array (case 3: every
  card EFA-capable, same shape as `p5.48xlarge`/`p5e.48xlarge`/`p5en.48xlarge` -- see
  [#50](https://github.com/littlemex/distai-platform/issues/50)).** Run as a stand-in for the
  upcoming `p5en.48xlarge` x2 Capacity Block, on `spot` capacity, a disposable foundation cell in
  `ap-northeast-1`, to find chart/admission defects before the real block (`helm template` alone
  cannot catch an admission-webhook rejection -- the same lesson the foundation layer's own real run
  already drew for `node.kubernetes.io/instance-type`). `pool.requirements` used
  `node.kubernetes.io/instance-type` (never `karpenter.k8s.aws/instance-type`, which Karpenter's own
  admission webhook rejects) with a single value; `pool.networkInterfaces` was the 5-entry array
  `{0,0,interface}`, `{0,1,efa-only}`, `{1,1,efa-only}`, `{2,1,efa-only}`, `{3,1,efa-only}`
  (`p4d.24xlarge` has 4 network cards, all 4 EFA-capable).
  - `helm upgrade --install` against a real cluster rendered a valid `EC2NodeClass`/`NodePool`/
    `ResourceFlavor`; both reached `Ready: True`.
  - A pending workload (2 Pods, one per host, 8x `nvidia.com/gpu` and 4x `vpc.amazonaws.com/efa`
    each) triggered two real `NodeClaim`s, both `Launched: True` within under a minute, both real
    `p4d.24xlarge` Spot instances.
  - `aws ec2 describe-instances` on a launched instance confirmed all 5 interfaces `in-use` at the
    exact `NetworkCardIndex`/`DeviceIndex` requested (plus the usual extra pod-networking ENI the
    VPC CNI attaches after boot, unrelated to this array).
  - On the real node: `lspci` listed 4 `Elastic Fabric Adapter (EFA)` devices; `ls
    /sys/class/infiniband` listed exactly 4 `rdmap*` devices; the `efa` kernel module was loaded.
    `nvidia.com/gpu` allocatable was `8` on both nodes with no extra add-on
    (`accel-nvidia-device-plugin` alone was enough).
  - `vpc.amazonaws.com/efa` allocatable required a separate `aws-efa-k8s-device-plugin` DaemonSet
    (this chart's own `networkInterfaces` field only asks EC2 to attach the hardware; nothing in
    this repository yet advertises it as a Kubernetes extended resource). Mounting only
    `/var/lib/kubelet/device-plugins` was not enough -- the plugin logged "No devices found" and
    exited clean (`Completed`, not `CrashLoopBackOff`, which reads as a quiet success at a glance).
    It also needs `/sys` and `/dev` mounted into the container and `securityContext.privileged:
    true`; with all three, it found all 4 devices on both nodes and `vpc.amazonaws.com/efa`
    allocatable read `4`.
  - A real 2-node, 16-GPU `all_reduce_perf` (OpenMPI, `FI_PROVIDER=efa`) completed end to end over
    `NET/Libfabric/.../GDRDMA` (confirmed in the NCCL log -- not a sockets fallback), 0 out-of-bounds
    values, ~76.7 GB/s bus bandwidth at a 2 GiB message size.
  - `fi_info -p efa 2>&1 | grep -c "^provider: efa"` printed 12, not 4, on this libfabric build
    (`version: 206.0` lists each physical device under both the `efa-direct` and classic `efa`
    fabrics, 3 provider lines per device) -- a reminder that this specific one-liner is
    libfabric-version-dependent; `ls /sys/class/infiniband | wc -l` (or counting unique `domain:`
    names with the `-rdm`/`-dgrm` suffix stripped) is the version-independent check.
  - Dedicated GPU, EFA-aware teardown was not exercised beyond this run's own terminate +
    `terraform destroy` + an independent AWS-API leftover sweep (zero instances, ENIs, volumes,
    launch templates or placement groups left under this run's own tags/prefix afterward).
