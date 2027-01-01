"""The one closed vocabulary of distribution names every backend's own
toolchain collection and ``export``'s own pypi.org/files.pythonhosted.org
allow list both need, kept here -- not in any ``kernel_bench.backends.*``
module -- because the engine/backend boundary (see ``backend.py``'s module
docstring and ``tests/unit/test_core_imports.py``) lets a backend import an
engine module but never the other way around: ``export.py`` is a core
module and must stay stdlib-only, so this single list has to live on the
engine side for both of them to share it without either copy drifting from
the other or the engine reaching into a backend package.

A Neuron backend's own ``envinfo.py`` would import this exact tuple too,
the same way ``kernel_bench.backends.cuda.envinfo`` does, rather than
hand-writing its own.
"""

# Distributions whose versions a backend's toolchain collection records, and
# the only distribution names ``export``'s pypi.org/files.pythonhosted.org
# source-uri check ever allows.
PACKAGES = (
    "torch",
    "triton",
    "flash-attn-4",
    "nvidia-cutlass-dsl",
    "nvidia-cutlass-dsl-libs-base",
    "quack-kernels",
    "apache-tvm-ffi",
    "cuda-bindings",
    "cuda-toolkit",
    "nvidia-cublas",
    "nvidia-cudnn-cu13",
    "numpy",
)
