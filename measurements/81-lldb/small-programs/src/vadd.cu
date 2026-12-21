// vector add; argv[1]=n iterations (default 1)
#include <cstdio>
#include <cstdlib>
#include <cuda_runtime.h>
__global__ void vectorAdd(const float *a, const float *b, float *c, int n) {
  int i = blockIdx.x * blockDim.x + threadIdx.x;
  float local_tmp[4];                 // local-memory candidate under -G
  for (int k = 0; k < 4; ++k) local_tmp[k] = a[i % n] * k;
  if (i < n) {
    float s = a[i] + b[i];            // LINE_VADD
    c[i] = s + local_tmp[i % 4] * 0.0f;
  }
}
int main(int argc, char **argv) {
  int iters = argc > 1 ? atoi(argv[1]) : 1;
  const int n = 1 << 20;
  float *a, *b, *c;
  cudaMallocManaged(&a, n * 4); cudaMallocManaged(&b, n * 4); cudaMallocManaged(&c, n * 4);
  for (int i = 0; i < n; ++i) { a[i] = i; b[i] = 2 * i; }
  for (int it = 0; it < iters; ++it) {
    vectorAdd<<<(n + 255) / 256, 256>>>(a, b, c, n);
    cudaDeviceSynchronize();
  }
  printf("c[10]=%f err=%s\n", c[10], cudaGetErrorString(cudaGetLastError()));
  return 0;
}
