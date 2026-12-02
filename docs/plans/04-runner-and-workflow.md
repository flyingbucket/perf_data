# 04 Runner 与运行流程

## 统一 CLI

替代“每个 benchmark 一个脚本”：

```text
perf-data build    --machine magi_tp --config gcc16_native_base \
                   --bench 505.mcf_r --size test

perf-data prepare  --machine magi_tp --config gcc16_native_base \
                   --bench 505.mcf_r --size test

perf-data collect  --machine magi_tp --profile rate_single_p \
                   --bench 505.mcf_r --repeat 3

perf-data validate --run-id 20261129T194016Z_rate_single_p_base_r01
perf-data index
perf-data summary
perf-data list     --benchmark 505.mcf_r --group base
perf-data export   --dataset-version v001
```

`collect` 可以增加可选参数：

```text
--group base,cache     # 只采指定事件组
--dry-run              # 只打印计划和命令
--keep-going           # 单个 run 失败后继续
```

## 职责

- `build`：调用 `runcpu --action=build`，记录编译日志、exe 路径、二进制哈希。
- `prepare`：调用 `runcpu --action=runsetup`，解析 `specinvoke -n`，
  保存 argv、工作目录、输入输出文件。
- `collect`：创建 run，固定环境，按事件组执行 `perf stat`，
  同步采集系统负载，最后写 `meta.json`。
- `validate`：检查退出码、SPEC 输出、超时、`enabled_pct`、CPU 亲和性、
  governor/turbo 是否符合 profile。
- `index`：扫描 `data/raw`，只读 `meta.json` 和校验结果，生成
  `data/index.parquet`。
- `export`：从 raw 生成 `features.parquet`、`labels.parquet`，
  并记录源 run 列表和转换脚本版本。

## run 的定义

一个 run 是**一次 benchmark 执行 + 一个事件组**。

原因：

- 组内事件数不超过 PMU 可用计数器数量，避免组内多路复用。
- 每个 run 的计数是独立、干净的一次执行。
- 不同事件组来自不同执行，不保证逐时刻对齐。

`run_id` 包含批次、事件组和重复序号：

```text
<batch_id>_<profile>_<event_group>_r<repeat>
20261129T130926Z_rate_single_p_base_r01
```

`batch_id` 是一次 `collect` 调用的 UTC 时间戳。同一次调用的所有重复共享
`batch_id`，用于在汇总时区分不同批次。

需要联合多个事件组时，使用相同的
`machine + spec_config + benchmark + size + profile + repeat`
作为实验键。跨事件组的聚合特征可以合并，但必须标记“非同时采集”。

## 采集生命周期

1. **preflight**
   - 检查 machine、SPEC 配置、事件组、profile 是否存在。
   - 检查 benchmark 是否已编译，run 目录是否已准备。
   - 检查 `perf` 可用、事件可打开、权限足够。
   - 检查 affinity 合法，P/E 核与 PMU 匹配。
   - 检查 governor、turbo、SMT 状态，按 profile 调整或拒绝运行。
2. **正确性运行**
   - 不带 perf 运行一次，或用已有 run 的校验结果。
   - 用 `specdiff` 或与参考输出比较。
   - 结果写入 `data/prepared/<machine>/<config>/<bench>/<size>/correctness.json`。
   - 失败则停止该 benchmark 的采集。
3. **采集**
   - 对每个 repeat、每个事件组创建新的 run 目录。
   - 固定 CPU 亲和性，启动 `perf stat -I`。
   - 同步启动系统采样器。
   - 记录退出码、stdout、stderr、开始/结束时间。
4. **校验**
   - 执行校验规则，写入 `status` 和 `quality_flags`。
5. **落盘**
   - 写 `meta.json`、CSV、日志。
   - 更新索引。
6. **失败处理**
   - 保留现场，标记 invalid。
   - 不自动删除目录。
   - 默认停止后续重复；`--keep-going` 可继续。

## 运行规则

- 采集前必须有一次无 perf 的正确性运行，或复用已有 run 的校验结果。
- 每个事件组单独一次执行，保证组内不超计数器容量。
- 同一物理核上不允许并发两个采集任务；并发只允许发生在不同核或不同机器。
- 子进程统一设超时，超时后先 SIGTERM，再 SIGKILL，并标记 invalid。
- 所有时间戳同时记录 UTC 时间和 `CLOCK_MONOTONIC_RAW`，便于跨数据源对齐。
- 运行期间记录实际 governor、turbo、频率、温度和背景负载。
- 任何配置变化都必须产生新的配置哈希；哈希不同不合并数据。

## 校验规则

状态：

- `valid`：全部检查通过，可进入数据集。
- `warn`：数据可用，但存在质量提示，例如多路复用比例偏高。
- `invalid`：输出错误、超时、权限失败、事件缺失、绑核错误，不进入训练集。

默认检查：

- 退出码为 0。
- SPEC 输出与参考一致。
- 未超时。
- 进程实际运行的 CPU 在 profile 允许的集合内。
- 单核 run 的 `cpu-migrations` 为 0。
- 所有预期事件都出现，且没有 `<not counted>`。
- `enabled_pct` 最低值：
  - `>= 99`：valid。
  - `90 - 99`：warn。
  - `< 90`：invalid。
- `task-clock` 与 wall time 的偏差在合理范围内。
- `meta.json` 必填字段完整。
- governor、turbo、SMT 与 profile 要求一致。

阈值写在 profile 或全局默认配置中，不硬编码在代码里。

## 并发

- 首版默认串行执行。
- 不同物理核的 run 可以并行，但必须显式开启，并记录并发配置。
- 同一物理核的超线程兄弟不允许同时跑采集任务。
- 不同机器可以独立并行。
- 并发运行必须避免共享资源干扰，例如内存带宽、LLC、磁盘写入。
