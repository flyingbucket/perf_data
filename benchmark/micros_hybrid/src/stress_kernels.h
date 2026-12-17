/* Stress kernels as callable functions, extracted verbatim from the pure
   microbench kernels (mem_kernel.c / branch_kernel.c / hash_kernel.c /
   fp_kernel.c) so pure runs and hybrid segments share one implementation.
   Each run function advances caller-owned state and returns accumulated work.
   Init functions build access structures; call them before run functions. */
#ifndef STRESS_KERNELS_H
#define STRESS_KERNELS_H

#include <immintrin.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/types.h>

static uint64_t sk_rs = 88172645463325252ull;
static uint64_t sk_xr(void) {
  sk_rs ^= sk_rs << 13;
  sk_rs ^= sk_rs >> 7;
  sk_rs ^= sk_rs << 17;
  return sk_rs;
}
static void sk_seed(uint64_t s) { sk_rs = s ? s : 1; }

/* ---- chase: dependent pointer cycle over n uint64 elements ---- */
static void sk_chase_init(uint64_t *b, uint64_t n) {
  uint64_t *perm = (uint64_t *)malloc(n * sizeof(uint64_t));
  for (uint64_t i = 0; i < n; i++)
    perm[i] = i;
  for (uint64_t i = n - 1; i > 0; i--) {
    uint64_t j = sk_xr() % (i + 1);
    uint64_t t = perm[i];
    perm[i] = perm[j];
    perm[j] = t;
  }
  for (uint64_t i = 0; i < n; i++)
    b[perm[i]] = perm[(i + 1) % n];
  free(perm);
}
static uint64_t sk_chase(uint64_t *b, uint64_t *upd, uint64_t n, uint64_t iters,
                         int update, uint64_t *p) {
  uint64_t s = 0, q = *p;
  for (uint64_t i = 0; i < iters; i++) {
    q = b[q];
    s += q;
    if (update == 1)
      upd[q] = i;
    if (update == 2)
      q = (q + b[q]) % n;
  }
  *p = q;
  return s;
}

/* ---- indirect: independent / skewed / windowed random-index access ---- */
static uint64_t sk_indirect(uint64_t *b, uint64_t n, uint64_t iters, int dist,
                            int rw, uint64_t *p) {
  uint64_t s = 0, prev = *p;
  for (uint64_t i = 0; i < iters; i++) {
    uint64_t idx;
    if (dist == 0)
      idx = sk_xr() % n;
    else if (dist == 1)
      idx = (sk_xr() % (n / 4 + 1)) % n;
    else
      idx = (prev + (sk_xr() % 64)) % n;
    if (rw == 0)
      s += b[idx];
    else {
      b[idx] += i;
      s += b[idx];
    }
    prev = idx;
  }
  *p = prev;
  return s;
}

/* ---- triad / read / write over three double arrays of m elements ---- */
static uint64_t sk_triad(double *d, uint64_t m, uint64_t passes, int rw) {
  double acc = 0;
  for (uint64_t pass = 0; pass < passes; pass++) {
    if (rw == 0)
      for (uint64_t i = 0; i < m; i++)
        d[2 * m + i] = d[i] + 3.0 * d[m + i];
    else if (rw == 1)
      for (uint64_t i = 0; i < m; i++)
        acc += d[i] + d[m + i];
    else
      for (uint64_t i = 0; i < m; i++)
        d[2 * m + i] = (double)i;
    acc += d[pass % m];
  }
  return (uint64_t)acc;
}

/* ---- 3D stencil, 7 or 19 neighbors, writes to upd ---- */
static uint64_t sk_stencil(double *d, uint64_t *upd, int D, uint64_t passes,
                           int nb) {
  uint64_t nn = (uint64_t)D * D * D;
  double acc = 0;
  for (uint64_t pass = 0; pass < passes; pass++) {
    for (int z = 1; z < D - 1; z++)
      for (int y = 1; y < D - 1; y++)
        for (int x = 1; x < D - 1; x++) {
          uint64_t i = (z * D + y) * D + x;
          double v = d[i] + d[i - 1] + d[i + 1] + d[i - D] + d[i + D] +
                     d[i - D * D] + d[i + D * D];
          if (nb == 19)
            v += d[i - D * D - 1] + d[i - D * D + 1] + d[i + D * D - 1] +
                 d[i + D * D + 1] + d[i - D - 1] + d[i - D + 1] + d[i + D - 1] +
                 d[i + D + 1] + d[i - 2] + d[i + 2] + d[i - 2 * D] +
                 d[i + 2 * D];
          upd[i] = (uint64_t)v;
        }
    acc += (double)upd[pass % nn];
  }
  return (uint64_t)acc;
}

/* ---- store stream, optional sfence per store ---- */
static uint64_t sk_store(uint64_t *b, uint64_t n, uint64_t iters, int fence) {
  for (uint64_t i = 0; i < iters; i++) {
    b[i % n] = i;
    if (fence == 1)
      __asm__ volatile("sfence" ::: "memory");
  }
  return b[0];
}

/* ---- page-stride chase (TLB); init builds links, huge=1 madvises ---- */
static void sk_tlb_init(uint64_t *b, uint64_t buf_elems, uint64_t stride,
                        int huge) {
  if (stride < 1)
    stride = 1;
  /* link at least two pages without stepping past the buffer: the largest
     stride equals the whole buffer, which used to write b[buf_elems]. */
  if (stride * 2 > buf_elems)
    stride = buf_elems / 2;
  uint64_t pages = buf_elems / stride;
  if (pages < 2)
    pages = 2;
  for (uint64_t i = 0; i < pages; i++)
    b[i * stride] = ((i + 1) % pages) * stride;
  if (huge == 1)
    madvise(b, buf_elems * 8, MADV_HUGEPAGE);
}
static uint64_t sk_tlb(uint64_t *b, uint64_t iters, uint64_t *p) {
  uint64_t s = 0, q = *p;
  for (uint64_t i = 0; i < iters; i++) {
    q = b[q];
    s += q;
  }
  *p = q;
  return s;
}

/* ---- binary heap sift with random / nearly-sorted / reversed keys ---- */
static uint64_t sk_heap(uint64_t *h, uint64_t n, uint64_t iters, int dist) {
  uint64_t s = 0, live = 0;
  for (uint64_t op = 0; op < iters; op++) {
    uint64_t k;
    if (dist == 0)
      k = sk_xr();
    else if (dist == 1)
      k = op * 7 + (sk_xr() % 16);
    else
      k = ~op * 7 + (sk_xr() % 16);
    if (live < n / 2 || (sk_xr() & 1)) {
      uint64_t i = ++live;
      while (i > 1 && h[i >> 1] > k) {
        h[i] = h[i >> 1];
        i >>= 1;
      }
      h[i] = k;
    } else {
      uint64_t kk = h[live--];
      uint64_t i = 1;
      while ((i << 1) <= live) {
        uint64_t j = i << 1;
        if (j < live && h[j + 1] < h[j])
          j++;
        if (h[j] >= kk)
          break;
        h[i] = h[j];
        i = j;
      }
      h[i] = kk;
      s += kk;
    }
  }
  return s;
}

/* ---- recursive branchy search with unpredictable cutoffs ---- */
static uint64_t sk_nodes;
static int sk_search_rec(int depth, int64_t alpha, int64_t beta) {
  sk_nodes++;
  if (depth == 0)
    return (int)(sk_xr() & 1023) - 512;
  int64_t best = -1000000;
  for (int m = 0; m < 3; m++) {
    int64_t v = -sk_search_rec(depth - 1, -beta, -alpha);
    if (v > best)
      best = v;
    if (best > alpha)
      alpha = best;
    if (alpha >= beta)
      break;
  }
  return (int)best;
}
static uint64_t sk_search(int depth, int window, uint64_t roots) {
  uint64_t s = 0;
  sk_nodes = 0;
  for (uint64_t r = 0; r < roots; r++)
    s += (uint64_t)sk_search_rec(depth, -window, window);
  return s + sk_nodes;
}

/* ---- interpreter-style opcode dispatch ---- */
static uint64_t sk_dispatch(uint64_t iters, int entropy, int cases) {
  uint64_t a = 1, b = 2, c = 3, s = 0;
  for (uint64_t i = 0; i < iters; i++) {
    uint64_t r = sk_xr();
    uint64_t op;
    if (entropy == 0)
      op = r % cases;
    else if (entropy == 1)
      op = (r % 10 < 9) ? 0 : (r % cases);
    else if (entropy == 2)
      op = (r % 100 < 99) ? 0 : (r % cases);
    else
      op = (i / 64) % cases;
    switch (op) {
    case 0:
      a += b;
      break;
    case 1:
      b ^= a;
      break;
    case 2:
      c += a * b;
      break;
    case 3:
      a -= c;
      break;
    case 4:
      b += c >> 3;
      break;
    case 5:
      c ^= b;
      break;
    case 6:
      a *= 3;
      break;
    case 7:
      b -= a;
      break;
    case 8:
      c += b >> 1;
      break;
    case 9:
      a ^= c;
      break;
    case 10:
      b *= 5;
      break;
    case 11:
      c -= a;
      break;
    case 12:
      a += b >> 2;
      break;
    case 13:
      b ^= c;
      break;
    case 14:
      c *= 7;
      break;
    default:
      s += a + b + c;
      break;
    }
  }
  return s + a + b + c;
}

/* ---- hash table probes (TT): independent or chained, hit mix ---- */
typedef struct {
  uint64_t key, val;
  uint32_t refs, pad;
} SK_SV;
static uint64_t sk_tt(SK_SV *tab, uint64_t n, uint64_t iters, int dep, int hit,
                      uint64_t *k) {
  uint64_t s = 0, kk = *k;
  for (uint64_t i = 0; i < iters; i++) {
    uint64_t idx = (kk * 0x9E3779B97F4A7C15ull) % n;
    if (dep == 1)
      kk = tab[idx].val ^ i;
    else
      kk = sk_xr();
    if (hit == 50 && (sk_xr() & 1))
      tab[idx].val = kk;
    else
      tab[idx].val = kk;
    s += tab[idx].key;
    tab[idx].key = kk;
  }
  *k = kk;
  return s;
}

/* ---- FP FMA chains at scalar/128/256/512 width ---- */
static uint64_t sk_fma(double *acc, uint64_t iters, int width, int chain) {
  for (uint64_t i = 0; i < iters; i++) {
    if (width == 0) {
      for (int c = 0; c < chain; c++)
        acc[c] = acc[c] * 1.0000001 + 0.5;
    } else if (width == 1) {
      __m128d v = _mm_set1_pd(1.0000001);
      for (int c = 0; c < chain; c++) {
        __m128d a = _mm_loadu_pd(acc + 2 * c);
        a = _mm_add_pd(_mm_mul_pd(a, v), _mm_set1_pd(0.5));
        _mm_storeu_pd(acc + 2 * c, a);
      }
    } else if (width == 2) {
      __m256d v = _mm256_set1_pd(1.0000001);
      for (int c = 0; c < chain; c++) {
        __m256d a = _mm256_loadu_pd(acc + 4 * c);
        a = _mm256_add_pd(_mm256_mul_pd(a, v), _mm256_set1_pd(0.5));
        _mm256_storeu_pd(acc + 4 * c, a);
      }
    } else {
#ifdef __AVX512F__
      __m512d v = _mm512_set1_pd(1.0000001);
      for (int c = 0; c < chain; c++) {
        __m512d a = _mm512_loadu_pd(acc + 8 * c);
        a = _mm512_add_pd(_mm512_mul_pd(a, v), _mm512_set1_pd(0.5));
        _mm512_storeu_pd(acc + 8 * c, a);
      }
#else
      __m256d v = _mm256_set1_pd(1.0000001);
      for (int c = 0; c < chain; c++) {
        __m256d a = _mm256_loadu_pd(acc + 8 * c);
        a = _mm256_add_pd(_mm256_mul_pd(a, v), _mm256_set1_pd(0.5));
        _mm256_storeu_pd(acc + 8 * c, a);
        __m256d b = _mm256_loadu_pd(acc + 8 * c + 4);
        b = _mm256_add_pd(_mm256_mul_pd(b, v), _mm256_set1_pd(0.5));
        _mm256_storeu_pd(acc + 8 * c + 4, b);
      }
#endif
    }
  }
  uint64_t s = 0;
  for (int i = 0; i < 128; i++)
    s += (uint64_t)acc[i];
  return s;
}

/* ---- stream: linear read-only bandwidth over n doubles ---- */
static uint64_t sk_stream(const double *d, uint64_t n, uint64_t iters) {
  uint64_t mask = n - 1;
  double acc = 0;
  for (uint64_t i = 0; i < iters; i++)
    acc += d[i & mask];
  return (uint64_t)acc;
}

/* ---- copy: linear read + write bandwidth ---- */
static uint64_t sk_copy(double *dst, const double *src, uint64_t n,
                        uint64_t iters) {
  uint64_t mask = n - 1;
  for (uint64_t i = 0; i < iters; i++) {
    uint64_t j = i & mask;
    dst[j] = src[j] + 1.0;
  }
  return (uint64_t)dst[0];
}

/* ---- rand_store: write-allocate / RFO pressure at random indices ---- */
static uint64_t sk_rand_store(uint64_t *b, uint64_t n, uint64_t iters,
                              int dist) {
  uint64_t mask = n - 1, s = 0, prev = 0;
  for (uint64_t i = 0; i < iters; i++) {
    uint64_t idx;
    if (dist == 0)
      idx = sk_xr() & mask;
    else if (dist == 1)
      idx = (prev + (sk_xr() & 63)) & mask;
    else
      idx = (i << 6) & mask;
    b[idx] = i;
    s += b[idx];
    prev = idx;
  }
  return s;
}

/* ---- branch: data-dependent vs predictable branches ---- */
static uint64_t sk_branch(uint64_t iters, int pattern) {
  uint64_t s = 0, x = 0x123456789abcdefull;
  for (uint64_t i = 0; i < iters; i++) {
    x = x * 6364136223846793005ull + 1442695040888963407ull;
    if (pattern == 0) {
      if (x & 1)
        s += 3;
      else
        s -= 1;
    } else if (pattern == 1) {
      if ((x & 7) == 0)
        s += 3;
      else
        s -= 1;
    } else {
      if (i & 1)
        s += 3;
      else
        s -= 1;
    }
  }
  return s;
}

/* ---- int_chain: long serial integer dependency chain ---- */
static uint64_t sk_int_chain(uint64_t iters, int mix) {
  uint64_t x = 1, s = 0;
  for (uint64_t i = 0; i < iters; i++) {
    if (mix == 0) {
      x = x * 6364136223846793005ull + 1442695040888963407ull;
    } else if (mix == 1) {
      x = (x << 13) ^ (x >> 7);
    } else {
      x += 0x9E3779B97F4A7C15ull;
      x ^= x >> 27;
    }
    s ^= x;
  }
  return s;
}

/* ---- bitscan: popcount / ctz / clz over an index stream ---- */
static uint64_t sk_bitscan(uint64_t *b, uint64_t n, uint64_t iters, int op) {
  uint64_t mask = n - 1, s = 0;
  for (uint64_t i = 0; i < iters; i++) {
    uint64_t v = b[(i * 2654435761u) & mask];
    if (op == 0)
      s += (uint64_t)__builtin_popcountll(v);
    else if (op == 1)
      s += (uint64_t)__builtin_ctzll(v | 1);
    else
      s += (uint64_t)__builtin_clzll(v | 1);
  }
  return s;
}

/* ---- simd_int: vector integer add/xor/sub over n elements ---- */
static uint64_t sk_simd_int(uint64_t *b, uint64_t n, uint64_t iters, int op) {
  uint64_t mask = n - 1, i = 0;
#ifdef __AVX2__
  __m256i one = _mm256_set1_epi64x(1);
  for (; i + 4 <= iters; i += 4) {
    uint64_t j = i & mask;
    __m256i v = _mm256_loadu_si256((const __m256i *)(b + j));
    if (op == 0)
      v = _mm256_add_epi64(v, one);
    else if (op == 1)
      v = _mm256_xor_si256(v, one);
    else
      v = _mm256_sub_epi64(v, one);
    _mm256_storeu_si256((__m256i *)(b + j), v);
  }
#endif
  for (; i < iters; i++) {
    uint64_t j = i & mask;
    if (op == 0)
      b[j] += 1;
    else if (op == 1)
      b[j] ^= 1;
    else
      b[j] -= 1;
  }
  return b[0];
}

/* ---- stride: fixed-stride gather, prefetcher pressure ---- */
static uint64_t sk_stride(uint64_t *b, uint64_t n, uint64_t iters,
                          uint64_t stride) {
  uint64_t mask = n - 1, s = 0;
  if (stride < 1)
    stride = 1;
  for (uint64_t i = 0; i < iters; i++)
    s += b[(i * stride) & mask];
  return s;
}

/* ---- FP energy terms: fma / sqrt / div over coordinate arrays ---- */
static uint64_t sk_energy(double *x, double *y, double *z, double *e,
                          uint64_t n, uint64_t iters, int mix) {
  double acc = 0;
  for (uint64_t i = 0; i < iters; i++) {
    uint64_t a = i & (n - 1), b = (i * 7 + 13) & (n - 1);
    double dx = x[a] - x[b], dy = y[a] - y[b], dz = z[a] - z[b];
    double r2 = dx * dx + dy * dy + dz * dz + 1e-9;
    if (mix == 0)
      acc += r2 * 1.0000001 + 0.5;
    else if (mix == 1)
      acc += sqrt(r2);
    else
      acc += 1.0 / r2;
    e[a] = acc;
  }
  return (uint64_t)acc;
}

#endif
