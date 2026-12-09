/* compute family: fma widths / energy / pixel mc / me search.
   argv: loops mode k1 k2. SPEC seeds: eff.c:8, mc.c:37,52, me.c:59. */
#include <immintrin.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
static uint64_t rs = 3131313131313131ull;
static uint64_t xr(void) {
  rs ^= rs << 13;
  rs ^= rs >> 7;
  rs ^= rs << 17;
  return rs;
}
static volatile uint64_t sink;
static const uint64_t WS[6] = {65536,    524288,   4194304,
                               16777216, 67108864, 268435456};
static double x[33554432], y[33554432], z[33554432], e[33554432];
static uint8_t f1[67108864], f2[67108864], fd[67108864];
static uint32_t cost[16777216];
int main(int argc, char **argv) {
  uint64_t loops = strtoull(argv[1], 0, 10);
  int mode = atoi(argv[2]), k1 = atoi(argv[3]), k2 = atoi(argv[4]);
  uint64_t s = 0;
  if (mode == 0) { /* fma width x ILP chain */
    int chain = (int[]){1, 4, 16}[k2 % 3];
    double acc[128];
    for (int i = 0; i < 128; i++)
      acc[i] = 1.0 + i;
    for (uint64_t i = 0; i < loops; i++) {
      if (k1 == 0) {
        for (int c = 0; c < chain; c++)
          acc[c] = acc[c] * 1.0000001 + 0.5;
      } else if (k1 == 1) {
        __m128d v = _mm_set1_pd(1.0000001);
        for (int c = 0; c < chain; c++) {
          __m128d a = _mm_loadu_pd(acc + 2 * c);
          a = _mm_add_pd(_mm_mul_pd(a, v), _mm_set1_pd(0.5));
          _mm_storeu_pd(acc + 2 * c, a);
        }
      } else if (k1 == 2) {
        __m256d v = _mm256_set1_pd(1.0000001);
        for (int c = 0; c < chain; c++) {
          __m256d a = _mm256_loadu_pd(acc + 4 * c);
          a = _mm256_add_pd(_mm256_mul_pd(a, v), _mm256_set1_pd(0.5));
          _mm256_storeu_pd(acc + 4 * c, a);
        }
      }
#ifdef __AVX512F__
      else {
        __m512d v = _mm512_set1_pd(1.0000001);
        for (int c = 0; c < chain; c++) {
          __m512d a = _mm512_loadu_pd(acc + 8 * c);
          a = _mm512_add_pd(_mm512_mul_pd(a, v), _mm512_set1_pd(0.5));
          _mm512_storeu_pd(acc + 8 * c, a);
        }
      }
#else
      /* non-AVX512 machines double-pump 256-bit: same 8 doubles per chain
         step as the 512-bit path, different instruction realization. */
      else {
        __m256d v = _mm256_set1_pd(1.0000001);
        for (int c = 0; c < chain; c++) {
          __m256d a = _mm256_loadu_pd(acc + 8 * c);
          a = _mm256_add_pd(_mm256_mul_pd(a, v), _mm256_set1_pd(0.5));
          _mm256_storeu_pd(acc + 8 * c, a);
          __m256d b = _mm256_loadu_pd(acc + 8 * c + 4);
          b = _mm256_add_pd(_mm256_mul_pd(b, v), _mm256_set1_pd(0.5));
          _mm256_storeu_pd(acc + 8 * c + 4, b);
        }
      }
#endif
    }
    for (int i = 0; i < 128; i++)
      s += (uint64_t)acc[i];
  } else if (mode == 1) { /* energy fp mix */
    uint64_t n = WS[k1 % 6] / 8;
    for (uint64_t i = 0; i < n; i++) {
      x[i] = 1.0 + i * 1e-6;
      y[i] = 2.0;
      z[i] = 3.0;
    }
    double acc = 0;
    for (uint64_t i = 0; i < loops; i++) {
      uint64_t a = i & (n - 1), b = (i * 7 + 13) & (n - 1);
      double dx = x[a] - x[b], dy = y[a] - y[b], dz = z[a] - z[b];
      double r2 = dx * dx + dy * dy + dz * dz + 1e-9;
      if (k2 == 0)
        acc += r2 * 1.0000001 + 0.5;
      else if (k2 == 1)
        acc += sqrt(r2);
      else
        acc += 1.0 / r2;
      e[a] = acc;
    }
    s = (uint64_t)acc;
  } else if (mode == 2) { /* pixel mc */
    uint64_t fr = (uint64_t[]){1048576, 4194304, 16777216, 67108864}[k1 & 3];
    int stride = (k2 == 0) ? 16 : 64;
    uint64_t W = 4096, H = fr / W;
    for (uint64_t i = 0; i < fr; i++) {
      f1[i] = (uint8_t)i;
      f2[i] = (uint8_t)(i >> 3);
    }
    for (uint64_t pass = 0; pass < loops; pass++)
      for (uint64_t y0 = 0; y0 + stride < H; y0 += stride)
        for (uint64_t x0 = 0; x0 + stride < W; x0 += stride) {
          uint64_t base = y0 * W + x0;
          for (int j = 0; j < stride; j++)
            for (int i = 0; i < stride; i++) {
              uint64_t o = base + (uint64_t)j * W + i;
              fd[o] = (uint8_t)((f1[o] + f2[o] + 1) >> 1);
            }
          s += fd[base];
        }
  } else { /* me search */
    uint64_t n = (uint64_t[]){65536, 524288, 4194304, 16777216}[k1 & 3];
    for (uint64_t i = 0; i < n; i++) {
      if (k2 == 0)
        cost[i] = (uint32_t)xr();
      else if (k2 == 1)
        cost[i] = (uint32_t)(i % 1024);
      else
        cost[i] = (uint32_t)((i / 4096) % 64) * 16 + (uint32_t)(xr() % 16);
    }
    for (uint64_t q = 0; q < loops; q++) {
      uint64_t p = xr() % n;
      uint32_t best = cost[p];
      for (int st = 0; st < 24; st++) {
        uint64_t n1 = (p + 1) % n, n2 = (p + n - 1) % n, n3 = (p + 64) % n,
                 n4 = (p + n - 64) % n;
        uint64_t np = p;
        uint32_t bc = best;
        if (cost[n1] < bc) {
          bc = cost[n1];
          np = n1;
        }
        if (cost[n2] < bc) {
          bc = cost[n2];
          np = n2;
        }
        if (cost[n3] < bc) {
          bc = cost[n3];
          np = n3;
        }
        if (cost[n4] < bc) {
          bc = cost[n4];
          np = n4;
        }
        p = np;
        best = bc;
      }
      s += best;
    }
  }
  sink = s;
  return 0;
}
