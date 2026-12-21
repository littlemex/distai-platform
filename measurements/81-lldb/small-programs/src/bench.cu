// fixed-work kernel launched in a loop; prints launches/s once per second.
// argv[1]=device argv[2]=seconds argv[3]=label
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <unistd.h>
#include <cuda_runtime.h>
__global__ void work(float *x, int iters) {
  int i = blockIdx.x * blockDim.x + threadIdx.x;
  float v = x[i];
  for (int k = 0; k < iters; ++k) v = v * 1.000001f + 0.5f;   // LINE_BENCH
  x[i] = v;
}
int main(int argc, char **argv) {
  int dev = argc > 1 ? atoi(argv[1]) : 0;
  int secs = argc > 2 ? atoi(argv[2]) : 30;
  const char *label = argc > 3 ? argv[3] : "bench";
  int kiters = argc > 4 ? atoi(argv[4]) : 100000;
  cudaSetDevice(dev);
  float *x; cudaMalloc(&x, 1 << 22);
  printf("pid=%d dev=%d\n", getpid(), dev); fflush(stdout);
  using clk = std::chrono::steady_clock;
  auto t0 = clk::now(), tl = t0; long n = 0, tot = 0;
  while (std::chrono::duration<double>(clk::now() - t0).count() < secs) {
    work<<<1024, 1024>>>(x, kiters);
    cudaDeviceSynchronize(); ++n; ++tot;
    double d = std::chrono::duration<double>(clk::now() - tl).count();
    if (d >= 1.0) {
      double wall = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
      printf("%s wall=%.3f rate=%.1f launches/s\n", label, wall, n / d); fflush(stdout);
      n = 0; tl = clk::now();
    }
  }
  printf("%s total=%ld err=%s\n", label, tot, cudaGetErrorString(cudaGetLastError()));
  return 0;
}
