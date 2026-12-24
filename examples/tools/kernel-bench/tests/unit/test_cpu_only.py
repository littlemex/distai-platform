"""The record, schedule, shapes and flops modules are usable on a CPU-only
host: importing them pulls in neither torch nor triton."""

import os
import subprocess
import sys

from conftest import SEARCH_PATH

CODE = (
    "import sys\n"
    "import kbench.record, kbench.schedule, kbench.shapes, kbench.flops\n"
    "heavy = sorted(m for m in ('torch', 'triton') if m in sys.modules)\n"
    "print(','.join(heavy))\n"
)


def test_cpu_modules_do_not_import_torch_or_triton():
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(SEARCH_PATH))
    out = subprocess.run([sys.executable, "-c", CODE], env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"imported at module load: {out.stdout.strip()}"
