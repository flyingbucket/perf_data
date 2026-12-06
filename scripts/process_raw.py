#!/usr/bin/env python
"""Organize raw stat.csv into data/processed parquet plus a pairing report.

Usage: uv run python scripts/process_raw.py
"""
from perf_data.processed import main

if __name__ == "__main__":
    raise SystemExit(main())