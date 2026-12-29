"""The tuned-config store: device and shape keys, and the JSON file's
read/merge/write (pure Python, no torch or triton)."""

import json

import pytest

from conftest import load

store = load("tuned_store")
shapes = load("shapes")

GEMM_SHAPE = shapes.GemmShape("GB1", 8192, 8192, 1024, "paper")
ATTN_SHAPE = shapes.AttentionShape("AFC1", 4, 48, 2048, 2048, 128, "paper", "fwd", True)


def test_device_key_sanitizes_the_name():
    assert store.device_key("NVIDIA B200") == "NVIDIA_B200"
    assert store.device_key("NVIDIA/B200 (MIG 1g.10gb)") == "NVIDIA_B200_MIG_1g.10gb"


def test_device_key_of_empty_name_is_a_placeholder():
    assert store.device_key(None) == "unknown-device"
    assert store.device_key("") == "unknown-device"
    assert store.device_key("   ") == "unknown-device"


def test_gemm_shape_key_is_canonical_and_excludes_distribution():
    key = store.shape_key("gemm", GEMM_SHAPE, "bf16", "nk")
    assert key == "K=1024,M=8192,N=8192,dtype=bf16,layout=nk"
    assert "normal" not in key and "dist" not in key


def test_attention_shape_key_includes_phase_and_causal():
    key = store.shape_key("attention", ATTN_SHAPE, "bf16", "bshd")
    assert "phase=fwd" in key and "causal=True" in key


def test_shape_key_rejects_unknown_op():
    with pytest.raises(ValueError):
        store.shape_key("unknown", GEMM_SHAPE, "bf16", "nk")


def test_path_for_is_op_impl_toolchain_device():
    path = store.path_for("/tmp/store", "gemm", "triton", "NVIDIA B200", toolchain="upstream")
    assert path == "/tmp/store/gemm/triton/upstream/NVIDIA_B200.json"


def test_path_for_with_no_toolchain_uses_a_placeholder():
    path = store.path_for("/tmp/store", "gemm", "triton", "NVIDIA B200")
    assert path == "/tmp/store/gemm/triton/unknown-toolchain/NVIDIA_B200.json"


def test_toolchain_key_sanitizes_and_defaults():
    assert store.toolchain_key("upstream") == "upstream"
    assert store.toolchain_key("tlx-25.10") == "tlx-25.10"
    assert store.toolchain_key(None) == "unknown-toolchain"
    assert store.toolchain_key("") == "unknown-toolchain"


def test_triton_under_two_toolchains_gets_two_entries_for_the_same_device(tmp_path):
    """``triton`` runs under both ``upstream`` and ``tlx``; a config tuned
    under one must not silently overwrite the other's entry."""
    key = store.shape_key("gemm", GEMM_SHAPE, "bf16", "nk")
    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", key, {"config": {"n": 1}},
                     toolchain="upstream")
    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", key, {"config": {"n": 2}}, toolchain="tlx")
    e1, p1 = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", key, toolchain="upstream")
    e2, p2 = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", key, toolchain="tlx")
    assert e1 == {"config": {"n": 1}} and e2 == {"config": {"n": 2}}
    assert p1 != p2


def test_lookup_of_a_missing_store_is_a_clean_miss(tmp_path):
    entry, path = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", "key")
    assert entry is None
    assert path.endswith("NVIDIA_B200.json")


def test_save_then_lookup_round_trips(tmp_path):
    key = store.shape_key("gemm", GEMM_SHAPE, "bf16", "nk")
    entry = {"config": {"BM": 128, "BN": 256, "num_warps": 8}, "dtype": "bf16"}
    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", key, entry)
    got, path = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", key)
    assert got == entry
    with open(path, encoding="utf-8") as f:
        on_disk = json.load(f)
    assert on_disk["op"] == "gemm" and on_disk["impl"] == "triton" and on_disk["device"] == "NVIDIA B200"


def test_save_merges_without_clobbering_other_keys(tmp_path):
    k1 = store.shape_key("gemm", GEMM_SHAPE, "bf16", "nk")
    other_shape = shapes.GemmShape("GB2", 8192, 8192, 2048, "paper")
    k2 = store.shape_key("gemm", other_shape, "bf16", "nk")
    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", k1, {"config": {"n": 1}})
    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", k2, {"config": {"n": 2}})
    e1, _ = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", k1)
    e2, _ = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", k2)
    assert e1 == {"config": {"n": 1}} and e2 == {"config": {"n": 2}}


def test_different_impls_and_devices_get_separate_files(tmp_path):
    key = store.shape_key("gemm", GEMM_SHAPE, "bf16", "nk")
    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", key, {"config": {"n": 1}})
    store.save_entry(str(tmp_path), "gemm", "tlx-autotune", "NVIDIA B200", key, {"config": {"n": 2}})
    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA H100", key, {"config": {"n": 3}})
    e, _ = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", key)
    assert e == {"config": {"n": 1}}


def test_lookup_of_a_corrupt_file_is_a_miss_not_an_error(tmp_path):
    path = store.path_for(str(tmp_path), "gemm", "triton", "NVIDIA B200")
    import os

    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not json")
    entry, _ = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", "key")
    assert entry is None


def test_save_refuses_to_overwrite_a_corrupt_file(tmp_path):
    path = store.path_for(str(tmp_path), "gemm", "triton", "NVIDIA B200")
    import os

    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not json")
    with pytest.raises(ValueError, match="will not overwrite"):
        store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", "key", {"config": {}})
    with open(path, encoding="utf-8") as f:
        assert f.read() == "{not json"


def test_save_refuses_to_overwrite_valid_json_of_the_wrong_shape(tmp_path):
    """A file that parses as JSON but is not ``{"entries": {...}}`` (e.g.
    some other JSON list someone dropped at this path) must not be
    silently replaced any more than a file that fails to parse at all."""
    path = store.path_for(str(tmp_path), "gemm", "triton", "NVIDIA B200")
    import os

    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as f:
        f.write("[1, 2, 3]")
    with pytest.raises(ValueError, match="will not overwrite"):
        store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", "key", {"config": {}})
    with open(path, "w", encoding="utf-8") as f:
        f.write('{"entries": [1, 2, 3]}')
    with pytest.raises(ValueError, match="will not overwrite"):
        store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", "key", {"config": {}})


def test_lookup_of_valid_json_of_the_wrong_shape_is_a_clean_miss(tmp_path):
    path = store.path_for(str(tmp_path), "gemm", "triton", "NVIDIA B200")
    import os

    os.makedirs(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as f:
        f.write("[1, 2, 3]")
    entry, _ = store.lookup(str(tmp_path), "gemm", "triton", "NVIDIA B200", "key")
    assert entry is None


def test_saved_file_is_world_readable(tmp_path):
    """A reader running as a different user from the writer must be able
    to read the store file; ``tempfile.mkstemp``'s restrictive default
    (0600) must not survive the atomic rename."""
    import os

    store.save_entry(str(tmp_path), "gemm", "triton", "NVIDIA B200", "key", {"config": {}})
    path = store.path_for(str(tmp_path), "gemm", "triton", "NVIDIA B200")
    mode = os.stat(path).st_mode & 0o777
    assert mode & 0o044 == 0o044, f"expected group/other read bits set, got {oct(mode)}"
