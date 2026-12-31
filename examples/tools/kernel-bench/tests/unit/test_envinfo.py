"""``backends.cuda.envinfo._visible_devices``: every value NVIDIA's own
container toolkit documentation defines for ``NVIDIA_VISIBLE_DEVICES`` (the
same syntax ``CUDA_VISIBLE_DEVICES`` takes) turns into an ``array`` or
``null``, never a bare string -- the schema declares
``accelerator.details.visible_devices`` ``["array", "null"]``, and a real
Kubernetes Pod's NVIDIA device plugin sets ``NVIDIA_VISIBLE_DEVICES=void``,
which a bare-string write failed validation against (round 3's real-GPU
run, `$.accelerator.details.visible_devices: expected type ['array',
'null'], got str`). ``envinfo.py`` lives under ``kernel_bench.backends.cuda``
on this branch (the core/backend split moved it, review findings 2 and 9,
round 2), where ``feat/accelbench-schema`` still has it at the core's own
top level; this is a split-needed path fix, not a content change -- every
assertion below is exactly what that branch wrote."""

from conftest import load

envinfo = load("backends.cuda.envinfo")


def test_neither_variable_set_is_null():
    assert envinfo._visible_devices({}) is None


def test_void_the_real_device_plugin_value_is_a_one_element_list():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": "void"}) == ["void"]


def test_none_is_a_one_element_list_not_an_empty_one():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": "none"}) == ["none"]


def test_all_is_a_one_element_list():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": "all"}) == ["all"]


def test_explicit_empty_string_is_an_empty_list_not_null():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": ""}) == []


def test_comma_separated_indices_split_into_their_own_elements():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": "0,1,2"}) == ["0", "1", "2"]


def test_a_single_gpu_uuid_is_a_one_element_list():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": "GPU-fef8089b"}) == ["GPU-fef8089b"]


def test_two_gpu_uuids_split_into_their_own_elements():
    assert envinfo._visible_devices(
        {"NVIDIA_VISIBLE_DEVICES": "GPU-ad2367dd-a40e-6b86-6fc3-c44a2cc92c7e,GPU-16a23983-e73e-0945-2095-cdeb50696982"}
    ) == ["GPU-ad2367dd-a40e-6b86-6fc3-c44a2cc92c7e", "GPU-16a23983-e73e-0945-2095-cdeb50696982"]


def test_a_mig_instance_selector_is_kept_as_its_own_token():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": "0:0"}) == ["0:0"]


def test_a_mig_device_uuid_is_kept_as_its_own_token():
    assert envinfo._visible_devices({"NVIDIA_VISIBLE_DEVICES": "MIG-c1a9d49d-5a05-5a06-9e5a-0e7aa47d0231"}) == [
        "MIG-c1a9d49d-5a05-5a06-9e5a-0e7aa47d0231"
    ]


def test_cuda_visible_devices_wins_over_nvidia_visible_devices_when_both_are_set():
    environ = {"CUDA_VISIBLE_DEVICES": "0", "NVIDIA_VISIBLE_DEVICES": "all"}
    assert envinfo._visible_devices(environ) == ["0"]


def test_cuda_visible_devices_set_to_the_empty_string_still_wins_over_nvidia_visible_devices():
    # Not "or": an explicitly empty CUDA_VISIBLE_DEVICES is itself the
    # answer (RFC's own "void or empty or unset" are one behaviour but not
    # one piece of information) -- it must not fall through to a
    # NVIDIA_VISIBLE_DEVICES that was never consulted by the runtime.
    environ = {"CUDA_VISIBLE_DEVICES": "", "NVIDIA_VISIBLE_DEVICES": "all"}
    assert envinfo._visible_devices(environ) == []


def test_falls_back_to_nvidia_visible_devices_when_cuda_visible_devices_is_unset():
    environ = {"NVIDIA_VISIBLE_DEVICES": "void"}
    assert envinfo._visible_devices(environ) == ["void"]


def test_uses_the_real_process_environment_by_default(monkeypatch):
    monkeypatch.setenv("NVIDIA_VISIBLE_DEVICES", "all")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    assert envinfo._visible_devices() == ["all"]
