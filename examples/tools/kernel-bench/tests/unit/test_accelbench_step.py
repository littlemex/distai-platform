"""CPU-only unit tests for accelbench_step (RFC #169 section 14,
CONTRACT.md #1-#3). No GPU, no NVTX package required: the fallback path
(``nvtx_compat.NVTX_AVAILABLE`` is False in this CI environment) is what
every test below actually exercises for the step/phase classes; a
separate group of tests injects a fake ``nvtx`` module to exercise the
other branch without needing the real package installed.

Review finding 21: this file used to test accelbench_step's own,
provisional copy of the run-identity contract (``accelbench_step.ids``).
That module is gone; the contract is ``kernel_bench.ids`` now, imported
and re-tested here only insofar as ``accelbench_step`` adapts its return
shape (``kernel_bench/tests/unit/test_ids.py`` on the schema branch owns
testing ``kernel_bench.ids`` itself).
"""

import json
import os
import re
import types

import pytest

import accelbench_step
from accelbench_step import nvtx_compat
from accelbench_step.writer import StepFileWriter, read_clock_pair
from kernel_bench import ids as kb_ids
from kernel_bench import record as kb_record

ENV = {"ACCELBENCH_RUN_ID": "run-1", "ACCELBENCH_RUN_KIND": "workload",
       "ACCELBENCH_REPLICA": "7", "ACCELBENCH_ATTEMPT": "attempt-a", "RANK": "3"}


def _schema_type_ok(value, type_spec):
    types_ = type_spec if isinstance(type_spec, list) else [type_spec]
    checks = {"integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
              "string": lambda v: isinstance(v, str), "null": lambda v: v is None,
              "object": lambda v: isinstance(v, dict)}
    return any(checks[t](value) for t in types_)


def _check_against_def(obj, defn):
    if not isinstance(obj, dict):
        raise AssertionError("not an object")
    for key in defn.get("required", []):
        if key not in obj:
            raise AssertionError(f"missing required key {key!r}")
    if defn.get("additionalProperties") is False:
        extra = set(obj) - set(defn.get("properties", {}))
        if extra:
            raise AssertionError(f"keys not in schema: {extra}")
    for key, value in obj.items():
        prop = defn.get("properties", {}).get(key)
        if prop is None:
            continue
        if "const" in prop and value != prop["const"]:
            raise AssertionError(f"{key}: {value!r} != const {prop['const']!r}")
        if "type" in prop and not _schema_type_ok(value, prop["type"]):
            raise AssertionError(f"{key}: {value!r} does not match type {prop['type']!r}")
        if "pattern" in prop and value is not None and not re.fullmatch(prop["pattern"], value):
            raise AssertionError(f"{key}: {value!r} does not match pattern {prop['pattern']!r}")
        if "minimum" in prop and value is not None and value < prop["minimum"]:
            raise AssertionError(f"{key}: {value!r} < minimum {prop['minimum']!r}")


def _validate_step_file_line(obj, schema):
    """A minimal, hand-rolled check of ``obj`` against ``schema``'s own
    ``$defs`` (required/type/pattern/minimum/const/additionalProperties)
    -- not the ``jsonschema`` PyPI package, to keep this directory's
    stdlib-only policy (see ``writer.py``'s module docstring), but still
    reading the schema file itself rather than a hand copy of its rules,
    so a future schema edit is caught here too (review's second round,
    finding 13)."""
    errors = []
    for name, defn in schema["$defs"].items():
        try:
            _check_against_def(obj, defn)
            return
        except AssertionError as e:
            errors.append(f"{name}: {e}")
    raise AssertionError(f"{obj!r} matched no $defs entry of the schema: {'; '.join(errors)}")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    accelbench_step.close()
    accelbench_step._state["default_attempt"] = None
    yield
    accelbench_step.close()
    accelbench_step._state["default_attempt"] = None


def _lines(tmp_path, replica="7", attempt="attempt-a", rank="3"):
    path = tmp_path / "artifacts" / f"{replica}-{attempt}" / f"steps-rank{rank}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---- writer.py ----------------------------------------------------------

def test_read_clock_pair_brackets_realtime_with_monotonic():
    mono_before, realtime, uncertainty_ns = read_clock_pair()
    assert isinstance(mono_before, int) and isinstance(realtime, int)
    assert uncertainty_ns >= 0


def test_step_file_writer_writes_clock_pair_once(tmp_path):
    path = tmp_path / "steps-rank0.jsonl"
    w = StepFileWriter(str(path), "run-1", "0", "0", 0)
    w.write_interval(1, None, 100, 200)
    w.close()
    # A second writer over the same, now non-empty, file does not repeat it.
    w2 = StepFileWriter(str(path), "run-1", "0", "0", 0)
    w2.write_interval(2, None, 300, 400)
    w2.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["kind"] == "clock_pair"
    assert sum(1 for line in lines if line.get("kind") == "clock_pair") == 1
    assert [line["step"] for line in lines if line.get("kind") != "clock_pair"] == [1, 2]


def test_step_file_writer_interval_line_shape(tmp_path):
    path = tmp_path / "steps-rank0.jsonl"
    w = StepFileWriter(str(path), "run-1", "7", "a", 3)
    w.write_interval(5, "forward", 1000, 2000)
    w.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    line = lines[1]
    assert line == {
        "schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": "7", "attempt": "a",
        "rank": 3, "pid": line["pid"], "step": 5, "phase": "forward", "start_ns": 1000,
        "end_ns": 2000, "clock": "CLOCK_MONOTONIC",
    }


def test_step_file_writer_rejects_reopening_under_a_different_identity(tmp_path):
    # Review's second round, finding 11: unlike the "same identity" reuse
    # above (which must keep working), a second writer that disagrees on
    # run_id/replica/attempt/rank must not silently append its lines into
    # the file the first writer already started -- that is the "two runs
    # with the same IDs ... merge silently" failure the review names.
    path = tmp_path / "steps-rank0.jsonl"
    w = StepFileWriter(str(path), "run-1", "0", "0", 0)
    w.write_interval(1, None, 100, 200)
    w.close()
    with pytest.raises(ValueError, match="different identity|run-1"):
        StepFileWriter(str(path), "run-2", "0", "0", 0)


def test_step_file_writer_rejects_reopening_under_the_same_ids_but_a_different_pid(tmp_path, monkeypatch):
    # Review's third round, finding 9: the writer's own identity check
    # used to compare only (run_id, replica, attempt, rank), the same
    # four fields stepfiles.read_step_file also checks on every later
    # line -- but the reader checks a fifth, pid (review's second
    # round, finding 11), so a second, unrelated process sharing this
    # run's ids (for example two runs that both left ACCELBENCH_ATTEMPT
    # at its default) was let through *here* and only caught by the
    # reader once the whole run had finished and the file was already
    # mixed. The writer must refuse immediately, at construction time.
    path = tmp_path / "steps-rank0.jsonl"
    w = StepFileWriter(str(path), "run-1", "0", "0", 0)
    w.write_interval(1, None, 100, 200)
    w.close()
    monkeypatch.setattr(os, "getpid", lambda: w.pid + 1)
    with pytest.raises(ValueError, match="pid"):
        StepFileWriter(str(path), "run-1", "0", "0", 0)


def test_step_file_writer_pid_is_read_fresh_per_line(tmp_path, monkeypatch):
    # Review's second round, finding 11: a cached `self.pid` would stamp
    # every line with the pid that constructed the writer, even one
    # written by a different process sharing the object across a fork.
    path = tmp_path / "steps-rank0.jsonl"
    w = StepFileWriter(str(path), "run-1", "0", "0", 0)
    w.write_interval(1, None, 100, 200)
    monkeypatch.setattr(os, "getpid", lambda: w.pid + 1)
    w.write_interval(2, None, 200, 300)
    w.close()
    all_lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    lines = [line for line in all_lines if line.get("kind") != "clock_pair"]
    assert [line["pid"] for line in lines] == [w.pid, w.pid + 1]


# ---- step() / phase() ----------------------------------------------------

def test_step_writes_one_whole_step_line(tmp_path):
    with accelbench_step.step(5, environ=ENV):
        pass
    lines = _lines(tmp_path)
    assert len(lines) == 2  # clock_pair + the step interval
    rec = lines[1]
    assert rec["step"] == 5 and rec["phase"] is None
    # replica is an int here (review finding 15: kernel_bench.ids.env_run_identity
    # parses ACCELBENCH_REPLICA with _as_int, and the steps schema now agrees).
    assert rec["run_id"] == "run-1" and rec["replica"] == 7 and rec["attempt"] == "attempt-a"
    assert rec["rank"] == 3
    assert rec["start_ns"] <= rec["end_ns"]


def test_phase_nested_inside_step_inherits_the_step_number(tmp_path):
    with accelbench_step.step(9, environ=ENV):
        with accelbench_step.phase("forward", environ=ENV):
            pass
        with accelbench_step.phase("backward", environ=ENV):
            pass
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    by_phase = {line["phase"]: line for line in lines}
    assert by_phase["forward"]["step"] == 9
    assert by_phase["backward"]["step"] == 9
    assert by_phase[None]["step"] == 9  # the whole-step line, written last


def test_phase_without_enclosing_step_has_null_step(tmp_path):
    with accelbench_step.phase("rollout", environ=ENV):
        pass
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    assert lines[0]["step"] is None and lines[0]["phase"] == "rollout"


def test_real_writer_output_validates_against_the_steps_schema(tmp_path):
    # Review's second round, finding 13: schemas/steps-v1alpha1.json's
    # own "step" field was typed integer-only while still "required"
    # (the key must be present), which a schema validator correctly
    # reads as forbidding step: null too -- rejecting every line the
    # test right above this one writes. Exercise the clock_pair line, a
    # whole-step line, a phase nested inside a step, and a phase with no
    # enclosing step (the null case) against the schema file itself.
    # Read the same way kernel_bench.record._load_schema does (package
    # data, not a filesystem path built from __file__): the schema files
    # moved under kernel_bench/schemas/ precisely so they travel with the
    # package into a Docker image that copies only kernel_bench/, a
    # wheel, or a different working directory.
    schema = kb_record._load_schema("steps-v1alpha1.json")
    with accelbench_step.step(1, environ=ENV):
        with accelbench_step.phase("forward", environ=ENV):
            pass
    with accelbench_step.phase("rollout", environ=ENV):
        pass
    lines = _lines(tmp_path)
    assert len(lines) == 4  # clock_pair + whole-step + forward + rollout
    for line in lines:
        _validate_step_file_line(line, schema)


def test_phase_step_n_overrides_the_enclosing_step(tmp_path):
    with accelbench_step.step(1, environ=ENV):
        with accelbench_step.phase("forward", step_n=42, environ=ENV):
            pass
    lines = [line for line in _lines(tmp_path) if line.get("phase") == "forward"]
    assert lines[0]["step"] == 42


def test_phase_name_is_validated_at_construction():
    with pytest.raises(ValueError):
        accelbench_step.phase("Not-Valid")
    with pytest.raises(ValueError):
        accelbench_step.phase("123starts-with-digit")


def test_phase_name_with_a_trailing_newline_is_rejected():
    # Review finding 19: `$`-anchored `match()` lets a trailing newline
    # through ("forward\n" wrongly passed); `fullmatch()` does not.
    with pytest.raises(ValueError):
        accelbench_step.phase("forward\n")


def test_step_as_decorator_resolves_a_changing_callable_per_call(tmp_path):
    state = {"n": 0}

    @accelbench_step.step(lambda: state["n"], environ=ENV)
    def training_step():
        pass

    state["n"] = 0
    training_step()
    state["n"] = 1
    training_step()
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    assert [line["step"] for line in lines] == [0, 1]


def test_phase_as_decorator(tmp_path):
    @accelbench_step.phase("forward", environ=ENV)
    def forward_pass():
        pass

    forward_pass()
    forward_pass()
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    assert [line["phase"] for line in lines] == ["forward", "forward"]


def test_decorated_step_does_not_share_state_across_recursive_calls(tmp_path):
    # Review finding 20: `ContextDecorator._recreate_cm()` returns `self`
    # by default, so a recursive call through the same decorated function
    # would otherwise clobber the outer call's `_start_ns`/`_cm`/`_token`
    # (and, on the way out, re-enter an already-exited NVTX range / reset
    # an already-reset ContextVar token twice).
    depth = {"n": 0}

    @accelbench_step.step(lambda: depth["n"], environ=ENV)
    def recursive(remaining):
        if remaining > 0:
            depth["n"] += 1
            recursive(remaining - 1)

    recursive(2)
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    # Each level wrote its own line (the innermost call exits first), and
    # none raised from double-resetting a ContextVar token or re-entering
    # a closed NVTX range.
    assert sorted(line["step"] for line in lines) == [0, 1, 2]


def test_step_requires_run_id():
    with pytest.raises(kb_ids.RunIdentityError):
        with accelbench_step.step(0, environ={}):
            pass


def test_step_rejects_a_bad_run_id():
    with pytest.raises(kb_ids.RunIdentityError):
        with accelbench_step.step(0, environ={"ACCELBENCH_RUN_ID": "-bad-"}):
            pass


def test_missing_run_id_is_raised_from_enter_not_after_the_body(tmp_path):
    # Review's second round, minor finding (a): resolving the writer only
    # in __exit__ meant a body that raised its own exception while
    # ACCELBENCH_RUN_ID was unset had that exception silently replaced by
    # RunIdentityError the moment __exit__ tried to write the interval
    # line -- every error inside any step()/phase() block in a
    # misconfigured process looked like a missing env var, never like
    # whatever the body actually raised. With the writer resolved in
    # __enter__, the identity error happens before the body ever runs, so
    # the body's own exception is never reached (and never masked) and
    # the entry-time error is exactly RunIdentityError, not anything else.
    with pytest.raises(kb_ids.RunIdentityError):
        with accelbench_step.step(0, environ={}):
            raise TypeError("would have been swallowed")
    with pytest.raises(kb_ids.RunIdentityError):
        with accelbench_step.phase("forward", environ={}):
            raise TypeError("would have been swallowed")


def test_a_forked_child_reusing_the_writer_fails_loudly(tmp_path, monkeypatch):
    # Review's second round, finding 11: a forked child shares this
    # module's `_state`, including the parent's already-open writer
    # object, by value -- simulated here (real `os.fork()` is not
    # exercised in a unit test) by advancing `os.getpid()` after the
    # first step() already opened the writer under the "parent" pid.
    real_getpid = os.getpid
    with accelbench_step.step(1, environ=ENV):
        pass
    monkeypatch.setattr(accelbench_step.os, "getpid", lambda: real_getpid() + 1)
    with pytest.raises(RuntimeError, match="forked child"):
        with accelbench_step.step(2, environ=ENV):
            pass


def test_two_runs_sharing_an_attempt_do_not_merge_silently(tmp_path):
    # Review's second round, finding 11's other failing input: two
    # unrelated runs that both leave (or both set) the same
    # ACCELBENCH_ATTEMPT collide on one step file path; the second
    # writer's own identity must be checked against whatever is already
    # on disk before it appends a line under a different one.
    env_a = {**ENV, "ACCELBENCH_RUN_ID": "run-a"}
    env_b = {**ENV, "ACCELBENCH_RUN_ID": "run-b"}
    with accelbench_step.step(1, environ=env_a):
        pass
    accelbench_step.close()
    with pytest.raises(ValueError, match="different identity|run-a"):
        with accelbench_step.step(1, environ=env_b):
            pass


def test_attempt_defaults_to_a_random_id_cached_for_the_process(tmp_path):
    # Review finding 9: a fixed default ("0") let two unrelated runs with
    # no ACCELBENCH_ATTEMPT set collide on one step file path. The
    # default must be random, but also *stable* within one process: a
    # fresh random string on every single step/phase write would reopen
    # (and rename) the step file on every write.
    env = {k: v for k, v in ENV.items() if k != "ACCELBENCH_ATTEMPT"}
    with accelbench_step.step(1, environ=env):
        pass
    with accelbench_step.step(2, environ=env):
        pass
    artifacts = (tmp_path / "artifacts").iterdir()
    dirnames = [p.name for p in artifacts]
    assert len(dirnames) == 1  # one attempt directory, not two
    replica, attempt = dirnames[0].split("-", 1)
    assert replica == "7"
    assert attempt.startswith("a") and len(attempt) > 1


def test_attempt_random_default_differs_across_processes():
    # Simulated by resetting the process-cached default in between, the
    # same way two real separate processes would each roll their own.
    first = accelbench_step._default_attempt()
    accelbench_step._state["default_attempt"] = None
    second = accelbench_step._default_attempt()
    assert first != second


def test_step_file_still_written_without_nvtx(tmp_path, monkeypatch):
    # The fallback this issue's acceptance criteria require: writing the
    # step file does not depend on NVTX being importable.
    monkeypatch.setattr(nvtx_compat, "_nvtx", None)
    with accelbench_step.step(1, environ=ENV):
        with accelbench_step.phase("decode", environ=ENV):
            pass
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    assert {line["phase"] for line in lines} == {"decode", None}


def test_a_typeerror_raised_inside_the_body_propagates(tmp_path, monkeypatch):
    # Review finding 7: a TypeError raised by the caller's own code inside
    # `with step(...):`/`with phase(...):` must propagate unchanged, not
    # be mistaken for "this NVTX binding does not accept payload=" and
    # re-entered (which previously raised RuntimeError: generator didn't
    # stop after throw(), swallowing the real error and skipping cleanup).
    class _FakeAnnotate:
        def __init__(self, message=None, domain=None, payload=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with pytest.raises(TypeError, match="boom"):
        with accelbench_step.step(1, environ=ENV):
            raise TypeError("boom")
    # Cleanup still ran: the step file line for step 1 was written despite
    # the exception (ContextVar reset and the writer call both happen in
    # __exit__ before the exception is allowed to propagate).
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    assert lines and lines[0]["step"] == 1


# ---- nvtx_compat.py: both the no-op and the real-binding path --------------

def test_annotate_is_a_noop_when_nvtx_unavailable(monkeypatch):
    monkeypatch.setattr(nvtx_compat, "_nvtx", None)
    with nvtx_compat.annotate("accelbench.step", "step", payload=1):
        pass  # must not raise


class _FakeAnnotate:
    """Simulates the ``nvtx`` package's ``annotate`` for a binding that
    accepts a ``payload=`` keyword."""
    calls = []

    def __init__(self, message=None, domain=None, payload=None):
        _FakeAnnotate.calls.append({"message": message, "domain": domain, "payload": payload})

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_annotate_passes_the_payload_through(monkeypatch):
    _FakeAnnotate.calls.clear()
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with nvtx_compat.annotate("accelbench.step", "step", payload=3):
        pass
    assert _FakeAnnotate.calls == [{"message": "step", "domain": "accelbench.step", "payload": 3}]


def test_annotate_without_payload_passes_none_through(monkeypatch):
    # Review's third round, finding 15: nvtx_compat no longer branches on
    # whether a payload was given (that used to pick between a direct
    # call and the now-deleted fallback wrapper) -- both calls go through
    # the same, single code path, with `payload=None` the default.
    _FakeAnnotate.calls.clear()
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with nvtx_compat.annotate("accelbench.phase.forward", "forward"):
        pass
    assert _FakeAnnotate.calls == [{"message": "forward", "domain": "accelbench.phase.forward", "payload": None}]


def test_annotate_does_not_catch_a_typeerror_raised_inside_the_with_body(monkeypatch):
    # Review finding 7: entering the range and running the caller's own
    # `with` body must never share one try/except -- a TypeError raised
    # by the caller's own code must propagate unchanged.
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with pytest.raises(TypeError, match="from the caller"):
        with nvtx_compat.annotate("accelbench.step", "step", payload=1):
            raise TypeError("from the caller")


# ---- step/phase message and payload wiring (review finding 10) ------------

def test_step_nvtx_message_is_constant_and_the_step_number_is_the_payload(tmp_path, monkeypatch):
    _FakeAnnotate.calls.clear()
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with accelbench_step.step(5, environ=ENV):
        pass
    with accelbench_step.step(6, environ=ENV):
        pass
    messages = [call["message"] for call in _FakeAnnotate.calls]
    payloads = [call["payload"] for call in _FakeAnnotate.calls]
    assert messages == ["step", "step"]  # by-name aggregation is not broken by the step number
    assert payloads == [5, 6]


def test_phase_nvtx_payload_carries_its_own_step_number(tmp_path, monkeypatch):
    _FakeAnnotate.calls.clear()
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with accelbench_step.step(3, environ=ENV):
        with accelbench_step.phase("forward", environ=ENV):
            pass
    phase_calls = [call for call in _FakeAnnotate.calls if call["domain"] == "accelbench.phase.forward"]
    assert phase_calls == [{"message": "forward", "domain": "accelbench.phase.forward", "payload": 3}]
