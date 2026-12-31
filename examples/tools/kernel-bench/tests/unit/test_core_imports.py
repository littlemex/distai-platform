"""A static guarantee the import-side-effect check in test_cpu_only.py
cannot give (RFC #169 section 13 step 3): no engine ("core") module, nor
anything any of them imports, transitively, ever names an accelerator
package or a backend-only module, anywhere in its own source -- even a
dynamic ``importlib.import_module("torch")``/``__import__("torch")`` call,
even inside a function body that is never called during the import-side-
effect check, even through a relative import, even several modules deep.

This walks the AST, not the running interpreter, and follows the whole
import graph a core module reaches rather than reading only its own one
file (review finding 8, round 2 -- the previous version of this check):

| Gap the previous version had | Fixed how |
| --- | --- |
| ``importlib.import_module("torch")``, ``__import__("torch")`` | Every such call's first argument, when a string literal, is treated the same as a plain ``import`` |
| ``from . import triton_kernels`` (relative imports were skipped at ``level == 0``) | Every relative import is resolved to its absolute dotted name against the importing module's own package |
| Transitive: ``runner`` imports a core module that itself imports torch | The import graph is followed to its full closure, not just one file |
| A four-name accelerator deny list | Extended with the other accelerator packages RFC #169's own backend table names |
| A new core module missing from a hand-maintained tuple; ``__init__.py`` | Core modules are discovered by listing ``kernel_bench/*.py`` itself (minus ``__main__``, the one file that is never importable as a plain module); a backend's own files live one level down, in ``kernel_bench/backends/<name>/``, so they are never even candidates |

Discovering core modules this way is also what review finding 2 and the
coordinator's round-2 instruction asked the whole split to prove: a
second backend needs no change to the engine's files, and a reader can
see the split by where the files are, not only by reading the engine's
import statements -- here, moving a file under ``backends/`` is what
takes it out of this check's scope, the same thing that takes it out of
the engine's own import graph.
"""

import ast
import os
import sys

import pytest

from conftest import BASE_DIR

PACKAGE_DIR = os.path.join(BASE_DIR, "kernel_bench")

# Never importable as a plain module (the directory entry is not even a
# valid Python module name to begin with, or it never itself does
# anything but immediately call into cli.main): kept out of the discovered
# core-module list, same as a backend's files are kept out by living one
# directory level down instead.
_NOT_A_CORE_MODULE = {"__main__"}

# The first dotted component of an import naming any of these, anywhere a
# core module's own closure reaches, is a defect: these are accelerator
# packages a backend uses, never the core (RFC #169 section 1). Beyond
# the two this repository's own cuda backend uses (torch, triton) and the
# two profiling/monitoring libraries it also reaches (pynvml, nvtx), this
# also names the packages RFC #169's own "common vs per-accelerator-family"
# table (section 12) uses as examples of another family's own dependency
# (review finding 8, round 2's "four-name deny list").
ACCELERATOR_PACKAGES = (
    "torch", "triton", "pynvml", "nvtx",
    "torch_neuronx", "torch_xla", "neuronx_distributed", "libneuronxla",
    "cupy", "flash_attn", "numpy",
)

BACKENDS_PREFIX = "kernel_bench.backends"


def discover_core_modules():
    """Every ``kernel_bench/*.py`` file, as a dotted module name, except
    ``__main__`` -- not a hand-maintained tuple (review finding 8, round
    2: a newly added core file used to need someone to remember to list
    it here, and silently kept passing if they forgot). A backend's own
    files are never candidates at all: they live under
    ``kernel_bench/backends/<name>/``, a different directory, which this
    only lists non-recursively."""
    names = []
    for entry in sorted(os.listdir(PACKAGE_DIR)):
        if not entry.endswith(".py"):
            continue
        name = entry[: -len(".py")]
        if name in _NOT_A_CORE_MODULE:
            continue
        names.append(f"kernel_bench.{name}")
    return tuple(names)


CORE_MODULES = discover_core_modules()


def _module_path(dotted):
    """The file ``dotted`` (``a.b.c``) would load from, a plain module or
    a package's ``__init__.py``; ``None`` when neither exists (a stdlib or
    third-party name, or a name this check cannot resolve -- such a name
    is only ever checked against ``ACCELERATOR_PACKAGES`` by its own first
    component, never walked into)."""
    parts = dotted.split(".")
    base = os.path.join(BASE_DIR, *parts)
    if os.path.isfile(base + ".py"):
        return base + ".py"
    init = os.path.join(base, "__init__.py")
    if os.path.isfile(init):
        return init
    return None


def _is_package(dotted):
    path = _module_path(dotted)
    return path is not None and os.path.basename(path) == "__init__.py"


def _resolve_relative(importing_module, level, module):
    """``module`` (possibly ``None``, for ``from . import X``) ``level``
    dots up from ``importing_module``'s own package, as one absolute
    dotted name (review finding 8, round 2: the previous version never
    did this at all, so every relative import -- the only kind
    ``backends/cuda/__init__.py`` itself uses for its own siblings --
    was invisible to this check)."""
    parts = importing_module.split(".")
    package = parts if _is_package(importing_module) else parts[:-1]
    if level > 1:
        package = package[: len(package) - (level - 1)]
    base = ".".join(package)
    return f"{base}.{module}" if module else base


def _literal_import_targets(call_node):
    """The string-literal first argument of ``importlib.import_module(...)``
    or ``__import__(...)`` (review finding 8, round 2: neither ever shows
    up as ``ast.Import``/``ast.ImportFrom``, since both are ordinary
    function calls as far as the AST is concerned)."""
    func = call_node.func
    is_dunder_import = isinstance(func, ast.Name) and func.id == "__import__"
    is_import_module = (isinstance(func, ast.Attribute) and func.attr == "import_module") or \
        (isinstance(func, ast.Name) and func.id == "import_module")
    if not (is_dunder_import or is_import_module):
        return ()
    if call_node.args and isinstance(call_node.args[0], ast.Constant) and isinstance(call_node.args[0].value, str):
        return (call_node.args[0].value,)
    return ()


def _direct_imports(dotted):
    """Every module ``dotted``'s own source names directly, as absolute
    dotted names: plain ``import``/``from X import Y`` unchanged,
    ``from . import X``/``from .x import Y`` resolved against ``dotted``'s
    own package, and every literal ``importlib.import_module``/
    ``__import__`` argument found anywhere in the file (inside a function
    body or not -- ``ast.walk`` does not care). ``set()`` when ``dotted``
    does not resolve to a file this repository owns (nothing further to
    read)."""
    path = _module_path(dotted)
    if path is None:
        return set()
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    out.add(node.module)
            elif node.module:
                out.add(_resolve_relative(dotted, node.level, node.module))
            else:
                base = _resolve_relative(dotted, node.level, None)
                out.update(f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call):
            out.update(_literal_import_targets(node))
    return out


def _closure(start):
    """Every module ``start`` reaches, directly or transitively, through
    its own imports (review finding 8, round 2's "transitive" row):
    ``(outside, backend)`` -- the top-level names of every import whose
    first component is not ``kernel_bench`` (an accelerator package is
    caught here, by name, whatever module of the closure actually wrote
    the import), and every ``kernel_bench.backends.*`` dotted name
    reached at all (a core module must never reach a backend's own file,
    even one that itself imports nothing accelerator-specific)."""
    seen, frontier = set(), [start]
    outside, backend = set(), set()
    while frontier:
        dotted = frontier.pop()
        if dotted in seen:
            continue
        seen.add(dotted)
        for name in _direct_imports(dotted):
            top = name.split(".")[0]
            if top != "kernel_bench":
                outside.add(top)
                continue
            if name == BACKENDS_PREFIX or name.startswith(BACKENDS_PREFIX + "."):
                backend.add(name)
                continue  # a backend's own files are its business, not walked into
            if name not in seen:
                frontier.append(name)
    return outside, backend


def test_discover_core_modules_finds_every_top_level_file_but_not_a_backends_one():
    assert "kernel_bench.runner" in CORE_MODULES
    assert "kernel_bench.backend" in CORE_MODULES
    assert "kernel_bench.__init__" in CORE_MODULES  # trivial (docstring + __version__), but not excluded by name
    assert "kernel_bench.__main__" not in CORE_MODULES
    assert not any(name.startswith(BACKENDS_PREFIX) for name in CORE_MODULES)


@pytest.mark.parametrize("module", CORE_MODULES)
def test_no_core_module_reaches_an_accelerator_package_or_a_backend_module(module):
    outside, backend = _closure(module)
    bad_outside = sorted(set(outside) & set(ACCELERATOR_PACKAGES))
    assert not bad_outside, f"{module} reaches accelerator package(s) {bad_outside} (directly or transitively)"
    assert not backend, f"{module} reaches backend module(s) {sorted(backend)} (directly or transitively)"


def test_a_planted_lazy_accelerator_import_is_caught(tmp_path):
    # Review finding 8, round 2: "add a test that plants a synthetic lazy
    # import and asserts the checker catches it" -- a throwaway module,
    # not part of kernel_bench at all, standing in for a future core file
    # that regresses with exactly the shape every gap in the table above
    # used to let through: a dynamic import, inside a function, of an
    # accelerator package by name built from a literal.
    planted = tmp_path / "planted_regression.py"
    planted.write_text(
        "def lazy_and_dynamic():\n"
        "    import importlib\n"
        "    return importlib.import_module('torch')\n"
    )
    with open(planted, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=str(planted))
    found = {name for node in ast.walk(tree) if isinstance(node, ast.Call)
             for name in _literal_import_targets(node)}
    assert found == {"torch"}


def test_a_planted_relative_import_of_a_backend_module_is_caught(tmp_path, monkeypatch):
    # The same, for finding 8's "from . import triton_kernels (relative
    # imports are skipped)" row: a planted module one level below a fake
    # "planted_pkg", importing a sibling the way backends/cuda/__init__.py
    # imports its own siblings -- resolved to its absolute dotted name
    # even though it is spelled with no module name at all after the dot.
    pkg = tmp_path / "planted_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "mod.py").write_text("from . import sibling\n")
    assert _resolve_relative("planted_pkg.mod", level=1, module=None) == "planted_pkg"

    def fake_module_path(dotted):
        parts = dotted.split(".")
        cand = os.path.join(str(tmp_path), *parts) + ".py"
        if os.path.isfile(cand):
            return cand
        init = os.path.join(str(tmp_path), *parts, "__init__.py")
        return init if os.path.isfile(init) else None

    monkeypatch.setattr(sys.modules[__name__], "_module_path", fake_module_path)
    # The "from . import X" form itself, end to end through
    # _direct_imports, resolves to the sibling's own full dotted name --
    # the exact shape this check used to skip entirely at level == 0.
    assert _direct_imports("planted_pkg.mod") == {"planted_pkg.sibling"}
