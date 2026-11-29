# 07 阶段计划

## 阶段 0：骨架

状态：已完成（2026-11-29）。`505.mcf_r` 的 `base`、`cache` 各有 1 个 valid run。

内容：

- 建立 `machines/magi_tp/machine.toml`、SPEC 配置目录、事件组和 profile。
- 建立 `schemas/`，定义 `meta.json`、计数 CSV、系统 CSV、index parquet。
- 实现 `perf-data` 的 `build`、`prepare`、`collect`、`validate`、`index` 子命令骨架。
- 固化 `505.mcf_r` 的 build、runsetup、specinvoke 解析。

验收：

- `perf-data build` 能生成 `mcf_r_base.mytest-m64`。
- `perf-data prepare` 能输出真实 argv 和工作目录。
- `perf-data collect` 能生成符合 schema 的 run 目录。
- 编译失败、运行失败、校验失败都有明确错误信息。

阶段 0 限制：

- 每次采集只支持一个 benchmark 命令，即单副本。
- 多副本 profile 已定义，但 `collect` 会拒绝运行。
- 系统采样已包含 CPU、内存、load、频率、温度、RAPL。

## 阶段 1：单核基线

状态：已完成（2026-11-29）。批次 `20261129T130926Z` 的 `base`、`cache`
各 3 次重复全部 valid，`enabled_pct=100`。汇总结果写入 `data/summary.parquet`。

内容：

- `505.mcf_r` + `test` + 单 P 核，3 次重复。
- 事件组：`base`、`cache`。
- 每个事件组单独执行，`perf stat -I 100` 时间序列。
- 汇总每个事件的 `enabled_pct`。
- 完成 SPEC 输出校验、元数据、索引。

验收：

- 3 次重复、2 个事件组全部 valid。
- 能查询每个 run 的 IPC、cache miss rate、分支误预测率、运行时间。
- 3 次重复的均值和方差有记录，异常 run 可定位原因。
- `data/index.parquet` 能按 benchmark、profile、事件组过滤。

## 阶段 2：事件覆盖与 E 核

内容：

- 增加 `tlb`、`topdown`、`system` 事件组。
- 增加 E 核 profile，与 P 核使用相同 benchmark 和数据规模。
- 验证多路复用比例，超过阈值的 run 标记为 warn 或 invalid。
- 不采集 `perf record`；热点和调用栈分析不属于本项目范围。

验收：

- P 核和 E 核数据分开存储、分开索引。
- 每个事件组的多路复用比例可查询。
- 相同 profile 的重复 run 可计算均值和标准差。
- 能解释哪些事件在目标 PMU 上不可用或需要 root。

## 阶段 3：规模扩展与系统负载

内容：

- 从 `test` 扩展到 `train`，按需使用 `ref`。
- 增加整机多副本 profile。
- 同步采集 `/proc/stat`、`/proc/meminfo`、`vmstat`、频率、温度、RAPL、IMC。
- 记录 governor、turbo、SMT、实际频率和背景负载摘要。

验收：

- 单核与整机数据在索引中可区分，不会误混。
- 每个 run 都有对齐的系统时间序列。
- 能复现一次完整采集，元数据足以重建命令。
- 长 run 有超时、分片和磁盘空间保护策略。

## 阶段 4：数据集与基线

内容：

- `perf-data export` 生成 `features.parquet`、`labels.parquet`。
- 定义聚合特征和时间区间特征。
- 建立按 benchmark、机器、配置分组的训练/验证划分。
- 跑一个基线模型，验证数据可用性。

验收：

- 数据集版本、源 run 列表、转换脚本版本可追溯。
- 训练集、验证集、测试集没有 run 级泄漏。
- 跨事件组特征明确标记为非同时采集。
- 基线结果可重复。

## 里程碑

- M0：单机单 benchmark 全链路可运行。
- M1：单核 P/E 对照数据可查询。
- M2：多 benchmark、多规模数据可扩展采集。
- M3：可生成带版本的数据集和基线结果。
