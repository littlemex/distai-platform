#!/usr/bin/env python3
"""Semantic checks on `helm template` output of gitops/charts/capacity-pool and
gitops/charts/smoke, one rendered file per values fixture under
gitops/tests/fixtures/ (issue #27's acceptance criteria that `helm template`
alone can evidence).

0.static.sh renders every fixture into <rendered_dir> as
`fixture-<chart>-<fixture-name>.yaml` and calls this script afterwards.
This script checks what each values shape must render, including the
unchanged `on-demand-default`/`default` fixtures, which carry none of
issue #27's new values and must still render the exact same fields
`capacity-pool`/`smoke` rendered before #27, checked field by field, not
byte by byte: a checked-in golden file and a byte-level `diff` would also
fail on an unrelated base-branch rebase or a different Helm version,
neither a field regression, with no way to tell the two apart from a
byte diff alone. These checks do not have that problem; the acceptance
criterion is met at the level these checks assert, stated explicitly
since the chart's own rendered comments are not byte-identical to #25's
original (`gitops/tests/README.md`'s own assumptions section says so):

  * every capacity-pool fixture renders exactly one NodePool and one
    ResourceFlavor, joined by name and by the ResourceFlavor's
    `karpenter.sh/nodepool` node label; one rule covers every
    device-plugin-method pool (issue #162): on a supported amiFamily
    (AL2023 today), exactly TWO EC2NodeClass objects render regardless
    of the pool's own resolved accelerator.nvidiaVisibility (one always
    named pool.name with no userData, one always named
    pool.name + "-nvfixed" with userData); on an unsupported amiFamily,
    a pool resolving to "legacy" renders exactly ONE, named pool.name,
    and a pool resolving to "fixed" fails the render outright, never
    partially rendering. Every non-device-plugin pool renders exactly
    one, named pool.name, as before issue #162 existed. The NodePool's
    own nodeClassRef names whichever of the two objects a device-plugin
    pool's resolved accelerator.nvidiaVisibility selects, when two exist;
  * `pool.capacityType` sets exactly one `karpenter.sh/capacity-type`
    requirement: on-demand -> [on-demand], reserved -> [reserved] only,
    flex -> [spot, on-demand];
  * only a reserved pool has `capacityReservationSelectorTerms`, and every
    term carries the fixture's own `reservation.tags` together with
    `instanceMatchCriteria` (targeted unless the fixture sets it). The two
    must sit in the same term: selector terms are ORed, so a term with only
    `instanceMatchCriteria: targeted` would select every targeted
    reservation in the account;
  * with `accelerator`/`tenancy` unset, no taint, toleration, method label
    or accelerator annotation is rendered; with both set, each taint is on
    the NodePool and mirrored as a toleration on the ResourceFlavor, the
    method label is on the NodePool's node template, and
    `distai.dev/accelerator-resource-name` is on both objects;
  * `pool.startupTaints` (issue #96) is rendered as exactly the NodePool's
    `spec.template.spec.startupTaints` (absent or empty when unset), is not
    added to the NodePool's `taints`, and is never mirrored as a
    ResourceFlavor toleration: no toleration names a startup taint's key
    with its effect, and none would tolerate it under Kubernetes' own
    toleration matching (so a wildcard toleration cannot sneak it in);
  * the smoke chart's `clusterQueue.memQuota` becomes the memory
    `nominalQuota` of its one flavor, next to `cpuQuota`.

Expectations are read from the fixture files themselves (tags, taints,
labels), so a fixture edit cannot leave this script checking stale values.

Usage: check_chart_renders.py <fixtures_dir> <rendered_dir>
Prints one PASS/FAIL line per check; exits 1 if any failed.
"""
from __future__ import annotations

import os
import sys

import yaml

FAILURES: list[str] = []

CAPACITY_TYPE_KEY = "karpenter.sh/capacity-type"
NODEPOOL_LABEL = "karpenter.sh/nodepool"
ACCEL_ANNOTATION = "distai.dev/accelerator-resource-name"

EXPECTED_CAPACITY_TYPES = {
    "on-demand": ["on-demand"],
    "reserved": ["reserved"],
    "flex": ["spot", "on-demand"],
}


def check(label: str, condition: bool, reason: str = "") -> None:
    if condition:
        print(f"PASS {label}")
    else:
        msg = f"FAIL {label}" + (f": {reason}" if reason else "")
        print(msg)
        FAILURES.append(msg)


def load_docs(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [d for d in yaml.safe_load_all(f) if d]


def load_values(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def only(docs: list[dict], kind: str) -> list[dict]:
    return [d for d in docs if d.get("kind") == kind]


def taint_entries(values: dict) -> list[dict]:
    """The {key, value, effect, has_value} entries the fixture asks for, in
    the order the issue names them (accelerator first, then tenancy).
    has_value distinguishes "no value given" (the chart must render
    operator: Exists) from a given value (operator: Equal) -- the two are
    not interchangeable to Kubernetes."""
    out = []
    accel_taint = ((values.get("accelerator") or {}).get("taint")) or {}
    team_taint = ((values.get("tenancy") or {}).get("teamTaint")) or {}
    for t in (accel_taint, team_taint):
        if t and t.get("key"):
            has_value = "value" in t and t["value"] not in (None, "")
            out.append({
                "key": t["key"],
                "value": str(t.get("value", "")) if has_value else "",
                "effect": t["effect"],
                "has_value": has_value,
            })
    return out


def normalize_taint(t: dict) -> dict:
    """{key, effect, value?} with an absent, null or empty value dropped:
    Kubernetes treats a taint with no value and one with value "" the same,
    and this chart omits an empty value rather than rendering it."""
    out = {"key": t.get("key"), "effect": t.get("effect")}
    if t.get("value") not in (None, ""):
        out["value"] = str(t["value"])
    return out


def startup_taint_entries(values: dict) -> list[dict]:
    """The fixture's own pool.startupTaints (issue #96), normalized. Read
    from pool.startupTaints only -- never from accelerator.taint or
    tenancy.teamTaint, which are a different list with a different rule
    (those are mirrored as ResourceFlavor tolerations, these never are)."""
    pool = values.get("pool") or {}
    return [normalize_taint(t) for t in (pool.get("startupTaints") or [])]


def tolerates(tol: dict, taint: dict) -> bool:
    """Kubernetes' own toleration matching (core/v1 Toleration.ToleratesTaint):
    an empty effect matches every effect; an empty key with operator Exists
    matches every key; Exists ignores the value; Equal (the default operator)
    needs an identical value."""
    tol_effect = tol.get("effect") or ""
    if tol_effect and tol_effect != taint.get("effect"):
        return False
    operator = tol.get("operator") or "Equal"
    tol_key = tol.get("key") or ""
    if tol_key and tol_key != taint.get("key"):
        return False
    if not tol_key and operator != "Exists":
        return False
    if operator == "Exists":
        return True
    return str(tol.get("value") or "") == str(taint.get("value") or "")


def check_capacity_pool(name: str, values: dict, docs: list[dict]) -> None:
    label = f"capacity-pool[{name}]"
    pool = values.get("pool") or {}
    pool_name = pool.get("name")
    capacity_type = pool.get("capacityType", "on-demand")

    accelerator_early = values.get("accelerator") or {}
    method_early = accelerator_early.get("methodLabel") or {}
    # Scope is exactly key == "distai.dev/nvidia-gpu-method" AND value ==
    # "device-plugin" -- both, never the value alone. A Neuron-method
    # pool's own method label (key: distai.dev/neuron-method) also
    # carries value: device-plugin (#19 Decision 2's own opt-in value,
    # shared by every vendor's method label), so checking value in
    # isolation would also match a Neuron pool and wrongly expect the
    # NVIDIA-only objects from it.
    is_device_plugin = (
        str(method_early.get("key")) == "distai.dev/nvidia-gpu-method"
        and str(method_early.get("value")) == "device-plugin"
    )
    raw_visibility_early = str(accelerator_early.get("nvidiaVisibility") or "")
    resolved_visibility_early = None
    if is_device_plugin:
        resolved_visibility_early = "legacy" if raw_visibility_early == "legacy" else "fixed"
    # templates/ec2nodeclass.yaml skips the "-nvfixed" object entirely for
    # a legacy-opted-out pool on an amiFamily the toolkit script is not
    # verified for: such a pool can never
    # reach "fixed" on this family either without that render failing, so
    # there is no state it could flip to that would need the object.
    ami_families_script_supports = ("AL2023",)
    # The chart's own values.yaml defaults amiFamily to "AL2023"; a
    # fixture that omits the field entirely still renders against that
    # default, not against an empty string that would never match.
    ami_family_supported = str(values.get("amiFamily") or "AL2023") in ami_families_script_supports
    want_fixed_nc_rendered = is_device_plugin and (
        ami_family_supported or resolved_visibility_early == "fixed"
    )

    nodepools = only(docs, "NodePool")
    nodeclasses = only(docs, "EC2NodeClass")
    flavors = only(docs, "ResourceFlavor")
    want_nc_count = 2 if want_fixed_nc_rendered else 1
    check(f"{label} renders exactly one NodePool", len(nodepools) == 1, f"got {len(nodepools)}")
    check(f"{label} renders exactly {want_nc_count} EC2NodeClass object(s) "
          f"(is_device_plugin={is_device_plugin}, want_fixed_nc_rendered={want_fixed_nc_rendered})",
          len(nodeclasses) == want_nc_count, f"got {len(nodeclasses)}")
    check(f"{label} renders exactly one ResourceFlavor", len(flavors) == 1, f"got {len(flavors)}")
    others = sorted({d.get("kind") for d in docs} - {"NodePool", "EC2NodeClass", "ResourceFlavor"})
    check(f"{label} renders no other kind (zero new Kubernetes kinds, issue #27 option c)", not others, f"got {others}")
    if not (nodepools and nodeclasses and flavors):
        return
    np, rf = nodepools[0], flavors[0]

    # --- issue #162: a device-plugin pool renders two EC2NodeClass
    # objects -- pool_name (never has userData) and pool_name + "-nvfixed"
    # (always has userData, when it renders at all) -- whenever
    # want_fixed_nc_rendered holds (amiFamily supported, or the pool
    # stays on "fixed"), regardless of which one is currently referenced;
    # a legacy pool on an amiFamily this chart has not verified renders
    # only pool_name. Everyone else renders exactly one, named pool_name,
    # exactly as before issue #162 existed.
    fixed_name = f"{pool_name}-nvfixed"
    nc_by_name = {(d.get("metadata") or {}).get("name"): d for d in nodeclasses}
    if want_fixed_nc_rendered:
        check(f"{label} renders an EC2NodeClass named {pool_name!r} (legacy, no userData)",
              pool_name in nc_by_name, f"got names {sorted(nc_by_name)!r}")
        check(f"{label} renders an EC2NodeClass named {fixed_name!r} (userData present)",
              fixed_name in nc_by_name, f"got names {sorted(nc_by_name)!r}")
        if pool_name in nc_by_name:
            got_ud = (nc_by_name[pool_name].get("spec") or {}).get("userData")
            check(f"{label} EC2NodeClass {pool_name!r} has no userData",
                  not got_ud, f"got userData={got_ud!r}")
        if fixed_name in nc_by_name:
            got_ud = (nc_by_name[fixed_name].get("spec") or {}).get("userData") or ""
            check(f"{label} EC2NodeClass {fixed_name!r} userData sets both issue #162 config.toml keys",
                  "accept-nvidia-visible-devices-envvar-when-unprivileged false" in got_ud
                  and "accept-nvidia-visible-devices-as-volume-mounts true" in got_ud,
                  f"got userData={got_ud!r}")
    else:
        check(f"{label} renders exactly one EC2NodeClass named pool.name ({pool_name})",
              list(nc_by_name) == [pool_name], f"got names {sorted(nc_by_name)!r}")
        if pool_name in nc_by_name:
            got_ud = (nc_by_name[pool_name].get("spec") or {}).get("userData")
            check(f"{label} EC2NodeClass {pool_name!r} has no userData "
                  f"(not a device-plugin-method pool, or a legacy pool on an unverified amiFamily)",
                  not got_ud, f"got userData={got_ud!r}")
        if is_device_plugin:
            check(f"{label} renders no EC2NodeClass named {fixed_name!r} "
                  f"(legacy pool on an amiFamily the toolkit script is not verified for -- "
                  f"it can never reach \"fixed\" here either, so the object is never dangling)",
                  fixed_name not in nc_by_name, f"got names {sorted(nc_by_name)!r}")

    # --- the join (#17's convention) -- the NodePool/ResourceFlavor are
    # always named pool.name; the EC2NodeClass the NodePool's nodeClassRef
    # actually points to is pool.name for every non-device-plugin pool,
    # and whichever of the two issue #162 names a device-plugin pool's
    # own resolved accelerator.nvidiaVisibility selects.
    np_name = (np.get("metadata") or {}).get("name")
    rf_name = (rf.get("metadata") or {}).get("name")
    check(f"{label} NodePool/ResourceFlavor are both named pool.name ({pool_name})",
          np_name == rf_name == pool_name, f"got {np_name!r}/{rf_name!r}")
    np_spec = (np.get("spec") or {}).get("template", {}).get("spec", {}) or {}
    resolved_visibility = resolved_visibility_early
    want_active_nc_name = fixed_name if resolved_visibility == "fixed" else pool_name
    check(f"{label} NodePool's nodeClassRef names {want_active_nc_name!r} "
          f"(is_device_plugin={is_device_plugin}, resolved nvidiaVisibility={resolved_visibility!r})",
          (np_spec.get("nodeClassRef") or {}).get("name") == want_active_nc_name,
          f"got {np_spec.get('nodeClassRef')!r}")
    # Every other EC2NodeClass field (reservation/placementGroup/subnet/
    # SG/metadataOptions) is identical on both objects for a
    # device-plugin pool (templates/ec2nodeclass.yaml's own shared
    # "capacity-pool.ec2nodeclassSpec" helper renders them the same way
    # for both) -- checked against whichever one is currently active.
    nc = nc_by_name.get(want_active_nc_name) or next(iter(nc_by_name.values()))
    rf_spec = rf.get("spec") or {}
    check(f"{label} ResourceFlavor's nodeLabels['{NODEPOOL_LABEL}'] joins to the NodePool",
          (rf_spec.get("nodeLabels") or {}).get(NODEPOOL_LABEL) == np_name,
          f"got {rf_spec.get('nodeLabels')!r}")

    # --- capacity type
    reqs = [r for r in (np_spec.get("requirements") or []) if r.get("key") == CAPACITY_TYPE_KEY]
    check(f"{label} NodePool has exactly one {CAPACITY_TYPE_KEY} requirement", len(reqs) == 1, f"got {reqs!r}")
    if len(reqs) == 1:
        want = EXPECTED_CAPACITY_TYPES[capacity_type]
        got_values = [str(v) for v in (reqs[0].get("values") or [])]
        check(f"{label} {CAPACITY_TYPE_KEY} requirement is In {want} (pool.capacityType={capacity_type})",
              reqs[0].get("operator") == "In" and sorted(got_values) == sorted(want) and len(got_values) == len(want),
              f"got operator={reqs[0].get('operator')!r} values={got_values!r}")

    # --- reservation selector
    terms = (nc.get("spec") or {}).get("capacityReservationSelectorTerms")
    if capacity_type == "reserved":
        reservation = values.get("reservation") or {}
        want_tags = {str(k): str(v) for k, v in (reservation.get("tags") or {}).items()}
        want_imc = reservation.get("instanceMatchCriteria", "targeted")
        check(f"{label} EC2NodeClass has capacityReservationSelectorTerms", bool(terms), f"got {terms!r}")
        for i, term in enumerate(terms or []):
            got_tags = {str(k): str(v) for k, v in (term.get("tags") or {}).items()}
            check(f"{label} capacityReservationSelectorTerms[{i}].tags == reservation.tags {want_tags}",
                  got_tags == want_tags, f"got {term!r}")
            check(f"{label} capacityReservationSelectorTerms[{i}].instanceMatchCriteria == {want_imc!r} in the same term as the tags",
                  term.get("instanceMatchCriteria") == want_imc, f"got {term!r}")
            check(f"{label} capacityReservationSelectorTerms[{i}] does not select by id (tags only, issue #27)",
                  "id" not in term, f"got {term!r}")
    else:
        check(f"{label} EC2NodeClass has no capacityReservationSelectorTerms (capacityType={capacity_type})",
              not terms, f"got {terms!r}")

    # --- accelerator / tenancy (values only)
    want_taints = taint_entries(values)
    got_taints = [
        {
            "key": t.get("key"),
            "value": str(t.get("value", "")) if "value" in t else "",
            "effect": t.get("effect"),
            "has_value": "value" in t,
        }
        for t in (np_spec.get("taints") or [])
    ]
    got_tolerations = rf_spec.get("tolerations") or []
    np_annotations = (np.get("metadata") or {}).get("annotations") or {}
    rf_annotations = (rf.get("metadata") or {}).get("annotations") or {}
    np_template_labels = ((np.get("spec") or {}).get("template", {}).get("metadata") or {}).get("labels") or {}
    accelerator = values.get("accelerator") or {}

    check(f"{label} NodePool taints are exactly the accelerator/tenancy taints set {want_taints}",
          sorted(got_taints, key=repr) == sorted(want_taints, key=repr), f"got {got_taints!r}")
    for t in want_taints:
        want_operator = "Equal" if t["has_value"] else "Exists"
        mirrored = [
            tol for tol in got_tolerations
            if tol.get("key") == t["key"]
            and tol.get("effect") == t["effect"]
            and tol.get("operator") == want_operator
            and (want_operator == "Exists" or str(tol.get("value")) == t["value"])
            and (want_operator != "Exists" or "value" not in tol)
        ]
        check(f"{label} ResourceFlavor tolerates the NodePool taint {t['key']}:{t['effect']} "
              f"with operator {want_operator}" + (f" value {t['value']}" if t["has_value"] else " (no value)"),
              len(mirrored) == 1, f"got tolerations {got_tolerations!r}")
    check(f"{label} ResourceFlavor has no toleration beyond the mirrored taints",
          len(got_tolerations) == len(want_taints), f"got {got_tolerations!r}")

    # --- startup taints (issue #96): a node-readiness gate, never mirrored
    want_startup = startup_taint_entries(values)
    got_startup_raw = np_spec.get("startupTaints")
    got_startup = [normalize_taint(t) for t in (got_startup_raw or [])]
    if want_startup:
        check(f"{label} NodePool startupTaints are exactly pool.startupTaints {want_startup}",
              sorted(got_startup, key=repr) == sorted(want_startup, key=repr), f"got {got_startup_raw!r}")
    else:
        # Unset pool.startupTaints renders either no startupTaints key at all
        # (this chart's own convention for taints) or an empty list -- never
        # a startup taint the fixture did not ask for.
        check(f"{label} NodePool has no startupTaints (pool.startupTaints unset)",
              not got_startup_raw, f"got {got_startup_raw!r}")
    np_taint_ids = {(t.get("key"), t.get("effect")) for t in (np_spec.get("taints") or [])}
    for t in want_startup:
        check(f"{label} startup taint {t['key']}:{t['effect']} is not also a NodePool taint",
              (t["key"], t["effect"]) not in np_taint_ids, f"got taints {np_spec.get('taints')!r}")
        # The one rule that differs from accelerator.taint/tenancy.teamTaint:
        # a startup taint must NOT appear on the ResourceFlavor in any form.
        # Checked directly (by key+effect, and by whether any toleration
        # would tolerate it), not only implied by the toleration count above.
        offending = [
            tol for tol in got_tolerations
            if (tol.get("key") == t["key"] and (tol.get("effect") or "") in (t["effect"], ""))
            or tolerates(tol, t)
        ]
        check(f"{label} ResourceFlavor does not mirror the startup taint {t['key']}:{t['effect']} "
              f"(no toleration names or tolerates it)",
              not offending, f"got offending tolerations {offending!r}")

    method = accelerator.get("methodLabel") or {}
    want_labels = {}
    if method:
        want_labels[method["key"]] = str(method["value"])
    # issue #162: a device-plugin pool's nvidia.com/device-plugin.config
    # label is always the chart's own derived value (never the raw
    # accelerator.sharingLabel verbatim) -- base from
    # accelerator.sharingLabel.value (default "whole"), "-fixed" appended
    # when resolved_visibility == "fixed".
    if is_device_plugin:
        sharing = accelerator.get("sharingLabel") or {}
        base = str(sharing.get("value") or "whole")
        want_device_plugin_label = f"{base}-fixed" if resolved_visibility == "fixed" else base
        want_labels["nvidia.com/device-plugin.config"] = want_device_plugin_label
    elif (accelerator.get("sharingLabel") or {}).get("key"):
        # Not a device-plugin pool: accelerator.sharingLabel renders
        # verbatim, exactly as it did before issue #162 existed.
        sharing = accelerator["sharingLabel"]
        want_labels[sharing["key"]] = str(sharing["value"])
    # distai.dev/efa-attached (review round 5): capacity-pool's own signal
    # that this pool's EC2NodeClass actually attaches an EFA device, read from
    # pool.networkInterfaces containing an interfaceType: efa-only entry -- not from
    # whether the list is merely non-empty (a pool can list only the primary
    # "interface" entry, #50's own CEL validation requires that one but never an
    # efa-only one) and not from accelerator.methodLabel or the instance type.
    network_interfaces = pool.get("networkInterfaces") or []
    has_efa = any(str(ni.get("interfaceType")) == "efa-only" for ni in network_interfaces)
    if has_efa:
        want_labels["distai.dev/efa-attached"] = "true"
    if method:
        check(f"{label} NodePool node template carries the method label {method['key']}={method['value']}",
              np_template_labels.get(method["key"]) == str(method["value"]), f"got {np_template_labels!r}")
    if has_efa:
        check(f"{label} NodePool node template carries distai.dev/efa-attached=true (pool.networkInterfaces has an efa-only entry)",
              np_template_labels.get("distai.dev/efa-attached") == "true", f"got {np_template_labels!r}")
    else:
        check(f"{label} NodePool node template carries no distai.dev/efa-attached label (no efa-only entry in pool.networkInterfaces)",
              "distai.dev/efa-attached" not in np_template_labels, f"got {np_template_labels!r}")
    if not want_labels:
        check(f"{label} NodePool node template carries no extra labels (no accelerator.methodLabel, no EFA interface)",
              not np_template_labels, f"got {np_template_labels!r}")
    else:
        check(f"{label} NodePool node template carries exactly the expected labels {want_labels}",
              np_template_labels == want_labels, f"got {np_template_labels!r}")

    # --- expireAfter (plain pass-through, empty default renders no key)
    want_expire_after = pool.get("expireAfter") or ""
    got_expire_after = np_spec.get("expireAfter")
    if want_expire_after:
        check(f"{label} NodePool spec.template.spec.expireAfter == {want_expire_after!r} (pool.expireAfter)",
              got_expire_after == want_expire_after, f"got {got_expire_after!r}")
    else:
        check(f"{label} NodePool has no expireAfter (pool.expireAfter unset, Karpenter's own CRD default applies)",
              got_expire_after is None, f"got {got_expire_after!r}")

    # --- placementGroupSelector (single object, not a list; exactly one of
    # name/id -- the must-fail fixture for setting both never reaches here)
    placement_group = values.get("placementGroup") or {}
    want_pg_name = placement_group.get("name") or ""
    want_pg_id = placement_group.get("id") or ""
    got_pg = (nc.get("spec") or {}).get("placementGroupSelector")
    if want_pg_name:
        check(f"{label} EC2NodeClass placementGroupSelector == {{'name': {want_pg_name!r}}} (placementGroup.name)",
              got_pg == {"name": want_pg_name}, f"got {got_pg!r}")
    elif want_pg_id:
        check(f"{label} EC2NodeClass placementGroupSelector == {{'id': {want_pg_id!r}}} (placementGroup.id)",
              got_pg == {"id": want_pg_id}, f"got {got_pg!r}")
    else:
        check(f"{label} EC2NodeClass has no placementGroupSelector (placementGroup unset)",
              got_pg is None, f"got {got_pg!r}")

    resource_name = accelerator.get("resourceName")
    if resource_name:
        check(f"{label} NodePool carries annotation {ACCEL_ANNOTATION}={resource_name}",
              np_annotations.get(ACCEL_ANNOTATION) == resource_name, f"got {np_annotations!r}")
        check(f"{label} ResourceFlavor carries annotation {ACCEL_ANNOTATION}={resource_name}",
              rf_annotations.get(ACCEL_ANNOTATION) == resource_name, f"got {rf_annotations!r}")
    else:
        check(f"{label} no {ACCEL_ANNOTATION} annotation without accelerator.resourceName",
              ACCEL_ANNOTATION not in np_annotations and ACCEL_ANNOTATION not in rf_annotations,
              f"got NodePool {np_annotations!r}, ResourceFlavor {rf_annotations!r}")


def check_smoke(name: str, values: dict, docs: list[dict]) -> None:
    label = f"smoke[{name}]"
    cq_values = values.get("clusterQueue") or {}
    want_cpu = str(cq_values.get("cpuQuota", "32"))
    want_mem = str(cq_values.get("memQuota", "64Gi"))
    queues = only(docs, "ClusterQueue")
    check(f"{label} renders exactly one ClusterQueue", len(queues) == 1, f"got {len(queues)}")
    if not queues:
        return
    groups = (queues[0].get("spec") or {}).get("resourceGroups") or []
    flavors = [f for g in groups for f in (g.get("flavors") or [])]
    check(f"{label} ClusterQueue names exactly one flavor ({cq_values.get('resourceFlavor')})",
          len(flavors) == 1 and flavors[0].get("name") == cq_values.get("resourceFlavor"), f"got {flavors!r}")
    if len(flavors) != 1:
        return
    quotas = {r.get("name"): str(r.get("nominalQuota")) for r in (flavors[0].get("resources") or [])}
    check(f"{label} cpu nominalQuota == {want_cpu}", quotas.get("cpu") == want_cpu, f"got {quotas!r}")
    check(f"{label} memory nominalQuota == {want_mem} (clusterQueue.memQuota)", quotas.get("memory") == want_mem,
          f"got {quotas!r}")


# The exact fixture files this PR ships, by chart -- not "at least one":
# deleting a fixture (or a must-fail one silently starting to render) must
# fail this check, not pass it with a smaller count. Keep in step with
# gitops/tests/fixtures/*/*.yaml and 0.static.sh's own expect_render_failure.
EXPECTED_FIXTURES = {
    "capacity-pool": {
        "on-demand-default", "reserved", "flex", "accelerator-tenancy", "taint-no-value",
        "efa-attached", "primary-interface-only", "efa-attached-no-method-label",
        "reserved-no-tags", "unknown-capacity-type", "capacity-type-in-requirements",
        "invalid-instance-match-criteria", "invalid-taint-effect", "duplicate-taint",
        "empty-tag-value", "team-taint-no-value",
        "startup-taints", "startup-taints-with-accelerator-taint",
        "invalid-startup-taint-effect", "duplicate-startup-taint",
        "expire-after", "placement-group-name", "placement-group-id",
        "placement-group-name-and-id", "placement-group-whitespace-name",
        "invalid-expire-after", "reserved-with-placement-group",
        # issue #162: one field, one object switch.
        "nvidia162-default-fixed", "nvidia162-legacy-optout",
        "nvidia162-explicit-fixed-mps", "nvidia162-visibility-without-device-plugin",
        "nvidia162-invalid-visibility-value", "nvidia162-wrong-sharing-label-key",
        "nvidia162-custom-ami-rejected",
        "nvidia162-sharing-label-ends-fixed-legacy",
        "nvidia162-sharing-label-ends-fixed-default",
        "nvidia162-neuron-device-plugin-out-of-scope",
        "nvidia162-fixed-name-exactly-63",
        "nvidia162-fixed-name-over-63",
        "nvidia162-legacy-optout-unsupported-ami",
    },
    "smoke": {"default", "mem-quota"},
}
# Of those, the ones 0.static.sh expects helm template to refuse (no
# rendered file is ever produced for these, by design).
EXPECTED_MUST_FAIL = {
    "reserved-no-tags", "unknown-capacity-type", "capacity-type-in-requirements",
    "invalid-instance-match-criteria", "invalid-taint-effect", "duplicate-taint",
    "empty-tag-value", "team-taint-no-value",
    "invalid-startup-taint-effect", "duplicate-startup-taint",
    "placement-group-name-and-id", "placement-group-whitespace-name",
    "invalid-expire-after",
    "nvidia162-visibility-without-device-plugin", "nvidia162-invalid-visibility-value",
    "nvidia162-wrong-sharing-label-key", "nvidia162-custom-ami-rejected",
    "nvidia162-sharing-label-ends-fixed-legacy",
    "nvidia162-sharing-label-ends-fixed-default",
    "nvidia162-fixed-name-over-63",
}


def main(fixtures_dir: str, rendered_dir: str) -> int:
    checked = 0
    for chart, checker in (("capacity-pool", check_capacity_pool), ("smoke", check_smoke)):
        chart_fixtures = os.path.join(fixtures_dir, chart)
        on_disk = {
            fname[: -len(".yaml")]
            for fname in os.listdir(chart_fixtures)
            if fname.endswith(".yaml")
        }
        check(f"fixtures/{chart}/ has exactly the expected fixture files",
              on_disk == EXPECTED_FIXTURES[chart],
              f"got {sorted(on_disk)}, want {sorted(EXPECTED_FIXTURES[chart])}")
        for name in sorted(on_disk):
            rendered = os.path.join(rendered_dir, f"fixture-{chart}-{name}.yaml")
            is_must_fail = name in EXPECTED_MUST_FAIL
            check(f"{chart}[{name}] has a rendered file iff it is not expected to fail rendering",
                  os.path.isfile(rendered) != is_must_fail,
                  f"rendered file exists={os.path.isfile(rendered)}, expected must-fail={is_must_fail}")
            if is_must_fail or not os.path.isfile(rendered):
                # 0.static.sh itself asserts a must-fail fixture actually fails.
                continue
            checker(name, load_values(os.path.join(chart_fixtures, f"{name}.yaml")), load_docs(rendered))
            checked += 1
    check("at least one rendered fixture was checked", checked >= 1, f"checked {checked}")
    if FAILURES:
        print(f"\nRESULT FAIL: {len(FAILURES)} chart render check(s) failed")
        return 1
    print(f"\nRESULT PASS: all chart render checks passed ({checked} fixture(s))")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("usage: check_chart_renders.py <fixtures_dir> <rendered_dir>", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
