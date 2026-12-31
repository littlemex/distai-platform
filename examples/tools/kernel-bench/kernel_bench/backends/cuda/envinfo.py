"""What the record says about the accelerator and the toolchain (cuda backend).

A Neuron backend would provide the same two functions with
``accelerator.type`` set to ``neuron`` and its own fields under it.
"""

import importlib.metadata as md
import os
import platform
import re
import shutil
import subprocess
import sys

# Distributions whose versions are recorded when installed.
PACKAGES = (
    "torch",
    "triton",
    "flash-attn-4",
    "nvidia-cutlass-dsl",
    "nvidia-cutlass-dsl-libs-base",
    "quack-kernels",
    "apache-tvm-ffi",
    "cuda-bindings",
    "cuda-toolkit",
    "nvidia-cublas",
    "nvidia-cudnn-cu13",
    "numpy",
)


def _version(dist):
    try:
        return md.version(dist)
    except md.PackageNotFoundError:
        return None


def triton_distributions():
    """Every installed distribution that provides the top-level package
    ``triton``. More than one means two Triton builds overwrite each other's
    files in one environment (README.md, "Known issues")."""
    found = []
    for dist in md.distributions():
        top = dist.read_text("top_level.txt") or ""
        names = {line.strip() for line in top.splitlines()}
        if not names and dist.files:
            names = {str(f).split("/", 1)[0] for f in dist.files}
        if "triton" in names:
            found.append(f"{dist.metadata['Name']}=={dist.version}")
    return sorted(found)


def toolchain_info():
    import torch

    packages = {name: _version(name) for name in PACKAGES}
    info = {
        "name": os.environ.get("KERNEL_BENCH_TOOLCHAIN") or os.path.basename(sys.prefix),
        "python": platform.python_version(),
        "packages": {k: v for k, v in packages.items() if v is not None},
        "torch_cuda": torch.version.cuda,
        "cudnn": torch.backends.cudnn.version() if torch.backends.cudnn.is_available() else None,
        "triton_distributions": triton_distributions(),
    }
    try:
        import triton

        info["triton_module_version"] = triton.__version__
    except Exception as e:  # noqa: BLE001 - recorded, not raised
        info["triton_module_version"] = None
        info["triton_import_error"] = repr(e)[:300]
    return info


def _nvidia_smi(uuid):
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    fields = ["driver_version", "power.limit", "clocks.max.sm", "temperature.gpu", "pstate"]
    try:
        out = subprocess.run(
            [exe, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits", "-i", uuid],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return {}
    values = [v.strip() for v in out.split(",")]
    if len(values) != len(fields):
        return {}
    raw = dict(zip(fields, values))

    def num(v):
        try:
            return float(v)
        except ValueError:
            return None

    return {
        "driver": raw["driver_version"],
        "power_limit_w": num(raw["power.limit"]),
        "clocks_max_sm_mhz": num(raw["clocks.max.sm"]),
        "temperature_c_at_start": num(raw["temperature.gpu"]),
        "pstate_at_start": raw["pstate"],
    }


def _proc_driver_version():
    try:
        text = open("/proc/driver/nvidia/version", encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r"Kernel Module(?: for [^ ]+)?\s+([0-9][0-9.]+)", text)
    return m.group(1) if m else None


def profiling_admin_only():
    """True when the node's NVIDIA driver restricts GPU performance counters to
    administrators (``RmProfilingAdminOnly: 1``), False when it does not, None
    when it cannot be read."""
    try:
        text = open("/proc/driver/nvidia/params", encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r"^RmProfilingAdminOnly:\s*(\d+)", text, re.M)
    return None if m is None else m.group(1) != "0"


def accelerator_info(index=0):
    import torch

    props = torch.cuda.get_device_properties(index)
    uuid = str(getattr(props, "uuid", "") or "")
    if uuid and not uuid.startswith("GPU-"):
        uuid = "GPU-" + uuid
    info = {
        "type": "nvidia-gpu",
        "name": props.name,
        "uuid": uuid or None,
        "index": index,
        "compute_capability": f"{props.major}.{props.minor}",
        "multiprocessor_count": props.multi_processor_count,
        "memory_bytes": props.total_memory,
        "driver": None,
        "node": os.environ.get("KERNEL_BENCH_NODE_NAME"),
        "visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES") or os.environ.get("NVIDIA_VISIBLE_DEVICES"),
    }
    if uuid:
        info.update(_nvidia_smi(uuid))
    if not info.get("driver"):
        info["driver"] = _proc_driver_version()
    return info


def capability(index=0):
    import torch

    return torch.cuda.get_device_capability(index)
