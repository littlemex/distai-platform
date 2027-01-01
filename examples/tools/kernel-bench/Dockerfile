# kernel-bench: one image, one Python environment per toolchain (README.md).
#
#   /opt/venvs/upstream  PyTorch, upstream Triton, FlashAttention 4, CuTe DSL
#   /opt/venvs/tlx       the same packages, with Triton replaced by the
#                        facebookexperimental/triton fork (TLX), built from
#                        source in the tlx-build stage
#
# Two Triton builds cannot share one environment: both install the Python
# package "triton", and the one installed last overwrites the other's files.
# Every installation with pip below therefore passes --no-deps (and
# --require-hashes for the locks), so nothing pulls a second triton, and
# kernel_bench.backends.cuda.selfcheck fails the build if an environment holds anything
# other than its one Triton.
#
# What is checked here, and what is not: the Python packages are checked
# against the SHA-256 of the locks, the fork is checked out at its full
# commit, and the third-party kernel files (not vendored in this repository)
# are fetched at their pinned commit and checked against the SHA-256 of
# third_party/sources.tsv. The LLVM build and the NVIDIA tools that the
# fork's setup.py downloads while building are NOT checked by this
# repository; see the tlx-build stage below and "Known issues" in README.md.

ARG CUDA_DEVEL_IMAGE=nvidia/cuda:13.2.1-devel-ubuntu24.04@sha256:44a9504c6dfb50b1241464241b02a93871928f373de6f5a644cf5fe9f080aa63

FROM ${CUDA_DEVEL_IMAGE} AS tlx-build
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG BUILD_JOBS=8

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates git build-essential python3-venv python3-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*

COPY third_party/sources.tsv requirements/tlx-build.lock /src/kernel-bench/

RUN python3 -m venv /opt/build-venv \
 && /opt/build-venv/bin/pip install --no-cache-dir --no-deps --require-hashes -r /src/kernel-bench/tlx-build.lock

# The fork at the commit of the "git tlx-compiler" row; the TLX tutorial files
# of the runtime stage come from the same commit.
RUN read -r repo commit < <(awk -F'\t' '$1 == "git" && $2 == "tlx-compiler" {print $3, $4}' /src/kernel-bench/sources.tsv) \
 && test "${#commit}" -eq 40 \
 && git init -q /src/triton \
 && git -C /src/triton remote add origin "https://github.com/${repo}.git" \
 && git -C /src/triton fetch -q --depth 1 origin "${commit}" \
 && git -C /src/triton checkout -q FETCH_HEAD \
 && test "$(git -C /src/triton rev-parse HEAD)" = "${commit}"

# The fork's setup.py downloads the LLVM build and the NVIDIA tools (ptxas,
# cuobjdump, nvdisasm, ...) that the fork itself pins at this commit
# (cmake/llvm-hash.txt, cmake/nvidia-toolchain-version.json). Their versions
# are fixed by the commit, but their files are not checked against a SHA-256
# here: this is the one download of the build that this repository does not
# verify (README.md, "Known issues").
# setup.py runs `cmake` (and CMake runs `ninja`) from PATH; both come from
# tlx-build.lock, so the build venv's bin goes first on PATH.
RUN cd /src/triton \
 && PATH="/opt/build-venv/bin:${PATH}" MAX_JOBS="${BUILD_JOBS}" TRITON_HOME=/src/triton-home \
    /opt/build-venv/bin/pip wheel --no-cache-dir --no-deps --no-build-isolation -w /wheels . \
 && ls /wheels/triton-*.whl

FROM ${CUDA_DEVEL_IMAGE} AS runtime
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# The Nsight Systems and Nsight Compute releases that the CUDA 13.2.1
# packages cuda-nsight-systems-13-2 and cuda-nsight-compute-13-2 (the CUDA
# release of the base image) depend on, from the CUDA apt repository the base
# image is configured with.
ARG NSIGHT_SYSTEMS_VERSION=2025.6.3
ARG NSIGHT_SYSTEMS_PACKAGE_VERSION=2025.6.3.541-256337736014v0
ARG NSIGHT_COMPUTE_VERSION=2026.1.1
ARG NSIGHT_COMPUTE_PACKAGE_VERSION=2026.1.1.2-1

# build-essential and python3-dev stay in the image: Triton compiles a small
# C launcher with the host compiler and the Python headers when it first
# loads a kernel.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates curl build-essential python3-venv python3-dev \
      "nsight-systems-${NSIGHT_SYSTEMS_VERSION}=${NSIGHT_SYSTEMS_PACKAGE_VERSION}" \
      "nsight-compute-${NSIGHT_COMPUTE_VERSION}=${NSIGHT_COMPUTE_PACKAGE_VERSION}" \
 && rm -rf /var/lib/apt/lists/*

ENV KERNEL_BENCH_NSYS=/opt/nvidia/nsight-systems/${NSIGHT_SYSTEMS_VERSION}/bin/nsys \
    KERNEL_BENCH_NCU=/opt/nvidia/nsight-compute/${NSIGHT_COMPUTE_VERSION}/ncu \
    KERNEL_BENCH_THIRD_PARTY=/opt/kernel-bench/third_party \
    PYTHONPATH=/opt/kernel-bench \
    PYTHONDONTWRITEBYTECODE=1

RUN "${KERNEL_BENCH_NSYS}" --version && "${KERNEL_BENCH_NCU}" --version

# Third-party sources, each checked against the SHA-256 of sources.tsv.
COPY third_party/sources.tsv /opt/kernel-bench/third_party/sources.tsv
RUN cd /opt/kernel-bench/third_party \
 && awk -F'\t' '$1 == "file"' sources.tsv | while IFS=$'\t' read -r kind name repo commit path sha file; do \
      echo "fetching ${name}: ${repo}@${commit} ${path}"; \
      curl -fsSL --retry 3 -o "${file}" "https://raw.githubusercontent.com/${repo}/${commit}/${path}" || exit 1; \
    done \
 && awk -F'\t' '$1 == "file" {print $6 "  " $7}' sources.tsv | sha256sum -c -

COPY requirements/ /opt/kernel-bench/requirements/

RUN python3 -m venv /opt/venvs/upstream \
 && /opt/venvs/upstream/bin/pip install --no-cache-dir --no-deps --require-hashes \
      -r /opt/kernel-bench/requirements/upstream.lock \
 && /opt/venvs/upstream/bin/pip check \
 && /opt/venvs/upstream/bin/pip list --format=freeze > /opt/venvs/upstream/kernel-bench-freeze.txt

# tlx.lock is upstream.lock without triton; the fork's wheel provides it. pip
# check is not run here: it reports that torch wants triton~=3.9.0, which is
# the replacement this environment exists for.
COPY --from=tlx-build /wheels/ /tmp/wheels/
RUN python3 -m venv /opt/venvs/tlx \
 && /opt/venvs/tlx/bin/pip install --no-cache-dir --no-deps --require-hashes \
      -r /opt/kernel-bench/requirements/tlx.lock \
 && /opt/venvs/tlx/bin/pip install --no-cache-dir --no-deps /tmp/wheels/triton-*.whl \
 && rm -rf /tmp/wheels \
 && /opt/venvs/tlx/bin/pip list --format=freeze > /opt/venvs/tlx/kernel-bench-freeze.txt

COPY kernel_bench/ /opt/kernel-bench/kernel_bench/

RUN /opt/venvs/upstream/bin/python -m kernel_bench.backends.cuda.selfcheck --toolchain upstream \
 && /opt/venvs/tlx/bin/python -m kernel_bench.backends.cuda.selfcheck --toolchain tlx

RUN install -d -o 1000 -g 1000 /work /results
WORKDIR /work
# UID 1000 is the "ubuntu" user of the Ubuntu base; the Jobs run as it.
USER 1000:1000
CMD ["/opt/venvs/upstream/bin/python", "-m", "kernel_bench", "list"]
