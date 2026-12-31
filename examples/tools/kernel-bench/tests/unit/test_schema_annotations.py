"""Every field of schemas/accelbench-v1alpha1.json carries both
``x-compare`` and ``x-public`` (RFC #169 section 4, section 9, step 2:
"x-compare and x-public on every field with a test that fails on an
unannotated field"). Walks every schema node reachable through
``properties`` (recursively, including array ``items`` whose own schema
declares ``properties``) and fails when either annotation is missing."""

from conftest import load

record = load("record")


def find_unannotated(schema, path="$"):
    """Every path under ``schema`` (reached through ``properties``, and
    through ``items`` when the items schema itself declares properties)
    that lacks ``x-compare`` or ``x-public``."""
    problems = []
    props = schema.get("properties")
    if isinstance(props, dict):
        for name, sub in props.items():
            p = f"{path}.{name}"
            if "x-compare" not in sub:
                problems.append(f"{p}: missing x-compare")
            if "x-public" not in sub:
                problems.append(f"{p}: missing x-public")
            problems.extend(find_unannotated(sub, p))
    items = schema.get("items")
    if isinstance(items, dict) and "properties" in items:
        p = path + "[]"
        if "x-compare" not in items:
            problems.append(f"{p}: missing x-compare")
        if "x-public" not in items:
            problems.append(f"{p}: missing x-public")
        problems.extend(find_unannotated(items, p))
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
            "fine": {"type": "string", "x-compare": "key", "x-public": "keep"},
            "oops": {"type": "string", "x-compare": "key"},
        },
    }
    problems = find_unannotated(broken)
    assert problems == ["$.oops: missing x-public"]


def test_schema_id_matches_the_module_constant():
    assert record.SCHEMA["title"] == record.SCHEMA_ID
    assert record.SCHEMA["properties"]["schema"]["const"] == record.SCHEMA_ID


def test_every_top_level_required_field_is_declared():
    required = set(record.SCHEMA["required"])
    assert required == set(record.FIELDS)
    assert required <= set(record.SCHEMA["properties"])
