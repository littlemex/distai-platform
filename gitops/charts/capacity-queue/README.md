# capacity-queue

One admin-authored Kueue `ClusterQueue` + `LocalQueue` (+, by default, its
own `Namespace`) naming an **ordered** list of `capacity-pool`
(`gitops/charts/capacity-pool`)-backed `ResourceFlavor`s, most preferred
first. This is RFC [#17](https://github.com/littlemex/distai-platform/issues/17)'s
own decided "D3 admit" layer: one real workload queue that tries one
purchase option, then the next, then the next, the way its "Workload
routes" table already specifies (`-rsv` then `-flex`; `-rsv` (ODCR) then
`-od`; `-rsv` only). Issue [#170](https://github.com/littlemex/distai-platform/issues/170)
has the full design and the facts this README assumes.

The fallback itself is Kueue's own, unmodified admission behavior, not
anything this chart's templates compute: Kueue assigns the first flavor
in a `ClusterQueue`'s `.spec.resourceGroups[*].flavors` list that has
enough unused `nominalQuota`, in the cluster or the `ClusterQueue`'s own
cohort ([Kueue docs, "Flavors and
Resources"](https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/#flavors-and-resources)).
This chart's only job is rendering `clusterQueue.flavors` into that list
**in the order given**, and refusing the mistakes that order depends on.

Not a team-allocation chart: it renders no `Cohort`, no per-team
guarantee/lending/borrow-limit/fair-share weight. That is issue
[#153](https://github.com/littlemex/distai-platform/issues/153) (open,
not yet built); this chart's own `clusterQueue.flavors` list is the
building block #153's own proposed values already expect (`flavors:
[trn2-rsv]`). Not a fixture either, unlike `gitops/charts/smoke`, which
is explicitly scoped as an admin smoke-test queue, "Not a team workload."
This chart is meant to back a real queue today -- an admin's own
namespace, or a team's namespace before #153 lands -- and to keep working
once #153 exists (see "Known limits" below for the one thing to change at
that point).

## Values

| Key | Required | Description |
| --- | --- | --- |
| `namespace.name` | yes | Namespace the `LocalQueue` lives in, and the only one the `ClusterQueue`'s `namespaceSelector` admits |
| `namespace.create` | no | Whether this release also creates that `Namespace`; default `true`. Set `false` once another release already owns it (see "Known limits") |
| `clusterQueue.name` | yes | `ClusterQueue` name |
| `clusterQueue.flavors` | yes, at least one entry | Ordered list of `{resourceFlavor, cpuQuota, memQuota, acceleratorResource, acceleratorQuota}`, most preferred first. See values.yaml's own comment for every field and every render-time check |
| `clusterQueue.flavorFungibility.whenCanBorrow` | no | `MayStopSearch` or `TryNextFlavor`; empty (default) omits the field, so Kueue's own CRD default (`MayStopSearch`) applies |
| `clusterQueue.flavorFungibility.whenCanPreempt` | no | `MayStopSearch` or `TryNextFlavor`; empty (default) omits the field, so Kueue's own CRD default (`TryNextFlavor`) applies |
| `localQueue.name` | yes | `LocalQueue` name (its own `spec.clusterQueue` always points at `clusterQueue.name`, so the two names may differ) |

## Why no `flavorFungibility` override is usually needed

With every flavor's own `nominalQuota` sized to its own `capacity-pool`
release and no cohort to borrow from (this chart's own intended shape,
before #153), "can borrow" and "can preempt" are never reachable in the
first place. Kueue's own `FlavorFungibility` search starts by looking,
across the ordered list, for *some* flavor the workload fits in without
borrowing or preempting at all, and selects that one immediately,
regardless of `flavorFungibility`'s own settings ([Kueue docs,
"FlavorFungibility"](https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/#flavorfungibility)).
That first, unconditional scan across `clusterQueue.flavors`, in order,
*is* the purchase-option fallback this chart exists for. Set
`flavorFungibility` only once a cohort (#153) makes borrowing/preemption
reachable on this queue and the admin wants `TryNextFlavor` on one or
both fields instead of Kueue's own mixed defaults.

## Why not Karpenter `NodePool.spec.weight`

Karpenter's own `.spec.weight` orders `NodePool`s a pod could still land
on ([Karpenter docs, "Weighted
NodePools"](https://karpenter.sh/docs/concepts/scheduling/#weighted-nodepools)).
By the time Kueue admits a pod through one of this chart's flavors, that
pod's own `nodeSelector` already names exactly one `NodePool` --
`capacity-pool`'s own `ResourceFlavor` sets `nodeLabels:
karpenter.sh/nodepool: <pool name>`
(`gitops/charts/capacity-pool/templates/resourceflavor.yaml`). Karpenter
never sees more than one eligible `NodePool` for that pod, so `.spec.weight`
has nothing left to order: the fallback has already happened, one layer
up, in Kueue.

## Known limits

- This chart validates `clusterQueue.flavors` structurally (non-empty, no
  duplicate names, one shared accelerator resource across the list) but
  never checks that a named `resourceFlavor` actually exists, or that its
  `nominalQuota` here matches the `capacity-pool` release's own
  `pool.limits` -- the same class of not-cross-checked drift
  `capacity-pool`'s own README already names for its one flavor.
- `flavorFungibility` is validated independently of whether this
  `ClusterQueue` is ever placed in a cohort; setting `TryNextFlavor` today,
  with no cohort, renders correctly but changes nothing Kueue would not
  already do (see "Why no override is usually needed" above).
- `namespace.create: true` (the default) makes this chart the sole owner
  of a brand-new `Namespace`. Once issue #153's team-allocation chart
  exists and creates a team's own namespace, point both releases at the
  same `namespace.name` and set `namespace.create: false` on this chart
  (or on whichever of the two is applied second) -- two Argo CD
  Applications each rendering the same `Namespace` object both claim
  prune ownership of it, and only one of them should ever create it.
- Real-cluster verification (issue #170's own acceptance criteria) used
  two plain CPU `ResourceFlavor`s, not an accelerator-tainted one and not
  a real ODCR/Capacity Block-backed reservation; see this chart's own PR
  for exactly what ran, and the "Confirmed on real hardware" section
  below for what it showed.

## Confirmed on real hardware

**Ordered fallback itself, confirmed on real hardware** (`ap-northeast-1`,
a pre-existing multi-tenant EKS cluster already running Kueue `v0.20.2`
(`v1beta2` API, same API version this chart's own templates render),
2026-12-29): this chart was `helm template`-d with no edits and applied
as-is -- one `Namespace`, one two-flavor `ClusterQueue`
(`dp170-small` then `dp170-large`, 1 CPU / 1Gi quota each, most
preferred first), one `LocalQueue` -- alongside two plain `ResourceFlavor`s
named by `clusterQueue.flavors`. Two identical `suspend: true` `Job`s
(1 CPU / 1Gi request each) were submitted to the same `LocalQueue` back to
back:

- Job 1's `Workload` was admitted with `podSetAssignments[].flavors` ==
  `dp170-small` (the first flavor, with quota to spare) and its Pod
  scheduled and ran (`Running`, `1/1 Ready`) on an existing, otherwise-idle
  node, consuming no new capacity.
- With `dp170-small`'s 1 CPU of quota now fully reserved by Job 1, Job 2's
  `Workload` was admitted with `podSetAssignments[].flavors` == `dp170-large`
  -- Kueue's own admission controller chose the second flavor on its own,
  exactly matching the "assigns the first flavor ... that has enough unused
  `nominalQuota`" behavior this README's own first section cites, with no
  controller code of this chart's own involved.
- `dp170-large`'s `ResourceFlavor` carried one `nodeLabels` entry matching no
  real node on that cluster, by design: it kept Job 2's Pod from ever
  actually landing anywhere, so this check only ever risked the one real
  node Job 1's Pod used. Job 2's Pod stayed `Pending`
  (`FailedScheduling`/`Unschedulable`, "label ... does not have known
  values"), and the cluster's own Karpenter logged the same refusal and
  started no new node for it -- confirming the safety guard, not a flaw in
  the fallback.
- All four objects (`Namespace`, `ClusterQueue`, `LocalQueue`, both
  `ResourceFlavor`s) and both `Job`s were deleted immediately afterward;
  the cluster's own node count was unchanged before and after (no scale-up
  was triggered).

**What this did not cover**: an accelerator-bearing `ResourceFlavor`
(`acceleratorResource`/`acceleratorQuota` set), a `ResourceFlavor` actually
backed by a `capacity-pool` release and a real ODCR or Capacity Block
reservation, `flavorFungibility` set to something other than Kueue's own
CRD defaults, and a cohort (issue #153, not yet built). `capacity-pool`'s
own PR [#35](https://github.com/littlemex/distai-platform/pull/35)
already covers the accelerator/ODCR/Capacity-Block side of a
`ResourceFlavor` end to end on real hardware; this chart adds no new code
on that side, only the ordered list `ClusterQueue.spec.resourceGroups[*].flavors`
renders from.
