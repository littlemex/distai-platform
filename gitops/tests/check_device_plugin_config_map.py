#!/usr/bin/env python3
"""Checks gitops/addons/accel-nvidia-device-plugin/addon.yaml's own
`values.config.map` by parsing it as real YAML, not by grepping the raw
file text (issue #162).

A grep for `deviceListStrategy: volume-mounts` anywhere in the file
passes as long as at least one occurrence exists anywhere at all -- in
an active setting, in a comment, or in one named config while a
different one is missing it. Deleting the setting from one real entry
while a comment mentioning the same string stays, or while a sibling
entry still has it, would not turn that grep check red. This script
parses `values.config.map` as a mapping of name to an embedded YAML
document (each `|-` block is itself parsed with `yaml.safe_load`, not
scanned as text) and checks every entry by name, individually:

  * every entry whose name ends in "-fixed" must set
    flags.plugin.deviceListStrategy: volume-mounts;
  * every entry whose name does not end in "-fixed" must not;
  * config.default must name an entry that does not end in "-fixed" (a
    node with no nvidia.com/device-plugin.config label at all -- every
    node from before issue #162's own change -- must keep resolving to
    an unmodified, envvar config, not a "-fixed" one);
  * every plain entry (no "-fixed" suffix) has a same-named "<name>-fixed"
    twin, and that twin's own parsed YAML is identical to the plain
    entry's, with the single exception of the added
    flags.plugin.deviceListStrategy key -- "at least one -fixed entry
    exists somewhere" would still pass a config.map where "whole-fixed"
    was deleted entirely while an unrelated "mps-2-fixed" survived, even
    though every node whose rendered label resolves to "whole-fixed"
    would then find nothing there; this check instead ties every plain
    entry to its own twin, by name, with no entry left unpaired in
    either direction;
  * with --labels, every given label value (the rendered
    nvidia.com/device-plugin.config label from a real
    gitops/cells/*/capacity-pool/*.yaml, passed in by 0.static.sh) is a
    key that actually exists in config.map -- catching the specific case
    above (a real pool's resolved label naming an entry that was
    silently removed) directly against what a real cell renders, not
    only against addon.yaml's own internal pairing.

Note for anyone reverting the NVIDIA GPU visibility fix fleet-wide (see
gitops/charts/capacity-pool/README.md's own "NVIDIA GPU visibility leak"
section): the plain/"-fixed" pairing rule above, and the separate "at
least one -fixed entry exists" rule, are both deliberately strict while
any pool might still reference a "-fixed" entry, and both deliberately
get in your way at exactly one point in that revert -- step 2 (removing
the "-fixed" entries from config.map once no node anywhere still
carries a "-fixed" label) intentionally leaves zero "-fixed" entries and
every plain entry with no twin, which this script would otherwise
reject by design. Pass --revert-step2 for that one step rather than
weakening either rule permanently for the case they exist to catch:
it skips only those two checks (every other rule, including that every
remaining plain entry still does not set the strategy key, and that
config.default still names one of them, still runs), and its own
selftest (--selftest) proves it skips exactly those two and nothing
else.

Run with a pinned PyYAML, e.g.:
    uv run --no-project -q --with pyyaml==6.0.2 python3 check_device_plugin_config_map.py <addon.yaml path>
    uv run --no-project -q --with pyyaml==6.0.2 python3 check_device_plugin_config_map.py <addon.yaml path> --labels whole-fixed mps-2-fixed
    uv run --no-project -q --with pyyaml==6.0.2 python3 check_device_plugin_config_map.py <addon.yaml path> --revert-step2
    uv run --no-project -q --with pyyaml==6.0.2 python3 check_device_plugin_config_map.py --selftest

Prints one "PASS <label>" or "FAIL <label>: <reason>" line per check and
exits 1 if any check failed, 0 otherwise -- the same contract
check_addon_tiers.py and 0.static.sh's run_check() use.
"""
from __future__ import annotations

import sys

import yaml

FAILURES: list[str] = []


def check(label: str, ok: bool, reason: str = "") -> None:
    if ok:
        print(f"PASS {label}")
    else:
        print(f"FAIL {label}" + (f": {reason}" if reason else ""))
        FAILURES.append(label)


def deep_get(d: dict, *path: str):
    cur = d
    for p in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


def _strip_device_list_strategy(parsed: dict) -> dict:
    """A deep copy of `parsed` with flags.plugin.deviceListStrategy removed,
    and `plugin`/`flags` themselves removed if emptied by that removal --
    the one, and only, difference a "-fixed" twin is allowed to have from
    its plain entry."""
    import copy

    out = copy.deepcopy(parsed)
    flags = out.get("flags")
    if isinstance(flags, dict):
        plugin = flags.get("plugin")
        if isinstance(plugin, dict):
            plugin.pop("deviceListStrategy", None)
            if not plugin:
                flags.pop("plugin", None)
        if not flags:
            out.pop("flags", None)
    return out


def main(addon_path: str, want_labels: list[str] | None = None, revert_step2: bool = False) -> int:
    with open(addon_path, "r", encoding="utf-8") as f:
        doc = yaml.safe_load(f)
    config_map = deep_get(doc, "values", "config", "map")
    check("values.config.map exists and is a non-empty mapping",
          isinstance(config_map, dict) and len(config_map) > 0,
          f"got {type(config_map).__name__}")
    if not isinstance(config_map, dict) or not config_map:
        print(f"\nRESULT FAIL: {len(FAILURES)} device-plugin config.map check(s) failed")
        return 1

    fixed_names = []
    plain_names = []
    parsed_by_name: dict[str, dict] = {}
    for name, raw in config_map.items():
        if not isinstance(raw, str):
            check(f"config.map[{name!r}] is an embedded YAML string", False,
                  f"got {type(raw).__name__}")
            continue
        parsed = yaml.safe_load(raw) or {}
        parsed_by_name[name] = parsed
        strategy = deep_get(parsed, "flags", "plugin", "deviceListStrategy")
        is_fixed_name = name.endswith("-fixed")
        if is_fixed_name:
            fixed_names.append(name)
            check(f"config.map[{name!r}] sets flags.plugin.deviceListStrategy: volume-mounts",
                  strategy == "volume-mounts", f"got {strategy!r}")
        else:
            plain_names.append(name)
            check(f"config.map[{name!r}] (no \"-fixed\" suffix) does not set "
                  f"flags.plugin.deviceListStrategy: volume-mounts",
                  strategy != "volume-mounts", f"got {strategy!r}")

    # --revert-step2: step 2 of a fleet-wide revert removes every
    # "-fixed" entry on purpose, once no node
    # anywhere still carries a "-fixed" label -- this one rule, and the
    # plain-entry pairing rule just below, are the only two this script
    # relaxes for that step; everything else (including that a plain
    # entry still does not set the strategy key, and that config.default
    # still names one) keeps running unchanged.
    if not revert_step2:
        check("at least one \"-fixed\" entry exists in config.map", len(fixed_names) >= 1,
              f"got {sorted(config_map.keys())}")
    check("at least one non-\"-fixed\" entry exists in config.map", len(plain_names) >= 1,
          f"got {sorted(config_map.keys())}")

    # Every plain entry has a same-named "-fixed" twin, identical except for
    # the one key that twin is allowed to add -- and every "-fixed" entry
    # names a plain entry that actually exists (no orphan in either
    # direction). See this file's own module docstring for why this rule
    # is deliberately relaxed by --revert-step2 during step 2 of a
    # fleet-wide revert.
    if not revert_step2:
        for name in plain_names:
            fixed_name = f"{name}-fixed"
            check(f"config.map[{name!r}] has a matching {fixed_name!r} twin",
                  fixed_name in config_map, f"got {sorted(config_map.keys())}")
            if fixed_name not in config_map:
                continue
            stripped = _strip_device_list_strategy(parsed_by_name[fixed_name])
            check(f"config.map[{fixed_name!r}] is identical to config.map[{name!r}] "
                  f"except for flags.plugin.deviceListStrategy",
                  stripped == parsed_by_name[name],
                  f"{name}={parsed_by_name[name]!r}, {fixed_name} minus the strategy key={stripped!r}")
    for name in fixed_names:
        base_name = name[: -len("-fixed")]
        check(f"config.map[{name!r}] names a plain entry {base_name!r} that exists",
              base_name in plain_names, f"got plain entries {sorted(plain_names)}")

    default_name = deep_get(doc, "values", "config", "default")
    check("config.default names an entry without the \"-fixed\" suffix",
          isinstance(default_name, str) and default_name in plain_names,
          f"got {default_name!r}, non-\"-fixed\" entries are {sorted(plain_names)}")

    for label in want_labels or []:
        check(f"rendered label {label!r} is a key in config.map",
              label in config_map, f"got {sorted(config_map.keys())}")

    # This chart release's own values.securityContext.capabilities.add
    # must contain SYS_ADMIN, set explicitly rather than left to the
    # upstream chart's own derivation (addon.yaml's own top comment
    # explains why).
    caps = deep_get(doc, "values", "securityContext", "capabilities", "add") or []
    check("values.securityContext.capabilities.add contains SYS_ADMIN",
          isinstance(caps, list) and "SYS_ADMIN" in caps, f"got {caps!r}")

    if FAILURES:
        print(f"\nRESULT FAIL: {len(FAILURES)} device-plugin config.map check(s) failed")
        return 1
    print(f"\nRESULT PASS: all device-plugin config.map checks passed "
          f"({len(fixed_names)} \"-fixed\" entr(y/ies), {len(plain_names)} plain entr(y/ies))")
    return 0


# ------------------------------------------------------------- selftest
#
# A check that has only ever been seen green against this repository's
# own, already-correct addon.yaml is not trusted to actually fail when
# one real setting is deleted. Each case below builds a minimal,
# otherwise-valid addon.yaml with two "-fixed" and two plain entries,
# breaks exactly one real setting (never all of them at once), and
# asserts the resulting FAILURES are exactly the ones that one break
# should cause.


def _baseline_config_map() -> dict:
    return {
        "whole": {"flags": {"migStrategy": "none"}},
        "mps-2": {"sharing": {"mps": {"resources": [{"name": "nvidia.com/gpu", "replicas": 2}]}}},
        "whole-fixed": {"flags": {"migStrategy": "none", "plugin": {"deviceListStrategy": "volume-mounts"}}},
        "mps-2-fixed": {
            "flags": {"plugin": {"deviceListStrategy": "volume-mounts"}},
            "sharing": {"mps": {"resources": [{"name": "nvidia.com/gpu", "replicas": 2}]}},
        },
    }


def _write_addon(path: str, config_map: dict, default_name: str = "whole", with_sys_admin: bool = True) -> None:
    doc = {
        "addon": "accel-nvidia-device-plugin",
        "values": {
            "config": {
                "default": default_name,
                "map": {name: yaml.safe_dump(entry, default_flow_style=False) for name, entry in config_map.items()},
            },
        },
    }
    if with_sys_admin:
        doc["values"]["securityContext"] = {"capabilities": {"add": ["SYS_ADMIN"]}}
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(doc, f)


def _run(path: str) -> tuple[int, list[str]]:
    global FAILURES
    FAILURES = []
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(path)
    return rc, list(FAILURES)


def selftest() -> int:
    import shutil
    import tempfile

    cases: list[tuple[str, callable, object]] = []

    def case(name, build, expect_substr):
        cases.append((name, build, expect_substr))

    case(
        "baseline passes with zero failures",
        lambda path: _write_addon(path, _baseline_config_map()),
        None,
    )

    def _missing_fixed_strategy(path: str) -> None:
        cm = _baseline_config_map()
        del cm["whole-fixed"]["flags"]["plugin"]
        _write_addon(path, cm)

    case(
        "deleting one real \"-fixed\" entry's own deviceListStrategy fails only that entry",
        _missing_fixed_strategy,
        "config.map['whole-fixed'] sets flags.plugin.deviceListStrategy: volume-mounts",
    )

    def _leaked_into_plain(path: str) -> None:
        cm = _baseline_config_map()
        cm["mps-2"].setdefault("flags", {})["plugin"] = {"deviceListStrategy": "volume-mounts"}
        _write_addon(path, cm)

    case(
        # The leak itself fails the plain entry's own "does not set the
        # strategy key" rule; it also now makes mps-2 (with the leaked key)
        # differ from its stripped mps-2-fixed twin by more than that one
        # key, so the pairing check fails too -- two checks, not one.
        "deviceListStrategy leaking into one plain entry fails that entry "
        "and its own pairing against its \"-fixed\" twin",
        _leaked_into_plain,
        [
            "config.map['mps-2'] (no \"-fixed\" suffix) does not set flags.plugin.deviceListStrategy: volume-mounts",
            "config.map['mps-2-fixed'] is identical to config.map['mps-2'] except for flags.plugin.deviceListStrategy",
        ],
    )

    case(
        "config.default naming a \"-fixed\" entry fails only the default rule",
        lambda path: _write_addon(path, _baseline_config_map(), default_name="whole-fixed"),
        "config.default names an entry without the \"-fixed\" suffix",
    )

    def _no_plain_entries(path: str) -> None:
        cm = _baseline_config_map()
        del cm["whole"]
        del cm["mps-2"]
        _write_addon(path, cm, default_name="whole-fixed")

    case(
        # Removing every plain entry necessarily also breaks config.default
        # (it can no longer name a plain entry, because none exist) and
        # leaves both surviving "-fixed" entries with no plain entry left
        # to pair against -- four checks fail together, not independently.
        "removing every plain entry fails the \"at least one non-fixed entry\" "
        "rule, the config.default rule, and both fixed entries' own pairing",
        _no_plain_entries,
        [
            "at least one non-\"-fixed\" entry exists in config.map",
            "config.default names an entry without the \"-fixed\" suffix",
            "config.map['whole-fixed'] names a plain entry 'whole' that exists",
            "config.map['mps-2-fixed'] names a plain entry 'mps-2' that exists",
        ],
    )

    def _no_fixed_entries(path: str) -> None:
        cm = _baseline_config_map()
        del cm["whole-fixed"]
        del cm["mps-2-fixed"]
        _write_addon(path, cm)

    case(
        # Removing every "-fixed" entry fails the "at least one fixed
        # entry" rule, and leaves both surviving plain entries with no
        # "-fixed" twin to pair against.
        "removing every \"-fixed\" entry fails the \"at least one fixed "
        "entry\" rule and both plain entries' own pairing",
        _no_fixed_entries,
        [
            "at least one \"-fixed\" entry exists in config.map",
            "config.map['whole'] has a matching 'whole-fixed' twin",
            "config.map['mps-2'] has a matching 'mps-2-fixed' twin",
        ],
    )

    def _one_fixed_entry_deleted(path: str) -> None:
        # A different "-fixed" entry survives (mps-2-fixed), so "at
        # least one -fixed entry exists" alone would still pass -- only
        # the per-plain-entry pairing check catches "whole" losing its
        # own twin.
        cm = _baseline_config_map()
        del cm["whole-fixed"]
        _write_addon(path, cm)

    case(
        "deleting one plain entry's own \"-fixed\" twin fails only that pairing "
        "(a surviving, unrelated \"-fixed\" entry does not mask it)",
        _one_fixed_entry_deleted,
        "config.map['whole'] has a matching 'whole-fixed' twin",
    )

    def _fixed_twin_diverges(path: str) -> None:
        # whole-fixed sets migStrategy differently from whole -- a
        # difference other than the one key a twin is allowed to add.
        cm = _baseline_config_map()
        cm["whole-fixed"]["flags"]["migStrategy"] = "single"
        _write_addon(path, cm)

    case(
        "a \"-fixed\" twin that diverges from its plain entry by more than "
        "deviceListStrategy fails the identical-except-for-strategy rule",
        _fixed_twin_diverges,
        "config.map['whole-fixed'] is identical to config.map['whole'] "
        "except for flags.plugin.deviceListStrategy",
    )

    def _orphan_fixed_entry(path: str) -> None:
        # mps-3-fixed has no plain "mps-3" entry at all.
        cm = _baseline_config_map()
        cm["mps-3-fixed"] = {"flags": {"plugin": {"deviceListStrategy": "volume-mounts"}}}
        _write_addon(path, cm)

    case(
        "a \"-fixed\" entry with no matching plain entry fails the orphan check",
        _orphan_fixed_entry,
        "config.map['mps-3-fixed'] names a plain entry 'mps-3' that exists",
    )

    case(
        # Removing securityContext entirely must fail only the SYS_ADMIN
        # rule, not every rule.
        "removing securityContext fails only the SYS_ADMIN rule",
        lambda path: _write_addon(path, _baseline_config_map(), with_sys_admin=False),
        "values.securityContext.capabilities.add contains SYS_ADMIN",
    )

    failures = 0
    for name, build, expect_substr in cases:
        tmp = tempfile.mkdtemp(prefix="check-device-plugin-config-map-selftest-")
        try:
            addon_path = f"{tmp}/addon.yaml"
            build(addon_path)
            rc, fails = _run(addon_path)
            if expect_substr is None:
                ok = rc == 0 and not fails
                detail = f"expected a clean pass, got rc={rc} failures={fails}"
            elif isinstance(expect_substr, list):
                expected = expect_substr
                ok = (rc != 0 and len(fails) == len(expected)
                      and all(any(e in f for f in fails) for e in expected))
                detail = f"expected exactly the failures {expected!r}, got {fails}"
            else:
                ok = rc != 0 and len(fails) == 1 and expect_substr in fails[0]
                detail = f"expected exactly one failure, the {expect_substr!r} rule, got {fails}"
            check(f"selftest: {name}", ok, detail)
            if not ok:
                failures += 1
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # --labels is exercised separately: it needs an extra constructor
    # argument main() itself does not take for the plain cases above.
    def _run_with_labels(path: str, labels: list[str]) -> tuple[int, list[str]]:
        global FAILURES
        FAILURES = []
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(path, want_labels=labels)
        return rc, list(FAILURES)

    label_checks = [
        ("--labels naming entries that exist passes cleanly",
         ["whole-fixed", "mps-2-fixed"], True, None),
        ("--labels naming a key absent from config.map fails",
         ["whole-fixed", "mps-9-fixed"],
         False, "rendered label 'mps-9-fixed' is a key in config.map"),
    ]
    tmp = tempfile.mkdtemp(prefix="check-device-plugin-config-map-selftest-labels-")
    try:
        addon_path = f"{tmp}/addon.yaml"
        _write_addon(addon_path, _baseline_config_map())
        for name, labels, want_pass, expect_substr in label_checks:
            rc, fails = _run_with_labels(addon_path, labels)
            if want_pass:
                ok = rc == 0 and not fails
                detail = f"expected a clean pass, got rc={rc} failures={fails}"
            else:
                ok = rc != 0 and any(expect_substr in f for f in fails)
                detail = f"expected the {expect_substr!r} rule to fail, got rc={rc} failures={fails}"
            check(f"selftest: {name}", ok, detail)
            if not ok:
                failures += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --revert-step2: on a config.map with every "-fixed" entry already
    # removed -- step 2's own end state --
    # the plain call must still fail (both rules it is meant to catch
    # fire), and --revert-step2 must pass cleanly on the exact same
    # file, proving it skips only those two rules and nothing else.
    def _run_revert_step2(path: str) -> tuple[int, list[str]]:
        global FAILURES
        FAILURES = []
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(path, revert_step2=True)
        return rc, list(FAILURES)

    tmp = tempfile.mkdtemp(prefix="check-device-plugin-config-map-selftest-revert-")
    try:
        addon_path = f"{tmp}/addon.yaml"
        cm = _baseline_config_map()
        del cm["whole-fixed"]
        del cm["mps-2-fixed"]
        _write_addon(addon_path, cm)
        rc_plain, fails_plain = _run(addon_path)
        ok_plain = (
            rc_plain != 0
            and any("at least one \"-fixed\" entry exists in config.map" in f for f in fails_plain)
            and any("has a matching" in f and "twin" in f for f in fails_plain)
        )
        check("selftest: step 2's own end state (every \"-fixed\" entry removed) "
              "fails the plain call on both rules --revert-step2 exists to skip",
              ok_plain, f"got rc={rc_plain} failures={fails_plain}")
        if not ok_plain:
            failures += 1
        rc_revert, fails_revert = _run_revert_step2(addon_path)
        check("selftest: the same file passes cleanly with --revert-step2",
              rc_revert == 0 and not fails_revert,
              f"expected a clean pass, got rc={rc_revert} failures={fails_revert}")
        if rc_revert != 0 or fails_revert:
            failures += 1

        # --revert-step2 must not become a blanket pass: a plain entry
        # that still, wrongly, sets the strategy key must still fail.
        cm_bad = _baseline_config_map()
        del cm_bad["whole-fixed"]
        del cm_bad["mps-2-fixed"]
        cm_bad["mps-2"].setdefault("flags", {})["plugin"] = {"deviceListStrategy": "volume-mounts"}
        addon_path_bad = f"{tmp}/addon-bad.yaml"
        _write_addon(addon_path_bad, cm_bad)
        rc_bad, fails_bad = _run_revert_step2(addon_path_bad)
        check("selftest: --revert-step2 still fails a plain entry that wrongly "
              "sets the strategy key",
              rc_bad != 0 and any(
                  "does not set flags.plugin.deviceListStrategy: volume-mounts" in f
                  for f in fails_bad
              ),
              f"got rc={rc_bad} failures={fails_bad}")
        if rc_bad == 0:
            failures += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return 1 if failures else 0


_USAGE = (
    "usage: check_device_plugin_config_map.py <addon.yaml path> "
    "[--revert-step2] [--labels LABEL ...] | "
    "check_device_plugin_config_map.py --selftest"
)

if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        sys.exit(selftest())
    if len(sys.argv) < 2:
        print(_USAGE, file=sys.stderr)
        sys.exit(2)
    _addon_path = sys.argv[1]
    _rest = sys.argv[2:]
    _revert_step2 = "--revert-step2" in _rest
    _rest = [a for a in _rest if a != "--revert-step2"]
    _labels: list[str] = []
    if _rest:
        if _rest[0] != "--labels":
            print(_USAGE, file=sys.stderr)
            sys.exit(2)
        _labels = _rest[1:]
    sys.exit(main(_addon_path, want_labels=_labels, revert_step2=_revert_step2))
