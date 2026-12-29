"""A portable store of tuned configs, read by ``bench --use-tuned-configs``
and written by ``tune --save-tuned-configs``.

One JSON file per (op, implementation, toolchain, GPU model), following
the pattern vLLM uses for its ``fused_moe`` tuned configs: a file keyed by
the device name, mapping a shape key to the config that was chosen for
it. The toolchain (e.g. ``upstream`` or ``tlx``) is a path component, not
part of the key, since an implementation like ``triton`` can run under
more than one toolchain and their configs are not interchangeable. This
module only reads and writes that file; it does not decide whether a
config still applies to the current kernel (``impls.use_cached_config``
does, by matching against the live search space) and it never benchmarks
anything.

This module imports neither torch nor triton and never raises for a missing
or unreadable store: a store that cannot be read is the same as no store
entry, so callers can always fall back to a full autotune.
"""

import json
import os
import re
import tempfile

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_token(value, default):
    value = (value or "").strip()
    if not value:
        return default
    return _SAFE.sub("_", value).strip("_") or default


def device_key(name):
    """A filesystem-safe token for a device name (``"NVIDIA B200"`` ->
    ``"NVIDIA_B200"``), or ``"unknown-device"`` when ``name`` is empty."""
    return _safe_token(name, "unknown-device")


def toolchain_key(name):
    """A filesystem-safe token for a toolchain name (``ctx.toolchain["name"]``,
    e.g. ``"upstream"`` or ``"tlx"``), or ``"unknown-toolchain"`` when ``name``
    is empty. A config tuned under one toolchain can be a different choice,
    or not even a valid one, under another that runs the same implementation
    name (``triton`` runs under both ``upstream`` and ``tlx``); without this,
    retuning under one toolchain would silently overwrite the other's entry
    for the same device."""
    return _safe_token(name, "unknown-toolchain")


def shape_key(op, shape, dtype, layout):
    """A canonical, human-readable lookup key: the op's dimensions, dtype
    and the requested layout token. Deliberately excludes the input
    distribution (Triton's own autotune ``key`` for this repository's
    kernels does not include it either; see README, "Reusing a tuned
    configuration")."""
    if op == "gemm":
        parts = {"M": shape.M, "N": shape.N, "K": shape.K}
    elif op == "attention":
        parts = {"B": shape.B, "H": shape.H, "S_q": shape.S_q, "S_kv": shape.S_kv, "D": shape.D,
                 "phase": shape.phase, "causal": shape.causal}
    else:
        raise ValueError(f"unknown op {op!r}")
    parts["dtype"] = dtype
    parts["layout"] = layout
    return ",".join(f"{k}={parts[k]}" for k in sorted(parts))


def path_for(store_dir, op, impl, device_name, toolchain=None):
    """``<store_dir>/<op>/<impl>/<toolchain>/<device>.json``. ``toolchain``
    defaults to ``"unknown-toolchain"`` for callers that do not pass one
    (e.g. older records), rather than silently sharing a path with every
    other toolchain running the same implementation name."""
    return os.path.join(store_dir, op, impl, toolchain_key(toolchain), device_key(device_name) + ".json")


def _read(path):
    """The file's ``entries`` dict, or ``{}`` for a missing, empty or
    unparseable file (never raises; a store is best-effort by design)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    entries = data.get("entries")
    return entries if isinstance(entries, dict) else {}


def lookup(store_dir, op, impl, device_name, key, toolchain=None):
    """``(entry, path)``: ``entry`` is the stored dict for ``key``, or
    ``None`` when the store, the file, or that key does not exist or could
    not be read. ``path`` is returned either way, to name the store in a
    record even on a miss."""
    path = path_for(store_dir, op, impl, device_name, toolchain)
    return _read(path).get(key), path


def save_entry(store_dir, op, impl, device_name, key, entry, toolchain=None):
    """Merge ``entry`` under ``key`` into the (op, impl, toolchain, device)
    file, keeping every other key already there, and write it back
    atomically (temp file + ``os.replace``, world-readable so a reader
    running as a different user does not get a permission error that
    ``lookup`` would otherwise report as a plain miss). Raises ``OSError``
    on a write failure (a full or read-only disk) and ``ValueError`` when
    the existing file is present but not a usable store (does not parse as
    JSON, or parses to something other than ``{"entries": {...}}``);
    callers decide whether that should stop the run, but either way this
    never silently discards every other entry already in the file. Two
    writers to the same file at once can still race at this
    read-modify-write level and the later one wins; not solved here (see
    README, "Known issues")."""
    path = path_for(store_dir, op, impl, device_name, toolchain)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, encoding="utf-8") as f:
            existing = json.load(f)
        existed = True
    except FileNotFoundError:
        existing, existed = {}, False
    except (OSError, ValueError) as e:
        # Unlike lookup() (a miss is harmless), a write must not silently
        # replace a file it could not parse: that would discard every
        # other entry already in it.
        raise ValueError(f"{path}: will not overwrite a file that does not parse as JSON ({e})") from e
    if existed:
        # A file that exists must already be a usable store -- a JSON
        # object with an "entries" object -- or this would silently
        # discard whatever it actually held (e.g. a bare ``{"foo": 1}``,
        # or an "entries" that is a list) the moment a new key is merged
        # into a freshly invented empty one.
        if not (isinstance(existing, dict) and isinstance(existing.get("entries"), dict)):
            raise ValueError(f'{path}: will not overwrite a file that is not a tuned-config store '
                             f'({{"entries": {{...}}}})')
        entries = dict(existing["entries"])
    else:
        entries = {}
    entries[key] = entry
    data = {"op": op, "impl": impl, "toolchain": toolchain_key(toolchain), "device": device_name,
            "entries": entries}
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tuned_store-", suffix=".json")
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True, allow_nan=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
