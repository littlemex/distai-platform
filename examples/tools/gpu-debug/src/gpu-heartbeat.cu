// A long-running CUDA process to attach to: launches a fixed-work kernel in a
// loop and prints one line per second with the launch rate, so a reader can
// see whether the process keeps running while and after a debugger attaches.
#include <chrono>
#include <cstdio>
#include <unistd.h>
#include <cuda_runtime.h>

__global__ void work(float *x, int iters) {
  int i = blockIdx.x * blockDim.x + threadIdx.x;
  float v = x[i];
  for (int k = 0; k < iters; ++k) v = v * 1.000001f + 0.5f;
  x[i] = v;
}

int main() {
  float *x = nullptr;
  cudaMalloc(&x, 1024 * 1024 * sizeof(float));
  printf("pid=%d\n", getpid());
  fflush(stdout);
  using clk = std::chrono::steady_clock;
  auto last = clk::now();
  long launches = 0, seconds = 0;
  for (;;) {
    work<<<1024, 1024>>>(x, 20000);
    cudaError_t e = cudaDeviceSynchronize();
    if (e != cudaSuccess) {
      printf("error: %s\n", cudaGetErrorString(e));
      return 1;
    }
    ++launches;
    double d = std::chrono::duration<double>(clk::now() - last).count();
    if (d >= 1.0) {
      printf("t=%ld launches_per_s=%.1f\n", ++seconds, launches / d);
      fflush(stdout);
      launches = 0;
      last = clk::now();
    }
  }
}
