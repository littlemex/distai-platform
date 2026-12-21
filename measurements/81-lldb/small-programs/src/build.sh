#!/bin/bash
# Build LLDB with the NVIDIA GPU plugin from clayborg/llvm-project meta-nvidia.
set -euo pipefail
SHA=ebc66f262920ab78385b12fb42be1c9e37a57dfb
ROOT=/var/lib/dp81/a1work
SRC=$ROOT/llvm-project
BLD=$ROOT/build
PREFIX=/opt/lldb-nvgpu
mkdir -p $ROOT
if [ ! -d $SRC/.git ]; then
  git init -q $SRC
  git -C $SRC remote add origin https://github.com/clayborg/llvm-project.git
fi
git -C $SRC fetch --depth 1 origin $SHA
git -C $SRC checkout -q FETCH_HEAD
git -C $SRC log -1 --format='%H %cd'
PY=$(command -v python3)
mkdir -p $BLD
cd $BLD
cmake -G Ninja $SRC/llvm \
  -DCMAKE_BUILD_TYPE=Release \
  -DLLVM_ENABLE_PROJECTS="clang;lldb" \
  -DLLVM_TARGETS_TO_BUILD="X86;NVPTX" \
  -DLLVM_ENABLE_ASSERTIONS=OFF \
  -DLLDB_ENABLE_NVGPU_PLUGIN=ON \
  -DLLDB_ENABLE_PYTHON=ON \
  -DPython3_EXECUTABLE=$PY \
  -DLLDB_ENABLE_LIBEDIT=ON \
  -DLLDB_ENABLE_CURSES=ON \
  -DLLDB_ENABLE_LZMA=ON \
  -DLLDB_INCLUDE_TESTS=ON \
  -DLLVM_INCLUDE_TESTS=ON \
  -DNVGPU_NVCC_PATH=/usr/local/cuda/bin/nvcc \
  -DNVGPU_DISASSEMBLER_PATH=/usr/local/cuda/bin/nvdisasm \
  -DCMAKE_INSTALL_PREFIX=$PREFIX \
  -DLLVM_PARALLEL_LINK_JOBS=16 \
  2>&1 | tee $ROOT/cmake.log | tail -30
time ninja -j ${JOBS:-96} lldb lldb-server liblldb lldb-python-scripts 2>&1 | tail -5
time ninja -j ${JOBS:-96} install-lldb install-lldb-server install-liblldb install-lldb-python-scripts 2>&1 | tail -5 || true
