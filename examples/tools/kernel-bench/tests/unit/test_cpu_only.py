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
