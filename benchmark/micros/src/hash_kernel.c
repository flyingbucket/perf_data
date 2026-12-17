/* hash-probe family: tt / sv. argv: loops mode ws_idx k2 k3.
   SPEC seeds: search.cpp:441,475 (ProbeTT/StoreTT), perl hv.c/sv.c. */
#include <stdint.h>
#include <stdlib.h>
static uint64_t rs = 9999999999999999ull;
static uint64_t xr(void) {
  rs ^= rs << 13;
  rs ^= rs >> 7;
  rs ^= rs << 17;
  return rs;
}
static volatile uint64_t sink;
static const uint64_t WS[8] = {4096,    32768,    262144,   1048576,
                               4194304, 16777216, 67108864, 268435456};
typedef struct {
  uint64_t key, val;
  uint32_t refs, pad;
} SV;
static SV tab[16777216];
int main(int argc, char **argv) {
  uint64_t loops = strtoull(argv[1], 0, 10);
  int mode = atoi(argv[2]), k1 = atoi(argv[3]), k2 = atoi(argv[4]),
      k3 = argc > 5 ? atoi(argv[5]) : 0;
  uint64_t n = WS[k1 & 7] / 16;
  if (n < 16)
    n = 16;
  uint64_t s = 0, k = 12345;
  for (uint64_t i = 0; i < loops; i++) {
    if (mode == 0) {
      uint64_t idx = (k * 0x9E3779B97F4A7C15ull) % n;
      if (k2 == 1)
        k = tab[idx].val ^ i; /* chained: latency bound */
      else
        k = xr(); /* independent: MLP bound */
      if (k3 == 50 && (xr() & 1))
        tab[idx].val = k; /* hit-ish mix */
      else
        tab[idx].val = k;
      s += tab[idx].key;
      tab[idx].key = k;
    } else {
      uint64_t idx = (k * 0x9E3779B97F4A7C15ull) % n;
      k = xr();
      uint64_t occupied = (xr() % 100) < (uint64_t[]){25, 50, 90}[k2 % 3];
      if (occupied && tab[idx].key == k) {
        tab[idx].refs++;
        s += tab[idx].val;
      } else {
        tab[idx].key = k;
        tab[idx].val = i;
        tab[idx].refs = 1;
      }
    }
  }
  sink = s;
  return 0;
}
