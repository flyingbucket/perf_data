/* Hybrid stress binary: one binary, explicit fixed-work plan, no wall clock.

   argv = <seed> <fn>:<pa>:<pb>:<pc>:<units> ...

   The plan (functions, parameters and work units of every segment) is an
   input, not something sampled at run time.  Every segment runs exactly
   units * SEG_ITEMS[fn] iterations, so a given plan retires the same work on
   every machine; wall time is measured and reported, never used to stop a
   segment.  composition.json records the plan plus measured times.

   Single thread; pin via taskset. */
#include "stress_workload.h"

int main(int argc, char **argv) {
  if (argc < 2) {
    fprintf(stderr, "usage: %s <seed> <fn>:<pa>:<pb>:<pc>:<units> ...\n",
            argv[0]);
    return 2;
  }
  uint64_t seed = strtoull(argv[1], 0, 10);
  int nseg = argc - 2;
  if (nseg < 1)
    nseg = 1;
  if (nseg > SK_MAX_SEG)
    nseg = SK_MAX_SEG;

  int pfn[SK_MAX_SEG], ppa[SK_MAX_SEG], ppb[SK_MAX_SEG], ppc[SK_MAX_SEG];
  uint64_t punits[SK_MAX_SEG];
  for (int seg = 0; seg < nseg; seg++) {
    unsigned long long units = 1;
    if (seg + 2 < argc) {
      int got = sscanf(argv[seg + 2], "%d:%d:%d:%d:%llu", &pfn[seg],
                       &ppa[seg], &ppb[seg], &ppc[seg], &units);
      if (got != 5) {
        fprintf(stderr, "bad segment %d: %s\n", seg, argv[seg + 2]);
        return 2;
      }
    } else {
      pfn[seg] = 0;
      ppa[seg] = ppb[seg] = ppc[seg] = 0;
    }
    if (units < 1)
      units = 1;
    punits[seg] = (uint64_t)units;
  }

  FILE *f = fopen("composition.json", "w");
  if (!f) {
    perror("composition.json");
    return 1;
  }
  uint64_t total_units = 0;
  for (int seg = 0; seg < nseg; seg++)
    total_units += punits[seg];
  fprintf(f, "{\"seed\":%llu,\"work_units\":%llu,\"segments\":[",
          (unsigned long long)seed, (unsigned long long)total_units);

  uint64_t total_ms = 0, total_iters = 0, s = 0;
  for (int seg = 0; seg < nseg; seg++) {
    int fn = pfn[seg];
    if (fn < 0 || fn >= SK_NFN)
      fn = 0;
    /* deterministic per-segment kernel seed: structures depend only on the
       plan, never on how fast the machine ran an earlier segment. */
    sk_seed(seed * 131ull + (uint64_t)seg + 1ull);
    uint64_t iters = 0, init_ms = 0;
    uint64_t t0 = sk_now_ms();
    s += workload_run(fn, ppa[seg], ppb[seg], ppc[seg], punits[seg], &iters,
                      &init_ms);
    uint64_t ms = sk_now_ms() - t0;
    total_ms += ms;
    total_iters += iters;
    fprintf(f,
            "%s{\"fn\":%d,\"name\":\"%s\",\"params\":[%d,%d,%d],"
            "\"units\":%llu,\"iters\":%llu,\"ms\":%llu,\"init_ms\":%llu}",
            seg ? "," : "", fn, NAMES[fn], ppa[seg], ppb[seg], ppc[seg],
            (unsigned long long)punits[seg], (unsigned long long)iters,
            (unsigned long long)ms, (unsigned long long)init_ms);
  }
  fprintf(f, "],\"total_iters\":%llu,\"total_ms\":%llu}\n",
          (unsigned long long)total_iters, (unsigned long long)total_ms);
  fclose(f);
  sink = s;
  return 0;
}
