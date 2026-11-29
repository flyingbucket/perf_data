# 06 实现方式

## 语言选择

编排层首版使用 Python：

- 配置解析、进程管理、超时、信号、元数据和索引都能直接实现。
- 与后续 pandas、polars、pyarrow、PyTorch 衔接成本最低。
- 采集期间 CLI 只等待子进程，CPU 占用可忽略，不会污染 benchmark 测量。
- 当前项目要求 Python 3.13+，自带 `tomllib`，不需要额外 TOML 解析依赖。

推荐依赖：

```text
typer           CLI
pydantic        配置和数据模型校验
polars/pyarrow  CSV/parquet 处理
pytest          测试
ruff            格式化和静态检查
```

满足以下条件时再迁移到 Rust：

- 需要单二进制部署到没有 Python 的 HPC 节点。
- 需要强类型、严格并发和长期稳定运行。
- runner 要作为正式工具分发，而不是实验脚本。

Rust 推荐依赖：

```text
clap, serde + toml, polars/arrow, anyhow, signal-hook
```

C/C++ 不用于编排。只有出现 perf CLI 无法表达、且开销敏感的自定义采集需求时，
才考虑写一个窄接口的 C/Rust 采集器。

Bash 只保留极薄的开发辅助，例如环境检查；不承载配置解析、采集控制、校验和索引逻辑。
不使用“每个 benchmark 一个 shell 脚本”的方式。

## CLI 代码结构

```text
pyproject.toml
src/perf_data/
├── __init__.py
├── cli.py            # 子命令，入口 perf-data
├── config.py         # machine/events/profiles 模型
├── spec.py           # runcpu、specinvoke 封装
├── collect.py        # perf stat、系统采样、绑核
├── validate.py       # 输出和采样质量校验
├── meta.py           # meta.json
├── index.py          # index.parquet
└── export.py         # features/labels
tests/
```

外部命令统一通过参数数组启动，不拼接 shell 字符串。stdout、stderr、退出码分别捕获。

## perf 集成边界

- 采集层通过 perf CLI 工作：`perf stat -x, -o`。
- 不解析 perf 的人类可读输出，只解析 CSV。
- 不直接链接 perf 内部库。perf 没有稳定、可安装的 `libperf`；
  源码树中的 `tools/lib/perf` 不保证 API/ABI 稳定。
- `libpfm4` 只负责事件编码，不负责分组、调度、缩放和落盘。
- `libbpf` 面向 eBPF，不替代硬件计数器采集。
- 直接使用 `perf_event_open` 可行，但需要自行处理事件组、多路复用、
  混合 PMU、read format、采样 ring buffer 和 `perf.data` 兼容性。
  首版不采用。

`perf record` 只作为人工诊断工具，不进入 runner 主路径和数据 schema。

后续如需自定义采集后端，保持 `perf stat` 路径作为参考实现，
新后端输出必须满足同一套数据 schema，便于交叉验证。

## perf stat 调用约定

```text
perf stat -I <interval_ms> -x, -o <stat.csv> \
  -e cpu_core/cycles/,cpu_core/instructions/,... \
  -- <benchmark argv>
```

规则：

- 每个事件组一次调用。
- 事件组内事件数由 runner 校验。
- `perf stat` 的错误和 warning 单独写入 `run.log`，不混入 CSV。
- benchmark 的 stdout/stderr 分别写入 `bench.stdout`、`bench.stderr`。
- 需要 `root` 的事件在 profile 中标记，preflight 阶段检查权限。
- 不静默降低权限要求，也不自动修改 `perf_event_paranoid`。

## 配置和校验

- 所有 TOML 使用 pydantic 模型校验，未知字段报错。
- 路径统一解析为绝对路径。
- 配置加载后计算哈希，写入 `meta.json`。
- 事件组容量按机器 PMU 计数器数量校验。
- affinity、copies、size、tune 的合法性在运行前检查。
- 禁止覆盖已有 run 目录。

## 测试

- 配置解析和校验的单元测试。
- `specinvoke -n` 输出解析的单元测试。
- CSV 解析和 meta 生成的单元测试。
- 用短 benchmark 或 mock perf 做集成测试。
- 真实采集测试只在本机、小规模、明确标记的测试 profile 下运行。
