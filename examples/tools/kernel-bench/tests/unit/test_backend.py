"""The backend registry (RFC #169 sections 1 and 3): built-in lookup,
entry-point discovery, and rejecting a misconfigured plug-in."""

import importlib.metadata
from types import SimpleNamespace

import pytest

from conftest import load

backend = load("backend")


def test_get_backend_resolves_the_built_in_cuda_backend():
    back = backend.get_backend("cuda")
    assert isinstance(back, backend.Backend)
    assert back.name == "cuda"


def test_an_unknown_name_is_not_found_anywhere():
    with pytest.raises(backend.BackendNotFound):
        backend.get_backend("no-such-backend")


class FakeEntryPoint:
    def __init__(self, name, target):
        self.name = name
        self._target = target

    def load(self):
        return self._target


def _patch_entry_points(monkeypatch, *eps):
    def fake_entry_points(group=None):
        assert group == backend.ENTRY_POINT_GROUP
        return [ep for ep in eps if True]

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)


def test_an_entry_point_registered_backend_is_found(monkeypatch):
    fake = backend.Backend(
        name="fake", device=lambda: None, accelerator_info=lambda i: {}, toolchain_info=lambda: {},
        capability=lambda i: None, implementations_for=lambda op: [], by_name=lambda op, n: None,
        make_case=lambda *a: None, timer=lambda m: None, timer_methods=(), accuracy_check=lambda op: None,
    )
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", fake))
    assert backend.get_backend("fake") is fake


def test_an_entry_point_with_the_wrong_name_on_the_object_is_not_found(monkeypatch):
    # A plug-in registered under one entry-point name but whose own
    # Backend.name disagrees is a configuration error, not something to
    # silently rename on the caller's behalf.
    mismatched = backend.Backend(
        name="other", device=lambda: None, accelerator_info=lambda i: {}, toolchain_info=lambda: {},
        capability=lambda i: None, implementations_for=lambda op: [], by_name=lambda op, n: None,
        make_case=lambda *a: None, timer=lambda m: None, timer_methods=(), accuracy_check=lambda op: None,
    )
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", mismatched))
    with pytest.raises(backend.BackendNotFound):
        backend.get_backend("fake")


def test_an_entry_point_that_does_not_load_a_backend_is_not_found(monkeypatch):
    _patch_entry_points(monkeypatch, FakeEntryPoint("fake", SimpleNamespace(name="fake")))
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
