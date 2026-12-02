# 03 目录与配置

## 仓库结构

```text
.
├── README.md                   # 项目概览、快速开始、使用说明
├── docs/                       # 文档
│   ├── cli.md                  # CLI 子命令
│   ├── data-schema.md          # 数据 schema
│   └── plans/                  # 设计文档与实施计划
│       ├── README.md
│       ├── 01-goals-and-scope.md
│       ├── 02-architecture.md
│       ├── 03-layout-and-config.md
│       ├── 04-runner-and-workflow.md
│       ├── 05-data-model.md
│       ├── 06-implementation.md
│       ├── 07-roadmap.md
│       └── 08-risks.md
├── benchmark/                  # SPEC 套件安装位置，gitignore
├── pyproject.toml              # Python 项目配置
├── src/perf_data/              # 统一采集 CLI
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
│       └── profiles/           # 运行剖面
│           ├── rate_single_p.toml
│           ├── rate_multi_p.toml
│           ├── speed_single_p.toml
│           ├── speed_multi_p.toml
│           └── single_e.toml
├── schemas/                    # meta.json、CSV、parquet schema
└── data/                       # 生成的数据，gitignore
```

迁移说明：`machines/magi_tp/compile_cfgs/` 和 `machines/magi_tp/scripts/`
是早期占位目录。编译配置迁移到 `spec/`，逐 benchmark 脚本废弃，
逻辑进入统一 CLI。

## 数据目录

```text
data/
├── raw/
│   └── <machine>/
│       ├── static.toml
│       └── <spec_config>/<bench>/<size>/<run_id>/
│           ├── meta.json
│       ├── stat.perf.csv
│       ├── stat.csv
│       ├── system.csv
│       ├── bench.stdout
│       ├── bench.stderr
│       ├── specdiff.txt
│       └── <benchmark 输出文件>
├── prepared/
│   └── <machine>/<spec_config>/<bench>/<size>/
│       ├── build.log
│       ├── runsetup.log
│       └── correctness.json
├── processed/
│   └── <dataset_version>/
│       ├── features.parquet
│       └── labels.parquet
├── index.parquet
└── summary.parquet
```

`run_id` 为 `<batch_id>_<profile>_<event_group>_r<repeat>`，例如
`20261129T130926Z_rate_single_p_base_r01`。`batch_id` 是一次 `collect` 调用的
UTC 时间戳。

数据目录由 perf-data 显式生成，不能依赖脚本内部约定。所有路径和字段写入
`schemas/`，并带 `schema_version`。

### raw 中的计数文件

- `stat.perf.csv`：`perf stat -I -x,` 的原始输出，作为采集证据保留。
- `stat.csv`：由 `stat.perf.csv` 结构化转换得到，统一表头、绝对时间戳和
  派生字段，不做数值归一化。
- 两者都保留，`stat.csv` 可从 `stat.perf.csv` 重建。

### prepared

`data/prepared` 存放准备和正确性检查的辅助数据，不属于任何 run，不进入数据集。

- `build.log`：`runcpu --action=build` 的 argv、cwd、返回码、stdout、stderr。
- `runsetup.log`：`runcpu --action=runsetup` 的日志。
- `correctness.json`：不带 perf 的正确性运行记录，包含 argv、cwd、退出码、
  是否超时、`output_match` 和 `specdiff` 结果。

约束：

- prepared 数据可删除、可重建，不是不可变数据。
- 不写 `schema_version`，不进入索引和 parquet。
- 采集前由 CLI 生成并检查；阶段 0 每次 `collect` 重新运行，不复用旧记录。
- 数据集和 `meta.json` 不引用其内容，只记录自身校验结果。
- `data/` 整体 gitignore，prepared 也不进入版本库。

## SPEC 配置原则

- 一个 SPEC 编译配置对应一组“机器 + 编译器 + 编译选项”，不对应单个 benchmark。
- 一个编译配置可以编译、运行多个 benchmark；选哪个 benchmark 由运行命令决定。
- 换编译器、优化级别、`-march`、32/64 位时，新建编译配置和新 label。
- `base` 使用统一编译选项；`peak` 的逐 benchmark 覆盖仍写在同一个 cfg 中。
- 每台机器可以有多份编译配置，但同一个实验只使用其中一份。
- 机器相关参数（CPU 分组、NUMA、PMU 名称）放在 `machine.toml`，不写死在脚本里。
- 事件组放在 `events/*.toml`，每组不超过该 PMU 的可用计数器数量。
- 编译配置、label、编译器版本、完整 flags 写入 `meta.json` 并计算哈希。
- label 由 cfg 的 `%define label` 和 `%define bits` 推导，格式为
  `<label>-m<bits>`，不写在 `machine.toml` 中。

当前手工验证使用的 `benchmark/cpu2017/config/mytest.cfg` 不进入版本库。
正式配置迁移到 `machines/magi_tp/spec/`。

## machine.toml

描述硬件和机器身份。当前 `schema_version = 2`，通常由探测命令生成：

```bash
uv run perf-data detect-machine          # 打印到 stdout
uv run perf-data detect-machine --write  # 写入 machines/<machine_id>/machine.toml
```

```toml
schema_version = 2
machine_id = "magi_tp"
hostname = "MAGI-tp"
cpu_model = "12th Gen Intel(R) Core(TM) i5-12500H"
numa_nodes = 1
l3_kib = 18432
governor = "powersave"
spec_root = "benchmark/cpu2017"
fingerprint = "798609287747d810"

[[core_groups]]
name = "p"
role = "performance"
cpus = [0, 1, 2, 3, 4, 5, 6, 7]
pmu = "cpu_core"
smt = true
max_mhz = 4500

[[core_groups]]
name = "e"
role = "efficiency"
cpus = [8, 9, 10, 11, 12, 13, 14, 15]
pmu = "cpu_atom"
smt = false
max_mhz = 3300
```

说明：

- `core_groups` 替代旧 `p_cores`、`e_cores`、`pmu_p`、`pmu_e`。每个组是一组同构 CPU，可带独立 PMU。
- Intel 混合架构生成 `p` 和 `e` 两组，PMU 分别为 `cpu_core`、`cpu_atom`。
- 普通 x86、AMD、多数 ARM 生成一个 `all` 组，PMU 为 `cpu`。
- 多簇 ARM 若每个簇有独立 PMU，可生成多个 `standard` 组。
- `role` 只是语义标记，采集逻辑只依赖 `cpus` 和 `pmu`。
- `machine_id` 是目录名，默认由 hostname 转小写，并把 `-`、`.` 转成 `_`。
- `governor` 是探测时的实际观察值；`profile.run.governor` 才表达采集要求。
- `fingerprint` 是硬件指纹，用于判断同 hostname 是否其实是另一台机器。
- `spec_root` 依次取 `--spec-root`、`$SPEC`、`benchmark/cpu2017`。
- `machine.toml` 只保留采集决策需要的字段。详细硬件画像写入 `static.toml`。

hostname 可能重复，例如 `localhost`、克隆虚拟机。不能用 IP 区分：DHCP
会改地址，容器和 NAT 下地址不唯一，多网卡也有多个地址。

处理方式：

- 默认用 hostname 作为目录名。
- 写盘时若目录已存在且 `fingerprint` 不同，自动追加指纹前 8 位，例如 `magi_tp-79860928`。
- 可用 `--name` 显式指定目录名。
- `--force` 才允许覆盖指纹不同的配置。

## static.toml

`data/raw/<machine>/static.toml` 保存不参与采集决策、但描述设备基本硬件的
静态快照。它不进入 git，也不包含内核时间序列。

```bash
uv run perf-data detect-machine --write --static
uv run perf-data detect-machine --write --static --dmi
```

探测来源：

- `/proc/cpuinfo`：vendor、family、model、stepping、microcode、flags。
- `/sys/devices/system/cpu/cpu*/topology/`：物理核、package、SMT 归属。
- `/sys/devices/system/cpu/cpu*/cpufreq/`：最小和最大频率。
- `/sys/devices/system/cpu/cpu*/cache/index*/`：L1/L2/L3 的容量、关联度、行大小、共享 CPU。
- `/proc/meminfo` 和 `/sys/devices/system/node/`：总内存、swap、hugepage、NUMA 容量和距离。
- `/sys/class/dmi/id/`：主板、产品、BIOS 标识。
- `dmidecode -t memory`：可选，读取 DIMM 类型、速率、容量和槽位。普通用户先直接调用；权限不足时自动用 `sudo` 重试，终端可能提示输入密码。失败时只记录 `dmi.available = false`。

顶层字段：

```text
schema_version, machine_id, hostname, cpu_model, fingerprint
platform: architecture, sys_vendor, product_name, board_name, bios_version, bios_date
cpu: vendor, model_name, family, model_id, stepping, microcode, flags,
     logical_cpus, physical_cores, sockets, threads_per_core, min_mhz, max_mhz, cores
caches: level, type, size_kib, ways, line_bytes, shared_cpu_list, instances
memory: total_kib, swap_total_kib, hugepages_total, hugepage_kib, channels,
        theoretical_bandwidth_mbps, numa
dmi: available, reason, dimms
```

`collect` 在首次真实运行前调用同一探测器。文件缺失或 `fingerprint` 变化时
重写；`--dry-run` 不写。DIMM 和带宽只由显式的 `--dmi` 生成。通道数优先
从 DMI 的 `Bank Locator`（例如 `P0 CHANNEL B`）推断；探测不到时用
`--memory-channels` 作为回退。这样避免每次采集都依赖 root 或猜测通道数。

## events/*.toml

描述一个事件组：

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

约束：

- 事件名使用 perf 可接受的全名，P 核写 `cpu_core/...`，E 核写 `cpu_atom/...`。
- 组内事件数由 perf-data 按 PMU 可用计数器数校验，超过则拒绝运行。
- 需要记录的事件组文件哈希写入 `meta.json`。
- 同一事件组在不同机器上可以使用不同事件定义，但组名保持一致，便于查询。

## profiles/*.toml

描述一次实验：

```toml
schema_version = 1
name = "rate_single_p"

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

- `profile` 只能引用已存在的 `machine.toml`、SPEC 配置和事件组。
- 单核 profile 的 `affinity` 只允许一个 P 核或一个 E 核。
- 整机 profile 的 `copies` 必须与允许的 CPU 集合匹配。
- 数据集采集只使用 `perf stat`，不启用 `perf record`。
- `interval_ms` 默认 100，短于 10 需要评估采样开销。
- 重复次数默认 3，正式采集按方差决定是否增加。

## 命名约定

- 机器目录使用小写主机名，例如 `magi_tp`。
- SPEC 配置名包含编译器、版本、调优和关键选项，例如 `gcc16_native_base`。
- 事件组名表达用途，例如 `base`、`cache`、`tlb`、`topdown`、`system`。
- profile 名表达负载形态、并行度和绑核，例如 `rate_single_p`、`rate_multi_p`、`speed_single_p`、`speed_multi_p`、`single_e`。
- 任何会改变实验语义的配置变化都必须更换 label 或产生新哈希。
