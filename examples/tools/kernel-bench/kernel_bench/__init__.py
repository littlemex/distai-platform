"""kernel-bench: measure, tune and profile single accelerator kernels.

One CLI (``python -m kernel_bench``) with the modes ``bench``, ``tune``,
``profile``, ``compare`` and ``list``, and one result record (JSON Lines,
see ``record.py``). Only ``triton_kernels`` imports an accelerator library
when it is loaded; the other modules import PyTorch and Triton inside the
functions that touch the device, and take the device operations as
arguments, so that the measurement logic can be tested on a machine with no
GPU. Running a measurement needs the backend's libraries (PyTorch with CUDA
for the ``cuda`` backend); ``compare`` needs only the standard library.
"""

__version__ = "0.1.0"
