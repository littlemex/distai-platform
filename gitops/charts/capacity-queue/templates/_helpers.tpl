{{/*
capacity-queue.validatedFlavors: clusterQueue.flavors, validated and
returned as a JSON array of {name, cpuQuota, memQuota, acceleratorQuota},
in the exact order given (issue #170: order is the fallback preference,
most preferred first). Fails the render on:
  - fewer than one entry;
  - an entry with an empty resourceFlavor;
  - two entries naming the same resourceFlavor (Kueue's own
    .spec.resourceGroups[*].flavors.name must be unique within one
    ClusterQueue, same reasoning as capacity-pool.taints' own duplicate
    check for NodePool taints);
  - entries that disagree on whether/which accelerator resource they
    cover (checked by capacity-queue.acceleratorResource below, called
    here first so a bad list fails on ONE message, not two unrelated
    ones from two separate templates).
*/}}
{{- define "capacity-queue.validatedFlavors" -}}
{{- $_ := include "capacity-queue.acceleratorResource" . -}}
{{- $flavors := .Values.clusterQueue.flavors | default list -}}
{{- if lt (len $flavors) 1 -}}
{{- fail "clusterQueue.flavors must list at least one entry" -}}
{{- end -}}
{{- $out := list -}}
{{- $seen := dict -}}
{{- range $flavors -}}
{{- $name := required "clusterQueue.flavors[].resourceFlavor is required" .resourceFlavor -}}
{{- if hasKey $seen $name -}}
{{- fail (printf "clusterQueue.flavors names %q more than once; each resourceFlavor must appear at most once in the fallback order" $name) -}}
{{- end -}}
{{- $_ := set $seen $name true -}}
{{- $out = append $out (dict
      "name" $name
      "cpuQuota" (toString (required (printf "clusterQueue.flavors[%s].cpuQuota is required" $name) .cpuQuota))
      "memQuota" (toString (default "0Gi" .memQuota))
      "acceleratorQuota" (toString (default "0" .acceleratorQuota))
    ) -}}
{{- end -}}
{{- $out | toJson -}}
{{- end -}}

{{/*
capacity-queue.acceleratorResource: the one accelerator resource name
every clusterQueue.flavors entry must agree on (or "" if none sets one).
Kueue ties coveredResources to the whole resourceGroup, not per flavor
(https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/#resource-groups):
a resourceGroup that covers the accelerator for one flavor but not
another would let a pod requesting no accelerator ride, uncounted, onto
whichever flavor's own tainted node it lands on -- the same failure
gitops/charts/smoke/values.yaml's own acceleratorResource comment
describes for a single flavor, here possible across flavors instead.
*/}}
{{- define "capacity-queue.acceleratorResource" -}}
{{- $flavors := .Values.clusterQueue.flavors | default list -}}
{{- $resources := list -}}
{{- range $flavors -}}
{{- $r := default "" .acceleratorResource -}}
{{- if not (has $r $resources) -}}
{{- $resources = append $resources $r -}}
{{- end -}}
{{- end -}}
{{- if gt (len $resources) 1 -}}
{{- fail (printf "clusterQueue.flavors entries disagree on acceleratorResource (got %s); every entry in one resourceGroup must cover the same accelerator resource, or none at all" (toJson $resources)) -}}
{{- end -}}
{{- if eq (len $resources) 1 -}}
{{- index $resources 0 -}}
{{- end -}}
{{- end -}}

{{/*
capacity-queue.flavorFungibility: clusterQueue.flavorFungibility,
validated, as a JSON object with only the fields actually set (an empty
object when neither is set, so the caller renders nothing and Kueue's own
CRD defaults apply -- see values.yaml's own comment on this field for
why that default is already correct for this chart's intended use).
Accepts only Kueue's two current, non-deprecated field values; the
deprecated Borrow/Preempt aliases Kueue's own API still accepts are
rejected here on purpose, consistent with this platform's own avoidance
of deprecated fields elsewhere.
*/}}
{{- define "capacity-queue.flavorFungibility" -}}
{{- $ff := .Values.clusterQueue.flavorFungibility | default dict -}}
{{- $allowed := list "MayStopSearch" "TryNextFlavor" -}}
{{- $out := dict -}}
{{- if $ff.whenCanBorrow -}}
{{- if not (has $ff.whenCanBorrow $allowed) -}}
{{- fail (printf "clusterQueue.flavorFungibility.whenCanBorrow must be one of %s (got %q)" (toJson $allowed) (toString $ff.whenCanBorrow)) -}}
{{- end -}}
{{- $_ := set $out "whenCanBorrow" $ff.whenCanBorrow -}}
{{- end -}}
{{- if $ff.whenCanPreempt -}}
{{- if not (has $ff.whenCanPreempt $allowed) -}}
{{- fail (printf "clusterQueue.flavorFungibility.whenCanPreempt must be one of %s (got %q)" (toJson $allowed) (toString $ff.whenCanPreempt)) -}}
{{- end -}}
{{- $_ := set $out "whenCanPreempt" $ff.whenCanPreempt -}}
{{- end -}}
{{- $out | toJson -}}
{{- end -}}
