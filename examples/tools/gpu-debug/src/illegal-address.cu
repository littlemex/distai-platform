// A kernel in which exactly one thread (global index 77) stores through a bad
// pointer, which raises a CUDA "Warp MMU Fault" at the store. Used by the
// README to produce a GPU core file and to read it back with LLDB.
#include <cstdio>
#include <cuda_runtime.h>

__global__ void badStore(int *p, int n) {
  int i = blockIdx.x * blockDim.x + threadIdx.x;
  // Thread 77 gets the pointer 0x10 and stores to q[77] (address 0x144); the others into p.
  int *q = (i == 77) ? reinterpret_cast<int *>(0x10) : p;
  // The faulting store.
  q[i % n] = i;
}

int main() {
  int *p = nullptr;
  cudaMalloc(&p, 1024 * sizeof(int));
  badStore<<<4, 256>>>(p, 1024);
  cudaError_t e = cudaDeviceSynchronize();
  printf("cudaDeviceSynchronize: %s\n", cudaGetErrorString(e));
  return e == cudaSuccess ? 0 : 1;
}
