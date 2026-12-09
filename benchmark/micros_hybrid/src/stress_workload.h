/* Shared workload layer for the fixed-work stress binaries.

   Both hybrid_kernel.c (many segments) and probe_library.c (one segment)
   call workload_run() so pure and hybrid runs use identical kernels, working
   sets and iters arithmetic.  Work is an input: a caller asks for `units`
   work units and gets exactly `units * SEG_ITEMS[fn]` iterations.  No
   wall-clock bound is used anywhere. */
#ifndef STRESS_WORKLOAD_H
#define STRESS_WORKLOAD_H

#include "stress_kernels.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#define SK_NFN 20
#define SK_MAX_SEG 64

static uint64_t B[1 << 25], UPD[1 << 25];
static double D[1 << 25];
static double X[1 << 23], Y[1 << 23], Z[1 << 23], E[1 << 23];
static uint64_t H[(1 << 23) + 1];
static SK_SV TAB[1 << 24];
static double ACC[128];
static volatile uint64_t sink;

/* Working-set sizes in elements (powers of two). */
static const uint64_t WS8[8] = {1ULL << 12, 1ULL << 15, 1ULL << 18, 1ULL << 20,
                                1ULL << 22, 1ULL << 24, 1ULL << 26, 1ULL << 28};
static const uint64_t WS6[6] = {1ULL << 13, 1ULL << 16, 1ULL << 19,
                                1ULL << 22, 1ULL << 24, 1ULL << 26};

static const char *NAMES[SK_NFN] = {
    "chase",  "indirect",  "triad",   "stencil",  "store",
    "tlb",    "heap",      "search",  "dispatch", "tt",
    "fma",    "energy",    "stream",  "copy",     "rand_store",
    "branch", "int_chain", "bitscan", "simd_int", "stride"};

/* Items retired per work unit.  Element kernels count element operations,
   pass kernels count passes, search counts roots. */
static const uint64_t SEG_ITEMS[SK_NFN] = {
    1ULL << 16, /* chase     */
    1ULL << 16, /* indirect  */
    4,          /* triad     */
    1,          /* stencil   */
    1ULL << 16, /* store     */
    1ULL << 14, /* tlb       */
    1ULL << 12, /* heap      */
    64,         /* search    */
    1ULL << 16, /* dispatch  */
    1ULL << 14, /* tt        */
    1ULL << 12, /* fma       */
    1ULL << 14, /* energy    */
    1ULL << 16, /* stream    */
    1ULL << 16, /* copy      */
    1ULL << 14, /* rand_store*/
    1ULL << 16, /* branch    */
    1ULL << 16, /* int_chain */
    1ULL << 14, /* bitscan   */
    1ULL << 16, /* simd_int  */
    1ULL << 14, /* stride    */
};

static uint64_t sk_now_ms(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (uint64_t)t.tv_sec * 1000ull + t.tv_nsec / 1000000ull;
}

/* Run one segment to exactly units * SEG_ITEMS[fn] iterations.
   Returns accumulated work; writes the exact iters and init wall time
   (init is setup, not part of the measured segment body). */
static uint64_t workload_run(int fn, int pa, int pb, int pc, uint64_t units,
                             uint64_t *iters_out, uint64_t *init_ms_out) {
  if (fn < 0 || fn >= SK_NFN)
    fn = 0;
  uint64_t iters = units * SEG_ITEMS[fn];
  uint64_t init_ms = 0, s = 0, p = 0, k = 12345, n = 0, m = 0;
  *iters_out = iters;
  switch (fn) {
  case 0: { /* chase */
    n = WS8[pa & 7] / 8;
    uint64_t ti = sk_now_ms();
    sk_chase_init(B, n);
    init_ms = sk_now_ms() - ti;
    s += sk_chase(B, UPD, n, iters, pb % 3, &p);
    break;
  }
  case 1: { /* indirect */
    n = WS8[pa & 7] / 8;
    s += sk_indirect(B, n, iters, pb % 3, pc, &p);
    break;
  }
  case 2: { /* triad */
    n = WS8[pa & 7] / 8;
    m = n / 3;
    if (m < 16)
      m = 16;
    for (uint64_t i = 0; i < m; i++) {
      D[i] = 1.0;
      D[m + i] = 2.0;
    }
    s += sk_triad(D, m, iters, pb % 3);
    break;
  }
  case 3: { /* stencil */
    int dd = (int[]){64, 128, 192, 256}[pa & 3];
    uint64_t nn = (uint64_t)dd * dd * dd;
    for (uint64_t i = 0; i < nn; i++)
      D[i] = 1.0;
    s += sk_stencil(D, UPD, dd, iters, pb % 2 ? 19 : 7);
    break;
  }
  case 4: { /* store */
    n = WS8[pa & 3] / 8;
    s += sk_store(B, n, iters, pc);
    break;
  }
  case 5: { /* tlb */
    uint64_t stride = (uint64_t[]){4096,     65536,    2097152,
                                   16777216, 67108864, 268435456}[pa % 6] /
                      8;
    if (stride < 1)
      stride = 1;
    uint64_t ti = sk_now_ms();
    sk_tlb_init(B, 33554432, stride, pc);
    init_ms = sk_now_ms() - ti;
    s += sk_tlb(B, iters, &p);
    break;
  }
  case 6: { /* heap */
    n = WS6[pa % 6] / 8;
    s += sk_heap(H, n, iters, pb % 3);
    break;
  }
  case 7: { /* search */
    int depth = (int[]){6, 8, 10, 12}[pa & 3];
    int win = (int[]){32, 128, 512, 1000000}[pb & 3];
    s += sk_search(depth, win, iters);
    break;
  }
  case 8: { /* dispatch */
    int cases = pc ? 16 : 8;
    s += sk_dispatch(iters, pb & 3, cases);
    break;
  }
  case 9: { /* tt */
    n = WS8[pa & 7] / 16;
    if (n < 16)
      n = 16;
    s += sk_tt(TAB, n, iters, pc, pb % 2 ? 50 : 0, &k);
    break;
  }
  case 10: { /* fma */
    int width = pa & 3, chain = (int[]){1, 4, 16}[pb % 3];
    for (int i = 0; i < 128; i++)
      ACC[i] = 1.0 + i;
    s += sk_fma(ACC, iters, width, chain);
    break;
  }
  case 11: { /* energy */
    n = WS6[pa % 6] / 8;
    if (n > 8388608)
      n = 8388608;
    for (uint64_t i = 0; i < n; i++) {
      X[i] = 1.0 + (double)i * 1e-6;
      Y[i] = 2.0;
      Z[i] = 3.0;
    }
    s += sk_energy(X, Y, Z, E, n, iters, pb % 3);
    break;
  }
  case 12: { /* stream */
    n = WS8[pa & 7] / 8;
    if (n > (1ULL << 23))
      n = 1ULL << 23;
    for (uint64_t i = 0; i < n; i++)
      X[i] = 1.0 + (double)i * 1e-6;
    s += sk_stream(X, n, iters);
    break;
  }
  case 13: { /* copy */
    n = WS8[pa & 7] / 8;
    if (n > (1ULL << 23))
      n = 1ULL << 23;
    for (uint64_t i = 0; i < n; i++)
      X[i] = 1.0 + (double)i * 1e-6;
    s += sk_copy(Z, X, n, iters);
    break;
  }
  case 14: { /* rand_store */
    n = WS8[pa & 7] / 8;
    s += sk_rand_store(B, n, iters, pb % 3);
    break;
  }
  case 15: { /* branch */
    s += sk_branch(iters, pb % 3);
    break;
  }
  case 16: { /* int_chain */
    s += sk_int_chain(iters, pb % 3);
    break;
  }
  case 17: { /* bitscan */
    n = WS8[pa & 7] / 8;
    s += sk_bitscan(B, n, iters, pb % 3);
    break;
  }
  case 18: { /* simd_int */
    n = WS8[pa & 7] / 8;
    if (n < 8)
      n = 8;
    s += sk_simd_int(B, n, iters, pb % 3);
    break;
  }
  default: { /* stride */
    n = WS8[pa & 7] / 8;
    uint64_t stride = (uint64_t[]){1, 4, 64, 4096}[pb & 3];
    s += sk_stride(B, n, iters, stride);
    break;
  }
  }
  *init_ms_out = init_ms;
  return s;
}

#endif
