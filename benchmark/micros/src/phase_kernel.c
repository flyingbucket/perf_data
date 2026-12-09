/* phase-structure family: freq ramp / behaviour mix.
   argv: loops mode k1 k2. Guarantees >=3 change-points per run. */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>
static uint64_t rs = 5555555555555555ull;
static uint64_t xr(void) {
  rs ^= rs << 13;
  rs ^= rs >> 7;
  rs ^= rs << 17;
  return rs;
}
static volatile uint64_t sink;
static uint64_t b[1048576];
static double d[262144];
static uint64_t now_us(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (uint64_t)t.tv_sec * 1000000ull + t.tv_nsec / 1000;
}
int main(int argc, char **argv) {
  uint64_t loops = strtoull(argv[1], 0, 10);
  int mode = atoi(argv[2]), k1 = atoi(argv[3]), k2 = atoi(argv[4]);
  uint64_t s = 0, p = 0;
  for (uint64_t i = 0; i < 1048576; i++)
    b[i] = xr() % 1048576;
  for (uint64_t i = 0; i < 262144; i++)
    d[i] = 1.0;
  if (mode == 0) { /* freq ramp: burst busy / idle sleep */
    uint64_t burst = (uint64_t[]){1000, 10000, 100000, 1000000}[k1 & 3];
    int duty = (k2 == 0) ? 25 : 75;
    for (uint64_t c = 0; c < loops; c++) {
      uint64_t t0 = now_us();
      while (now_us() - t0 < burst * (uint64_t)duty / 100) {
        p = b[p];
        s += p;
      }
      struct timespec ts = {0, (long)(burst * (100 - duty) / 100) * 1000};
      nanosleep(&ts, 0);
    }
  } else { /* behaviour mix, switch every period ms */
    uint64_t period = (uint64_t[]){50, 200, 1000}[k2 % 3] * 1000;
    for (uint64_t c = 0; c < loops; c++) {
      uint64_t t0 = now_us();
      int ph = (int)(c % 4);
      while (now_us() - t0 < period) {
        if (k1 == 0) {
          if (ph < 2) {
            p = b[p];
            s += p;
          } else {
            for (int i = 0; i < 256; i++)
              d[i] = d[i] * 1.0000001 + 0.5;
            s += (uint64_t)d[0];
          }
        } else if (k1 == 1) {
          if (ph < 2) {
            int64_t v = (int64_t)(xr() & 1023) - 512;
            if (v > 0)
              s += v;
            else
              s -= v;
          } else {
            for (int i = 0; i < 256; i++)
              d[i] = sqrt(d[i] + 1.0);
            s += (uint64_t)d[1];
          }
        } else if (k1 == 2) {
          if (ph < 2) {
            uint64_t i = 1 + (xr() % 1000);
            while (i > 1 && b[i >> 1] > b[i]) {
              uint64_t t = b[i];
              b[i] = b[i >> 1];
              b[i >> 1] = t;
              i >>= 1;
            }
            s += i;
          } else {
            b[xr() % 1048576] = c;
            s += b[0];
          }
        } else {
          if (ph < 2) {
            for (int i = 0; i < 256; i++)
              d[i] = d[i] + 3.0 * d[(i + 1) % 262144];
            s += (uint64_t)d[2];
          } else {
            int64_t v = (int64_t)(xr() & 1023) - 512;
            if (v > 0)
              s += v;
            else
              s -= v;
          }
        }
      }
    }
  }
  sink = s;
  return 0;
}
