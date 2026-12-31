"""Backends (RFC #169 sections 1 and 3): everything that is specific to one
accelerator, found by name through ``kernel_bench.backend.get_backend``.
This package itself has no content of its own; ``cuda/`` is the one
backend this repository ships (looked up through the built-in table, not
through an entry point) -- every CUDA/Triton-specific module (``impls``,
``triton_kernels``, ``envinfo``, ``clocks``, ``accuracy``, ``profile``, the
input-filling half of ``inputs``) lives inside it, not at the top of
``kernel_bench`` (review finding 2, round 2) -- and a test's fake CPU
backend lives outside this package entirely, in its own separate test
package (``tests/unit/fake_cpu_backend``), the same as a real plug-in
distributed separately would.
"""
