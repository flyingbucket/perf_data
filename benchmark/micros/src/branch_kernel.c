/* branch/pointer family: heap / list / search / dispatch / bitscan.
   argv: loops mode k1 k2. SPEC seeds: cmessageheap.cc:166,202,250,
   search.cpp:441, exchange2.F90:10, op.c:729-730. */
#include <stdint.h>
#include <stdlib.h>
static uint64_t rs = 7777777777777777ull;
static uint64_t xr(void) {
  rs ^= rs << 13;
  rs ^= rs >> 7;
  rs ^= rs << 17;
  return rs;
}
static volatile uint64_t sink;
static const uint64_t WS[6] = {8192,    65536,    524288,
                               4194304, 16777216, 67108864};
static uint64_t h[8388609];
typedef struct Node {
  struct Node *next, *prev;
  uint64_t key;
} Node;
static Node pool[4194304];
static int used[9];
static uint64_t nodes;
static int search(int depth, int64_t alpha, int64_t beta, int win) {
  nodes++;
  if (depth == 0)
    return (int)(xr() & 1023) - 512;
  int64_t best = -1000000;
  for (int m = 0; m < 3; m++) {
    int64_t v = -search(depth - 1, -beta, -alpha, win);
    if (v > best)
      best = v;
    if (best > alpha)
      alpha = best;
    if (alpha >= beta)
      break;
  }
  return (int)best;
}
int main(int argc, char **argv) {
  uint64_t loops = strtoull(argv[1], 0, 10);
  int mode = atoi(argv[2]), k1 = atoi(argv[3]), k2 = atoi(argv[4]);
  uint64_t s = 0;
  if (mode == 0) { /* heap sift */
    uint64_t n = WS[k1 % 6] / 8, live = 0;
    for (uint64_t op = 0; op < loops; op++) {
      uint64_t k;
      if (k2 == 0)
        k = xr();
      else if (k2 == 1)
        k = op * 7 + (xr() % 16); /* nearly sorted */
      else
        k = ~op * 7 + (xr() % 16); /* reversed */
      if (live < n / 2 || (xr() & 1)) {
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
  } else if (mode == 1) { /* list churn */
    uint64_t n = (uint64_t[]){65536, 524288, 4194304, 16777216}[k1 & 3] / 24;
    Node head = {&head, &head, 0};
    for (uint64_t i = 0; i < n; i++)
      pool[i].key = xr();
    uint64_t live = 0;
    for (uint64_t op = 0; op < loops; op++) {
      Node *nd = &pool[xr() % n];
      int insert = (k2 == 0) ? (xr() % 10 < 9)
                             : (k2 == 1 ? (xr() & 1) : (xr() % 10 < 1));
      if (insert && nd->prev == NULL && nd->next == NULL) {
        Node *at = head.next;
        uint64_t st = xr() % 8;
        while (st-- && at->next != &head)
          at = at->next;
        nd->next = at->next;
        nd->prev = at;
        at->next->prev = nd;
        at->next = nd;
        live++;
      } else if (nd->prev != NULL) {
        nd->prev->next = nd->next;
        nd->next->prev = nd->prev;
        nd->prev = NULL;
        nd->next = NULL;
        live--;
      }
      s += live;
    }
  } else if (mode == 2) { /* branchy search */
    int depth = (int[]){6, 8, 10, 12}[k1 & 3];
    int win = (int[]){32, 128, 512, 1000000}[k2 & 3];
    for (uint64_t r = 0; r < loops; r++)
      s += (uint64_t)search(depth, -win, win, win);
    s += nodes;
  } else if (mode == 3) { /* op dispatch */
    int cases = (k2 == 0) ? 8 : 16;
    uint64_t a = 1, b = 2, c = 3;
    for (uint64_t i = 0; i < loops; i++) {
      uint64_t r = xr();
      uint64_t op;
      if (k1 == 0)
        op = r % cases;
      else if (k1 == 1)
        op = (r % 10 < 9) ? 0 : (r % cases);
      else if (k1 == 2)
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
    s += a + b + c;
  } else { /* bit scan */
    uint64_t masks[4096];
    int nm = (k2 == 0) ? 64 : 4096;
    int dens = (int[]){1, 10, 50, 100}[k1 & 3];
    for (int i = 0; i < nm; i++) {
      uint64_t m = 0;
      for (int b = 0; b < 64; b++)
        if ((int)(xr() % 100) < dens)
          m |= 1ull << b;
      masks[i] = m;
    }
    for (uint64_t i = 0; i < loops; i++) {
      uint64_t m = masks[i % nm] ^ (i >> 6);
      while (m) {
        s += (uint64_t)__builtin_ctzll(m);
        m &= m - 1;
      }
    }
  }
  sink = s;
  return 0;
}
