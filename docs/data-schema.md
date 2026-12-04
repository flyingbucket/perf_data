# perf-data 数据 schema

本文描述 `perf-data collect` 写入磁盘的一次 run 数据，以及派生出的
`data/index.parquet`、`data/summary.parquet`。

对应机器可读 schema 位于 `schemas/`：

```text
schemas/meta.schema.json
schemas/stat.schema.json
schemas/system.schema.json
schemas/index.schema.json
schemas/summary.schema.json
```

## 1. 数据分层

```text
data/raw/        不可变原始数据，一次 collect 生成一个 run 目录
data/raw/<machine>/static.toml   机器级静态硬件快照
data/prepared/   可重建的 build/runsetup/correctness 日志
data/index.parquet     run 级查询表
data/summary.parquet   批次内重复 run 的统计汇总
```

原则：

- `data/raw` 是事实来源，采集后不修改。
- `index.parquet`、`summary.parquet` 都是派生数据，可随时重建。
- `stat.csv` 是 `stat.perf.csv` 的结构化转换，不是数值归一化。
- schema 变更必须升级对应的 `schema_version`。
- `index.parquet` 和 `summary.parquet` 没有 `schema_version` 列，版本由
  `schemas/*.schema.json` 和代码版本表达。

## 2. 一次 collect 的目录

```text
data/raw/<machine>/<spec_config>/<benchmark>/<size>/<run_id>/
├── meta.json
├── stat.perf.csv
├── stat.csv
├── system.csv                 # optional: only with collect --with-system
├── bench.stdout
├── bench.stderr
├── specdiff.txt
├── commands.json              # multi-copy: exact argv/cwd for every copy
├── commands.result.json       # multi-copy: per-copy return code
├── copy-NN.stdout             # multi-copy: captured stdout per copy
├── copy-NN.stderr             # multi-copy: captured stderr per copy
├── copy-NN/                   # multi-copy: benchmark-specific outputs
└── <benchmark-specific-output>
```

单副本 run 只写 `bench.stdout`、`bench.stderr` 和 benchmark 输出文件。
多副本 run 每个 copy 各写一套 `copy-NN.*`，便于逐副本校验和追溯。

路径示例：

```text
data/raw/magi_tp/gcc16_native_base/505.mcf_r/test/
  20261129T125824Z_single_p_cache_r01/
```

`run_id` 格式：

```text
<batch_id>_<profile>_<event_group>_r<repeat>
```

示例：

```text
20261129T125824Z_single_p_cache_r01
```

含义：

```text
batch_id     20261129T125824Z
profile      rate_single_p
event_group  cache
repeat       01
```

`batch_id` 是一次 `perf-data collect` 调用生成的 UTC 时间戳。同一次调用中的
所有 run 共享同一个 `batch_id`。

## 3. `meta.json`

`meta.json` 是一次 run 的主元数据。顶层 `schema_version` 当前为 `2`。

### 3.1 顶层字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` | integer | `meta.json` 顶层 schema 版本，当前为 `2` |
| `run_id` | string | run 唯一标识 |
| `experiment_key` | string | 实验键，格式见下 |
| `status` | string | `valid`、`warn`、`invalid` |
| `quality_flags` | array[string] | 校验发现的问题 |
| `machine` | object | 机器和 CPU 拓扑 |
| `software` | object | 内核、perf、governor、turbo、SMT |
| `spec` | object | SPEC 套件、编译配置、benchmark |
| `workload` | object | SPEC 负载形态：rate/speed 与 single/multi |
| `run` | object | 绑核、超时、重复次数 |
| `perf` | object | 事件组、事件列表、采样间隔 |
| `timing` | object | UTC 和 monotonic 时间 |
| `validation` | object | 退出码、超时、输出匹配、实际 CPU |
| `hashes` | object | 二进制、输入和各配置文件的哈希 |
| `command` | object | 实际执行的命令和工作目录 |
| `notes` | string | 保留字段，当前为空 |

`experiment_key` 当前格式：

```text
<machine>/<spec_config>/<benchmark>/<size>/<profile>/<batch_id>/r<repeat>
```

示例：

```text
magi_tp/gcc16_native_base/505.mcf_r/test/rate_single_p/20261129T125824Z/r01
```

旧版本 run 的 `experiment_key` 可能没有 `batch_id` 段，重建索引时以
`meta.json` 实际内容为准。

### 3.2 `machine`

当前 machine schema 为 `2`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` | integer | machine schema 版本，当前为 `2` |
| `machine_id` | string | 机器目录名，例如 `magi_tp` |
| `hostname` | string | 主机名 |
| `cpu_model` | string | CPU 型号 |
| `numa_nodes` | integer | NUMA 节点数 |
| `l3_kib` | integer 或 null | L3 cache，单位 KiB |
| `governor` | string 或 null | 探测时观察到的 governor |
| `spec_root` | string | SPEC 安装路径 |
| `fingerprint` | string | 硬件指纹，用于区分同 hostname 机器 |
| `core_groups` | array[object] | CPU 分组 |
| `name` | string | 采集时使用的 machine 目录名 |

`core_groups` 每项：

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | string | 组名，例如 `p`、`e`、`all` |
| `role` | string | `performance`、`efficiency`、`standard` |
| `cpus` | array[integer] | 逻辑 CPU 编号 |
| `pmu` | string | PMU 名称，例如 `cpu_core`、`cpu_atom`、`cpu` |
| `smt` | boolean 或 null | 该组是否启用 SMT |
| `max_mhz` | integer 或 null | 该组最大频率，单位 MHz |

旧 run 的 `machine` 可能是 schema `1`，字段为：

```text
p_cores, e_cores, pmu_p, pmu_e, default_governor, spec_label
```

新 run 不再写这些字段。

### 3.3 `software`

| 字段 | 类型 | 说明 |
|---|---|---|
| `kernel_version` | string | 内核版本 |
| `perf_version` | string | perf 版本 |
| `perf_event_paranoid` | string | `/proc/sys/kernel/perf_event_paranoid` 原值 |
| `governor` | string 或 null | 运行时的 CPU governor |
| `turbo` | string 或 null | `on`、`off` 或 null |
| `smt` | string 或 null | `on`、`off` 或 null |
| `python_version` | string | 运行 perf-data 的 Python 版本 |

### 3.4 `spec`

| 字段 | 类型 | 说明 |
|---|---|---|
| `suite` | string | 当前固定为 `SPEC CPU2017` |
| `version` | string 或 null | SPEC 版本，来自 `version.txt` |
| `config_name` | string | SPEC 编译配置名，例如 `gcc16_native_base` |
| `config_path` | string | 编译配置 `.cfg` 的绝对路径 |
| `label` | string | 从 cfg 推导的 SPEC label，例如 `mytest-m64` |
| `compiler` | string | 当前固定为 `gcc` |
| `compiler_version` | string 或 null | `gcc --version` 第一行 |
| `flags` | array[string] | cfg 中提取的优化相关 `%define` |
| `benchmark` | string | benchmark 名称，例如 `505.mcf_r` |
| `size` | string | SPEC 输入规模，例如 `test`、`ref` |
| `tune` | string | `base` 或 `peak` |

`flags` 只提取这些配置项：

```text
COPTIMIZE, CFLAGS, CXXOPTIMIZE, FOPTIMIZE, FFLAGS, LDFLAGS
```

### 3.5 `workload`

`workload` 用两个正交维度描述 SPEC 负载：

```text
kind       rate | speed
parallel   single | multi
```

组合出四类：

| class | kind | parallel | 并发方式 | 典型 profile |
|---|---|---|---|---|
| `rate_single` | `rate` | `single` | 1 个进程 | `rate_single_p` |
| `rate_multi` | `rate` | `multi` | N 个独立进程，`copies=N` | `rate_multi_p` |
| `speed_single` | `speed` | `single` | 1 个线程 | `speed_single_p` |
| `speed_multi` | `speed` | `multi` | N 个 OpenMP 线程，`threads=N` | `speed_multi_p` |

字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | string | `rate` 或 `speed`，必须与 benchmark 的 `_r`、`_s` 后缀一致 |
| `parallel` | string | `single` 或 `multi` |
| `class` | string | 由 `kind` 和 `parallel` 派生，例如 `rate_multi` |
| `copies` | integer | SPECrate 进程数；`speed` 时固定为 `1` |
| `threads` | integer | SPECspeed OpenMP 线程数；`rate` 时固定为 `1` |

约束：

- `rate` 的并发由 `copies` 决定，`copies=1` 为 `single`，`copies>1` 为 `multi`。
- `speed` 的并发由 `threads` 决定，`threads=1` 为 `single`，`threads>1` 为 `multi`。
- `rate` 时 `threads` 必须为 `1`。
- `speed` 时 `copies` 必须为 `1`。
- `affinity` 的 CPU 数不能少于并发单元数。

### 3.6 `run`

| 字段 | 类型 | 说明 |
|---|---|---|
| `affinity` | array[integer] | 本 run 实际绑定的逻辑 CPU；`collect --affinity` 传入核心池时为分到的槽位 |
| `timeout_s` | integer | 单次运行超时，单位秒 |
| `repeat` | integer | 第几次重复，从 `1` 开始 |
| `profile` | string | profile 名称 |
| `batch_id` | string | 本次 collect 的批次 ID |
| `system_sample` | boolean | 是否采集了 `system.csv`；旧 run 无此字段，按已采样处理 |

旧 schema `1` 的 run 还包含 `copies`、`threads`。新代码读取旧 run 时，
从 benchmark 后缀和这两个字段推导 workload。

### 3.7 `perf`

| 字段 | 类型 | 说明 |
|---|---|---|
| `event_group` | string | 事件组名称，例如 `base`、`cache` |
| `event_group_hash` | string 或 null | 事件组配置哈希 |
| `events` | array[string] | 传给 `perf stat -e` 的事件 |
| `interval_ms` | integer | `perf stat -I` 采样间隔，单位毫秒 |
| `enabled_min_pct` | number 或 null | 所有区间中最小的 `enabled_pct` |

### 3.8 `timing`

| 字段 | 类型 | 说明 |
|---|---|---|
| `start_utc` | string | 开始时间，UTC，ISO 8601 |
| `end_utc` | string | 结束时间，UTC，ISO 8601 |
| `duration_s` | number | 墙钟时长，单位秒 |
| `start_mono_ns` | integer | `CLOCK_MONOTONIC_RAW` 开始时间，纳秒 |
| `end_mono_ns` | integer | `CLOCK_MONOTONIC_RAW` 结束时间，纳秒 |

`stat.csv` 和 `system.csv` 的时间戳都与 `start_mono_ns` 同一时钟源。

### 3.9 `validation`

| 字段 | 类型 | 说明 |
|---|---|---|
| `exit_code` | integer | benchmark 退出码 |
| `timed_out` | boolean | 是否超时 |
| `output_match` | boolean | 输出是否与 SPEC 参考输出匹配 |
| `specdiff_path` | string 或 null | `specdiff.txt` 路径 |
| `actual_cpus` | array[integer] | 子进程实际允许的 CPU |
| `cpu_migrations` | number 或 null | `cpu-migrations` 总数 |
| `enabled_min_pct` | number 或 null | 最小 `enabled_pct` |

`actual_cpus` 从 `/proc/<pid>/status` 的 `Cpus_allowed_list` 读取。
`cpu_migrations` 只有采集 `system` 事件组时才有值。

### 3.10 `hashes`

| 字段 | 类型 | 说明 |
|---|---|---|
| `binary_sha256` | string 或 null | benchmark 二进制哈希 |
| `input_sha256` | string 或 null | 第一个存在的输入文件哈希 |
| `spec_config_sha256` | string 或 null | SPEC `.cfg` 哈希 |
| `event_group_sha256` | string 或 null | 事件组配置哈希 |
| `profile_sha256` | string 或 null | profile `.toml` 哈希 |
| `machine_sha256` | string 或 null | `machine.toml` 解析结果哈希 |

### 3.11 `command`

| 字段 | 类型 | 说明 |
|---|---|---|
| `argv` | string | 第一个 copy 的 specinvoke 原始命令行 |
| `cwd` | string | 第一个 copy 的实际工作目录 |
| `commands` | array[object] | 每个 copy 的 argv、cwd、stdin、stdout、stderr |
| `env_subset` | object | 关键环境变量子集 |

`argv` 保留重定向符，便于追溯 SPEC 原始命令。实际执行时由 perf-data
重新组织 argv，并把 stdout/stderr 写入 `bench.stdout`、`bench.stderr`。

`env_subset` 可能包含：

```text
PATH, LANG, LC_ALL, OMP_NUM_THREADS,
GOMP_CPU_AFFINITY, KMP_AFFINITY, SPEC
```

### 3.12 `status` 和 `quality_flags`

`status` 规则：

```text
invalid  至少一个 invalid 级问题
warn     没有 invalid，但至少一个 warn 级问题
valid    没有质量问题
```

invalid 级 flag：

| flag | 触发条件 |
|---|---|
| `nonzero_exit` | benchmark 退出码非 0 |
| `timeout` | 超时 |
| `output_mismatch` | 输出与参考不匹配 |
| `no_counter_samples` | 没有任何计数器样本 |
| `heavy_multiplexing` | `enabled_pct < warn_pct` |
| `missing_stat_csv` | 没有 `stat.csv` |
| `empty_stat_csv` | `stat.csv` 没有数据行 |
| `missing_events` | 缺少事件组要求的事件 |
| `missing:<event>` | 缺少某个具体事件 |

warn 级 flag：

| flag | 触发条件 |
|---|---|
| `multiplexing` | `warn_pct <= enabled_pct < valid_pct` |
| `event_not_counted` | 某事件的区间全是空值 |
| `not_counted:<event>` | 某个具体事件没被计数 |
| `no_system_samples` | 开启采样（`run.system_sample` 为真或缺失）时 `system.csv` 缺失或没有数据行 |
| `governor_mismatch` | profile 要求 governor 与实际不一致 |
| `cpu_migrations` | 运行期间发生 CPU 迁移 |

`valid_pct` 默认 `99.0`，`warn_pct` 默认 `90.0`，由 profile 的
`[validation]` 配置。

## 4. `stat.perf.csv`

原始 perf 输出。生成方式：

```bash
perf stat -I <interval_ms> -x, -o stat.perf.csv -e <events> -- <benchmark>
```

格式：

```text
# started on Sun Nov 29 20:58:24 2026

0.100383226,72861473,,cpu_core/L1-dcache-loads/u,99922781,100.00,,
0.100383226,3310300,,cpu_core/L1-dcache-load-misses/u,99922781,100.00,,
```

每个数据行 8 个字段：

| 序号 | 字段 | 说明 |
|---|---|---|
| 0 | `time_s` | 从 perf 启动开始的秒数 |
| 1 | `value` | 区间计数，可能为空或 `<not counted>` |
| 2 | `unit` | 单位，通常为空 |
| 3 | `event` | perf 事件名，可能带 `/u`、`/k` 后缀 |
| 4 | `enabled_ns` | 事件启用时间，纳秒 |
| 5 | `enabled_pct` | 实际计数时间占启用时间的百分比 |
| 6 | `metric_value` | perf metric 值，当前不使用 |
| 7 | `metric_unit` | perf metric 单位，当前不使用 |

以 `#` 开头的行是注释。`stat.perf.csv` 不写 `schema_version`，保留 perf
原始格式，便于排查 perf 行为。

## 5. `stat.csv`

`stat.csv` 是 `stat.perf.csv` 的结构化长表。一行对应一个事件、一个采样区间。
当前 schema 为 `2`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `timestamp_mono_ns` | integer | `CLOCK_MONOTONIC_RAW` 时间戳，纳秒 |
| `event` | string | 事件全名，可能带 `/u`、`/k` |
| `value` | integer 或空 | 区间计数 |
| `unit` | string | 单位 |
| `enabled_ns` | integer | 事件启用时间，纳秒 |
| `running_ns` | integer | 实际计数时间，纳秒 |
| `enabled_pct` | number | `running_ns / enabled_ns * 100` |

说明：

- `timestamp_mono_ns = meta.timing.start_mono_ns + time_s * 1e9`。
- `running_ns` 由 `enabled_ns * enabled_pct / 100` 反算。
- `value` 为空表示该区间没有计数，不是 0。
- run 身份来自目录名和 `meta.json`，不在每行重复。
- 当前采集是进程级聚合，不写 per-CPU/per-thread 列。
- 同一时间戳下通常有事件组中的全部事件。

旧 schema `1` 文件多出这些列：

```text
schema_version, run_id, cpu, pid, tid
```

`read_stat_csv` 读取时按实际 header 兼容旧文件。新文件不再写这些列。

## 6. `system.csv`

背景负载长表。一行对应一个采样点、一个指标。当前 schema 为 `2`。
可选产物：只有 `collect --with-system` 时生成，默认不采集。

注意：`system.csv` 由 `SystemSampler` 读取 `/proc`、sysfs、hwmon 生成，
不是 `events/system.toml` 的输出。`events/system.toml` 是 perf 软件事件组
（`task-clock`、`context-switches`、`cpu-migrations`、`page-faults`），
结果写入对应 run 的 `stat.csv`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `timestamp_mono_ns` | integer | `CLOCK_MONOTONIC_RAW` 时间戳，纳秒 |
| `metric` | string | 指标名 |
| `value` | number 或空 | 指标值 |
| `unit` | string | 单位 |

旧 schema `1` 文件还包含 `schema_version` 列。

当前采集的指标：

| metric | unit | 来源 | 说明 |
|---|---|---|---|
| `cpu.user` | `pct` | `/proc/stat` | 用户态时间占比 |
| `cpu.nice` | `pct` | `/proc/stat` | nice 时间占比 |
| `cpu.system` | `pct` | `/proc/stat` | 内核态时间占比 |
| `cpu.idle` | `pct` | `/proc/stat` | 空闲时间占比 |
| `cpu.iowait` | `pct` | `/proc/stat` | IO 等待占比 |
| `cpu.irq` | `pct` | `/proc/stat` | 硬中断占比 |
| `cpu.softirq` | `pct` | `/proc/stat` | 软中断占比 |
| `mem.total` | `KiB` | `/proc/meminfo` | 总内存 |
| `mem.available` | `KiB` | `/proc/meminfo` | 可用内存 |
| `mem.free` | `KiB` | `/proc/meminfo` | 空闲内存 |
| `mem.swap_total` | `KiB` | `/proc/meminfo` | swap 总量 |
| `mem.swap_free` | `KiB` | `/proc/meminfo` | 空闲 swap |
| `mem.used` | `KiB` | 计算 | `total - available` |
| `mem.used_pct` | `pct` | 计算 | 已用内存百分比 |
| `loadavg.1` | `load` | `/proc/loadavg` | 1 分钟负载 |
| `loadavg.5` | `load` | `/proc/loadavg` | 5 分钟负载 |
| `loadavg.15` | `load` | `/proc/loadavg` | 15 分钟负载 |
| `freq.cpuN_mhz` | `MHz` | cpufreq | 指定 CPU 当前频率 |
| `thermal.<zone>_c` | `C` | thermal | 温度 |
| `rapl.<domain>_uj` | `uJ` | powercap | RAPL 能量 |

说明：

- `freq.cpuN_mhz` 只为该 run 的 `affinity` CPU 采集。
- `thermal` 的 `<zone>` 来自 `/sys/class/thermal/thermal_zone*/type`。
- `rapl` 的 `<domain>` 来自 powercap 的 `name`，空格替换为 `_`。
- 不可用的指标当前通常不写行，而不是写 0。
- `cpu.*` 是相邻两次 `/proc/stat` 的差值，第一次采样没有 `cpu.*`。
- 默认采样间隔与 `perf stat -I` 相同，由 `profile.perf.interval_ms` 决定。

## 7. 文本输出文件

### `bench.stdout`

benchmark 的 stdout，由 perf-data 直接捕获。可以为空。

### `bench.stderr`

benchmark 和 perf 的 stderr。可以为空。采集失败时优先查这个文件。

### `commands.json`

仅多副本 run 写入。记录每个 copy 的 `argv`、`cwd`、stdin、stdout、stderr。
`perf_data.launch` 读这个文件并行启动所有 copy。

### `commands.result.json`

仅多副本 run 写入。记录每个 copy 的退出码。`meta.validation.exit_code`
是所有 copy 的最大退出码。

### `copy-NN.stdout` / `copy-NN.stderr`

仅多副本 run 写入。第 `NN` 个 copy 的 stdout/stderr。编号从 `00` 开始。

### `copy-NN/`

仅多副本 run 写入。第 `NN` 个 copy 的 benchmark 输出文件，例如 `mcf.out`。

### `specdiff.txt`

输出校验结果，纯文本。每行形如：

```text
inp.out vs bench.stdout: rc=0 specdiff run completed
mcf.out vs mcf.out: rc=0 specdiff run completed
```

只有 profile 配置了 `[[validation.outputs]]` 时才生成。`specdiff` 不存在时，
退化到逐字节比较。路径写入 `meta.validation.specdiff_path`。

### `<benchmark-output>`

例如 `mcf.out`。这是 profile 的 `[[validation.outputs]]` 中 `actual` 指向的
benchmark 输出文件，由 perf-data 从 SPEC 运行目录复制到 raw run 目录。

不是所有 benchmark 都有这种文件。文件名由 profile 决定。

## 8. `data/index.parquet`

run 级索引。每个 `meta.json` 一行，当前 47 列。

生成命令：

```bash
perf-data index
```

数据来源：

```text
data/raw/**/meta.json
data/raw/**/stat.csv
```

`index.parquet` 是查询入口，不保存逐区间时间序列。

### 8.1 身份字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `run_id` | string | run 标识 |
| `experiment_key` | string | 实验键 |
| `machine` | string | 机器目录名 |
| `spec_config` | string | SPEC 编译配置 |
| `benchmark` | string | benchmark |
| `suite` | string | SPEC 套件 |
| `size` | string | 输入规模 |
| `tune` | string | `base` 或 `peak` |
| `workload_kind` | string | `rate` 或 `speed` |
| `workload_parallel` | string | `single` 或 `multi` |
| `workload_class` | string | `rate_single`、`rate_multi`、`speed_single`、`speed_multi` |
| `copies` | integer | SPECrate 进程数 |
| `threads` | integer | SPECspeed 线程数 |
| `affinity` | string | CPU 列表，逗号连接 |
| `profile` | string | profile |
| `event_group` | string | 事件组 |
| `batch_id` | string | 批次 ID，旧 run 为 `legacy` |
| `repeat` | integer | 重复序号 |

### 8.2 状态和时间字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `status` | string | `valid`、`warn`、`invalid` |
| `quality_flags` | string | 质量标记，分号连接 |
| `enabled_min_pct` | number 或 null | 最小 `enabled_pct` |
| `start_utc` | string | 开始时间 |
| `end_utc` | string | 结束时间 |
| `duration_s` | number 或 null | 墙钟时长，秒 |

### 8.3 特征字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `cycles` | number 或 null | `cpu_core/cycles` 总和 |
| `instructions` | number 或 null | `cpu_core/instructions` 总和 |
| `ipc` | number 或 null | `instructions / cycles` |
| `branches` | number 或 null | 分支总数 |
| `branch_misses` | number 或 null | 分支误预测数 |
| `branch_miss_rate` | number 或 null | `branch_misses / branches` |
| `l1_loads` | number 或 null | L1 load 数 |
| `l1_misses` | number 或 null | L1 load miss 数 |
| `l1_miss_rate` | number 或 null | `l1_misses / l1_loads` |
| `llc_loads` | number 或 null | LLC load 数 |
| `llc_misses` | number 或 null | LLC load miss 数 |
| `llc_miss_rate` | number 或 null | `llc_misses / llc_loads` |
| `cache_references` | number 或 null | 通用 cache reference |
| `cache_misses` | number 或 null | 通用 cache miss |
| `cache_miss_rate` | number 或 null | `cache_misses / cache_references` |
| `cycles_per_s` | number 或 null | `cycles / duration_s` |
| `intervals` | integer | `stat.csv` 中不同时间戳的数量 |

特征未出现在当前事件组时为空。

事件名按叶子名匹配，不依赖 PMU 前缀。`cpu_core/cycles/u` 和
`cpu_atom/cycles/` 都归一为 `cycles`，因此 P 核和 E 核共用同一套特征列。

例如：

```text
base 事件组   → ipc、branch_* 有值，l1_*、llc_* 为空
cache 事件组  → l1_*、llc_* 有值，ipc、branch_* 为空
```

### 8.4 环境字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `perf_version` | string 或 null | perf 版本 |
| `kernel_version` | string 或 null | 内核版本 |
| `governor` | string 或 null | 运行时 governor |
| `turbo` | string 或 null | `on`、`off` 或 null |
| `smt` | string 或 null | `on`、`off` 或 null |

### 8.5 溯源字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `raw_path` | string | raw run 目录相对仓库根的路径 |

## 9. `data/summary.parquet`

批次内重复 run 的统计汇总。当前 33 列。

生成命令：

```bash
perf-data summary
```

分组键：

```text
machine
spec_config
benchmark
size
tune
workload_kind
workload_parallel
workload_class
copies
threads
affinity
profile
event_group
batch_id
```

一行代表同一批次、同一配置、同一负载形态下的一组重复 run。

### 9.1 维度字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `machine` | string | 机器 |
| `spec_config` | string | SPEC 编译配置 |
| `benchmark` | string | benchmark |
| `size` | string | 输入规模 |
| `tune` | string | `base` 或 `peak` |
| `workload_kind` | string | `rate` 或 `speed` |
| `workload_parallel` | string | `single` 或 `multi` |
| `workload_class` | string | 四类之一 |
| `copies` | integer | SPECrate 进程数 |
| `threads` | integer | SPECspeed 线程数 |
| `affinity` | string | 该组 run 实际使用 CPU 的并集，逗号连接；并行批次为核心池 |
| `profile` | string | profile |
| `event_group` | string | 事件组 |
| `batch_id` | string | 批次 |

### 9.2 计数字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `runs` | integer | 该组总 run 数 |
| `valid_runs` | integer | `status == "valid"` 的数量 |
| `invalid_runs` | integer | `status == "invalid"` 的数量 |

注意：

```text
runs = valid_runs + invalid_runs + warn_runs
```

`warn` run 只计入 `runs`，不计入 `valid_runs` 或 `invalid_runs`。

### 9.3 统计字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `mean_ipc` | number 或 null | IPC 均值 |
| `std_ipc` | number 或 null | IPC 样本标准差 |
| `var_ipc` | number 或 null | IPC 样本方差 |
| `mean_branch_miss_rate` | number 或 null | 分支误预测率均值 |
| `std_branch_miss_rate` | number 或 null | 分支误预测率标准差 |
| `var_branch_miss_rate` | number 或 null | 分支误预测率方差 |
| `mean_l1_miss_rate` | number 或 null | L1 miss rate 均值 |
| `std_l1_miss_rate` | number 或 null | L1 miss rate 标准差 |
| `var_l1_miss_rate` | number 或 null | L1 miss rate 方差 |
| `mean_llc_miss_rate` | number 或 null | LLC miss rate 均值 |
| `std_llc_miss_rate` | number 或 null | LLC miss rate 标准差 |
| `var_llc_miss_rate` | number 或 null | LLC miss rate 方差 |
| `mean_duration_s` | number 或 null | 运行时间均值 |
| `std_duration_s` | number 或 null | 运行时间标准差 |
| `var_duration_s` | number 或 null | 运行时间方差 |

统计规则：

- 每个 run 先在 `stat.csv` 内按事件求和。
- 比率在每个 run 内计算，再对 run 级结果求统计量。
- 标准差和方差使用样本口径，`ddof=1`。
- 只有 1 个非空值时，`std` 和 `var` 为空。
- 空值不参与均值、标准差、方差计算。

### 9.4 质量字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `min_enabled_pct` | number 或 null | 该组所有 run 的最小 `enabled_pct` |

### 9.5 当前实现注意

`summary.parquet` 的均值、标准差和方差只用 `status == "valid"` 的 run。
`warn` 和 `invalid` run 只计入 `runs`、`valid_runs`、`invalid_runs`，不参与
统计。某组没有 valid run 时，统计列为空。

分组键包含 `tune`、`workload_*`、`copies`、`threads`、`batch_id`，不同负载
形态不会混合。`affinity` 不是分组键：并行批次的重复 run 落在核心池的不同
槽位，仍聚合为一组；该组的 `affinity` 列是各 run 实际 CPU 的并集。

## 10. 重建关系

```text
data/raw/**/meta.json
data/raw/**/stat.csv
        ↓ perf-data index
data/index.parquet
        ↓ perf-data summary
data/summary.parquet
```

`summary` 直接重新扫描 raw，不读取旧 `index.parquet`。

删除 raw run 后，重新运行：

```bash
perf-data index
perf-data summary
```

两个 parquet 会按当前磁盘内容全量重建。只删除 `stat.csv` 而保留
`meta.json` 时，该 run 仍会进入索引，但特征为空。

## 11. 版本和兼容性

| 文件 | schema_version |
|---|---|
| `meta.json` | 当前 `2` |
| `meta.workload` | 当前 `2` |
| `meta.machine` | 当前 `2` |
| `stat.csv` | 当前 `2`，旧文件为 `1` |
| `system.csv` | 当前 `2`，旧文件为 `1` |
| `stat.perf.csv` | perf 原始格式，无 schema_version |
| `index.parquet` | 无列，schema 见 `schemas/index.schema.json` |
| `summary.parquet` | 无列，schema 见 `schemas/summary.schema.json` |
| `static.toml` | 当前 `1` |

旧 run 可能保持旧字段，例如 `machine.p_cores`、`machine.e_cores`，以及
`run.copies`、`run.threads`。新代码读取旧 `meta.json` 做索引时，按实际字段
尽力推导 workload；需要完整一致性时重新采集。

## 12. `static.toml`

`data/raw/<machine>/static.toml` 是机器级静态硬件快照，不属于任何 run，
不包含内核时间序列，也不参与采集决策。由 `detect-machine --static` 显式
生成，或由首次 `collect` 自动补齐；`--dry-run` 不写。

顶层字段：

```text
schema_version, machine_id, hostname, cpu_model, fingerprint
```

| 段 | 字段 |
|---|---|
| `[platform]` | `architecture`、`sys_vendor`、`product_name`、`board_name`、`bios_version`、`bios_date` |
| `[cpu]` | `vendor`、`model_name`、`family`、`model_id`、`stepping`、`microcode`、`flags`、`logical_cpus`、`physical_cores`、`sockets`、`threads_per_core`、`min_mhz`、`max_mhz` |
| `[[cpu.cores]]` | `package_id`、`core_id`、`cpus` |
| `[[caches]]` | `level`、`type`、`size_kib`、`ways`、`line_bytes`、`shared_cpu_list`、`instances` |
| `[memory]` | `total_kib`、`swap_total_kib`、`hugepages_total`、`hugepage_kib`、`channels`、`theoretical_bandwidth_mbps` |
| `[[memory.numa]]` | `node`、`total_kib`、`cpus`、`distance` |
| `[dmi]` | `available`、`reason` |
| `[[dmi.dimms]]` | `locator`、`bank_locator`、`type`、`type_detail`、`form_factor`、`size_kib`、`speed_mts`、`configured_speed_mts`、`manufacturer`、`part_number`、`rank`、`data_width_bits`、`total_width_bits`、`technology` |

`[dmi]` 只在 `--dmi` 时读取。通道数优先从已安装 DIMM 的 `Bank Locator`
推断，例如 `P0 CHANNEL B`；推断不到时才使用 `--memory-channels`。
`theoretical_bandwidth_mbps` 为每个已用通道的 `速率 MT/s × 8` 之和。
