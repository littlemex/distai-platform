"""Every field of schemas/accelbench-v1alpha1.json carries both
``x-compare`` and ``x-public`` (RFC #169 section 4, section 9, step 2:
"x-compare and x-public on every field with a test that fails on an
unannotated field"). Walks every schema node reachable through
``properties`` (recursively, including array ``items`` whose own schema
declares ``properties``) and fails when either annotation is missing, or
(review finding 21) when a value is not one of the allowed tokens, and
pins a sample of the RFC's own table (section 4) and its internal-data
rules (section 9) to their actual values, not just their presence."""

import json
import os

import pytest

from conftest import load

record = load("record")

# Review finding 21: "x-public: 'banana'" or "changing context.pod to
# keep" used to pass -- find_unannotated only checked that the key
# existed. x-compare's allowed tokens come from comparability.py's own
# vocabulary (the one place that reads these values), so a typo here and
# a typo there cannot quietly agree with each other.
_ALLOWED_X_PUBLIC = {"keep", "drop", "replace"}


# The token vocabulary comparability.py's own module docstring documents
# as the only ones the comparison engine understands.
_ALLOWED_X_COMPARE_TOKENS = {"key", "warn", "result", "info", "compared_item", "ratios_per_group",
                             "never_compared", "warn_if_false", "warn_if_true", "warn_if_unknown",
                             "refuse_if_unknown", "warn_if_error"}


def _allowed_x_compare_tokens():
    return _ALLOWED_X_COMPARE_TOKENS


def find_unannotated(schema, path="$"):
    """Every path under ``schema`` (reached through ``properties``, and
    through ``items`` when the items schema itself declares properties)
    that lacks ``x-compare`` or ``x-public``, or whose value is not one of
    the allowed tokens for that annotation."""
    problems = []
    allowed_compare = _allowed_x_compare_tokens()

    def _check_x_compare(node, p):
        if "x-compare" not in node:
            problems.append(f"{p}: missing x-compare")
            return
        value = node["x-compare"]
        if not isinstance(value, dict) or set(value) != {"A", "B1", "B2"}:
            problems.append(f"{p}: x-compare must be an object with exactly A, B1, B2, got {value!r}")
            return
        for which, tokens in value.items():
            tokens = tokens if isinstance(tokens, list) else [tokens]
            bad = [t for t in tokens if t not in allowed_compare]
            if bad:
                problems.append(f"{p}.x-compare.{which}: {bad!r} not in {sorted(allowed_compare)}")

    def _walk(schema, path):
        props = schema.get("properties")
        if isinstance(props, dict):
            for name, sub in props.items():
                p = f"{path}.{name}"
                _check_x_compare(sub, p)
                if "x-public" not in sub:
                    problems.append(f"{p}: missing x-public")
                elif sub["x-public"] not in _ALLOWED_X_PUBLIC:
                    problems.append(f"{p}.x-public: {sub['x-public']!r} not in {sorted(_ALLOWED_X_PUBLIC)}")
                _walk(sub, p)
        items = schema.get("items")
        if isinstance(items, dict) and "properties" in items:
            p = path + "[]"
            _check_x_compare(items, p)
            if "x-public" not in items:
                problems.append(f"{p}: missing x-public")
            elif items["x-public"] not in _ALLOWED_X_PUBLIC:
                problems.append(f"{p}.x-public: {items['x-public']!r} not in {sorted(_ALLOWED_X_PUBLIC)}")
            _walk(items, p)

    _walk(schema, path)
    return problems


def test_every_field_of_the_real_schema_is_annotated():
    problems = find_unannotated(record.SCHEMA)
    assert problems == [], problems


def test_the_checker_itself_fails_on_an_unannotated_field():
    """Proves ``find_unannotated`` (and so this suite) actually catches a
    missing annotation, rather than passing vacuously."""
    broken = {
        "type": "object",
        "properties": {
            "fine": {"type": "string", "x-compare": {"A": "key", "B1": "key", "B2": "key"}, "x-public": "keep"},
            "oops": {"type": "string", "x-compare": {"A": "key", "B1": "key", "B2": "key"}},
        },
    }
    problems = find_unannotated(broken)
    assert problems == ["$.oops: missing x-public"]


def test_the_checker_catches_an_invalid_x_public_value():
    broken = {"type": "object", "properties": {"oops": {"type": "string",
             "x-compare": {"A": "key", "B1": "key", "B2": "key"}, "x-public": "banana"}}}
    problems = find_unannotated(broken)
    assert any("banana" in p for p in problems)


def test_the_checker_catches_an_invalid_x_compare_token():
    broken = {"type": "object", "properties": {"oops": {"type": "string",
             "x-compare": {"A": "sometimes", "B1": "key", "B2": "key"}, "x-public": "keep"}}}
    problems = find_unannotated(broken)
    assert any("sometimes" in p for p in problems)


def test_schema_id_matches_the_module_constant():
    assert record.SCHEMA["title"] == record.SCHEMA_ID
    assert record.SCHEMA["properties"]["schema"]["const"] == record.SCHEMA_ID


def test_every_top_level_required_field_is_declared():
    required = set(record.SCHEMA["required"])
    assert required == set(record.FIELDS)
    assert required <= set(record.SCHEMA["properties"])


# -- pinned RFC #169 section 4/9 assignments (review finding 21: "it also
# never loads the derived schema" -- the two sibling schema files are
# loaded and checked here too, not only accelbench-v1alpha1.json) --

@pytest.mark.parametrize("path,which,expected", [
    (("op",), "A", "key"),
    (("case_id",), "B2", "key"),
    (("toolchain", "name"), "B1", "warn"),
    (("toolchain", "versions"), "B2", "key"),
    (("schema_version", "major"), "B1", "key"),
    (("schema_version", "minor"), "B1", "info"),
    (("clock_policy", "mode"), "B2", ["key", "refuse_if_unknown"]),
    (("impl",), "B1", "compared_item"),
    (("interleave_group_id",), "B1", "ratios_per_group"),
])
def test_pinned_x_compare_assignments(path, which, expected):
    comparability = load("comparability")
    assert comparability.annotation(path, which) == (expected if isinstance(expected, list) else [expected])


@pytest.mark.parametrize("path,expected", [
    (("context", "pod"), "drop"),
    (("context", "node"), "drop"),
    (("accelerator", "details", "node"), "drop"),
    (("accuracy", "error"), "replace"),
    (("origin",), "drop"),
])
def test_pinned_x_public_assignments(path, expected):
    node = record.SCHEMA
    for key in path:
        node = node["properties"][key]
    assert node["x-public"] == expected


def _schema_dir():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(record.__file__))), "schemas")


def test_derived_schema_loads_and_is_annotated():
    with open(os.path.join(_schema_dir(), "derived-v1alpha1.json"), encoding="utf-8") as f:
        schema = json.load(f)
    assert schema["title"] == "accelbench/derived/v1alpha1"
    problems = [f"{k}: missing x-public" for k, v in schema["properties"].items() if "x-public" not in v]
    assert problems == []


def test_steps_schema_loads():
    with open(os.path.join(_schema_dir(), "steps-v1alpha1.json"), encoding="utf-8") as f:
        schema = json.load(f)
    assert schema["title"] == "accelbench/steps/v1alpha1"
    assert schema["$defs"]["step"]["properties"]["replica"]["type"] == "integer"
