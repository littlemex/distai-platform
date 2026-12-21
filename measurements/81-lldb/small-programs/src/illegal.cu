#include <cstdio>
#include <cuda_runtime.h>
__global__ void badStore(int *p, int n) {
  int i = blockIdx.x * blockDim.x + threadIdx.x;
  int *q = (i == 77) ? (int *)0x10 : p;   // one thread writes to a bad address
  q[i % n] = i;                            // LINE_ILLEGAL
}
int main() {
  int *p; cudaMalloc(&p, 1024 * 4);
  badStore<<<4, 256>>>(p, 1024);
  cudaError_t e = cudaDeviceSynchronize();
  printf("sync=%s\n", cudaGetErrorString(e));
  return 0;
}
