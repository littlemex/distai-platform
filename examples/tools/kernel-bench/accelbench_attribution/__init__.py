"""accelbench_attribution: the workload-side attribution tools of RFC #169
section 14 -- turning "this step was slow" into "these kernels (GPU) and
these CPU functions, in this step and phase".

``nsys-step-attribution`` (``nsys_attribution.py``) and
``cpu-step-attribution`` (``cpu_attribution.py``) are both CPU-only: they
read a profiler's own output after the fact and need no GPU, no torch and
no NVTX bindings. Like the stdlib-only core of ``kernel_bench/`` (RFC #169
section 1), this package imports nothing beyond the Python standard
library (``sqlite3``, ``json``, ``re``, ...): see ``../README.md``'s
"Running the tests" for why this extends the core's own stdlib-only rule
to this package too. This package sits alongside the schema that defines
its derived-file shape (``kernel_bench/ids.py`` and
``kernel_bench/schemas/``); if that schema's own ownership changes, this
package's placement may move with it.
"""
