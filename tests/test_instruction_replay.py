from perf_data.instruction_replay import project_counts


def test_project_counts_conserves_measured_tail_and_zeros():
    blocks = [
        {"instructions": 12, "cycles": 9, "misses": 0},
        {"instructions": 4, "cycles": 5, "misses": 1},
    ]
    rows = list(project_counts(blocks, ["cycles", "misses"], 16, 20, [5, 10, 15, 20]))
    assert rows == [[3, 0], [3, 0], [3, 0], [5, 1]]
