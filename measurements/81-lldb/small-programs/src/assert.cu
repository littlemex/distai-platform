#include <cassert>
#include <cstdio>
#include <cuda_runtime.h>
__global__ void checkKernel(const int *v) {
  int i = blockIdx.x * blockDim.x + threadIdx.x;
  assert(v[i] != 42);                 // LINE_ASSERT
}
int main() {
  int *v; cudaMallocManaged(&v, 1024 * 4);
  for (int i = 0; i < 1024; ++i) v[i] = i % 100;   // i=42,142,... trip
  checkKernel<<<4, 256>>>(v);
  cudaError_t e = cudaDeviceSynchronize();
  printf("sync=%s\n", cudaGetErrorString(e));
  return 0;
}
