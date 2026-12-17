# perf-data 子命令

当前 SPEC 指令块入口为 `perf-data collect` 和 `perf-data export-instructions`，见[指令采集说明](instruction-collection.md)。下文中的 `collect-stat` 用于历史墙钟数据。


统一入口：

```bash
uv run perf-data <command> [options]
```

如果项目已安装为可执行命令，也可以直接用：

```bash
perf-data <command> [options]
```

## 1. 全局参数

```text
--root <path>
```

指定仓库根目录。默认自动查找包含 `pyproject.toml` 和 `machines/` 的目录。

`--root` 是全局参数，必须放在子命令之前：

```bash
uv run perf-data --root /home/flyingbucket/CODE/perf_data index
```

不能写成：

```bash
uv run perf-data index --root /home/flyingbucket/CODE/perf_data
```

## 2. 配置解析

大多数命令需要这些配置：

```text
machines/<machine>/machine.toml
machines/<machine>/spec/<config>.cfg
machines/<machine>/events/<group>.toml
machines/<machine>/profiles/<profile>.toml
```

示例：

```text
machines/magi_tp/machine.toml
machines/magi_tp/spec/gcc16_native_base.cfg
machines/magi_tp/events/base.toml
machines/magi_tp/profiles/rate_single_p.toml
```

profile 用 `[workload]` 描述四类负载：

```toml
[workload]
kind = "rate"        # rate | speed
parallel = "single"  # single | multi
copies = 1           # rate 使用
threads = 1          # speed 使用
```

四类组合：

| class | kind | parallel | profile 示例 |
|---|---|---|---|
| `rate_single` | `rate` | `single` | `rate_single_p` |
| `rate_multi` | `rate` | `multi` | `rate_multi_p` |
| `speed_single` | `speed` | `single` | `speed_single_p` |
| `speed_multi` | `speed` | `multi` | `speed_multi_p` |

约束：

- `rate` 用 `copies` 增加进程，`threads` 必须为 `1`。
- `speed` 用 `threads` 增加 OpenMP 线程，`copies` 必须为 `1`。
- `rate_single` 的 `copies=1`，`rate_multi` 的 `copies>1`。
- `speed_single` 的 `threads=1`，`speed_multi` 的 `threads>1`。
- affinity CPU 数必须不少于并发单元数。

`--machine` 是目录名，不是 hostname。

`--config` 是 `.cfg` 文件名去掉后缀：

```text
--config gcc16_native_base
→ machines/magi_tp/spec/gcc16_native_base.cfg
```

`--profile` 是 profile 文件名去掉 `.toml`：

```text
--profile rate_single_p
→ machines/magi_tp/profiles/rate_single_p.toml
```

## 3. `detect-machine`

探测本机硬件。默认打印 `machine.toml`，`--static` 可额外生成静态硬件快照。

```bash
uv run perf-data detect-machine [options]
```

选项：

| 选项 | 说明 |
|---|---|
| `--name <name>` | 指定机器目录名 |
| `--spec-root <path>` | 指定 SPEC 安装路径 |
| `--write` | 写入 `machines/<machine_id>/machine.toml` |
| `--force` | 允许覆盖指纹不同的配置 |
| `--static` | 写入 `data/raw/<machine_id>/static.toml` |
| `--dmi` | 用 `dmidecode` 读取 DIMM 明细，权限不足时自动走 `sudo` |
| `--memory-channels <n>` | 指定内存通道数，作为 DMI 无法推断时的回退 |

默认不写文件，只把 TOML 打印到 stdout。`--static` 可单独使用；同时指定
`--write` 时再写 `machine.toml`。

默认机器名由 hostname 推导：

```text
MAGI-tp                  → magi_tp
localhost.localdomain    → localhost_localdomain
```

### 示例

只查看探测结果：

```bash
uv run perf-data detect-machine
```

写入配置：

```bash
uv run perf-data detect-machine --write
```

生成静态硬件快照：

```bash
# machine.toml + static.toml
uv run perf-data detect-machine --write --static

# 额外读取 DIMM 明细；终端可能提示 sudo 密码
uv run perf-data detect-machine --write --static --dmi

# DMI 读不到通道信息时手动指定
uv run perf-data detect-machine --write --static --memory-channels 2
```

`static.toml` 只保存硬件事实，不包含内核时间序列。DMI 只影响内存条明细和
理论带宽，失败不会中断 perf 采集。

指定机器名和 SPEC 路径：

```bash
uv run perf-data detect-machine \
  --name lab01 \
  --spec-root /opt/cpu2017 \
  --write
```

强制覆盖：

```bash
uv run perf-data detect-machine --force --write
```

hostname 冲突时，默认会自动追加硬件指纹前 8 位：

```text
magi_tp-79860928
```

`spec_root` 取值顺序：

```text
--spec-root
$SPEC
benchmark/cpu2017
```

## 4. `build`

调用 SPEC `runcpu --action=build` 编译 benchmark。

```bash
uv run perf-data build \
  --machine <machine> \
  --config <config> \
  --bench <benchmark> \
  [--size <size>] \
  [--tune <base|peak>] \
  [--copies <n>] \
  [--threads <n>]
```

选项：

| 选项 | 默认值 | 说明 |
|---|---|---|
| `--machine` | 必填 | 机器目录名 |
| `--config` | 必填 | SPEC 编译配置 |
| `--bench` | 必填 | benchmark，例如 `505.mcf_r` |
| `--size` | `test` | SPEC 输入规模 |
| `--tune` | `base` | `base` 或 `peak` |
| `--copies` | `1` | SPECrate 进程数；传给 `_r` benchmark |
| `--threads` | `1` | SPECspeed 线程数；传给 `_s` benchmark |

`build` 根据 benchmark 后缀选择参数：

```text
505.mcf_r  → --copies
605.mcf_s  → --threads
```

行为：

- 调用 `benchmark/cpu2017/bin/runcpu`。
- 在 SPEC 根目录执行。
- 日志写入：

```text
data/prepared/<machine>/<config>/<bench>/<size>/build.log
```

### 示例

```bash
uv run perf-data build \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --size test
```

成功输出：

```text
build ok: 505.mcf_r size=test tune=base
log: .../data/prepared/magi_tp/gcc16_native_base/505.mcf_r/test/build.log
```

## 5. `prepare`

调用 SPEC `runcpu --action=runsetup`，生成 run 目录和 `speccmds.cmd`。

```bash
uv run perf-data prepare \
  --machine <machine> \
  --config <config> \
  --bench <benchmark> \
  [--size <size>] \
  [--tune <base|peak>] \
  [--copies <n>] \
  [--threads <n>]
```

参数与 `build` 相同。`prepare` 的 `--copies` 和 `--threads` 必须与随后
`collect-stat` 使用的 profile 一致：

```text
rate_single_p  → prepare --copies 1
rate_multi_p   → prepare --copies 8
speed_*_p      → prepare --threads 1 或 8
```

SPEC 的 run 目录名不包含 copies，所以 `rate_single_p` 和 `rate_multi_p`
共用 `.0000` 入口。每次切换并发数后重新 `prepare`。

行为：

- 生成 SPEC run 目录：

```text
benchspec/CPU/<bench>/run/run_base_<size>_<label>.<copy_index:04d>
```

示例：

```text
benchmark/cpu2017/benchspec/CPU/505.mcf_r/run/run_base_test_mytest-m64.0000
```

- 日志写入：

```text
data/prepared/<machine>/<config>/<bench>/<size>/runsetup.log
```

- 打印 run 目录和实际命令。

### 示例

```bash
uv run perf-data prepare \
  --machine magi_tp \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --size test
```

输出类似：

```text
runsetup ok: 505.mcf_r size=test tune=base
log: .../runsetup.log
run dir: .../run_base_test_mytest-m64.0000
argv: ['../run_base_test_mytest-m64.0000/mcf_r_base.mytest-m64', 'inp.in']
cwd:  .../run_base_test_mytest-m64.0000
```

`collect-stat` 之前必须先有可用的 run 目录。

## 6. `collect-stat`

执行 benchmark，按事件组采集 `perf stat` 时间序列。

```bash
uv run perf-data collect-stat \
  --machine <machine> \
  --profile <profile> \
  --config <config> \
  --bench <benchmark> \
  [options]
```

必填选项：

| 选项 | 说明 |
|---|---|
| `--machine` | 机器目录名 |
| `--profile` | profile 名称 |
| `--config` | SPEC 编译配置 |
| `--bench` | benchmark |

可选选项：

| 选项 | 说明 |
|---|---|
| `--repeat <n>` | 覆盖 profile 的重复次数 |
| `--group <name>` | 只采集指定事件组，可重复或逗号分隔；名称必须在 profile 中定义 |
| `--affinity <list>` | 本次采集可用的 CPU 核心池，覆盖 profile 的 affinity，如 `0,2,4-6`；见下文并行采集 |
| `--with-system` | 采集系统背景状态到 `system.csv`（默认不采集） |
| `--dry-run` | 只打印计划，不执行 |
| `--keep-going` | 某个 run invalid 后继续 |
| `--skip-correctness` | 跳过无 perf 的正确性预跑 |

注意：`collect-stat` 没有 `--size`、`--tune`、`--copies`、`--threads`。这些值来自
profile（`--affinity` 可覆盖 `profile.run.affinity`）：

```text
profile.workload.kind
profile.workload.parallel
profile.workload.copies
profile.workload.threads
profile.run.size
profile.run.tune
profile.run.affinity
profile.run.repeats
profile.run.timeout_s
```

`collect-stat` 会校验 profile 的 `kind` 与 benchmark 后缀：

```text
505.mcf_r  → kind = rate
605.mcf_s  → kind = speed
```

### 执行流程

```text
1. 加载 machine、profile、events、SPEC 配置
2. 如传入 --affinity，用核心池覆盖 profile affinity 并校验
3. 校验 affinity CPU 是否在 machine 中
4. 校验事件组 PMU 是否匹配 CPU 组
5. 查找 prepare 生成的 run 目录
6. 执行 specinvoke -n -n，解析实际命令
7. 如未跳过，先跑一次无 perf 的正确性检查
8. 生成 batch_id
9. 按 repeat 和 event group 逐个执行（传入 --affinity 时并行调度）
10. 写 raw 文件
11. 校验并写 meta.json
12. 打印每个 run 的状态
```

单副本执行命令：

```bash
taskset -c <affinity> \
  perf stat -I <interval_ms> -x, -o stat.perf.csv \
  -e <events> \
  -- <benchmark argv>
```

多副本 SPECrate 执行命令：

```bash
taskset -c <affinity> \
  perf stat -I <interval_ms> -x, -o stat.perf.csv \
  -e <events> \
  -- python -m perf_data.launch commands.json commands.result.json
```

`perf_data.launch` 按 `commands.json` 并行启动所有 copy，等全部结束后返回。
每个 copy 的 stdout/stderr 写入 `copy-NN.stdout`、`copy-NN.stderr`。

SPECspeed 多线程只有一个命令，`collect-stat` 设置：

```text
OMP_NUM_THREADS=<threads>
OMP_THREAD_LIMIT=<threads>
```

### 并行采集

传入 `--affinity` 时，列表是本次 collect 全部 run 可用的核心池：

- 每个 run 占用 `units` 个核（rate 取 copies，speed 取 threads）；
  single 负载每 run 占 1 核。
- 核心池按 `units` 切分为槽位，并行度 = 池大小 // units。
- 同一 benchmark 的 repeat × event 组 run 并行调度；每个 run 固定绑定
  分到的核心直到跑完，后续 run 等待空闲槽位，不轮转。
- 每个 run 的 `meta.run.affinity` 记录实际分到的核心。
- 池大小等于 units 时等价于严格覆盖 affinity，串行执行。
- 不传 `--affinity` 时使用 profile affinity，行为与串行采集一致。
- 并行度 > 1 时每个槽位使用独立 run 目录：槽位 0 用 prepare 生成的目录，
  槽位 i 用同级克隆 `<run_dir>.slot<i>`，批次结束后删除。

并发 run 共用一个 SPEC run 目录时会同时写同一份日志与历史文件
（如 628.pop2_s 的 `ocn.log`），既污染验证输出，也让 I/O 互相等待。
克隆用 `cp -a --reflink=auto`：btrfs/xfs 上共享 extent，几乎不占额外空间，
其他文件系统退化为普通复制。克隆与原目录同级，SPEC 计划中的相对路径
`../run_.../exe` 仍指向原可执行文件；`meta.command.cwd` 记录实际使用的目录。

校验：

- CPU 必须在 machine.toml 中，事件组 PMU 必须匹配（同串行）。
- 池大小不得小于 workload 的并发单元数。
- 并行时（池大小 > units）池内不得出现同一物理核心的 SMT 兄弟核，
  依据 `/sys/devices/system/cpu/cpuN/topology/thread_siblings_list`；
  sysfs 不可读时跳过该项。

```bash
uv run perf-data collect-stat \
  --machine magi_desktop \
  --profile rate_single_ref_generic \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --affinity 0,1,2,3
```

`--with-system` 与并行同时使用时会打印警告：系统级指标会被并发 run 污染。

并行批次的重复 run 落在不同核心上，`summary` 仍按批次聚合为一组；
`summary.affinity` 列是该组 run 实际使用 CPU 的并集（见 data-schema.md）。

### 输出目录

```text
data/raw/<machine>/<config>/<bench>/<size>/<run_id>/
```

`run_id`：

```text
<batch_id>_<profile>_<event_group>_r<repeat>
```

示例：

```text
20261129T125824Z_single_p_cache_r01
```

### 示例

只打印计划：

```bash
uv run perf-data collect-stat \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --repeat 1 \
  --dry-run
```

采集单个事件组：

```bash
uv run perf-data collect-stat \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --repeat 1 \
  --group base
```

采集两个事件组：

```bash
uv run perf-data collect-stat \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --group base \
  --group cache
```

也可以写成：

```bash
uv run perf-data collect-stat \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --group base,cache
```

使用 profile 默认重复次数：

```bash
uv run perf-data collect-stat \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r
```

某个 run invalid 后继续：

```bash
uv run perf-data collect-stat \
  --machine magi_tp \
  --profile rate_single_p \
  --config gcc16_native_base \
  --bench 505.mcf_r \
  --keep-going
```

### 失败行为

- run 目录已存在时拒绝覆盖。
- 正确性预跑失败时，整个 collect 中止。
- 默认遇到第一个 invalid run 后停止后续 run；并行时停止派发新 run，
  等在途 run 结束。
- `--keep-going` 只影响 invalid，不影响启动错误。
- `rate_multi` 要求 specinvoke 产生 `copies` 条命令；数量不符时拒绝启动。
- `speed_multi` 只有一个命令，通过 `OMP_NUM_THREADS` 控制线程数。
- 事件组 PMU 与 affinity 中任一 CPU 不匹配时拒绝启动。
- 混合 P/E 核的 affinity 不能使用单一硬件 PMU 事件组。
- `--affinity` 核心池小于并发单元数、含重复 CPU 或并行时含 SMT 兄弟核，
  拒绝启动。

### 退出码

```text
0  所有 run 都不是 invalid
1  至少一个 run 是 invalid
2  参数、配置或执行错误
```

## 7. `validate`

重新校验已有 run，并更新它的 `meta.json`。

```bash
uv run perf-data validate --run-id <run_id>
```

行为：

- 在 `data/raw/**/<run_id>/meta.json` 中查找 run。
- 从 `meta.run.profile` 加载当前 profile。
- 重新执行校验规则。
- 更新 `meta.status` 和 `meta.quality_flags`。
- 不重新运行 benchmark。

### 示例

```bash
uv run perf-data validate \
  --run-id 20261129T125824Z_single_p_cache_r01
```

输出：

```text
valid   20261129T125824Z_single_p_cache_r01
```

带警告时：

```text
warn    20261129T125824Z_single_p_cache_r01 flags=multiplexing
```

`run_id` 在 raw 目录中必须唯一。重复 ID 会报错。

## 8. `index`

重建 run 级索引。

```bash
uv run perf-data index
```

行为：

- 扫描 `data/raw/**/meta.json`。
- 从 `stat.csv` 提取 run 级特征。
- 全量写入 `data/index.parquet`。
- 不修改 raw。

### 示例

```bash
uv run perf-data index
```

输出：

```text
wrote .../data/index.parquet (9 runs)
```

## 9. `summary`

重建重复统计汇总。

```bash
uv run perf-data summary
```

行为：

- 直接扫描 `data/raw/**/meta.json`。
- 不读取旧的 `index.parquet`。
- 按 `machine + spec_config + benchmark + size + profile + event_group + batch_id` 分组。
- 写入 `data/summary.parquet`。
- 打印主要统计列。

### 示例

```bash
uv run perf-data summary
```

输出：

```text
wrote .../data/summary.parquet (4 groups)
```

随后打印：

```text
benchmark  profile  event_group  batch_id  runs  valid_runs
505.mcf_r  rate_single_p base    ...       3     3
505.mcf_r  rate_single_p cache   ...       3     3
```

## 10. `list`

查询 `data/index.parquet`。

```bash
uv run perf-data list [filters]
```

过滤器：

| 选项 | 说明 |
|---|---|
| `--benchmark <name>` | 按 benchmark 过滤 |
| `--profile <name>` | 按 profile 过滤 |
| `--group <name>` | 按事件组过滤 |
| `--status <status>` | 按 `valid`、`warn`、`invalid` 过滤 |
| `--batch <id>` | 按 batch_id 过滤 |

过滤是精确匹配。

`list` 需要先运行 `index`。没有索引时返回错误：

```text
error: index not found: .../data/index.parquet; run perf-data index first
```

### 示例

列出所有 run：

```bash
uv run perf-data list
```

按 benchmark 过滤：

```bash
uv run perf-data list --benchmark 505.mcf_r
```

按事件组过滤：

```bash
uv run perf-data list --group base
```

按状态过滤：

```bash
uv run perf-data list --status valid
```

按批次过滤：

```bash
uv run perf-data list --batch 20261129T130926Z
```

组合过滤：

```bash
uv run perf-data list \
  --benchmark 505.mcf_r \
  --profile rate_single_p \
  --group cache \
  --status valid
```

输出列：

```text
run_id
benchmark
workload_class
copies
threads
profile
event_group
batch_id
repeat
status
ipc
branch_miss_rate
l1_miss_rate
duration_s
enabled_min_pct
```

## 11. 完整流程

批量串行采集：

```bash
# Intel 混合架构
scripts/collect_all_magi_tp.sh

# AMD 单 PMU
scripts/collect_all_magi_desktop.sh
```

两个脚本都支持：

```bash
scripts/collect_all_magi_desktop.sh --dry-run    # 只准备目录并打印计划
scripts/collect_all_magi_desktop.sh --skip-build # 跳过编译
scripts/collect_all_magi_desktop.sh --only rate_single,speed_multi
```

`magi_desktop` 默认采集 `base,tlb,cache,branch,stall,l2,memory,frontend,fp,system`。
`magi_tp` 默认采集 `base,tlb_load,tlb_walk,cache_l1,cache_llc,system`。脚本输出同时写入
`data/logs/collect_all_<machine>_<UTC>.log`。四类负载的完整手动命令见
仓库根目录 `README.md` 的“四类批量采集”一节。摘要（magi_tp）：

```bash
# 编译
uv run perf-data build ... --bench 505.mcf_r --size test --tune base --copies 1
uv run perf-data build ... --bench 605.mcf_s --size test --tune base --threads 8

# 1. rate_single
uv run perf-data prepare ... --bench 505.mcf_r --size test --tune base --copies 1
uv run perf-data collect-stat ... --profile rate_single_p --bench 505.mcf_r --repeat 3 --group base,tlb_load,tlb_walk,cache_l1,cache_llc,system

# 2. rate_multi
uv run perf-data prepare ... --bench 505.mcf_r --size test --tune base --copies 8
uv run perf-data collect-stat ... --profile rate_multi_p --bench 505.mcf_r --repeat 1 --group base,tlb_load,tlb_walk,cache_l1,cache_llc,system

# 3. speed_single
uv run perf-data prepare ... --bench 605.mcf_s --size test --tune base --threads 1
uv run perf-data collect-stat ... --profile speed_single_p --bench 605.mcf_s --repeat 3 --group base,tlb_load,tlb_walk,cache_l1,cache_llc,system

# 4. speed_multi
uv run perf-data prepare ... --bench 605.mcf_s --size test --tune base --threads 8
uv run perf-data collect-stat ... --profile speed_multi_p --bench 605.mcf_s --repeat 1 --group base,tlb_load,tlb_walk,cache_l1,cache_llc,system

# 重建与查询
uv run perf-data index
uv run perf-data summary
uv run perf-data list --status valid
```

`prepare` 必须紧挨着对应的 `collect-stat`。SPEC run 目录不包含 copies，切换
并发数会改写同一个 `.0000` 入口。

`perf-data` 不依赖 `source shrc`。它从 `machine.toml` 的 `spec_root` 定位
`runcpu` 和 `specinvoke`。`source shrc` 只用于手动执行 SPEC 工具。

## 12. 退出码

| 退出码 | 含义 |
|---|---|
| `0` | 成功 |
| `1` | `collect-stat` 或 `validate` 发现 invalid run |
| `2` | 参数错误、配置缺失、运行错误、索引缺失 |

`collect --dry-run` 成功时返回 `0`。

## 13. 注意事项

- `collect-stat` 前必须执行 `prepare`。
- `collect-stat` 不会覆盖已有 run 目录。
- `collect-stat` 默认先做一次无 perf 的正确性检查。
- `--skip-correctness` 会减少数据可信度，只在明确知道原因时使用。
- 手动进入 SPEC run 目录时，只用 `specinvoke -n -n` 预览命令。
- 直接运行 `specinvoke` 会真正执行 benchmark。
- `data/raw` 是不可变层。删除前先归档。
- `index` 和 `summary` 可以随时重建，不需要保留旧 parquet。
