/* Probe binary: run exactly one stress kernel with explicit fixed work.

   argv = <seed> <fn> <pa> <pb> <pc> <units>

   Prints nothing; writes probe.json (the probe-library label) into the
   working directory.  Work is units * SEG_ITEMS[fn] iterations; wall time is
   measured and reported only. */
#include "stress_workload.h"

int main(int argc, char **argv) {
  if (argc < 7) {
    fprintf(stderr, "usage: %s <seed> <fn> <pa> <pb> <pc> <units>\n",
            argv[0]);
    return 2;
  }
  uint64_t seed = strtoull(argv[1], 0, 10);
  int fn = atoi(argv[2]);
  int pa = atoi(argv[3]), pb = atoi(argv[4]), pc = atoi(argv[5]);
  uint64_t units = strtoull(argv[6], 0, 10);
  if (fn < 0 || fn >= SK_NFN) {
    fprintf(stderr, "fn out of range: %d\n", fn);
    return 2;
  }
  if (units < 1)
    units = 1;

  sk_seed(seed);
  uint64_t iters = 0, init_ms = 0;
  uint64_t t0 = sk_now_ms();
  uint64_t s = workload_run(fn, pa, pb, pc, units, &iters, &init_ms);
  uint64_t ms = sk_now_ms() - t0;

  FILE *f = fopen("probe.json", "w");
  if (!f) {
    perror("probe.json");
    return 1;
  }
  fprintf(f,
          "{\"seed\":%llu,\"fn\":%d,\"name\":\"%s\",\"params\":[%d,%d,%d],"
          "\"units\":%llu,\"iters\":%llu,\"ms\":%llu,\"init_ms\":%llu}\n",
          (unsigned long long)seed, fn, NAMES[fn], pa, pb, pc,
          (unsigned long long)units, (unsigned long long)iters,
          (unsigned long long)ms, (unsigned long long)init_ms);
  fclose(f);
  sink = s;
  return 0;
}
