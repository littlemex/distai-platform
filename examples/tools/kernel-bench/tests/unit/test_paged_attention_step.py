"""``accelbench_step/paged_attention.py`` (Issue #184, RFC #169 section
14): the per-engine-step query/KV length histogram hook, tested the same
way the rest of ``accelbench_step`` is -- no vllm, no torch, no GPU, only
plain duck-typed mappings and a tmp_path file."""

import json
import os

import pytest

import accelbench_step
from accelbench_step import paged_attention as pa

ENV = {"ACCELBENCH_RUN_ID": "run-1", "ACCELBENCH_REPLICA": "7", "ACCELBENCH_ATTEMPT": "attempt-a", "RANK": "3"}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    pa.close()
    accelbench_step.close()
    accelbench_step._state["default_attempt"] = None
    yield
    pa.close()
    accelbench_step.close()
    accelbench_step._state["default_attempt"] = None


def _lines(tmp_path, replica="7", attempt="attempt-a", rank="3"):
    path = tmp_path / "artifacts" / f"{replica}-{attempt}" / f"paged-attention-rank{rank}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---- sequence_lengths_from_scheduler_output -----------------------------

def test_sequence_lengths_reads_q_len_from_num_scheduled_tokens():
    num_sequences, q_lens, kv_lens = pa.sequence_lengths_from_scheduler_output(
        {"req-a": 5, "req-b": 1}, {})
    assert num_sequences == 2
    assert sorted(q_lens) == [1, 5]


def test_sequence_lengths_kv_len_is_computed_plus_new_tokens():
    num_sequences, q_lens, kv_lens = pa.sequence_lengths_from_scheduler_output(
        {"req-a": 1}, {"req-a": 32})
    assert (num_sequences, q_lens, kv_lens) == (1, [1], [33])


def test_sequence_lengths_missing_computed_tokens_entry_defaults_to_zero():
    # A request scheduled for the first time has no prior context at all.
    num_sequences, q_lens, kv_lens = pa.sequence_lengths_from_scheduler_output({"req-a": 5}, {})
    assert kv_lens == [5]


def test_sequence_lengths_preserves_request_order():
    num_scheduled = {"req-a": 5, "req-b": 1, "req-c": 1}
    computed = {"req-b": 17, "req-c": 40}
    num_sequences, q_lens, kv_lens = pa.sequence_lengths_from_scheduler_output(num_scheduled, computed)
    assert num_sequences == 3
    assert q_lens == [5, 1, 1]
    assert kv_lens == [5, 18, 41]


def test_sequence_lengths_empty_scheduler_output_is_zero_sequences():
    assert pa.sequence_lengths_from_scheduler_output({}, {}) == (0, [], [])


# ---- PagedAttentionStepWriter --------------------------------------------

def test_writer_creates_parent_directories(tmp_path):
    path = tmp_path / "deep" / "nested" / "paged-attention-rank0.jsonl"
    w = pa.PagedAttentionStepWriter(str(path), "run-1", "0", "0", 0)
    w.write_step(0, 1, [[5, 1]], [[5, 1]])
    w.close()
    assert path.exists()


def test_writer_line_shape(tmp_path):
    path = tmp_path / "paged-attention-rank3.jsonl"
    w = pa.PagedAttentionStepWriter(str(path), "run-1", "7", "attempt-a", 3)
    w.write_step(5, 2, [[1, 1], [5, 1]], [[5, 1], [17, 1]])
    w.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    line = lines[0]
    assert line == {
        "schema": pa.SCHEMA, "kind": "histogram", "run_id": "run-1", "replica": "7", "attempt": "attempt-a",
        "rank": 3, "pid": line["pid"], "step": 5, "num_sequences": 2,
        "q_lens_histogram": [[1, 1], [5, 1]], "kv_lens_histogram": [[5, 1], [17, 1]],
    }
    assert line["pid"] == os.getpid()


def test_writer_has_no_required_first_clock_pair_line(tmp_path):
    # Unlike the steps file's own StepFileWriter, every line here is
    # independent -- no wall-clock interval, so no clock_pair line to
    # bracket it against.
    path = tmp_path / "paged-attention-rank0.jsonl"
    w = pa.PagedAttentionStepWriter(str(path), "run-1", "0", "0", 0)
    w.write_step(0, 1, [[1, 1]], [[1, 1]])
    w.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines[0]["step"] == 0  # not a clock_pair line


def test_writer_appends_across_two_instances(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    w1 = pa.PagedAttentionStepWriter(str(path), "run-1", "0", "0", 0)
    w1.write_step(0, 1, [[1, 1]], [[1, 1]])
    w1.close()
    w2 = pa.PagedAttentionStepWriter(str(path), "run-1", "0", "0", 0)
    w2.write_step(1, 1, [[2, 1]], [[2, 1]])
    w2.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [line["step"] for line in lines] == [0, 1]


# ---- PagedAttentionStepWriter.write_config_once (Issue #184 follow-up) ---

_FAKE_CONFIG = {"q_heads": 8, "kv_heads": 2, "head_dim": 128, "block_size": 16, "kv_cache_dtype": "auto",
                "sliding_window": 4096}


def test_writer_write_config_once_writes_a_config_line(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    w = pa.PagedAttentionStepWriter(str(path), "run-1", "7", "attempt-a", 3)
    w.write_config_once(_FAKE_CONFIG)
    w.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    line = lines[0]
    assert line == {
        "schema": pa.SCHEMA, "kind": "config", "run_id": "run-1", "replica": "7", "attempt": "attempt-a",
        "rank": 3, "pid": line["pid"], **_FAKE_CONFIG,
    }
    assert line["pid"] == os.getpid()


def test_writer_write_config_once_fills_a_missing_field_with_null(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    w = pa.PagedAttentionStepWriter(str(path), "run-1", "0", "0", 0)
    partial = dict(_FAKE_CONFIG)
    del partial["sliding_window"]
    w.write_config_once(partial)
    w.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines[0]["sliding_window"] is None


def test_writer_write_config_once_is_idempotent(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    w = pa.PagedAttentionStepWriter(str(path), "run-1", "0", "0", 0)
    w.write_config_once(_FAKE_CONFIG)
    w.write_config_once(dict(_FAKE_CONFIG, kv_heads=99))  # a later, different call: silently ignored
    w.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0]["kv_heads"] == 2


def test_writer_write_config_once_and_write_step_share_one_file(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    w = pa.PagedAttentionStepWriter(str(path), "run-1", "0", "0", 0)
    w.write_config_once(_FAKE_CONFIG)
    w.write_step(0, 1, [[1, 1]], [[1, 1]])
    w.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [line["kind"] for line in lines] == ["config", "histogram"]


# ---- paged_attention_step / _writer_for / _identity ----------------------

def test_paged_attention_step_writes_a_histogram_line(tmp_path):
    pa.paged_attention_step(2, [5, 1], [5, 17], step_n=3, environ=ENV)
    lines = _lines(tmp_path)
    assert len(lines) == 1
    assert lines[0]["step"] == 3
    assert lines[0]["num_sequences"] == 2
    assert lines[0]["q_lens_histogram"] == [[1, 1], [5, 1]]
    assert lines[0]["kv_lens_histogram"] == [[5, 1], [17, 1]]
    assert lines[0]["run_id"] == "run-1" and lines[0]["replica"] == 7 and lines[0]["rank"] == 3


def test_paged_attention_step_is_a_no_op_for_zero_sequences(tmp_path):
    pa.paged_attention_step(0, [], [], step_n=0, environ=ENV)
    assert not (tmp_path / "artifacts").exists()


def test_paged_attention_step_defaults_step_n_to_the_current_step_contextvar(tmp_path):
    with accelbench_step.step(9, environ=ENV):
        pa.paged_attention_step(1, [1], [1], environ=ENV)
    lines = _lines(tmp_path)
    assert lines[0]["step"] == 9


def test_paged_attention_step_uses_the_same_artifacts_path_as_the_steps_file(tmp_path):
    # Both files live side by side under the same artifacts/<replica>-
    # <attempt>/ directory, named only by "steps-" vs "paged-attention-".
    with accelbench_step.step(1, environ=ENV):
        pa.paged_attention_step(1, [1], [1], environ=ENV)
    steps_dir = tmp_path / "artifacts" / "7-attempt-a"
    assert (steps_dir / "steps-rank3.jsonl").exists()
    assert (steps_dir / "paged-attention-rank3.jsonl").exists()


def test_writer_identity_matches_env_rank_and_replica_defaults(tmp_path):
    # No ACCELBENCH_REPLICA/RANK set: both default to 0 -- only --attempt
    # is pinned here, so the path this test reads back from is
    # deterministic regardless of accelbench_step's own random
    # per-process attempt default.
    env = {"ACCELBENCH_RUN_ID": "run-1", "ACCELBENCH_ATTEMPT": "attempt-a"}
    pa.paged_attention_step(1, [1], [1], step_n=0, environ=env)
    lines = _lines(tmp_path, replica="0", rank="0")
    assert lines[0]["replica"] == 0 and lines[0]["rank"] == 0


def test_missing_run_id_raises():
    from kernel_bench import ids as kb_ids
    with pytest.raises(kb_ids.RunIdentityError):
        pa.paged_attention_step(1, [1], [1], step_n=0, environ={})


def test_close_resets_the_process_wide_writer(tmp_path):
    pa.paged_attention_step(1, [1], [1], step_n=0, environ=ENV)
    pa.close()
    assert pa._state["writer"] is None
    assert pa._state["identity"] is None


def test_writer_reopens_under_a_new_identity_after_close(tmp_path):
    pa.paged_attention_step(1, [1], [1], step_n=0, environ=ENV)
    other_env = dict(ENV, ACCELBENCH_RUN_ID="run-2")
    pa.paged_attention_step(1, [1], [1], step_n=0, environ=other_env)
    lines = _lines(tmp_path)
    assert {line["run_id"] for line in lines} == {"run-1", "run-2"}


# ---- paged_attention_config (Issue #184 follow-up) -----------------------

def test_paged_attention_config_writes_a_config_line(tmp_path):
    pa.paged_attention_config(_FAKE_CONFIG, environ=ENV)
    lines = _lines(tmp_path)
    assert len(lines) == 1
    line = lines[0]
    assert line["kind"] == "config"
    for field, value in _FAKE_CONFIG.items():
        assert line[field] == value
    assert line["run_id"] == "run-1" and line["replica"] == 7 and line["rank"] == 3


def test_paged_attention_config_uses_the_same_writer_identity_as_paged_attention_step(tmp_path):
    pa.paged_attention_config(_FAKE_CONFIG, environ=ENV)
    pa.paged_attention_step(1, [1], [1], step_n=0, environ=ENV)
    lines = _lines(tmp_path)
    assert [line["kind"] for line in lines] == ["config", "histogram"]


def test_paged_attention_config_is_idempotent_across_repeated_module_level_calls(tmp_path):
    pa.paged_attention_config(_FAKE_CONFIG, environ=ENV)
    pa.paged_attention_config(dict(_FAKE_CONFIG, kv_heads=99), environ=ENV)
    lines = _lines(tmp_path)
    assert len(lines) == 1 and lines[0]["kv_heads"] == 2


def test_paged_attention_config_missing_run_id_raises():
    from kernel_bench import ids as kb_ids
    with pytest.raises(kb_ids.RunIdentityError):
        pa.paged_attention_config(_FAKE_CONFIG, environ={})
