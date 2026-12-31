"""The CPU-side modules are usable on a CPU-only host: importing them pulls
in neither torch nor triton."""

import os
import subprocess
import sys

from conftest import CPU_MODULES, SEARCH_PATH

CODE = (
    "import importlib, sys\n"
    f"for m in {CPU_MODULES!r}:\n"
    "    importlib.import_module('kernel_bench.' + m)\n"
    "heavy = sorted(m for m in ('torch', 'triton') if m in sys.modules)\n"
    "print(','.join(heavy))\n"
)


def test_cpu_modules_do_not_import_torch_or_triton():
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(SEARCH_PATH))
    out = subprocess.run([sys.executable, "-c", CODE], env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"imported at module load: {out.stdout.strip()}"


# Review finding 9, round 2 (second strict round): "the subprocess test
# with blocked packages requested in round 1" -- test_a_planted_lazy_
# accelerator_import_is_caught in test_core_imports.py proves the static
# AST check would catch a regression, but that is a check against the
# source text, not against what actually happens when the modules run.
# This installs a sys.meta_path finder that makes torch/triton genuinely
# unimportable (ModuleNotFoundError, not merely absent from sys.modules
# by chance) before importing every CPU module, so a module that reaches
# either -- even one that would have imported successfully in this
# environment -- is caught by a hard failure instead of this test
# depending on torch/triton happening not to be installed on the runner.
_BLOCKED_CODE = (
    "import importlib, importlib.abc, sys\n"
    "\n"
    "_BLOCKED = ('torch', 'triton')\n"
    "\n"
    "class _Blocker(importlib.abc.MetaPathFinder):\n"
    "    def find_spec(self, name, path, target=None):\n"
    "        if name in _BLOCKED or name.split('.')[0] in _BLOCKED:\n"
    "            raise ModuleNotFoundError(f'blocked for this test: {name}')\n"
    "        return None\n"
    "\n"
    "sys.meta_path.insert(0, _Blocker())\n"
    f"for m in {CPU_MODULES!r}:\n"
    "    importlib.import_module('kernel_bench.' + m)\n"
    "print('ok')\n"
)


def test_cpu_modules_import_cleanly_even_when_torch_and_triton_are_genuinely_unimportable():
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(SEARCH_PATH))
    out = subprocess.run([sys.executable, "-c", _BLOCKED_CODE], env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"
