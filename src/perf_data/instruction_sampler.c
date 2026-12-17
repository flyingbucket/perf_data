// Linux perf group sampler for single-copy, single-thread SPEC invocations.
// argv: RAW CPU PMU_TYPE PERIOD event... -- executable arg...
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/perf_event.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

enum { MAX_EVENTS = 6, PAGES = 64 };
struct group_read {
  uint64_t nr, enabled, running, value[MAX_EVENTS];
};
static void fail(const char *msg) {
  perror(msg);
  exit(125);
}

static const struct event {
  const char *name;
  uint32_t type;
  uint64_t config;
} events[] = {
    {"instructions", PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS},
    {"branches", PERF_TYPE_HARDWARE, PERF_COUNT_HW_BRANCH_INSTRUCTIONS},
    {"branch_misses", PERF_TYPE_HARDWARE, PERF_COUNT_HW_BRANCH_MISSES},
    {"l1_dcache_loads", PERF_TYPE_HW_CACHE, PERF_COUNT_HW_CACHE_L1D},
    {"l1_dcache_load_misses", PERF_TYPE_HW_CACHE,
     PERF_COUNT_HW_CACHE_L1D | (1ULL << 16)},
    {"dtlb_load_misses", PERF_TYPE_HW_CACHE,
     PERF_COUNT_HW_CACHE_DTLB | (1ULL << 16)},
    {"cache_references", PERF_TYPE_HARDWARE, PERF_COUNT_HW_CACHE_REFERENCES},
    {"cache_misses", PERF_TYPE_HARDWARE, PERF_COUNT_HW_CACHE_MISSES},
    {"l1_icache_load_misses", PERF_TYPE_HW_CACHE,
     PERF_COUNT_HW_CACHE_L1I | (1ULL << 16)},
    {"itlb_load_misses", PERF_TYPE_HW_CACHE,
     PERF_COUNT_HW_CACHE_ITLB | (1ULL << 16)},
    {"dtlb_loads", PERF_TYPE_HW_CACHE, PERF_COUNT_HW_CACHE_DTLB},
    {"cycles", PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES},
    {"ref_cycles", PERF_TYPE_HARDWARE, PERF_COUNT_HW_REF_CPU_CYCLES}};

static void emit(FILE *out, const char *kind, unsigned tid,
                 const struct group_read *g, int n) {
  if (g->nr != (unsigned)n) {
    fprintf(stderr, "incomplete PMU group\n");
    exit(125);
  }
  fprintf(out, "%s,%u,%" PRIu64 ",%" PRIu64, kind, tid, g->enabled, g->running);
  for (int i = 0; i < n; ++i)
    fprintf(out, ",%" PRIu64, g->value[i]);
  fputc('\n', out);
}

// A perf ring record may wrap around the end of the mmap data pages.
static void ring_copy(const struct perf_event_mmap_page *m, uint64_t offset,
                      void *dst, size_t len) {
  const char *ring = (const char *)m + m->data_offset;
  size_t pos = offset % m->data_size, part = m->data_size - pos;
  if (part > len)
    part = len;
  memcpy(dst, ring + pos, part);
  memcpy((char *)dst + part, ring, len - part);
}

static void drain(struct perf_event_mmap_page *m, FILE *out, int n) {
  uint64_t head = __atomic_load_n(&m->data_head, __ATOMIC_ACQUIRE);
  uint64_t tail = m->data_tail;
  while (tail < head) {
    struct perf_event_header h;
    ring_copy(m, tail, &h, sizeof(h));
    if (h.size < sizeof(h) || h.size > head - tail) {
      fprintf(stderr, "incomplete perf record\n");
      exit(125);
    }
    if (h.type == PERF_RECORD_SAMPLE || h.type == PERF_RECORD_READ) {
      uint32_t ids[2];
      struct group_read g = {0};
      size_t bytes = (3 + n) * sizeof(uint64_t);
      if (h.size != sizeof(h) + sizeof(ids) + bytes) {
        fprintf(stderr, "unexpected sample layout\n");
        exit(125);
      }
      ring_copy(m, tail + sizeof(h), ids, sizeof(ids));
      ring_copy(m, tail + sizeof(h) + sizeof(ids), &g, bytes);
      emit(out, h.type == PERF_RECORD_SAMPLE ? "sample" : "task_exit", ids[1],
           &g, n);
    } else if (h.type == PERF_RECORD_LOST ||
               h.type == PERF_RECORD_LOST_SAMPLES ||
               h.type == PERF_RECORD_THROTTLE) {
      fprintf(stderr, "lost or throttled PMU samples\n");
      exit(125);
    }
    tail += h.size;
  }
  __atomic_store_n(&m->data_tail, tail, __ATOMIC_RELEASE);
}

int main(int argc, char **argv) {
  if (argc < 8)
    return 125;
  int split = 5;
  while (split < argc && strcmp(argv[split], "--") != 0)
    ++split;
  int n = split - 5;
  if (split + 1 >= argc || n < 1 || n > MAX_EVENTS ||
      strcmp(argv[5], "instructions"))
    return 125;
  int cpu = atoi(argv[2]);
  uint64_t pmu = strtoull(argv[3], NULL, 10),
           period = strtoull(argv[4], NULL, 10);
  FILE *out = fopen(argv[1], "we");
  if (!out)
    fail("open raw trace");
  fprintf(out, "record,tid,enabled,running");
  for (int i = 0; i < n; ++i)
    fprintf(out, ",%s", argv[5 + i]);
  fputc('\n', out);

  pid_t parent = getpid(), child = fork();
  if (child < 0)
    fail("fork");
  if (!child) {
    if (prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() != parent)
      _exit(125);
    raise(SIGSTOP);
    execvp(argv[split + 1], &argv[split + 1]);
    perror("exec workload");
    _exit(127);
  }
  int status, leader = -1, last = -1;
  if (waitpid(child, &status, WUNTRACED) != child || !WIFSTOPPED(status))
    fail("stop workload");
  for (int i = 0; i < n; ++i) {
    const struct event *event = NULL;
    for (size_t j = 0; j < sizeof(events) / sizeof(events[0]); ++j)
      if (!strcmp(argv[5 + i], events[j].name))
        event = &events[j];
    if (!event)
      return 125;
    struct perf_event_attr a = {0};
    a.size = sizeof(a);
    a.type = event->type;
    a.config = event->config | (pmu << 32);
    a.exclude_kernel = a.exclude_hv = a.inherit = 1;
    a.read_format = PERF_FORMAT_GROUP | PERF_FORMAT_TOTAL_TIME_ENABLED |
                    PERF_FORMAT_TOTAL_TIME_RUNNING;
    if (!i) {
      a.disabled = a.pinned = a.enable_on_exec = 1;
      a.sample_period = period;
      a.sample_type = PERF_SAMPLE_TID | PERF_SAMPLE_READ;
      a.wakeup_events = 1;
    }
    // The last sibling is detached first on inherited task exit. At that
    // point the group read still contains every member, including its tail.
    a.inherit_stat = i == n - 1;
    int fd = syscall(SYS_perf_event_open, &a, child, cpu, leader,
                     PERF_FLAG_FD_CLOEXEC);
    if (fd < 0)
      fail(event->name);
    if (!i)
      leader = fd;
    last = fd;
  }
  size_t len = (1 + PAGES) * sysconf(_SC_PAGESIZE);
  struct perf_event_mmap_page *m =
      mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_SHARED, leader, 0);
  if (m == MAP_FAILED)
    fail("mmap perf ring");
  if (last != leader && ioctl(last, PERF_EVENT_IOC_SET_OUTPUT, leader) < 0)
    fail("route task exit read");
  if (kill(child, SIGCONT))
    fail("resume workload");
  struct pollfd pfd = {.fd = leader, .events = POLLIN};
  for (;;) {
    drain(m, out, n);
    pid_t done = waitpid(child, &status, WNOHANG);
    if (done < 0)
      fail("waitpid");
    if (done)
      break;
    if (poll(&pfd, 1, 100) < 0 && errno != EINTR)
      fail("poll");
  }
  drain(m, out, n);
  struct group_read final = {0};
  size_t bytes = (3 + n) * sizeof(uint64_t);
  if (read(leader, &final, sizeof(final)) != (ssize_t)bytes)
    fail("final PMU group read");
  emit(out, "exit", 0, &final, n);
  if (fclose(out))
    fail("write raw trace");
  return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
