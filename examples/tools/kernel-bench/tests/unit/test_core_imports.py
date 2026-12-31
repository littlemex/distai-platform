"""A static guarantee the import-side-effect check in test_cpu_only.py
cannot give (RFC #169 section 13 step 3): every module of the core
(everything the engine needs that is not itself a backend) never writes an
accelerator-package import anywhere in its own source, even inside a
function body that is never called during the import-side-effect check
itself (``cli.main``'s ``bench``/``tune`` path unconditionally does
``from .runner import Writer``/``from . import runner`` regardless of
``--backend``, so every one of these modules must be importable, and stay
import-clean, with no accelerator package installed at all).

This walks the AST, not the running interpreter: a module that merely
avoided a problem *this time* (because the one function with the lazy
``import torch`` happened not to run) would still fail here, since every
``import``/``from ... import`` statement in the file is found regardless
of which function it is nested in or whether that function would ever be
reached.

Not in this list, on purpose, because the RFC's own layer table (section 1)
and the "common vs per-accelerator-family" table (section 12) class them as
backend content, or because they genuinely mix core and backend content in
one file and so fail this very check if they were listed here:
``envinfo``, ``clocks``, ``impls``, ``triton_kernels``, ``accuracy``,
``profile``, ``selfcheck``, ``third_party``, and ``inputs`` (whose
``parse_distribution``/``input_record`` are core and used as such by
``cli.py``/``runner.py``, but whose ``fill`` needs PyTorch to build a
tensor, so the file as a whole does not pass). ``runner.py`` still imports
``impls``/``tuned_store`` directly for the tuned-config store and the
Triton autotuner-cache management, which are themselves accelerator-free
and duck-typed (PROVISIONAL, see REPORT.md); that is a cross-module
reference, not an accelerator-package import written in ``runner.py``
itself, which is all this check looks for.
"""

import ast
import os

from conftest import BASE_DIR

CORE_MODULES = (
    "record", "schedule", "stats", "compare", "comparability", "ids", "migrate", "shapes",
    "tuned_store", "suites", "backend", "implementation", "sink", "timing", "runner", "cli",
)

# The first dotted component of an import naming any of these, anywhere in
# a core module's own source, is a defect: these are the accelerator
# packages a backend uses, never the core (RFC #169 section 1).
ACCELERATOR_PACKAGES = ("torch", "triton", "pynvml", "nvtx")


def _imported_top_level_names(path):
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module.split(".")[0])
    return names


def test_no_core_module_writes_an_accelerator_import_anywhere_in_its_own_source():
    offenders = {}
    for module in CORE_MODULES:
        path = os.path.join(BASE_DIR, "kernel_bench", module + ".py")
        assert os.path.isfile(path), f"{path} is listed in CORE_MODULES but does not exist"
        bad = sorted(set(_imported_top_level_names(path)) & set(ACCELERATOR_PACKAGES))
        if bad:
            offenders[module] = bad
    assert not offenders, f"core module(s) import an accelerator package: {offenders}"
