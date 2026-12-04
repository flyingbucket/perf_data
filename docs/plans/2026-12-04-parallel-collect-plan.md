# 并行采集与可选系统采样 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** system.csv 默认不采集；`perf-data collect --affinity` 传核心池，Python 层并行调度同一 benchmark 的 event 组 run；通用 bash 脚本显式开启并行。

**Architecture:** collect() 在收到 affinity 覆盖时把核心池切槽位，用线程池 + 空闲槽队列调度 repeat×group run，每 run 独占核心直到结束。bash 只推导合格核心列表并逐 benchmark 启动 collect。

**Tech Stack:** Python 3.13 / pydantic v2 / pytest；bash + 内联 `uv run python` helper。

**Spec:** `docs/plans/2026-12-04-parallel-collect.md`

## Global Constraints

- 不传新参数时行为与现状完全一致（串行、采 system.csv 的旧行为除外：采样默认关闭是本次唯一默认行为变更）。
- 不改 `SystemSampler`、`schemas/system.schema.json`、profile 文件、ref 专用脚本。
- 每 run 的 `meta.run.affinity` 记录实际分到的核心。
- 并行时池内禁止 SMT 兄弟核；sysfs 不可读时跳过该检查。
- 测试基线：`uv run pytest -q` 当前 67 passed。
- 提交信息用 Conventional Commits，正常书面语。

## Review Focus

- `--affinity 0,0` 重复核心 → 拒绝（Task 2 parse 测试）。
- `--affinity abc` / 空串 → 清晰报错 exit 2（Task 2 parse 测试）。
- 池小于 workload units（multi profile）→ 任何 run 开始前报错（Task 2）。
- 并行中首个 invalid 且 keep_going=0 → 在途 run 跑完、不再派发、退出码 1（Task 3）。
- 旧 meta.json 无 `system_sample` 字段 → 仍检查 system.csv（Task 1）。
- `--jobs` 超过合格物理核数 → 脚本报错并给出可用数量，不静默截断（Task 4）。

---

### Task 1: 系统采样 opt-in

**Files:**
- Modify: `src/perf_data/collect.py`（CollectOptions、_collect_one、_build_meta）
- Modify: `src/perf_data/cli.py`（collect 子命令、_collect）
- Modify: `src/perf_data/validate.py:89-91`
- Test: `tests/test_validate.py`、Create `tests/test_collect.py`

**Interfaces:**
- Produces: `CollectOptions.with_system: bool = False`；meta 字段 `run.system_sample: bool`；CLI `collect --with-system`。

- [ ] **Step 1: 写失败测试**

`tests/test_validate.py`：`_meta()` 增加 `"run": {"system_sample": ...}` 可控参数。
- `test_system_check_skipped_when_sampling_disabled`：meta run.system_sample=False，run_dir 无 system.csv → status valid，flags 无 `no_system_samples`。
- `test_system_check_warns_when_sampling_enabled`：system_sample=True，无 system.csv → warn，flags 含 `no_system_samples`。
- `test_legacy_meta_without_field_still_checks_system`：meta 无 run 键，无 system.csv → warn `no_system_samples`。
- 现有 `_write_run` 测试保持通过（_meta 默认带 system_sample=True）。

`tests/test_collect.py`（新文件，复用 test_static.py 的 fake bundle 写法：`_write_fake_bundle`、machine "fake"、profile affinity [0]、speed single）：
- `test_collect_one_skips_sampler_by_default` / `test_collect_one_runs_sampler_with_flag`：
  stub `collect._execute`→CommandOutcome(returncode=0, timed_out=False, stdout/stderr paths, allowed_cpus=[0], copies=[])、`_check_outputs`→(True, None)、`_copy_produced_outputs`→noop、`summarize`→{"enabled_min_pct": 100.0}、`validate_run`→ValidationResult("valid")、meta helpers（software_state/spec_context/run_hashes/machine_context/env_subset/experiment_key/spec_label）→常量；`SystemSampler` 换成记录 start/stop 的 fake。
  断言：默认 fake 未 start，meta.json `run.system_sample` False；with_system=True 时 start+stop 各一次，output 为 run_dir/system.csv，字段 True。

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_validate.py tests/test_collect.py -q`
Expected: 新测试 FAIL（字段/参数不存在）。

- [ ] **Step 3: 实现**

- `CollectOptions` 加 `with_system: bool = False`。
- `_collect_one`：sampler 创建/start/stop 包进 `if options.with_system:`（保持 try/finally）。
- `_build_meta` 的 `"run"` dict 加 `"system_sample": options.with_system`。
- `validate.py`：system.csv 检查包进 `if meta.get("run", {}).get("system_sample", True):`。
- `cli.py`：collect_parser 加 `--with-system`（store_true，help "sample system background state into system.csv"）；`_collect` 传 `with_system=args.with_system`。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest -q` → 全绿。

- [ ] **Step 5: Commit**

```bash
git add src/perf_data/collect.py src/perf_data/cli.py src/perf_data/validate.py tests/test_validate.py tests/test_collect.py
git commit -m "feat(collect): make system background sampling opt-in"
```

---

### Task 2: affinity 核心池覆盖与校验

**Files:**
- Modify: `src/perf_data/collect.py`（CollectOptions、collect、新 parse_affinity/_check_smt）
- Modify: `src/perf_data/cli.py`
- Test: `tests/test_collect.py`

**Interfaces:**
- Consumes: Task 1 的 CollectOptions。
- Produces: `CollectOptions.affinity: list[int] | None = None`；`parse_affinity(text: str) -> list[int]`（ValueError on 空/重复/非法）；`_check_smt(pool: list[int], sys_root: Path = Path("/sys")) -> None`（CollectError on 兄弟核对）；CLI `collect --affinity LIST`。collect() 内覆盖后 bundle.profile.run.affinity = 池。

- [ ] **Step 1: 写失败测试**

- `test_parse_affinity_list_and_ranges`：`parse_affinity("0,2,4-6") == [0,2,4,5,6]`。
- `test_parse_affinity_rejects_empty_duplicates_garbage`：`""`、`"0,0"`、`"abc"`、`"1-"` 抛 ValueError。
- `test_affinity_override_reaches_plan`：dry_run=True，monkeypatch `_plan` 捕获 bundle；options.affinity=[2,3] → 捕获 affinity==[2,3]。
- `test_affinity_unknown_cpu_rejected`：affinity=[99] → CollectError 含 "not listed in machine.toml"。
- `test_affinity_pool_smaller_than_units_rejected`：fake profile 改 speed threads=4 parallel=multi（affinity [0,1,2,3]），options.affinity=[0,1] → CollectError 含 "needs 4 CPUs"。
- `test_check_smt_rejects_siblings`：tmp sys_root 写 cpu0/cpu8 的 topology/thread_siblings_list="0,8"；`_check_smt([0,8], sys_root=tmp)` 抛 CollectError；`_check_smt([0,2], ...)` 通过（cpu2 文件缺失→跳过）。
- `test_collect_checks_smt_only_when_parallel`：monkeypatch `collect._check_smt` 记录调用；affinity=[2]（units=1，单槽）→ 未调用；affinity=[2,3] → 调用一次。

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_collect.py -q` → 新测试 FAIL。

- [ ] **Step 3: 实现**

- `parse_affinity`：`_parse_cpu_list(text)`；空列表或重复 → ValueError。
- `CollectOptions.affinity: list[int] | None = None`。
- `_check_smt(pool, sys_root=Path("/sys"))`：对每个 cpu 读 `devices/system/cpu/cpu{N}/topology/thread_siblings_list`（用 `_parse_cpu_list`）；同一兄弟集合内出现 ≥2 个池成员 → CollectError 列出该对；读不到文件跳过。
- `collect()`：load_bundle 后，若 options.affinity：
  1. `_check_affinity(bundle, groups)` 前先构造覆盖 bundle：units>len(pool) → CollectError（文案同 profile 校验）；len(pool)>units → `_check_smt(pool)`；
  2. `bundle = bundle.model_copy(update={"profile": profile.model_copy(update={"run": profile.run.model_copy(update={"affinity": pool})})})`；
  3. 后续 `_check_affinity` 用覆盖后的 bundle（顺序：先覆盖再 _check_affinity，units/smt 检查在覆盖前）。
- `cli.py`：`--affinity` 参数（default None，help "usable CPU pool for this benchmark's runs, e.g. 0,2,4-6"）；`_collect` 里 `affinity=parse_affinity(args.affinity) if args.affinity else None`；ValueError 已被 main 捕获 → exit 2。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest -q` → 全绿。

- [ ] **Step 5: Commit**

```bash
git add src/perf_data/collect.py src/perf_data/cli.py tests/test_collect.py
git commit -m "feat(collect): add --affinity CPU pool override with SMT and PMU checks"
```

---

### Task 3: Python 并行调度器

**Files:**
- Modify: `src/perf_data/collect.py`（collect、新 _collect_parallel、_plan）
- Test: `tests/test_collect.py`

**Interfaces:**
- Consumes: Task 2 的覆盖 bundle（profile.run.affinity=池）。
- Produces: `_collect_parallel(options, bundle, groups, commands, batch_id, correctness, repeats: int) -> list[CollectionSummary]`；collect() 在 options.affinity 非 None 时走它，否则原串行循环。

- [ ] **Step 1: 写失败测试**（全部 monkeypatch `collect._collect_one`，直接调 `_collect_parallel` 或 collect()）

- `test_parallel_runs_use_disjoint_cpus`：池 [0,2,4,6]，4 个 group；fake _collect_one 用 threading.Barrier(4) 强制重叠，记录 bundle.profile.run.affinity；断言 4 个 run 核心互不相同且各为单核。
- `test_parallelism_capped_by_pool`：池 [0,2]，6 个 run；fake 记录同时在途数（锁+计数），断言峰值 ≤2 且 6 个都完成。
- `test_core_held_until_run_finishes`：池 [0,2]，4 run，fake sleep 0.05s 并记录 (cpu, start, end)；断言同核区间不重叠。
- `test_summary_order_repeat_major`：repeats=2、2 group，断言返回顺序 = r1g1,r1g2,r2g1,r2g2（用 run_id）。
- `test_invalid_stops_dispatch_without_keep_going`：池 [0]（单槽串行化），3 run，首个返回 invalid；断言只执行 1 个，返回 1 条 summary。
- `test_keep_going_runs_all`：同上 keep_going=True → 3 个都执行。
- `test_collect_error_raises_after_inflight`：池 [0,2]，run A 阻塞事件、run B 抛 CollectError；断言 A 完成后才抛出（A 的完成标记被设置）。
- `test_serial_path_unchanged_without_affinity`：options.affinity=None，monkeypatch `_collect_parallel` 记录调用 → 未被调用，串行 summaries 正常。
- `test_with_system_parallel_warns`：with_system=True + 池 2 核 → capsys 捕获警告含 "system"。

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_collect.py -q` → FAIL（_collect_parallel 不存在）。

- [ ] **Step 3: 实现**

- `_collect_parallel`：
  - units = copies if rate else threads；slots = 池按 units 连续切片（余数忽略）；
  - runs = [(repeat, group) for repeat in 1..repeats for group in groups]；
  - `queue.Queue` 装 slots；`threading.Event` stop；`ThreadPoolExecutor(max_workers=len(slots))`；
  - worker：stop 已设 → 返回 None；`cpus = free.get()`；try：打印 `run {run_id} cpus={cpus}`；per-run bundle 副本（affinity=cpus）；`_collect_one`；invalid 且非 keep_going → stop.set()；except CollectError：记录、stop.set()；finally `free.put(cpus)`；
  - 按提交顺序收集结果，过滤 None；有错误 → raise 第一个。
  - with_system 且 len(slots)>1 → stderr 警告一行。
- `collect()`：static/correctness 之后，`if options.affinity is not None: return _collect_parallel(...)`；否则原循环。
- `_plan`：options.affinity 时追加行 `pool      {affinity} slots={len(pool)//units}`。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest -q` → 全绿。

- [ ] **Step 5: Commit**

```bash
git add src/perf_data/collect.py tests/test_collect.py
git commit -m "feat(collect): schedule event-group runs across the affinity pool"
```

---

### Task 4: bash 通用脚本并行入口

**Files:**
- Modify: `scripts/collect_unique_spec.sh`

**Interfaces:**
- Consumes: Task 2/3 的 `perf-data collect --affinity LIST`。
- Produces: `--jobs N`（env JOBS）、`--cpus LIST`（env CPUS）；两者皆无 → 串行原行为。

- [ ] **Step 1: 实现**

- 变量：`JOBS="${JOBS:-}"`、`CPUS="${CPUS:-}"`；参数解析加 `--jobs/--jobs=*`、`--cpus/--cpus=*`。
- JOBS 非空时必须是 ≥1 整数，否则 exit 2。
- 并行判定：CPUS 非空或 JOBS 非空。并行时：
  - 内联 `uv run python` helper（风格同 validate_profile_groups）：输入 MACHINE/RATE_PROFILE/SPEED_PROFILE/JOBS/CPUS；
    - CPUS 非空 → 两行都输出 CPUS（JOBS 非空则取前 JOBS 个）；
    - 否则对每个 profile：affinity 所在 core group 的 cpus 为候选，读 `/sys/devices/system/cpu/cpuN/topology/thread_siblings_list` 每物理核留最小逻辑核；候选不足 JOBS → stderr 报错并 exit 1；输出两行：rate 池、speed 池（逗号连接）；
  - `pools="$(...)"` 命令替换承接失败；`RATE_POOL`/`SPEED_POOL` 取第 1/2 行。
- collect 循环：按 kind 取池，非空则 `args+=(--affinity "$pool")`。
- 头部摘要加 `jobs/pool` 行；usage 头注释加新参数与环境变量说明。
- build/prepare/index/summary 逻辑不动。

- [ ] **Step 2: 语法与冒烟**

Run: `bash -n scripts/collect_unique_spec.sh`
Run: `scripts/collect_unique_spec.sh --list`（本机 magi_desktop）
Run: `scripts/collect_unique_spec.sh --dry-run --skip-build --only 505.mcf_r --jobs 2`
Expected: plan 输出 `affinity=[0, 1]`（desktop 物理核 0/8、1/9…去重后前 2）与 `slots=2`。
Run: `scripts/collect_unique_spec.sh --dry-run --skip-build --only 505.mcf_r --jobs 99`
Expected: 报错退出，提示可用核数。
Run: `scripts/collect_unique_spec.sh --dry-run --skip-build --only 505.mcf_r --cpus 2,4`
Expected: plan affinity=[2, 4]。

- [ ] **Step 3: Commit**

```bash
git add scripts/collect_unique_spec.sh
git commit -m "feat(scripts): add --jobs/--cpus parallel collection to collect_unique_spec"
```

---

### Task 5: 文档同步

**Files:**
- Modify: `docs/cli.md`（collect 节：--affinity、--with-system、调度与校验说明）
- Modify: `docs/data-schema.md`（system.csv 可选、no_system_samples 条件、run.system_sample、affinity 覆盖）
- Modify: `schemas/README.md`（system.csv 标注可选）
- Modify: `README.md`（如有 system 采样/collect 参数描述）

- [ ] **Step 1: 按上述改动更新文档，保持中文书面语与现有格式**
- [ ] **Step 2: 全量验证**

Run: `uv run pytest -q` → 全绿
Run: `scripts/collect_unique_spec.sh --dry-run --skip-build --only 505.mcf_r --jobs 2` → 正常

- [ ] **Step 3: Commit**

```bash
git add docs/cli.md docs/data-schema.md schemas/README.md README.md docs/plans/2026-12-04-parallel-collect.md docs/plans/2026-12-04-parallel-collect-plan.md
git commit -m "docs: document optional system sampling and parallel affinity pool"
```
