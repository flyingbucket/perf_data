# perf HPC 数据采集

用 perf 采集 HPC 负载的硬件性能计数器，构造可复现、可追溯、可跨机器比较的性能数据集。
首阶段以 SPEC CPU2017 作为示例负载，在本机采集，再扩展到其他机器。

数据集面向外部行为分析，不依赖程序内部逻辑。后续可用于：

- 预测程序迁移到其他硬件后的性能表现。
- 识别性能瓶颈类型，例如计算受限、缓存受限、带宽受限。
- 预测程序在其他硬件上的运行时间。
- 研究硬件拓扑、频率、背景负载对程序行为的影响。

## 设计目标

- **可复现**：同一配置、同一机器、同一采集参数能重建同一实验。
- **可追溯**：每条记录都能追溯到机器、SPEC 配置、编译选项、运行参数和采集参数。
- **原始数据不可变**：`data/raw` 只写一次，派生数据可重建。
- **外部可观测**：只采集程序外部可见的计数和系统状态，不做代码级热点分析。
- **可比较**：不同机器、不同并行度、不同绑核策略的数据严格分组，不直接混合。
- **可扩展**：新增机器、benchmark、事件组通过配置完成，不复制脚本。

## 总体架构

系统分为四层，职责固定。

```text
┌─────────────────────────────────────────────────────────────┐
│ SPEC 层                                                     │
│ runcpu build / runsetup → specinvoke -n → benchmark argv    │
└───────────────────────────┬─────────────────────────────────┘
                            │
┌───────────────────────────▼─────────────────────────────────┐
│ 编排层                                                      │
│ perf-data: build / prepare / collect / validate / index / export│
│ 配置解析、绑核、超时、环境控制、元数据、校验                │
└───────────────────────────┬─────────────────────────────────┘
                            │
┌───────────────────────────▼─────────────────────────────────┐
│ 采集层                                                      │
│ perf stat -I 时间序列 + /proc、sysfs、hwmon 系统采样        │
└───────────────────────────┬─────────────────────────────────┘
                            │
┌───────────────────────────▼─────────────────────────────────┐
│ 数据层                                                      │
│ data/raw 不可变 → data/index.parquet → processed/*.parquet  │
└─────────────────────────────────────────────────────────────┘
```

数据流：

```text
machine.toml + spec/*.cfg + events/*.toml + profiles/*.toml
        │
        ▼
perf-data build      → runcpu --action=build → exe
        │
        ▼
perf-data prepare    → runcpu --action=runsetup → specinvoke -n
        │
        ▼
perf-data collect    → 绑核 + perf stat + 系统采样
        │
        ▼
perf-data validate   → 退出码、SPEC 输出、采样质量、亲和性
        │
        ▼
data/raw/<machine>/<spec_config>/<bench>/<size>/<run_id>/
        │
        ├── perf-data index  → data/index.parquet
        └── perf-data export → data/processed/<dataset_version>/*.parquet
```

## 技术设计

### SPEC 负载层

- SPEC 只作为负载来源，不负责数据采集。
- `runcpu --action=build` 负责编译，`runcpu --action=runsetup` 负责准备 run 目录。
- benchmark 本体按 `specinvoke -n` 输出的真实 argv 直接执行，避免把 harness 的开销混入被测程序。
- 一个 SPEC 编译配置对应一组“机器 + 编译器 + 编译选项”，可以编译、运行多个 benchmark。
- 更换编译器、优化级别、`-march` 或字长时，新建配置和 label。

### 编排层

统一的 `perf-data` CLI 替代“每个 benchmark 一个 shell 脚本”：

```text
perf-data detect-machine [--write]
perf-data build    --machine <name> --config <cfg> --bench <bench> --size <size>
perf-data prepare  --machine <name> --config <cfg> --bench <bench> --size <size>
perf-data collect  --machine <name> --profile <profile> --bench <bench> --repeat N
perf-data validate --run-id <run_id>
perf-data index
perf-data export   --dataset-version <version>
```

职责：

- 解析 machine、SPEC、event、profile 配置。
- 控制 CPU 亲和性、governor、turbo、超时和重复次数。
- 启动 `perf stat` 和系统采样器，收集退出码和日志。
- 校验 SPEC 输出和采集质量。
- 生成 `meta.json`，维护 `data/index.parquet`。
- 从 raw 生成 parquet 特征和标签。

### 采集层

- 只使用 `perf stat`，不使用 `perf record` 作为数据集采集路径。
- 采用 `perf stat -I` 生成计数时间序列。
- 按事件组分轮采集，每组不超过 PMU 可用计数器数量。
- 一个 run 对应一次 benchmark 执行和一个事件组；不同事件组来自不同执行，
  不保证逐时刻对齐。
- 记录每个事件的 `enabled/running` 比例；多路复用严重的数据标记为低质量。
- 同步采集 CPU、内存、内存带宽、频率、温度和能耗。
- 所有时间序列使用同一时钟源，同时记录 UTC 时间和 `CLOCK_MONOTONIC_RAW`。
- `perf record` 仅作为异常 run 的人工诊断工具，输出不进入 `data/raw`。

### 数据层

- `data/raw` 不可变，一个 run 一个目录。
- `data/index.parquet` 是查询入口，记录 run 状态和质量标记。
- `data/processed` 存放可重建的特征和标签。
- 所有 schema 带 `schema_version`。
- 校验失败、超时、输出不匹配的 run 标记为 invalid，不进入训练集。

### 配置模型

每台机器一个目录，包含硬件描述、SPEC 配置、事件组和运行 profile：

```text
machines/<machine>/
├── machine.toml      # CPU 分组、NUMA、cache、PMU、机器指纹
├── spec/*.cfg        # 编译器 + 选项
├── events/*.toml     # perf 事件组
└── profiles/*.toml   # 规模、副本数、绑核、重复次数、采样间隔
```

### 技术选型

- 编排层首版使用 Python：配置解析、进程管理、元数据、parquet 和后续 ML 衔接成本最低。
- 需要单二进制、强类型或长期稳定运行时，再迁移到 Rust。
- 不直接链接 perf 内部库，不重写 `perf.data`。perf 没有稳定、可安装的 `libperf`。
- Bash 只保留极薄的开发辅助，不承载采集业务逻辑。

## 仓库结构

```text
.
├── README.md                   # 项目概览、目标、架构、技术设计
├── plan.md                     # 计划索引
├── plan/                       # 详细设计文档
├── pyproject.toml              # Python 项目配置
├── src/perf_data/              # 统一采集 CLI
├── benchmark/                  # SPEC 套件安装位置，gitignore
├── machines/                   # 每台机器的配置
├── schemas/                    # meta.json、CSV、parquet schema
└── data/                       # 生成的数据，gitignore
```

## 当前状态

阶段 0 和阶段 1 已完成（2026-11-29）。

已实现：

- `perf-data build`：调用 `runcpu --action=build`。
- `perf-data prepare`：调用 `runcpu --action=runsetup`，用 `specinvoke -n -n` 解析真实 argv 和工作目录。
- `perf-data collect`：绑核、`perf stat -I` 采集、系统采样、输出校验、`meta.json`。
- `perf-data validate`：重新校验已有 run。
- `perf-data index`：生成 `data/index.parquet`，含 IPC、分支误预测率、cache miss rate 等 run 级特征。
- `perf-data summary`：按批次汇总重复 run 的均值和标准差。
- `perf-data list`：按 benchmark、profile、事件组、批次过滤索引。
- `machines/magi_tp/` 的 machine、SPEC、events、profiles 配置。
- `schemas/` 的 meta、stat、system、index、summary schema。

已验证：

- SPEC CPU2017 1.0.5 安装完整，harness 可用。
- `505.mcf_r` 和 `605.mcf_s` 的 `test` 数据集在本机编译通过。
- `505.mcf_r` 的 benchmark 输出与 SPEC 参考输出一致。
- 单 P 核 `base`、`cache` 各 3 次重复全部 valid。
- `enabled_pct=100`，`actual_cpus=[0]`，输出校验通过。
- `data/index.parquet` 可查询每个 run 的 IPC、分支误预测率、cache miss rate 和运行时间。
- `data/summary.parquet` 记录每批重复的均值和标准差。
- 四类 workload 的 `collect --dry-run` 均通过，命令数和并发参数符合预期。

说明：`605.mcf_s` 的 `test` 数据集当前没有 SPEC 参考输出文件，因此
`speed_*` profile 不配置 `[[validation.outputs]]`，只用退出码判断正确性。

当前支持：

- 四类 workload：`rate_single`、`rate_multi`、`speed_single`、`speed_multi`。
- SPECrate 多副本：一个 `perf stat` 聚合所有 copy。
- SPECspeed 多线程：`OMP_NUM_THREADS` 控制线程数。
- 事件组：`base`、`tlb`、`cache`、`system`，E 核对应 `base_e`、`tlb_e`、`cache_e`。

待实现：

- 阶段 2：`topdown` 事件组实采，E 核批量采集。
- 数据集导出 `features.parquet`、`labels.parquet`。
- 按 benchmark 自动选择参考输出文件，减少 profile 中的输出映射。

## 四类采集任务

本轮固定四个采集目标，覆盖 rate/speed 与 single/multi 的四种组合。

### 选定 benchmark

同一程序同时提供 SPECrate 和 SPECspeed 版本，便于横向比较：

| 类别 | workload class | benchmark | 并发方式 | profile |
|---|---|---|---|---|
| 单线程吞吐 | `rate_single` | `505.mcf_r` | 1 个进程，`copies=1` | `rate_single_p` |
| 多线程吞吐 | `rate_multi` | `505.mcf_r` | 8 个进程，`copies=8` | `rate_multi_p` |
| 单线程速度 | `speed_single` | `605.mcf_s` | 1 个线程，`threads=1` | `speed_single_p` |
| 多线程速度 | `speed_multi` | `605.mcf_s` | 8 个 OpenMP 线程，`threads=8` | `speed_multi_p` |

这里“多线程吞吐”实际是 SPECrate 多进程吞吐，用 `copies` 增加独立进程；
“多线程速度”实际是 SPECspeed OpenMP 多线程，用 `threads` 增加线程。

### 编译与运行配置

机器：`magi_tp`，配置：`gcc16_native_base`，规模：`test`，tune：`base`。

```text
machines/magi_tp/machine.toml
machines/magi_tp/spec/gcc16_native_base.cfg
machines/magi_tp/events/base.toml
machines/magi_tp/events/tlb.toml
machines/magi_tp/events/cache.toml
machines/magi_tp/profiles/rate_single_p.toml
machines/magi_tp/profiles/rate_multi_p.toml
machines/magi_tp/profiles/speed_single_p.toml
machines/magi_tp/profiles/speed_multi_p.toml
```

每个 profile 都采集四个事件组：

```text
base   cpu_core/cycles, instructions, branches, branch-misses
tlb    cpu_core/dTLB-load-misses, iTLB-load-misses
cache  cpu_core/L1-dcache-loads/misses, LLC-loads/misses
system task-clock, context-switches, cpu-migrations, page-faults
```

单线程 profile 默认 `repeats=3`，多线程 profile 默认 `repeats=1`。

### 一键串行脚本

`scripts/collect_all_magi_tp.sh` 按 `rate_single → rate_multi → speed_single → speed_multi`
串行执行。每类先 `prepare`，再 `collect`，最后重建索引和汇总。

```bash
# 完整采集：编译 + prepare + collect + index + summary
scripts/collect_all_magi_tp.sh

# 只检查流程，不跑 benchmark
scripts/collect_all_magi_tp.sh --dry-run

# 已编译，跳过 build 直接采集
scripts/collect_all_magi_tp.sh --skip-build

# 只跑其中两类
scripts/collect_all_magi_tp.sh --only rate_single,speed_multi

# 遇到 invalid run 继续，而不是停止
scripts/collect_all_magi_tp.sh --keep-going
```

脚本会把输出同时写入 `data/logs/collect_all_<UTC>.log`。可用环境变量覆盖默认值：

```bash
MACHINE=magi_tp \
CONFIG=gcc16_native_base \
SIZE=test \
TUNE=base \
EVENT_GROUPS=base,tlb,cache,system \
RATE_SINGLE_REPEATS=3 \
RATE_MULTI_REPEATS=1 \
SPEED_SINGLE_REPEATS=3 \
SPEED_MULTI_REPEATS=1 \
RATE_MULTI_COPIES=8 \
SPEED_MULTI_THREADS=8 \
scripts/collect_all_magi_tp.sh
```

`--detect` 会先刷新 `machine.toml`：

```bash
scripts/collect_all_magi_tp.sh --detect
```

### 换机器

脚本默认按主机名自动选择 `machines/<machine_id>/`。新机器第一次运行：

```bash
./scripts/collect_all_magi_tp.sh --detect --dry-run
```

`--detect` 读取 sysfs 和 `/proc/cpuinfo`，重写对应 `machine.toml`。
`--dry-run` 只准备 run 目录并打印计划。

注意：

- 机器目录还需要 `events/`、`profiles/` 和 `spec/`。仓库已带
  `magi_desktop`（AMD Ryzen 7 8700F）的一套配置。
- 新机器未配置时，先复制一套同类配置，再改 `machine.toml`、事件组和绑核。
- AMD 没有 Intel 的 `cpu_core`、`cpu_atom` PMU。`magi_desktop` 用不带前缀的
  通用事件：`cycles`、`instructions`、`branches`、`branch-misses`、
  `dTLB-load-misses`、`L1-dcache-loads`、`LLC-loads` 等。
- 采集前先确认硬件事件可用：

```bash
perf stat -e cycles,instructions,branches,branch-misses -- sleep 0.2
```

如果这条命令失败，`perf stat -I` 采集也会失败，需要先修内核 perf 或权限。

### 完整运行命令

脚本内部执行的就是下面这些命令。手动执行时，先编译两个 benchmark。
`build` 每个 benchmark 只需执行一次。

```bash
uv run perf-data detect-machine --write

uv run perf-data build \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --size test \
  --tune base \
  --copies 1

uv run perf-data build \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 605.mcf_s \
  --size test \
  --tune base \
  --threads 8
```

按四类依次准备和采集。`prepare` 必须紧挨着对应的 `collect`：SPEC 的 run
目录名不包含 copies，切换并发数会改写同一个 `.0000` 入口。

```bash
# 1. 单线程吞吐：505.mcf_r，1 copy
uv run perf-data prepare \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --size test \
  --tune base \
  --copies 1

uv run perf-data collect \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --repeat 3 \
  --group base,tlb,cache,system

# 2. 多线程吞吐：505.mcf_r，8 copies
uv run perf-data prepare \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --size test \
  --tune base \
  --copies 8

uv run perf-data collect \
  --machine magi_tp \
  --profile rate_multi_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --repeat 1 \
  --group base,tlb,cache,system

# 3. 单线程速度：605.mcf_s，1 thread
uv run perf-data prepare \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 605.mcf_s \
  --size test \
  --tune base \
  --threads 1

uv run perf-data collect \
  --machine magi_tp \
  --profile speed_single_p \
  --config gcc16_native_base \
  --bench 605.mcf_s \
  --repeat 3 \
  --group base,tlb,cache,system

# 4. 多线程速度：605.mcf_s，8 threads
uv run perf-data prepare \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 605.mcf_s \
  --size test \
  --tune base \
  --threads 8

uv run perf-data collect \
  --machine magi_tp \
  --profile speed_multi_p \
  --config gcc16_native_base \
  --bench 605.mcf_s \
  --repeat 1 \
  --group base,tlb,cache,system
```

采集完成后重建索引和汇总：

```bash
uv run perf-data index
uv run perf-data summary
uv run perf-data list --benchmark 505.mcf_r --status valid
uv run perf-data list --benchmark 605.mcf_s --status valid
```

需要重新校验某个 run：

```bash
uv run perf-data validate --run-id <run_id>
```

### 采集前检查

可先对四类任务分别做 dry run，不执行 benchmark：

```bash
uv run perf-data prepare --machine magi_tp --config gcc16_native_base --bench 505.mcf_r --size test --tune base --copies 1
uv run perf-data collect --machine magi_tp --profile rate_single_p --config gcc16_native_base --bench 505.mcf_r --repeat 3 --group base,tlb,cache,system --dry-run

uv run perf-data prepare --machine magi_tp --config gcc16_native_base --bench 505.mcf_r --size test --tune base --copies 8
uv run perf-data collect --machine magi_tp --profile rate_multi_p --config gcc16_native_base --bench 505.mcf_r --repeat 1 --group base,tlb,cache,system --dry-run

uv run perf-data prepare --machine magi_tp --config gcc16_native_base --bench 605.mcf_s --size test --tune base --threads 1
uv run perf-data collect --machine magi_tp --profile speed_single_p --config gcc16_native_base --bench 605.mcf_s --repeat 3 --group base,tlb,cache,system --dry-run

uv run perf-data prepare --machine magi_tp --config gcc16_native_base --bench 605.mcf_s --size test --tune base --threads 8
uv run perf-data collect --machine magi_tp --profile speed_multi_p --config gcc16_native_base --bench 605.mcf_s --repeat 1 --group base,tlb,cache,system --dry-run
```

## 文档索引

- [数据 schema](docs/data-schema.md)
- [CLI 子命令](docs/cli.md)
- [计划总览](plan.md)
- [目标与范围](plan/01-goals-and-scope.md)
- [总体架构](plan/02-architecture.md)
- [目录与配置](plan/03-layout-and-config.md)
- [Runner 与运行流程](plan/04-runner-and-workflow.md)
- [数据模型](plan/05-data-model.md)
- [实现方式](plan/06-implementation.md)
- [阶段计划](plan/07-roadmap.md)
- [风险与约束](plan/08-risks.md)

## 范围边界

- 不做热点分析、调用栈分析和指令级归因。
- 不做通用性能分析 UI，不替代 `perf report`。
- 不在采集阶段做跨机器归一化。
- 不追求一次采集全部事件；事件覆盖通过多轮完成。
- 不修改 SPEC 源码或 benchmark 行为。
