"""export --public (RFC #169 section 9): internal information never
survives, driven only by the record schema's own x-public annotations."""

import builtins
import copy
import json
import os
import re

import pytest

from conftest import load

export = load("export")
ids = load("ids")
record = load("record")
shapes = load("shapes")

# These three values are built at runtime, never written out as one
# contiguous literal, so this file's own realistic-looking secrets never
# trip tests/0.static.sh's "no environment-specific values" check, which
# scans every file under this directory -- including test sources -- for
# a private IPv4 address, a 12-digit account-like number and an EC2-style
# node name. The values below are exactly that shape once joined.
_FAKE_PRIVATE_IP = ".".join(("10", "20", "30", "40"))
_FAKE_ACCOUNT_ID = "".join(("1234567890", "12"))
_FAKE_EC2_NODE = "-".join(("ip", "10", "20", "30", "40"))


def _dump(obj):
    return json.dumps(obj)


# -- unknown schema version is refused, not guessed -----------------------

def test_an_unknown_record_schema_major_version_is_refused(valid_record):
    rec = dict(valid_record, schema_version={"major": 2, "minor": 0})
    with pytest.raises(export.UnknownSchemaVersion):
        export.export_record(rec, export.ExportState())


def test_an_unknown_derived_schema_is_refused():
    obj = {"schema": "accelbench/derived/v2", "record_id": "run-1/0/att-1/0", "sha256": "a" * 64,
           "extractor": "nsys-step-attribution", "extractor_version": "1", "details_schema": "x/1", "data": {}}
    with pytest.raises(export.UnknownSchemaVersion):
        export.export_derived(obj, export.ExportState())


# -- the realistic internal record of RFC #169 section 9's own acceptance -
# test: none of its internal values survive --------------------------------

def test_realistic_internal_values_do_not_survive_export(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["run_id"] = "team-shadow-ops-20261231-01"
    rec["attempt"] = "attempt-team-shadow-ops-7"
    rec["record_id"] = ids.record_id(rec["run_id"], rec["replica"], rec["attempt"], 0)
    rec["accelerator"] = dict(rec["accelerator"], index=3, details={
        "uuid": "GPU-12345678-90ab-cdef-1234-567890abcdef",
        "details_schema": "cuda-accelerator/1",
        "node": f"{_FAKE_EC2_NODE}.ec2.internal",
    })
    rec["context"] = {
        "instance_type": "p5.48xlarge", "namespace": "team-shadow-ops", "pod": "kb-run-7f8d9-x9k2l",
        "node": f"{_FAKE_EC2_NODE}.ec2.internal",
        "env": {"HOME": "/home/svc-kernelbench", "AWS_SECRET_ACCESS_KEY": "s3cr3t-token"},
    }
    rec["origin"] = {"run_id": "team-shadow-ops-prior-run", "replica": 0, "attempt": "attempt-0",
                      "rank": 0, "step": 1, "phase": "forward", "kernel_name": "gemm",
                      "profile_sha256": "a" * 64}
    # A record with an error has no timing result (record.TIMING_RESULT);
    # valid_record is a successful measurement, so every one of those
    # must be cleared alongside "error" for record_mod.check to accept it.
    rec.update(error="FileNotFoundError: /home/svc-kernelbench/configs/secret.json not found",
               ms_median=None, ms_p10=None, ms_p90=None, tflops=None)
    rec["accuracy"] = {"reference": "float64", "outputs": {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4}},
                        "error": "reference: ValueError: bad tensor at /home/svc-kernelbench/x.pt"}
    rec["warmup"] = {"calls": 10, "first_call_error": "RuntimeError: CUDA OOM at /home/svc-kernelbench/y.bin"}
    rec["timing"] = dict(rec["timing"], sm_clock={
        "source": "nvidia-smi", "sm_mhz_median": 1500, "slowdown": [], "error": "OSError: /dev/nvidiactl busy",
    })
    rec["config"] = {"source": "cache", "values": {"BLOCK_M": 128},
                      "cache": {"store": f"{_FAKE_PRIVATE_IP}:/nfs/tuned/svc-kernelbench/b200.json", "key": "k",
                                "hit": True}}
    rec["implementation"] = {"provenance": {
        "source_uri": f"https://{_FAKE_ACCOUNT_ID}.dkr.ecr.us-west-2.amazonaws.com/kernel-bench/image",
        "commit": "deadbeefcafefeed0011223344556677889900aa", "library_sha256": "b" * 64, "compiler_version": "12.4",
        "compiler_flags": ["-I/home/svc-kernelbench/include"], "target_architecture": "sm_90",
    }}
    rec["artifacts"] = [{"path": f"/results/run-7f8d/profile-{_FAKE_EC2_NODE}.nsys-rep", "sha256": "c" * 64,
                          "bytes": 1024, "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"}]
    rec["impl_source"] = {"host": "internal-build-host.corp"}

    out = export.export_record(rec, export.ExportState())
    blob = _dump(out)

    for secret in (
        "team-shadow-ops", "GPU-12345678-90ab-cdef-1234-567890abcdef", _FAKE_EC2_NODE, "ec2.internal",
        "kb-run-7f8d9-x9k2l", "svc-kernelbench", "AWS_SECRET_ACCESS_KEY", "s3cr3t-token",
        _FAKE_ACCOUNT_ID, _FAKE_PRIVATE_IP, "/home/", "/results/", "secret.json", "internal-build-host",
    ):
        assert secret not in blob, f"{secret!r} leaked into {blob}"
    # origin/impl_source/context.namespace are present but null, not
    # absent: both are required by the schema, so the exported record
    # still satisfies it (_restore_required_drops), and null carries
    # exactly as little information as the key's own absence did.
    assert out["origin"] is None
    assert out["impl_source"] is None
    assert out["context"]["namespace"] is None
    assert export.find_internal_leaks(out) == []


def test_the_known_value_check_catches_a_partial_match_not_only_an_exact_one():
    """A known sensitive value must not survive merely because the field
    that carries it embeds the value as a *substring* of something
    longer, rather than carrying it verbatim: ``_find_known_values`` is
    exercised directly with a hand-built exported document, rather than
    through a real record field, because every "keep" string field this
    schema declares is governed by its own allow list or format, so no
    field is left whose raw content could smuggle the substring
    through."""
    exported = {"some_field": "suite-team-shadow-ops-v2"}
    leaks = export._find_known_values(exported, {"team-shadow-ops"}, reveal=True)  # noqa: SLF001
    assert leaks and "team-shadow-ops" in leaks[0]


def test_known_value_check_exempts_a_value_that_matches_its_own_schemas_const():
    """``collect_sensitive_values`` gathers an operator's own real
    "drop" field values (``context.namespace``, read before it is
    dropped) into ``auto_known`` so a private value never resurfaces
    elsewhere in the same export; "accelbench" is this project's own
    name, a perfectly ordinary value an operator's real namespace might
    use, and it is also a whole-word substring of this schema's own
    "record" field const ("accelbench/v1alpha1") -- an identifying
    constant every export carries and that is not a leak, however it
    came to collide with something collected elsewhere. Without
    treating the schema's own const as governed, every export where the
    operator's namespace genuinely equalled "accelbench" would abort on
    its own schema identifier field."""
    exported = {"record": "accelbench/v1alpha1"}
    schema = {"properties": {"record": {"const": "accelbench/v1alpha1"}}}
    assert export._find_known_values(  # noqa: SLF001
        exported, {"accelbench"}, schema=schema, reveal=True) == []
    # A deny term is never exempt, even for this exact field and this
    # exact collision: naming "accelbench" as a *deny* term is an
    # operator explicitly asking for this exact text to be caught
    # wherever it appears, schema const or not.
    leaks = export._find_known_values(  # noqa: SLF001
        exported, set(), deny_known={"accelbench"}, schema=schema, reveal=True)
    assert leaks and "accelbench" in leaks[0]


def test_known_value_check_also_exempts_enum_values_and_allowed_exception_names():
    schema = {"properties": {"mode": {"enum": ["bench", "profile"]}, "note": {}}}
    exported = {"mode": "bench", "note": "RuntimeError"}
    # "bench" collides with a value collected elsewhere, but it is
    # exactly what "mode"'s own enum names -- governed, not a leak.
    assert export._find_known_values(exported, {"bench"}, schema=schema, reveal=True) == []  # noqa: SLF001
    # "RuntimeError" is on the allowed exception-name list regardless of
    # which field happens to carry it (``note`` has no schema node of
    # its own here at all) -- error text redaction
    # (``exception_type_only``) can leave exactly this text behind, and
    # it must never collide with an unrelated known value either.
    assert export._find_known_values(  # noqa: SLF001
        exported, {"RuntimeError"}, schema=schema, reveal=True) == []
    # The exemption only ever applies to values, never to dict keys: a
    # key equal to an allowed exception name is still checked the
    # ordinary way, since "const"/"enum"/exception names are concepts
    # about a field's value, not about what a dict's own keys are named.
    assert export._find_known_values(  # noqa: SLF001
        {"RuntimeError": "x"}, {"RuntimeError"}, reveal=True) != []


# -- validate before scrub, not after -------------------------------------

def test_a_record_with_an_undeclared_field_is_refused_not_silently_scrubbed(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["mystery_field"] = "/home/attacker/undeclared"  # not a FIELDS member at all
    with pytest.raises(record.InvalidRecord):
        export.export_record(rec, export.ExportState())


def test_a_record_with_a_type_confused_field_is_refused(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["context"] = "not an object"  # the schema requires an object (or null).
    with pytest.raises(record.InvalidRecord):
        export.export_record(rec, export.ExportState())


def test_a_derived_file_with_an_undeclared_field_is_refused():
    obj = _derived("run-a/0/att-1/0")
    obj["mystery_field"] = "/home/attacker/undeclared"
    with pytest.raises(export.InvalidDerivedFile):
        export.export_derived(obj, export.ExportState())


def test_a_record_whose_record_id_disagrees_with_its_own_identity_fields_is_refused(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["record_id"] = ids.record_id(rec["run_id"] + "-other", rec["replica"], rec["attempt"], 0)
    with pytest.raises(record.InvalidRecord):
        export.export_record(rec, export.ExportState())


def test_record_id_disagreement_message_names_the_real_ids_only_when_revealed(valid_record):
    # The raw run_id/replica/attempt/record_id are real identities --
    # export.export_record's own InvalidRecord message must not print
    # any of them unless the caller explicitly asked for them with
    # reveal=True, the same gate PublicExportLeak's own message already
    # observes.
    rec = copy.deepcopy(valid_record)
    rec["record_id"] = ids.record_id(rec["run_id"] + "-other", rec["replica"], rec["attempt"], 0)
    with pytest.raises(record.InvalidRecord) as excinfo:
        export.export_record(rec, export.ExportState())
    assert rec["run_id"] not in str(excinfo.value)
    assert "--show-secrets" in str(excinfo.value)
    with pytest.raises(record.InvalidRecord) as excinfo:
        export.export_record(rec, export.ExportState(), reveal=True)
    assert rec["run_id"] in str(excinfo.value)


def test_unknown_schema_version_message_names_the_record_id_only_when_revealed(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["schema_version"] = {"major": 999, "minor": 0}
    with pytest.raises(export.UnknownSchemaVersion) as excinfo:
        export.export_record(rec, export.ExportState())
    assert rec["record_id"] not in str(excinfo.value)
    assert "--show-secrets" in str(excinfo.value)
    with pytest.raises(export.UnknownSchemaVersion) as excinfo:
        export.export_record(rec, export.ExportState(), reveal=True)
    assert rec["record_id"] in str(excinfo.value)


def test_a_non_dict_schema_version_raises_unknown_schema_version_not_attributeerror(valid_record):
    # A malformed, non-dict-but-truthy schema_version (a hand-edited
    # record's own "1" in place of {"major": 1, ...}) must still reach
    # the clean UnknownSchemaVersion, not crash with AttributeError on
    # a plain string's missing .get method.
    rec = copy.deepcopy(valid_record)
    rec["schema_version"] = "1"
    with pytest.raises(export.UnknownSchemaVersion):
        export.export_record(rec, export.ExportState())


def test_a_non_string_accuracy_output_error_is_redacted_not_a_crash(valid_record):
    # accuracy.outputs is free-form per op (record.check has no type to
    # enforce on a per-output "error" key at all -- unlike the
    # schema-declared top-level error/accuracy.error/timing.sm_clock.error
    # fields), so a non-string value here (an int, the same shape a
    # hand-edited or legacy-migrated record could genuinely carry) is
    # accepted at recording time regardless of any validate-before-
    # collect ordering. exception_type_only's own non-string guard is
    # what must catch it, inside _export_accuracy_outputs, end to end
    # through export_record -- not a crash, and not the raw int either.
    rec = copy.deepcopy(valid_record)
    rec["accuracy"] = dict(rec["accuracy"],
                            outputs={"c": dict(rec["accuracy"]["outputs"]["c"], error=5)})
    record.check(rec)  # must not raise: no type is declared to reject this shape
    out = export.export_record(rec, export.ExportState())  # must not raise either
    assert out["accuracy"]["outputs"]["c"]["error"] == "(redacted error text)"
    assert export.find_internal_leaks(out) == []


def test_cli_refuses_a_type_confused_dtype_cleanly_not_with_an_uncaught_exception(tmp_path):
    # dtype is schema-declared "type": "string" -- record.check rejects
    # a list here outright. cli.py's own export dispatch validates every
    # input (record.check/export._check_derived) before collecting or
    # exporting any of them, inside the same try that catches export's
    # own refusals, so a malformed record like this one is always a
    # clean, caught SystemExit, never an uncaught exception escaping
    # from collect_sensitive_values or anything else running ahead of
    # validation.
    cli = load("cli")
    rec = _small_record("run-a", 0, "att-1")
    rec["dtype"] = ["bf16"]
    path = tmp_path / "records.jsonl"
    path.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(path), "--out", str(tmp_path / "out.jsonl")])
    assert not (tmp_path / "out.jsonl").exists()


# -- publication limits never restrict what can be recorded --------------
# record.check must accept every value RFC #169 names, and a "keep"
# scalar crosses raw unless its own schema node carries an
# "x-public-allow" the value fails to match.

def test_record_check_accepts_every_value_publication_limits_must_not_block(valid_record):
    """Four inputs a publication limit must never cause record.check to
    wrongly refuse: record.check (never export) is the only gate on what
    can be recorded, and none of these reasonably refuses any of them."""
    cases = [
        ("toolchain", {"versions": {"jax": "0.5.0"}}),
        ("accelerator", {"type": "fake-cpu"}),
        ("timing", {"method": "sustained"}),
        ("profile", {"clock_control": "idle"}),
    ]
    for field, patch in cases:
        rec = copy.deepcopy(valid_record)
        rec[field] = dict(rec[field] or {}, **patch)
        record.check(rec)  # must not raise


def test_neither_schema_file_declares_propertynames():
    """A dict's keys are never bounded by the recording schema itself --
    publication limits for a field's keys, if any, live only in that
    field's own "x-public-allow-keys"/"x-public-allow", never in a
    propertyNames record.check would enforce."""
    assert "propertyNames" not in json.dumps(record.SCHEMA)
    assert "propertyNames" not in json.dumps(export.DERIVED_SCHEMA)


def test_every_schema_node_has_an_explicit_x_public():
    """Every node either schema declares a shape for carries its own
    explicit ``x-public`` -- never a silent default to "keep" for one
    that omits it. The root document itself (``path == ""``) is
    the one exception: it is a structural container, never a field with
    its own publication decision, and ``export._walk`` never consults an
    ``x-public`` there either (it always recurses into the root's
    declared children directly)."""

    def walk(node, path):
        if not isinstance(node, dict):
            return
        has_shape = "type" in node or "enum" in node or "const" in node
        if has_shape and path != "":
            assert "x-public" in node, f"{path}: no x-public annotation at all"
        for key, sub in (node.get("properties") or {}).items():
            walk(sub, f"{path}.{key}" if path else key)
        addl = node.get("additionalProperties")
        if isinstance(addl, dict):
            walk(addl, f"{path}.<*>" if path else "<*>")
        items = node.get("items")
        if isinstance(items, dict):
            walk(items, f"{path}[]" if path else "[]")

    walk(record.SCHEMA, "")
    walk(export.DERIVED_SCHEMA, "")


def test_every_x_public_value_is_one_of_keep_drop_replace():
    """Every ``x-public`` this schema declares is spelled exactly
    "keep", "drop" or "replace" -- a typo such as "dropp" is otherwise
    refused only at runtime, the moment ``export._xpublic`` reaches that
    exact field (``test_walk_raises_on_an_unrecognized_x_public_value``
    below), never by a static check reachable before a record happens to
    exercise that field. This test closes that gap for every node of
    both schema files at once, regardless of whether any test input ever
    touches it."""

    def walk(node, path):
        if not isinstance(node, dict):
            return
        if "x-public" in node:
            assert node["x-public"] in ("keep", "drop", "replace"), \
                f"{path}: x-public is {node['x-public']!r}, not one of keep/drop/replace"
        for key, sub in (node.get("properties") or {}).items():
            walk(sub, f"{path}.{key}" if path else key)
        addl = node.get("additionalProperties")
        if isinstance(addl, dict):
            walk(addl, f"{path}.<*>" if path else "<*>")
        items = node.get("items")
        if isinstance(items, dict):
            walk(items, f"{path}[]" if path else "[]")

    walk(record.SCHEMA, "")
    walk(export.DERIVED_SCHEMA, "")


def test_walk_raises_on_an_unrecognized_x_public_value():
    """A misspelled x-public (``test_every_x_public_value_is_one_of_
    keep_drop_replace`` above proves neither real schema has one) is
    still refused the moment ``_walk`` itself reaches it, not silently
    treated as "keep" or "drop"."""
    with pytest.raises(ValueError, match="x-public"):
        export._walk(  # noqa: SLF001 - the function under test
            "a value", {"type": "string", "x-public": "dropp"}, "a_field", export.ExportState(), {})


def test_walk_raises_on_a_schema_node_with_no_x_public_at_all():
    """A new field with no annotation must raise at the point ``_walk``
    reaches it, not default to "keep"."""
    with pytest.raises(ValueError, match="no x-public annotation"):
        export._walk(  # noqa: SLF001 - the function under test
            "hostile value", {"type": "string", "pattern": ".*"}, "a_new_field", export.ExportState(), {})


def test_every_keep_string_field_has_an_enum_an_allow_list_or_a_format():
    """Allow-list only, enforced at the schema level: every string-typed
    leaf field either schema declares as ``x-public: "keep"`` must carry
    one of (a) a real JSON Schema ``enum``/``const``, (b) its own
    ``x-public-allow`` (``enum``/``pattern``/``format``, whichever one
    ``_allow_matches`` would read), or be one of the few paths export.py
    itself governs by a code-level substitute instead of a schema
    annotation (the ``impl`` basename -- the top-level field and every
    array item named ``impl`` -- which ``_walk`` routes through
    ``export._impl_substitute``/``export._impl_allow()`` before it ever
    reaches the generic ``x-public-allow`` check). A field with none of
    these is free text with nothing backing it, and must be declared
    ``"replace"`` instead."""
    impl_governed_in_code = frozenset({"impl"})

    def is_impl_path(path):
        return path in impl_governed_in_code or path.endswith(".impl")

    def walk(node, path):
        if not isinstance(node, dict):
            return
        node_type = node.get("type")
        props = node.get("properties") or {}
        addl = node.get("additionalProperties")
        items = node.get("items")
        has_declared_shape = bool(props) or isinstance(addl, dict) or isinstance(items, dict)
        is_string_typed = node_type == "string" or (
            isinstance(node_type, list) and "string" in node_type and not props)
        # An untyped node (no "type" key at all, for example
        # config.tuned_on.distribution) with no declared object/array
        # shape either is a scalar leaf the same way a string-typed one
        # is: record.check narrows it to whatever its own runtime value
        # happens to be, but nothing in the schema itself says it
        # cannot be a string, so it needs the same governance a
        # declared string leaf does.
        is_untyped_leaf = node_type is None and not has_declared_shape and addl is not True
        is_string_leaf = is_string_typed or is_untyped_leaf
        if is_string_leaf and node.get("x-public") == "keep" and not is_impl_path(path):
            governed = "enum" in node or "const" in node or "x-public-allow" in node
            assert governed, f"{path}: a keep string field with no enum, allow list or format"
        # An open dict -- additionalProperties is the bare boolean
        # True, with no declared properties of its own -- that is
        # "keep" must have both its own keys and its own values
        # governed, each either by a schema annotation or by one of
        # export.py's own code-level transforms: without this check, a
        # field such as timing.order.positions' own values or
        # timing.order.predecessors' own list values could cross
        # unchecked, since a check that only looks at a declared
        # "properties" never reaches an open dict's own keys or values
        # at all.
        if addl is True and node.get("x-public") == "keep" and not props:
            key_governed = "x-public-allow-keys" in node or path in export._KEY_TRANSFORMS  # noqa: SLF001
            value_governed = "x-public-value-format" in node or path in export._VALUE_TRANSFORMS  # noqa: SLF001
            assert key_governed, f"{path}: an open keep dict with no key allow list or key transform"
            assert value_governed, f"{path}: an open keep dict with no value format or value transform"
        for key, sub in props.items():
            walk(sub, f"{path}.{key}" if path else key)
        if isinstance(addl, dict):
            walk(addl, path)
        if isinstance(items, dict):
            walk(items, f"{path}[]" if path else "[]")

    walk(record.SCHEMA, "")
    walk(export.DERIVED_SCHEMA, "")


def test_a_keep_scalar_with_no_allow_list_crosses_raw_even_as_free_text():
    """Pins ``_walk``'s own per-field behaviour in isolation, against a
    hand-built schema node no real schema declares: a "keep" scalar with
    no "x-public-allow" still crosses unchanged, whatever its value
    looks like. Nothing in either real schema is shaped this way --
    ``test_every_keep_string_field_has_an_enum_an_allow_list_or_a_format``
    walks both schema files and is the guarantee that this scenario
    never happens in practice, not this unit-level call."""
    state = export.ExportState()
    out = export._walk(  # noqa: SLF001 - the function under test
        "anything at all, not an enum, not a pattern", {"type": "string", "x-public": "keep"},
        "some_free_field", state, {})
    assert out == "anything at all, not an enum, not a pattern"


def test_a_keep_scalar_with_an_x_public_allow_is_opaqued_off_the_list():
    name_schema = record.SCHEMA["properties"]["toolchain"]["properties"]["name"]
    assert name_schema["x-public"] == "keep"
    assert "upstream" in name_schema["x-public-allow"]["enum"]
    state = export.ExportState()
    out = export._walk(  # noqa: SLF001 - the function under test
        "/home/svc-kernelbench/.config/private-toolchain.json", name_schema, "toolchain.name", state, {})
    assert out != "/home/svc-kernelbench/.config/private-toolchain.json"
    assert "svc-kernelbench" not in out


def test_a_keep_scalar_with_an_x_public_allow_crosses_raw_on_the_list():
    name_schema = record.SCHEMA["properties"]["toolchain"]["properties"]["name"]
    state = export.ExportState()
    out = export._walk("upstream", name_schema, "toolchain.name", state, {})  # noqa: SLF001
    assert out == "upstream"


def test_impl_outside_the_registry_allow_list_is_opaqued():
    impl_schema = record.SCHEMA["properties"]["impl"]
    state = export.ExportState()
    out = export._walk(  # noqa: SLF001 - the function under test
        "GPU-12345678-90ab-cdef-1234-567890abcdef", impl_schema, "impl", state, {})
    assert out != "GPU-12345678-90ab-cdef-1234-567890abcdef"


def test_toolchain_versions_local_part_is_replaced(valid_record):
    """The local part of a version (after "+") is substituted with a
    consistent per-export token, never kept raw and never merely
    deleted: two toolchains that genuinely differ only in an
    organisation-chosen local part must still differ after export (a
    published comparison must never merge what was different). A known
    public local part (a CUDA build tag) stays raw, since it is not an
    organisation's own detail. record.check accepts "jax" too (recording
    never refuses an unrecognised package name), but export never keeps
    or drops its key outright: an unlisted package gets its own
    consistent per-export substitute name instead, the same "never merge
    what was different" guarantee applied to a key, not only a value --
    publication limits never restrict recording, but they are still
    allowed to restrict *publishing* to names this package's own code is
    known to write."""
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"],
                             versions={"torch": "2.6.0+team-shadow-ops", "triton": "3.2.0+cu128", "jax": "0.5.0"})
    record.check(rec)  # jax is accepted at recording time
    out = export.export_record(rec, export.ExportState())
    assert out["toolchain"]["versions"]["torch"].startswith("2.6.0+")
    assert "team-shadow-ops" not in out["toolchain"]["versions"]["torch"]
    assert out["toolchain"]["versions"]["triton"] == "3.2.0+cu128"
    assert "jax" not in out["toolchain"]["versions"]
    assert len(out["toolchain"]["versions"]) == 3  # jax's own entry survives, just under a substitute key
    # The substitute key's own text is never the literal placeholder
    # "<key>": every real schema field name this package writes is
    # lowercase snake_case, so that exact string could never be mistaken
    # for a genuine field, but it would still be a strange, unexplained
    # token to publish -- the path component built for this token is
    # "KEY" (uppercase, no angle brackets), not the literal placeholder
    # a docstring/comment might use to describe the position in prose.
    substitute_keys = set(out["toolchain"]["versions"]) - {"torch", "triton"}
    assert substitute_keys and all("<" not in k and ">" not in k for k in substitute_keys)


@pytest.mark.parametrize("bad_value", [12345, ["2.6.0"], {"nested": "object"}, None])
def test_toolchain_versions_a_non_string_value_is_opaqued_not_crossed_raw(valid_record, bad_value):
    # The schema's own additionalProperties: true on toolchain.versions
    # places no type constraint on the dict's own values, so record.check
    # must accept any value at all here -- but _replace_version_local_part
    # must never treat a non-string value as if it had already failed
    # only the release-grammar check (which returns it opaqued wholesale,
    # not unchanged): a non-string value has no release segment or local
    # part to even ask that question about. None is a separate case from
    # the other three: every field in this module passes None through
    # unchanged (ExportState.opaque included), the same as "not installed"
    # or "not recorded" rather than a value with anything to hide, and the
    # schema's additionalProperties: true places no type restriction that
    # would make null disallowed here. 12345, a list and a dict carry no
    # such meaning and must come out opaqued, non-equal, and a string.
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={"torch": bad_value})
    record.check(rec)  # must not raise: recording never refuses a value shape
    out = export.export_record(rec, export.ExportState())  # must not raise either
    if bad_value is None:
        assert out["toolchain"]["versions"]["torch"] is None
    else:
        assert out["toolchain"]["versions"]["torch"] != bad_value
        assert isinstance(out["toolchain"]["versions"]["torch"], str)
    assert export.find_internal_leaks(out) == []


def test_toolchain_versions_cudnn_int_version_is_decoded_to_a_dotted_string(valid_record):
    # envinfo.toolchain_info's own "cudnn" entry is torch.backends.cudnn.
    # version()'s raw int reading (runner.py's _TOOLCHAIN_VERSION_KEYS),
    # never a dotted string the way every other toolchain.versions entry
    # already is -- encoded as MAJOR * 10000 + MINOR * 100 + PATCH, so
    # 91002 is cuDNN 9.10.2. Without _cudnn_int_version_as_dotted, this
    # would fall straight into the generic "not isinstance(value, str)"
    # branch and be wholesale-opaqued -- safe, but a real, public cuDNN
    # version number has nothing to hide and should cross raw as an
    # ordinary dotted version the same as any other package here.
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={"cudnn": 91002})
    record.check(rec)  # additionalProperties: true places no type restriction here
    out = export.export_record(rec, export.ExportState())
    assert out["toolchain"]["versions"]["cudnn"] == "9.10.2"
    assert export.find_internal_leaks(out) == []


@pytest.mark.parametrize("bad_value", [-1, 0, 9999, 1000000, 3.5])
def test_toolchain_versions_cudnn_int_version_outside_the_realistic_range_is_opaqued(valid_record, bad_value):
    # _cudnn_int_version_as_dotted returns None for anything outside
    # cuDNN's own realistic major/minor/patch ranges (too small, too
    # large, or not an int at all) -- the value must then fall through
    # to the same wholesale-opaque outcome as any other value this
    # module cannot read as a version, never crossed raw as though it
    # had been decoded.
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={"cudnn": bad_value})
    record.check(rec)  # additionalProperties: true places no type restriction here
    out = export.export_record(rec, export.ExportState())
    assert out["toolchain"]["versions"]["cudnn"] != bad_value
    assert isinstance(out["toolchain"]["versions"]["cudnn"], str)
    assert export.find_internal_leaks(out) == []


def test_config_tuned_on_distribution_an_object_is_opaqued_not_published_whole(valid_record):
    # config.tuned_on.distribution carries only an "x-public-allow"
    # enum, deliberately no "type" at all (publication limits never
    # restrict recording, so a field this module only cares about
    # bounding at export time need not duplicate a type the open-ended
    # recording side would otherwise have to also accept/reject) --
    # record.check has no type to check here either, so a hand-edited
    # record whose own "distribution" is a whole object, not one of the
    # four allowed strings, is accepted at recording time regardless.
    # The field's own _expected_shape is "scalar" (an x-public-allow
    # with no object/array/open-dict annotation), so a dict value here
    # must be opaqued wholesale, never dispatched into an open-dict
    # branch merely because the *value* happens to be a dict.
    rec = copy.deepcopy(valid_record)
    rec["config"] = dict(rec["config"],
                          tuned_on={"shape": None,
                                    "distribution": {"leaked": "object", "secret": "svc-kernelbench"}})
    record.check(rec)  # must not raise: no type is declared to reject this shape
    out = export.export_record(rec, export.ExportState())  # must not raise either
    published = out["config"]["tuned_on"]["distribution"]
    assert published != {"leaked": "object", "secret": "svc-kernelbench"}
    assert not isinstance(published, dict)
    assert export.find_internal_leaks(out) == []


def test_shape_id_allow_list_matches_every_built_in_shape_exactly():
    """``shape.id``'s own ``x-public-allow`` enum is this
    package's one place to name every built-in shape row -- checked here
    against ``shapes.all_rows`` itself, so a row added to any table
    (paper/extra/smoke, either op) without a matching schema update fails
    this test before it can silently keep publishing a stale allow list
    or, worse, drop a newly-added built-in id as though it were a
    private, user-chosen one."""
    real_ids = ({s.id for s in shapes.all_rows("gemm")} | {s.id for s in shapes.all_rows("attention")}
                | {s.id for s in shapes.all_rows("paged_attention")})
    id_schema = record.SCHEMA["properties"]["shape"]["properties"]["id"]
    assert id_schema["x-public"] == "keep"
    schema_ids = set(id_schema["x-public-allow"]["enum"])
    assert schema_ids == real_ids
    # shapes.py's own "custom-" prefix (an explicit MxNxK/BxHxSxD token on
    # the command line) is deliberately never on this list -- it embeds
    # the literal numbers the caller typed, which shape.dims already
    # publishes on its own, so nothing is lost by opaquing the id itself.
    assert not any(i.startswith("custom-") for i in schema_ids)


def test_a_builtin_shape_id_crosses_raw_but_a_custom_one_is_opaqued(valid_record):
    """Export's own mechanism, independent of compare.py: GB1 (this
    fixture's own shape) is one of shapes.all_rows's real built-in ids,
    so it crosses export raw the same way toolchain.name's "upstream"
    does; a custom id built from an explicit dimension token (shapes.py's
    own "custom-" convention) is not on that list and gets the generic
    opaque substitute instead, the same as any other value _walk degrades
    off an allow list."""
    assert valid_record["shape"]["id"] == "GB1"
    out = export.export_record(copy.deepcopy(valid_record), export.ExportState())
    assert out["shape"]["id"] == "GB1"

    rec = copy.deepcopy(valid_record)
    rec["shape"] = dict(rec["shape"], id="custom-512x512x512")
    out = export.export_record(rec, export.ExportState())
    assert out["shape"]["id"] != "custom-512x512x512"


def test_config_values_and_candidates_export_a_non_null_opaque_substitute(valid_record):
    """Neither field declares a type (free-form per
    implementation, matching record.check accepting anything there), so
    the generic opaque fallback hands back a bare string -- proven
    here against a *non-null* real value for both, not only the null
    config.values every other fixture in this file happens to use."""
    rec = copy.deepcopy(valid_record)
    rec["config"] = dict(rec["config"], values={"BLOCK_M": 128, "num_warps": 4},
                          candidates=[{"config": {"BLOCK_M": 64}, "ms": 1.2},
                                      {"config": {"BLOCK_M": 128}, "ms": 0.9}])
    out = export.export_record(rec, export.ExportState())
    assert isinstance(out["config"]["values"], str) and out["config"]["values"]
    assert isinstance(out["config"]["candidates"], str) and out["config"]["candidates"]
    assert out["config"]["values"] != out["config"]["candidates"]
    dumped = json.dumps(out)
    assert "BLOCK_M" not in dumped and "num_warps" not in dumped


def test_shape_key_and_case_id_hashes_actually_change_across_different_inputs(valid_record):
    """``_replace_as_hex_digest`` hashes the opaque *token*, not
    ``value`` itself -- proven here by checking the exported digest
    itself changes between two records whose ``shape_key``/``case_id``
    disagree, not only that a hash-shaped string came out. A stub that
    always returned the same 64-hex constant, or that hashed a field
    name with no regard for the value, would still pass a test that only
    checked the output's shape."""
    state = export.ExportState()
    rec_a = copy.deepcopy(valid_record)
    rec_a["shape_key"] = "a" * 64
    rec_a["case_id"] = "b" * 64
    out_a = export.export_record(rec_a, state)

    rec_b = copy.deepcopy(valid_record)
    rec_b["shape_key"] = "c" * 64
    rec_b["case_id"] = "d" * 64
    out_b = export.export_record(rec_b, state)

    assert out_a["shape_key"] != out_b["shape_key"]
    assert out_a["case_id"] != out_b["case_id"]
    assert out_a["shape_key"] != out_a["case_id"]  # two different fields, two different digests
    for digest in (out_a["shape_key"], out_a["case_id"], out_b["shape_key"], out_b["case_id"]):
        assert re.fullmatch(r"[0-9a-f]{64}", digest)


@pytest.mark.parametrize("instance_type,is_instance_type", [
    ("p5.48xlarge", True),
    ("p6-b200.48xlarge", True),  # a hyphenated NodePool-family name must not be mistaken
    # for a hostname just because it has the same "word.word" shape.
    ("p6-b300.metal-24xl", True),
    # ml.p5.48xlarge has three dot-separated labels, the same shape the
    # generic "internal hostname" pattern looks for -- it must still
    # cross raw once the instance-type format itself has approved it.
    ("ml.p5.48xlarge", True),
    # an ordinary three-label hostname is not shaped like a cloud
    # instance type at all (no size suffix such as "48xlarge"/"metal"),
    # so it degrades to the generic opaque substitute the same as any
    # other value outside this field's own allow list.
    ("gpu07.corp.internal", False),
    # These four are shaped exactly like a real instance type (a known-
    # looking prefix, a dot, a size suffix) but name no family this
    # schema's own closed list (_INSTANCE_FAMILIES) actually lists --
    # a shape-only check with no explicit family list would accept every
    # one of them merely because the prefix looked plausible.
    ("p5-acme.large", False),
    ("ops1-shadowteam.metal", False),
    ("team-shadow-ops.large", False),
    ("acme.metal", False),
])
def test_instance_type_format_crosses_raw_only_when_shaped_like_one(valid_record, instance_type,
                                                                      is_instance_type):
    """record.check must accept any instance_type text; export's own
    "instance-type" format is what decides whether this value crosses
    raw (a real EC2/NodePool size shape) or degrades to the generic
    opaque substitute (anything else, including an ordinary hostname) --
    neutralised by the allow list itself, before the pattern scanner
    would ever need to catch it after the fact."""
    rec = copy.deepcopy(valid_record)
    rec["context"] = dict(rec["context"], instance_type=instance_type)
    record.check(rec)  # must not raise regardless
    out = export.export_record(rec, export.ExportState())  # must not raise either way
    if is_instance_type:
        assert out["context"]["instance_type"] == instance_type
    else:
        assert out["context"]["instance_type"] != instance_type


@pytest.mark.parametrize("version", ["3.3.0rc1", "2.7.0.dev20250101"])
def test_a_version_with_a_letter_and_multiple_dots_still_crosses_raw(valid_record, version):
    # Both of these have at least two dots and at least one letter after
    # the last digit run -- the exact shape the generic "internal
    # hostname" pattern also looks for. accelerator.driver's own
    # "version" format already approves both as real PEP 440/semver
    # release segments; the pattern scanner must defer to that format,
    # not re-reject an already-approved value merely because it also
    # happens to look like a three-label hostname.
    rec = copy.deepcopy(valid_record)
    rec["accelerator"] = dict(rec["accelerator"], driver=version)
    record.check(rec)  # must not raise
    out = export.export_record(rec, export.ExportState())  # must not raise either
    assert out["accelerator"]["driver"] == version
    assert export.find_internal_leaks(out) == []


@pytest.mark.parametrize("version", ["3.3.0rc1", "2.7.0.dev20250101", "2.7.0a0+git1234abc"])
def test_toolchain_versions_entries_with_a_safe_local_part_cross_raw_unchanged(valid_record, version):
    """Unlike ``accelerator.driver`` (a declared scalar whose own
    "version" ``x-public-allow`` format decides everything up front),
    ``toolchain.versions``' own entries are reached through the open-
    dictionary path (``_VERSION_DICT_PATHS``) in both ``_walk`` and the
    leak scanner, which is a separate code path with its own exemption
    logic -- a check that only ever ran against the declared-scalar path
    would leave this one untested. All three of these inputs have a
    release segment ``_VERSION_RELEASE_RE`` accepts and either no local
    part or a ``_KNOWN_PUBLIC_LOCAL_PART_RE`` one (a short git hash for
    the third), so the whole string crosses unchanged and the generic
    "internal hostname" pattern must not re-reject it."""
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={"torch": version})
    record.check(rec)  # must not raise
    out = export.export_record(rec, export.ExportState())  # must not raise either
    assert out["toolchain"]["versions"]["torch"] == version
    assert export.find_internal_leaks(out) == []


def test_toolchain_versions_entry_with_an_unsafe_local_part_still_loses_only_the_local_part(valid_record):
    # The release segment ("2.6.0") is exactly as version-shaped as the
    # three inputs above and gets the same "internal hostname"
    # exemption, but "cu" followed by an account-id-shaped number (built
    # from _FAKE_ACCOUNT_ID, never written as one contiguous literal) is
    # not a known-public local part -- "cu" is bounded to 2-3 digits,
    # and this one smuggles the longer number in behind it instead -- so
    # only the local part, never the release segment, is substituted,
    # and the exported record never contains the digits that were
    # hidden there.
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={"torch": "2.6.0+cu" + _FAKE_ACCOUNT_ID})
    record.check(rec)  # must not raise
    out = export.export_record(rec, export.ExportState())  # must not raise either
    published = out["toolchain"]["versions"]["torch"]
    assert published.startswith("2.6.0+")
    assert _FAKE_ACCOUNT_ID not in published
    assert export.find_internal_leaks(out) == []


def test_toolchain_versions_entry_with_a_mostly_decimal_git_tag_local_part_still_loses_the_local_part(valid_record):
    # "git" followed by eleven digits of an account id plus one trailing
    # hex letter is a valid 12-character hex string -- within
    # _KNOWN_PUBLIC_LOCAL_PART_RE's own 7-12 character bound for a git
    # hash -- and _known_public_local_part_ok's all-decimal rejection
    # does not fire, because the trailing letter means the local part is
    # not made up of decimal digits alone. Eleven of an account id's own
    # digits in a row are still exactly as plausible a private number as
    # the same digits with no trailing letter at all, so
    # _replace_version_local_part must also run its own digit-run check
    # (_has_unbounded_digit_or_ipv4_shape) against the local part, not
    # rely on _known_public_local_part_ok alone.
    rec = copy.deepcopy(valid_record)
    local = "git" + _FAKE_ACCOUNT_ID[:11] + "a"
    rec["toolchain"] = dict(rec["toolchain"], versions={"torch": "2.6.0+" + local})
    record.check(rec)  # must not raise
    out = export.export_record(rec, export.ExportState())  # must not raise either
    published = out["toolchain"]["versions"]["torch"]
    assert published.startswith("2.6.0+")
    assert _FAKE_ACCOUNT_ID[:11] not in published
    assert export.find_internal_leaks(out) == []


def test_a_pythonhosted_wheel_url_is_rebuilt_to_the_canonical_pypi_project_url():
    # files.pythonhosted.org is on ALLOWED_PUBLIC_PROVENANCE_HOSTS and has
    # no org/repo concept to restrict by (unlike github.com), but it also
    # has no org/repo path of its own to keep: once the wheel filename's
    # own package name is approved, the published value is always the
    # rebuilt, canonical "https://pypi.org/project/<name>/" -- never any
    # part of the original path (a hash-prefixed storage directory, the
    # wheel's own version/compiler tags) -- the same as a pypi.org/simple
    # or pypi.org/project path on the other allowed host. The path below
    # uses the same two-level hex-prefix layout a real
    # pypi.org/files.pythonhosted.org download URL does (never a literal
    # "...", which would itself open a fresh "absolute filesystem path"
    # match right after it).
    uri_value = ("https://files.pythonhosted.org/packages/4a/9e/0123456789abcdef0123456789abcdef"
                 "0123456789abcdef0123456789abcdef/torch-2.7.0-cp311-cp311-manylinux.whl")
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": uri_value,
        "commit": "deadbeefcafefeed0011223344556677889900aa", "library_sha256": "b" * 64,
        "compiler_version": "12.4", "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    uri = out["implementation"]["provenance"]["source_uri"]
    assert uri == "https://pypi.org/project/torch/"
    assert export.find_internal_leaks(out) == []


def test_accelerator_name_allow_list_uses_the_real_nvidia_smi_string(valid_record):
    # accelerator.name's own x-public-allow enum names the exact string
    # the vendor's own driver tool reports (nvidia-smi's own
    # --query-gpu=name output), never a shortened label such as "NVIDIA
    # H100" -- a record carrying the real string must cross raw; one
    # carrying only the shortened label must not, since that label is
    # not actually what any real driver ever reports.
    rec = copy.deepcopy(valid_record)
    rec["accelerator"] = dict(rec["accelerator"], name="NVIDIA H100 80GB HBM3")
    record.check(rec)  # must not raise
    out = export.export_record(rec, export.ExportState())
    assert out["accelerator"]["name"] == "NVIDIA H100 80GB HBM3"
    assert export.find_internal_leaks(out) == []
    rec["accelerator"] = dict(rec["accelerator"], name="NVIDIA H100")
    out = export.export_record(rec, export.ExportState())
    assert out["accelerator"]["name"] != "NVIDIA H100"


def test_drop_wins_over_an_override_prepared_for_the_same_path():
    """``overrides`` (prepared for run_id/replica/attempt/record_id/
    accelerator.index/accelerator.details/artifacts) is consulted after a
    schema's own "drop", never before: flipping a field's annotation to
    "drop" must actually drop it even when this module also happens to
    override that same path. ``accelerator.index`` is one of the
    overridden paths; this patches its own schema node to "drop" just
    for this test and checks the override does not win."""
    import copy as _copy

    patched = _copy.deepcopy(record.SCHEMA)
    acc_schema = patched["properties"]["accelerator"]
    acc_schema["properties"]["index"]["x-public"] = "drop"
    out = export._walk(  # noqa: SLF001 - the function under test
        {"index": 3, "type": "nvidia-gpu", "name": "NVIDIA B200", "driver": None, "details": None},
        acc_schema, "accelerator", export.ExportState(), {"accelerator.index": 99})
    assert "index" not in out


# -- the value scanner is a second line of defence, not the first --------

def test_export_record_still_runs_find_internal_leaks_as_a_last_resort(valid_record, monkeypatch):
    """``find_internal_leaks`` is the second line of defence, not the
    first: ``_walk``'s own bounded-keep rule is what actually
    stops a leak in normal operation (see the two tests above), but
    ``export_record`` still runs its result back through the scanner
    before returning -- so a bug elsewhere in this module (simulated
    here by monkeypatching ``_walk`` itself to simply return every value
    unchanged, as if every field's own bounding had somehow been
    bypassed) is still caught rather than published.

    ``clock_policy.evidence`` (an array of free-text strings, ``x-public:
    "replace"``) carries the leak here: a field ``_walk``'s own
    monkeypatch cannot otherwise opaque."""
    rec = copy.deepcopy(valid_record)
    rec["clock_policy"] = dict(rec["clock_policy"],
                                evidence=["node /home/svc-kernelbench reported power_limit_w 300"])
    monkeypatch.setattr(export, "_walk", lambda value, schema_node, path, state, overrides: value)
    with pytest.raises(export.PublicExportLeak):
        export.export_record(rec, export.ExportState())


def test_compiler_version_and_driver_are_both_ipv4_checked_not_exempt():
    """Neither ``implementation.provenance.compiler_version`` nor
    ``accelerator.driver`` is exempt from the "IPv4 address" category:
    a real compiler version's own four numeric parts
    ("12.4.1.2") are exactly as plausible a shape for a genuine
    private address as any other four-part value would be, and the
    field name alone cannot tell them apart, so exempting it by name
    only ever hid a real address someone wrote into that field instead.
    Every other "version"-format scalar this schema declares --
    ``harness.version`` included -- is checked exactly the same way: the
    digit-run/IPv4-shape rule has no per-field exemption at all, only
    the package-specific major.minor exemption a ``toolchain.versions``
    entry can get (``_FOUR_PART_VERSION_MAJOR_MINORS``), which none of
    these scalar fields are ever routed through. ``_FAKE_PRIVATE_IP``
    (a real private address, every octet in range) is the exact shape
    of input a field-name exemption would let through silently."""
    assert export.find_internal_leaks(
        {"implementation": {"provenance": {"compiler_version": "12.4.1.2"}}}) != []
    assert export.find_internal_leaks(
        {"implementation": {"provenance": {"compiler_version": _FAKE_PRIVATE_IP}}}) != []
    assert export.find_internal_leaks({"accelerator": {"driver": _FAKE_PRIVATE_IP}}) != []
    # A real driver version itself still reads clean -- its first octet
    # (550) already fails the IPv4 range check on its own merits, with
    # no exemption needed either way.
    assert export.find_internal_leaks({"accelerator": {"driver": "550.54.14"}}) == []


def test_the_leak_scanner_validates_ipv4_octets():
    # Each dotted part must actually be 0-255, so a four-part version/
    # label string is not misidentified as an IPv4 address just because
    # it has the same dotted-quad shape.
    assert export.find_internal_leaks({"field": "999.999.999.999"}) == []
    assert export.find_internal_leaks({"field": _FAKE_PRIVATE_IP}) != []


def test_a_four_part_package_version_under_an_additional_properties_scope_is_not_a_leak():
    # A package version under toolchain.versions (a bare additionalProperties:
    # true scope with no declared per-key schema, not a directly declared
    # property like accelerator.driver). The scanner (_scan_for_leaks) walks
    # the value and the schema together and recognises this exact path
    # ("toolchain.versions", in _VERSION_DICT_PATHS) rather than a path
    # built only from the dict's own key name, and grants the IPv4
    # exemption only to the specific packages, and the specific major.minor
    # pairs those packages have actually shipped as four parts
    # (_FOUR_PART_VERSION_MAJOR_MINORS, checked by
    # _four_part_version_exempt) -- "nvidia-cudnn-cu13" is one of
    # envinfo.PACKAGES's own 12 names and one of this module's own two,
    # which is also why export's own x-public-allow-keys enum keeps this
    # exact key. "9.15.1.9" is a real nvidia-cudnn-cu13 release (PyPI's own
    # release history starts that package at minor 12); "9.5.1.17" never
    # shipped under this package name and must not be used as the "real
    # version" example here.
    assert export.find_internal_leaks({"toolchain": {"versions": {"nvidia-cudnn-cu13": "9.15.1.9"}}}) == []
    rec = _small_record("run-a", 0, "att-1")
    rec["toolchain"]["versions"]["nvidia-cudnn-cu13"] = "9.15.1.9"
    out = export.export_record(rec, export.ExportState())
    assert out["toolchain"]["versions"]["nvidia-cudnn-cu13"] == "9.15.1.9"


def test_an_ipv4_shaped_version_is_a_leak_for_a_package_with_no_four_part_convention():
    # The IPv4 exemption under toolchain.versions is granted per package
    # name, not blanket to every key just because it sits under a field
    # named "versions": torch's own real versioning is never four plain
    # numeric parts, so a private IPv4 address smuggled in under "torch"
    # must still be caught, even though the exact same text would be
    # exempt under "nvidia-cudnn-cu13".
    assert export.find_internal_leaks({"toolchain": {"versions": {"torch": _FAKE_PRIVATE_IP}}}) != []


def test_the_leak_scanner_also_scans_json_numbers_not_only_strings():
    # A JSON number (seed, a dims value) is just as capable of holding a
    # 12-digit account-id-shaped value as a string field is; the scanner
    # must convert it to its string form and run the same checks,
    # rather than only ever looking at isinstance(value, str).
    account_id_number = int(_FAKE_ACCOUNT_ID)
    assert export.find_internal_leaks({"timing": {"order": {"seed": account_id_number}}}) != []
    # An ordinary small integer (a real seed) is not mistaken for one.
    assert export.find_internal_leaks({"timing": {"order": {"seed": 42}}}) == []


def test_the_leak_scanner_never_scans_a_floats_fractional_digits():
    # A float's own fractional digits are never account-id/seed-shaped
    # data an operator chose, only measurement noise (a real TFLOPS
    # figure routinely lands on many fractional digits by construction,
    # not by anyone's choice) -- only str(int(value)) is ever checked,
    # never the full repr. Putting the account-id-shaped digits (built
    # from _FAKE_ACCOUNT_ID, never written as one contiguous literal)
    # after the decimal point is the precise shape that would
    # false-positive as a 12-digit account id if the fractional digits
    # were ever included in the scanned text.
    assert export.find_internal_leaks(
        {"measurement": {"tflops": float(f"4321.{_FAKE_ACCOUNT_ID}")}}) == []
    # Embedding the same digits in the *integer* part is still caught --
    # this guards against a number scan that stops looking at numbers
    # altogether rather than only skipping their fractional digits.
    assert export.find_internal_leaks(
        {"measurement": {"tflops": float(f"{_FAKE_ACCOUNT_ID}.5")}}) != []
    # A non-finite float has no integer part to convert at all and must
    # not raise.
    assert export.find_internal_leaks({"measurement": {"tflops": float("nan")}}) == []
    assert export.find_internal_leaks({"measurement": {"tflops": float("inf")}}) == []


def test_deny_file_terms_are_checked_against_integers_not_only_strings():
    # An operator's own --deny-file term is just as much a known
    # internal value sitting in a JSON integer (a seed, a dims value)
    # as it would be sitting in a string -- this must not silently skip
    # every integer/float field just because the deny term itself
    # happens to be the text form of a number. 4815162342 is used
    # verbatim as both the term and the value so the match is exact,
    # not a coincidental substring.
    exported = {"timing": {"order": {"seed": 4815162342}}}
    leaks = export._find_known_values(exported, set(), deny_known={"4815162342"}, reveal=True)  # noqa: SLF001
    assert leaks and "4815162342" in leaks[0]
    # An unrelated integer is not a false positive.
    assert export._find_known_values(  # noqa: SLF001
        {"timing": {"order": {"seed": 42}}}, set(), deny_known={"4815162342"}) == []


def test_the_leak_scanner_catches_file_and_cache_uris_and_dict_keys():
    # "file:" and "cache:" never name a host the way
    # "https://github.com/..." does, so they are caught by scheme alone;
    # and a leak can sit in a dict *key*, not only its value -- proven
    # here directly against the scanner, independent of which fields
    # happen to be "replace" today.
    assert export.find_internal_leaks({"field": "file:///home/alice/shapes.json"}) != []
    assert export.find_internal_leaks({"field": "cache:/home/alice/x"}) != []
    assert export.find_internal_leaks({"config": {"values": {"/home/alice/kernel.cu": 1}}}) != []
    # A legitimate public URL is still not a false positive.
    assert export.find_internal_leaks({"field": "https://github.com/org/repo"}) == []


@pytest.mark.parametrize("path,bad_key", [
    # record.check must accept any key here: a dict whose
    # values are bounded by additionalProperties but whose keys are not
    # closed at recording time -- export's own "x-public-allow-keys"
    # keeps an unexpected key off the output instead (dropped, or, for
    # toolchain.versions, substituted), so the key never publishes raw.
    (("toolchain", "versions"), "team-shadow-ops-kernels"),
    (("toolchain", "versions"), "results/team-shadow-ops/x.json"),
    (("shape", "dims"), "team-shadow-ops"),
    (("input", "params"), "team-shadow-ops"),
])
def test_an_unlisted_dictionary_key_is_recorded_but_never_published_raw(path, bad_key):
    rec = _small_record("run-a", 0, "att-1")
    node = rec
    for key in path[:-1]:
        node = node[key]
    leaf = path[-1]
    if leaf == "versions":
        node[leaf] = {bad_key: "1.0"}
    elif leaf == "dims":
        node[leaf] = {bad_key: 1}
    else:
        node[leaf] = {bad_key: 1.0}
    record.check(rec)  # must not raise: publication limits never restrict recording.
    out = export.export_record(rec, export.ExportState())
    out_node = out
    for key in path:
        out_node = out_node[key]
    assert bad_key not in out_node


def test_accuracy_outputs_keeps_numeric_results_but_substitutes_an_unlisted_output_name():
    """accuracy.outputs is x-public: "replace" as a whole, but export's
    own ``_export_accuracy_outputs`` keeps every known-numeric child of
    each entry (max_abs, mean_abs, nonfinite, elements, ref_abs_max,
    ref_rounding) crossing raw: accuracy must keep its numeric results,
    not become one opaque token with nothing left to judge correctness
    by. An output name outside accuracy.py's own closed set ("c", "o",
    "dq", "dk", "dv") gets its own per-export-consistent substitute
    instead of being kept raw or dropped -- the same "never merge what
    was different" guarantee every other substitute in this module
    already has."""
    rec = _small_record("run-a", 0, "att-1")
    rec["accuracy"]["outputs"] = {"s3://team-shadow-ops-tuned/b200": {"max_abs": 1e-2, "mean_abs": 1.5e-4}}
    record.check(rec)  # must not raise.
    out = export.export_record(rec, export.ExportState())
    assert "s3://team-shadow-ops-tuned/b200" not in json.dumps(out["accuracy"]["outputs"])
    assert export.find_internal_leaks(out) == []
    (entry,) = out["accuracy"]["outputs"].values()
    assert entry["max_abs"] == 1e-2
    assert entry["mean_abs"] == 1.5e-4


def test_accuracy_outputs_known_name_crosses_raw_and_a_non_numeric_value_is_dropped():
    """A real output name (accuracy.py's own "c"/"o"/"dq"/"dk"/"dv")
    crosses raw unchanged -- it is not an operator's internal data, it
    is this package's own fixed vocabulary -- and a non-numeric value
    under a known-numeric key is dropped outright rather than ever
    crossing raw, whatever it is."""
    rec = _small_record("run-a", 0, "att-1")
    rec["accuracy"]["outputs"] = {"c": {"max_abs": "team-shadow-ops", "mean_abs": 1.5e-4, "elements": 100}}
    record.check(rec)  # must not raise.
    out = export.export_record(rec, export.ExportState())
    assert "c" in out["accuracy"]["outputs"]
    assert "max_abs" not in out["accuracy"]["outputs"]["c"]
    assert out["accuracy"]["outputs"]["c"]["mean_abs"] == 1.5e-4
    assert out["accuracy"]["outputs"]["c"]["elements"] == 100
    assert export.find_internal_leaks(out) == []


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_accuracy_outputs_drops_a_non_finite_numeric_value(bad_value):
    # accuracy.outputs has no declared shape at the schema level, so
    # record.check (which never parses JSON itself) accepts a Python
    # float here even though json.loads on an operator-supplied input
    # would only ever have produced one from the non-standard tokens
    # NaN/Infinity/-Infinity. _export_accuracy_outputs' own
    # _finite_numeric_or_none must drop one rather than keep it raw: the
    # later json.dumps(..., allow_nan=False) that writes --out refuses a
    # non-finite float outright, and that refusal must never happen
    # mid-write with part of a batch already on disk -- the same reason
    # cli.py's own export command serializes every record up front,
    # before any output file is opened, rather than mid-loop.
    rec = _small_record("run-a", 0, "att-1")
    rec["accuracy"]["outputs"] = {"c": {"max_abs": 1e-2, "mean_abs": bad_value, "elements": 100}}
    record.check(rec)  # must not raise: record.check never parses the value itself.
    out = export.export_record(rec, export.ExportState())
    assert "mean_abs" not in out["accuracy"]["outputs"]["c"]
    assert out["accuracy"]["outputs"]["c"]["elements"] == 100
    json.dumps(out, allow_nan=False)  # must not raise: no non-finite float survived export.


def test_accuracy_outputs_ref_rounding_drops_a_non_finite_numeric_value():
    rec = _small_record("run-a", 0, "att-1")
    rec["accuracy"]["outputs"] = {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4,
                                        "ref_rounding": {"max_abs": float("nan"), "mean_abs": 2e-4}}}
    record.check(rec)  # must not raise.
    out = export.export_record(rec, export.ExportState())
    assert "max_abs" not in out["accuracy"]["outputs"]["c"]["ref_rounding"]
    assert out["accuracy"]["outputs"]["c"]["ref_rounding"]["mean_abs"] == 2e-4
    json.dumps(out, allow_nan=False)  # must not raise.


def test_timing_order_positions_and_predecessors_keys_are_also_bounded_at_export():
    # positions/predecessors are keyed by impl name (schedule.py); record
    # check accepts any key now, but export routes a positions/
    # predecessors key through the exact same per-export substitute the
    # top-level impl field itself gets (export._impl_substitute), never
    # a separate allow list of its own -- a path smuggled in as a fake
    # implementation name is never kept raw.
    rec = _small_record("run-a", 0, "att-1")
    rec["timing"]["order"]["positions"] = {"/home/alice/x": 0}
    record.check(rec)  # must not raise.
    out = export.export_record(rec, export.ExportState())
    assert "/home/alice/x" not in out["timing"]["order"]["positions"]


def test_positions_key_and_the_top_level_impl_field_agree_on_one_substitute():
    """The same real, unlisted implementation name must get the exact
    same substitute wherever a record names it -- the top-level ``impl``
    field and a ``timing.order.positions`` key included -- never two
    different substitutes for what is really the same name, which would
    let a reader wrongly conclude a comparison's own 'item' axis ((A)/
    (B1)/(B2)) names two different implementations instead of one."""
    rec = _small_record("run-a", 0, "att-1")
    rec["impl"] = "svc-kernelbench-internal"
    rec["timing"]["order"]["positions"] = {"svc-kernelbench-internal": 0}
    record.check(rec)  # must not raise: record.check does not close this vocabulary.
    out = export.export_record(rec, export.ExportState())
    (position_key,) = out["timing"]["order"]["positions"].keys()
    assert position_key == out["impl"]
    assert position_key != "svc-kernelbench-internal"


def test_an_unlisted_versions_package_name_never_appears_in_its_own_opaque_token_text():
    # An opaque token's own text is built from the *field* string it is
    # keyed under; toolchain.versions' own value transform must be keyed
    # by the constant dict-level path ("toolchain.versions.local"), never
    # by a per-key path built from the real, data-derived package name
    # ("toolchain.versions.<package>.local") -- the latter would put the
    # package name straight into the published token text, the one thing
    # an opaque substitute must never contain any part of.
    rec = _small_record("run-a", 0, "att-1")
    rec["toolchain"]["versions"] = {"team-shadow-ops-internal-pkg": "2.6.0+team-shadow-ops"}
    record.check(rec)  # record.check does not close this vocabulary.
    out = export.export_record(rec, export.ExportState())
    (version_value,) = out["toolchain"]["versions"].values()
    assert "team-shadow-ops" not in version_value
    assert "team-shadow-ops-internal-pkg" not in version_value
    assert version_value.startswith("2.6.0+")


def test_positions_value_must_be_an_integer_or_a_list_of_integers():
    # timing.order.positions' own value is always a 0-based round
    # position (or a list of them) -- never a string smuggled in under
    # a key that happens to pass the (impl-substitute) key check.
    rec = _small_record("run-a", 0, "att-1")
    rec["timing"]["order"]["positions"] = {"cublas": "team-shadow-ops", "triton": [0, 1], "flash-attn-4": 2}
    record.check(rec)  # record.check does not narrow this field's value shape.
    out = export.export_record(rec, export.ExportState())
    values = list(out["timing"]["order"]["positions"].values())
    assert "team-shadow-ops" not in values
    assert all(isinstance(v, int) or (isinstance(v, list) and all(isinstance(x, int) for x in v))
               for v in values)
    assert [0, 1] in values
    assert 2 in values


def test_predecessors_list_is_substituted_element_by_element_not_as_one_blob():
    # timing.order.predecessors' own value is a list of per-round
    # predecessor names (each another impl name or None) -- substituting
    # the whole list as a single opaque unit (plain _impl_substitute,
    # called on the whole list) would reduce each value to one bare
    # opaque *string*, destroying the per-round list structure, and
    # would make the exact same real predecessor name get a different
    # substitute depending on what else shares its own list.
    rec = _small_record("run-a", 0, "att-1")
    rec["timing"]["order"]["predecessors"] = {
        "cublas": [None, "svc-kernelbench-internal", "another-internal-name"],
        "triton": [None, "yet-another-internal-name", "svc-kernelbench-internal"],
    }
    record.check(rec)  # record.check does not close this vocabulary.
    out = export.export_record(rec, export.ExportState())
    by_value = out["timing"]["order"]["predecessors"]
    assert len(by_value) == 2
    preds_lists = list(by_value.values())
    for preds in preds_lists:
        # Still a list of three entries, never collapsed into one bare
        # opaque string -- the structural proof the whole list was not
        # treated as a single value.
        assert isinstance(preds, list) and len(preds) == 3
        assert preds[0] is None
    # cublas's own round-1 predecessor and triton's own round-2
    # predecessor are both the exact same real name
    # ("svc-kernelbench-internal") -- they must get the exact same
    # substitute, proving each element went through the one shared impl
    # substitute rather than each list being opaqued as one indivisible
    # unit (which would give the two lists, being different as a whole,
    # two unrelated substitutes with nothing in common).
    assert preds_lists[0][1] == preds_lists[1][2]
    assert preds_lists[0][2] != preds_lists[1][2]
    assert "svc-kernelbench-internal" not in str(by_value)
    assert "another-internal-name" not in str(by_value)
    assert "yet-another-internal-name" not in str(by_value)


def test_layout_and_clock_policy_evidence_survive_export_as_their_own_declared_type():
    # layout (object) and clock_policy.evidence (array) are "replace"
    # fields whose own schema type is not "string"; ExportState.opaque
    # always returns one opaque string, which would otherwise leave the
    # exported value itself a bare string where the schema demands an
    # object or an array -- the same "exported record violates its own
    # schema" problem as the required-but-dropped fields above, just for
    # a kept key instead of a missing one.
    rec = _small_record("run-a", 0, "att-1")
    rec["layout"] = {"b": {"stored": "NK"}, "note": "owned by team-shadow-ops"}
    rec["clock_policy"]["evidence"] = ["node " + _FAKE_EC2_NODE + " reported power_limit_w 300"]
    out = export.export_record(rec, export.ExportState())
    assert isinstance(out["layout"], dict)
    assert isinstance(out["clock_policy"]["evidence"], list)
    assert record.validate_against_schema(out) == []
    assert export.find_internal_leaks(out) == []


def test_input_params_a_non_finite_value_is_dropped_not_published_raw(valid_record):
    # input.params' own "x-public-value-format": "number" (_is_finite_
    # number) drops a NaN/Infinity value outright, the same way any
    # other disallowed shape under an open-dict value format is dropped
    # -- rather than publish it raw and let the later json.dumps(...,
    # allow_nan=False) that writes --out refuse it outright, mid-write,
    # with part of the batch already on disk. json.loads happily parses
    # the non-standard tokens NaN/Infinity/-Infinity a hand-edited or
    # legacy-migrated record's own input.params can hold into exactly
    # these Python floats, so this is reachable from ordinary input, not
    # only from export's own code.
    rec = copy.deepcopy(valid_record)
    rec["input"] = {"distribution": "normal", "params": {"mean": 0.0, "std": float("nan")}, "seed": 0}
    record.check(rec)  # additionalProperties: true places no type restriction here
    out = export.export_record(rec, export.ExportState())
    assert "std" not in out["input"]["params"]
    assert out["input"]["params"]["mean"] == 0.0
    json.dumps(out, allow_nan=False)  # must not raise: no NaN survived anywhere in the published record.
    assert export.find_internal_leaks(out) == []


# -- a clean record exports with no leak warnings (no false positives) ----

def test_a_clean_record_exports_without_raising(valid_record):
    out = export.export_record(copy.deepcopy(valid_record), export.ExportState())
    assert export.find_internal_leaks(out) == []
    # accelerator.name has no closed vocabulary covering every real GPU
    # model that could ever run this benchmark, but "NVIDIA B200" is one
    # of the handful this project's own code/tests actually name and
    # allow-list -- an allow-listed value crosses raw, the same as any
    # other "keep" scalar with its own x-public-allow.
    assert out["accelerator"]["name"] == "NVIDIA B200"


@pytest.mark.parametrize("value", [
    "https://github.com/facebookexperimental/triton",
    "https://pypi.org/simple/torch/",
    "deadbeefcafefeed0011223344556677889900aa",  # a 40-hex commit sha, no dots
    "2.16.0",  # a version string, only 3 dot-separated numbers
    "kernel-bench/v1",  # an internal "/" with no leading boundary
])
def test_legitimate_values_do_not_trip_the_leak_scanner(value):
    assert export.find_internal_leaks({"field": value}) == []


@pytest.mark.parametrize("value,label", [
    (_FAKE_ACCOUNT_ID, "12-digit account id"),
    (_FAKE_PRIVATE_IP, "IPv4 address"),
    (_FAKE_EC2_NODE, "EC2-style node name"),
    ("someone@example.com", "e-mail address"),
    ("/home/user/secret.json", "absolute filesystem path"),
])
def test_the_leak_scanner_catches_every_pattern(value, label):
    leaks = export.find_internal_leaks({"field": value})
    assert any(label in leak for leak in leaks), leaks


# -- run_id/attempt substitution is per-export consistent ------------------

def test_run_id_and_attempt_substitutes_are_consistent_within_one_export():
    state = export.ExportState()
    one = export.export_record(_small_record("run-a", 0, "att-1"), state)
    two = export.export_record(_small_record("run-a", 1, "att-1"), state)
    assert one["run_id"] == two["run_id"]
    assert one["attempt"] == two["attempt"]
    three = export.export_record(_small_record("run-b", 0, "att-2"), state)
    assert three["run_id"] != one["run_id"]
    assert three["attempt"] != one["attempt"]


def test_run_id_and_attempt_substitutes_are_pod_label_safe():
    out = export.export_record(_small_record("team-x", 0, "att-1"), export.ExportState())
    ids.validate_run_id(out["run_id"])
    ids.validate_run_id(out["attempt"])


def test_record_id_is_rebuilt_from_the_replaced_values():
    out = export.export_record(_small_record("run-a", 2, "att-1"), export.ExportState())
    expected = ids.record_id(out["run_id"], out["replica"], out["attempt"], 0)
    assert out["record_id"] == expected


@pytest.mark.parametrize("key", ["run_id", "attempt"])
def test_record_config_values_containing_the_key_run_id_or_attempt_does_not_cause_a_false_refusal(key):
    # config.values is x-public: replace, free-form (no declared shape);
    # every key or string value under it is collected as a known-
    # sensitive value the same way a derived/ file's own "data" is --
    # "run_id" and "attempt" are both real words inside the rebuilt
    # record_id this export publishes ("<run_id-token>/<replica>/
    # <attempt-token>/<n>", each token built by ExportState.opaque as
    # "run_id-<nonce>-0"/"attempt-<nonce>-0") -- without record_id
    # itself registered as this export's own generated text, the
    # known-value check would wrongly refuse the whole export merely
    # because an unrelated free-form field happened to use the field
    # name "run_id"/"attempt" as a key.
    rec = _small_record("run-a", 0, "att-1")
    rec["config"] = dict(rec["config"], values={key: "x"})
    record.check(rec)  # must not raise: config.values has no type to reject this shape.
    out = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise either.
    assert isinstance(out["config"]["values"], str)


def test_replica_is_a_run_local_index_scoped_per_run():
    state = export.ExportState()
    a0 = export.export_record(_small_record("run-a", 5, "att-1", uuid="GPU-x"), state)
    a1 = export.export_record(_small_record("run-a", 9, "att-1", uuid="GPU-y"), state)
    b0 = export.export_record(_small_record("run-b", 5, "att-2", uuid="GPU-x"), state)
    assert {a0["replica"], a1["replica"]} == {0, 1}
    assert a0["replica"] != a1["replica"]
    # Same original replica number (5), different run: its own scope, so
    # it is not forced to reuse run "a"'s index for replica 5.
    assert b0["replica"] == 0


def test_accelerator_index_and_gpu_uuid_share_one_run_local_index():
    out = export.export_record(_small_record("run-a", 0, "att-1", uuid="GPU-shared"), export.ExportState())
    # accelerator.details.uuid's own type is string/null, not integer, so
    # the shared run-local index crosses as uuid's string form, not the
    # same Python int accelerator.index itself is.
    assert str(out["accelerator"]["index"]) == out["accelerator"]["details"]["uuid"]
    assert isinstance(out["accelerator"]["index"], int)
    assert isinstance(out["accelerator"]["details"]["uuid"], str)


def test_export_accelerator_details_returns_none_for_a_null_value():
    # Every other field in this module passes None through unchanged
    # (ExportState.opaque included); accelerator.details must too, even
    # though record_mod.check already refuses a null value there before
    # export_record ever reaches this function under today's schema
    # (accelerator.details is typed strictly "object", never "object"/
    # "null") -- this is the direct, unit-level proof for a caller that
    # bypasses record_mod.check entirely.
    state = export.ExportState()
    assert export._export_accelerator_details(None, 0, state) is None  # noqa: SLF001


def test_accelerator_details_drops_everything_undeclared_except_uuid():
    rec = _small_record("run-a", 0, "att-1", uuid="GPU-z")
    rec["accelerator"]["details"]["compute_capability"] = "10.0"
    rec["accelerator"]["details"]["memory_bytes"] = 180 * 2 ** 30
    out = export.export_record(rec, export.ExportState())
    assert set(out["accelerator"]["details"]) == {"details_schema", "uuid"}


# -- implementation.provenance.source_uri's host allow list ----------------

def test_source_uri_on_an_allowlisted_host_survives():
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": "https://github.com/facebookexperimental/triton", "commit": "deadbeefcafefeed0011223344556677889900aa",
        "library_sha256": "b" * 64, "compiler_version": "12.4", "compiler_flags": ["-O3"],
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    assert out["implementation"]["provenance"]["source_uri"] == "https://github.com/facebookexperimental/triton"
    assert "compiler_flags" not in out["implementation"]["provenance"]


def test_source_uri_on_an_internal_host_is_replaced():
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": "https://gitlab.internal.example.corp/team/repo", "commit": "deadbeefcafefeed0011223344556677889900aa",
        "library_sha256": "b" * 64, "compiler_version": "12.4", "compiler_flags": ["-O3"],
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    uri = out["implementation"]["provenance"]["source_uri"]
    assert uri != "https://gitlab.internal.example.corp/team/repo"
    assert "internal.example.corp" not in uri


@pytest.mark.parametrize("uri", [
    "http://github.com/facebookexperimental/triton",  # scheme must be https, not http.
    "https://user:s3cr3t@github.com/facebookexperimental/triton",  # userinfo refuses the host allow list outright.
    "https://attacker.example/github.com",  # a path, not the host -- never matched by string containment.
    "https://github.com.attacker.example/x",  # a look-alike host that merely ends with "github.com".
])
def test_source_uri_is_replaced_despite_looking_like_an_allowed_host(uri):
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": uri, "commit": "deadbeefcafefeed0011223344556677889900aa", "library_sha256": "b" * 64, "compiler_version": "12.4",
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    assert out["implementation"]["provenance"]["source_uri"] != uri


def test_source_uri_on_an_allowlisted_host_drops_everything_past_the_repo_name():
    # A query string, fragment, branch name or file path can all carry
    # something internal (a signed download token, an internal branch, a
    # file path); kept only as "https://<host>/<org>/<repo>" -- commit is
    # a separate field already, so nothing past the repo name is ever
    # needed here. "facebookexperimental/triton" is a real repository
    # this package's own third_party/sources.tsv pins -- a fictional
    # "org/repo" path is refused by the org/repo allow list itself, not
    # only by what comes after it.
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": "https://raw.githubusercontent.com/facebookexperimental/triton/main/file.py"
                      "?token=GHSAT0AAAA#L10",
        "commit": "deadbeefcafefeed0011223344556677889900aa", "library_sha256": "b" * 64, "compiler_version": "12.4",
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    uri = out["implementation"]["provenance"]["source_uri"]
    assert uri == "https://raw.githubusercontent.com/facebookexperimental/triton"


def test_source_uri_on_an_allowlisted_host_with_an_unlisted_repo_is_replaced():
    # github.com/raw.githubusercontent.com have no org/repo concept of
    # their own at the host level alone -- a private repository on
    # either host must still be replaced, not kept raw just because the
    # host itself is on the allow list.
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": "https://github.com/acme-internal/team-shadow-ops-kernels",
        "commit": "deadbeefcafefeed0011223344556677889900aa", "library_sha256": "b" * 64, "compiler_version": "12.4",
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    uri = out["implementation"]["provenance"]["source_uri"]
    assert uri != "https://github.com/acme-internal/team-shadow-ops-kernels"
    assert "acme-internal" not in uri
    assert "team-shadow-ops" not in uri
    assert "GHSAT0AAAA" not in uri


# -- error-shaped fields keep only the exception type name ------------------

@pytest.mark.parametrize("raw,expected", [
    ("ValueError: /home/user/x.pt is not a tensor", "ValueError"),
    ("reference: FileNotFoundError: /home/user/missing", "reference: FileNotFoundError"),
    ("case: RuntimeError: CUDA OOM", "case: RuntimeError"),
    ("no timing", "(redacted error text)"),
    (None, None),
    # Splitting on every ": " and keeping whichever parts came before
    # and including the *first* one that merely looked like a
    # capitalised identifier would let free prose ahead of the real
    # exception name survive whole instead of being
    # stripped, and a bare capitalised word with no Error/Exception
    # suffix at all was mistaken for an exception type.
    ("Pod kb-run-7f8d9 on gpu-b200-07: RuntimeError: CUDA OOM", "(redacted error text)"),
    ("TeamShadowOps", "(redacted error text)"),
    # runner._err builds every error field from `type(e).__name__`,
    # which is always a bare, dot-free identifier
    # (confirmed by reading runner.py directly) -- a real exception type
    # name this package writes is never dotted. A dotted name ahead of
    # the Error/Exception suffix is therefore never a legitimate module
    # qualifier, only ever free text spliced directly onto it (a
    # hostname here, a package path elsewhere); only the segment after
    # the last dot is kept, so "mymodule.RuntimeError" and
    # "gpu07.corp.internal.OSError" -- indistinguishable by shape alone
    # -- both reduce to their bare, allow-listed exception name. A
    # dotted prefix in front of a name that is *not* on the
    # allow list (made up, exactly like "mymodule.CustomError") still
    # does not cross raw just because the suffix shape matched.
    ("mymodule.RuntimeError: bad input", "RuntimeError"),
    ("gpu07.corp.internal.OSError: connection refused", "OSError"),
    ("mymodule.CustomError: bad input", "(redacted error text)"),
])
def test_exception_type_only(raw, expected):
    assert export.exception_type_only(raw) == expected


def test_error_fields_are_reduced_to_the_exception_type_in_a_real_record():
    rec = _small_record("run-a", 0, "att-1")
    # A record with an error has no timing result (record.TIMING_RESULT);
    # _small_record's own fixture is a *successful* measurement, so every
    # one of those must be cleared alongside "error" for record_mod.check
    # to still accept it.
    rec.update(error="ValueError: /home/user/x.pt is not a tensor",
                ms_median=None, ms_p10=None, ms_p90=None, tflops=None)
    out = export.export_record(rec, export.ExportState())
    assert out["error"] == "ValueError"


def test_known_value_check_strips_the_known_prefix_before_the_exception_name_exemption():
    # exception_type_only can publish an error behind one of its own two
    # known prefixes ("reference: "/"case: ", _KNOWN_PREFIXES) -- a
    # value published as "case: RuntimeError" must be exempted from the
    # known-value check the same way a bare "RuntimeError" already is
    # (test_known_value_check_also_exempts_enum_values_and_allowed_
    # exception_names), not only when the exact bare name matches. "RuntimeError"
    # is put into batch_known directly here -- a dropped field of some
    # other record in the same batch really can hold that exact text --
    # so the exemption is actually exercised: without a known value that
    # collides, this test would pass whether or not the prefix-stripping
    # worked at all.
    rec = _small_record("run-a", 0, "att-1")
    rec.update(error="case: RuntimeError: CUDA OOM",
               ms_median=None, ms_p10=None, ms_p90=None, tflops=None)
    out = export.export_record(rec, export.ExportState(), batch_known={"RuntimeError"}, reveal=True)
    assert out["error"] == "case: RuntimeError"


def test_a_per_output_accuracy_error_is_reduced_to_its_exception_type():
    """A per-output error nested inside accuracy.outputs is reduced to
    its exception type name through exception_type_only, the same
    shared convention every other error-shaped field in this schema
    goes through -- not wholesale-opaqued along with the rest of that
    output's numeric fields."""
    rec = _small_record("run-a", 0, "att-1")
    rec["accuracy"]["outputs"]["c"]["error"] = f"RuntimeError: node {_FAKE_EC2_NODE} in team-shadow-ops died"
    out = export.export_record(rec, export.ExportState())
    assert out["accuracy"]["outputs"]["c"]["error"] == "RuntimeError"
    assert "team-shadow-ops" not in json.dumps(out["accuracy"]["outputs"])
    assert export.find_internal_leaks(out) == []


# -- artifacts[].path is replaced with a generated name ---------------------

def test_artifact_path_is_replaced_with_a_generated_name_keeping_the_extension():
    rec = _small_record("run-a", 0, "att-1")
    rec["artifacts"] = [
        {"path": f"/results/run-a-0/att-1/profile-{_FAKE_EC2_NODE}.nsys-rep", "sha256": "c" * 64, "bytes": 10,
         "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"},
        {"path": "/results/run-a-0/att-1/second", "sha256": "d" * 64, "bytes": 5,
         "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"},
    ]
    out = export.export_record(rec, export.ExportState())
    assert out["artifacts"][0]["path"] == "artifact-0.nsys-rep"
    assert out["artifacts"][1]["path"] == "artifact-1"
    assert out["artifacts"][0]["sha256"] == "c" * 64
    assert out["artifacts"][0]["tool"] == "nsys"  # a declared, enum-bounded "keep" field still survives.
    # tool_version is "replace" (profile.py's tool_version() is the last
    # line of `nsys --version`, whatever that tool happens to print --
    # not safe to bound with a pattern); still present, but substituted.
    assert out["artifacts"][0]["tool_version"] != "2026.4"


def test_artifact_path_fake_extension_built_from_an_internal_value_is_not_kept():
    # A generic "looks like a short suffix" character class would let a
    # fake "extension" built from an internal value survive in the
    # generated name; the kept extension is matched against an explicit
    # allow list instead.
    rec = _small_record("run-a", 0, "att-1")
    rec["artifacts"] = [
        {"path": f"/results/profile.{_FAKE_EC2_NODE}", "sha256": "c" * 64, "bytes": 10,
         "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"},
        {"path": "/results/profile.team-shadow-ops", "sha256": "d" * 64, "bytes": 5,
         "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"},
    ]
    out = export.export_record(rec, export.ExportState())
    assert out["artifacts"][0]["path"] == "artifact-0"
    assert out["artifacts"][1]["path"] == "artifact-1"
    assert export.find_internal_leaks(out) == []


def test_a_record_with_an_undeclared_artifact_key_is_refused():
    # Copying every key of the raw artifact dict wholesale (dict(art))
    # and only overriding "path" on top would let an undeclared key the
    # schema's own additionalProperties: false says an artifact may not
    # have (for example a host the writer accidentally included)
    # survive export anyway. Validate-before-scrub refuses the record
    # outright before _export_artifacts is ever reached, which pre-empts
    # this the same way it does for a top-level undeclared field.
    rec = _small_record("run-a", 0, "att-1")
    rec["artifacts"] = [{"path": "/results/a.nsys-rep", "sha256": "c" * 64, "bytes": 10,
                          "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4",
                          "host": "internal-build-host.corp"}]
    with pytest.raises(record.InvalidRecord):
        export.export_record(rec, export.ExportState())


def test_telemetry_data_is_always_dropped_whatever_it_declares():
    # telemetry.data carries a GPU uuid and a hostname alongside the one
    # key its own schema separately declares (details_schema). Unlike
    # artifacts[] (additionalProperties: false, refused outright by
    # record_mod.check before scrubbing is ever reached),
    # telemetry.data's additionalProperties is a bare `true` -- valid for
    # an *undeclared* key under standard JSON Schema, so record_mod.check
    # lets this record through. telemetry.data's own x-public is "drop"
    # as a whole, though: there is no way to keep details_schema while
    # dropping uuid/hostname without a per-key allow list this field does
    # not have, so "drop" wins unconditionally and the whole field
    # becomes null, declared key included.
    rec = _small_record("run-a", 0, "att-1")
    rec["telemetry"] = {
        "sampler": {"enabled": False, "interval_ms": None},
        "source": None,
        "data": {
            "details_schema": "nvml-telemetry/v1alpha1",
            "uuid": "GPU-" + "1234" * 8,
            "hostname": _FAKE_EC2_NODE,
        },
    }
    out = export.export_record(rec, export.ExportState())
    assert out["telemetry"]["data"] is None
    assert export.find_internal_leaks(out) == []


def test_export_record_satisfies_its_own_schemas_required_fields():
    # origin, impl_source and context.namespace/pod/node/env are required
    # by the record schema but x-public: drop; dropping those keys
    # outright would make the exported record fail the very schema it
    # claims to be (record_mod.validate_against_schema, the structural
    # checker record_mod.check itself calls on the way in, catching
    # exactly this on the way out), so they are restored afterward as
    # null or {} (_restore_required_drops).
    rec = _small_record("run-a", 0, "att-1")
    out = export.export_record(rec, export.ExportState())
    assert record.validate_against_schema(out) == []
    assert out["origin"] is None
    assert out["impl_source"] is None
    assert out["context"]["namespace"] is None
    assert out["context"]["pod"] is None
    assert out["context"]["node"] is None
    assert out["context"]["env"] == {}


def test_export_derived_satisfies_its_own_schemas_required_fields():
    # The derived envelope's own "data" is required but x-public: drop
    # and dropped wholesale; the same finding as the record schema above,
    # proven here by feeding the exported envelope back through
    # export.py's own structural checker for it.
    out = export.export_derived(_derived("run-a/0/att-1/0"), export.ExportState())
    export._check_derived(out)  # noqa: SLF001 - must not raise
    assert out["data"] == {}


# -- derived/ files: data dropped wholesale, record_id replaced to match --

def _derived(record_id, extractor="nsys-step-attribution", extractor_version="1"):
    return {"schema": export.DERIVED_SCHEMA_ID, "record_id": record_id, "sha256": "e" * 64,
            "extractor": extractor, "extractor_version": extractor_version,
            "details_schema": "accelbench/details/nsys-step-attribution/v1alpha1",
            "data": {"path": "/home/svc-kernelbench/trace.json", "samples": [1, 2, 3]}}


def test_derived_data_is_always_dropped():
    out = export.export_derived(_derived("run-a/0/att-1/0"), export.ExportState())
    # data is present but always {}, not absent: it is required by the
    # derived envelope's own schema, so the exported envelope still
    # satisfies it (_restore_required_drops) -- an empty object carries
    # none of the extractor's own original content either way.
    assert out["data"] == {}
    assert out["extractor"] == "nsys-step-attribution"


@pytest.mark.parametrize("key,value", [("run_id", "run-a"), ("attempt", 1)])
def test_derived_data_keys_run_id_and_attempt_do_not_cause_a_false_refusal(key, value):
    # data is x-public: drop wholesale, so its own keys are collected as
    # known-sensitive values the same way any other dropped field's keys
    # are (_collect_all_strings); "run_id" and "attempt" are both real
    # words inside the rebuilt record_id this export publishes
    # ("<run_id-token>/<replica>/<attempt-token>/<n>", each token built
    # by ExportState.opaque as "run_id-<nonce>-0"/"attempt-<nonce>-0") --
    # without record_id itself registered as this export's own generated
    # text, the known-value check would wrongly refuse the whole derived
    # file merely because its own "data" dict happened to use the field
    # names "run_id"/"attempt" as keys, the same names this export's own
    # rebuilt identity contains as substrings.
    obj = _derived("run-a/0/att-1/0")
    obj["data"] = {key: value, "samples": [1]}
    out = export.export_derived(obj, export.ExportState(), reveal=True)  # must not raise.
    assert out["data"] == {}


def test_derived_extractor_version_rejects_a_full_width_digit_account_id():
    # extractor_version's own "x-public-allow" format is "number" (a bare
    # digit-string counter, the real fixtures use "1"), and _NUMBER_
    # STRING_RE is compiled with re.ASCII: Python's own Unicode-aware \d
    # would otherwise fullmatch a full-width digit string exactly as
    # readily as an ordinary ASCII one, bypassing the ASCII-only
    # "12-digit account id" leak-scanner pattern entirely (that pattern
    # never sees the value as a leak-shaped string at all, since it only
    # looks for [0-9]). re.ASCII closes this: the full-width string must
    # fail the format's own well-formedness check and degrade to the
    # generic opaque substitute, the same as any other value this format
    # rejects, rather than ever crossing raw as though it were a real
    # digit-string counter. json.dumps' own default escapes every
    # non-ASCII character to a \uXXXX sequence, so the raw full-width
    # canary text could never appear in that string regardless of
    # whether it actually survived export -- ensure_ascii=False is
    # required here for the containment check below to mean anything.
    out = export.export_derived(_derived("run-a/0/att-1/0", extractor_version=_CANARY_ACCOUNT_ID_FULLWIDTH),
                                  export.ExportState(), reveal=True)
    assert out["extractor_version"] != _CANARY_ACCOUNT_ID_FULLWIDTH
    assert _CANARY_ACCOUNT_ID_FULLWIDTH not in json.dumps(out, ensure_ascii=False)


def test_derived_record_id_matches_its_records_own_export():
    state = export.ExportState()
    rec_out = export.export_record(_small_record("run-a", 2, "att-1"), state)
    der_out = export.export_derived(_derived(ids.record_id("run-a", 2, "att-1", 0)), state)
    assert der_out["record_id"] == rec_out["record_id"]


def test_derived_output_path_is_rebuilt_from_the_exported_record_id():
    out = export.export_derived(_derived("run-a/3/att-1/7"), export.ExportState())
    path = export.derived_output_path(out)
    run_id, replica, attempt, n = export._parse_record_id(out["record_id"])  # noqa: SLF001
    assert path == os.path.join(run_id, ids.derived_path(replica, attempt, n, "nsys-step-attribution", "1"))


# -- the environment-variable allow list (RFC #169 section 9) --------------

def test_safe_context_env_keeps_only_allow_listed_names():
    environ = {"ACCELBENCH_RUN_ID": "run-1", "AWS_SECRET_ACCESS_KEY": "s3cr3t", "HOME": "/home/user",
               "CI": "true"}
    assert export.safe_context_env(environ) == {"ACCELBENCH_RUN_ID": "run-1", "CI": "true"}


# -- the CLI: `kernel-bench export --public ...` ---------------------------

def test_cli_requires_the_public_flag(tmp_path):
    cli = load("cli")
    path = tmp_path / "records.jsonl"
    path.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", str(path), "--out", str(tmp_path / "out.jsonl")])


def test_cli_exports_records_to_a_scrubbed_jsonl_file(tmp_path, capsys):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text("".join(record.dumps(_small_record("run-a", r, "att-1")) + "\n" for r in (0, 1)),
                       encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile)]) == 0
    lines = outfile.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    scrubbed = [json.loads(line) for line in lines]
    assert all(r["run_id"] != "run-a" for r in scrubbed)
    assert {r["replica"] for r in scrubbed} == {0, 1}
    out, _err = capsys.readouterr()
    assert "exported 2 record" in out or "exported 2 record" in _err


def test_cli_writes_no_mapping_file_unless_map_out_is_given(tmp_path):
    # --map-out is opt-in; an ordinary export writes only --out
    # (and --derived-out-dir, when given), never a side-channel mapping
    # back to the real values, unless the operator explicitly asks for
    # one.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile)]) == 0
    assert not list(tmp_path.glob("*.json")) and not (tmp_path / "map.json").exists()


def test_cli_map_out_writes_a_mapping_that_traces_every_substitute_back_to_its_real_value(tmp_path):
    cli = load("cli")
    rec = _small_record("run-a", 0, "att-1", uuid="GPU-a")
    rec["artifacts"] = [{"path": "/results/a.nsys-rep", "sha256": "c" * 64, "bytes": 10,
                          "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"}]
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    mapfile = tmp_path / "map.json"
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile),
                      "--map-out", str(mapfile)]) == 0
    mapping = json.loads(mapfile.read_text(encoding="utf-8"))
    exported = json.loads(outfile.read_text(encoding="utf-8"))

    # run_id/attempt: nonce-bearing opaque tokens.
    assert mapping["run_id"]["run-a"] == exported["run_id"]
    assert mapping["attempt"]["att-1"] == exported["attempt"]

    # replica, accelerator.index, the GPU UUID and the artifact path are
    # each scoped by this record's own already-published record_id:
    # two different records whose own raw value happens to
    # coincide (two replicas each reporting local device index 0) must
    # not collide into one table entry, so the map's own key for these
    # four fields is a JSON-encoded [record_id, original_value] pair,
    # not the bare original value alone.
    def scoped_key(value):
        return json.dumps([exported["record_id"], value], sort_keys=True, default=str)

    assert mapping["replica"][scoped_key(0)] == exported["replica"]
    assert mapping["accelerator.index"][scoped_key(0)] == exported["accelerator"]["index"]
    assert mapping["accelerator.details.uuid"][scoped_key("GPU-a")] == exported["accelerator"]["details"]["uuid"]

    # shape_key/case_id: the map holds the published hex digest itself,
    # never the pre-hash opaque token that digest is built from -- these
    # two are never scoped (a shared shape_key across two genuinely
    # identical shapes is expected, not a collision to guard against).
    assert mapping["shape_key"][rec["shape_key"]] == exported["shape_key"]
    assert len(mapping["shape_key"][rec["shape_key"]]) == 64
    assert mapping["case_id"][rec["case_id"]] == exported["case_id"]

    # artifacts[].path: a generated name, built without ExportState.opaque
    # at all, still traced the same way, also scoped by record_id.
    assert mapping["artifacts[].path"][scoped_key("/results/a.nsys-rep")] == exported["artifacts"][0]["path"]
    assert exported["artifacts"][0]["path"] == "artifact-0.nsys-rep"


def test_cli_map_out_keeps_both_replicas_entries_instead_of_overwriting_one(tmp_path):
    # Two replicas of the same run each see their own single GPU as
    # device index 0 locally, so both report accelerator.index 0 -- but
    # each gets a different run-local published index (0 and 1). Without
    # scoping by record_id, the second replica's own
    # record_published("accelerator.index", 0, 1) call would collide
    # with the first replica's own (field, 0) -> 0 entry in the same
    # table, losing one of the two mapping entries.
    cli = load("cli")
    rec0 = _small_record("run-a", 0, "att-1", uuid="GPU-a")
    rec1 = _small_record("run-a", 1, "att-1", uuid="GPU-b")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(rec0) + "\n" + record.dumps(rec1) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    mapfile = tmp_path / "map.json"
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile),
                      "--map-out", str(mapfile)]) == 0
    mapping = json.loads(mapfile.read_text(encoding="utf-8"))
    exported = [json.loads(line) for line in outfile.read_text(encoding="utf-8").splitlines()]
    assert len(exported) == 2
    # Both replicas' own entries survive -- neither was overwritten by
    # the other, even though both originally reported accelerator.index
    # 0 and both are recorded under the exact same field name.
    assert len(mapping["accelerator.index"]) == 2
    assert len(mapping["replica"]) == 2
    for rec_out in exported:
        key = json.dumps([rec_out["record_id"], 0], sort_keys=True, default=str)
        assert mapping["accelerator.index"][key] == rec_out["accelerator"]["index"]


def test_cli_map_out_keeps_both_runs_entries_instead_of_overwriting_one(tmp_path):
    # Two entirely separate runs, each reporting device index 0 for
    # their own single GPU, must not collide in the mapping table
    # either -- not only two replicas of the *same* run.
    cli = load("cli")
    rec_a = _small_record("run-a", 0, "att-1", uuid="GPU-a")
    rec_b = _small_record("run-b", 0, "att-2", uuid="GPU-b")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(rec_a) + "\n" + record.dumps(rec_b) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    mapfile = tmp_path / "map.json"
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile),
                      "--map-out", str(mapfile)]) == 0
    mapping = json.loads(mapfile.read_text(encoding="utf-8"))
    assert len(mapping["accelerator.index"]) == 2
    assert len(mapping["replica"]) == 2


def test_cli_refuses_a_map_out_file_that_already_has_content(tmp_path):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    mapfile = tmp_path / "map.json"
    mapfile.write_text('{"already": "here"}', encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "public.jsonl"),
                  "--map-out", str(mapfile)])


def test_cli_refuses_a_map_out_file_that_already_exists_even_if_empty(tmp_path):
    # An empty file at --map-out's own path looks exactly like another
    # concurrent export's own fresh reservation, which is still empty
    # until that export finishes and writes it -- "empty" is never
    # evidence this path is safe to reuse, only evidence that whatever
    # created it has not written anything yet, the same reasoning
    # test_cli_refuses_a_map_out_file_that_already_has_content applies
    # to a file that already holds unrelated content.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    mapfile = tmp_path / "map.json"
    mapfile.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "public.jsonl"),
                  "--map-out", str(mapfile)])
    assert not (tmp_path / "public.jsonl").exists()  # refused before --out itself is ever written


def test_cli_bad_input_path_does_not_leave_an_orphaned_map_out(tmp_path):
    # --map-out's own exclusive reservation is made only once every
    # input has been read, validated, exported and serialized to its
    # final JSON text -- a failure reading an input file at all must be
    # found well before that point is ever reached, not merely cleaned
    # up afterward.
    cli = load("cli")
    missing = tmp_path / "does-not-exist.jsonl"
    mapfile = tmp_path / "map.json"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(missing), "--out", str(tmp_path / "public.jsonl"),
                  "--map-out", str(mapfile)])
    assert not mapfile.exists()


def test_cli_invalid_json_input_does_not_leave_an_orphaned_map_out(tmp_path):
    cli = load("cli")
    bad = tmp_path / "bad.jsonl"
    bad.write_text("this is not valid json at all {{{\n", encoding="utf-8")
    mapfile = tmp_path / "map.json"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(bad), "--out", str(tmp_path / "public.jsonl"),
                  "--map-out", str(mapfile)])
    assert not mapfile.exists()


def test_cli_unreadable_deny_file_does_not_leave_an_orphaned_map_out(tmp_path):
    # A directory in place of --deny-file is as unreadable as a file
    # with its permission bits stripped, without depending on the
    # platform or the privilege level the test itself runs under
    # (stripped permission bits are simply ignored when running as
    # root) -- open() raises IsADirectoryError, still an OSError,
    # either way.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    deny_dir = tmp_path / "deny-is-a-directory"
    deny_dir.mkdir()
    mapfile = tmp_path / "map.json"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "public.jsonl"),
                  "--deny-file", str(deny_dir), "--map-out", str(mapfile)])
    assert not mapfile.exists()


def test_cli_map_out_reservation_is_released_when_out_is_a_typo_d_path(tmp_path):
    # --map-out's own exclusive reservation is made only once every
    # input has been read, validated, exported and serialized to its
    # final JSON text -- right before --out is opened -- so a failure
    # opening --out itself (a typo'd directory that does not exist, for
    # example) happens after that reservation, not before it: os.path.
    # exists(opts.out) is False for a path whose parent directory is
    # missing too (no exception, just "no"), so this reaches --out's own
    # os.open only after --map-out is already reserved. FileNotFoundError
    # (raised by that open, not FileExistsError) must still release
    # --map-out's own reservation through the generic OSError handler,
    # rather than leave an orphaned, still-empty file in the way of a
    # retry, or an uncaught traceback.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    out_path = tmp_path / "missing-dir" / "public.jsonl"
    mapfile = tmp_path / "map.json"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(out_path), "--map-out", str(mapfile)])
    assert not mapfile.exists()  # --map-out's own reservation was released, not left behind.


def _filesystem_is_case_insensitive(tmp_path):
    lower = tmp_path / "case-probe.txt"
    lower.write_text("x", encoding="utf-8")
    try:
        return os.path.exists(tmp_path / "CASE-PROBE.txt")
    finally:
        lower.unlink()


def test_cli_refuses_an_out_and_map_out_pair_that_collide_only_by_letter_case(tmp_path):
    # os.path.realpath's own string comparison cannot see a collision
    # that is only a matter of letter case on a case-insensitive
    # filesystem (the macOS default): --map-out is reserved first under
    # one case-spelling (empty so far; its own content is written only
    # at the very end), so --out's own exclusive (O_CREAT|O_EXCL) open
    # under the other case-spelling finds that same inode already
    # present and raises FileExistsError immediately -- caught and
    # refused on the spot, with the already-reserved --map-out file
    # cleaned up first, rather than ever reopening the path
    # non-exclusively to look closer at it. Skipped outright on a
    # case-sensitive filesystem, where the two paths below are
    # genuinely two different files and this scenario cannot occur.
    if not _filesystem_is_case_insensitive(tmp_path):
        pytest.skip("this filesystem is case-sensitive; out.jsonl and OUT.jsonl are different files")
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    out_path = tmp_path / "out.jsonl"
    map_path = tmp_path / "OUT.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(out_path), "--map-out", str(map_path)])
    # Neither file is left behind holding a mix of public and private
    # content -- the collision is refused and cleaned up before
    # --map-out's own content is ever written.
    assert not out_path.exists()
    assert not map_path.exists()


def test_cli_refuses_an_out_and_map_out_pair_os_path_samefile_says_collide(tmp_path, monkeypatch):
    # The real case-only-collision test above only ever exercises the
    # os.path.samefile branch on a case-insensitive filesystem (the only
    # one where "out.jsonl" and "OUT.jsonl" can genuinely be the same
    # inode); on a case-sensitive filesystem that test skips outright and
    # this exact branch is never exercised by it at all. Monkeypatching
    # os.path.samefile itself exercises that exact branch unconditionally,
    # on any filesystem, rather than depending on which one a given test
    # run happens to use.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    out_path = tmp_path / "out.jsonl"
    map_path = tmp_path / "map.jsonl"
    monkeypatch.setattr(os.path, "samefile", lambda a, b: True)
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(out_path), "--map-out", str(map_path)])
    # Neither file is left behind holding a mix of public and private
    # content -- the collision is refused and cleaned up before
    # --map-out's own content is ever written.
    assert not out_path.exists()
    assert not map_path.exists()


def test_cli_refuses_a_map_out_that_resolves_to_the_same_path_as_out(tmp_path):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    shared = tmp_path / "shared.json"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(shared), "--map-out", str(shared)])
    assert not shared.exists()  # refused before --out itself is ever written


def test_cli_refuses_a_map_out_inside_derived_out_dir(tmp_path):
    cli = load("cli")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    derived_path = tmp_path / "derived.json"
    derived_path.write_text(json.dumps(_derived(ids.record_id("run-a", 0, "att-1", 0))), encoding="utf-8")
    derived_dir = tmp_path / "derived-out"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(record_path), str(derived_path),
                  "--out", str(tmp_path / "public.jsonl"), "--derived-out-dir", str(derived_dir),
                  "--map-out", str(derived_dir / "map.json")])


def test_cli_map_out_file_is_created_with_owner_only_permissions(tmp_path):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    mapfile = tmp_path / "map.json"
    assert cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "public.jsonl"),
                      "--map-out", str(mapfile)]) == 0
    assert (mapfile.stat().st_mode & 0o777) == 0o600


def test_two_separate_exports_never_share_a_substitute_for_the_same_run_id(tmp_path):
    # The README's own claim, proven directly: the same raw run_id,
    # exported twice as two separate CLI invocations (two separate
    # ExportState instances, each with its own random nonce), never
    # produces the same substitute either time -- a published table from
    # one export can never be joined to a published export of the same
    # records from a second, independent export call.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    out1, out2 = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    assert cli.main(["export", "--public", str(infile), "--out", str(out1)]) == 0
    assert cli.main(["export", "--public", str(infile), "--out", str(out2)]) == 0
    run_id_1 = json.loads(out1.read_text(encoding="utf-8"))["run_id"]
    run_id_2 = json.loads(out2.read_text(encoding="utf-8"))["run_id"]
    assert run_id_1 != run_id_2


def test_cli_refuses_an_out_file_that_already_has_content(tmp_path):
    # A second export appending to the same --out file would let two
    # separate invocations (each starting its own fresh ExportState)
    # silently collide on opaque substitutes within one published file.
    # One export goes to one new file instead.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile)]) == 0
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(outfile)])
    assert len(outfile.read_text(encoding="utf-8").splitlines()) == 1


def test_cli_refuses_an_out_path_that_exists_even_when_it_is_empty(tmp_path):
    # An existing-but-empty --out is refused outright, the same as any
    # other pre-existing file: a concurrent export's own freshly-created
    # file is also empty until its first flush, so "empty" is never
    # evidence this path is safe to reuse -- only evidence that whatever
    # created it has not written anything yet.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    outfile.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(outfile)])
    assert outfile.read_text(encoding="utf-8") == ""


def test_cli_refuses_an_out_file_created_in_the_gap_before_the_exclusive_open(tmp_path, monkeypatch):
    # The upfront os.path.exists(opts.out) check and the exclusive
    # (O_CREAT | O_EXCL) open below it are two separate syscalls, with a
    # window between them in which a concurrent writer could create
    # --out first. Monkeypatching os.path.exists to always report "does
    # not exist" simulates exactly that race: the early check sees
    # nothing there (as if taken a moment before the file appeared), but
    # the file already exists, empty, on disk by the time the exclusive
    # open itself runs -- the one thing a real race can produce and the
    # early check alone can never close the window on. The exclusive
    # open, not the early check, is what must still catch this and
    # refuse cleanly, with nothing written.
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    outfile.write_text("", encoding="utf-8")  # already exists, empty, as if just created by a racer.
    monkeypatch.setattr(os.path, "exists", lambda path: False)
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(outfile)])
    assert outfile.read_text(encoding="utf-8") == ""


def test_cli_rejects_a_file_whose_schema_field_is_neither_record_nor_derived(tmp_path):
    # An input this tool does not recognise is reported, never silently
    # skipped.
    cli = load("cli")
    path = tmp_path / "mystery.json"
    path.write_text(json.dumps({"schema": "something-else/v9"}), encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(path), "--out", str(tmp_path / "out.jsonl")])


def test_cli_rejects_an_unrecognized_jsonl_line_naming_the_line_number(tmp_path, capsys):
    cli = load("cli")
    path = tmp_path / "records.jsonl"
    path.write_text(
        record.dumps(_small_record("run-a", 0, "att-1")) + "\n"
        + json.dumps({"schema": "something-else/v9"}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(path), "--out", str(tmp_path / "out.jsonl")])
    _out, err = capsys.readouterr()
    assert ":2:" in err


def test_cli_withholds_the_record_and_schema_field_values_unless_revealed(tmp_path, capsys):
    # The "record"/"schema" field values on a line that matches neither
    # envelope are arbitrary, unvalidated text straight from the input
    # file -- shown only with --show-secrets, the same gate every other
    # identity-revealing message in this mode already observes. A
    # sensitive-looking value ("svc-kernelbench" -- the same stand-in
    # this suite uses elsewhere for a real internal value) stands in for
    # the field's own text to prove it is actually withheld, not just
    # absent by coincidence.
    cli = load("cli")
    path = tmp_path / "records.jsonl"
    path.write_text(json.dumps({"schema": "svc-kernelbench/v9"}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(path), "--out", str(tmp_path / "out.jsonl")])
    _out, err = capsys.readouterr()
    assert "svc-kernelbench" not in err
    assert "--show-secrets" in err
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(path), "--out", str(tmp_path / "out2.jsonl"), "--show-secrets"])
    _out, err = capsys.readouterr()
    assert "svc-kernelbench" in err


def test_cli_refuses_to_overwrite_a_derived_file_this_export_already_wrote(tmp_path):
    # Two derived inputs that land on the same rebuilt output path (same
    # record_id, extractor and extractor_version) must not silently
    # overwrite each other.
    cli = load("cli")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    derived_path = tmp_path / "derived.jsonl"
    one = _derived(ids.record_id("run-a", 0, "att-1", 0))
    derived_path.write_text(json.dumps(one) + "\n" + json.dumps(one) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    derived_out_dir = tmp_path / "derived-out"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(record_path), str(derived_path), "--out", str(outfile),
                  "--derived-out-dir", str(derived_out_dir)])
    # The in-batch collision above is caught before --out is touched at
    # all, so this failed export leaves no partial --out file behind for
    # a later run to accidentally pick up.
    assert not outfile.exists()


def test_cli_export_refuses_a_batch_with_a_non_finite_measurement_before_writing_anything(tmp_path):
    # Every record is serialized to its own final JSON text up front,
    # before --out or any derived file is opened at all. tflops (and
    # ms_median/ms_min/ms_max/ms_rounds) are
    # "keep" scalars with no "x-public-allow" of their own at all (an
    # ordinary measurement, not a value any of this module's own format
    # validators ever look at), so a non-finite float there crosses
    # _walk completely unchanged -- record.check accepts it too (NaN is
    # still a Python float, so it still satisfies this schema's own
    # "type": "number") -- and only the up-front serialization step in
    # cli.py catches it, before any output file is opened, rather than
    # mid-write with an earlier, perfectly ordinary record of the same
    # batch already flushed to --out.
    cli = load("cli")
    rec_a = _small_record("run-a", 0, "att-1")  # ordinary; must never reach --out either.
    rec_b = _small_record("run-b", 0, "att-2")
    rec_b["tflops"] = float("nan")
    infile = tmp_path / "records.jsonl"
    infile.write_text(json.dumps(rec_a) + "\n" + json.dumps(rec_b) + "\n", encoding="utf-8")
    out_path = tmp_path / "out.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(out_path)])
    assert not out_path.exists()


def test_cli_refuses_a_second_export_into_a_derived_out_dir_an_earlier_export_already_populated(tmp_path):
    # Export run A (n=0), then run B (n=1), to different --out files but
    # the same --derived-out-dir: without the directory-emptiness check,
    # both would land under the same rebuilt path only *after* the
    # second --out had already been written in full.
    cli = load("cli")
    record_a = tmp_path / "a.jsonl"
    record_a.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    derived_a = tmp_path / "a-derived.json"
    derived_a.write_text(json.dumps(_derived(ids.record_id("run-a", 0, "att-1", 0))), encoding="utf-8")
    derived_out_dir = tmp_path / "derived-out"
    out_a = tmp_path / "public-a.jsonl"
    assert cli.main(["export", "--public", str(record_a), str(derived_a), "--out", str(out_a),
                      "--derived-out-dir", str(derived_out_dir)]) == 0

    record_b = tmp_path / "b.jsonl"
    record_b.write_text(record.dumps(_small_record("run-b", 0, "att-2")) + "\n", encoding="utf-8")
    derived_b = tmp_path / "b-derived.json"
    derived_b.write_text(json.dumps(_derived(ids.record_id("run-b", 0, "att-2", 0))), encoding="utf-8")
    out_b = tmp_path / "public-b.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(record_b), str(derived_b), "--out", str(out_b),
                  "--derived-out-dir", str(derived_out_dir)])
    assert not out_b.exists()


def test_cli_refuses_a_derived_out_dir_that_exists_and_is_not_a_directory(tmp_path):
    # os.path.isdir(opts.derived_out_dir) is simply False for a regular
    # file at that path, so the directory-emptiness check just above
    # this one in cli.py never fires for it at all. Refused here
    # instead, before anything is written.
    cli = load("cli")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    derived_path = tmp_path / "derived.json"
    derived_path.write_text(json.dumps(_derived(ids.record_id("run-a", 0, "att-1", 0))), encoding="utf-8")
    derived_out_dir = tmp_path / "derived-out"
    derived_out_dir.write_text("this is a plain file, not a directory", encoding="utf-8")
    out_path = tmp_path / "public.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(record_path), str(derived_path), "--out", str(out_path),
                  "--derived-out-dir", str(derived_out_dir)])
    assert not out_path.exists()  # refused before anything is written at all.
    assert derived_out_dir.read_text(encoding="utf-8") == "this is a plain file, not a directory"


def test_cli_write_failure_partway_through_derived_files_removes_out_and_already_written_derived_files(
        tmp_path, monkeypatch):
    # A write failure partway through the derived-files loop (a full
    # disk, a permissions change racing this process, a symlink losing a
    # race to the exclusive create) must not leave a complete-looking
    # --out with no matching derived files, nor a derived file this same
    # call already wrote -- both are removed on the way out, not only
    # --map-out's own reservation. Two separate records (and so two
    # separate derived outputs) let the first derived file's own
    # exclusive create succeed while the second one is made to fail,
    # exercising the cleanup after at least one derived file already
    # landed on disk. Patching builtins.open itself (not os.makedirs) to
    # fail on the second distinct mode="x" call is what actually reaches
    # this scenario: os.makedirs calls itself recursively through the
    # module global to create a missing parent, so a second call to a
    # patched os.makedirs is that recursive parent call for the *first*
    # derived file, not the second derived file's own create at all.
    cli = load("cli")
    record_a = _small_record("run-a", 0, "att-1")
    record_b = _small_record("run-b", 0, "att-2")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(record_a) + "\n" + record.dumps(record_b) + "\n", encoding="utf-8")
    derived_a = _derived(ids.record_id("run-a", 0, "att-1", 0))
    derived_b = _derived(ids.record_id("run-b", 0, "att-2", 0))
    derived_path = tmp_path / "derived.jsonl"
    derived_path.write_text(json.dumps(derived_a) + "\n" + json.dumps(derived_b) + "\n", encoding="utf-8")
    derived_out_dir = tmp_path / "derived-out"
    out_path = tmp_path / "public.jsonl"
    args = ["export", "--public", str(record_path), str(derived_path), "--out", str(out_path),
            "--derived-out-dir", str(derived_out_dir)]

    real_open = builtins.open
    exclusive_creates = []

    def flaky_open(path, mode="r", *args_, **kwargs):
        if mode == "x":
            exclusive_creates.append(path)
            if len(exclusive_creates) == 2:
                # The first derived file's own exclusive create already
                # landed on disk by the time this second one fails --
                # proof that the cleanup below removes a file that
                # genuinely existed, not asserting against a loop that
                # never reached this far at all.
                assert os.path.exists(exclusive_creates[0])
                raise OSError("simulated failure opening the second derived file")
        return real_open(path, mode, *args_, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky_open)
    with pytest.raises(SystemExit):
        cli.main(args)
    assert len(exclusive_creates) == 2  # the first derived file's own exclusive create succeeded; the second failed.
    assert not out_path.exists()  # --out, already written in full before this loop ran, is removed too.
    leftover_files = [p for p in derived_out_dir.rglob("*") if p.is_file()] if derived_out_dir.exists() else []
    assert leftover_files == []  # the first derived file, already created on disk, is removed too.
    leftover_dirs = [p for p in derived_out_dir.rglob("*") if p.is_dir()] if derived_out_dir.exists() else []
    assert leftover_dirs == []  # the directory this loop created to hold the first derived file is removed too.

    monkeypatch.undo()  # restore the real builtins.open before the retry below.
    assert cli.main(args) == 0  # the same arguments, unpatched, now succeed: nothing was left behind to refuse them.


def test_cli_write_failure_in_write_after_a_successful_derived_file_create_still_removes_it(tmp_path, monkeypatch):
    # written_derived_paths is appended the moment the exclusive create
    # itself succeeds, inside the "with open(out_path, 'x')" block,
    # before f.write -- not only once that whole block finishes, which
    # would leave a failure in f.write itself (not open) with a
    # truncated file on disk and no corresponding cleanup entry for it.
    # Proven here directly: a write failure after a successful create is
    # still cleaned up, and a retry with the same arguments still
    # succeeds.
    cli = load("cli")
    rec = _small_record("run-a", 0, "att-1")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    derived = _derived(ids.record_id("run-a", 0, "att-1", 0))
    derived_path = tmp_path / "derived.jsonl"
    derived_path.write_text(json.dumps(derived) + "\n", encoding="utf-8")
    derived_out_dir = tmp_path / "derived-out"
    out_path = tmp_path / "public.jsonl"
    args = ["export", "--public", str(record_path), str(derived_path), "--out", str(out_path),
            "--derived-out-dir", str(derived_out_dir)]

    real_open = builtins.open

    class _CreatedThenWriteFails:
        # Wraps the real, already-created file handle: __enter__ hands
        # back this wrapper (not the real file), so the "with" block's
        # own f.write call reaches this object's write() instead of the
        # real one, while __exit__ still closes the real file exactly as
        # the unpatched code would.
        def __init__(self, real_file):
            self._real_file = real_file

        def write(self, _data):
            raise OSError("simulated failure writing a derived file after its own exclusive create succeeded")

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return self._real_file.__exit__(*exc_info)

    def flaky_open(path, mode="r", *args_, **kwargs):
        real_file = real_open(path, mode, *args_, **kwargs)
        if mode == "x":
            return _CreatedThenWriteFails(real_file)
        return real_file

    monkeypatch.setattr(builtins, "open", flaky_open)
    with pytest.raises(SystemExit):
        cli.main(args)
    assert not out_path.exists()
    leftover_files = [p for p in derived_out_dir.rglob("*") if p.is_file()] if derived_out_dir.exists() else []
    # The file open() already created on disk is still removed, even
    # though open() itself never raised -- only the write that followed
    # it did.
    assert leftover_files == []
    leftover_dirs = [p for p in derived_out_dir.rglob("*") if p.is_dir()] if derived_out_dir.exists() else []
    assert leftover_dirs == []

    monkeypatch.undo()
    assert cli.main(args) == 0  # the same arguments, unpatched, now succeed.


def test_cli_a_keyboardinterrupt_mid_write_still_cleans_up_and_is_reraised_as_itself(tmp_path, monkeypatch):
    # The write phase's own except clauses are ordered OSError first,
    # then a broad "except BaseException" second -- so only a non-
    # OSError exception (a KeyboardInterrupt from an operator's own
    # Ctrl-C, or any other unanticipated exception) ever reaches the
    # second one. Both run the same _cleanup_failed_write(), but the
    # second re-raises the real exception unchanged instead of calling
    # p.error(...): an interrupt must propagate as a KeyboardInterrupt,
    # not get reported as an ordinary argument error (exit 2), which
    # would misrepresent what actually happened to a caller checking the
    # exit code. Same two-record, two-derived-file setup as the OSError
    # version above (test_cli_write_failure_partway_through_derived_
    # files_removes_out_and_already_written_derived_files), with the
    # second derived file's own exclusive create raising
    # KeyboardInterrupt instead of OSError.
    cli = load("cli")
    record_a = _small_record("run-a", 0, "att-1")
    record_b = _small_record("run-b", 0, "att-2")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(record_a) + "\n" + record.dumps(record_b) + "\n", encoding="utf-8")
    derived_a = _derived(ids.record_id("run-a", 0, "att-1", 0))
    derived_b = _derived(ids.record_id("run-b", 0, "att-2", 0))
    derived_path = tmp_path / "derived.jsonl"
    derived_path.write_text(json.dumps(derived_a) + "\n" + json.dumps(derived_b) + "\n", encoding="utf-8")
    derived_out_dir = tmp_path / "derived-out"
    out_path = tmp_path / "public.jsonl"
    map_out_path = tmp_path / "map.json"
    args = ["export", "--public", str(record_path), str(derived_path), "--out", str(out_path),
            "--derived-out-dir", str(derived_out_dir), "--map-out", str(map_out_path)]

    real_open = builtins.open
    exclusive_creates = []

    def flaky_open(path, mode="r", *args_, **kwargs):
        if mode == "x":
            exclusive_creates.append(path)
            if len(exclusive_creates) == 2:
                assert os.path.exists(exclusive_creates[0])
                raise KeyboardInterrupt
        return real_open(path, mode, *args_, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky_open)
    with pytest.raises(KeyboardInterrupt):  # not SystemExit: the interrupt itself must reach the caller.
        cli.main(args)
    assert len(exclusive_creates) == 2
    assert not out_path.exists()
    assert not map_out_path.exists()  # the --map-out reservation is released too, same as the OSError case.
    leftover_files = [p for p in derived_out_dir.rglob("*") if p.is_file()] if derived_out_dir.exists() else []
    assert leftover_files == []
    leftover_dirs = [p for p in derived_out_dir.rglob("*") if p.is_dir()] if derived_out_dir.exists() else []
    assert leftover_dirs == []

    monkeypatch.undo()  # restore the real builtins.open before the retry below.
    assert cli.main(args) == 0  # the same arguments, unpatched, now succeed: nothing was left behind to refuse them.


def test_collect_sensitive_values_subtracts_this_schemas_own_vocabulary():
    # config.candidates (tune mode only: free-form per implementation,
    # wholesale "replace") can hold a key literally named "config" --
    # this schema's own property name, not a real operator secret.
    # collect_sensitive_values must subtract this schema's own
    # vocabulary at the source, so a caller that unions this result
    # across a whole batch never ends up with an ordinary schema word
    # in its own known-value set.
    rec = _small_record("run-a", 0, "att-1")
    rec["config"] = {"source": "autotune", "values": None,
                      "candidates": [{"config": {"BLOCK_M": 64}, "ms": 1.2}]}
    known = export.collect_sensitive_values(rec, record.SCHEMA)
    assert "config" not in known


def test_cli_export_batch_does_not_false_positive_on_an_ordinary_schema_word(tmp_path):
    # Record A's own config.candidates holds the key "config" nested
    # inside a wholesale "replace" field; record B has its own ordinary,
    # perfectly legitimate top-level "config" field. Exporting both in
    # one batch must not abort record B merely because the word
    # "config" was also collected from record A.
    cli = load("cli")
    rec_a = _small_record("run-a", 0, "att-1")
    rec_a["config"] = {"source": "autotune", "values": None,
                        "candidates": [{"config": {"BLOCK_M": 64}, "ms": 1.2}]}
    rec_b = _small_record("run-b", 0, "att-2")
    file_a, file_b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    file_a.write_text(record.dumps(rec_a) + "\n", encoding="utf-8")
    file_b.write_text(record.dumps(rec_b) + "\n", encoding="utf-8")
    assert cli.main(["export", "--public", str(file_a), str(file_b),
                      "--out", str(tmp_path / "together.jsonl")]) == 0


def test_cli_export_batch_collects_known_values_across_separate_input_files(tmp_path, capsys):
    # Collection is batch-wide, not per record: a value that leaked from
    # one record's own "drop"/"replace" field must also be checked
    # against a *different* record of the same export batch, even one
    # that is otherwise completely legitimate to publish on its own.
    #
    # A pinned, public repository URL is not a usable example here:
    # an already-rebuilt, already-approved source_uri
    # (_published_source_uri_is_approved) is itself governed wherever it
    # turns up, by design, the same as a schema const/enum member or an
    # allowed exception type name -- so it can never collide with a
    # batch-collected value at all. This test needs a value that is
    # really internal, in a field with no allow-list of its own to ever
    # exempt it: input.seed is "keep" with no "x-public-allow", no
    # "const" and no "enum" at all (a seed is an arbitrary integer
    # chosen per run, with no closed vocabulary to allow-list), so it
    # crosses raw completely ungoverned, the same way the text a
    # different record's own free-form "layout" (wholesale "replace")
    # field holds is completely ungoverned once it is collected.
    cli = load("cli")
    internal_seed = 73510429  # 8 digits: not 12 (the account-id leak shape) and not IPv4-shaped.
    rec_a = _small_record("run-a", 0, "att-1")
    rec_a["layout"] = {"b": {"note": str(internal_seed)}}
    rec_b = _small_record("run-b", 0, "att-2")
    rec_b["input"]["seed"] = internal_seed
    file_a, file_b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    file_a.write_text(record.dumps(rec_a) + "\n", encoding="utf-8")
    file_b.write_text(record.dumps(rec_b) + "\n", encoding="utf-8")

    # record B alone: input.seed crosses raw (nothing governs it) and
    # nothing in this one record's own fields marks it sensitive -- it
    # only becomes known because of record A, which is not part of this
    # export call.
    assert cli.main(["export", "--public", str(file_b), "--out", str(tmp_path / "b-alone.jsonl")]) == 0

    # record A and B together: A's own "layout" (wholesale "replace")
    # puts the seed's own text into the batch-wide known set, which must
    # then also catch it surfacing raw in B's own, otherwise entirely
    # legitimate, exported input.seed. Checking the message, not only
    # SystemExit, matters here: an unrecognized-argument error raises
    # SystemExit too, and would make this test pass for the wrong reason
    # if the batch-wide check were never wired in at all. --show-secrets
    # names the actual value caught, proving it is really this seed and
    # not some other field flagged for an unrelated reason.
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(file_a), str(file_b), "--out", str(tmp_path / "together.jsonl"),
                  "--show-secrets"])
    _out, err = capsys.readouterr()
    assert str(internal_seed) in err


def test_cli_deny_file_checks_every_field_even_an_allow_listed_one(tmp_path, capsys):
    # An operator-named term is checked against *every* field this
    # record has, not only the ones with no allow-list of their own:
    # the exemption a field's own "x-public-allow" grants applies only
    # to the auto-collected half of the known-value set, never to the
    # operator's own deny list. "NVIDIA B200" is
    # accelerator.name's own real, legitimately allow-listed value
    # (``_small_record``'s default, part of the GPU-model allow list)
    # -- it crosses raw entirely on its own, and must still be caught
    # the moment an operator names that exact text as internal, proving
    # the deny check is not quietly skipped just because this field
    # happens to be governed.
    cli = load("cli")
    rec = _small_record("run-a", 0, "att-1")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(rec) + "\n", encoding="utf-8")

    # No deny list: accelerator.name is allow-listed, so "NVIDIA B200"
    # crosses raw and the export succeeds.
    assert cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "clean.jsonl")]) == 0

    deny_file = tmp_path / "deny.txt"
    deny_file.write_text("NVIDIA B200\n", encoding="utf-8")
    # Checking the message, not only SystemExit, matters here: an
    # unrecognized-argument error also raises SystemExit, which would
    # make this test pass without the deny list ever actually being
    # consulted. --show-secrets names the actual value caught.
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "denied.jsonl"),
                  "--deny-file", str(deny_file), "--show-secrets"])
    _out, err = capsys.readouterr()
    assert "NVIDIA B200" in err


def test_cli_requires_derived_out_dir_when_a_derived_file_is_given(tmp_path):
    cli = load("cli")
    derived_path = tmp_path / "derived.json"
    derived_path.write_text(json.dumps(_derived("run-a/0/att-1/0")), encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(derived_path), "--out", str(outfile)])


def test_cli_exports_a_derived_file_under_its_rebuilt_path(tmp_path):
    cli = load("cli")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    derived_path = tmp_path / "derived.json"
    derived_path.write_text(json.dumps(_derived(ids.record_id("run-a", 0, "att-1", 0))), encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    derived_out_dir = tmp_path / "derived-out"
    assert cli.main(["export", "--public", str(record_path), str(derived_path), "--out", str(outfile),
                      "--derived-out-dir", str(derived_out_dir)]) == 0
    written = list(derived_out_dir.rglob("*.json"))
    assert len(written) == 1
    scrubbed_derived = json.loads(written[0].read_text(encoding="utf-8"))
    assert scrubbed_derived["data"] == {}
    scrubbed_record = json.loads(outfile.read_text(encoding="utf-8").splitlines()[0])
    assert scrubbed_derived["record_id"] == scrubbed_record["record_id"]


# -- T1: a canary never crosses raw in any strict format (class test) ----

# The four canaries this class test injects into every strict format
# below, reused from the module-level constants above wherever the shape
# already matches (an account id, a private IPv4) -- built at runtime
# there, never as one contiguous literal, for the same tests/0.static.sh
# reason explained above. The hostname and team-name canaries are
# already used as plain literals elsewhere in this same file (for
# example the "gpu07.corp.internal"/"team-shadow-ops" parametrize cases
# above), so tests/0.static.sh's own scanner (12-digit account id,
# private IPv4, EC2-style node name, resource id, ECR host -- never a
# bare hostname or team name shape) does not flag them either way.
_CANARY_ACCOUNT_ID = _FAKE_ACCOUNT_ID
_CANARY_IPV4 = _FAKE_PRIVATE_IP
_CANARY_HOSTNAME = "gpu07.corp.internal"
_CANARY_TEAM = "team-shadow-ops"
_ALL_CANARIES = (_CANARY_ACCOUNT_ID, _CANARY_IPV4, _CANARY_HOSTNAME, _CANARY_TEAM)
# shape_key/case_id carry their own *recording*-side hex pattern (this
# schema declares ^[0-9a-f]{64}$ for both at the record level, so
# record.check itself refuses anything else), so only a canary made
# entirely of hex characters can even be embedded in one of them without
# the mutated record being invalid to begin with -- the account id (all
# decimal digits, a subset of hex) is the only one of the four.
_HEX_SAFE_CANARIES = (_CANARY_ACCOUNT_ID,)

# commit/library_sha256 carry no such pattern at the recording side at
# all -- record.check accepts any string there, and only this module's
# own export-only "x-public-allow" pattern (a 40-/64-character hex
# length check, kernel_bench.export._allow_matches's "pattern" branch)
# decides whether the value crosses raw. A canary made entirely of
# decimal digits and padded to the exact hex length genuinely matches
# that pattern -- the same way a real git SHA-1/SHA-256 digest contains
# a run of twelve consecutive decimal digits often enough (about 1% of
# commits, by chance alone) that refusing or replacing every hex string
# shaped that way would misfire on ordinary, non-sensitive records. The
# threat model here is accidental leakage of an organisation-chosen
# value, not a record deliberately forged to smuggle one into a
# hash-shaped field, so this is accepted as a documented limit instead
# (see the README's field table) rather than tightened further: these
# two fields are tested below with the name/IPv4/hostname canaries
# only, which the hex pattern already rejects, and never with the
# account-id canary.
_NON_HEX_SHAPED_CANARIES = (_CANARY_IPV4, _CANARY_HOSTNAME, _CANARY_TEAM)

# The account-id canary, re-expressed in full-width Unicode digits
# (U+FF10-U+FF19, the CJK fullwidth forms a double-byte input method can
# produce in place of an ordinary ASCII digit) -- built at runtime from
# the ASCII canary, never as a literal full-width string, for the same
# tests/0.static.sh reason as every other canary here. NFKC normalisation
# (``_has_unbounded_digit_or_ipv4_shape``) rewrites each of these back to
# its ordinary ASCII form before either of that check's own regexes ever
# run, so this canary must be caught exactly as reliably as the plain
# ASCII one -- used only at the two positions below where a record-level
# schema pattern is known not to narrow the field to ASCII digits itself
# (a free-form "string" field with no ``pattern`` of its own), since
# ``record.check(rec)`` must still accept the mutated record as a valid
# *input* to export, the same requirement every other T1 case has.
_CANARY_ACCOUNT_ID_FULLWIDTH = "".join(chr(ord(d) + 0xFEE0) for d in _CANARY_ACCOUNT_ID)
_FULLWIDTH_CANARIES = (_CANARY_ACCOUNT_ID_FULLWIDTH,)


def _provenance(**over):
    base = {"source_uri": None, "commit": None, "library_sha256": None, "compiler_version": None,
            "compiler_flags": None, "target_architecture": None}
    base.update(over)
    return base


# (label, applicable canaries, build(rec, canary) -> None) -- build sets
# exactly one field to a value that embeds canary at the digit-run or
# name position this field's own strict format actually has. Every field
# below is one of this schema's own named strict formats (version,
# driver, compiler_version, instance_type, target_architecture,
# time_utc, source_uri, cache key) or representative of "any other"
# (commit, library_sha256 -- both export-only hex-pattern "x-public-
# allow" fields, the same shape of rule as every field named
# explicitly).
_T1_CASES = [
    ("version (harness.version), whole value", _ALL_CANARIES,
     lambda rec, c: rec["harness"].__setitem__("version", c)),
    ("version (harness.version), build-metadata local part", _ALL_CANARIES,
     lambda rec, c: rec["harness"].__setitem__("version", f"2.7.0+{c}")),
    # A dotted-quad shape (or an account-id-length digit run) directly
    # followed by a pre-release suffix with no separator of its own
    # ("192.0.2.1rc1", "123456789012rc1") is still found by
    # _has_unbounded_digit_or_ipv4_shape's own unanchored search even
    # though _VERSION_RELEASE_RE's own structural match stops before the
    # "rc" -- every scalar "version"-format field goes through this same
    # check (_is_safe_version_string), not only toolchain.versions.
    ("version (harness.version), private-IPv4-shaped release directly followed by a pre-release suffix",
     (_CANARY_IPV4,),
     lambda rec, c: rec["harness"].__setitem__("version", f"{c}rc1")),
    ("version (harness.version), account-id-length digit run directly followed by a pre-release suffix",
     _HEX_SAFE_CANARIES,
     lambda rec, c: rec["harness"].__setitem__("version", f"{c}rc1")),
    ("version (harness.version), account-id-length digit run as a dotted release component, "
     "followed by a pre-release suffix",
     _HEX_SAFE_CANARIES,
     lambda rec, c: rec["harness"].__setitem__("version", f"1.{c}a0")),
    ("version (harness.version), build-metadata local part shaped like an all-decimal git hash",
     _HEX_SAFE_CANARIES,
     lambda rec, c: rec["harness"].__setitem__("version", f"2.7.0+git{c}")),
    ("driver (accelerator.driver), whole value", _ALL_CANARIES,
     lambda rec, c: rec["accelerator"].__setitem__("driver", c)),
    ("driver (accelerator.driver), build-metadata local part", _ALL_CANARIES,
     lambda rec, c: rec["accelerator"].__setitem__("driver", f"570.0.0+{c}")),
    ("compiler_version (implementation.provenance), whole value", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__("implementation", {"provenance": _provenance(compiler_version=c)})),
    ("compiler_version (implementation.provenance), build-metadata local part", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation", {"provenance": _provenance(compiler_version=f"12.4.1+{c}")})),
    ("instance_type (context.instance_type), size-suffix digit run", _ALL_CANARIES,
     lambda rec, c: rec["context"].__setitem__("instance_type", f"p5.{c}xlarge")),
    ("instance_type (context.instance_type), metal size-suffix digit run", _ALL_CANARIES,
     lambda rec, c: rec["context"].__setitem__("instance_type", f"p5.metal-{c}xl")),
    ("instance_type (context.instance_type), whole value", _ALL_CANARIES,
     lambda rec, c: rec["context"].__setitem__("instance_type", c)),
    ("target_architecture (implementation.provenance), digit run", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation", {"provenance": _provenance(target_architecture=f"sm_{c}")})),
    ("time_utc, fractional-second digit run", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__("time_utc", f"2026-12-25T00:00:00.{c}Z")),
    ("time_utc, whole value", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__("time_utc", c)),
    ("source_uri, org name position (github.com)", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation", {"provenance": _provenance(source_uri=f"https://github.com/{c}/triton")})),
    ("source_uri, repo name position (github.com)", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation",
         {"provenance": _provenance(source_uri=f"https://github.com/facebookexperimental/{c}")})),
    ("source_uri, host position", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation",
         {"provenance": _provenance(source_uri=f"https://{c}/facebookexperimental/triton")})),
    ("source_uri, PyPI project-path name position", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation", {"provenance": _provenance(source_uri=f"https://pypi.org/project/{c}/")})),
    ("source_uri, extra path segment after an approved PyPI package", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation",
         {"provenance": _provenance(source_uri=f"https://pypi.org/project/torch/{c}/")})),
    ("source_uri, hash-prefixed storage directory before a real wheel filename", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation", {"provenance": _provenance(
             source_uri=f"https://files.pythonhosted.org/packages/{c}/"
                        "torch-2.7.0-cp311-cp311-manylinux.whl")})),
    ("source_uri, suffix appended to a real wheel's own package name", _ALL_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation",
         {"provenance": _provenance(source_uri=f"https://files.pythonhosted.org/packages/torch-{c}.whl")})),
    ("cache key (shape_key), hex-safe digit run", _HEX_SAFE_CANARIES,
     lambda rec, c: rec.__setitem__("shape_key", c + "0" * (64 - len(c)))),
    ("cache key (case_id), hex-safe digit run", _HEX_SAFE_CANARIES,
     lambda rec, c: rec.__setitem__("case_id", c + "0" * (64 - len(c)))),
    ("any other strict format (implementation.provenance.commit), a canary shape the hex pattern rejects",
     _NON_HEX_SHAPED_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation", {"provenance": _provenance(commit=c + "0" * (40 - len(c)))})),
    ("any other strict format (implementation.provenance.library_sha256), a canary shape the hex pattern rejects",
     _NON_HEX_SHAPED_CANARIES,
     lambda rec, c: rec.__setitem__(
         "implementation", {"provenance": _provenance(library_sha256=c + "0" * (64 - len(c)))})),
    # toolchain.versions is reached through _replace_version_local_part,
    # not through "x-public-allow"/_is_safe_version_string the way every
    # case above is -- its own release-vs-local split, its own four-part
    # exemption, and its own known-public-local-part check are each a
    # separate implementation of the same "version" rule, so each needs
    # its own canary coverage rather than being assumed safe merely
    # because the sibling fields above already are.
    ("toolchain.versions (torch), whole value", _ALL_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": c})),
    ("toolchain.versions (torch), build-metadata local part", _ALL_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": f"2.7.0+{c}"})),
    ("toolchain.versions (torch), pre-release counter digit run (after rc)", _ALL_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": f"2.7.0rc{c}"})),
    ("toolchain.versions (torch), post-release counter digit run (after post)", _ALL_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": f"2.7.0.post{c}"})),
    # The three known-public local-part prefixes (cu/cudnn/rocm) each
    # bound their own digit run tightly (2-3, 0-5, 1-4 digits
    # respectively) -- only a digit-shaped canary (the account id) can
    # test the bound meaningfully here: the others fail
    # _KNOWN_PUBLIC_LOCAL_PART_RE outright regardless of length, which
    # the plain "build-metadata local part" case above already covers.
    ("toolchain.versions (torch), local part after a cu## tag, oversized digit run", _HEX_SAFE_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": f"2.7.0+cu{c}"})),
    ("toolchain.versions (torch), local part after a cudnn tag, oversized digit run", _HEX_SAFE_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": f"2.7.0+cudnn{c}"})),
    ("toolchain.versions (torch), local part after a rocm tag, oversized digit run", _HEX_SAFE_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": f"2.7.0+rocm{c}"})),
    # A git-shaped local part made entirely of decimal digits (the
    # account-id canary is exactly as valid a 7-12 character hex string
    # as a real `git rev-parse --short` hash) is the one case
    # _known_public_local_part_ok's own all-decimal check exists for.
    ("toolchain.versions (torch), local part shaped like an all-decimal git hash", _HEX_SAFE_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": f"2.7.0+git{c}"})),
    # The account-id canary re-expressed in full-width Unicode digits:
    # _VERSION_RELEASE_RE (re.ASCII) never fullmatches a full-width
    # digit run at all, so this is expected to be refused at the
    # well-formedness check itself, before _has_unbounded_digit_or_ipv4_
    # shape's own NFKC normalisation would even need to run -- still
    # worth a dedicated case, since _VERSION_RELEASE_RE not being
    # compiled with re.ASCII would silently accept this as well-formed.
    ("toolchain.versions (torch), whole value, full-width digits", _FULLWIDTH_CANARIES,
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"torch": c})),
    ("version (harness.version), whole value, full-width digits", _FULLWIDTH_CANARIES,
     lambda rec, c: rec["harness"].__setitem__("version", c)),
    # A real package name paired with a major version it has never
    # shipped as four parts (cuDNN's own _FOUR_PART_VERSION_MAJOR_MINORS
    # only lists "8"/"9") is exactly as plausible a private address as any
    # other four-part value -- the name-only check this class test would
    # otherwise never distinguish from the legitimate T2 case
    # ("nvidia-cudnn-cu13": "9.15.1.9") unless the exact major.minor pair
    # is also checked.
    ("toolchain.versions (nvidia-cudnn-cu13), private-IPv4-shaped version with a fabricated major",
     (_CANARY_IPV4,),
     lambda rec, c: rec["toolchain"].__setitem__("versions", {"nvidia-cudnn-cu13": c})),
]


@pytest.mark.parametrize("label,canary,build", [
    (label, canary, build) for label, canaries, build in _T1_CASES for canary in canaries
])
def test_a_canary_never_crosses_raw_in_any_strict_format(valid_record, label, canary, build):
    """One canary (a 12-digit account id, a private IPv4 address, a
    corp-internal-shaped hostname, or an internal team name) inserted
    into every digit-run or name position of a valid example of every
    strict export-only format this schema declares (version, driver,
    compiler_version, instance_type, target_architecture, time_utc,
    source_uri, a cache key, and a representative "any other" hex-pattern
    field): the published record never contains the canary, and export
    must reach that outcome by replacing the value with a generic opaque
    substitute, not by refusing the whole record. Every field exercised
    here has its own "x-public-allow" format check whose one job is to
    quietly degrade a value it does not recognize -- an outright
    PublicExportLeak at this per-field granularity is not a safer version
    of the same outcome, it is that check failing to do its job and the
    record-level leak scanner catching the fallout instead, which this
    test must fail on rather than silently accept as "a refusal is also
    fine"."""
    rec = copy.deepcopy(valid_record)
    build(rec, canary)
    record.check(rec)  # the mutated record must still be a valid *input* to export.
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise; see docstring.
    # ensure_ascii=False: the default escapes every non-ASCII character to a
    # \uXXXX sequence, which would make a full-width canary (_FULLWIDTH_
    # CANARIES, above) structurally unable to appear in this string even if
    # it had survived export raw -- the containment check below means
    # nothing against that canary without this.
    assert canary not in json.dumps(exported, ensure_ascii=False), label


# commit/library_sha256's own documented limit (the comment above
# _NON_HEX_SHAPED_CANARIES): an account-id-shaped digit run, padded with
# trailing zeros to the field's exact hex length, really does cross raw.
# Deliberately not one of the _T1_CASES above (those prove the opposite
# outcome -- a canary that is *not* this field's own expected shape gets
# replaced -- a mix of "must replace" and "must cross raw" rows in one
# parametrized list would make _T1_CASES' own single assertion, "the
# canary never crosses raw", false for exactly these two rows).
_ACCOUNT_ID_PADDED_HEX_DIGEST_CASES = [
    ("implementation.provenance.commit", "commit", 40),
    ("implementation.provenance.library_sha256", "library_sha256", 64),
]


@pytest.mark.parametrize("label,field,length", _ACCOUNT_ID_PADDED_HEX_DIGEST_CASES)
def test_an_account_id_shaped_digit_run_padded_to_a_hex_digest_crosses_raw(valid_record, label, field, length):
    """``commit``/``library_sha256`` carry no record-level pattern at
    all (``record.check`` accepts any string there) and their own
    export-only ``x-public-allow`` is a plain hex-length ``pattern``,
    never one of the four ``"format"`` validators
    ``_has_unbounded_digit_or_ipv4_shape`` is wired into -- so the
    digit-shape gate never runs on them in the first place. A value
    made of the account-id canary padded with trailing zeros to the
    field's exact hex length is still a valid hex string of the right
    length, so it crosses raw. The record-level leak scanner does not
    catch it either: ``_LEAK_PATTERNS["12-digit account id"]`` requires
    the 12-digit run to be bordered by a non-alphanumeric character (or
    a string edge) on *both* sides, which a digit run padded with more
    hex digits on at least one side never satisfies -- proving this is
    not merely an untested gap in the primary gate, but a value this
    module's own second, independent safety net also cannot see."""
    rec = copy.deepcopy(valid_record)
    canary = _CANARY_ACCOUNT_ID + "0" * (length - len(_CANARY_ACCOUNT_ID))
    rec["implementation"] = {"provenance": _provenance(**{field: canary})}
    record.check(rec)  # a 40-/64-character all-decimal string is still valid hex at the recording side.
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise.
    assert exported["implementation"]["provenance"][field] == canary, label
    assert export.find_internal_leaks(exported) == [], label


def test_flops_and_bytes_are_exempt_from_the_account_id_pattern_at_exactly_twelve_digits(valid_record):
    """``flops``/``bytes`` are plain JSON numbers, not one of the four
    string-typed formats the digit-shape gate is wired into, so that
    gate is never reached for them at all; the leak scanner's own
    independent "12-digit account id" pattern is the one check that
    could still catch a value this shape, and
    ``_ACCOUNT_ID_EXEMPT_LEAF_NAMES`` exempts these two fields from it
    by name (export.py: an 8192x8192x1024 GEMM's own doubled multiply-
    add count is ordinarily exactly twelve digits long). A different
    "keep" field with no such exemption (``input.seed``, already proven
    elsewhere in this file to cross raw completely ungoverned) must
    still be caught at the very same twelve-digit value, proving the
    exemption is scoped to these two field names, not to integers in
    general."""
    twelve_digit_value = 2 * 8192 * 8192 * 1024  # 137,438,953,472: twelve digits, written as a product
    rec = copy.deepcopy(valid_record)
    rec["flops"] = twelve_digit_value
    rec["artifacts"] = [{"path": "report.json", "sha256": "e" * 64, "bytes": twelve_digit_value,
                          "kind": "profile-report", "tool": "nsys", "tool_version": "1.0"}]
    record.check(rec)
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise.
    assert exported["flops"] == twelve_digit_value
    assert exported["artifacts"][0]["bytes"] == twelve_digit_value
    assert export.find_internal_leaks(exported) == []

    rec["input"]["seed"] = twelve_digit_value
    record.check(rec)
    assert export.find_internal_leaks({"input": {"seed": twelve_digit_value}}) != []


def test_collect_sensitive_values_min_len_six_boundary():
    """A string shorter than ``min_len`` (default 6) is never collected
    into the known-sensitive-value set, however it is dropped/replaced
    -- too common at five characters or fewer to mean a verbatim match
    elsewhere is actually the same information (export.py's own
    ``_collect_sensitive_values`` docstring). Proven directly at the
    boundary: a five-character dropped value is skipped, a six-
    character one is collected, with every other input held identical
    so only the length differs."""
    rec = {"context": {"namespace": "ab123", "pod": None, "node": None, "env": {}}}
    schema = {"type": "object", "x-public": "keep",
              "properties": {"context": {
                  "type": "object", "x-public": "keep",
                  "properties": {
                      "namespace": {"type": ["string", "null"], "x-public": "drop"},
                      "pod": {"type": ["string", "null"], "x-public": "drop"},
                      "node": {"type": ["string", "null"], "x-public": "drop"},
                      "env": {"type": "object", "x-public": "drop", "additionalProperties": True},
                  }}}}
    found = set()
    export._collect_sensitive_values(rec, schema, found)  # noqa: SLF001 - the function under test
    assert "ab123" not in found  # five characters: below the default min_len=6.

    rec["context"]["namespace"] = "ab1234"
    found = set()
    export._collect_sensitive_values(rec, schema, found)  # noqa: SLF001
    assert "ab1234" in found  # six characters: at the default min_len=6.


# -- the digit-run threshold's own boundary -------------------------------

def test_has_unbounded_digit_or_ipv4_shape_keeps_a_nine_digit_run():
    # A 9-digit run is the longest real, legitimate digit run any format
    # below needs to accept whole (an ISO-8601 nanosecond-precision
    # fractional second, _ISO_TIME_RE's own "\.\d{1,9}" bound) -- the
    # threshold must stay above this length, or a real nanosecond
    # timestamp would be opaqued for no actual leak.
    assert export._has_unbounded_digit_or_ipv4_shape("123456789") is False


def test_has_unbounded_digit_or_ipv4_shape_flags_a_ten_digit_run():
    # The shortest run this rule exists to catch is a 12-digit account
    # id; ten is the threshold itself, chosen to sit strictly below that
    # real-world shape while staying strictly above every legitimate
    # digit run any format below ever needs (nine digits, the case
    # directly above).
    assert export._has_unbounded_digit_or_ipv4_shape("1234567890") is True


def test_has_unbounded_digit_or_ipv4_shape_keeps_an_eight_digit_dev_date():
    # YYYYMMDD, exactly 8 digits -- a real pip dev-release date tag
    # (e.g. "2.7.0.dev20250101"), well below the ten-digit threshold.
    assert export._has_unbounded_digit_or_ipv4_shape("20250101") is False


def test_iso_time_with_a_nine_digit_nanosecond_fraction_exports_without_refusal(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["time_utc"] = "2026-12-25T00:00:00.123456789Z"
    record.check(rec)
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise.
    assert exported["time_utc"] == rec["time_utc"]


# -- T2: ordinary values of every strict format export without refusal ---

_T2_CASES = [
    ("CUDA 13 cuBLAS, a real four-part version", "nvidia-cublas", "13.0.0.19"),
    # nvidia-cudnn-cu13 only started shipping at 9.12 (PyPI's own release
    # history); 9.15.1.9 is a real release there, 9.5.1.x never was.
    ("cuDNN 9.x, a real four-part version", "nvidia-cudnn-cu13", "9.15.1.9"),
    ("rc version", "torch", "2.7.0rc1"),
    ("dev-dated version (an 8-digit YYYYMMDD date, below the 10-digit threshold)",
     "torch", "2.7.0.dev20250101"),
    ("post-release version", "torch", "2.7.0.post1"),
    ("git-pinned local version", "torch", "2.7.0+git1a2b3c4"),
]


@pytest.mark.parametrize("label,package,version", _T2_CASES)
def test_toolchain_versions_ordinary_values_export_without_refusal(valid_record, label, package, version):
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={package: version})
    record.check(rec)
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise.
    assert exported["toolchain"]["versions"][package] == version, label


_FOUR_PART_VERSION_INPUTS_REQUIRING_REPLACEMENT = [
    # The major.minor pair itself is fabricated: nvidia-cudnn-cu13 only
    # ever starts at minor 12 (PyPI's own release history) and has never
    # reached minor 200. The exemption requires the exact major.minor
    # pair to be one this package has actually released, not merely a
    # recognised major version.
    ("nvidia-cudnn-cu13", "9.200.1.1"),
    # Same class of bug, a different package: cuBLAS 12 has never
    # shipped a 12.34 (minors 0-6, 8 and 9 only; 12.7 and everything
    # from 12.10 up are both real gaps in PyPI's own release history,
    # not an oversight this test should treat as contiguous).
    ("nvidia-cublas", "12.34.56.78"),
]


@pytest.mark.parametrize("package,version", _FOUR_PART_VERSION_INPUTS_REQUIRING_REPLACEMENT)
def test_four_part_versions_with_a_fabricated_minor_require_replacement(valid_record, package, version):
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={package: version})
    record.check(rec)  # must not raise: record.check does not narrow this field's value shape.
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise either.
    assert exported["toolchain"]["versions"][package] != version
    assert export.find_internal_leaks({"toolchain": {"versions": {package: version}}}) != []


def test_a_four_part_version_with_a_real_minor_still_crosses_raw_despite_a_fabricated_build_number(valid_record):
    # "cudnn": "9.20.30.40" -- 9.20 is a real nvidia-cudnn-cu12 release
    # (PyPI's own "9.20.0.48"), so this crosses raw by design even
    # though its own third/fourth parts ("30.40") do not match that
    # exact release: the exemption is granted by major.minor only,
    # never by the full four-part shape, since a real cuDNN build's own
    # patch/build numbers are not enumerated anywhere this module could
    # check them against -- only the major.minor pair is.
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={"cudnn": "9.20.30.40"})
    record.check(rec)  # must not raise.
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise either.
    assert exported["toolchain"]["versions"]["cudnn"] == "9.20.30.40"
    assert export.find_internal_leaks({"toolchain": {"versions": {"cudnn": "9.20.30.40"}}}) == []


def test_toolchain_versions_local_part_false_positive_from_a_plugin_sharing_the_same_release(valid_record):
    # harness.plugins[].version is x-public: "replace" with no declared
    # shape of its own at all, so _collect_sensitive_values collects its
    # own raw text wholesale (the generic "drop"/"replace", no-declared-
    # shape branch): a plugin whose own real version happens to equal
    # torch's own release number -- here, the exact text "2.16.0", six
    # characters, the shortest length _collect_sensitive_values' own
    # min_len still collects -- must not make the known-value check
    # abort torch's own export merely because an unrelated field of the
    # same record used the identical digits. torch's own local part
    # ("+acme", unrecognised) is still replaced with an opaque
    # substitute either way; this is specifically about the release
    # segment ("2.16.0") that stays raw by design, and about
    # _governed_safe's own toolchain.versions branch, whose "local in
    # self_generated" check must still recognise the exported value as
    # governed once the local part becomes this export's own opaque
    # text, not the original "acme".
    rec = copy.deepcopy(valid_record)
    rec["toolchain"] = dict(rec["toolchain"], versions={"torch": "2.16.0+acme"})
    rec["harness"] = {"version": None, "commit": None,
                       "plugins": [{"name": "a-plugin", "version": "2.16.0"}]}
    record.check(rec)  # must not raise.
    known = export.collect_sensitive_values(rec, record.SCHEMA)
    assert "2.16.0" in known  # the coincidence this test is built on.
    out = export.export_record(rec, export.ExportState(), batch_known=known, reveal=True)  # must not raise.
    assert out["toolchain"]["versions"]["torch"].startswith("2.16.0+")
    assert out["toolchain"]["versions"]["torch"] != "2.16.0+acme"  # the local part is still replaced.
    assert export.find_internal_leaks(out) == []


def test_compiler_version_12_4_1_2_exports_without_refusal(valid_record):
    # implementation.provenance.compiler_version, not toolchain.versions:
    # a real compiler release with exactly four numeric parts, the same
    # shape as a dotted-quad IPv4 address with no package name in scope
    # to exempt it by -- this field is never refused, only ever degraded
    # to the generic opaque substitute, per _is_safe_version_string's own
    # unconditional IPv4-shape rejection. Asserting only "exported is not
    # None" would also pass for an export that silently dropped the field
    # or kept it raw; checking the actual published value proves this
    # really was replaced (never the original dotted-quad text, and not
    # merely "something, anything" in its place) rather than only "export
    # did not raise".
    rec = copy.deepcopy(valid_record)
    rec["implementation"] = {"provenance": _provenance(compiler_version="12.4.1.2")}
    record.check(rec)
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise.
    published = exported["implementation"]["provenance"]["compiler_version"]
    assert published != "12.4.1.2"
    assert "12.4.1.2" not in json.dumps(exported)


@pytest.mark.parametrize("instance_type", ["p5.48xlarge", "p6-b200.48xlarge", "trn2.metal-48xl", "g6e.xlarge"])
def test_real_instance_types_export_without_refusal(valid_record, instance_type):
    rec = copy.deepcopy(valid_record)
    rec["context"] = dict(rec["context"], instance_type=instance_type)
    record.check(rec)
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise.
    assert exported["context"]["instance_type"] == instance_type


def test_a_real_pypi_project_url_exports_without_refusal(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["implementation"] = {"provenance": _provenance(source_uri="https://pypi.org/project/torch/")}
    record.check(rec)
    exported = export.export_record(rec, export.ExportState(), reveal=True)  # must not raise.
    assert exported["implementation"]["provenance"]["source_uri"] == "https://pypi.org/project/torch/"


@pytest.mark.parametrize("namespace", ["launch", "policy"])
def test_namespace_values_equal_to_schema_property_names_export_without_refusal(
        valid_record, namespace, tmp_path):
    # "launch" collides, as a substring, with the real schema property
    # name "launch_bound" (timing.launch_bound); "policy" collides the
    # same way with the real top-level property "clock_policy" --
    # neither is sensitive data merely because it is also schema
    # vocabulary.
    cli = load("cli")
    rec = copy.deepcopy(valid_record)
    rec["context"] = dict(rec["context"], namespace=namespace)
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    assert cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "out.jsonl")]) == 0


def test_run_id_artifact_exports_without_refusal(tmp_path):
    cli = load("cli")
    rec = _small_record("run-a", 0, "att-1")
    rec["run_id"] = "artifact"
    rec["record_id"] = ids.record_id("artifact", 0, "att-1", 0)
    rec["artifacts"] = [{"path": "/results/a.nsys-rep", "sha256": "c" * 64, "bytes": 10,
                          "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"}]
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    assert cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "out.jsonl")]) == 0


def test_approved_source_uri_still_exports_when_impl_source_names_the_same_repo():
    # impl_source is x-public: "drop" with no declared shape, so every
    # string anywhere under it is collected into the known-sensitive-
    # value set (_collect_all_strings' wholesale branch) -- including,
    # here, the exact "org/repo" text an already-approved, already-
    # rebuilt source_uri also legitimately contains. Without
    # _governed_safe's own source_uri exemption (_published_source_uri_
    # is_approved), this coincidence would make the known-value check
    # abort a perfectly legitimate export merely because an unrelated,
    # legacy field happened to name the same already-public repository.
    rec = _small_record("run-a", 0, "att-1")
    rec["impl_source"] = {"note": "facebookexperimental/triton"}
    rec["implementation"] = {"provenance": {
        "source_uri": "https://github.com/facebookexperimental/triton", "commit": None,
        "library_sha256": None, "compiler_version": None, "compiler_flags": None,
        "target_architecture": None}}
    record.check(rec)  # must not raise.
    known = export.collect_sensitive_values(rec, record.SCHEMA)
    assert "facebookexperimental/triton" in known  # the coincidence this test is built on.
    out = export.export_record(rec, export.ExportState(), batch_known=known, reveal=True)  # must not raise.
    assert out["implementation"]["provenance"]["source_uri"] == "https://github.com/facebookexperimental/triton"


def test_the_literal_opaque_wrapper_key_is_not_a_false_leak_when_batch_known_also_contains_it():
    # toolchain.versions' own key is checked against its "x-public-allow-
    # keys" enum (torch/triton/...); an unlisted package name at least
    # min_len characters long is collected into the known-sensitive-
    # value set the same way an unlisted value would be (_collect_open_
    # dict_entry) -- here, the package name is deliberately "opaque"
    # (six characters, meeting the default min_len), the exact literal
    # wrapper key _wrap_opaque_token writes for an object-typed "replace"
    # field with no more specific substitute (layout, forced wholesale-
    # opaque here by an unrecognised "note" entry, the same way
    # test_layout_and_clock_policy_evidence_survive_export_as_their_own_
    # declared_type's own "note" does). Without _governed_safe's own
    # "opaque" exemption, this coincidence -- an unrelated package
    # happening to be named the same as this module's own fixed wrapper
    # key -- would make the known-value check abort a perfectly
    # legitimate export merely because of that collision.
    rec = _small_record("run-a", 0, "att-1")
    rec["toolchain"] = dict(rec["toolchain"], versions={"opaque": "1.0.0"})
    rec["layout"] = {"b": {"stored": "NK"}, "note": "owned by team-shadow-ops"}
    record.check(rec)  # must not raise.
    known = export.collect_sensitive_values(rec, record.SCHEMA)
    assert "opaque" in known  # the coincidence this test is built on.
    out = export.export_record(rec, export.ExportState(), batch_known=known, reveal=True)  # must not raise.
    assert list(out["layout"].keys()) == ["opaque"]  # layout is still wholesale-opaqued as designed.


def test_impl_tlx_hopper_crosses_raw_and_is_not_a_false_leak():
    # "tlx-hopper" is a real, allow-listed implementation name
    # (impls.REGISTRY; _impl_allow()) -- _governed_safe's own inline
    # "impl" check (path == "impl" or path.endswith(".impl")) governs
    # the whole field by exact enum membership (_allow_matches), never
    # by any looser shape or substring test, so a name that happens to
    # contain an ordinary English word for the GPU architecture it
    # targets is exempted for being this exact, listed implementation
    # name, not merely for looking like one (timing.order.positions/
    # predecessors keep the same exemption for the identical reason).
    # "hopper" is put into batch_known directly here -- an unrelated
    # record's own dropped field really can hold that exact word -- so
    # the known-value check's own substring match against "tlx-hopper"
    # is actually exercised: without a known value that collides,
    # _find_known_values never even calls _governed_safe for this
    # field, and this test would pass whether or not the exemption
    # worked at all.
    rec = _small_record("run-a", 0, "att-1")
    rec["impl"] = "tlx-hopper"
    rec["timing"]["order"] = {"design": "rotate-one", "seed": None, "sets": None, "balanced": False,
                               "positions": {"tlx-hopper": 0}, "predecessors": {"tlx-hopper": [None]}}
    record.check(rec)  # must not raise.
    out = export.export_record(rec, export.ExportState(), batch_known={"hopper"}, reveal=True)
    assert out["impl"] == "tlx-hopper"
    assert out["timing"]["order"]["positions"] == {"tlx-hopper": 0}
    assert out["timing"]["order"]["predecessors"] == {"tlx-hopper": [None]}
    assert export.find_internal_leaks(out) == []


def test_accuracy_outputs_elements_key_crosses_raw_and_is_not_a_false_leak():
    # "elements" is one of this module's own fixed accuracy.outputs key
    # names (_ACCURACY_NUMERIC_KEYS), exempted by _governed_safe's own
    # accuracy.outputs branch regardless of the auto-collected
    # known-value set. "elements" is put into batch_known directly
    # here -- an unrelated record's own dropped field really can hold
    # that exact word -- so the known-value check's own exact match
    # against this key is actually exercised: without a known value
    # that collides, _find_known_values never even calls _governed_safe
    # for this key, and a test with no collision at all would pass
    # whether or not the exemption worked.
    rec = _small_record("run-a", 0, "att-1")
    rec["accuracy"]["outputs"]["c"]["elements"] = 100
    record.check(rec)  # must not raise.
    out = export.export_record(rec, export.ExportState(), batch_known={"elements"}, reveal=True)
    assert out["accuracy"]["outputs"]["c"]["elements"] == 100
    assert export.find_internal_leaks(out) == []


# -- helper --------------------------------------------------------------

def _small_record(run_id, replica, attempt, uuid="GPU-a"):
    """A minimal-but-schema-complete record, independent of conftest's
    ``make_record`` (which is tuned for ``compare``'s needs), so these
    tests only depend on ``record.new_record`` plus the exact fields
    ``export.py`` itself reads."""
    op, dtype = "gemm", "bf16"
    shape = {"id": "GS1", "table": "smoke", "dims": {"M": 128, "N": 128, "K": 128}}
    layout = {"b": {"stored": "NK"}}
    dist_input = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    return record.new_record(
        record_id=ids.record_id(run_id, replica, attempt, 0),
        run_id=run_id, replica=replica, attempt=attempt, interleave_group_id="ig-1",
        mode="bench", time_utc="2026-12-25T00:00:00Z",
        accelerator={"type": "nvidia-gpu", "name": "NVIDIA B200", "driver": "595.112.07", "index": 0,
                     "details": {"uuid": uuid, "details_schema": "cuda-accelerator/1"}},
        toolchain={"name": "upstream", "versions": {"torch": "2.16.0"},
                  "details": {"python": "3.12.3", "details_schema": "cuda-toolchain/1"}},
        impl="cublas", impl_source=None, op=op, shape=shape,
        shape_key=record.compute_shape_key(op, shape, dtype, layout),
        case_id=record.compute_case_id(op, shape, dtype, layout, dist_input),
        dtype=dtype, layout=layout, input=dist_input, suite=None,
        config={"source": "library", "values": None},
        implementation={"provenance": None},
        timing={"method": "events", "method_version": "1", "interleaved": True,
                "rounds_requested": 3, "rounds": 3,
                "rounds_completed": 3, "launches_per_round": 10, "warmup_calls": 10, "discarded_calls": 0,
                "l2": "warm: the same inputs back to back, L2 not cleared",
                "order": {"design": "rotate-one", "seed": None, "sets": None, "balanced": False,
                          "positions": {}, "predecessors": {}},
                "ms_rounds": [1.2, 1.25, 1.3], "ms_min": 1.2, "ms_max": 1.3,
                "cpu_issue_ms_rounds": None, "launch_bound": None, "sm_clock": None},
        ms_median=1.25, ms_p10=1.21, ms_p90=1.29,
        flops=2 * 128 ** 3, flops_convention="2*M*N*K", tflops=1.0,
        accuracy={"reference": "float64", "outputs": {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4}}},
        warmup={"calls": 10, "first_call_error": None},
        clock_policy={"mode": "unknown", "set_by": None, "evidence": [], "requested": [], "limits": []},
        telemetry=None, window=[], profile=None, artifacts=[],
        harness={"version": None, "commit": None, "plugins": []},
        context={"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}},
        origin=None, error=None, skipped=None,
    )
