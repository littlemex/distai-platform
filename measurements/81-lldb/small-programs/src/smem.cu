// block reduction through shared memory
#include <cstdio>
#include <cuda_runtime.h>
__global__ void blockReduce(const int *in, int *out) {
  __shared__ int buf[256];
  int t = threadIdx.x;
  buf[t] = in[blockIdx.x * blockDim.x + t];
  __syncthreads();
  for (int s = blockDim.x / 2; s > 0; s >>= 1) {
    if (t < s) buf[t] += buf[t + s];   // LINE_SMEM
    __syncthreads();
  }
  if (t == 0) out[blockIdx.x] = buf[0];
}
int main() {
  const int blocks = 64, n = blocks * 256;
  int *in, *out;
  cudaMallocManaged(&in, n * 4); cudaMallocManaged(&out, blocks * 4);
  for (int i = 0; i < n; ++i) in[i] = 1;
  blockReduce<<<blocks, 256>>>(in, out);
  cudaDeviceSynchronize();
  printf("out[0]=%d err=%s\n", out[0], cudaGetErrorString(cudaGetLastError()));
  return 0;
}
