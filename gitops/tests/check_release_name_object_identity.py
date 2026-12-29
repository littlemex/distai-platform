#!/usr/bin/env python3
"""Regression guard for #110/PR #116, selector-safety half (name-length is
check_object_name_length.py's job; this script never checks name length).

check_object_name_length.py's own classification table (posted as a comment
on issue #110, not committed) diffed every add-on's rendered objects by
(kind, name) only. That missed the one hazard #110's own fix exists to
avoid: an object whose own name stays fixed across a release-name change
(via `fullnameOverride` or a hand-written template) while its own
`spec.selector.matchLabels` (Deployment/DaemonSet/StatefulSet) still
derives from the release name -- that field is immutable, so Argo CD
would try, and fail, to patch it on an already-existing object instead
of a clean delete-and-recreate. A `Service`'s own `spec.selector` is
actually mutable in Kubernetes (changing it just re-targets the same
Service at different Pods, no error); this script still tracks it
alongside the genuinely immutable kinds, as a conservative, consistent
signal of the same underlying pattern (a name that should have changed
alongside its own selector but did not), not because patching it would
itself fail.

This script renders every core add-on and every real per-cell marker file
twice, at the longest allowed cell name -- once at the legacy release name
every cell used unconditionally before #110 and this whole PR existed
(`<cell>-<addon>`, what a real, already-running cell actually has deployed
today, regardless of this PR), once at the release name
`expected_release_name()` (imported from check_object_name_length.py,
never re-derived) gives the SAME add-on with `keepLegacyReleaseNames` true
-- the shape an already-running cell gets if it opts in via its own
`gitops/cells/<cell>/cell.yaml` -- and compares, template by template
(joined by each document's own `# Source: <chart>/templates/...` comment,
which names the chart's own template file and is therefore stable across
a release-name change, unlike `metadata.name` itself, the one field this
comparison exists to watch):

  - `metadata.name`
  - for Deployment/DaemonSet/StatefulSet: `spec.selector.matchLabels`
  - for Service: `spec.selector`

FAILs only on the one dangerous pattern: a selector that changed while the
object's own name did not -- for Deployment/DaemonSet/StatefulSet, an
immutable-field patch Argo CD cannot make; for Service (whose own
selector is actually mutable), the same pattern tracked conservatively
as the same underlying mistake, even though that one specific patch
would not itself fail.
A name that changed together with its own selector is a clean rename
(expected for the eight add-ons without `selectorDerivesFromReleaseName`,
which get the short name under `keepLegacyReleaseNames: true` exactly as
they would without it -- that flag only protects the three add-ons that
actually have the fact set) and is reported as INFO, not a failure. For
`accel-neuron-device-plugin`, `accel-neuron-dra` and `jobset`, opting in
(`keepLegacyReleaseNames: true`) must reproduce the identical legacy
release name -- this script renders that SAME release name twice via the
real `expected_release_name()` call and reports the resulting zero-diff
explicitly, proving the opt-in path is a true no-op for an already-running
cell's own objects. `accel-neuron-device-plugin` is the one exception:
at the worst-case 32-character cell name its own legacy name already
overflows Helm's 53-character cap on its own (`#114`, deliberately
deferred, `knownLatentBugIssue` on its own `addon.yaml`), so BOTH sides
fail to render there and the comparison is a `NOTE`, genuinely skipped,
not performed -- `accel-neuron-dra` and `jobset` do not have this
exemption and are always compared.

This script never compares against `keepLegacyReleaseNames: false` (a
brand new cell's own default): a fresh install establishes its own name
and selector together, with no pre-existing object to migrate from, so
there is nothing for THIS script's own hazard to apply to there -- that
shape only needs the length check `check_object_name_length.py` already
runs for it.

Usage: check_release_name_object_identity.py <repo_root>
       check_release_name_object_identity.py --selftest
"""
from __future__ import annotations

import contextlib
import glob
import io
import os
import re
import sys
import tempfile

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_object_name_length as cnl  # noqa: E402

SELECTOR_KINDS = {"Deployment", "DaemonSet", "StatefulSet"}

FAILURES: list[str] = []


def check(label: str, condition: bool, reason: str = "") -> None:
    if condition:
        print(f"PASS {label}")
    else:
        msg = f"FAIL {label}" + (f": {reason}" if reason else "")
        print(msg)
        FAILURES.append(msg)


def parse_sourced_docs(rendered: str) -> dict[str, list[dict]]:
    """Split helm template's own output into YAML documents, keyed by the
    chart-relative template path from each document's own leading
    "# Source: <chart>/templates/..." comment line -- never by
    metadata.name, since a rename is exactly what this script compares.
    helm template always emits this comment immediately after each "---"
    separator; a document without one (should not happen with any chart
    in this repository) gets a positional fallback key so it is still
    counted, not silently dropped."""
    out: dict[str, list[dict]] = {}
    chunks = re.split(r"(?:^|\n)---\n", rendered)
    for i, chunk in enumerate(chunks):
        chunk = chunk.strip("\n")
        if not chunk:
            continue
        m = re.match(r"^#\s*Source:\s*(\S+)", chunk)
        key = m.group(1) if m else f"__no_source_comment_{i}__"
        try:
            doc = yaml.safe_load(chunk)
        except yaml.YAMLError:
            continue
        if not doc or not isinstance(doc, dict):
            continue
        out.setdefault(key, []).append(doc)
    return out


def selector_of(doc: dict) -> dict | None:
    kind = doc.get("kind")
    spec = doc.get("spec", {}) or {}
    if kind in SELECTOR_KINDS:
        return ((spec.get("selector") or {}).get("matchLabels")) or None
    if kind == "Service":
        return spec.get("selector") or None
    return None


MIN_CELL_NAME_LEN = 3  # infra/foundation/variables.tf's own `name` validation: 3-32 characters.


def legacy_release_name_at(addon: str, cell_len: int) -> str:
    """Every cell's own actual, real-world release name before #110 and
    this whole PR existed, unconditionally, at a specific cell name
    length -- what an already-running cell of that name length has
    deployed today, regardless of whether it ever opts into
    keepLegacyReleaseNames. Not the same function as
    check_object_name_length.py's own expected_release_name(): that one
    computes what THIS PR's own template gives an add-on now; this one
    is the fixed historical fact every add-on's release name actually
    was before any of this existed."""
    return f"{'a' * cell_len}-{addon}"


def longest_renderable_legacy_cell_len(addon: str) -> int | None:
    """The longest cell name length (3-32, infra/foundation/variables.tf's
    own range) at which THIS add-on's own legacy release name does not
    exceed Helm's own 53-character release-name cap on its own -- or
    None if even the shortest allowed cell name (3 characters) already
    overflows (only possible for an add-on name 50 characters or longer;
    none in this repository is). A render failure at
    cnl.WORST_CASE_CELL_NAME (32, the worst case for the LENGTH checks
    check_object_name_length.py runs) does not mean this add-on's own
    legacy name can never render on a real cell -- a real cell can be
    any length in the valid range, and this selector-identity check's
    own property does not depend on cell name length at all, unlike the
    length check. Skipping the comparison outright at 32 would silently
    drop this add-on from selector coverage even though a shorter, still
    entirely real cell name renders it fine."""
    max_len = 53 - 1 - len(addon)  # "-" between the cell name and the add-on name
    if max_len < MIN_CELL_NAME_LEN:
        return None
    return min(max_len, cnl.WORST_CASE_CELL_NAME.__len__())


def build_cmd(addon_doc: dict, repo_root: str, path: str, release: str) -> tuple[list[str] | None, bool]:
    """Returns (cmd, hard_failure). hard_failure is True only when this
    add-on DOES have a chart:/dir: field but building it failed (a real
    `helm dependency build` error, already recorded in
    cnl.FAILURES by cnl.dir_chart_cmd()) -- distinct from cmd is None
    because the file genuinely has neither key, which is not a failure
    at all. A caller that only checks `cmd is None` cannot tell these
    two apart, which is exactly how an earlier version of this script
    silently exited 0 on a real helm dependency build failure (fail-open,
    found in review): it read this script's own FAILURES, never
    cnl.FAILURES, so a failure cnl.dir_chart_cmd() recorded there never
    surfaced here."""
    if addon_doc.get("chart"):
        return cnl.registry_chart_cmd(release, addon_doc), False
    if addon_doc.get("dir"):
        cmd = cnl.dir_chart_cmd(release, addon_doc, repo_root, path)
        return cmd, cmd is None
    return None, False


def render_both(path: str, repo_root: str, workdir: str) -> tuple[str, str, str | None, str, str | None] | None:
    """Returns (addon, release_legacy, rendered_legacy_or_None,
    release_keep_true, rendered_keep_true_or_None), or None if this file
    has nothing to render (same "no chart:/dir:" exemption
    check_object_name_length.py's own check_addon_file() applies).
    release_legacy is what this add-on's release name actually was
    before #110; release_keep_true is what expected_release_name() gives
    it now with the cell's own keepLegacyReleaseNames true -- the shape
    an already-running cell gets if it opts in."""
    addon_doc = cnl.load_addon(path)
    addon = addon_doc.get("addon")
    if not addon:
        check(f"{path}: has an `addon:` field", False, "missing")
        return None
    release_legacy = legacy_release_name_at(addon, cnl.WORST_CASE_CELL_NAME.__len__())
    release_keep_true = cnl.expected_release_name(addon, addon_doc, True)
    values = cnl.placeholder_values_worst_case(addon_doc)

    cmd_legacy, legacy_build_failed = build_cmd(addon_doc, repo_root, path, release_legacy)
    if legacy_build_failed:
        check(f"{path}: helm dependency build for the legacy release name render", False,
              "see the FAIL line above from check_object_name_length.py's own dir_chart_cmd() for the real cause")
        return None
    if cmd_legacy is None:
        print(f"NOTE {path}: no chart:/dir: (nothing to render) -- not compared")
        return None
    out_legacy, err_legacy = cnl.render(cmd_legacy, workdir, values, f"{addon}-legacy-selector")
    cmd_keep_true, keep_true_build_failed = build_cmd(addon_doc, repo_root, path, release_keep_true)
    if keep_true_build_failed:
        check(f"{path}: helm dependency build for the keepLegacyReleaseNames=true release name render", False,
              "see the FAIL line above from check_object_name_length.py's own dir_chart_cmd() for the real cause")
        return None
    out_keep_true, err_keep_true = cnl.render(cmd_keep_true, workdir, values, f"{addon}-keeptrue-selector")
    if out_legacy is None or out_keep_true is None:
        known_issue = addon_doc.get("knownLatentBugIssue")
        known_hit_legacy = bool(err_legacy) and cnl.KNOWN_LATENT_BUG_ERROR_SUBSTRING in err_legacy
        known_hit_true = bool(err_keep_true) and cnl.KNOWN_LATENT_BUG_ERROR_SUBSTRING in err_keep_true
        if known_issue and known_hit_true:
            # accel-neuron-device-plugin's own case: release_legacy and
            # release_keep_true are the SAME cell-prefixed string (this
            # add-on's own selectorDerivesFromReleaseName makes
            # expected_release_name() return the legacy name at
            # keep_legacy=True too), so both renders fail identically at
            # the worst-case cell length -- the exact, already-tracked,
            # deliberately deferred limitation check_object_name_length.py's
            # own exemption also matches on. Nothing to compare either
            # way; reported as NOTE, not a failure.
            print(f"NOTE {path}: release name {release_legacy!r} (legacy) / {release_keep_true!r} "
                  f"(keepLegacyReleaseNames=true) exceeds Helm's 53-character cap at the worst-case cell "
                  f"name (deferred, see #{known_issue}) -- selector comparison needs a successful render "
                  f"on both sides and is skipped here, not a failure")
            return None
        if known_hit_legacy and out_keep_true is not None:
            # An add-on WITHOUT selectorDerivesFromReleaseName whose own
            # legacy release name overflows Helm's 53-character cap AT
            # THE WORST-CASE cell name (accel-nvidia-device-plugin, both
            # EFA advertisers): review found that the previous version of
            # this script simply skipped the comparison here, silently
            # dropping these three of the eight renamed add-ons from
            # selector coverage every run. This add-on's own
            # keepLegacyReleaseNames=true release name never uses a cell
            # name at all (it has no selectorDerivesFromReleaseName), so
            # it is not the reason the comparison needs skipping -- only
            # the legacy side is. Retry the legacy render at the longest
            # cell name length that is both a real, valid cell name
            # (infra/foundation/variables.tf's own 3-32 character range)
            # and actually renders, so the comparison this function
            # exists for still runs, instead of being skipped just
            # because the worst case alone does not render.
            boundary = longest_renderable_legacy_cell_len(addon)
            if boundary is None:
                # Only reachable for an add-on name 50 characters or
                # longer -- none in this repository is; kept as a real
                # branch, not a silent assumption, so a future add-on
                # with that long a name is excluded with a stated
                # reason instead of crashing or being silently skipped.
                print(f"NOTE {path}: this add-on's own name is long enough that even the shortest allowed "
                      f"cell name ({MIN_CELL_NAME_LEN} characters) already overflows Helm's 53-character "
                      f"release-name cap on its own, for every valid cell name -- no real cell can ever "
                      f"render this add-on's own legacy release name, so there is nothing to compare "
                      f"against; excluded, not a failure")
                return None
            release_legacy = legacy_release_name_at(addon, boundary)
            cmd_legacy, legacy_build_failed = build_cmd(addon_doc, repo_root, path, release_legacy)
            if legacy_build_failed:
                check(f"{path}: helm dependency build for the legacy release name render (retry at the "
                      f"longest renderable cell name, {boundary} characters)", False,
                      "see the FAIL line above from check_object_name_length.py's own dir_chart_cmd() for the real cause")
                return None
            out_legacy, err_legacy = cnl.render(cmd_legacy, workdir, values, f"{addon}-legacy-selector-retry")
            check(
                f"{path}: the legacy release name renders at the longest real cell name that fits "
                f"({boundary} characters, since {cnl.WORST_CASE_CELL_NAME.__len__()} characters overflows "
                "Helm's own 53-character cap for this add-on's own legacy, always-cell-prefixed name)",
                out_legacy is not None,
                f"err={err_legacy!r}",
            )
            if out_legacy is None:
                return None
            return addon, release_legacy, out_legacy, release_keep_true, out_keep_true
        check(f"{path}: both the legacy release name and the keepLegacyReleaseNames=true release name render",
              False, f"legacy_err={err_legacy!r} keep_true_err={err_keep_true!r}")
        return None
    return addon, release_legacy, out_legacy, release_keep_true, out_keep_true


def compare_and_report(path: str, addon: str, release_legacy: str, out_legacy: str, release_keep_true: str,
                        out_keep_true: str) -> None:
    legacy_docs = parse_sourced_docs(out_legacy)
    keep_true_docs = parse_sourced_docs(out_keep_true)
    keys = sorted(set(legacy_docs) | set(keep_true_docs))
    renamed_count = 0
    unchanged_count = 0
    violations: list[str] = []
    for key in keys:
        legacy_list = legacy_docs.get(key, [])
        keep_true_list = keep_true_docs.get(key, [])
        if len(legacy_list) != len(keep_true_list):
            # zip() below would otherwise silently truncate to the shorter
            # list, dropping whichever extra document(s) the longer side
            # has from the comparison entirely -- found in review:
            # a template that renders a different NUMBER of documents for
            # the legacy vs. keepLegacyReleaseNames=true release name
            # (conditional on something release-name-dependent) would
            # have its own extra object(s) never compared either way,
            # silently passing even if one of them is the exact hazard
            # this script exists to catch.
            violations.append(
                f"{key}: legacy release name {release_legacy!r} rendered {len(legacy_list)} "
                f"document(s) but keepLegacyReleaseNames=true release name {release_keep_true!r} "
                f"rendered {len(keep_true_list)} -- cannot compare every object, treated as a "
                f"violation rather than silently comparing only the first {min(len(legacy_list), len(keep_true_list))}"
            )
        for legacy_doc, keep_true_doc in zip(legacy_list, keep_true_list):
            legacy_name = (legacy_doc.get("metadata") or {}).get("name", "")
            keep_true_name = (keep_true_doc.get("metadata") or {}).get("name", "")
            legacy_sel = selector_of(legacy_doc)
            keep_true_sel = selector_of(keep_true_doc)
            if legacy_sel is None and keep_true_sel is None:
                continue
            name_changed = legacy_name != keep_true_name
            selector_changed = legacy_sel != keep_true_sel
            if name_changed:
                renamed_count += 1
            else:
                unchanged_count += 1
            if (not name_changed) and selector_changed:
                kind = legacy_doc.get("kind")
                reason = ("Argo CD cannot patch an immutable selector" if kind in SELECTOR_KINDS
                          else "this Service's own selector is mutable and would patch cleanly, but a name "
                               "that should have changed alongside it did not -- the same underlying pattern, "
                               "tracked conservatively")
                violations.append(
                    f"{key}: {kind} {legacy_name!r} kept its own name across legacy "
                    f"release name {release_legacy!r} -> keepLegacyReleaseNames=true release name "
                    f"{release_keep_true!r} but its own selector changed ({legacy_sel!r} -> {keep_true_sel!r}) "
                    f"-- {reason}; this is the exact hazard selectorDerivesFromReleaseName/"
                    f"keepLegacyReleaseNames exists to avoid"
                )
    check(
        f"{path} (addon {addon!r}, legacy={release_legacy!r} keepLegacyReleaseNames=true={release_keep_true!r}): "
        f"no selector-bearing object kept its own name while its own selector changed",
        not violations,
        "; ".join(violations),
    )
    if release_legacy == release_keep_true:
        print(f"INFO {path}: {addon!r} -- keepLegacyReleaseNames=true reproduces the identical legacy "
              f"release name {release_legacy!r} (selectorDerivesFromReleaseName is true for this add-on), "
              f"{renamed_count + unchanged_count} selector-bearing object(s) compared, 0 could differ by "
              f"construction (same input) -- opting in is a true no-op for an already-running cell")
    else:
        print(f"INFO {path}: {addon!r} does not set selectorDerivesFromReleaseName -- {renamed_count} "
              f"selector-bearing object(s) renamed from the legacy release name even with "
              f"keepLegacyReleaseNames=true (name and selector both changed, expected: that flag only "
              f"protects the add-ons with the fact set), {unchanged_count} kept their own name")


def check_file(path: str, repo_root: str, workdir: str) -> None:
    result = render_both(path, repo_root, workdir)
    if result is None:
        return
    addon, release_legacy, out_legacy, release_keep_true, out_keep_true = result
    compare_and_report(path, addon, release_legacy, out_legacy, release_keep_true, out_keep_true)


def main(repo_root: str) -> int:
    workdir = tempfile.mkdtemp(prefix="check-release-name-object-identity-")
    try:
        for path in sorted(glob.glob(os.path.join(repo_root, "gitops/addons/*/addon.yaml"))):
            check_file(path, repo_root, workdir)
        for pattern in (
            "gitops/cells/*/capacity-pool/*.yaml",
            "gitops/cells/*/smoke/*.yaml",
            "gitops/cells/*/sharedfs/*.yaml",
            "gitops/cells/*/capacity-queue/*.yaml",
            "gitops/cells/*/addons/*.yaml",
        ):
            for path in sorted(glob.glob(os.path.join(repo_root, pattern))):
                check_file(path, repo_root, workdir)
    finally:
        import shutil

        shutil.rmtree(workdir, ignore_errors=True)

    if FAILURES:
        print(f"\nRESULT FAIL: {len(FAILURES)} check(s) failed")
        return 1
    print("\nRESULT PASS: all release-name object-identity checks passed")
    return 0


# --------------------------------------------------------------- selftest

_SELFTEST_CHART = """\
apiVersion: v2
name: selftest-identity
version: 0.1.0
"""

_SELFTEST_TEMPLATE_HAZARD = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: fixed-name-controller
spec:
  selector:
    matchLabels:
      app.kubernetes.io/instance: {{ .Release.Name }}
  template:
    metadata:
      labels:
        app.kubernetes.io/instance: {{ .Release.Name }}
    spec:
      containers: []
"""

_SELFTEST_TEMPLATE_SAFE_RENAME = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .Release.Name }}-controller
spec:
  selector:
    matchLabels:
      app.kubernetes.io/instance: {{ .Release.Name }}
  template:
    metadata:
      labels:
        app.kubernetes.io/instance: {{ .Release.Name }}
    spec:
      containers: []
"""

_SELFTEST_TEMPLATE_SAFE_PINNED = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: fixed-name-controller
spec:
  selector:
    matchLabels:
      app.kubernetes.io/instance: fixed-instance-label
  template:
    metadata:
      labels:
        app.kubernetes.io/instance: fixed-instance-label
    spec:
      containers: []
"""


def _write_chart(root: str, template_yaml: str) -> str:
    os.makedirs(os.path.join(root, "templates"), exist_ok=True)
    with open(os.path.join(root, "Chart.yaml"), "w", encoding="utf-8") as f:
        f.write(_SELFTEST_CHART)
    with open(os.path.join(root, "values.yaml"), "w", encoding="utf-8") as f:
        f.write("{}\n")
    with open(os.path.join(root, "templates", "deploy.yaml"), "w", encoding="utf-8") as f:
        f.write(template_yaml)
    return root


def selftest() -> int:
    """Proves this checker (a) catches the exact hazard it exists for --
    a fixed object name next to a release-derived selector -- (b) does
    not flag a clean rename where both the name and the selector change
    together, (c) does not flag an add-on rendered at the identical
    release name twice (selectorDerivesFromReleaseName absent), and (d)
    does not silently drop a selector-bearing object from the comparison
    when the two sides render a different number of documents for the
    same source key. All four against synthetic fixture charts (hand-
    written rendered text for (d), real helm template output for the
    other three), never this repository's own real ones. Also covers
    the boundary-retry and fail-closed properties separately, below."""
    ok = True
    workdir = tempfile.mkdtemp(prefix="check-release-name-object-identity-selftest-")
    try:
        hazard_dir = _write_chart(os.path.join(workdir, "hazard-chart"), _SELFTEST_TEMPLATE_HAZARD)
        out_false, err_false = cnl.render(["helm", "template", "selftest-hazard", hazard_dir, "-n", "default"], workdir, {}, "hazard-false")
        out_true, err_true = cnl.render(["helm", "template", "aaaa-selftest-hazard", hazard_dir, "-n", "default"], workdir, {}, "hazard-true")
        if out_false is None or out_true is None:
            print(f"FAIL selftest: hazard fixture did not render: {err_false!r} {err_true!r}")
            return 1
        before = len(FAILURES)
        compare_and_report("hazard-fixture", "selftest-hazard", "selftest-hazard", out_false, "aaaa-selftest-hazard", out_true)
        caught = len(FAILURES) > before
        FAILURES.clear()
        if caught:
            print("PASS selftest: a fixed name next to a release-derived selector is caught")
        else:
            print("FAIL selftest: the exact hazard this script exists for was NOT caught (checker is broken)")
            ok = False

        rename_dir = _write_chart(os.path.join(workdir, "rename-chart"), _SELFTEST_TEMPLATE_SAFE_RENAME)
        out_false, err_false = cnl.render(["helm", "template", "selftest-rename", rename_dir, "-n", "default"], workdir, {}, "rename-false")
        out_true, err_true = cnl.render(["helm", "template", "aaaa-selftest-rename", rename_dir, "-n", "default"], workdir, {}, "rename-true")
        if out_false is None or out_true is None:
            print(f"FAIL selftest: rename fixture did not render: {err_false!r} {err_true!r}")
            return 1
        before = len(FAILURES)
        compare_and_report("rename-fixture", "selftest-rename", "selftest-rename", out_false, "aaaa-selftest-rename", out_true)
        false_positive = len(FAILURES) > before
        FAILURES.clear()
        if not false_positive:
            print("PASS selftest: a clean rename (name and selector both change) is not flagged")
        else:
            print("FAIL selftest: a clean rename was wrongly flagged (false positive)")
            ok = False

        pinned_dir = _write_chart(os.path.join(workdir, "pinned-chart"), _SELFTEST_TEMPLATE_SAFE_PINNED)
        out_same, err_same = cnl.render(["helm", "template", "aaaa-selftest-pinned", pinned_dir, "-n", "default"], workdir, {}, "pinned")
        if out_same is None:
            print(f"FAIL selftest: pinned fixture did not render: {err_same!r}")
            return 1
        before = len(FAILURES)
        compare_and_report("pinned-fixture", "selftest-pinned", "aaaa-selftest-pinned", out_same, "aaaa-selftest-pinned", out_same)
        false_positive = len(FAILURES) > before
        FAILURES.clear()
        if not false_positive:
            print("PASS selftest: the identical release name rendered twice (no selectorDerivesFromReleaseName "
                  "effect) is not flagged")
        else:
            print("FAIL selftest: a zero-diff render was wrongly flagged")
            ok = False

        # compare_and_report()'s own zip(legacy_list, keep_true_list) would
        # otherwise silently truncate to the shorter list -- review found
        # this: a template rendering a DIFFERENT NUMBER of documents
        # for the same source path under the two release names would have
        # its own extra document(s) never compared either way, even if one
        # of them is the exact hazard this script exists to catch. Review
        # also found the first version of this selftest was NOT
        # discriminating: its own zip()-paired first document already
        # differed in both name and selector, so compare_and_report()
        # raised a violation through the OLD code path alone -- the test
        # would still have passed with the new length check deleted
        # entirely. Fixed by making the zip()-paired document IDENTICAL on
        # both sides (same name, same selector -- no violation on its own),
        # so the only object that could ever trigger a violation is the
        # legacy side's own EXTRA document, which a reverted length check
        # would make zip() silently drop before it is ever compared.
        count_mismatch_legacy = (
            "# Source: mismatch-chart/templates/deploy.yaml\n"
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: shared-name\n"
            "spec:\n  selector:\n    matchLabels:\n      app.kubernetes.io/instance: shared-value\n"
            "---\n"
            "# Source: mismatch-chart/templates/deploy.yaml\n"
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: fixed-name-extra\n"
            "spec:\n  selector:\n    matchLabels:\n      app.kubernetes.io/instance: legacy-release\n"
        )
        count_mismatch_keep_true = (
            "# Source: mismatch-chart/templates/deploy.yaml\n"
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: shared-name\n"
            "spec:\n  selector:\n    matchLabels:\n      app.kubernetes.io/instance: shared-value\n"
        )
        before = len(FAILURES)
        compare_and_report("count-mismatch-fixture", "selftest-count-mismatch", "legacy-release",
                            count_mismatch_legacy, "keep-true-release", count_mismatch_keep_true)
        caught_mismatch_count = any("document(s) but" in f for f in FAILURES[before:])
        FAILURES.clear()
        if caught_mismatch_count:
            print("PASS selftest: a document-count mismatch between the two rendered sides is caught, "
                  "not silently truncated by zip()")
        else:
            print("FAIL selftest: a document-count mismatch was NOT caught (zip() silently dropped the "
                  "extra, possibly-hazardous document)")
            ok = False

        # longest_renderable_legacy_cell_len(): a 30-character add-on
        # name overflows Helm's 53-character cap at the worst-case
        # 32-character cell name (32+1+30=63), but fits at the longest
        # real cell name that does not (22 characters, 22+1+30=53) --
        # review found the previous version of this script silently
        # skipped the comparison entirely in this exact case, for three
        # of the eight real renamed add-ons. Exercised through
        # check_file() itself (the real end-to-end path main() uses),
        # not compare_and_report() directly, so the retry inside
        # render_both() is what is actually under test.
        long_addon = "a" * 30
        rename_long_dir = _write_chart(os.path.join(workdir, "rename-long-chart"), _SELFTEST_TEMPLATE_SAFE_RENAME)
        long_addon_yaml = os.path.join(workdir, "long-addon.yaml")
        with open(long_addon_yaml, "w", encoding="utf-8") as f:
            yaml.safe_dump({"addon": long_addon, "dir": os.path.relpath(rename_long_dir, workdir),
                             "namespace": "default"}, f)
        # Checked by stdout content, not only "no FAILURES added": the
        # safe-rename fixture has no hazard either way, so a silently
        # SKIPPED comparison and a comparison that actually RAN and
        # legitimately passed are indistinguishable by FAILURES count
        # alone -- a vacuous test would still pass even if the retry
        # code path were deleted entirely and render_both() went back to
        # skipping with a NOTE (review found exactly this shape of gap
        # elsewhere in this same file). The retry's own "longest real
        # cell name that fits" check() line only prints when the retry
        # path actually executes.
        captured_retry = io.StringIO()
        before = len(FAILURES)
        with contextlib.redirect_stdout(captured_retry):
            check_file(long_addon_yaml, workdir, workdir)
        no_failure = len(FAILURES) == before
        retry_ran = "longest real cell name that fits" in captured_retry.getvalue()
        FAILURES.clear()
        if no_failure and retry_ran:
            print("PASS selftest: an add-on whose own legacy name overflows at the worst-case cell name, but "
                  "fits at a shorter real one, is still compared (not silently skipped)")
        else:
            print(f"FAIL selftest: the boundary retry did not run the comparison it exists for "
                  f"(no_failure={no_failure} retry_ran={retry_ran})")
            ok = False

        # longest_renderable_legacy_cell_len() returning None: a
        # 51-character add-on name overflows Helm's cap even at the
        # shortest allowed cell name (3 characters: 3+1+51=55) -- no
        # real cell can ever render this add-on's own legacy name, so
        # it must be excluded with a stated reason, not compared and
        # not silently skipped either (the two are distinguishable only
        # by reading this script's own stdout, which the PASS/FAIL
        # count alone cannot tell apart; checked here by content).
        too_long_addon = "a" * 51
        rename_too_long_dir = _write_chart(os.path.join(workdir, "rename-too-long-chart"), _SELFTEST_TEMPLATE_SAFE_RENAME)
        too_long_addon_yaml = os.path.join(workdir, "too-long-addon.yaml")
        with open(too_long_addon_yaml, "w", encoding="utf-8") as f:
            yaml.safe_dump({"addon": too_long_addon, "dir": os.path.relpath(rename_too_long_dir, workdir),
                             "namespace": "default"}, f)
        captured = io.StringIO()
        before = len(FAILURES)
        with contextlib.redirect_stdout(captured):
            check_file(too_long_addon_yaml, workdir, workdir)
        no_failure = len(FAILURES) == before
        said_excluded = "excluded, not a failure" in captured.getvalue()
        FAILURES.clear()
        if no_failure and said_excluded:
            print("PASS selftest: an add-on whose own legacy name overflows at every real cell name is "
                  "excluded with a stated reason, not silently skipped")
        else:
            print(f"FAIL selftest: the no-renderable-cell-name case was not handled correctly "
                  f"(no_failure={no_failure} said_excluded={said_excluded})")
            ok = False

        # Fail-closed (review found this script previously exited 0 on
        # a real `helm dependency build` failure, since it only read its
        # own FAILURES, never cnl.FAILURES, where
        # cnl.dir_chart_cmd() records that failure): a dir: pointing at
        # a directory with no Chart.yaml at all makes `helm dependency
        # build` fail for a real reason, and this script's own
        # check_file() must now add a FAILURE of its own, not print NOTE
        # and move on.
        broken_dir = os.path.join(workdir, "no-such-chart-here")
        os.makedirs(broken_dir, exist_ok=True)  # deliberately no Chart.yaml
        broken_addon_yaml = os.path.join(workdir, "broken-dep-addon.yaml")
        with open(broken_addon_yaml, "w", encoding="utf-8") as f:
            yaml.safe_dump({"addon": "selftest-broken-dep", "dir": os.path.relpath(broken_dir, workdir),
                             "namespace": "default"}, f)
        before_this = len(FAILURES)
        before_cnl = len(cnl.FAILURES)
        check_file(broken_addon_yaml, workdir, workdir)
        caught_fail_closed = len(FAILURES) > before_this
        FAILURES.clear()
        cnl.FAILURES.clear()  # cnl.dir_chart_cmd() recorded its own FAILURE there too; both must be clean before main()
        if caught_fail_closed:
            print("PASS selftest: a real helm dependency build failure makes this script's own check_file() "
                  "fail closed, not exit 0")
        else:
            print("FAIL selftest: a helm dependency build failure did not fail this script closed (fail-open, "
                  "the exact defect review found)")
            ok = False
    finally:
        import shutil

        shutil.rmtree(workdir, ignore_errors=True)

    print(f"\nRESULT {'PASS' if ok else 'FAIL'}: selftest")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        sys.exit(selftest())
    if len(sys.argv) != 2:
        print("usage: check_release_name_object_identity.py <repo_root> | --selftest", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
