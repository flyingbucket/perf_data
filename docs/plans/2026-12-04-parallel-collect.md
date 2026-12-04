# 并行采集与可选系统背景采样

日期：2026-12-04
状态：待确认

## 意图

模型不再需要 `system.csv` 系统背景数据。去掉默认采样后，采集任务不必串行：
同一 benchmark 的多个 event 组 run 可以并行，各自独占一个合格核心直到跑完。
调度在 Python 层（`perf-data collect` 内部）完成；bash 脚本只负责推导合格核心
标号列表并逐 benchmark 启动 Python 命令。

## 目标

- `system.csv` 默认不采集，保留显式开关。
- `perf-data collect` 支持命令行传入可用核心标号列表，覆盖 profile 的 affinity。
- 一次 collect 内，repeat × event 组的 run 按核心池并行调度；每个 run 固定绑定
  分到的核心直到结束，后续 run 等待空位，不轮转。
- 保证并行 run 不落在同一物理核心的两个超线程上。
- `scripts/collect_unique_spec.sh` 显式开启并行（`--jobs` / `--cpus`），默认行为不变。

## 非目标

- 不改 `SystemSampler` 实现、`schemas/system.schema.json`、profile 文件。
- 不改 `collect_ref_unique_magi_tp.sh` / `collect_ref_unique_magi_desktop.sh`
  （可用通用脚本 `--machine ... --size ref` 替代）。
- benchmark 之间仍串行：bash 一次只启动一个 `perf-data collect`。
- build / prepare 阶段仍串行。

## 备选方案

- **A（选定）**：核心池 CLI + Python 内部调度器。用户指定：传核心标号而非数量，
  调度在 Python 层，bash 只启动。
- B：bash 层并行（后台任务 / xargs -P，每个 collect 绑一个核）。否决：用户明确
  要求调度在 Python 层；bash 并行是 benchmark 级并发，无法做 event 组级调度，
  且 static 快照、日志等会竞争。
- C：只传 `--jobs N`，Python 自动选核。否决：用户要求显式传核心标号，
  SMT 隔离由调用方掌握。

## 设计

### 1. 系统采样默认关闭

- `CollectOptions.with_system: bool = False`；CLI `collect --with-system` 开启。
- `_collect_one` 仅在开启时创建并启动 `SystemSampler`。
- `meta["run"]["system_sample"]` 记录布尔值。
- `validate_run` 仅在 `meta["run"].get("system_sample", True)` 时检查 `system.csv`
  （旧 run 无此字段，视为已采样，保持原有校验行为）。
- `--with-system` 且并行度 > 1 时打印一条警告：系统级指标会受并发 run 污染。

### 2. affinity 覆盖 = 可用核心池

- `collect --affinity 0,2,4,6`，支持区间写法 `0-3`（复用 `_parse_cpu_list`）。
- 语义：列表是本次 collect 全部 run 可用的核心池。每个 run 占用 `units` 个核
  （rate 取 copies，speed 取 threads）；single 负载每 run 占 1 核。
  池大小等于 units 时等价于严格覆盖，行为与今天一致。
- 不传该参数：使用 profile affinity，串行，行为完全不变。
- 校验作用于池：
  - CPU 必须在 machine.toml 中（现有 `_check_affinity`）；
  - 每个 event 组 PMU 与池内 CPU 匹配（现有 `_check_affinity`）；
  - `units <= len(pool)`（对应 profile 的 `_affinity_fits_workload`）；
  - 当 `len(pool) > units`（将并行）时，池内不得出现 SMT 兄弟核
    （读 `/sys/devices/system/cpu/cpuN/topology/thread_siblings_list`；
    sysfs 不可读时跳过该项）。单槽位时不做兄弟核限制，保留多核 profile 旧行为。
- 每个 run 的 `meta.run.affinity` 记录实际分到的核心；`profile_sha256` 仍哈希
  profile 文件本身。index 的 affinity 列自然区分不同核心的 run。

### 3. Python 调度器

- run 列表 = repeat × group，repeat 优先，顺序与今天一致。
- 池按 units 连续切分为槽位；并行度 = `len(pool) // units`，余数核忽略。
- `ThreadPoolExecutor` + `queue.Queue` 管理空闲槽位：run 取一个空闲槽位，
  独占直到 `_collect_one` 返回，然后归还；无空闲槽位的 run 阻塞等待。
- 停止语义（`keep_going=0`）：出现首个 invalid 或 `CollectError` 后停止派发
  新 run，等在途 run 结束；invalid 返回已有 summaries，错误则抛出第一个。
- 派发时打印 `run <run_id> cpus=[...]` 进度行；结束状态行仍由 CLI 统一打印。
- dry-run 计划展示核心池、槽位数与 run 列表。
- correctness check（若启用）的 expected_cpus 用 `pool[:units]`。
- 默认串行路径（未传 `--affinity`）不进调度器，代码路径与今天一致。

### 4. bash 通用脚本

- 新参数：`--jobs N`（env `JOBS`，默认 1）、`--cpus LIST`（env `CPUS`）。
- 两者都未传：串行，不传 `--affinity`，与现有行为完全一致。
- `--jobs N`：python helper 从 machine.toml 与 profile affinity 所在 core group
  推导候选核，按 topology 去重 SMT 兄弟（每物理核保留一个逻辑核），取前 N 个；
  合格核不足 N 时报错并列出可用数量。rate / speed profile 分别推导各自的池。
- `--cpus LIST`：显式池，直接透传，合法性由 perf-data 校验；与 `--jobs` 同时
  使用时取列表前 N 个。
- 并行时 collect 参数追加 `--affinity <pool>`。
- build / prepare 串行不变；index / summary 仍在全部结束后重建一次。
- 更新脚本头部 usage 注释。

### 5. 文档

- `docs/cli.md`：collect 增加 `--affinity`、`--with-system` 与调度说明。
- `docs/data-schema.md`：`system.csv` 改为可选、`no_system_samples` 触发条件、
  `run.system_sample` 字段、affinity 覆盖说明。
- `schemas/README.md`：`system.csv` 标注为可选产物。

## 测试

- 新增 `tests/test_collect.py`：
  - affinity 解析与校验（未知 CPU、PMU 不匹配、SMT 兄弟、units > 池）；
  - 调度器（stub `_collect_one`）：各 run 核心互不相同、并行度上限、
    run 独占核心直到结束、后续 run 等待；
  - 未传 affinity 时串行路径不变；停止语义。
- 更新 `tests/test_validate.py`：`system_sample` 字段语义（关闭且缺文件不 warn；
  开启且缺文件 warn；旧 meta 无字段仍检查）。
- bash：shellcheck；本机（magi_desktop）`--list` / `--dry-run` 冒烟。

## 留给实现者的细节

- 进度行措辞、helper 在脚本中的内联位置，与现有风格保持一致即可。
