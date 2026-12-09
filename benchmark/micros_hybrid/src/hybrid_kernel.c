/* Hybrid microbench: one binary, argv = <budget_ms> <seed>.
   Builds a random sequence of 2-6 stress segments (function + parameters +
   time slice 50-500 ms) from stress_kernels.h, runs them back-to-back until
   the wall budget is reached, and writes composition.json (the ground-truth
   mixture label) into the working directory. Single thread; pin via taskset. */
#include "stress_kernels.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

static uint64_t B[1 << 25], UPD[1 << 25];
static double D[1 << 25];
static double X[1 << 23], Y[1 << 23], Z[1 << 23], E[1 << 23];
static uint64_t H[(1 << 23) + 1];
static SK_SV TAB[1 << 24];
static double ACC[128];
static volatile uint64_t sink;

// WS8: 8个等级的工作集大小 (单位: 元素个数)
static const uint64_t WS8[8] = {
    1ULL << 12, // 4k
    1ULL << 15, // 32k
    1ULL << 18, // 256k
    1ULL << 20, // 1M
    1ULL << 22, // 4M
    1ULL << 24, // 16M
    1ULL << 26, // 64M
    1ULL << 28  // 256M
};

// WS6: 6个等级的工作集大小 (单位: 元素个数)
static const uint64_t WS6[6] = {
    1ULL << 13, // 8k
    1ULL << 16, // 64k
    1ULL << 19, // 512k
    1ULL << 22, // 4M
    1ULL << 24, // 16M
    1ULL << 26  // 64M
};

static const char *NAMES[13] = {
    "chase",  "indirect", "triad", "stencil", "store",  "tlb", "heap",
    "search", "dispatch", "tt",    "fma",     "energy", "idle"};

static uint64_t now_ms(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (uint64_t)t.tv_sec * 1000ull + t.tv_nsec / 1000000;
}

/* Plan RNG is separate from the kernel RNG. The kernel bodies call sk_xr()
   a number of times that depends on measured wall time, so a shared stream
   would make later segments differ between these two machines. Generating
   the whole plan up front keeps fn/params/slice identical per seed. */
static uint64_t plan_state;
static uint64_t plan_xr(void) {
  plan_state ^= plan_state << 13;
  plan_state ^= plan_state >> 7;
  plan_state ^= plan_state << 17;
  return plan_state;
}

#define MAX_SEG 64

int main(int argc, char **argv) {
  uint64_t budget = strtoull(argv[1], 0, 10);
  uint64_t seed = strtoull(argv[2], 0, 10);
  sk_seed(seed);
  plan_state = seed * 0x9E3779B97F4A7C15ull + 0x1234567ull;
  for (int i = 0; i < 128; i++)
    ACC[i] = 1.0 + i;
  uint64_t p = 0, k = 12345, s = 0;
  int nseg = 2 + (int)(plan_xr() % 5);
  uint64_t mean_slice = budget / (uint64_t)nseg;
  int pfn[MAX_SEG], ppa[MAX_SEG], ppb[MAX_SEG], ppc[MAX_SEG];
  uint64_t pslice[MAX_SEG];
  uint64_t planned = 0;
  for (int seg = 0; seg < nseg; seg++) {
    pfn[seg] = (int)(plan_xr() % 13);
    pslice[seg] = (seg == nseg - 1) ? (budget - planned)
                                    : mean_slice * (50 + plan_xr() % 101) / 100;
    if (pslice[seg] < 50)
      pslice[seg] = 50;
    planned += pslice[seg];
    ppa[seg] = (int)(plan_xr() % 8);
    ppb[seg] = (int)(plan_xr() % 4);
    ppc[seg] = (int)(plan_xr() % 2);
  }
  FILE *f = fopen("composition.json", "w");
  fprintf(f, "{\"seed\":%llu,\"budget_ms\":%llu,\"segments\":[",
          (unsigned long long)seed, (unsigned long long)budget);
  uint64_t total = 0;
  for (int seg = 0; seg < nseg; seg++) {
    int fn = pfn[seg];
    uint64_t slice = pslice[seg];
    if (total + slice > budget)
      slice = budget - total;
    int pa = ppa[seg], pb = ppb[seg], pc = ppc[seg];
    /* deterministic per-segment seed: init structures do not depend on
       how many iterations earlier segments managed to run */
    sk_seed(seed * 131ull + (uint64_t)seg + 1ull);
    uint64_t iters = 0, init_ms = 0;
    uint64_t t0 = now_ms();
    uint64_t n = 0, m = 0;
    int Dd = 0;
    switch (fn) {
    case 0: {
      n = WS8[pa] / 8;
      uint64_t ti = now_ms();
      sk_chase_init(B, n);
      init_ms = now_ms() - ti;
      while (now_ms() - t0 < slice) {
        s += sk_chase(B, UPD, n, 1 << 16, pb % 3, &p);
        iters += 1 << 16;
      }
      break;
    }
    case 1: {
      n = WS8[pa] / 8;
      while (now_ms() - t0 < slice) {
        s += sk_indirect(B, n, 1 << 16, pb % 3, pc, &p);
        iters += 1 << 16;
      }
      break;
    }
    case 2: {
      n = WS8[pa] / 8;
      m = n / 3;
      if (m < 16)
        m = 16;
      for (uint64_t i = 0; i < m; i++) {
        D[i] = 1.0;
        D[m + i] = 2.0;
      }
      while (now_ms() - t0 < slice) {
        s += sk_triad(D, m, 4, pb % 3);
        iters += 4;
      }
      break;
    }
    case 3: {
      Dd = (int[]){64, 128, 192, 256}[pa & 3];
      uint64_t nn = (uint64_t)Dd * Dd * Dd;
      for (uint64_t i = 0; i < nn; i++)
        D[i] = 1.0;
      while (now_ms() - t0 < slice) {
        s += sk_stencil(D, UPD, Dd, 1, pb % 2 ? 19 : 7);
        iters += 1;
      }
      break;
    }
    case 4: {
      n = WS8[pa & 3] / 8;
      while (now_ms() - t0 < slice) {
        s += sk_store(B, n, 1 << 16, pc);
        iters += 1 << 16;
      }
      break;
    }
    case 5: {
      uint64_t stride = (uint64_t[]){4096,     65536,    2097152,
                                     16777216, 67108864, 268435456}[pa % 6] /
                        8;
      if (stride < 1)
        stride = 1;
      uint64_t ti = now_ms();
      sk_tlb_init(B, 33554432, stride, pc);
      init_ms = now_ms() - ti;
      while (now_ms() - t0 < slice) {
        s += sk_tlb(B, 1 << 14, &p);
        iters += 1 << 14;
      }
      break;
    }
    case 6: {
      n = WS6[pa % 6] / 8;
      while (now_ms() - t0 < slice) {
        s += sk_heap(H, n, 1 << 12, pb % 3);
        iters += 1 << 12;
      }
      break;
    }
    case 7: {
      int depth = (int[]){6, 8, 10, 12}[pa & 3];
      int win = (int[]){32, 128, 512, 1000000}[pb & 3];
      while (now_ms() - t0 < slice) {
        s += sk_search(depth, win, 64);
        iters += 64;
      }
      break;
    }
    case 8: {
      int cases = pc ? 16 : 8;
      while (now_ms() - t0 < slice) {
        s += sk_dispatch(1 << 16, pb & 3, cases);
        iters += 1 << 16;
      }
      break;
    }
    case 9: {
      n = WS8[pa] / 16;
      if (n < 16)
        n = 16;
      while (now_ms() - t0 < slice) {
        s += sk_tt(TAB, n, 1 << 14, pc, pb % 2 ? 50 : 0, &k);
        iters += 1 << 14;
      }
      break;
    }
    case 10: {
      int width = pa & 3, chain = (int[]){1, 4, 16}[pb % 3];
      while (now_ms() - t0 < slice) {
        s += sk_fma(ACC, 1 << 12, width, chain);
        iters += 1 << 12;
      }
      break;
    }
    case 11: {
      n = WS6[pa % 6] / 8;
      if (n > 8388608)
        n = 8388608;
      for (uint64_t i = 0; i < n; i++) {
        X[i] = 1.0 + i * 1e-6;
        Y[i] = 2.0;
        Z[i] = 3.0;
      }
      while (now_ms() - t0 < slice) {
        s += sk_energy(X, Y, Z, E, n, 1 << 14, pb % 3);
        iters += 1 << 14;
      }
      break;
    }
    default: {
      struct timespec ts = {(time_t)(slice / 1000),
                            (long)(slice % 1000) * 1000000};
      nanosleep(&ts, 0);
      iters = slice;
      break;
    }
    }
    uint64_t ms = now_ms() - t0;
    total += ms;
    fprintf(f,
            "%s{\"fn\":%d,\"name\":\"%s\",\"params\":[%d,%d,%d],\"iters\":%llu,"
            "\"ms\":%llu,\"init_ms\":%llu}",
            seg ? "," : "", fn, NAMES[fn], pa, pb, pc,
            (unsigned long long)iters, (unsigned long long)ms,
            (unsigned long long)init_ms);
  }
  fprintf(f, "],\"total_ms\":%llu}\n", (unsigned long long)total);
  fclose(f);
  sink = s;
  return 0;
}
