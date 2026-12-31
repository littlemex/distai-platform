"""Image build check of one toolchain environment; needs no GPU.

``python -m kernel_bench.backends.cuda.selfcheck --toolchain upstream|tlx``
fails (exit status 1) unless the environment is the one the Dockerfile
meant to build: Python 3.12, the pinned torch, exactly one distribution
providing the ``triton`` package and it the expected one, TLX importable
only where expected, FlashAttention 4 and the CuTe DSL installed, and
every third-party file present with its pinned SHA-256.

Checks what a CUDA/Triton toolchain environment pins (torch, triton,
TLX); moved here from the top of ``kernel_bench`` (review finding 8,
round 2 -- it is backend content by the same test the rest of this
package applies, not a core module that happens to also need torch and
triton, and it was never reachable from a CPU-only environment anyway).
"""

import argparse
import importlib.metadata as md
import importlib.util
import os
import sys

from . import envinfo
from ... import third_party

EXPECTED_TORCH = "2.16.0"
EXPECTED_UPSTREAM_TRITON = "3.9.0"


def main(argv=None):
    p = argparse.ArgumentParser(prog="kernel_bench.backends.cuda.selfcheck")
    p.add_argument("--toolchain", choices=("upstream", "tlx"), required=True)
    opts = p.parse_args(argv)
    problems = []

    def expect(ok, text):
        print(("ok:   " if ok else "FAIL: ") + text)
        if not ok:
            problems.append(text)

    expect(sys.version_info[:2] == (3, 12), f"Python 3.12 (is {sys.version.split()[0]})")
    expect(md.version("torch").split("+")[0] == EXPECTED_TORCH, f"torch {EXPECTED_TORCH} (is {md.version('torch')})")
    dists = envinfo.triton_distributions()
    expect(len(dists) == 1, f"exactly one distribution provides triton (found {dists})")
    triton_version = md.version("triton")
    if opts.toolchain == "upstream":
        expect(triton_version == EXPECTED_UPSTREAM_TRITON,
               f"triton {EXPECTED_UPSTREAM_TRITON} (is {triton_version})")
        expect(importlib.util.find_spec("triton.language.extra.tlx") is None, "no TLX in upstream Triton")
    else:
        commit = third_party.pin("tlx-compiler")["commit"]
        expect(f"git{commit[:8]}" in triton_version,
               f"triton built from the fork at {commit[:8]} (is {triton_version})")
        import triton.language.extra.tlx as tlx  # noqa: F401

        expect(hasattr(tlx, "async_task"), "triton.language.extra.tlx imports")
    for dist in ("flash-attn-4", "nvidia-cutlass-dsl", "quack-kernels"):
        try:
            version = md.version(dist)
        except md.PackageNotFoundError:
            version = None
        expect(version is not None, f"{dist} installed ({version})")
    for row in third_party.read_pins(os.path.join(third_party.directory(), "sources.tsv")):
        if row["kind"] != "file":
            continue
        path = os.path.join(third_party.directory(), row["file"])
        ok = os.path.exists(path) and third_party.sha256_of(path) == row["sha256"]
        expect(ok, f"{row['file']} matches its pinned SHA-256")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
