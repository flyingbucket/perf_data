# SPEC CPU2017 指令块数据

## 准备与采集

在采集机上用对应的配置运行 `perf-data build`、`perf-data prepare`。指定的 profile 决定输入规模、tune、单副本或单线程工作负载、CPU 和超时。下面的批处理入口包含 build 和 prepare；已有可执行文件可加 `--skip-build`。

```bash
# Magi 补采，每台机器在本机执行对应脚本。每台 5 个 ref，按清单为 18 个 invocation。
bash scripts/collect_ref_unique_magi_tp.sh --with-correctness
bash scripts/collect_ref_unique_magi_desktop.sh --with-correctness

# 一台机器的完整 24 程序清单，分别解析三个 size 的命令。
for size in test train ref; do
    bash scripts/collect_unique_spec.sh --size "$size" --with-correctness
done
```

直接使用 `perf-data collect` 默认执行准备目录的 `compare.cmd` 对实测输出进行 SPEC 校验。批量脚本沿用可选的 `--with-correctness`；跳过时报告记为 `skipped`。使用 `--dry-run` 从现有准备目录打印命令、重定向、CPU、事件组、频率标签和目标目录。使用 `--check-complete` 可通过退出码检查已有结果。每个 repeat 内完整的组可复用；恢复不完整的组时会按顺序重放已有子命令以生成依赖文件。使用 `--force` 会在新目录中保存一轮测量。

每台机器的 `machines/<machine>/instruction.toml` 按 `machine.toml` 中的核心组名配置实验频率和事件组，参考两份 Magi 配置。采集记录实际绑核、PMU、cpufreq 策略以及编译配置和可执行文件的哈希。默认标签 TP P 核为 4.2 GHz，desktop 为 4.8 GHz。锁频由实验环境负责，覆盖标签使用 `--frequency-ghz`，批量脚本使用 `FREQUENCY_GHZ`。

## 计数和可用性

Linux `perf_event_open` 在被测程序 exec 时启用用户态退休指令 leader，以 10M 溢出触发同步组读。组固定在物理 CPU 上调度。退出时读取最后一段。fork 子任务继承同一组，原始记录保留 TID、累计组读数及 enabled/running；派生 CSV 对各任务求差，扣除已经交付的子任务计数。输出校验进程在采样结束后运行。

默认 `model` 组包含 branches、branch misses、L1D loads、L1D load misses 和 dTLB load misses，使用 Linux 通用硬件/缓存事件编码，并按核心组选择 PMU。硬件计数器不足时可在 TOML 中将五个通道拆为互不重叠的组，使用 `--affinity` 分配同一类型的不同物理核。每组独立按原始命令顺序运行。新机器需要先确认 PMU 支持这些事件及其语义；不支持的事件会导致采集失败并记录原因。

对齐遵循 PerfCount x86 的指令块索引。连续的小段累加到至少周期的 98%，保留末尾不足一块的计数。跨组只合并同次调用和 repeat 的同序号块。真实零值保留；空列、组间块数量不齐、采样丢失及无法连续调度的组均不能交付训练。短输入仍保存原始文件与区间表，可用性按 perf_pred 的 1024 个正指令量 bin 判断。

## 交付

- `data/instruction/<machine>/<core>/<GHz>/<config>/<bench>/<size>/<plan-id>/plan.json` 保存完整命令清单和采集条件。相邻目录有机器和静态硬件配置。
- `repeat-N/<group>/run-*/` 保存原始 PMU 读数、退出状态和校验结果。每个组的 `current.json` 指向当前尝试；`repeat-N/coverage.json` 给出每个 invocation 的完成情况、缺失原因、指令总数和派生 CSV 路径。
- `perf-data export-instructions --output NEW_DIR COVERAGE_JSON [...]` 将显式选定的测量发布为一个 size 的数据集。每个条件选一个 repeat。输出的 `curves/` 是 perf_pred 的扫描根，`machines/` 是硬件描述根。文件名中的 CPU 编号代表核心组，实测 CPU 见报告。只向扫描根写入可解码文件。
- `manifest.json` 记录零基 invocation 序号、size、测量范围、argv、输入与重定向。它列出本次导出包含的机器/核心组/频率方向和身份匹配的 pair 数。整段历史 Magi phase 与新 invocation 导出放在不同根目录。在 perf_pred 的训练配对端仍应读取语义身份；现有 phase 笛卡尔积会混入不匹配的调用。
