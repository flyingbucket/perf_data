# 05 数据模型

## 原始计数数据

每个 run 保留 `stat.perf.csv`，即 `perf stat -I -x, -o` 的原始输出，
用于复核 perf 行为和重建派生数据。

每个 run 一个 `stat.csv`，由 `stat.perf.csv` 结构化转换而来，长表，
一个事件一行：

```text
schema_version, run_id, timestamp_mono_ns, event, value, unit,
cpu, pid, tid, enabled_ns, running_ns, enabled_pct
```

字段：

- `schema_version`：数据 schema 版本。
- `run_id`：本次执行标识。
- `timestamp_mono_ns`：`CLOCK_MONOTONIC_RAW` 时间戳，纳秒。
- `event`：perf 事件全名，例如 `cpu_core/cycles/u`。
- `value`：区间计数值。
- `unit`：单位，通常为空或 `count`。
- `cpu`、`pid`、`tid`：归属信息；按进程采集时可为空。
- `enabled_ns`、`running_ns`：事件启用时间和实际计数时间。
- `enabled_pct`：`running / enabled` 的百分比。

绝对时间由 `meta.json` 中的 `start_utc`、`end_utc` 和
`start_mono_ns` 换算，不在每行重复存储。

## 系统背景负载

每个 run 一个 `system.csv`：

```text
schema_version, timestamp_mono_ns, metric, value, unit
```

至少包括：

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

采集频率默认 100 ms，与 `perf stat -I` 对齐。无法访问的指标不写 0，
写 `null` 或在 `meta.json` 中标记为 unavailable。

## static.toml

每台机器一个 `data/raw/<machine>/static.toml`，保存不随时间变化的硬件画像。
它不是 run 数据，不进入数据集，也不包含 `system.csv` 的采样列。

```text
schema_version, machine_id, hostname, cpu_model, fingerprint

[platform]
architecture, sys_vendor, product_name, board_name, bios_version, bios_date

[cpu]
vendor, model_name, family, model_id, stepping, microcode, flags,
logical_cpus, physical_cores, sockets, threads_per_core, min_mhz, max_mhz

[[cpu.cores]]
package_id, core_id, cpus

[[caches]]
level, type, size_kib, ways, line_bytes, shared_cpu_list, instances

[memory]
total_kib, swap_total_kib, hugepages_total, hugepage_kib,
channels, theoretical_bandwidth_mbps

[[memory.numa]]
node, total_kib, cpus, distance

[dmi]
available, reason

[[dmi.dimms]]
size_kib, form_factor, locator, bank_locator, type, type_detail,
speed_mts, configured_speed_mts, manufacturer, part_number, rank,
data_width_bits, total_width_bits, technology
```

`collect` 在首次真实运行前确保文件存在，`fingerprint` 变化时重写。
`detect-machine --static` 可显式生成。DIMM 明细只在 `--dmi` 时读取。
`dmidecode` 先以当前用户执行；权限不足时自动用 `sudo` 重试，可能提示
输入密码。通道数优先从 DMI 的 `Bank Locator` 推断，例如 `P0 CHANNEL B`；
无法推断时才使用 `--memory-channels`。理论带宽为每个已用通道的
`速率 MT/s × 8` 之和。

## meta.json

每个 run 一个 `meta.json`，至少包含：

```text
schema_version
run_id
experiment_key
status
quality_flags

machine:
  machine_id, hostname, cpu_model, fingerprint,
  core_groups, numa_nodes, cache_sizes

software:
  kernel_version, perf_version, perf_event_paranoid,
  governor, turbo, smt

spec:
  suite, version, config_name, label,
  compiler, compiler_version, flags,
  benchmark, size, tune

run:
  copies, threads, affinity, timeout_s, repeat

perf:
  event_group, event_group_hash, events, interval_ms,
  enabled_min_pct

timing:
  start_utc, end_utc, duration_s,
  start_mono_ns, end_mono_ns

validation:
  exit_code, timed_out, output_match, specdiff_path,
  actual_cpus, cpu_migrations

hashes:
  binary_sha256, input_sha256, spec_config_sha256,
  event_group_sha256, profile_sha256

command:
  argv, cwd, env_subset

notes
```

`experiment_key` 由
`machine + spec_config + benchmark + size + profile + batch_id + repeat`
组成，用于关联同一批次、同一重复序号下不同事件组的 run。

`run.batch_id` 记录 `collect` 调用时间，同一批重复共享一个值。

## 索引

`data/index.parquet` 至少包含：

```text
run_id, experiment_key, machine, spec_config, benchmark, suite,
size, tune, copies, affinity, profile, event_group, batch_id, repeat,
status, quality_flags, enabled_min_pct,
start_utc, end_utc, duration_s,
cycles, instructions, ipc, branches, branch_misses, branch_miss_rate,
l1_loads, l1_misses, l1_miss_rate,
llc_loads, llc_misses, llc_miss_rate,
cache_references, cache_misses, cache_miss_rate,
cycles_per_s, intervals,
perf_version, kernel_version, governor, turbo, smt, raw_path
```

索引从 `meta.json`、校验结果和 `stat.csv` 生成。用户计数器求和，比率在同一
事件组内计算。

## 重复汇总

`data/summary.parquet` 按
`machine + spec_config + benchmark + size + profile + event_group + batch_id`
分组，对同一批次的重复 run 计算：

- `runs`、`valid_runs`、`invalid_runs`。
- IPC、分支误预测率、L1 miss rate、LLC miss rate 的均值、标准差和方差。
- 运行时间的均值、标准差和方差。
- `enabled_pct` 的最小值。

标准差使用样本标准差（`ddof=1`）。单次重复的标准差为空。
汇总数据可重建，不替代 raw。

## 特征

`features.parquet` 分两种粒度：

- 每个 run 一行：
  - 总 cycles、instructions、IPC。
  - cache reference/miss、L1/L2/LLC 分层指标。
  - 分支数、分支误预测率。
  - TLB 命中/缺失。
  - 内存带宽、能耗。
  - 运行时间、有效频率。
- 每个时间区间一行：
  - 键为 `run_id + timestamp_mono_ns`。
  - 用于时间序列模型。

跨事件组聚合时，以 `experiment_key` 为键，并增加：

```text
simultaneous = false
source_run_ids = [...]
```

明确标记这些特征来自不同执行，不能当作同一时刻的联合观测。

## 标签

`labels.parquet` 与 run 或 experiment 对齐，至少包含：

- 运行时间。
- IPC。
- 是否受带宽限制。
- 瓶颈类别。
- 迁移目标机器的运行时间，如果已知。

派生标签的计算逻辑必须版本化，并记录输入 run 列表。

## 版本化

- 每种文件都带 `schema_version`。
- `dataset_version` 标识一次导出，记录源 run、转换脚本版本和时间。
- schema 变更必须升级版本，不兼容变更不能静默覆盖。
- raw 数据永远不重写；修正只能生成新的 run 或新的 dataset version。
