# raw → processed 整理脚本实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 可重跑的脚本把两台机器 raw 中 valid run 的 stat.csv 保真整理为 `data/processed/<machine>/<bench>_<size>.parquet`，并输出 ref/test 配对表。

**Architecture:** 逻辑在 `src/perf_data/processed.py`（scan → select/dedup → write parquet + pairing），复用 `stat.read_stat_csv`；`scripts/process_raw.py` 薄入口。全量重扫、幂等重写。

**Tech Stack:** Python 3.13、polars（已有依赖）、pytest。

**Spec:** `docs/superpowers/specs/2026-12-06-process-raw-design.md`

## Global Constraints

- `data/raw` 只读，绝不写入。
- stat.csv 七列值保真：事件名不归一化（`cpu_core/cycles/u` 原样），数值不换算。
- 排除清单 `EXCLUDED_BENCHMARKS = {"605.mcf_s"}`。
- 只收 `status == "valid"` 且 meta.json、stat.csv 齐全的 run。
- 同 (machine, benchmark, size, event_group) 只留 (start_utc, run_id) 最新一条 run。
- 输出路径两层：`data/processed/<machine>/<benchmark>_<size>.parquet`；`pairing.csv` 在 `data/processed/` 根。
- 同机器同基准同 size 出现多 config → 抛 `ProcessedError`，不静默混合。
- parquet 列序：`machine, spec_config, benchmark, size, run_id, event_group, timestamp_mono_ns, event, value, unit, enabled_ns, running_ns, enabled_pct`；行按 `run_id, timestamp_mono_ns, event` 排序；`write_parquet(compression="zstd")`。

## Review Focus

1. 半成品 run 目录（无 meta.json，如 magi_tp 523 ref）→ 跳过、计 pending、不崩溃。
2. 同 event_group 多批 valid run（含 repeats）→ 只留最新，旧数据不进 parquet。
3. v1 遗留 stat.csv（多 cpu/pid/tid 等列）→ 只取核心七列，正常读。
4. value 空单元格 → null，不得变 0。
5. 重跑增量：新增 run 进文件；基准消失后旧 parquet 被清理；两次运行内容一致。

---

### Task 1: scan 与 select/dedup

**Files:**
- Create: `src/perf_data/processed.py`
- Test: `tests/test_processed.py`

**Interfaces:**
- Consumes: `stat.read_stat_csv`（Task 2 用）；meta.json 字段 `status`、`run_id`、`perf.event_group`、`timing.start_utc`；身份（machine/config/bench/size）取自路径。
- Produces:
  - `class ProcessedError(RuntimeError)`
  - `@dataclass(frozen=True) RunRecord(machine: str, spec_config: str, benchmark: str, size: str, run_id: str, event_group: str, start_utc: str, run_dir: Path)`
  - `@dataclass ScanResult(runs: list[RunRecord], pending: dict[tuple[str, str, str], int], benchmarks: set[str])`（pending 键 = (machine, benchmark, size)；benchmarks 含所有见过的基准，已去除排除项）
  - `scan_raw(raw_root: Path) -> ScanResult`
  - `GroupKey = tuple[str, str, str, str]`（machine, config, benchmark, size）
  - `select_latest(runs: list[RunRecord]) -> dict[GroupKey, list[RunRecord]]`

- [ ] **Step 1: 写失败测试**

`tests/test_processed.py` 顶部放 fixture 助手（后续任务复用）：

```python
"""processed 整理测试：扫描、去重、保真输出与配对。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from perf_data.processed import ProcessedError, scan_raw, select_latest

STAT_HEADER = (
    "timestamp_mono_ns,event,value,unit,enabled_ns,running_ns,enabled_pct\n"
)
STAT_ROWS = (
    "1000,cpu_core/cycles/u,100,,1000,1000,100.00\n"
    "1000,cpu_core/instructions/u,,,1000,1000,100.00\n"
)


def make_run(
    raw: Path,
    machine: str,
    bench: str,
    size: str,
    run_id: str,
    group: str,
    *,
    status: str = "valid",
    start: str = "2026-12-01T00:00:00Z",
    meta: bool = True,
    stat: bool = True,
    config: str = "gcc16_native_base",
) -> Path:
    run_dir = raw / machine / config / bench / size / run_id
    run_dir.mkdir(parents=True)
    if meta:
        (run_dir / "meta.json").write_text(json.dumps({
            "run_id": run_id,
            "status": status,
            "perf": {"event_group": group},
            "timing": {"start_utc": start},
        }))
    if stat:
        (run_dir / "stat.csv").write_text(STAT_HEADER + STAT_ROWS)
    return run_dir
```

测试（同文件）：

```python
def test_scan_skips_incomplete_and_counts_pending(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    make_run(raw, "m1", "523.xalancbmk_r", "ref", "r2", "base", meta=False)
    make_run(raw, "m1", "505.mcf_r", "ref", "r3", "tlb", stat=False)
    make_run(raw, "m1", "505.mcf_r", "ref", "r4", "cache", status="invalid")
    result = scan_raw(raw)
    assert [r.run_id for r in result.runs] == ["r1"]
    assert result.pending[("m1", "523.xalancbmk_r", "ref")] == 1
    assert result.pending[("m1", "505.mcf_r", "ref")] == 1
    assert "523.xalancbmk_r" in result.benchmarks


def test_scan_excludes_605(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "605.mcf_s", "test", "r1", "base")
    result = scan_raw(raw)
    assert result.runs == []
    assert "605.mcf_s" not in result.benchmarks


def test_select_keeps_latest_per_group(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "20261201T000000Z_base_r01",
             "base", start="2026-12-01T00:00:00Z")
    make_run(raw, "m1", "505.mcf_r", "ref", "20261205T000000Z_base_r01",
             "base", start="2026-12-05T00:00:00Z")
    make_run(raw, "m1", "505.mcf_r", "ref", "20261205T000000Z_base_r02",
             "base", start="2026-12-05T00:00:00Z")
    make_run(raw, "m1", "505.mcf_r", "ref", "20261205T000000Z_tlb_r01",
             "tlb", start="2026-12-05T00:00:00Z")
    selected = select_latest(scan_raw(raw).runs)
    key = ("m1", "gcc16_native_base", "505.mcf_r", "ref")
    kept = {r.event_group: r.run_id for r in selected[key]}
    assert kept == {
        "base": "20261205T000000Z_base_r02",
        "tlb": "20261205T000000Z_tlb_r01",
    }


def test_select_rejects_mixed_configs(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base", config="cfg_a")
    make_run(raw, "m1", "505.mcf_r", "ref", "r2", "base", config="cfg_b")
    with pytest.raises(ProcessedError):
        select_latest(scan_raw(raw).runs)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_processed.py -v`
Expected: FAIL（`ModuleNotFoundError: perf_data.processed`）

- [ ] **Step 3: 实现 scan/select**

`src/perf_data/processed.py`：模块 docstring、`EXCLUDED_BENCHMARKS`、上述 dataclass 与函数。要点：
- `scan_raw` 用 `raw_root.glob("*/*/*/*/*")` 枚举 run 目录（machine/config/bench/size/run 五层）；meta 缺失/JSON 坏/stat.csv 缺失 → pending+1；meta 齐全 → RunRecord（status 任意，invalid 也记录，select 阶段过滤）；benchmarks 收集路径上的基准名（去除排除项）。
- `select_latest` 过滤 valid；按 (machine,bench,size) 检查 config 唯一，否则 `ProcessedError`；按 GroupKey 分组，组内按 event_group 取 `max(key=(start_utc, run_id))`。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_processed.py -v`
Expected: 4 PASS

- [ ] **Step 5: 提交**

```bash
git add src/perf_data/processed.py tests/test_processed.py
git commit -m "feat(processed): scan raw runs and dedup latest per event group"
```

---

### Task 2: parquet 输出、配对表、入口与真实数据验证

**Files:**
- Modify: `src/perf_data/processed.py`
- Create: `scripts/process_raw.py`
- Test: `tests/test_processed.py`（追加）

**Interfaces:**
- Consumes: Task 1 的 `scan_raw` / `select_latest` / `RunRecord` / `GroupKey`；`stat.read_stat_csv`、`stat.CSV_HEADER`；`config.repo_root`。
- Produces:
  - `write_group_parquet(records: list[RunRecord], out_path: Path) -> int`（返回行数）
  - `pairing_table(selected: dict[GroupKey, list[RunRecord]], pending: dict[tuple[str, str, str], int], benchmarks: set[str], machines: set[str]) -> pl.DataFrame`
  - `process_raw(root: Path) -> Path`（返回 data/processed 路径）
  - `main() -> int`

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_processed.py`（import 补 `polars as pl`、`process_raw`、`write_group_parquet`、`pairing_table`）：

```python
def test_parquet_verbatim_and_columns(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    selected = select_latest(scan_raw(raw).runs)
    out = tmp_path / "out" / "m1" / "505.mcf_r_ref.parquet"
    n = write_group_parquet(list(selected.values())[0], out)
    df = pl.read_parquet(out)
    assert n == 2
    assert df.columns == [
        "machine", "spec_config", "benchmark", "size", "run_id",
        "event_group", "timestamp_mono_ns", "event", "value", "unit",
        "enabled_ns", "running_ns", "enabled_pct",
    ]
    assert df["event"].to_list() == [
        "cpu_core/cycles/u", "cpu_core/instructions/u",
    ]
    assert df["value"].to_list() == [100, None]
    assert df["machine"].unique().to_list() == ["m1"]


def test_pairing_table_flags_gaps(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    make_run(raw, "m1", "505.mcf_r", "test", "r2", "base")
    make_run(raw, "m2", "505.mcf_r", "ref", "r3", "base")
    make_run(raw, "m2", "523.xalancbmk_r", "ref", "r4", "base", meta=False)
    result = scan_raw(raw)
    selected = select_latest(result.runs)
    table = pairing_table(selected, result.pending, result.benchmarks,
                          {"m1", "m2"})
    row = table.filter(
        (pl.col("benchmark") == "505.mcf_r") & (pl.col("machine") == "m2")
    ).to_dicts()[0]
    assert row["ref_groups"] == 1 and row["test_groups"] == 0
    assert row["paired"] is False
    row523 = table.filter(
        (pl.col("benchmark") == "523.xalancbmk_r")
        & (pl.col("machine") == "m2")
    ).to_dicts()[0]
    assert row523["ref_pending"] == 1


def test_v1_stat_csv_core_columns(tmp_path):
    raw = tmp_path / "raw"
    run = make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    (run / "stat.csv").write_text(
        "schema_version,run_id,timestamp_mono_ns,event,value,unit,"
        "cpu,pid,tid,enabled_ns,running_ns,enabled_pct\n"
        "1,r1,1000,cycles,100,,0,1,1,1000,1000,100.00\n"
    )
    selected = select_latest(scan_raw(raw).runs)
    out = tmp_path / "o.parquet"
    write_group_parquet(list(selected.values())[0], out)
    df = pl.read_parquet(out)
    assert df["event"].to_list() == ["cycles"]
    assert df["value"].to_list() == [100]


def test_process_raw_idempotent_and_cleans_stale(tmp_path):
    raw = tmp_path / "raw"
    make_run(raw, "m1", "505.mcf_r", "ref", "r1", "base")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "raw").symlink_to(raw)
    out1 = process_raw(tmp_path)
    assert (out1 / "m1" / "505.mcf_r_ref.parquet").is_file()
    assert (out1 / "pairing.csv").is_file()
    first = (out1 / "m1" / "505.mcf_r_ref.parquet").read_bytes()
    process_raw(tmp_path)
    assert (out1 / "m1" / "505.mcf_r_ref.parquet").read_bytes() == first
    # 基准数据消失后旧文件被清理
    import shutil
    shutil.rmtree(raw / "m1" / "gcc16_native_base" / "505.mcf_r")
    process_raw(tmp_path)
    assert not (out1 / "m1" / "505.mcf_r_ref.parquet").exists()
```

注：`process_raw(root)` 读 `root/data/raw`、写 `root/data/processed`；测试用 symlink 把 raw 指到 fixture。`pairing_table` 列：`benchmark, machine, ref_groups, test_groups, ref_pending, test_pending, paired`（bool）。

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_processed.py -v`
Expected: 新增 4 个 FAIL（函数未定义）

- [ ] **Step 3: 实现输出与入口**

- `write_group_parquet`：对每条 record 用 `read_stat_csv(record.run_dir / "stat.csv")` 建行（七列保真），拼身份列，`pl.concat` 后按 `run_id, timestamp_mono_ns, event` 排序，`write_parquet(out_path, compression="zstd")`；父目录自动创建。
- `pairing_table`：benchmarks × machines 全组合；组数 = 该 (machine,bench,size) 选中 run 数（去重后一组一条）；pending 从 dict 取，缺省 0；`paired = ref_groups > 0 and test_groups > 0`；按 benchmark, machine 排序。machines 集合由 process_raw 从 records 与 pending 键合并得出（只有 pending 的机器也要出现）。
- `process_raw`：scan → select → 逐组写 `<bench>_<size>.parquet`；清理各机器目录中不在本次输出集合的 `*.parquet`；写 `pairing.csv`；stdout 打印配对表与缺口摘要（每机器 paired 数、未配对清单）。
- `main()`：`process_raw(repo_root())`，返回 0。
- `scripts/process_raw.py`：

```python
#!/usr/bin/env python
"""Organize raw stat.csv into data/processed parquet plus a pairing report.

Usage: uv run python scripts/process_raw.py
"""
from perf_data.processed import main

if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: 跑全部测试确认通过**

Run: `uv run pytest tests/ -q`
Expected: 全 PASS（含既有测试）

- [ ] **Step 5: 真实数据运行与保真抽查**

Run: `uv run python scripts/process_raw.py`
Expected: 打印配对表；magi_desktop 24 基准全配对；magi_tp 缺 525/526/527、523 仅 pending、605 不出现。

抽查（命令输出须一致）：

```bash
uv run python - <<'PY'
import polars as pl
from perf_data.stat import read_stat_csv
from pathlib import Path
df = pl.read_parquet("data/processed/magi_tp/505.mcf_r_test.parquet")
rid = df["run_id"][0]
run = next(Path("data/raw/magi_tp/gcc16_native_base/505.mcf_r/test").glob(rid))
rows = read_stat_csv(run / "stat.csv")
sub = df.filter(pl.col("run_id") == rid)
assert sub.height == len(rows)
assert sub["event"].to_list() == [r.event for r in rows]
assert sub["value"].to_list() == [r.value for r in rows]
print("verbatim ok", rid, sub.height)
PY
```

Expected: `verbatim ok ...`；另确认 `data/raw` 无改动（`git status` 不含 data/，raw 本身 gitignore，抽查 mtime 不变即可）。

- [ ] **Step 6: 提交**

```bash
git add src/perf_data/processed.py scripts/process_raw.py tests/test_processed.py
git commit -m "feat(processed): export raw stat series to flat parquet with pairing report"
```
