# 数据 schema

所有文件带 `schema_version`。schema 变更必须升级版本。

## 文件

- `meta.schema.json`：每个 run 的 `meta.json`。
- `stat.schema.json`：`stat.csv`，长表，每行一个事件、一个时间区间。
- `system.schema.json`：`system.csv`，长表，每行一个系统指标、一个采样点。
  可选产物，仅 `collect --with-system` 时生成。
- `index.schema.json`：`data/index.parquet`，每行一个 run，含汇总特征。
- `summary.schema.json`：`data/summary.parquet`，每批重复的统计汇总。

## stat.csv

`stat.csv` 由 `perf stat -x, -o stat.perf.csv` 的原始输出归一化得到，
保留原始 `stat.perf.csv` 便于排查。

列：

```text
schema_version, run_id, timestamp_mono_ns, event, value, unit,
cpu, pid, tid, enabled_ns, running_ns, enabled_pct
```

`value` 为空表示该事件未被计数。`timestamp_mono_ns` 由
run 的 `start_mono_ns` 加上 perf 区间时间得到。

## system.csv

```text
schema_version, timestamp_mono_ns, metric, value, unit
```

不可用的指标写空值，并在 `meta.json` 的 `quality_flags` 中记录。

## meta.json

必填字段见 `meta.schema.json`。核心分组：

- `machine`：硬件和拓扑。
- `software`：内核、perf、governor、turbo、SMT。
- `spec`：SPEC 版本、配置、编译器、benchmark、size、tune。
- `run`：copies、affinity、repeat、timeout、system_sample。
- `perf`：事件组、事件列表、采样间隔、`enabled_min_pct`。
- `timing`：UTC 和 monotonic 时间。
- `validation`：退出码、超时、输出匹配、质量标志。
- `hashes`：二进制、输入、配置、事件组、profile 哈希。
- `command`：argv 和工作目录。
