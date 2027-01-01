{{/*
capacity-pool.capacityTypeValues: the karpenter.sh/capacity-type values
list for pool.capacityType, as a JSON array. One release declares exactly
one capacity type (#17: reserved capacity never shares a NodePool with
spot or on-demand capacity), so there is no shape here that mixes
"reserved" with anything else.
*/}}
{{- define "capacity-pool.capacityTypeValues" -}}
{{- $ct := required "pool.capacityType is required (on-demand, reserved or flex)" .Values.pool.capacityType -}}
{{- if eq $ct "on-demand" -}}
{{- list "on-demand" | toJson -}}
{{- else if eq $ct "reserved" -}}
{{- list "reserved" | toJson -}}
{{- else if eq $ct "flex" -}}
{{- list "spot" "on-demand" | toJson -}}
{{- else -}}
{{- fail (printf "pool.capacityType must be one of on-demand, reserved, flex (got %q)" $ct) -}}
{{- end -}}
{{- end -}}

{{/*
capacity-pool.requirements: the NodePool's requirements list, as a JSON
array: the karpenter.sh/capacity-type entry generated from
pool.capacityType first, then pool.requirements as given. A
karpenter.sh/capacity-type entry inside pool.requirements is rejected, so
pool.capacityType stays the only place the capacity type is declared.
*/}}
{{- define "capacity-pool.requirements" -}}
{{- range .Values.pool.requirements -}}
{{- if eq .key "karpenter.sh/capacity-type" -}}
{{- fail "pool.requirements must not contain karpenter.sh/capacity-type; set pool.capacityType instead" -}}
{{- end -}}
{{- end -}}
{{- $ct := dict "key" "karpenter.sh/capacity-type" "operator" "In" "values" (include "capacity-pool.capacityTypeValues" . | fromJsonArray) -}}
{{- prepend .Values.pool.requirements $ct | toJson -}}
{{- end -}}

{{/*
capacity-pool.taints: every NodePool taint this release declares, as a
JSON array of {key, value, effect}. accelerator.taint and
tenancy.teamTaint both feed this one list; an entry whose key is empty is
skipped. nodepool.yaml renders the list as NodePool taints and
resourceflavor.yaml mirrors the same list as ResourceFlavor tolerations,
so the two can never disagree.
*/}}
{{- define "capacity-pool.taints" -}}
{{- $sources := list
      (dict "name" "accelerator.taint" "taint" (default (dict) (default (dict) .Values.accelerator).taint))
      (dict "name" "tenancy.teamTaint" "taint" (default (dict) (default (dict) .Values.tenancy).teamTaint)) -}}
{{- $out := list -}}
{{- $seen := dict -}}
{{- range $sources -}}
{{- $t := .taint -}}
{{- if $t.key -}}
{{- if not (has $t.effect (list "NoSchedule" "PreferNoSchedule" "NoExecute")) -}}
{{- fail (printf "%s.effect must be one of NoSchedule, PreferNoSchedule, NoExecute (got %q)" .name (toString $t.effect)) -}}
{{- end -}}
{{- /*
#22 Decision 3 accepts a team-exclusive toleration only with a value
equal to the team's own label, never a bare "operator: Exists" (#63,
filed as #56): an empty tenancy.teamTaint.value would otherwise render
exactly that (the entry below only sets "value" when $t.value is
truthy), making a "team-exclusive" pool soft - any pod tolerating the
bare key, from any team, gets in. accelerator.taint has no such rule
(an accelerator-class toleration without a specific value is the
intended shape there: any pod requesting the device, from whichever
team, may use it), so this check is scoped to tenancy.teamTaint only.
*/}}
{{- if and (eq .name "tenancy.teamTaint") (not $t.value) -}}
{{- fail "tenancy.teamTaint.value is required when tenancy.teamTaint.key is set (#22 Decision 3: a team-exclusive taint must name the team, never a bare operator: Exists)" -}}
{{- end -}}
{{- $id := printf "%s:%s" $t.key $t.effect -}}
{{- if hasKey $seen $id -}}
{{- fail (printf "%s repeats the taint key %q with effect %s already set by %s" .name $t.key $t.effect (get $seen $id)) -}}
{{- end -}}
{{- $_ := set $seen $id .name -}}
{{- $entry := dict "key" $t.key "effect" $t.effect -}}
{{- if $t.value -}}
{{- $_ := set $entry "value" (toString $t.value) -}}
{{- end -}}
{{- $out = append $out $entry -}}
{{- end -}}
{{- end -}}
{{- $out | toJson -}}
{{- end -}}

{{/*
capacity-pool.startupTaints: pool.startupTaints as a validated JSON array
of {key, value, effect} (#96). Unlike capacity-pool.taints above
(accelerator.taint, tenancy.teamTaint), this list is a plain pass-through
of whatever the pool declares -- not derived from any other field -- and
is rendered on the NodePool only, never mirrored as a ResourceFlavor
toleration: a startup taint is a node-readiness gate every Pod eventually
tolerates once something external (gitops/addons/vigil-controller) removes
it, not a tenancy or accelerator-class scheduling boundary Kueue admits
against. Validated the same way capacity-pool.taints validates effect (an
early, render-time failure instead of a later apply-time one) plus a
within-list duplicate-key-and-effect check, since Kubernetes itself
rejects two taints with the same key and effect on one NodePool.
*/}}
{{- define "capacity-pool.startupTaints" -}}
{{- $out := list -}}
{{- $seen := dict -}}
{{- range .Values.pool.startupTaints -}}
{{- if not .key -}}
{{- fail "pool.startupTaints entries must set key" -}}
{{- end -}}
{{- if not (has .effect (list "NoSchedule" "PreferNoSchedule" "NoExecute")) -}}
{{- fail (printf "pool.startupTaints entries' effect must be one of NoSchedule, PreferNoSchedule, NoExecute (got %q for key %q)" (toString .effect) .key) -}}
{{- end -}}
{{- $id := printf "%s:%s" .key .effect -}}
{{- if hasKey $seen $id -}}
{{- fail (printf "pool.startupTaints repeats the taint key %q with effect %s" .key .effect) -}}
{{- end -}}
{{- $_ := set $seen $id true -}}
{{- $entry := dict "key" .key "effect" .effect -}}
{{- if .value -}}
{{- $_ := set $entry "value" (toString .value) -}}
{{- end -}}
{{- $out = append $out $entry -}}
{{- end -}}
{{- $out | toJson -}}
{{- end -}}

{{/*
capacity-pool.annotations: the metadata.annotations block shared by the
NodePool and the ResourceFlavor. Provenance only: no template branches on
accelerator.resourceName's value. Renders nothing when it is empty.
*/}}
{{- define "capacity-pool.annotations" -}}
{{- $name := (default (dict) .Values.accelerator).resourceName -}}
{{- if $name -}}
annotations:
  distai.dev/accelerator-resource-name: {{ $name | quote }}
{{- end -}}
{{- end -}}

{{/*
capacity-pool.nvidia162 (issue #162, "one field, one object switch"): one
field, accelerator.nvidiaVisibility, drives BOTH halves of the NVIDIA
GPU-visibility fix together -- the nvidia.com/device-plugin.config label
value on the NodePool AND which of two differently-named EC2NodeClass
objects that same NodePool's nodeClassRef points to. Both
templates/nodepool.yaml and templates/ec2nodeclass.yaml call this helper
and `fromJson` its output, so there is exactly one place this is derived,
never two independently-maintained copies that could disagree.

Scope is exactly accelerator.methodLabel.key ==
"distai.dev/nvidia-gpu-method" AND .value == "device-plugin" -- both,
never the value alone. A Neuron pool's own method label
(accelerator.methodLabel.key: distai.dev/neuron-method) also carries
value: device-plugin (#19 Decision 2's own opt-in value, shared by every
vendor's method label), so checking .value in isolation would also match
every Neuron-method pool and wrongly put it in scope for an NVIDIA-only
fix: the Trainium cell's own key (distai.dev/neuron-method) is what this
chart must tell apart from the NVIDIA cells' key
(distai.dev/nvidia-gpu-method), not the shared value both carry. With
both checked, a CPU, Neuron or DRA-method pool, or this chart's own
static-check-method test fixture, is untouched: isDevicePlugin is false,
nvidiaVisibility must be unset, and every other field below is
irrelevant to those pools (ec2nodeclass.yaml and nodepool.yaml both
render their pre-#162 shape whenever isDevicePlugin is false, independent
of these other fields).

For a device-plugin-method pool, this chart fails the render instead of
guessing for any combination it cannot derive cleanly:
  - accelerator.nvidiaVisibility must be "", "fixed" or "legacy" -- any
    other string is rejected.
  - accelerator.sharingLabel.key, if set at all, must be exactly
    "nvidia.com/device-plugin.config" -- the device-plugin's own label
    key is not a pool's choice; this chart sets it, a pool only ever
    supplies the base name (sharingLabel.value) this chart suffixes.
  - accelerator.sharingLabel.value must not itself end in "-fixed" --
    this chart derives that suffix from nvidiaVisibility; a pool that
    spelled it in the base name would get "<base>-fixed-fixed" (resolves
    to "fixed", a label no config.map entry carries) or "<base>-fixed"
    paired with the plain, un-edited EC2NodeClass (resolves to "legacy",
    a device-plugin config asking for volume-mounts on a node whose
    toolkit was never set to honor them, so a correctly-requesting Pod
    can get no GPU) -- both fail the render rather than render either.
Unset ("") resolves to "fixed": issue #162's own secure-by-default,
closing the leak for every device-plugin pool unless a pool explicitly
opts out with nvidiaVisibility: legacy (documented in this chart's own
README's "NVIDIA GPU visibility leak" section).
accelerator.nvidiaVisibility: "fixed" set explicitly on a pool whose
methodLabel is NOT device-plugin is also rejected: there is nothing for
"fixed" to mean on a DRA/CPU/Neuron pool today (no EC2NodeClass pair, no
device-plugin.config label to suffix), so accepting it would silently do
nothing while looking like an opt-in.

base (the un-suffixed config name, e.g. "whole", "mps-2") comes from
accelerator.sharingLabel.value, defaulting to "whole" (upstream's own
unmodified default) when unset -- unchanged from the pre-#162 meaning of
that field. labelValue is base, or base + "-fixed" when visibility
resolves to "fixed" -- this chart derives the suffix; a pool's own values
never spell "-fixed" themselves (the render fails above if one tries) --
there is exactly one field to set, and the chart derives both halves or
fails.

legacyClassName is always .Values.pool.name (identical to every pool's
EC2NodeClass name before issue #162 existed, so a node that already
exists keeps resolving the same object by the same name across an
upgrade to this chart version). fixedClassName is pool.name + "-nvfixed"
-- a different name, not a different field on the same object: Karpenter
reads nodeClassRef.name and this label from the one NodePool object a
pool's own single nvidiaVisibility edit updates together, in one API
write, so there is no window where a NodeClaim could combine the new
userData with the old label or vice versa. ec2nodeclass.yaml renders
legacyClassName for every device-plugin-method pool. One rule decides
fixedClassName (check_chart_renders.py calls the equivalent condition
want_fixed_nc_rendered; ec2nodeclass.yaml's own check is
$amiFamilySupported together with $nv.visibility): on a supported
amiFamily, fixedClassName renders regardless of nvidiaVisibility, so
both names stay present and flipping nvidiaVisibility there alone never
makes Helm prune the EC2NodeClass a node still references. On an
amiFamily the toolkit script is not verified for, a "legacy" pool
renders only legacyClassName -- fixedClassName never exists there at
all, not even transiently, since a "fixed" pool on that same family
fails the render instead of producing it; there is therefore no state
on an unsupported amiFamily where fixedClassName has rendered and a
later flip to "legacy" retires it. fixedClassName must also stay at or under
63 characters -- the length Kubernetes caps a label value at, and this
name is written as both an EC2NodeClass object name and, through
Karpenter's own node-labeling convention, a node label value -- so the
render fails rather than ship a pool.name that silently stops working
only once "-nvfixed" pushes it past that limit.
*/}}
{{- define "capacity-pool.nvidia162" -}}
{{- $acc := default (dict) .Values.accelerator -}}
{{- $methodLabel := default (dict) $acc.methodLabel -}}
{{- $isDevicePlugin := and (eq (toString $methodLabel.key) "distai.dev/nvidia-gpu-method") (eq (toString $methodLabel.value) "device-plugin") -}}
{{- $rawVisibility := toString (default "" $acc.nvidiaVisibility) -}}
{{- if not (has $rawVisibility (list "" "fixed" "legacy")) -}}
{{- fail (printf "capacity-pool: accelerator.nvidiaVisibility must be \"\", \"fixed\" or \"legacy\" (got %q)" $rawVisibility) -}}
{{- end -}}
{{- if and (not $isDevicePlugin) (ne $rawVisibility "") -}}
{{- fail (printf "capacity-pool: accelerator.nvidiaVisibility (%q) only has meaning when accelerator.methodLabel.key is \"distai.dev/nvidia-gpu-method\" and .value is \"device-plugin\" (got methodLabel.key %q, methodLabel.value %q -- a Neuron-method pool also carries value \"device-plugin\" with a different key, and is not in scope) -- leave it unset for any other method" $rawVisibility (toString $methodLabel.key) (toString $methodLabel.value)) -}}
{{- end -}}
{{- $out := dict "isDevicePlugin" $isDevicePlugin -}}
{{- if $isDevicePlugin -}}
{{- $sharingLabel := default (dict) $acc.sharingLabel -}}
{{- if and $sharingLabel.key (ne (toString $sharingLabel.key) "nvidia.com/device-plugin.config") -}}
{{- fail (printf "capacity-pool: a device-plugin-method pool's accelerator.sharingLabel.key must be \"nvidia.com/device-plugin.config\" (got %q) -- this chart sets the key; a pool only supplies sharingLabel.value as the base config name" (toString $sharingLabel.key)) -}}
{{- end -}}
{{- $base := "whole" -}}
{{- if and $sharingLabel.value (ne (trim (toString $sharingLabel.value)) "") -}}
{{- $base = trim (toString $sharingLabel.value) -}}
{{- end -}}
{{- if hasSuffix "-fixed" $base -}}
{{- fail (printf "capacity-pool: accelerator.sharingLabel.value must not end in \"-fixed\" (got %q) -- this chart derives that suffix itself from accelerator.nvidiaVisibility; a pool's own value is always the un-suffixed base name" $base) -}}
{{- end -}}
{{- $visibility := "fixed" -}}
{{- if eq $rawVisibility "legacy" -}}
{{- $visibility = "legacy" -}}
{{- end -}}
{{- $labelValue := $base -}}
{{- if eq $visibility "fixed" -}}
{{- $labelValue = printf "%s-fixed" $base -}}
{{- end -}}
{{- $fixedClassName := printf "%s-nvfixed" (.Values.pool.name | toString) -}}
{{- if gt (len $fixedClassName) 63 -}}
{{- fail (printf "capacity-pool: pool.name %q is too long once \"-nvfixed\" is appended (%d characters, must be <= 63 -- Kubernetes caps a label value at 63 characters, and Karpenter writes this name as a node label)" (.Values.pool.name | toString) (len $fixedClassName)) -}}
{{- end -}}
{{- $_ := set $out "visibility" $visibility -}}
{{- $_ := set $out "base" $base -}}
{{- $_ := set $out "labelValue" $labelValue -}}
{{- $_ := set $out "legacyClassName" (.Values.pool.name | toString) -}}
{{- $_ := set $out "fixedClassName" $fixedClassName -}}
{{- if eq $visibility "fixed" -}}
{{- $_ := set $out "activeClassName" $fixedClassName -}}
{{- else -}}
{{- $_ := set $out "activeClassName" (.Values.pool.name | toString) -}}
{{- end -}}
{{- end -}}
{{- $out | toJson -}}
{{- end -}}
