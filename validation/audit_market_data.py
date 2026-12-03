"""Chunked integrity audit for local 1-minute cryptocurrency CSV files."""

from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd


DATA_DIR = os.path.join("cryptocurrency_data", "kline_data")


def audit_file(path, chunksize=500_000):
    result = {
        "file": os.path.basename(path),
        "rows": 0,
        "bad_numeric_rows": 0,
        "bad_nonpositive_rows": 0,
        "bad_ohlc_geometry_rows": 0,
        "duplicate_timestamps": 0,
        "missing_minutes": 0,
        "max_gap_minutes": 0,
        "first_time": None,
        "last_time": None,
    }
    previous = None
    for chunk in pd.read_csv(
        path,
        usecols=["open_time", "open", "high", "low", "close", "volume"],
        chunksize=chunksize,
    ):
        arrays = {
            c: pd.to_numeric(chunk[c], errors="coerce").to_numpy(dtype=float)
            for c in chunk.columns
        }
        t = arrays["open_time"]
        o, h, low, c, v = (
            arrays["open"], arrays["high"], arrays["low"],
            arrays["close"], arrays["volume"],
        )
        finite = (
            np.isfinite(t) & np.isfinite(o) & np.isfinite(h)
            & np.isfinite(low) & np.isfinite(c) & np.isfinite(v)
        )
        result["bad_numeric_rows"] += int((~finite).sum())
        result["bad_nonpositive_rows"] += int(
            ((o <= 0) | (h <= 0) | (low <= 0) | (c <= 0) | (v < 0)).sum()
        )
        result["bad_ohlc_geometry_rows"] += int(
            (
                (h < np.maximum(o, c))
                | (low > np.minimum(o, c))
                | (h < low)
            ).sum()
        )

        valid_times = t[np.isfinite(t)].astype(np.int64)
        if len(valid_times):
            if result["first_time"] is None:
                result["first_time"] = str(
                    pd.Timestamp(valid_times[0], unit="ms", tz="UTC")
                )
            if previous is not None:
                valid_times = np.insert(valid_times, 0, previous)
            diffs = np.diff(valid_times)
            result["duplicate_timestamps"] += int((diffs == 0).sum())
            gaps = diffs[diffs > 60_000]
            if len(gaps):
                result["missing_minutes"] += int(np.sum(gaps // 60_000 - 1))
                result["max_gap_minutes"] = max(
                    result["max_gap_minutes"], int(gaps.max() // 60_000)
                )
            previous = int(valid_times[-1])
            result["last_time"] = str(
                pd.Timestamp(previous, unit="ms", tz="UTC")
            )
        result["rows"] += len(chunk)
    return result


def main():
    files = sorted(
        os.path.join(DATA_DIR, name)
        for name in os.listdir(DATA_DIR)
        if name.endswith(".csv")
    )
    rows = [audit_file(path) for path in files]
    report = {"data_dir": DATA_DIR, "files": rows}
    output = os.path.join("validation", "data_quality_report.json")
    with open(output, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    for row in rows:
        print(
            f"{row['file']:<28} rows={row['rows']:<8} "
            f"bad={row['bad_numeric_rows'] + row['bad_nonpositive_rows'] + row['bad_ohlc_geometry_rows']:<4} "
            f"missing_min={row['missing_minutes']:<6} "
            f"max_gap={row['max_gap_minutes']}m"
        )
    print(f"report={output}")


if __name__ == "__main__":
    main()
