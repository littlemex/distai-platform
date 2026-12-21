# LLDB with the NVIDIA GPU plugin, built from a pinned commit of the fork
# that carries the backend (it is not in an LLVM release yet; see README.md).
#
# Stage 1 (build) compiles LLDB and two small CUDA programs on the CUDA
# development image. Stage 2 (runtime) is plain Ubuntu with only the shared
# libraries LLDB links against, plus nvdisasm for SASS disassembly. The
# runtime image sets no NVIDIA_VISIBLE_DEVICES, so a Pod that requests no GPU
# sees none; a Pod that requests nvidia.com/gpu gets the driver's libcuda and
# libcudadebugger from the NVIDIA container toolkit.

ARG CUDA_DEVEL_IMAGE=nvidia/cuda:13.2.1-devel-ubuntu24.04@sha256:44a9504c6dfb50b1241464241b02a93871928f373de6f5a644cf5fe9f080aa63
ARG RUNTIME_IMAGE=ubuntu:noble-20261214@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
# The fork commit, declared once here and used by both stages.
ARG LLVM_FORK_COMMIT=ebc66f262920ab78385b12fb42be1c9e37a57dfb

FROM ${CUDA_DEVEL_IMAGE} AS build

ARG LLVM_FORK_REPO=https://github.com/clayborg/llvm-project.git
ARG LLVM_FORK_COMMIT
ARG BUILD_JOBS=8
ARG LINK_JOBS=2
# Real SASS for these architectures plus PTX for the newest one; no code for
# GPUs below sm_80. Only sm_120 has been exercised with this example.
ARG CUDA_GENCODE="-gencode arch=compute_80,code=sm_80 -gencode arch=compute_89,code=sm_89 -gencode arch=compute_90,code=sm_90 -gencode arch=compute_100,code=sm_100 -gencode arch=compute_120,code=sm_120 -gencode arch=compute_120,code=compute_120"

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates git cmake ninja-build g++ python3 python3-dev swig \
      libedit-dev libncurses-dev liblzma-dev libxml2-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*

RUN git init -q /src/llvm-project \
 && git -C /src/llvm-project remote add origin "${LLVM_FORK_REPO}" \
 && git -C /src/llvm-project fetch -q --depth 1 origin "${LLVM_FORK_COMMIT}" \
 && git -C /src/llvm-project checkout -q FETCH_HEAD \
 && test "$(git -C /src/llvm-project rev-parse HEAD)" = "${LLVM_FORK_COMMIT}"

# Every optional dependency is forced ON so that a missing development package
# fails the configure step instead of silently producing a smaller LLDB.
# X86 and NVPTX only: the image debugs x86_64 processes and NVIDIA GPUs, and
# was built and run on x86_64 nodes only.
RUN cmake -G Ninja -S /src/llvm-project/llvm -B /build \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX=/opt/lldb \
      -DLLVM_ENABLE_PROJECTS="clang;lldb" \
      -DLLVM_TARGETS_TO_BUILD="X86;NVPTX" \
      -DLLVM_ENABLE_ASSERTIONS=OFF \
      -DLLVM_INCLUDE_TESTS=OFF \
      -DLLVM_INCLUDE_BENCHMARKS=OFF \
      -DLLVM_INCLUDE_EXAMPLES=OFF \
      -DLLVM_PARALLEL_LINK_JOBS="${LINK_JOBS}" \
      -DLLDB_INCLUDE_TESTS=OFF \
      -DLLDB_ENABLE_NVGPU_PLUGIN=ON \
      -DLLDB_ENABLE_PYTHON=ON \
      -DPython3_EXECUTABLE=/usr/bin/python3 \
      -DLLDB_ENABLE_LIBEDIT=ON \
      -DLLDB_ENABLE_CURSES=ON \
      -DLLDB_ENABLE_LZMA=ON \
      -DLLDB_ENABLE_LIBXML2=ON \
 && ninja -C /build -j "${BUILD_JOBS}" \
      install-lldb install-lldb-server install-liblldb \
      install-lldb-argdumper install-lldb-python-scripts \
 && rm -rf /build

COPY src/ /src/gpu-debug/
RUN mkdir -p /opt/gpu-debug/bin \
 && nvcc -G -g ${CUDA_GENCODE} -o /opt/gpu-debug/bin/illegal-address-debug /src/gpu-debug/illegal-address.cu \
 && nvcc -lineinfo ${CUDA_GENCODE} -o /opt/gpu-debug/bin/illegal-address /src/gpu-debug/illegal-address.cu \
 && nvcc -lineinfo ${CUDA_GENCODE} -o /opt/gpu-debug/bin/gpu-heartbeat /src/gpu-debug/gpu-heartbeat.cu \
 && cp /src/gpu-debug/*.cu /opt/gpu-debug/

FROM ${RUNTIME_IMAGE} AS runtime

ARG LLVM_FORK_COMMIT

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 libpython3.12t64 libedit2 libncurses6 libncursesw6 liblzma5 \
      libxml2 zlib1g procps \
 && rm -rf /var/lib/apt/lists/*

COPY --from=build /opt/lldb /opt/lldb
COPY --from=build /opt/gpu-debug /opt/gpu-debug
# LLDB looks for nvdisasm on PATH and then in /usr/local/cuda/bin.
COPY --from=build /usr/local/cuda/bin/nvdisasm /usr/local/cuda/bin/nvdisasm

ENV PATH=/opt/lldb/bin:/opt/gpu-debug/bin:${PATH} \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility

# Fail the build if LLDB cannot start in this image: every shared library it
# and its Python module need must resolve here, not only in the build stage.
RUN missing="$(ldd /opt/lldb/bin/lldb /opt/lldb/bin/lldb-server /opt/lldb/lib/liblldb.so.* /usr/local/cuda/bin/nvdisasm | grep 'not found' || true)" \
 && if [ -n "${missing}" ]; then echo "${missing}"; exit 1; fi \
 && lldb --version | tee /dev/stderr | grep -q "${LLVM_FORK_COMMIT}" \
 && PYTHONPATH="$(lldb -P)" python3 -c 'import lldb; print(lldb.SBDebugger.GetVersionString())'

RUN install -d -o 1000 -g 1000 /work
WORKDIR /work
# UID 1000 is the "ubuntu" user of the base image; the Pods of README.md run
# as the same UID.
USER 1000:1000
CMD ["sleep", "infinity"]
