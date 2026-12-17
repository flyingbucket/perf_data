# perf HPC 数据采集

用 perf 采集 HPC 负载的硬件性能计数器，构造可复现、可追溯、可跨机器比较的性能数据集。
首阶段以 SPEC CPU2017 作为示例负载，在本机采集，再扩展到其他机器。

数据集面向外部行为分析，不依赖程序内部逻辑。后续可用于：

- 预测程序迁移到其他硬件后的性能表现。
- 识别性能瓶颈类型，例如计算受限、缓存受限、带宽受限。
- 预测程序在其他硬件上的运行时间。
- 研究硬件拓扑、频率、背景负载对程序行为的影响。

## SPEC2017 退休指令采集

`perf-data collect` 按 SPEC invocation 采集。每 10,000,000 条用户态退休指令同时读取一个 PMU 组，结束时读取尾段。Magi 的默认组一次读取 `perf_pred` 使用的五个通道。每个 size 有独立的命令清单，每个 repeat、事件组有独立的 SPEC 工作目录。该入口需要 Linux perf 权限和 C 编译器。

已有准备目录时，可以直接采集：

```bash
uv run perf-data collect --machine magi_tp --config gcc16_native_base \
  --profile rate_single_test_generic_p --bench 505.mcf_r --repeat 1
```

命令打印本次的 `coverage.json` 路径。将同一 size 选定的若干报告交付给下游：

```bash
uv run perf-data export-instructions --output data/delivery/test <coverage.json> [...]
```

导出目录中的 `curves/` 和 `machines/` 可直接传给 perf_pred。命令身份、采集条件、原始记录位置、可解码数和实际可配对数见 `manifest.json`。Magi 五个多命令 ref 的清单、批量采集、续采和新机器配置见[指令采集说明](docs/instruction-collection.md)。

## 历史墙钟采集与数据格式

以下章节说明 `collect-stat`、旧的多副本与微基准工作流，以及 `data/raw` 的索引和处理。新 SPEC 数据位于 `data/instruction`。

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
perf-data collect-stat    → 绑核 + perf stat（--with-system 可选系统采样）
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
perf-data detect-machine [--write] [--static] [--dmi] [--memory-channels N]
perf-data build    --machine <name> --config <cfg> --bench <bench> --size <size>
perf-data prepare  --machine <name> --config <cfg> --bench <bench> --size <size>
perf-data collect-stat  --machine <name> --profile <profile> --bench <bench> --repeat N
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

不参与采集决策的详细硬件画像放在 `data/raw/<machine>/static.toml`，
由 `detect-machine --static` 或首次 `collect` 生成。

### 技术选型

- 编排层首版使用 Python：配置解析、进程管理、元数据、parquet 和后续 ML 衔接成本最低。
- 需要单二进制、强类型或长期稳定运行时，再迁移到 Rust。
- 不直接链接 perf 内部库，不重写 `perf.data`。perf 没有稳定、可安装的 `libperf`。
- Bash 只保留极薄的开发辅助，不承载采集业务逻辑。

## 仓库结构

```text
.
├── README.md                   # 项目概览、快速开始、使用说明
├── docs/
│   ├── cli.md                  # CLI 子命令详解
│   ├── data-schema.md          # raw 数据和 parquet schema
│   └── plans/                  # 设计文档、阶段计划、实施计划
├── pyproject.toml              # Python 项目配置
├── src/perf_data/              # 统一采集 CLI
├── scripts/                    # 薄封装脚本
├── machines/                   # 每台机器的配置
├── schemas/                    # meta、stat、system、index、summary schema
├── benchmark/                  # SPEC 安装位置，gitignore
└── data/                       # 生成的数据，gitignore
```

## 当前状态

阶段 0 和阶段 1 已完成。

已实现：

- `detect-machine`：探测 CPU 拓扑、PMU、NUMA、cache 和机器指纹。
- `detect-machine --static`：生成 `data/raw/<machine>/static.toml`，记录完整静态硬件画像。
- `detect-machine --dmi`：可选读取 DIMM 明细，普通用户自动通过 `sudo` 提权。
- `build`、`prepare`、`collect`、`validate`、`index`、`summary`、`list`。
- `collect` 首次运行前自动补齐 `static.toml`，`--dry-run` 不写。
- 四类 workload：`rate_single`、`rate_multi`、`speed_single`、`speed_multi`。
- Intel 混合架构 P/E 核配置：`magi_tp`。
- AMD 单 PMU 配置：`magi_desktop`。
- 事件组：`base`、`tlb_load`/`tlb_walk`、`cache_l1`/`cache_llc`、`system`，以及 E 核事件组和 AMD Zen4 扩展组。

待实现：

- 阶段 2：`topdown` 事件组实采、E 核批量采集。
- `features.parquet`、`labels.parquet` 导出。
- 按 benchmark 自动选择参考输出文件。

## 快速开始

### 1. 准备环境

需要 Linux、`perf`、`uv` 和可用的 SPEC CPU2017 安装。

```bash
uv sync
```

先确认 perf 能开硬件事件：

```bash
perf stat -e cycles,instructions,branches,branch-misses -- sleep 0.2
```

失败时先处理 `perf_event_paranoid` 或内核 perf 支持，不要直接开始采集。

SPEC 路径按以下顺序解析：

```text
--spec-root
$SPEC
benchmark/cpu2017
```

### 2. 探测本机

```bash
# 写入 machines/<machine_id>/machine.toml
uv run perf-data detect-machine --write

# 额外写入 data/raw/<machine_id>/static.toml
uv run perf-data detect-machine --write --static

# 可选：读取内存条明细
uv run perf-data detect-machine --write --static --dmi
```

`machine.toml` 是采集配置，包含：

- `machine_id`、`hostname`、`cpu_model`、`fingerprint`
- `spec_root`
- `core_groups`：CPU 列表、P/E 角色、PMU、SMT、最大频率
- `numa_nodes`、`l3_kib`

`static.toml` 是硬件快照，不参与采集决策，包含：

- `[platform]`：主板、BIOS、架构
- `[cpu]`：vendor、family、model、stepping、microcode、flags、物理核、SMT
- `[[cpu.cores]]`：每个物理核的逻辑 CPU 列表
- `[[caches]]`：L1/L2/L3 的容量、关联度、行大小、共享 CPU
- `[memory]`：总内存、swap、hugepage、NUMA、通道数、理论带宽
- `[dmi]`：DIMM 类型、容量、速率、槽位

`--dmi` 只让 `dmidecode` 走 sudo，不需要也不建议运行
`sudo perf-data`。DMI 在无 tty 环境可能失败，可先执行：

```bash
sudo -v
uv run perf-data detect-machine --write --static --dmi
```

通道数优先从 DMI 的 `Bank Locator` 推断，例如 `P0 CHANNEL B`。
推断不到时才使用 `--memory-channels N` 作为回退。

### 3. 机器目录

每台机器一套独立配置：

```text
machines/<machine>/
├── machine.toml
├── spec/*.cfg
├── events/*.toml
└── profiles/*.toml
```

仓库自带两套：

| 机器 | CPU | PMU 模型 | 事件前缀 | profile 后缀 |
|---|---|---|---|---|
| `magi_tp` | Intel 混合架构 | `cpu_core` / `cpu_atom` | 需要 | `_p` / `_e` |
| `magi_desktop` | AMD Ryzen 7 8700F | `cpu` | 不需要 | 无 |

新机器没有配置时，复制一套同类目录，再改 `machine.toml`、事件组、编译配置和绑核。

### 4. 单次采集

以 `magi_tp` 的 `rate_single_p` 为例：

```bash
uv run perf-data build \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --size test \
  --tune base \
  --copies 1

uv run perf-data prepare \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --size test \
  --tune base \
  --copies 1

uv run perf-data collect-stat \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --repeat 3 \
  --group base,tlb_load,tlb_walk,cache_l1,cache_llc,system
```

后处理：

```bash
uv run perf-data index
uv run perf-data summary
uv run perf-data list --status valid
```

注意：

- `build` 每个 benchmark 只需执行一次。
- `prepare` 必须紧挨着对应的 `collect`。SPEC run 目录名不包含 copies/threads，
  切换并发数会改写同一个 `.0000` 入口。
- `collect` 的 `size`、`tune`、`copies`、`threads` 来自 profile，不从命令行传；
  `affinity` 可用 `--affinity` 核心池覆盖（并行调度），`repeats` 可用 `--repeat` 覆盖。
- 一个 run 只采一个事件组。不同事件组来自不同 benchmark 执行。
- `system.csv` 默认不采集，`collect --with-system` 开启。

### 5. 四类批量采集

四类 workload 固定为：

| class | benchmark | 并发 | magi_tp profile | magi_desktop profile |
|---|---|---|---|---|
| `rate_single` | `505.mcf_r` | 1 进程 | `rate_single_p` | `rate_single` |
| `rate_multi` | `505.mcf_r` | 8 进程 | `rate_multi_p` | `rate_multi` |
| `speed_single` | `605.mcf_s` | 1 线程 | `speed_single_p` | `speed_single` |
| `speed_multi` | `605.mcf_s` | 8 线程 | `speed_multi_p` | `speed_multi` |

`rate` 用 `copies` 增加独立进程；`speed` 用 `threads` 增加 OpenMP 线程。

串行脚本：

```bash
# Intel 混合架构
scripts/collect_all_magi_tp.sh

# AMD 单 PMU
scripts/collect_all_magi_desktop.sh

# 只检查流程，不跑 benchmark
scripts/collect_all_magi_desktop.sh --dry-run

# 已编译，跳过 build
scripts/collect_all_magi_desktop.sh --skip-build

# 只跑其中两类
scripts/collect_all_magi_desktop.sh --only rate_single,speed_multi

# 遇到 invalid run 继续
scripts/collect_all_magi_desktop.sh --keep-going
```

脚本默认根据主机名选择机器目录。`--detect` 只刷新 `machine.toml`，不写
`static.toml`：

```bash
scripts/collect_all_magi_desktop.sh --detect
uv run perf-data detect-machine --write --static
```

`magi_desktop` 默认采集 10 个事件组：

```text
base tlb cache branch stall l2 memory frontend fp system
```

只采核心组时覆盖 `EVENT_GROUPS`：

```bash
EVENT_GROUPS=base,tlb,cache,system \
scripts/collect_all_magi_desktop.sh
```

可用环境变量：

```bash
MACHINE=magi_desktop \
CONFIG=gcc16_native_base \
SIZE=test \
TUNE=base \
EVENT_GROUPS=base,tlb,cache,branch,stall,l2,memory,frontend,fp,system \
RATE_SINGLE_REPEATS=3 \
RATE_MULTI_REPEATS=1 \
SPEED_SINGLE_REPEATS=3 \
SPEED_MULTI_REPEATS=1 \
RATE_MULTI_COPIES=8 \
SPEED_MULTI_THREADS=8 \
scripts/collect_all_magi_desktop.sh
```

日志写入 `data/logs/collect_all_magi_desktop_<UTC>.log`。

## 事件组与可用性

当前事件组：

```text
base      cycles, instructions, branches, branch-misses
tlb_load  dTLB loads/misses、iTLB load misses、dTLB STLB hit
tlb_walk  dTLB/iTLB page walk 完成次数
cache_l1  L1d loads、L1d/L1i misses
cache_llc LLC loads/misses、cache references/misses
system    task-clock、context switches、migrations、page faults
```

`magi_desktop` 额外使用 AMD Zen4 事件：

```text
branch    分支类型、taken/not-taken 和间接分支
stall     retire 停顿原因：empty、load_not_complete、not_complete 等
l2        L2 request、data/instruction hit、prefetch 命中
memory    load/store dispatch、store-to-load forward、misaligned load
frontend  L1i fill、op cache 访问和 miss
fp        scalar/128/256-bit FP ops、SSE/AVX ops
```

机器差异：

- `magi_tp` 是 Intel 混合架构，事件必须带 `cpu_core/` 或 `cpu_atom/` 前缀。
- `magi_desktop` 是 AMD，使用通用事件名和 Zen4 原生事件名，例如
  `cycles`、`l1-dcache-loads`、`l2_cache_req_stat.all`。
- 事件名大小写不敏感比较，但传给 `perf stat -e` 时保留配置原文。
- `perf` 在受限权限下可能给事件加 `:u` 后缀，代码已统一归一化。

新增或修改事件前先检查：

```bash
perf list
perf stat -e cycles,instructions -- sleep 0.2
```

列在 `perf list` 里不等于当前内核和权限一定能开。采集报 `missing_events`
时先改事件组，不要忽略校验结果。

## 常见问题

### `perf stat` 直接失败

先检查：

```bash
cat /proc/sys/kernel/perf_event_paranoid
perf stat -e cycles -- sleep 0.2
```

需要内核计数时，降低 paranoid 或使用有权限的配置。

### 采集报 `missing_events`

某个事件没有被 perf 接受或没有产生样本。查看 run 目录中的
`stat.perf.csv`、`bench.stderr`，再用 `perf list` 确认事件名。
不要只看退出码。

### DMI 读取失败

`static.toml` 中会出现：

```toml
[dmi]
available = false
reason = "dmidecode unavailable or requires root"
```

在交互终端重跑，或先 `sudo -v`。如果出现
`reason = "no memory devices reported"`，说明固件没有提供可解析的 DIMM 记录，
不是权限问题。DMI 只影响内存条明细和带宽估算，不影响 perf 采集。

### 主机名冲突

默认机器名来自 hostname。写入时如果已有目录的 `fingerprint` 不同，
会自动追加指纹前 8 位，例如 `magi_tp-79860928`。
确认是同一台机器后，用 `--name` 指定目录，或删除旧目录。

### run 是 invalid

先看 `meta.json` 的 `quality_flags`：

```bash
uv run perf-data validate --run-id <run_id>
```

再检查退出码、超时、SPEC 输出、`enabled_pct` 和实际绑核。

## 文档索引

- [CLI 子命令](docs/cli.md)
- [数据 schema](docs/data-schema.md)
- [计划与设计文档](docs/plans/README.md)
- [目标与范围](docs/plans/01-goals-and-scope.md)
- [总体架构](docs/plans/02-architecture.md)
- [目录与配置](docs/plans/03-layout-and-config.md)
- [Runner 与运行流程](docs/plans/04-runner-and-workflow.md)
- [数据模型](docs/plans/05-data-model.md)
- [实现方式](docs/plans/06-implementation.md)
- [阶段计划](docs/plans/07-roadmap.md)
- [风险与约束](docs/plans/08-risks.md)

## 范围边界

- 不做热点分析、调用栈分析和指令级归因。
- 不做通用性能分析 UI，不替代 `perf report`。
- 不在采集阶段做跨机器归一化。
- 不追求一次采集全部事件；事件覆盖通过多轮完成。
- 不修改 SPEC 源码或 benchmark 行为。
