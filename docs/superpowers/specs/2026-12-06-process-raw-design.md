# raw → processed 整理脚本设计（短）

日期：2026-12-06
状态：已与用户确认

## 意图

把两台机器 `data/raw` 中 valid run 的 `stat.csv` 时间序列整理成简洁、扁平的
parquet 数据集，放入 `data/processed`，并输出 benchmark × 机器 × {ref, test}
的配对统计。脚本可重复运行，未来增量数据到达后重跑即可。

## 目标

- 每机器一个文件夹，benchmark 和 size 进文件名：
  `data/processed/<machine>/<benchmark>_<size>.parquet`。
- 数据本体保真：stat.csv 七列原样保留，事件名不归一化，数值不换算。
- 只收 `status=valid` 且 meta.json、stat.csv 齐全的 run。
- 同一 (machine, benchmark, size) 下 event_group 重复时，按
  (start_utc, run_id) 只保留最新一条 run；旧 run（含同组 repeats）整条丢弃。
- 排除 605.mcf_s（设计上不需要）。
- 配对报告 `data/processed/pairing.csv`：每 benchmark × 机器的 ref/test
  事件组数、pending 数（缺 meta 或缺 stat 的半成品目录）、是否配对。
  基准全集取两台机器 raw 目录的并集，缺失基准也列出。
- 幂等：全量重扫重写；清理机器目录中不再对应的旧 parquet。

## 非目标 / 反目标

- 不修改 `data/raw` 任何内容（只读）。
- 不做事件名归一化、不做特征/标签导出、不重建 index。
- 不保留同组重复 run（用户明确：505 多批 repeats 也只留最新十条）。

## 约束

- magi_tp 523.xalancbmk_r ref 是在跑半成品（目录无 meta.json），必须跳过
  并在配对表计为 pending，不得崩溃。
- 当前每机器只有一个 spec config（gcc16_native_base）。若同机器同基准同
  size 出现多个 config，报明确错误，不静默混合。
- stat.csv 有 v1 遗留格式（多 schema_version/run_id/cpu/pid/tid 列），
  读取时只取核心七列。

## 方案取舍

- A：独立脚本直接用 polars 读 CSV。简单，但要自己处理 v1/v2 与空值。
- B（选定）：逻辑放 `src/perf_data/processed.py`，复用已测试的
  `stat.read_stat_csv`（v1/v2、空值→null 已处理）；
  `scripts/process_raw.py` 做薄入口。符合仓库 src 模块 + 薄脚本惯例，
  可直接 pytest。

## 实现细节（决定）

- parquet 列：machine, spec_config, benchmark, size, run_id, event_group
  + timestamp_mono_ns, event, value, unit, enabled_ns, running_ns, enabled_pct。
- 行排序：run_id, timestamp_mono_ns, event；压缩 zstd。
- pending 定义：run 目录缺 meta.json、meta 解析失败、或缺 stat.csv。
  invalid run 不计 pending（已知坏数据，静默排除）。
- `data/processed/<machine>/` 目录归脚本管理，重跑时删除不在本次输出
  集合中的 parquet。
