// one process, two GPUs. GPU0 runs a short kernel (breakpoint target).
// GPU1 runs a ticker that stamps %globaltimer into mapped host memory every ~1ms.
#include <cstdio>
#include <cuda_runtime.h>
#define NT 20000
__device__ unsigned long long gtime() { unsigned long long t; asm volatile("mov.u64 %0, %globaltimer;" : "=l"(t)); return t; }
__global__ void ticker(unsigned long long *stamps, int n) {
  unsigned long long last = gtime();
  for (int i = 0; i < n; ) {
    unsigned long long t = gtime();
    if (t - last >= 1000000ULL) { stamps[i++] = t; last = t; }   // 1 ms
  }
}
__global__ void gpu0Kernel(int *x) { x[threadIdx.x] = threadIdx.x * 2; }   // LINE_GPU0
int main() {
  unsigned long long *stamps;
  cudaSetDevice(1);
  cudaHostAlloc(&stamps, NT * 8, cudaHostAllocMapped | cudaHostAllocPortable);
  ticker<<<1, 1>>>(stamps, NT);            // ~20 s
  cudaSetDevice(0);
  int *x; cudaMalloc(&x, 1024);
  for (int r = 0; r < 5; ++r) { gpu0Kernel<<<1, 32>>>(x); cudaDeviceSynchronize(); }
  cudaSetDevice(1); cudaDeviceSynchronize();
  unsigned long long maxgap = 0; int at = 0;
  for (int i = 1; i < NT; ++i) { unsigned long long g = stamps[i] - stamps[i - 1]; if (g > maxgap) { maxgap = g; at = i; } }
  printf("gpu1 ticker: span=%.3f s maxgap=%.3f ms at tick %d (expected ~1 ms)\n",
         (stamps[NT - 1] - stamps[0]) / 1e9, maxgap / 1e6, at);
  return 0;
}
