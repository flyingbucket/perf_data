# Fixed-work stress kernels: expanded kernels, hybrid plans, probe library

**Goal:** Replace the time-budgeted hybrid driver and the 306-config pure micro
grid with a fixed-work stress corpus:

- `stress_kernels.h` grows to 20 independent kernels (cpu / cache / tlb /
  memory / bandwidth / fp / branch).
- `hybrid_kernel.c` runs an explicit per-segment work plan passed in argv and
  writes `composition.json`. No wall-clock budget.
- `probe_library.c` runs exactly one kernel, fixed work, and writes `probe.json`.
  The collected probe runs *are* the probe library (no more cherry-picking 16
  pure-micro configs).
- The old `benchmark/micros/` pure grid and its data are dropped.

**Repos:** kernels + collector in `perf_data`; read-side adapter + probe
library in `perf_pred`. Both are git repos.

## Global constraints

- Work is an input. Every kernel call receives explicit `iters`; no
  `now_ms()`/`now_us()` loop bound, no calibration, no retry rescaling.
- A given config must produce identical `units`/`iters` on every machine.
  Plans are generated once on the reference machine and committed.
- Run length still has to fit the collector gate (5-60 s). Plans are sized
  from measured cost with a target well inside the gate.
- Do not change either model's training algorithm or reported metrics.

## Tasks

1. **Kernels.** Append 8 kernels to `stress_kernels.h`:
   `stream`, `copy`, `rand_store`, `branch`, `int_chain`, `bitscan`,
   `simd_int`, `stride`. Total 20. Every kernel takes explicit `iters`.
   Test: `tests/test_stress_kernels.py` compiles a harness that runs each
   function and checks determinism for fixed iters.

2. **Workload dispatcher.** New `stress_workload.h`: buffers, `NAMES`,
   `SEG_ITEMS`, `workload_run(fn, pa, pb, pc, units, &iters, &init_ms)`.
   Test: harness checks `iters == units * SEG_ITEMS[fn]` and fn/param
   determinism.

3. **Hybrid driver.** `hybrid_kernel.c` argv:
   `<seed> <fn>:<pa>:<pb>:<pc>:<units> ...`. Runs each segment to its exact
   iters, writes `composition.json` (schema kept, `ms` measured only).
   No wall-clock stop. Test: `tests/test_hybrid.py` rewritten.

4. **Probe driver.** `probe_library.c` argv:
   `<seed> <fn> <pa> <pb> <pc> <units>`. Writes `probe.json` with fn/name/
   params/units/iters/ms. Test: `tests/test_hybrid.py::test_probe_*`.

5. **Plan generator.** `benchmark/micros_hybrid/tools/gen_plans.py` builds
   `hybrid_kernel` + `probe_library`, measures ns/unit per `(fn, params)`,
   and writes explicit `configs.json` (240 hybrid mixtures) and
   `probe_configs.json` (>=16 probes covering all 20 functions). Run once on
   the reference machine; commit outputs. Test: `tests/test_plans.py`.

6. **Collector.** `scripts/collect_micros.py`: `--hybrid` reads
   `configs.json`, `--probe` reads `probe_configs.json`, explicit argv,
   config names `hybrid_microbench` / `stress_probe`, copies
   `composition.json` / `probe.json` into each run dir, drops calibration,
   feedback rescaling and the pure path. Test: `tests/test_micro_collect.py`.

7. **Adapter.** `perf_pred/data/micro_adapter.py`: add `build_probe_npz`
   (processed `probe_*_r_micro.parquet` -> npz + `probe_library.json`).
   Keep `build_hybrid_npz`. Test: `tests/data/test_micro_adapter.py`.

8. **Probe library.** `perf_pred/data/probe_library.py` derives the default
   from the generated library; `corpus.load_probe_bank` unchanged contract.
   Test: `tests/data/test_probe_library.py`.

9. **Scripts.** `scripts/collect_stress_magi_desktop.sh` and
   `scripts/collect_stress_magi_tp.sh`: one-click delete-old + collect
   hybrid + probe + process, with explicit delete commands printed first.
   Test: `bash -n` + `--dry-run`.

10. **Verify.** `uv run pytest -q` green in both repos; ruff clean in
    `perf_pred`; kernel harness runs on the reference machine.
