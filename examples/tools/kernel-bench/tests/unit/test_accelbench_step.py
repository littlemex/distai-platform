"""CPU-only unit tests for accelbench_step (RFC #169 section 14,
CONTRACT.md #1-#3). No GPU, no NVTX package required: the fallback path
(``nvtx_compat.NVTX_AVAILABLE`` is False in this CI environment) is what
every test below actually exercises for the step/phase classes; a
separate group of tests injects a fake ``nvtx`` module to exercise the
other branch without needing the real package installed.
"""

import json
import types

import pytest

import accelbench_step
from accelbench_step import ids, nvtx_compat
from accelbench_step.writer import StepFileWriter, read_clock_pair

ENV = {"ACCELBENCH_RUN_ID": "run-1", "ACCELBENCH_RUN_KIND": "workload",
       "ACCELBENCH_REPLICA": "7", "ACCELBENCH_ATTEMPT": "attempt-a", "RANK": "3"}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    accelbench_step.close()
    yield
    accelbench_step.close()


def _lines(tmp_path, replica="7", attempt="attempt-a", rank="3"):
    path = tmp_path / "artifacts" / f"{replica}-{attempt}" / f"steps-rank{rank}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---- ids.py -----------------------------------------------------------

def test_validate_run_id_accepts_pod_label_safe_strings():
    assert ids.validate_run_id("abc")
    assert ids.validate_run_id("a-b_c.d9")
    assert ids.validate_run_id("a" * 63)


@pytest.mark.parametrize("bad", ["", "-abc", "abc-", "a" * 64, "has space", "under_score_end_", None, 5])
def test_validate_run_id_rejects_the_rest(bad):
    assert not ids.validate_run_id(bad)


def test_env_run_identity_defaults_off_cluster():
    identity = ids.env_run_identity({})
    assert identity == {"run_id": None, "run_kind": None, "replica": "0", "attempt": "0", "rank": 0}


def test_env_run_identity_reads_every_variable():
    identity = ids.env_run_identity(ENV)
    assert identity == {"run_id": "run-1", "run_kind": "workload", "replica": "7",
                         "attempt": "attempt-a", "rank": 3}


def test_env_run_identity_rejects_bad_run_id():
    with pytest.raises(ids.InvalidRunIdentity):
        ids.env_run_identity({"ACCELBENCH_RUN_ID": "-bad-"})


def test_env_run_identity_rejects_bad_run_kind():
    with pytest.raises(ids.InvalidRunIdentity):
        ids.env_run_identity({"ACCELBENCH_RUN_KIND": "not-a-kind"})


def test_env_run_identity_rejects_non_integer_rank():
    with pytest.raises(ids.InvalidRunIdentity):
        ids.env_run_identity({"RANK": "not-a-number"})


def test_ids_is_an_adapter_over_kernel_bench_ids_not_a_second_copy():
    """Regression test for REPORT.md's PROVISIONAL decision 1: this module
    is a thin adapter over the schema worker's ``kernel_bench.ids`` (now
    merged in), not a second, independent implementation of the same
    contract. The class aliased as ``InvalidRunIdentity`` must be
    ``kernel_bench.ids``'s own exception class (so an error raised inside
    ``kernel_bench.ids``, for example by its own ``validate_run_id`` call
    on a bad ``ACCELBENCH_ATTEMPT``, is catchable by callers that only
    know this module's name for it), and this module's own
    ``validate_run_id`` predicate must agree with ``kernel_bench.ids``'s
    raising one on the same boundary case (not a second, independently
    maintained regex that could drift from it)."""
    from kernel_bench import ids as kernel_bench_ids

    assert ids.InvalidRunIdentity is kernel_bench_ids.RunIdentityError
    with pytest.raises(kernel_bench_ids.RunIdentityError):
        kernel_bench_ids.validate_run_id("under_score_end_")
    assert not ids.validate_run_id("under_score_end_")


def test_env_run_identity_rejects_bad_attempt():
    # kernel_bench.ids.env_run_identity validates ACCELBENCH_ATTEMPT the
    # same way as ACCELBENCH_RUN_ID; this adapter must not swallow that.
    with pytest.raises(ids.InvalidRunIdentity):
        ids.env_run_identity({"ACCELBENCH_ATTEMPT": "-bad-"})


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


# ---- step() / phase() ----------------------------------------------------

def test_step_writes_one_whole_step_line(tmp_path):
    with accelbench_step.step(5, environ=ENV):
        pass
    lines = _lines(tmp_path)
    assert len(lines) == 2  # clock_pair + the step interval
    rec = lines[1]
    assert rec["step"] == 5 and rec["phase"] is None
    assert rec["run_id"] == "run-1" and rec["replica"] == "7" and rec["attempt"] == "attempt-a"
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


def test_step_requires_run_id():
    with pytest.raises(ids.InvalidRunIdentity):
        with accelbench_step.step(0, environ={}):
            pass


def test_step_file_still_written_without_nvtx(tmp_path, monkeypatch):
    # The fallback this issue's acceptance criteria require: writing the
    # step file does not depend on NVTX being importable.
    monkeypatch.setattr(nvtx_compat, "_nvtx", None)
    with accelbench_step.step(1, environ=ENV):
        with accelbench_step.phase("decode", environ=ENV):
            pass
    lines = [line for line in _lines(tmp_path) if line.get("kind") != "clock_pair"]
    assert {line["phase"] for line in lines} == {"decode", None}


# ---- nvtx_compat.py: both the no-op and the real-binding path --------------

def test_annotate_is_a_noop_when_nvtx_unavailable(monkeypatch):
    monkeypatch.setattr(nvtx_compat, "_nvtx", None)
    with nvtx_compat.annotate("accelbench.step", "step 1", payload=1):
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


class _FakeAnnotateNoPayload:
    """Simulates an older ``nvtx`` binding whose ``annotate`` raises
    ``TypeError`` on an unknown ``payload=`` keyword."""
    calls = []

    def __init__(self, message=None, domain=None, payload=None):
        if payload is not None:
            raise TypeError("annotate() got an unexpected keyword argument 'payload'")
        _FakeAnnotateNoPayload.calls.append(message)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_annotate_passes_the_payload_through_when_supported(monkeypatch):
    _FakeAnnotate.calls.clear()
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with nvtx_compat.annotate("accelbench.step", "step 3", payload=3):
        pass
    assert _FakeAnnotate.calls == [{"message": "step 3", "domain": "accelbench.step", "payload": 3}]


def test_annotate_falls_back_to_the_message_when_payload_unsupported(monkeypatch):
    _FakeAnnotateNoPayload.calls.clear()
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotateNoPayload))
    with nvtx_compat.annotate("accelbench.step", "step 3", payload=3):
        pass
    assert _FakeAnnotateNoPayload.calls == ["step 3 payload=3"]


def test_annotate_without_payload_does_not_use_the_fallback_wrapper(monkeypatch):
    _FakeAnnotate.calls.clear()
    monkeypatch.setattr(nvtx_compat, "_nvtx", types.SimpleNamespace(annotate=_FakeAnnotate))
    with nvtx_compat.annotate("accelbench.phase.forward", "forward"):
        pass
    assert _FakeAnnotate.calls == [{"message": "forward", "domain": "accelbench.phase.forward", "payload": None}]
