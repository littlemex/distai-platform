"""Load third-party kernel sources from the files the image build fetched.

The files and their SHA-256 are listed in ``third_party/sources.tsv``; the
Dockerfile fetches each one at its pinned commit and checks it. This module
checks the hash again before it imports a file, so a record's
``impl_source`` names exactly the code that ran.
"""

import hashlib
import importlib.util
import os
import sys

DEFAULT_DIR = "/opt/kernel-bench/third_party"


def directory():
    return os.environ.get("KERNEL_BENCH_THIRD_PARTY", DEFAULT_DIR)


def read_pins(path):
    """Rows of a sources.tsv file as dicts; comment and blank lines skipped."""
    rows = []
    cols = ("kind", "name", "repository", "commit", "path", "sha256", "file")
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != len(cols):
                raise ValueError(f"{path}:{n}: expected {len(cols)} tab-separated columns, got {len(parts)}")
            rows.append(dict(zip(cols, parts)))
    return rows


def pin(name):
    for row in read_pins(os.path.join(directory(), "sources.tsv")):
        if row["name"] == name:
            return row
    raise KeyError(f"{name} is not in sources.tsv")


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_loaded = {}


def load(name):
    """``(module, impl_source)`` for the pinned file ``name``; raises when the
    file is missing or its hash differs from the pin."""
    if name in _loaded:
        return _loaded[name]
    row = pin(name)
    if row["kind"] != "file":
        raise ValueError(f"{name} is not a file pin")
    path = os.path.join(directory(), row["file"])
    digest = sha256_of(path)
    if digest != row["sha256"]:
        raise RuntimeError(f"{path}: SHA-256 {digest} does not match the pin {row['sha256']}")
    module_name = "kernel_bench_third_party_" + name.replace("-", "_")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[module_name]
        raise
    source = {
        "repository": row["repository"],
        "commit": row["commit"],
        "path": row["path"],
        "sha256": digest,
    }
    _loaded[name] = (module, source)
    return module, source
