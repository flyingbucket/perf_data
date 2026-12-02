# Static Hardware Snapshot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write a detailed, non-time-series hardware snapshot per machine to `data/raw/<machine>/static.toml` without changing `machine.toml`.

**Architecture:** A new `perf_data.static` module reads sysfs/procfs into a fixed dict, renders deterministic TOML, and writes or refreshes `data/raw/<machine>/static.toml`. `detect-machine --static` writes it explicitly; `collect` ensures it exists before the first real run. Optional `--dmi` reads DIMM details through `dmidecode`, which may need sudo.

**Tech Stack:** Python 3.13, stdlib `tomllib`, `subprocess`, pytest, existing `MachineConfig`.

**Spec:** Conversation requirements 2026-12-02 (static.toml split, no `machine.toml` structure change, no kernel time series).

## Global Constraints

- Do not add fields to `MachineConfig` or change `machines/<id>/machine.toml` rendering.
- `static.toml` lives at `data/raw/<machine>/static.toml`; `data/` is gitignored.
- Static snapshot contains hardware facts only; no `system.csv` time-series columns.
- Snapshot is idempotent: skip writing when `fingerprint` and `schema_version` match.
- `dmidecode` is optional. Missing tool or permission must produce `dmi.available = false` with an error string, never fail collection.

## Review Focus

- Missing sysfs cache or NUMA directories: snapshot must omit entries, not crash.
- Hybrid CPUs: caches with different geometry per core type must both appear.
- DMI without sudo: `dmidecode` exits nonzero; collection must continue.
- Existing static file from another fingerprint: must be replaced.
- Dry run: `collect --dry-run` must not create `data/raw/<machine>/static.toml`.

---

### Task 1: Detect CPU, cache, memory and NUMA

**Files:**
- Create: `src/perf_data/static.py`
- Test: `tests/test_static.py`

**Interfaces:**
- Produces: `detect_static(machine: MachineConfig, *, sys_root: Path | None = None, cpuinfo_path: Path | None = None, meminfo_path: Path | None = None) -> dict[str, object]`
- Produces helper: `parse_cpuinfo(text: str) -> dict[str, object]`
- Produces helper: `parse_meminfo(text: str) -> dict[str, int | None]`

- [ ] **Step 1: Write failing detection tests**

```python
def test_detect_static_cpu_cache_memory(tmp_path: Path) -> None:
    machine = _machine()  # MachineConfig with one core group [0, 1, 2, 3]
    data = detect_static(
        machine,
        sys_root=_fake_static_system(tmp_path),
        cpuinfo_path=_fake_cpuinfo(tmp_path),
        meminfo_path=_fake_meminfo(tmp_path),
    )
    assert data["machine_id"] == "fake"
    assert data["fingerprint"] == machine.fingerprint
    assert data["cpu"]["vendor"] == "AuthenticAMD"
    assert data["cpu"]["family"] == 25
    assert data["cpu"]["model_id"] == 117
    assert data["cpu"]["stepping"] == 2
    assert data["cpu"]["microcode"] == "0xa705208"
    assert data["cpu"]["logical_cpus"] == 4
    assert data["cpu"]["physical_cores"] == 2
    assert data["cpu"]["sockets"] == 1
    assert data["cpu"]["threads_per_core"] == 2
    assert data["cpu"]["max_mhz"] == 4000
    assert data["cpu"]["min_mhz"] == 400
    assert data["caches"][0]["level"] == 1
    assert data["caches"][0]["type"] == "data"
    assert data["caches"][0]["size_kib"] == 32
    assert data["memory"]["total_kib"] == 16_000_000
    assert data["memory"]["numa"][0] == {
        "node": 0,
        "total_kib": 16_000_000,
        "cpus": "0-3",
    }
```

```python
def test_detect_static_tolerates_missing_sysfs(tmp_path: Path) -> None:
    sys_root = _fake_static_system(tmp_path)
    for cache_dir in (sys_root / "devices/system/cpu").glob("cpu*/cache"):
        shutil.rmtree(cache_dir)
    data = detect_static(
        _machine(),
        sys_root=sys_root,
        cpuinfo_path=_fake_cpuinfo(tmp_path),
        meminfo_path=_fake_meminfo(tmp_path),
    )
    assert data["caches"] == []
    assert data["memory"]["numa"] == []


def test_detect_static_keeps_hybrid_cache_geometries(tmp_path: Path) -> None:
    sys_root = _fake_static_system(tmp_path)
    _add_cache(sys_root, cpu=2, level=2, size="2M", shared="2,3")
    data = detect_static(
        _machine(),
        sys_root=sys_root,
        cpuinfo_path=_fake_cpuinfo(tmp_path),
        meminfo_path=_fake_meminfo(tmp_path),
    )
    assert sorted(
        cache["size_kib"] for cache in data["caches"] if cache["level"] == 2
    ) == [
        1024,
        2048,
    ]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_static.py -k detect_static -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'perf_data.static'`

- [ ] **Step 3: Implement `static.py` detection**

Read `/sys/devices/system/cpu/online`, each `cpu*/topology/{thread_siblings_list,core_id,physical_package_id}`, each `cpu*/cpufreq/{cpuinfo_max_freq,cpuinfo_min_freq}`, each `cpu*/cache/index*/{level,type,size,ways_of_associativity,coherency_line_size,shared_cpu_list}`, `/proc/meminfo`, and each `/sys/devices/system/node/node*/{meminfo,cpulist}`. Deduplicate caches by `(level, type, size_kib, ways, line_bytes, shared_cpu_list)`. Convert `K`/`M`/`G` sizes to KiB.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_static.py::test_detect_static_cpu_cache_memory -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/perf_data/static.py tests/test_static.py
git commit -m "feat: detect static hardware inventory"
```

### Task 2: Render and write idempotent static.toml

**Files:**
- Modify: `src/perf_data/static.py`
- Test: `tests/test_static.py`

**Interfaces:**
- Produces: `render_static_toml(data: dict[str, object]) -> str`
- Produces: `static_path(root: Path, machine_id: str) -> Path`
- Produces: `write_static(machine: MachineConfig, root: Path) -> Path`
- Produces: `ensure_static(machine: MachineConfig, machine_id: str, root: Path) -> Path | None`

- [ ] **Step 1: Write failing writer tests**

```python
def test_static_toml_round_trip_and_idempotence(tmp_path: Path) -> None:
    machine = _machine()
    path = write_static(machine, tmp_path)
    assert path == tmp_path / "data/raw/fake/static.toml"
    loaded = tomllib.loads(path.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == 1
    assert loaded["fingerprint"] == machine.fingerprint
    assert loaded["cpu"]["logical_cpus"] == 4
    assert "timestamp_mono_ns" not in path.read_text(encoding="utf-8")
    assert ensure_static(machine, "fake", tmp_path) is None
    machine = machine.model_copy(update={"fingerprint": "different"})
    assert ensure_static(machine, "fake", tmp_path) == path
    assert tomllib.loads(path.read_text(encoding="utf-8"))["fingerprint"] == "different"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_static.py::test_static_toml_round_trip_and_idempotence -v`
Expected: FAIL with `AttributeError: module 'perf_data.static' has no attribute 'write_static'`

- [ ] **Step 3: Implement TOML rendering and idempotent write**

Render top-level scalars, `[cpu]`, `[]`-tables such as `[[caches]]`, `[memory]`, `[[memory.numa]]`. Use `json.dumps(value, ensure_ascii=False)` for strings. `ensure_static` reads the existing file with `tomllib`, skips when `schema_version` and `fingerprint` match, otherwise calls `write_static`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_static.py::test_static_toml_round_trip_and_idempotence -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/perf_data/static.py tests/test_static.py
git commit -m "feat: write idempotent static machine snapshot"
```

### Task 3: Optional DMI inventory through sudo-capable dmidecode

**Files:**
- Modify: `src/perf_data/static.py`
- Test: `tests/test_static.py`

**Interfaces:**
- Modify: `detect_static(..., dmi: bool = False, memory_channels: int | None = None) -> dict[str, object]`
- Produces helper: `parse_dmidecode_memory(text: str) -> dict[str, object]`

- [ ] **Step 1: Write failing DMI test**

```python
DMI_SAMPLE = """\
Memory Device
\tSize: 16 GB
\tForm Factor: DIMM
\tLocator: DIMM 0
\tBank Locator: P0 CHANNEL A
\tType: DDR5
\tSpeed: 4800 MT/s
\tConfigured Memory Speed: 4800 MT/s
\tManufacturer: Kingston
\tPart Number: KF548C38-16
\tRank: 1
"""


def test_dmi_memory_and_bandwidth(monkeypatch) -> None:
    monkeypatch.setattr("perf_data.static._run_dmidecode", lambda: DMI_SAMPLE)
    data = detect_static(_machine(), dmi=True, memory_channels=2)
    assert data["dmi"]["available"] is True
    assert data["dmi"]["dimms"][0]["type"] == "DDR5"
    assert data["dmi"]["dimms"][0]["size_kib"] == 16 * 1024 * 1024
    assert data["memory"]["channels"] == 2
    assert data["memory"]["theoretical_bandwidth_mbps"] == 76_800
```

```python
def test_dmi_unavailable_keeps_snapshot(monkeypatch) -> None:
    monkeypatch.setattr("perf_data.static._run_dmidecode", lambda: None)
    data = detect_static(_machine(), dmi=True)
    assert data["dmi"]["available"] is False
    assert "dimms" not in data["dmi"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_static.py -k dmi -v`
Expected: FAIL with missing `dmi` key or missing `_run_dmidecode`

- [ ] **Step 3: Implement DMI parsing and bandwidth**

`_run_dmidecode()` runs `dmidecode -t memory` with `capture_output=True, text=True, check=False`; on `OSError` or nonzero exit returns `None` and records the first stderr line. Parse blocks after `Memory Device`, skip `Size: No Module Installed`. Bandwidth formula: `speed_mts * 8 * memory_channels`, using the maximum `speed_mts` among populated DIMMs.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_static.py::test_dmi_memory_and_bandwidth -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/perf_data/static.py tests/test_static.py
git commit -m "feat: capture optional DMI memory inventory"
```

### Task 4: Wire CLI and collection, then document

**Files:**
- Modify: `src/perf_data/cli.py`
- Modify: `src/perf_data/collect.py`
- Modify: `docs/plans/03-layout-and-config.md`, `docs/plans/05-data-model.md`, `README.md`
- Test: `tests/test_static.py`

**Interfaces:**
- Consumes: `write_static`, `ensure_static`, `detect_static` from Task 2.
- CLI: `perf-data detect-machine --static [--dmi] [--memory-channels N]`.

- [ ] **Step 1: Write failing integration tests**

```python
def test_collect_skips_static_on_dry_run(tmp_path: Path, monkeypatch) -> None:
    import perf_data.collect as collect_module

    calls = []
    monkeypatch.setattr(
        collect_module, "ensure_static", lambda *a, **k: calls.append(a)
    )
    _patch_collect_pipeline(monkeypatch, tmp_path)
    collect_module.collect(_options(tmp_path, dry_run=True))
    assert calls == []


def test_collect_writes_static_before_runs(tmp_path: Path, monkeypatch) -> None:
    import perf_data.collect as collect_module

    calls = []
    monkeypatch.setattr(
        collect_module, "ensure_static", lambda *a, **k: calls.append(a)
    )

    class StopAfterStatic(RuntimeError):
        pass

    _patch_collect_pipeline(monkeypatch, tmp_path)
    monkeypatch.setattr(
        collect_module,
        "_correctness_check",
        lambda *a, **k: (_ for _ in ()).throw(StopAfterStatic),
    )
    with pytest.raises(StopAfterStatic):
        collect_module.collect(_options(tmp_path, dry_run=False))
    assert len(calls) == 1
```

Helpers `_options` and `_patch_collect_pipeline` are defined in the same test file; `_patch_collect_pipeline` stubs `load_bundle`, `_select_groups`, `_check_affinity`, `find_run_dir`, `invoke`, `_check_commands`, `_plan`, and `_print_plan`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_static.py -k collect -v`
Expected: FAIL with `AttributeError: module 'perf_data.collect' has no attribute 'ensure_static'`.

- [ ] **Step 3: Wire CLI and collect**

Add `--static`, `--dmi`, `--memory-channels` to `detect-machine`. After `collect()` passes its dry-run return, call `ensure_static(bundle.machine, options.machine, options.root)` and print the path when written; catch `OSError` and warn without failing.

- [ ] **Step 4: Run full test suite**

Run: `uv run pytest -q`
Expected: all tests pass.

- [ ] **Step 5: Manual verification on this host**

Run: `uv run perf-data detect-machine --static --dmi --memory-channels 2`
Expected: writes `data/raw/magi_desktop/static.toml`; inspect CPU cache and memory sections; DMI may report unavailable without sudo.

- [ ] **Step 6: Commit**

```bash
git add src/perf_data/cli.py src/perf_data/collect.py tests/test_static.py plan README.md
git commit -m "feat: expose static hardware snapshot in CLI and collect"
```
