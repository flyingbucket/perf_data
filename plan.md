# perf HPC 数据采集

perf 可以读取进程的 HPC（hardware performance counter），从而监控程序的运行状况。
这些数据可以在程序运行过程中构成一个时间序列。结合 CPU 核心数、cache 大小、内存带宽等硬件信息，
可以构造出一个数据集。后续研究可以包括：预测程序迁移到其他硬件后的性能表现和性能瓶颈，
预测程序在其他硬件上所需的运行时间等。

采集阶段依据“应采尽采”的原则，覆盖 perf 在本机支持的主要硬件事件，并尽量同时采集系统背景负载，
例如 CPU 占用率、内存占用、内存带宽、频率、温度等。

首阶段使用 SPEC CPU2017 测试套件（`benchmark/cpu2017`）作为示例负载，先在本机采集，
再扩展到其他机器。

## 目标

- 产出可复现、可追溯、可跨机器比较的性能数据集。
- 原始数据不可变，派生数据可重建。
- 每条记录都能追溯到机器、SPEC 配置、编译选项、运行参数和采集参数。
- 为后续性能预测、瓶颈识别、迁移运行时间预测提供训练数据。

## 采集范围

- 机器：每台机器一个目录(目前是本机笔记本magi_tp)。
- 套件：SPEC CPU2017 1.0.5。
- benchmark：先用 `505.mcf_r` 跑通，再扩展到 intrate、intspeed、fprate、fpspeed。
- 数据规模：`test` 用于跑通，`train` 用于正式采集，`ref` 仅在需要时使用。
- 并行度：
  - 单副本单核：P 核、E 核分别采集。
  - 整机多副本：单独作为一个 profile，不与单核数据混在一起。
- perf 数据：
  - 只采集 `perf stat -I` 计数时间序列，按事件组分多轮采集。
  - 系统侧同时采集 CPU、内存、内存带宽、频率、温度。
- 记录每个事件的 `enabled/running` 比例。多路复用严重的数据标记为低质量，不进入训练集。
- `perf record` 不属于数据集采集路径。只在排查异常 run 时手工使用，
  输出放临时目录，不进入 `data/raw`。

“应采尽采”指在硬件计数器容量内分轮次覆盖事件，不是一次挂上全部事件。
一次挂载过多事件会导致严重多路复用，数值失真，并增加被测程序的扰动。

## 目录结构

```text
.
├── benchmark/                  # SPEC 套件安装位置，gitignore
├── machines/                   # 每台机器的配置
│   └── magi_tp/
│       ├── machine.toml        # CPU 拓扑、P/E 核、NUMA、cache、PMU、默认 governor
│       ├── spec/               # SPEC 编译配置，按“编译器+版本+选项”命名
│       │   └── gcc16_native_base.cfg
│       ├── events/             # perf 事件组
│       │   ├── base.toml
│       │   ├── cache.toml
│       │   ├── tlb.toml
│       │   ├── topdown.toml
│       │   └── system.toml
│       └── profiles/           # 运行剖面：规模、副本数、绑核、重复次数
│           ├── single_p.toml
│           ├── single_e.toml
│           └── all_core.toml
├── runner/                     # 统一采集 CLI，替代每 benchmark 一个 bash 脚本
├── schemas/                    # meta.json、CSV、parquet 的 schema
├── data/                       # 生成的数据，gitignore
│   ├── raw/
│   │   └── <machine>/<spec_config>/<bench>/<size>/<run_id>/
│   │       ├── meta.json
│   │       ├── stat/<event_group>.csv
│   │       ├── system.csv
│   │       ├── bench.stdout
│   │       ├── bench.stderr
│   │       ├── specdiff.txt
│   │       └── run.log
│   ├── processed/
│   │   └── <dataset_version>/
│   │       ├── features.parquet
│   │       └── labels.parquet
│   └── index.parquet
└── plan.md
```

`run_id` 建议为 `<UTC 时间戳>_<profile>_<repeat>`，例如
`20261129T194016Z_single_p_r01`。

数据目录结构由 runner 显式生成，不能依赖脚本内部约定。所有路径和字段写入
`schemas/`，并带 `schema_version`。

## 总体架构

系统分为四层，每层职责固定：

1. **SPEC 层**：`runcpu` 负责编译、准备 run 目录、生成 `speccmds.cmd`；
   benchmark 本体由 `specinvoke` 给出的命令行直接执行。SPEC 只作为负载来源，
   不负责数据采集。
2. **编排层**：统一 runner 负责解析配置、生成运行计划、控制 CPU 亲和性、
   启动 perf、采集系统负载、校验结果、写元数据、更新索引。
3. **采集层**：`perf stat` 负责计数时间序列，系统采样器读取 `/proc`、
   sysfs、hwmon，两者使用同一时钟源。
4. **数据层**：`data/raw` 只写一次、不再修改；`data/processed` 可重建；
   `data/index.parquet` 是查询入口。

数据流：

```text
machine.toml + spec/*.cfg + events/*.toml + profiles/*.toml
        │
        ▼
runner build      → runcpu --action=build → exe
        │
        ▼
runner prepare    → runcpu --action=runsetup → specinvoke -n 得到 argv
        │
        ▼
runner collect    → 绑核 + perf stat + 系统采样
        │
        ▼
runner validate   → 退出码、SPEC 输出、采样质量、亲和性检查
        │
        ▼
data/raw/<machine>/<spec_config>/<bench>/<size>/<run_id>/
        │
        ├── runner index  → data/index.parquet
        └── runner export → data/processed/<dataset_version>/*.parquet
```

设计约束：

- 一个 run 对应一个目录，目录创建后不再覆盖；重复实验生成新的 `run_id`。
- 所有配置进入哈希，哈希变化视为不同实验。
- 采集参数、运行参数、硬件状态必须和原始数据一起落盘。
- 任一环节失败，run 标记为 invalid，保留现场，不删除。

## 配置原则

- 一个 SPEC 编译配置对应一组“机器 + 编译器 + 编译选项”，不对应单个 benchmark。
- 一个编译配置可以编译、运行多个 benchmark；选哪个 benchmark 由运行命令决定。
- 换编译器、优化级别、`-march`、32/64 位时，新建编译配置和新 label。
- `base` 使用统一的编译选项；`peak` 的逐 benchmark 覆盖仍写在同一个 cfg 中。
- 每台机器可以有多份编译配置，但同一个实验只使用其中一份。
- 机器相关参数（P/E 核范围、NUMA、PMU 名称）放在 `machine.toml`，不写死在脚本里。
- 事件组放在 `events/*.toml`，每组不超过该 PMU 的可用计数器数量。

## 配置模型

`machine.toml` 描述硬件和机器默认值：

```toml
schema_version = 1
hostname = "MAGI-tp"
cpu_model = "12th Gen Intel(R) Core(TM) i5-12500H"
p_cores = [0, 1, 2, 3, 4, 5, 6, 7]
e_cores = [8, 9, 10, 11, 12, 13, 14, 15]
numa_nodes = 1
l3_kib = 18432
pmu_p = "cpu_core"
pmu_e = "cpu_atom"
default_governor = "performance"
```

`events/base.toml` 描述一个事件组：

```toml
schema_version = 1
name = "base"
pmu = "cpu_core"
events = [
  "cpu_core/cycles/",
  "cpu_core/instructions/",
  "cpu_core/branches/",
  "cpu_core/branch-misses/",
]
```

`profiles/single_p.toml` 描述一次实验：

```toml
schema_version = 1
name = "single_p"

[run]
size = "test"
tune = "base"
copies = 1
affinity = [0]
repeats = 3
timeout_s = 300

[perf]
groups = ["base", "cache", "tlb"]
interval_ms = 100
```

约束：

- `profile` 只能引用已存在的 `machine.toml`、SPEC cfg 和事件组。
- 事件组内事件数由 runner 按 PMU 可用计数器数校验，超过则拒绝运行，不靠人工记忆。
- 单核 profile 的 `affinity` 只允许一个 P 核或一个 E 核。
- 整机 profile 的 `copies` 必须与允许的 CPU 集合匹配。
- 数据集采集只使用 `perf stat`，不启用 `perf record`。

## Runner 设计

统一 CLI，替代“每个 benchmark 一个脚本”：

```text
runner build    --machine magi_tp --config gcc16_native_base \
                --bench 505.mcf_r --size test
runner prepare  --machine magi_tp --config gcc16_native_base \
                --bench 505.mcf_r --size test
runner collect  --machine magi_tp --profile single_p \
                --bench 505.mcf_r --repeat 3
runner validate --run-id 20261129T194016Z_single_p_r01
runner index
runner export   --dataset-version v001
```

职责：

- `build`：调用 `runcpu --action=build`，记录编译日志、exe 路径、二进制哈希。
- `prepare`：调用 `runcpu --action=runsetup`，解析 `specinvoke -n`，
  保存 argv、工作目录、输入输出文件。
- `collect`：创建 `run_id`，固定环境，按事件组顺序启动 `perf stat`，
  同步启动系统采样，最后写 `meta.json`。
- `validate`：检查退出码、SPEC 输出、超时、`enabled/running` 比例、
  样本丢失、CPU 亲和性、governor/turbo 是否符合 profile。
- `index`：扫描 `data/raw`，只读 `meta.json` 和校验结果，生成
  `data/index.parquet`。
- `export`：从 raw 生成 `features.parquet`、`labels.parquet`，
  并记录源 run 列表和转换脚本版本。

运行规则：

- 采集前必须有一次无 perf 的正确性运行，或用已有 run 的校验结果。
- 每个事件组单独一次运行，保证组内不超计数器容量。
- 同一物理核上不允许并发两个采集任务；并发只允许发生在不同核或不同机器。
- 子进程统一设超时，超时后先 SIGTERM，再 SIGKILL，并标记 invalid。
- 所有时间戳同时记录 UTC 时间和 `CLOCK_MONOTONIC_RAW`，便于跨数据源对齐。

## 数据模型

原始计数数据使用长表 CSV，一个事件一行：

```text
schema_version, run_id, timestamp_ns, event, value, unit,
cpu, pid, tid, enabled_ns, running_ns, enabled_pct
```

系统背景负载使用同样结构：

```text
timestamp_ns, metric, value, unit
```

指标至少包括：

```text
cpu.user / cpu.system / cpu.idle / cpu.iowait
mem.total / mem.available / mem.used
vmstat.pgfault / vmstat.pgmajfault
loadavg.1 / loadavg.5 / loadavg.15
freq.cpuN_mhz
thermal.cpuN_c
rapl.pkg_uj
imc.read_bytes / imc.write_bytes
```

`meta.json` 记录单个 run 的完整上下文，字段见“元数据”。

`data/index.parquet` 至少包含：

```text
run_id, machine, spec_config, benchmark, suite, size, tune,
copies, affinity, profile, repeat, status, quality_flags,
start_utc, end_utc, duration_s, perf_version, kernel_version,
governor, turbo, smt, raw_path
```

`features.parquet` 分两种粒度：

- 每个 run 一行：总 cycles、instructions、IPC、cache miss rate、
  分支误预测率、带宽、能耗、运行时间等聚合特征。
- 每个时间区间一行：用于时间序列模型，键为 `run_id + timestamp_ns`。

`labels.parquet` 与 run 对齐，至少包含运行时间、IPC、是否受带宽限制、
瓶颈类别等目标字段。派生标签的计算逻辑必须版本化。

## 运行流程

1. `runcpu --action=build` 编译目标 benchmark。
2. `runcpu --action=runsetup` 生成 run 目录，不运行。
3. 从 `specinvoke -n` 取得真实 argv 和工作目录。
4. 先做一次不带 perf 的运行，并用 SPEC 输出或 `specdiff` 校验正确性。
5. 按 profile 固定 CPU、governor、turbo、重复次数，执行 `perf stat` 事件组。
6. 同步采集系统背景负载，时间戳使用同一时钟源。
7. 写 `meta.json`，更新 `data/index.parquet`。
8. 校验失败、超时、输出不匹配的 run 标记为 invalid，不进入训练集。

## 元数据

每个 run 至少记录：

- 机器名、hostname、CPU 型号、拓扑、P/E 核范围、NUMA、cache 大小。
- 内核版本、perf 版本、`perf_event_paranoid`、governor、turbo、SMT 状态。
- SPEC 版本、编译配置名、label、编译器版本、完整编译选项。
- benchmark、suite、size、tune、copies、threads、绑核。
- run_id、开始/结束时间、退出码、超时、校验结果。
- 事件组定义、采样频率、事件组文件哈希。
- 完整运行命令和关键环境变量。
- 二进制哈希、输入数据哈希、SPEC 配置哈希。
- 采集时的背景负载摘要和异常标记。

## 实现方式

### 语言选择

编排层首版使用 Python：

- 配置解析、进程管理、超时、信号、元数据和索引都能直接实现。
- 与后续 pandas、polars、pyarrow、PyTorch 衔接成本最低。
- 采集期间 runner 只等待子进程，CPU 占用可忽略，不会污染 benchmark 测量。
- 推荐依赖：`tomllib`、`pydantic`、`typer`、`polars`/`pyarrow`。

满足以下条件时再迁移到 Rust：

- 需要单二进制部署到没有 Python 的 HPC 节点。
- 需要强类型、严格并发和长期稳定运行。
- runner 要作为正式工具分发，而不是实验脚本。

Rust 推荐依赖：`clap`、`serde` + `toml`、`polars`/`arrow`、`anyhow`、`signal-hook`。

C/C++ 不用于编排。只有出现 perf CLI 无法表达、且开销敏感的自定义采集需求时，
才考虑写一个窄接口的 C/Rust 采集器。

Bash 只保留极薄的开发辅助，例如环境检查；不承载配置解析、采集控制、校验和索引逻辑。
不使用“每个 benchmark 一个 shell 脚本”的方式。

### perf 集成边界

- 采集层通过 `perf stat -x, -o` 工作。
- `perf record` 只作为人工诊断工具，不进入 runner 主路径和数据 schema。
- 不直接链接 perf 内部库。perf 没有稳定、可安装的 `libperf`；
  源码树中的 `tools/lib/perf` 不保证 API/ABI 稳定。
- `libpfm4` 只负责事件编码，不负责分组、调度、缩放和落盘。
- `libbpf` 面向 eBPF，不替代硬件计数器采集。
- 直接使用 `perf_event_open` 可行，但需要自行处理事件组、多路复用、
  混合 PMU、read format、采样 ring buffer 和 `perf.data` 兼容性。
  首版不采用。

后续如需自定义采集后端，保持 `perf stat` 路径作为参考实现，
新后端输出必须满足同一套数据 schema，便于交叉验证。

## 阶段计划

### 阶段 0：骨架

内容：

- 建立 `machines/magi_tp/machine.toml`、SPEC 配置目录、事件组和 profile。
- 建立 `schemas/`，定义 `meta.json`、计数 CSV、系统 CSV、index parquet。
- 实现 runner 的 `build`、`prepare`、`collect`、`validate`、`index` 子命令骨架。
- 固化 `505.mcf_r` 的 build、runsetup、specinvoke 解析。

验收：

- `runner build` 能生成 `mcf_r_base.mytest-m64`。
- `runner prepare` 能输出真实 argv 和工作目录。
- `runner collect` 能生成符合 schema 的 run 目录。

### 阶段 1：单核基线

内容：

- `505.mcf_r` + `test` + 单 P 核，3 次重复。
- 事件组：`base`、`cache`。
- `perf stat -I 100` 时间序列，汇总每个事件的 `enabled_pct`。
- 完成 SPEC 输出校验、元数据、索引。

验收：

- 3 个 run 全部 valid。
- 能查询每个 run 的 IPC、cache miss rate、分支误预测率、运行时间。
- 3 次重复的方差有记录，异常 run 可定位原因。

### 阶段 2：事件覆盖与 E 核

内容：

- 增加 `tlb`、`topdown`、`system` 事件组。
- 增加 E 核 profile，与 P 核使用相同 benchmark 和数据规模。
- 验证多路复用比例，超过阈值的 run 标记为 warn 或 invalid。
- 不采集 `perf record`；热点和调用栈分析不属于本项目范围。

验收：

- P 核和 E 核数据分开存储、分开索引。
- 每个事件组的多路复用比例可查询。
- 相同 profile 的重复 run 可计算均值和标准差。

### 阶段 3：规模扩展与系统负载

内容：

- 从 `test` 扩展到 `train`，按需使用 `ref`。
- 增加整机多副本 profile。
- 同步采集 `/proc/stat`、`/proc/meminfo`、`vmstat`、频率、温度、RAPL、IMC。
- 记录 governor、turbo、SMT、实际频率和背景负载摘要。

验收：

- 单核与整机数据在索引中可区分，不会误混。
- 每个 run 都有对齐的系统时间序列。
- 能复现一次完整采集，元数据足以重建命令。

### 阶段 4：数据集与基线

内容：

- `runner export` 生成 `features.parquet`、`labels.parquet`。
- 定义聚合特征和时间区间特征。
- 建立按 benchmark、机器、配置分组的训练/验证划分。
- 跑一个基线模型，验证数据可用性。

验收：

- 数据集版本、源 run 列表、转换脚本版本可追溯。
- 训练集、验证集、测试集没有 run 级泄漏。
- 基线结果可重复。

## 非目标

- 不做通用性能分析 UI，不替代 `perf report`。
- 不做热点分析、调用栈分析和指令级归因。
- 不追求一次采集全部事件；事件覆盖通过多轮完成。
- 不在数据采集阶段做跨机器归一化；归一化属于分析阶段。
- 不做在线监控和实时告警。
- 不修改 SPEC 源码或 benchmark 行为。
- 不把不同并行度、不同 governor、不同绑核策略的数据混为一个总体。

## 风险与约束

- 混合架构：P 核和 E 核 PMU 不同，必须分别绑核、分别标记，不能混为一个总体。
- 频率调节和 turbo 会显著影响计数器，采集前固定 governor，并记录实际频率。
- SMT 兄弟线程可能引入背景干扰，需要固定绑核并记录。
- `perf_event_paranoid=2` 时无法采内核态；`perf stat` 的用户态计数不受影响。
  uncore、RAPL、MSR 等事件仍需要 root，并记录该设置。
- `perf record` 仅用于人工排查，不进入数据集，避免额外数据量和采样扰动。
- SPEC 许可证限制源码和二进制的分发；`benchmark/` 保持 gitignore。
- 不同机器、不同配置、不同并行度的数据必须分组，不能直接混合训练。
