// kernel that never ends unless *stop is set; host prints heartbeat
#include <cstdio>
#include <unistd.h>
#include <cuda_runtime.h>
__global__ void spinForever(volatile int *stop, unsigned long long *ticks) {
  unsigned long long local = 0;
  while (*stop == 0) {                // LINE_SPIN
    ++local;
    if ((local & 0x3FFF) == 0 && threadIdx.x == 0) atomicAdd(ticks, 1ULL);
  }
}
int main() {
  int *stop; unsigned long long *ticks;
  cudaHostAlloc(&stop, 4, cudaHostAllocMapped); *stop = 0;
  cudaHostAlloc(&ticks, 8, cudaHostAllocMapped); *ticks = 0;
  spinForever<<<8, 128>>>(stop, ticks);
  printf("pid=%d launched\n", getpid()); fflush(stdout);
  for (int s = 0;; ++s) { sleep(1); printf("t=%d ticks=%llu\n", s, *(volatile unsigned long long *)ticks); fflush(stdout); }
}
