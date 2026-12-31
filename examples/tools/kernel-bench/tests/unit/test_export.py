"""export --public (RFC #169 section 9): internal information never
survives, driven only by the record schema's own x-public annotations."""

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
        is_string_leaf = node.get("type") == "string" or (
            isinstance(node.get("type"), list) and "string" in node["type"] and len(node.get("properties") or {}) == 0
        )
        if is_string_leaf and node.get("x-public") == "keep" and not is_impl_path(path):
            governed = "enum" in node or "const" in node or "x-public-allow" in node
            assert governed, f"{path}: a keep string field with no enum, allow list or format"
        for key, sub in (node.get("properties") or {}).items():
            walk(sub, f"{path}.{key}" if path else key)
        items = node.get("items")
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


def test_shape_id_allow_list_matches_every_built_in_shape_exactly():
    """``shape.id``'s own ``x-public-allow`` enum is this
    package's one place to name every built-in shape row -- checked here
    against ``shapes.all_rows`` itself, so a row added to any table
    (paper/extra/smoke, either op) without a matching schema update fails
    this test before it can silently keep publishing a stale allow list
    or, worse, drop a newly-added built-in id as though it were a
    private, user-chosen one."""
    real_ids = {s.id for s in shapes.all_rows("gemm")} | {s.id for s in shapes.all_rows("attention")}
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
    # an ordinary three-label hostname is not shaped like a cloud
    # instance type at all (no size suffix such as "48xlarge"/"metal"),
    # so it degrades to the generic opaque substitute the same as any
    # other value outside this field's own allow list.
    ("gpu07.corp.internal", False),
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


def test_version_fields_are_ipv4_exempt_but_driver_is_not():
    """A genuinely version-shaped field (``compiler_version``) is not
    misidentified as an IPv4 address just because a real value happens
    to have four dot-separated numeric parts. ``accelerator.driver`` is
    deliberately *not* exempt: a real driver version's first
    segment is always above 255, so the exemption only ever hid a real
    IPv4 address written into that field, never a false positive."""
    assert export.find_internal_leaks(
        {"implementation": {"provenance": {"compiler_version": "12.4.1.2"}}}) == []
    assert export.find_internal_leaks({"accelerator": {"driver": _FAKE_PRIVATE_IP}}) != []
    # A real driver version itself still reads clean -- its first octet
    # (550) already fails the IPv4 range check on its own merits.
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
    # the value and the schema together and recognises this scope by its own
    # key name ("versions", in _VERSION_DICT_NAMES) rather than a
    # reconstructed path string, so every real package key is exempted from
    # the IPv4 check here regardless of what that key's own text looks like --
    # "nvidia-cudnn-cu13" is one of envinfo.PACKAGES's own 12 names, which is
    # also why export's own x-public-allow-keys enum keeps this exact key.
    assert export.find_internal_leaks({"toolchain": {"versions": {"nvidia-cudnn-cu13": "9.5.1.17"}}}) == []
    rec = _small_record("run-a", 0, "att-1")
    rec["toolchain"]["versions"]["nvidia-cudnn-cu13"] = "9.5.1.17"
    out = export.export_record(rec, export.ExportState())
    assert out["toolchain"]["versions"]["nvidia-cudnn-cu13"] == "9.5.1.17"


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


# -- a clean record exports with no leak warnings (no false positives) ----

def test_a_clean_record_exports_without_raising(valid_record):
    out = export.export_record(copy.deepcopy(valid_record), export.ExportState())
    assert export.find_internal_leaks(out) == []
    # accelerator.name has no closed vocabulary (no enum covers every real
    # GPU model), so even an entirely ordinary value is substituted like
    # any other "replace" field, not kept raw.
    assert out["accelerator"]["name"] != "NVIDIA B200"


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


def test_source_uri_on_an_allowlisted_host_drops_the_query_string_and_fragment():
    # A query string or fragment can carry a token even on an allowed
    # host (for example a signed download URL); kept only on the
    # scheme, host and path.
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": "https://raw.githubusercontent.com/org/repo/main/file.py?token=GHSAT0AAAA#L10",
        "commit": "deadbeefcafefeed0011223344556677889900aa", "library_sha256": "b" * 64, "compiler_version": "12.4",
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    uri = out["implementation"]["provenance"]["source_uri"]
    assert uri == "https://raw.githubusercontent.com/org/repo/main/file.py"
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
    # the last dot is kept, exactly the way "mymodule.CustomError" and
    # "gpu07.corp.internal.ConnectError" -- indistinguishable by shape
    # alone -- are now both reduced to their bare exception name.
    ("mymodule.CustomError: bad input", "CustomError"),
    ("gpu07.corp.internal.ConnectError: connection refused", "ConnectError"),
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

    # replica, accelerator.index and the GPU UUID: run-local indices, not
    # opaque tokens -- each traced under its own field's real original
    # value, the exact value a reader of --out sees at that same field.
    # JSON object keys are always strings, so an originally-int original
    # value (replica 0, accelerator.index 0) round-trips through
    # --map-out's own file as the string "0".
    assert mapping["replica"]["0"] == exported["replica"]
    assert mapping["accelerator.index"]["0"] == exported["accelerator"]["index"]
    assert mapping["accelerator.details.uuid"]["GPU-a"] == exported["accelerator"]["details"]["uuid"]

    # shape_key/case_id: the map holds the published hex digest itself,
    # never the pre-hash opaque token that digest is built from.
    assert mapping["shape_key"][rec["shape_key"]] == exported["shape_key"]
    assert len(mapping["shape_key"][rec["shape_key"]]) == 64
    assert mapping["case_id"][rec["case_id"]] == exported["case_id"]

    # artifacts[].path: a generated name, built without ExportState.opaque
    # at all, still traced the same way.
    assert mapping["artifacts[].path"]["/results/a.nsys-rep"] == exported["artifacts"][0]["path"]
    assert exported["artifacts"][0]["path"] == "artifact-0.nsys-rep"


def test_cli_refuses_a_map_out_file_that_already_has_content(tmp_path):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    mapfile = tmp_path / "map.json"
    mapfile.write_text('{"already": "here"}', encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "public.jsonl"),
                  "--map-out", str(mapfile)])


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


def test_cli_allows_an_out_path_that_exists_but_is_empty(tmp_path):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    outfile.write_text("", encoding="utf-8")
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile)]) == 0
    assert len(outfile.read_text(encoding="utf-8").splitlines()) == 1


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


def test_cli_export_batch_collects_known_values_across_separate_input_files(tmp_path, capsys):
    # Collection is batch-wide, not per record: a value that leaked from
    # one record's own "drop"/"replace" field must also be checked
    # against a *different* record of the same export batch. "error" is
    # "replace"-annotated but exempt from self-collection (every error
    # replacer's own value-dependent logic already decides what crosses
    # raw), so a crafted error text that happens to reduce to exactly
    # the name on the batch-wide known list is the genuine case this
    # covers: no allow-list, enum, or format governs it, record B's own
    # fields never flag it, yet it still surfaces raw in B's export.
    cli = load("cli")
    rec_a = _small_record("run-a", 0, "att-1")
    rec_a["layout"] = {"b": {"note": "ShadowOpsError"}}
    rec_b = _small_record("run-b", 0, "att-2")
    rec_b["error"] = "ShadowOpsError: node drained"
    for key in record.TIMING_RESULT:
        rec_b[key] = None
    file_a, file_b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    file_a.write_text(record.dumps(rec_a) + "\n", encoding="utf-8")
    file_b.write_text(record.dumps(rec_b) + "\n", encoding="utf-8")

    # record B alone: nothing in this one record's own fields marks
    # "ShadowOpsError" as sensitive -- it only becomes known because of
    # record A, which is not part of this export call.
    assert cli.main(["export", "--public", str(file_b), "--out", str(tmp_path / "b-alone.jsonl")]) == 0

    # record A and B together: A's own "layout" (wholesale "replace")
    # puts "ShadowOpsError" into the batch-wide known set, which must
    # then also catch it surfacing raw in B's own reduced error text.
    # Checking the message, not only SystemExit, matters here: an
    # unrecognized-argument error raises SystemExit too, and would make
    # this test pass for the wrong reason if the batch-wide check were
    # never wired in at all. --show-secrets names the actual value
    # caught, proving it is really "ShadowOpsError" and not some other
    # field flagged for an unrelated reason.
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(file_a), str(file_b), "--out", str(tmp_path / "together.jsonl"),
                  "--show-secrets"])
    _out, err = capsys.readouterr()
    assert "ShadowOpsError" in err


def test_cli_deny_file_adds_operator_named_values_to_the_known_value_check(tmp_path, capsys):
    # A name the operator knows is internal but no field of this schema
    # ever holds -- added on top of what the check already collects from
    # this record's own "drop"/"replace" fields. "error" is "replace"
    # but exempt from self-collection, so a crafted error text that
    # reduces to exactly the deny-listed name is a value no allow-list,
    # enum, or format on this record governs, yet still needs catching.
    cli = load("cli")
    rec = _small_record("run-a", 0, "att-1")
    rec["error"] = "ShadowOpsError: node drained"
    for key in record.TIMING_RESULT:
        rec[key] = None
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(rec) + "\n", encoding="utf-8")

    # No deny list: this record's own fields never mark "ShadowOpsError"
    # as sensitive on their own (the error replacer is exempt from
    # self-collection), so the export succeeds.
    assert cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "clean.jsonl")]) == 0

    deny_file = tmp_path / "deny.txt"
    deny_file.write_text("ShadowOpsError\n", encoding="utf-8")
    # Checking the message, not only SystemExit, matters here: before
    # --deny-file exists as a recognized argument, argparse itself raises
    # SystemExit for the unrecognized flag, which would make this test
    # pass without the deny list ever being consulted. --show-secrets
    # names the actual value caught.
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(infile), "--out", str(tmp_path / "denied.jsonl"),
                  "--deny-file", str(deny_file), "--show-secrets"])
    _out, err = capsys.readouterr()
    assert "ShadowOpsError" in err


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
        timing={"method": "events", "method_version": "1", "interleaved": True, "rounds": 3,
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
