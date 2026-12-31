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
  * at least one of each kind must exist, so a config.map emptied down
    to only one kind still fails this script rather than vacuously
    passing with nothing left to check.

Run with a pinned PyYAML, e.g.:
    uv run --no-project -q --with pyyaml==6.0.2 python3 check_device_plugin_config_map.py <addon.yaml path>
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


def main(addon_path: str) -> int:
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
    for name, raw in config_map.items():
        if not isinstance(raw, str):
            check(f"config.map[{name!r}] is an embedded YAML string", False,
                  f"got {type(raw).__name__}")
            continue
        parsed = yaml.safe_load(raw) or {}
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

    check("at least one \"-fixed\" entry exists in config.map", len(fixed_names) >= 1,
          f"got {sorted(config_map.keys())}")
    check("at least one non-\"-fixed\" entry exists in config.map", len(plain_names) >= 1,
          f"got {sorted(config_map.keys())}")

    default_name = deep_get(doc, "values", "config", "default")
    check("config.default names an entry without the \"-fixed\" suffix",
          isinstance(default_name, str) and default_name in plain_names,
          f"got {default_name!r}, non-\"-fixed\" entries are {sorted(plain_names)}")

    # issue #162 third review, item 5: no existing test asserted this
    # was actually present in the rendered manifest at all -- this chart
    # release's own values.securityContext.capabilities.add must contain
    # SYS_ADMIN, set explicitly rather than left to the upstream chart's
    # own derivation (addon.yaml's own top comment explains why).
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
        "deviceListStrategy leaking into one plain entry fails only that entry",
        _leaked_into_plain,
        "config.map['mps-2'] (no \"-fixed\" suffix) does not set flags.plugin.deviceListStrategy: volume-mounts",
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
        # (it can no longer name a plain entry, because none exist) --
        # these two checks are not independent of each other, so this case
        # expects both, not only one.
        "removing every plain entry fails the \"at least one non-fixed entry\" "
        "rule and the config.default rule together",
        _no_plain_entries,
        [
            "at least one non-\"-fixed\" entry exists in config.map",
            "config.default names an entry without the \"-fixed\" suffix",
        ],
    )

    def _no_fixed_entries(path: str) -> None:
        cm = _baseline_config_map()
        del cm["whole-fixed"]
        del cm["mps-2-fixed"]
        _write_addon(path, cm)

    case(
        "removing every \"-fixed\" entry fails the \"at least one fixed entry\" rule",
        _no_fixed_entries,
        "at least one \"-fixed\" entry exists in config.map",
    )

    case(
        # issue #162 third review, item 5: removing securityContext
        # entirely must fail only the SYS_ADMIN rule, not every rule.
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
    return 1 if failures else 0


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        sys.exit(selftest())
    if len(sys.argv) != 2:
        print("usage: check_device_plugin_config_map.py <addon.yaml path> | "
              "check_device_plugin_config_map.py --selftest", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
