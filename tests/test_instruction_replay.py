from perf_data.instruction_replay import project_counts


def test_project_counts_conserves_measured_tail_and_zeros():
    blocks = [
        {"instructions": 12, "cycles": 9, "misses": 0},
        {"instructions": 4, "cycles": 5, "misses": 1},
    ]
    rows = list(project_counts(blocks, ["cycles", "misses"], 16, 20, [5, 10, 15, 20]))
    assert rows == [[3, 0], [3, 0], [3, 0], [5, 1]]


def test_augment_split_model_group(tmp_path):
    from perf_data.instruction_replay import augment_curve

    reference = tmp_path / "reference.csv"
    reference.write_text("sample_index,instructions,branches\n0,120,7\n1,40,3\n")
    raw = tmp_path / "replay.csv"
    raw.write_text(
        "record,tid,enabled,running,instructions,misses,cycles\nexit,0,30,30,80,0,20\n"
    )
    curve = tmp_path / "curve.csv"
    totals = augment_curve(
        reference,
        curve,
        {"extra": raw},
        {"instructions": 160, "blocks": 2},
        reference_channels=["branches"],
        groups={"extra": ["misses", "cycles"]},
    )
    assert totals["extra"] == {"instructions": 80, "misses": 0, "cycles": 20}
    assert curve.read_text().splitlines() == [
        "sample_index,instructions,branches,misses,cpu_cycles",
        "0,120,7,0,15",
        "1,40,3,0,5",
    ]
