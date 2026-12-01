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
- `505.mcf_r` 的 `test` 数据集在本机编译通过。
- benchmark 输出与 SPEC 参考输出一致。
- 单 P 核 `base`、`cache` 各 3 次重复全部 valid。
- `enabled_pct=100`，`actual_cpus=[0]`，输出校验通过。
- `data/index.parquet` 可查询每个 run 的 IPC、分支误预测率、cache miss rate 和运行时间。
- `data/summary.parquet` 记录每批重复的均值和标准差。

待实现：

- 阶段 2：`tlb`、`topdown`、`system` 事件组，E 核 profile 实采。
- 整机多副本 profile；当前 `collect` 明确拒绝多副本。
- 数据集导出 `features.parquet`、`labels.parquet`。

### 快速开始

```bash
uv run perf-data detect-machine --write
uv run perf-data build   --machine magi_tp --config gcc16_native_base --bench 505.mcf_r --size test
uv run perf-data prepare --machine magi_tp --config gcc16_native_base --bench 505.mcf_r --size test
uv run perf-data collect --machine magi_tp --profile single_p --config gcc16_native_base --bench 505.mcf_r --repeat 1 --group base
uv run perf-data validate --run-id <run_id>
uv run perf-data index
uv run perf-data summary
uv run perf-data list --benchmark 505.mcf_r --group base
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
