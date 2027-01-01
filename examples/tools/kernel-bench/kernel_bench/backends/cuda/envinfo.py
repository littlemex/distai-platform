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

from kernel_bench.known_packages import PACKAGES

# Distributions whose versions are recorded when installed: the engine's own
# ``known_packages.PACKAGES`` (re-exported under this module's familiar name
# so existing callers of ``envinfo.PACKAGES`` keep working), not a second
# copy -- ``export.py`` needs the identical list for its
# pypi.org/files.pythonhosted.org allow list, and an engine module may never
# import this backend, so the one definition lives in ``known_packages.py``
# and both this module and ``export.py`` import it from there.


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


def normalize_visible_devices(value):
    """``accelerator.details.visible_devices`` (an array, or null), from a
    raw ``CUDA_VISIBLE_DEVICES``/``NVIDIA_VISIBLE_DEVICES`` string already
    resolved somewhere else -- today, ``migrate.py``'s own reshaping of an
    existing #168 record's flat ``accelerator`` dict, which already
    carries whatever raw string #168's own, unfixed ``envinfo.py`` wrote
    at bench time (``migrate`` never re-reads the environment; it
    restructures a value the record already has). The one place both
    ``_visible_devices`` (below, reading this process's own environment)
    and ``migrate.py`` convert this value, so the two paths cannot drift
    apart on what a given raw string means.

    NVIDIA's own documented values for ``NVIDIA_VISIBLE_DEVICES`` (the
    container toolkit's variable; CUDA reads the same syntax from its own
    variable) are, verbatim from
    https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/docker-specialized.html#gpu-enumeration,
    "GPU Enumeration": a comma-separated list of GPU UUID(s) or index(es)
    (for example ``0,1,2`` or ``GPU-fef8089b``); ``all`` (every GPU, the
    base CUDA image default); ``none`` (no GPU, driver capabilities still
    enabled); and ``void`` or empty or unset (the runtime exposes neither
    GPUs nor capabilities -- the same page also documents a MIG instance
    selected as ``<gpu index>:<mig index>``, for example ``0:0``, and
    ``nvidia-smi -L`` reports a MIG device's own UUID with a ``MIG-``
    prefix, accepted the same way as a ``GPU-`` UUID).

    Splitting unconditionally on ``,`` represents every one of those
    values without this function having to know which sentinel word means
    what: ``"all"``/``"none"``/``"void"`` each split into their own
    one-element list (the literal word, kept rather than interpreted, so
    a reader can tell them apart); a real list of indices or UUIDs splits
    into its own elements; and the empty string splits into ``[]`` (zero
    devices named) rather than ``[""]``, distinct from the variable being
    unset at all (``None``) -- on a real Kubernetes Pod, the NVIDIA device
    plugin sets ``NVIDIA_VISIBLE_DEVICES=void``, which this represents as
    ``["void"]``, never as a bare string (the schema requires ``array`` or
    ``null``, and ``x-public: drop`` keeps every element, including a raw
    GPU or MIG UUID, out of any export regardless of its value).

    Idempotent: ``None`` or a list already (this process's own fresh
    ``accelerator_info()``, or a record already migrated) is returned
    unchanged, so a caller never has to know in advance whether a value
    has been through this function before."""
    if value is None or isinstance(value, list):
        return value
    return value.split(",") if value else []


def _visible_devices(environ=None):
    """``accelerator.details.visible_devices`` for a record built fresh
    from this process's own environment: ``CUDA_VISIBLE_DEVICES`` if it is
    set at all (even to ``""``), otherwise ``NVIDIA_VISIBLE_DEVICES``,
    through ``normalize_visible_devices`` -- see its docstring for the
    representation and the NVIDIA documentation it is based on."""
    environ = os.environ if environ is None else environ
    cuda = environ.get("CUDA_VISIBLE_DEVICES")
    raw = cuda if cuda is not None else environ.get("NVIDIA_VISIBLE_DEVICES")
    return normalize_visible_devices(raw)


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
        "visible_devices": _visible_devices(),
    }
    if uuid:
        info.update(_nvidia_smi(uuid))
    if not info.get("driver"):
        info["driver"] = _proc_driver_version()
    return info


def capability(index=0):
    import torch

    return torch.cuda.get_device_capability(index)
