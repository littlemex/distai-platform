"""The backend plug-in protocol and registry (RFC #169 sections 1 and 3):
built-in lookup, entry-point discovery, rejecting a misconfigured or
broken plug-in (review finding 19, round 2), and the generic
accelerator/toolchain reshaping every backend calls with its own schema
tag (review finding 11, round 2)."""

import importlib.metadata

import pytest

from conftest import load

backend = load("backend")


def _minimal_backend(**overrides):
    """A ``Backend`` with just enough to construct (every required field
    filled with something that raises or returns nothing useful): tests
    that care about one field pass it as an override."""
    kwargs = dict(
        name="fake",
        device=lambda: None,
        accelerator_record=lambda index=0: {},
        toolchain_record=lambda: {},
        capability=lambda index=0: None,
        clock_policy=backend.default_clock_policy,
        implementations_for=lambda op: [],
        by_name=lambda op, n: None,
        make_case=lambda *a, **k: None,
        timer=lambda m: None,
        timer_methods=(),
        accuracy_check=lambda op: None,
    )
    kwargs.update(overrides)
    return backend.Backend(**kwargs)


def test_get_backend_resolves_the_built_in_cuda_backend():
    back = backend.get_backend("cuda")
    assert isinstance(back, backend.Backend)
    assert back.name == "cuda"


def test_an_unknown_name_is_not_found_anywhere():
    with pytest.raises(backend.BackendNotFound):
        backend.get_backend("no-such-backend")


class FakeEntryPoint:
    def __init__(self, name, target=None, value="fake:fake", error=None):
        self.name = name
        self.value = value
        self._target = target
        self._error = error

    def load(self):
        if self._error is not None:
            raise self._error
        return self._target


def _patch_entry_points(monkeypatch, *eps):
    def fake_entry_points(group=None):
        assert group == backend.ENTRY_POINT_GROUP
        return list(eps)

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)


def test_an_entry_point_registered_backend_is_found(monkeypatch):
    fake = _minimal_backend(name="fake")
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", fake))
    assert backend.get_backend("fake") is fake


def test_an_entry_point_with_the_wrong_name_on_the_object_is_not_found(monkeypatch):
    # A plug-in registered under one entry-point name but whose own
    # Backend.name disagrees is a configuration error, not something to
    # silently rename on the caller's behalf.
    mismatched = _minimal_backend(name="other")
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", mismatched))
    with pytest.raises(backend.BackendNotFound):
        backend.get_backend("fake")


def test_an_entry_point_that_does_not_load_a_backend_is_not_found(monkeypatch):
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", object()))
    with pytest.raises(backend.BackendNotFound):
        backend.get_backend("fake")


def test_entry_points_are_not_consulted_for_the_built_in_name(monkeypatch):
    # cuda is resolved through the built-in table; an entry point named
    # "cuda" (however broken) must never even be asked.
    def boom(group=None):
        raise AssertionError("entry_points() must not be called for a built-in name")

    monkeypatch.setattr(importlib.metadata, "entry_points", boom)
    back = backend.get_backend("cuda")
    assert back.name == "cuda"


def test_a_broken_plugins_load_raises_backendnotfound_not_a_traceback(monkeypatch):
    # Review finding 19, round 2: an entry point whose load() itself
    # raises (a missing dependency, a syntax error in the plug-in module)
    # used to propagate that raw exception straight out of get_backend,
    # which the CLI had no special handling for -- a user running
    # --backend of a broken third-party plug-in got a traceback instead of
    # a clear "this backend is not usable" message.
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", error=ImportError("no module named fake_backend")))
    with pytest.raises(backend.BackendNotFound, match="failed to load"):
        backend.get_backend("fake")


def test_two_entry_points_claiming_the_same_name_are_rejected(monkeypatch):
    # Review finding 19, round 2: two packages registering a backend under
    # the same name is a configuration error the caller must see, not an
    # arbitrary pick of whichever one the loader happened to return first.
    one = _minimal_backend(name="fake")
    two = _minimal_backend(name="fake")
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", one, value="pkg_one:backend"),
                        FakeEntryPoint("fake", two, value="pkg_two:backend"))
    with pytest.raises(backend.BackendNotFound, match="2 entry points"):
        backend.get_backend("fake")


# -- shape_accelerator / shape_toolchain (review finding 11, round 2: the
# engine itself no longer reshapes a backend's flat info dict or carries a
# CUDA-shaped default for it; every backend calls these two functions with
# its own schema tag) --

def test_shape_accelerator_requires_a_non_empty_details_schema():
    with pytest.raises(ValueError, match="details_schema"):
        backend.shape_accelerator({"type": "fake", "name": "x"}, "")
    with pytest.raises(ValueError, match="details_schema"):
        backend.shape_accelerator({"type": "fake", "name": "x"}, None)


def test_shape_accelerator_moves_everything_but_common_fields_into_details():
    flat = {"type": "nvidia-gpu", "name": "fake", "driver": "0", "index": 0, "uuid": "GPU-a",
           "memory_bytes": 1024}
    shaped = backend.shape_accelerator(flat, "fake-accelerator/1")
    assert shaped["type"] == "nvidia-gpu" and shaped["name"] == "fake" and shaped["index"] == 0
    assert shaped["details"]["uuid"] == "GPU-a" and shaped["details"]["memory_bytes"] == 1024
    assert shaped["details"]["details_schema"] == "fake-accelerator/1"
    assert "uuid" not in shaped and "memory_bytes" not in shaped


def test_shape_accelerator_keeps_the_index_field_through_unchanged():
    # Review finding 18 (round 1): accelerator.index is read through
    # unchanged, whatever index the backend itself reported.
    flat = {"type": "nvidia-gpu", "name": "fake", "driver": "0", "index": 0, "uuid": "GPU-a"}
    assert backend.shape_accelerator(flat, "fake-accelerator/1")["index"] == 0


def test_shape_accelerator_is_idempotent_on_an_already_shaped_dict():
    already = {"type": "nvidia-gpu", "name": "fake", "driver": "0", "index": 0, "details": {"uuid": "GPU-a"}}
    shaped = backend.shape_accelerator(already, "fake-accelerator/1")
    assert shaped["details"]["uuid"] == "GPU-a"
    assert shaped["details"]["details_schema"] == "fake-accelerator/1"
    # A details_schema the caller already set of its own is never
    # overwritten by the one passed in here.
    tagged = {**already, "details": {**already["details"], "details_schema": "already-tagged/1"}}
    assert backend.shape_accelerator(tagged, "fake-accelerator/1")["details"]["details_schema"] == "already-tagged/1"


def test_shape_toolchain_requires_a_non_empty_details_schema():
    with pytest.raises(ValueError, match="details_schema"):
        backend.shape_toolchain({"name": "upstream"}, "")


def test_shape_toolchain_puts_version_keys_into_versions_not_details():
    # Review finding 9 (round 1): every package version the core's own
    # comparisons key or warn on belongs in toolchain.versions, where the
    # comparison can see it, not toolchain.details.
    flat = {"name": "upstream", "python": "3.12.3", "packages": {"torch": "2.16.0"},
           "torch_cuda": "12.6", "cudnn": 90300, "triton_distributions": {}}
    tc = backend.shape_toolchain(flat, "fake-toolchain/1", version_keys=("python", "torch_cuda", "cudnn"))
    assert tc["versions"] == {"torch": "2.16.0", "python": "3.12.3", "torch_cuda": "12.6", "cudnn": 90300}
    assert "python" not in tc["details"] and "torch_cuda" not in tc["details"] and "cudnn" not in tc["details"]
    assert tc["details"]["details_schema"] == "fake-toolchain/1"
    assert tc["details"]["triton_distributions"] == {}


def test_shape_toolchain_is_idempotent_on_an_already_shaped_dict():
    already = {"name": "upstream", "versions": {"torch": "2.16.0"}, "details": {"python": "3.12.3"}}
    shaped = backend.shape_toolchain(already, "fake-toolchain/1")
    assert shaped["versions"] == {"torch": "2.16.0"}
    assert shaped["details"]["python"] == "3.12.3"
    assert shaped["details"]["details_schema"] == "fake-toolchain/1"


def test_default_clock_policy_starts_unknown_with_no_limits():
    policy = backend.default_clock_policy({"type": "fake", "name": "x"})
    assert policy["mode"] == "unknown" and policy["set_by"] is None
    assert policy["limits"] == [] and policy["requested"] == []
    assert policy["evidence"]


def test_a_backend_with_no_accuracy_check_at_all_is_rejected_at_construction():
    """Review finding 7, round 2 (second strict round): accuracy_check's
    own ``= None`` dataclass default used to be a trap, not a legitimate
    value -- a backend that simply omitted the field built successfully
    and only crashed later, deep inside run_case, calling None(op) the
    first time any case asked for an accuracy check. A backend with no
    check for any op must still name a callable that says so."""
    with pytest.raises(TypeError, match="accuracy_check"):
        _minimal_backend(accuracy_check=None)


def test_a_default_timer_not_in_timer_methods_is_rejected_at_construction():
    # Review finding 7, round 2: an empty (or otherwise wrong)
    # default_timer used to be accepted silently all the way through
    # cli.py's own validation, reaching ctx.backend.timer("") only deep
    # inside run_case.
    with pytest.raises(ValueError, match="default_timer"):
        _minimal_backend(timer_methods=("events",), default_timer="")
    with pytest.raises(ValueError, match="default_timer"):
        _minimal_backend(timer_methods=("events",), default_timer="do_bench")


def test_a_backend_with_no_timer_methods_at_all_may_still_leave_default_timer_empty():
    # A genuinely timer-less stub (every test-only backend_stub.py
    # default) is not the bug finding 7 describes; the check only
    # applies once there is something default_timer could fail to be a
    # member of.
    back = _minimal_backend(timer_methods=(), default_timer="")
    assert back.default_timer == ""


def test_calibrated_timers_not_in_timer_methods_is_rejected_at_construction():
    with pytest.raises(ValueError, match="calibrated_timers"):
        _minimal_backend(timer_methods=("events",), default_timer="events",
                          calibrated_timers=("do_bench",))
