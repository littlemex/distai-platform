"""kernel-bench: measure, tune and profile single accelerator kernels.

One CLI (``python -m kernel_bench``) with the modes ``bench``, ``tune``,
``profile``, ``compare`` and ``list``, and one result record (JSON Lines,
see ``record.py``). ``--backend`` (default ``cuda``) picks which
``backend.Backend`` runs a case (RFC #169 sections 1 and 3): the engine
(``runner.py``, ``schedule.py``, ``timing.py``, ``implementation.py``) is
standard library only (``tests/unit/test_core_imports.py`` checks this
statically) and never imports PyTorch or Triton itself; a backend's own
module does, lazily, inside the functions that touch the device, so the
whole bench/compare/migrate path is testable on a machine with no GPU at
all (a fake CPU backend, ``tests/unit/fake_cpu_backend``). Running a
measurement for real needs the chosen backend's own libraries (PyTorch
with CUDA for ``cuda``); ``compare`` and ``migrate`` need only the
standard library, backend or none.
"""

__version__ = "0.1.0"
