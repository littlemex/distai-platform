#!/bin/bash
set -euxo pipefail
cd /root/cap
echo "cf269ec208c61ffab3ab265e23935ed86e82bafadb63753aa93d87749a50a9c9  lldb-nvgpu.tar.zst" | sha256sum -c -
command -v zstd || (apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq zstd)
rm -rf /opt/lldb /opt/lldb-nvgpu && zstd -dc lldb-nvgpu.tar.zst | tar -xf - -C /opt && mv /opt/lldb-nvgpu /opt/lldb
apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq tmux
cp /root/cap/tmux.conf /root/.tmux.conf
mkdir -p /root/cap/out /root/cap/bin /cores
nvcc -G -g -gencode arch=compute_120,code=sm_120 -o /root/cap/bin/illegal-address-debug /root/cap/src/illegal-address.cu
python3 -m venv --system-site-packages /root/tlxvenv && /root/tlxvenv/bin/pip install -q triton-utlx==3.9.0.post26
. /root/cap/env.sh
lldb --version; tmux -V
nvidia-smi --query-gpu=name,driver_version --format=csv
echo SETUP-OK
