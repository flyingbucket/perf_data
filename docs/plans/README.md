# 计划与设计文档

项目概览、快速开始和使用说明见 [README.md](../../README.md)。
详细设计按主题拆分在 `docs/plans/`。

## 文档

- [01 目标与范围](01-goals-and-scope.md)
  - 背景、设计目标、采集范围、成功标准、非目标、术语。
- [02 总体架构](02-architecture.md)
  - 四层架构、数据流、设计约束。
- [03 目录与配置](03-layout-and-config.md)
  - 仓库结构、数据目录、SPEC 配置原则、machine/static/events/profiles 模型。
- [04 Runner 与运行流程](04-runner-and-workflow.md)
  - CLI 子命令、职责、运行规则、校验规则、采集生命周期。
- [05 数据模型](05-data-model.md)
  - static.toml、原始 CSV、系统指标、meta.json、index、features、labels、版本化。
- [06 实现方式](06-implementation.md)
  - 语言选择、依赖、perf 集成边界、不直接链接 libperf 的原因。
- [07 阶段计划](07-roadmap.md)
  - 阶段 0 到阶段 4、每阶段内容与验收条件。
- [08 风险与约束](08-risks.md)
  - 混合架构、频率、SMT、权限、许可证、数据分组等。
- [2026-12-02 静态硬件快照](2026-12-02-static-hardware-snapshot.md)
  - `static.toml` 的实施计划、字段和验收步骤。

## 关键决策

- 一个 run 一个目录，`data/raw` 不可变。
- 统一 `perf-data` CLI，替代每 benchmark 一个 bash 脚本。
- `machine.toml` 只保存采集决策需要的身份和拓扑；详细硬件画像写入
  `data/raw/<machine>/static.toml`。
- 静态快照不包含内核时间序列。DMI 只用于内存条明细，可能触发 sudo。
- SPEC 只负责编译和准备运行目录，benchmark 本体按 `specinvoke` 的 argv 直接执行。
- 数据集只使用 `perf stat`，`perf record` 仅用于人工诊断。
- 事件按组多轮采集，记录 `enabled_pct`。
- 所有 run 必须校验输出、退出码、超时、绑核和采样质量。
- 数据目录和字段由 schema 固定，不依赖脚本内部约定。
- 编排层首版用 Python，必要时迁移到 Rust。

## 当前阶段

阶段 0 和阶段 1 已完成（2026-11-29）。

阶段 0 实现 `perf-data` 的 `build`、`prepare`、`collect`、`validate`、`index`、
机器配置和 schema。阶段 1 完成单 P 核 3 次重复，`base`、`cache` 全部 valid，
并增加 run 级特征、`summary` 和 `list` 查询。

2026-12-02 增加 `detect-machine --static`、`static.toml` 静态硬件快照和
可选 DMI 内存条探测。下一步进入阶段 2：事件覆盖与 E 核。
