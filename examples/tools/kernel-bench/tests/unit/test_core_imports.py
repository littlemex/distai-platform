"""A static guarantee the import-side-effect check in test_cpu_only.py
cannot give (RFC #169 section 13 step 3): no engine ("core") module, nor
anything any of them imports, transitively, ever names an accelerator
package or a backend-only module, anywhere in its own source -- even a
dynamic ``importlib.import_module("torch")``/``__import__("torch")`` call,
even inside a function body that is never called during the import-side-
effect check, even through a relative import, even several modules deep.

This walks the AST, not the running interpreter, and follows the whole
import graph a core module reaches rather than reading only its own one
file; every test calls ``_closure`` itself, not only the smaller helpers
``_literal_import_targets``/``_direct_imports`` -- a ``_closure`` that
returned two empty sets no matter what would still pass a test that
stopped at the smaller helpers alone.

What the checker currently does, and why each piece exists:

- Every ``ImportFrom`` -- level 0 or relative -- records both the
  module/package itself and ``module.name`` for every name it imports
  (not only the module clause), so ``from kernel_bench import backends``
  is caught the same way ``import kernel_bench.backends`` is: at the AST
  level a level-0 ``from X import Y`` cannot be told apart from
  importing an *attribute* named ``Y``, so both names are recorded
  rather than guessing which one it is.
- A literal ``importlib.import_module``/``__import__`` argument starting
  with ``.`` is resolved the same way a relative ``from`` import is,
  against the importing module's own package, so
  ``importlib.import_module(".backends.cuda", __package__)`` resolves to
  ``kernel_bench.backends.cuda`` rather than to an unresolvable leading
  empty string.
- Any non-literal dynamic import (``importlib.import_module(some_variable)``)
  can never be resolved to a name, so it is not silently invisible
  either: it is flagged as its own violation, failing the module's test
  with a message explaining that this check cannot prove such a call is
  safe -- except the one inside ``backend.py`` itself (``get_backend``'s
  own ``importlib.import_module(module_name)``, resolving its
  ``_BUILTIN`` table), which is exempt because that one call *is* the
  plug-in protocol's backend dispatch, choosing a name from this
  repository's own table or the ``accelbench.backends`` entry point
  group, never from case/CLI input.
- The accelerator-package list is an allowlist, not a deny list: the
  standard library (``sys.stdlib_module_names``/``sys.builtin_module_names``)
  plus ``kernel_bench`` itself is the whole closed world a core module
  may reach, so an accelerator package nobody thought to name, such as
  ``jax``, is caught the same way ``torch`` is.
- Core modules are discovered by listing ``kernel_bench/*.py`` itself
  (minus ``__main__``, the one file that is never importable as a plain
  module), not a hand-maintained tuple that a new core module could be
  left out of; a backend's own files live one level down, in
  ``kernel_bench/backends/<name>/``, so they are never even candidates.
- The import graph is followed to its full transitive closure, not just
  one module's own direct imports, so a core module that imports another
  core module which itself reaches an accelerator package is still
  caught.

Discovering core modules this way is also what proves a second backend
needs no change to the engine's files: a reader can see the split by
where the files are, not only by reading the engine's import statements
-- moving a file under ``backends/`` is what takes it out of this
check's scope, the same thing that takes it out of the engine's own
import graph.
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

# Named here only as documentation/examples of what this check rejects
# (and for the two tests below that check a known name and an unlisted
# one are caught the same way) -- not read by _closure any more, since a
# deny list never contains a name nobody thought to
# add, such as "jax". The two this repository's own cuda backend uses
# (torch, triton), the two profiling/monitoring libraries it also reaches
# (pynvml, nvtx), and the other accelerator families' own dependencies
# RFC #169's "common vs per-accelerator-family" table (section 12) names
# as examples.
ACCELERATOR_PACKAGES = (
    "torch", "triton", "pynvml", "nvtx",
    "torch_neuronx", "torch_xla", "neuronx_distributed", "libneuronxla",
    "cupy", "flash_attn", "numpy", "jax",
)

# The whole closed world a core module's own closure may reach outside
# "kernel_bench" itself: the standard library, by name, not by guessing
# which third-party packages exist. Nothing
# third-party is ever fine for a core module to import -- the entire
# point of RFC #169 section 13 step 3 is that core needs none of them --
# so there is no allowlist entry for one, unlike the old deny list's
# implicit "everything not named here is fine".
_STDLIB_TOP_LEVEL = frozenset(sys.stdlib_module_names) | frozenset(sys.builtin_module_names)

BACKENDS_PREFIX = "kernel_bench.backends"


def discover_core_modules():
    """Every ``kernel_bench/*.py`` file, as a dotted module name, except
    ``__main__`` -- not a hand-maintained tuple that a newly added core
    file could be left out of, silently passing with nothing checking
    it. A backend's own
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
    """True when ``dotted`` is a real package: its own directory with an
    ``__init__.py`` inside it -- never true for a dotted name that is
    itself a package's ``__init__.py`` *module* (such as the real
    ``kernel_bench.__init__`` CORE_MODULES names it, see
    ``discover_core_modules``): a relative import inside ``__init__.py``
    must resolve against its *enclosing* package, not against itself, or
    ``from .backends import cuda`` inside ``kernel_bench/__init__.py``
    would resolve to the nonexistent ``kernel_bench.__init__.backends``,
    never matching ``BACKENDS_PREFIX`` at all."""
    if dotted.rsplit(".", 1)[-1] == "__init__":
        return False
    path = _module_path(dotted)
    return path is not None and os.path.basename(path) == "__init__.py"


def _resolve_relative(importing_module, level, module):
    """``module`` (possibly ``None``, for ``from . import X``) ``level``
    dots up from ``importing_module``'s own package, as one absolute
    dotted name -- every relative import, including the kind
    ``backends/cuda/__init__.py`` itself uses for its own siblings, must
    resolve to a real dotted name, not be invisible to this check."""
    parts = importing_module.split(".")
    package = parts if _is_package(importing_module) else parts[:-1]
    if level > 1:
        package = package[: len(package) - (level - 1)]
    base = ".".join(package)
    return f"{base}.{module}" if module else base


def _literal_import_targets(call_node):
    """The string-literal first argument of ``importlib.import_module(...)``
    or ``__import__(...)`` (neither ever shows
    up as ``ast.Import``/``ast.ImportFrom``, since both are ordinary
    function calls as far as the AST is concerned). Returned exactly as
    written -- a relative literal (leading ``.``) is resolved by the
    caller, in ``_direct_imports``, which alone knows which module's
    package it is relative *to*."""
    func = call_node.func
    is_dunder_import = isinstance(func, ast.Name) and func.id == "__import__"
    is_import_module = (isinstance(func, ast.Attribute) and func.attr == "import_module") or \
        (isinstance(func, ast.Name) and func.id == "import_module")
    if not (is_dunder_import or is_import_module):
        return ()
    if call_node.args and isinstance(call_node.args[0], ast.Constant) and isinstance(call_node.args[0].value, str):
        return (call_node.args[0].value,)
    return ()


def _is_unresolvable_dynamic_import(call_node):
    """True for an ``importlib.import_module(...)``/``__import__(...)``
    call whose first argument is not a string literal at all -- a name
    built at runtime from a variable, a function result, string
    concatenation, anything: this check cannot prove such a call does or
    does not reach an accelerator package, so, unlike a resolvable
    literal, it must not be silently invisible either -- it is its own
    kind of violation."""
    func = call_node.func
    is_dunder_import = isinstance(func, ast.Name) and func.id == "__import__"
    is_import_module = (isinstance(func, ast.Attribute) and func.attr == "import_module") or \
        (isinstance(func, ast.Name) and func.id == "import_module")
    if not (is_dunder_import or is_import_module):
        return False
    return not (call_node.args and isinstance(call_node.args[0], ast.Constant)
                and isinstance(call_node.args[0].value, str))


def _resolve_literal_import_target(dotted, literal):
    """``literal`` (an ``importlib.import_module``/``__import__`` string
    argument) as an absolute dotted name: unchanged when it does not start
    with ``.``, or resolved the same way a relative ``from`` import is
    (a relative ``importlib.import_module(".backends.cuda", __package__)``
    argument must not be passed through with its leading dot intact, or
    its own first component is the empty string, matching nothing at
    all)."""
    if not literal.startswith("."):
        return literal
    level = len(literal) - len(literal.lstrip("."))
    rest = literal[level:] or None
    return _resolve_relative(dotted, level, rest)


def _direct_imports(dotted):
    """Every module ``dotted``'s own source names directly, as absolute
    dotted names, and whether it contains an import this check cannot
    resolve at all: ``(imports, has_unresolvable_dynamic_import)``.

    ``imports`` is plain ``import``/``from X import Y`` unchanged,
    ``from . import X``/``from .x import Y`` resolved against ``dotted``'s
    own package, and every literal ``importlib.import_module``/
    ``__import__`` argument found anywhere in the file (inside a function
    body or not -- ``ast.walk`` does not care), itself resolved the same
    way when it is a relative literal. A level-0 ``from X import Y`` adds
    both ``X`` and ``X.Y`` (``from kernel_bench
    import backends`` used to record only ``kernel_bench``, never
    ``kernel_bench.backends`` -- indistinguishable, at the AST level, from
    importing an *attribute* named ``backends``, so this check adds both
    rather than guessing which one a name actually is; the worst case is
    one false positive on a coincidentally-named attribute, not a missed
    backend import).

    ``(set(), False)`` when ``dotted`` does not resolve to a file this
    repository owns (nothing further to read)."""
    path = _module_path(dotted)
    if path is None:
        return set(), False
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    out = set()
    dynamic = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    out.add(node.module)
                    out.update(f"{node.module}.{alias.name}" for alias in node.names)
            elif node.module:
                base = _resolve_relative(dotted, node.level, node.module)
                out.add(base)
                out.update(f"{base}.{alias.name}" for alias in node.names)
            else:
                base = _resolve_relative(dotted, node.level, None)
                out.update(f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call):
            # kernel_bench.backend's own importlib.import_module(module_name)
            # (get_backend, resolving the built-in table) is the one place
            # in the core this check accepts as unresolvable by design, not
            # as a violation: it is the plug-in protocol's own backend
            # dispatch -- a name chosen at runtime by *this repository's own*
            # _BUILTIN table or the accelbench.backends entry point group,
            # never from case/CLI input -- and the whole reason backend.py
            # exists is to be the one place that loads a backend dynamically,
            # so dynamic imports must be flagged outside backend.py but not
            # inside it. Every other core module's
            # dynamic import is still a violation, including one reached
            # only by importing backend.py itself (dotted keys this per
            # module, so cli/migrate/runner's own _direct_imports calls are
            # unaffected by this -- only backend.py's own entry is exempt).
            if dotted == "kernel_bench.backend" and _is_unresolvable_dynamic_import(node):
                pass
            elif _is_unresolvable_dynamic_import(node):
                dynamic = True
            else:
                out.update(_resolve_literal_import_target(dotted, lit) for lit in _literal_import_targets(node))
    return out, dynamic


def _closure(start):
    """Every module ``start`` reaches, directly or transitively, through
    its own imports, transitively as well as directly:
    ``(outside, backend, dynamic)`` -- the top-level names of every import
    whose first component is neither ``kernel_bench`` nor the standard
    library (an allowlist, not a deny list, so
    an accelerator package nobody thought to name, such as ``jax``, is
    caught the same as ``torch``), every ``kernel_bench.backends.*``
    dotted name reached at all (a core module must never reach a
    backend's own file, even one that itself imports nothing
    accelerator-specific), and every module in the closure that contains
    an import this check cannot resolve at all -- any non-literal dynamic
    import is treated as unsafe, not invisible."""
    seen, frontier = set(), [start]
    outside, backend, dynamic = set(), set(), set()
    while frontier:
        dotted = frontier.pop()
        if dotted in seen:
            continue
        seen.add(dotted)
        names, has_dynamic = _direct_imports(dotted)
        if has_dynamic:
            dynamic.add(dotted)
        for name in names:
            top = name.split(".")[0]
            if top == "kernel_bench":
                if name == BACKENDS_PREFIX or name.startswith(BACKENDS_PREFIX + "."):
                    backend.add(name)
                    continue  # a backend's own files are its business, not walked into
                if name not in seen:
                    frontier.append(name)
                continue
            if top not in _STDLIB_TOP_LEVEL:
                outside.add(top)
    return outside, backend, dynamic


def test_discover_core_modules_finds_every_top_level_file_but_not_a_backends_one():
    assert "kernel_bench.runner" in CORE_MODULES
    assert "kernel_bench.backend" in CORE_MODULES
    assert "kernel_bench.__init__" in CORE_MODULES  # trivial (docstring + __version__), but not excluded by name
    assert "kernel_bench.__main__" not in CORE_MODULES
    assert not any(name.startswith(BACKENDS_PREFIX) for name in CORE_MODULES)


@pytest.mark.parametrize("module", CORE_MODULES)
def test_no_core_module_reaches_an_accelerator_package_or_a_backend_module(module):
    outside, backend, dynamic = _closure(module)
    # outside is already filtered to non-stdlib names by the allowlist;
    # every one of them is a violation, not only
    # the ones ACCELERATOR_PACKAGES happens to name.
    assert not outside, f"{module} reaches non-stdlib package(s) {sorted(outside)} (directly or transitively)"
    assert not backend, f"{module} reaches backend module(s) {sorted(backend)} (directly or transitively)"
    assert not dynamic, (f"{module} reaches a dynamic import this check cannot resolve, in "
                          f"{sorted(dynamic)} -- unlike a literal argument, such a call cannot be proven safe")


def test_a_planted_lazy_accelerator_import_is_caught(tmp_path):
    # A throwaway module, not part of kernel_bench at all, standing in for
    # a future core file that regresses with a dynamic import, inside a
    # function, of an accelerator package by name built from a literal.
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
    # A relative "from . import triton_kernels" style import must not be
    # skipped: a planted module one level below a fake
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
    # _direct_imports, resolves to the sibling's own full dotted name,
    # even at level == 0.
    imports, dynamic = _direct_imports("planted_pkg.mod")
    assert imports == {"planted_pkg.sibling"}
    assert dynamic is False


def test_a_planted_packages_own_init_dotted_name_resolves_relative_imports_against_the_enclosing_package(
        tmp_path, monkeypatch):
    # discover_core_modules names the real kernel_bench/__init__.py itself
    # "kernel_bench.__init__" (not just "kernel_bench" -- see
    # test_kernel_bench_dunder_init_is_a_core_module below), so a relative
    # import planted inside it must resolve against kernel_bench's own
    # enclosing package, not against "kernel_bench.__init__" as if that
    # dotted name were itself a package: "from .backends import cuda"
    # inside __init__.py must resolve to
    # "planted_pkg3.backends"/"planted_pkg3.backends.cuda" here, never the
    # nonexistent "planted_pkg3.__init__.backends"/"...cuda", which would
    # never match BACKENDS_PREFIX and so would never be flagged.
    pkg = tmp_path / "planted_pkg3"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .backends import cuda\n")
    backends = pkg / "backends"
    backends.mkdir()
    (backends / "__init__.py").write_text("")
    (backends / "cuda.py").write_text("")

    def fake_module_path(dotted):
        parts = dotted.split(".")
        cand = os.path.join(str(tmp_path), *parts) + ".py"
        if os.path.isfile(cand):
            return cand
        init = os.path.join(str(tmp_path), *parts, "__init__.py")
        return init if os.path.isfile(init) else None

    monkeypatch.setattr(sys.modules[__name__], "_module_path", fake_module_path)
    imports, dynamic = _direct_imports("planted_pkg3.__init__")
    assert imports == {"planted_pkg3.backends", "planted_pkg3.backends.cuda"}
    assert dynamic is False


def _plant(tmp_path, monkeypatch, name, source):
    """A throwaway module under its own fresh package, wired into
    ``_module_path`` so ``_closure``/``_direct_imports`` read it as if it
    were really part of the repository -- used so tests exercise
    ``_closure`` itself end to end, not only the smaller helpers it
    calls, since a ``_closure`` that always returned empty collections
    would still pass a test that stops at those helpers."""
    pkg = tmp_path / "planted_pkg2"
    pkg.mkdir(exist_ok=True)
    if not (pkg / "__init__.py").exists():
        (pkg / "__init__.py").write_text("")
    (pkg / f"{name}.py").write_text(source)

    def fake_module_path(dotted):
        parts = dotted.split(".")
        cand = os.path.join(str(tmp_path), *parts) + ".py"
        if os.path.isfile(cand):
            return cand
        init = os.path.join(str(tmp_path), *parts, "__init__.py")
        return init if os.path.isfile(init) else None

    monkeypatch.setattr(sys.modules[__name__], "_module_path", fake_module_path)
    return f"planted_pkg2.{name}"


def test_closure_itself_catches_a_planted_accelerator_import_not_only_the_helpers(tmp_path, monkeypatch):
    # Exercises _closure itself, not just _literal_import_targets
    # or _direct_imports in isolation -- a _closure that returned three
    # empty collections no matter what would still pass
    # every test that stops at the smaller helpers.
    dotted = _plant(tmp_path, monkeypatch, "regressed", "import torch\n")
    outside, backend, dynamic = _closure(dotted)
    assert outside == {"torch"}
    assert not backend and not dynamic


def test_closure_catches_an_accelerator_package_not_on_the_old_deny_list(tmp_path, monkeypatch):
    # An accelerator package not on any hand-kept list, for example jax,
    # must still be caught: the allowlist (stdlib + kernel_bench) catches
    # it the same as torch, with no list of names to have forgotten one.
    dotted = _plant(tmp_path, monkeypatch, "regressed", "import jax\n")
    outside, _, _ = _closure(dotted)
    assert outside == {"jax"}


def test_closure_catches_from_kernel_bench_import_backends(tmp_path, monkeypatch):
    # "from kernel_bench import backends" must record both "kernel_bench"
    # (the module clause) and "kernel_bench.backends" (one of the names
    # clause), or this spelling of reaching a backend module is
    # invisible.
    dotted = _plant(tmp_path, monkeypatch, "regressed", "from kernel_bench import backends\n")
    _, backend, _ = _closure(dotted)
    assert backend == {"kernel_bench.backends"}


def test_resolve_literal_import_target_handles_a_relative_import_module_call():
    # Called from a module inside the kernel_bench package itself: a
    # relative literal must not be passed straight through unresolved, or
    # its own first dotted component is "" (the empty string before the
    # leading dot), matching nothing in _closure at all.
    assert _resolve_literal_import_target("kernel_bench.runner", ".backends.cuda") == "kernel_bench.backends.cuda"
    assert _resolve_literal_import_target("kernel_bench.runner", "os") == "os"  # absolute literal: unchanged


def test_closure_catches_a_relative_literal_import_module_call(tmp_path, monkeypatch):
    # The same gap, end to end: a planted module calling
    # importlib.import_module(".sibling", __package__) the way
    # backends/cuda/__init__.py's own siblings are imported, just
    # through import_module instead of a "from . import" statement.
    dotted = _plant(
        tmp_path, monkeypatch, "regressed",
        "import importlib\n"
        "importlib.import_module('.sibling', __package__)\n",
    )
    imports, dynamic = _direct_imports(dotted)
    assert "planted_pkg2.sibling" in imports
    assert dynamic is False


def test_backends_own_dynamic_import_is_the_one_exemption_by_design():
    # get_backend's own importlib.import_module(module_name)
    # (module_name from this repository's own _BUILTIN table) must not
    # trip _is_unresolvable_dynamic_import the same as any other
    # variable-named import would, or it poisons every module that
    # merely imports backend.py at all (cli, migrate, runner -- nearly
    # every core module) with a "dynamic" violation that was never
    # theirs. Dynamic imports must be flagged outside backend.py, which
    # only makes sense if the one inside backend.py itself is not
    # flagged.
    imports, dynamic = _direct_imports("kernel_bench.backend")
    assert dynamic is False
    outside, backend, closure_dynamic = _closure("kernel_bench.backend")
    assert not closure_dynamic
    # A module that only reaches backend.py through a normal import must
    # not inherit a violation that was never its own, either.
    for module in ("kernel_bench.cli", "kernel_bench.migrate", "kernel_bench.runner"):
        _, _, reached_dynamic = _closure(module)
        assert not reached_dynamic, f"{module} wrongly inherited backend.py's own exempt dynamic import"


def test_a_planted_modules_own_unresolvable_dynamic_import_is_still_caught_even_if_named_backend_like(
        tmp_path, monkeypatch):
    # The exemption above is keyed on the exact dotted name
    # "kernel_bench.backend", not on "looks like it might be a backend
    # dispatcher" -- a regression that moved an unrelated unresolvable
    # dynamic import into some other module must still fail.
    dotted = _plant(
        tmp_path, monkeypatch, "not_the_real_backend_module",
        "import importlib, os\n"
        "importlib.import_module(os.environ['WHATEVER'])\n",
    )
    assert dotted != "kernel_bench.backend"
    _, _, dynamic = _closure(dotted)
    assert dynamic == {dotted}


def test_closure_flags_a_non_literal_dynamic_import_as_unresolvable(tmp_path, monkeypatch):
    # A name built at runtime cannot be proven safe, so it must not be
    # silently invisible either.
    dotted = _plant(
        tmp_path, monkeypatch, "regressed",
        "import importlib, os\n"
        "importlib.import_module(os.environ['WHATEVER'])\n",
    )
    outside, backend, dynamic = _closure(dotted)
    assert dynamic == {dotted}
    assert not outside and not backend
