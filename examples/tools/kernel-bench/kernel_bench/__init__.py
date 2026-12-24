"""kernel-bench: measure, tune and profile single accelerator kernels.

One CLI (``python -m kernel_bench``) with the modes ``bench``, ``tune``,
``profile``, ``compare`` and ``list``, and one result record (JSON Lines,
see ``record.py``). The modules ``record``, ``shapes``, ``schedule``,
``stats``, ``compare`` and ``inputs.parse_distribution`` import no
accelerator library, so they can be used and tested on a machine with no
GPU; everything else needs the backend's libraries (PyTorch with CUDA for the
``cuda`` backend).
"""

__version__ = "0.1.0"
