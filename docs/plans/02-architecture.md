# 02 总体架构

## 分层

系统分为四层，每层职责固定。

### 1. SPEC 层

- `runcpu --action=build` 编译目标 benchmark。
- `runcpu --action=runsetup` 准备 run 目录，不运行。
- `specinvoke -n` 输出真实 argv 和工作目录。
- SPEC 只作为负载来源，不负责数据采集。

不直接在 `runcpu` 外层套 perf。`runcpu` 会 fork、重定向、校验输出和汇总结果，
直接采集会混入 harness 自身负载，得到的不是 benchmark 本体数据。

### 2. 编排层

统一 CLI（`perf-data`）负责：

- 解析 `machine.toml`、SPEC 配置、事件组和 profile。
- 生成运行计划，检查 CPU、PMU、权限、文件是否存在。
- 控制 CPU 亲和性、governor、turbo、超时、重复次数。
- 启动 `perf stat` 和系统采样器。
- 收集退出码、stdout、stderr、SPEC 校验结果。
- 生成 `meta.json`，更新索引。
- 生成 parquet 特征和标签。

### 3. 采集层

- `perf stat` 负责硬件计数器。
- 系统采样器读取 `/proc`、sysfs、hwmon。
- 两者使用同一时钟源，时间戳同时记录 UTC 和 `CLOCK_MONOTONIC_RAW`。
- 数据集采集不使用 `perf record`。

### 4. 数据层

- `data/raw` 只写一次，不修改。
- `data/processed` 可重建。
- `data/index.parquet` 是查询入口。
- 所有 schema 带 `schema_version`。

## 数据流

```text
machine.toml + spec/*.cfg + events/*.toml + profiles/*.toml
        │
        ▼
perf-data build      → runcpu --action=build → exe
        │
        ▼
perf-data prepare    → runcpu --action=runsetup → specinvoke -n 得到 argv
        │
        ▼
perf-data collect    → 绑核 + perf stat + 系统采样
        │
        ▼
perf-data validate   → 退出码、SPEC 输出、采样质量、亲和性检查
        │
        ▼
data/raw/<machine>/<spec_config>/<bench>/<size>/<run_id>/
        │
        ├── perf-data index  → data/index.parquet
        └── perf-data export → data/processed/<dataset_version>/*.parquet
```

## 设计约束

- 一个 run 对应一个目录，目录创建后不再覆盖；重复实验生成新的 `run_id`。
- 所有配置进入哈希，哈希变化视为不同实验。
- 采集参数、运行参数、硬件状态必须和原始数据一起落盘。
- 任一环节失败，run 标记为 invalid，保留现场，不删除。
- 采集前必须有一次无 perf 的正确性运行，或复用已有 run 的校验结果。
- 同一物理核上不允许并发两个采集任务；并发只允许发生在不同核或不同机器。
- 事件组容量、affinity 合法性、profile 引用关系由 perf-data 校验，不靠人工记忆。

## 失败处理

- 编译失败：不生成 run，记录编译日志。
- 运行超时：先 SIGTERM，再 SIGKILL，标记 invalid。
- SPEC 输出不匹配：标记 invalid，保留 `bench.stdout`、`bench.stderr`、`specdiff.txt`。
- 采样质量不足：标记 warn 或 invalid，记录 `enabled_pct`、丢失样本数。
- 元数据写入失败：run 视为不完整，不进入索引。
