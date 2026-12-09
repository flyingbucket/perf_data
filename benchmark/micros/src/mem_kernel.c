/* memory-operator family: chase / indirect / triad / stencil / store / tlb.
   argv: loops mode ws_idx k2 k3. SPEC seeds: mcfutil.c:34-43, nblist.c:48-49,
   lbm.c:97-98. Never write into the chased array (gcc short-circuits chains).
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
static uint64_t rs = 88172645463325252ull;
static uint64_t xr(void) {
  rs ^= rs << 13;
  rs ^= rs >> 7;
  rs ^= rs << 17;
  return rs;
}
static volatile uint64_t sink;
static const uint64_t WS[8] = {4096,    32768,    262144,   1048576,
                               4194304, 16777216, 67108864, 268435456};
#define BUF (268435456ull / 8)
static uint64_t b[BUF];
static uint64_t upd[BUF];
static double d[BUF];
int main(int argc, char **argv) {
  uint64_t loops = strtoull(argv[1], 0, 10);
  int mode = atoi(argv[2]), k1 = atoi(argv[3]), k2 = atoi(argv[4]),
      k3 = argc > 5 ? atoi(argv[5]) : 0;
  uint64_t ws = WS[k1 & 7], n = ws / 8;
  uint64_t s = 0, p = 0;
  if (mode == 0) { /* chase */
    uint64_t *perm = malloc(n * 8);
    for (uint64_t i = 0; i < n; i++)
      perm[i] = i;
    for (uint64_t i = n - 1; i > 0; i--) {
      uint64_t j = xr() % (i + 1);
      uint64_t t = perm[i];
      perm[i] = perm[j];
      perm[j] = t;
    }
    for (uint64_t i = 0; i < n; i++)
      b[perm[i]] = perm[(i + 1) % n];
    free(perm);
    for (uint64_t i = 0; i < loops; i++) {
      p = b[p];
      s += p;
      if (k2 == 1)
        upd[p] = i; /* update goes to separate array */
      if (k2 == 2)
        p = (p + b[p]) % n; /* gather-flavoured two-load chain */
    }
  } else if (mode == 1) { /* indirect rmw */
    for (uint64_t i = 0; i < loops; i++) {
      uint64_t idx;
      if (k2 == 0)
        idx = xr() % n;
      else if (k2 == 1)
        idx = (xr() % (n / 4 + 1)) % n; /* hot-quarter skew */
      else
        idx = (p + (xr() % 64)) % n; /* local window */
      if (k3 == 0)
        s += b[idx];
      else {
        b[idx] += i;
        s += b[idx];
      }
      p = idx;
    }
  } else if (mode == 2) { /* triad / read / write */
    uint64_t m = n / 3;
    if (m < 16)
      m = 16;
    for (uint64_t i = 0; i < m; i++) {
      d[i] = 1.0;
      d[m + i] = 2.0;
    }
    double acc = 0;
    for (uint64_t pass = 0; pass < loops; pass++) {
      if (k2 == 0)
        for (uint64_t i = 0; i < m; i++)
          d[2 * m + i] = d[i] + 3.0 * d[m + i];
      else if (k2 == 1)
        for (uint64_t i = 0; i < m; i++)
          acc += d[i] + d[m + i];
      else
        for (uint64_t i = 0; i < m; i++)
          d[2 * m + i] = (double)i;
      acc += d[pass % m];
    }
    s = (uint64_t)acc;
  } else if (mode == 3) { /* stencil */
    int D = (int[]){64, 128, 192, 256}[k1 & 3];
    uint64_t nn = (uint64_t)D * D * D;
    for (uint64_t i = 0; i < nn; i++)
      d[i] = 1.0;
    double acc = 0;
    for (uint64_t pass = 0; pass < loops; pass++) {
      for (int z = 1; z < D - 1; z++)
        for (int y = 1; y < D - 1; y++)
          for (int x = 1; x < D - 1; x++) {
            uint64_t i = (z * D + y) * D + x;
            double v = d[i] + d[i - 1] + d[i + 1] + d[i - D] + d[i + D] +
                       d[i - D * D] + d[i + D * D];
            if (k2 == 19)
              v += d[i - D * D - 1] + d[i - D * D + 1] + d[i + D * D - 1] +
                   d[i + D * D + 1] + d[i - D - 1] + d[i - D + 1] +
                   d[i + D - 1] + d[i + D + 1] + d[i - 2] + d[i + 2] +
                   d[i - 2 * D] + d[i + 2 * D];
            upd[i] = (uint64_t)v;
          }
      acc += (double)upd[pass % nn];
    }
    s = (uint64_t)acc;
  } else if (mode == 4) { /* store stream */
    for (uint64_t i = 0; i < loops; i++) {
      b[i % n] = i;
      if (k2 == 1)
        __asm__ volatile("sfence" ::: "memory");
    }
    s = b[0];
  } else { /* tlb walk: page-stride chase over 256 MB */
    uint64_t stride = (uint64_t[]){4096,     65536,    2097152,
                                   16777216, 67108864, 268435456}[k1 % 6] /
                      8;
    if (stride < 1)
      stride = 1;
    uint64_t pages = BUF / stride;
    if (pages < 2)
      pages = 2;
    for (uint64_t i = 0; i < pages; i++)
      b[i * stride] = ((i + 1) % pages) * stride;
    if (k2 == 1)
      madvise(b, BUF * 8, MADV_HUGEPAGE);
    for (uint64_t i = 0; i < loops; i++) {
      p = b[p];
      s += p;
    }
  }
  sink = s;
  return 0;
}
