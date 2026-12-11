#!/usr/bin/env python3
"""Report bounded latency percentiles from saved quality matrix or network JSON."""
import argparse
import json
import math
from pathlib import Path

BOUNDS = (1000, 2000, 5000, 10000, 20000, 33000, 50000, 67000,
          83000, 100000, 150000, 250000, 500000, 1000000)
KINDS = ("tx_frame", "tx_payload", "tx_raw", "tx_benchmark_block")


def histogram(metrics, kind):
    prefix = "fastcam_" + kind
    keys = [f"{prefix}_bucket_{b}_us" for b in BOUNDS] + [prefix + "_bucket_overflow"]
    if any(k not in metrics for k in keys + [prefix + "_samples", prefix + "_peak_us"]):
        return None
    values = [metrics[k] for k in keys]
    count = metrics[prefix + "_samples"]
    peak = metrics[prefix + "_peak_us"]
    if any(not math.isfinite(v) or v < 0 or int(v) != v for v in values + [count, peak]):
        raise ValueError("Invalid histogram values")
    if sum(values) != count:
        raise ValueError("Inconsistent histogram snapshot; read again after stream ends")
    if not count:
        return None
    # Return intervals, not invented exact percentiles. The measured peak
    # can tighten the final bin, including the open-ended overflow bin.
    def percentile(p):
        rank = math.ceil(count * p / 100)
        cumulative = 0
        for i, value in enumerate(values):
            cumulative += value
            if cumulative >= rank:
                lo = BOUNDS[i-1] + 1 if i else 0
                hi = min(peak, BOUNDS[i]) if i < len(BOUNDS) else peak
                if hi < lo:
                    raise ValueError("Histogram peak inconsistent with bins")
                return f"{lo/1000:.3f}".rstrip("0").rstrip(".") + "–" + f"{hi/1000:.3f}".rstrip("0").rstrip(".")
        raise ValueError("Missing percentile")
    return {"samples": int(count), "p50_ms": percentile(50),
            "p95_ms": percentile(95), "p99_ms": percentile(99),
            "peak_ms": peak / 1000}


def rows(path):
    doc = json.loads(path.read_text())
    if isinstance(doc.get("runs"), list):
        for i, run in enumerate(doc["runs"], 1):
            yield f"{path.name} #{i} {run.get('transport', 'chunked')}/{run.get('memory')}", run.get("metrics_after", {}), ("tx_benchmark_block",)
    else:
        yield str(path), doc.get("stream", {}).get("metrics_after", doc.get("metrics_after", {})), KINDS[:3]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    files = sorted(args.path.rglob("*fps.json")) if args.path.is_dir() else [args.path]
    if not files:
        parser.error("No benchmark JSON found")
    found = False
    for path in files:
        for label, metrics, kinds in rows(path):
            print(label)
            for kind in kinds:
                try:
                    result = histogram(metrics, kind)
                except ValueError as exc:
                    print(f"  {kind}: {exc}")
                    continue
                if result:
                    found = True
                    print(f"  {kind}: {result['samples']} samples; p50 {result['p50_ms']} ms; p95 {result['p95_ms']} ms; p99 {result['p99_ms']} ms; peak {result['peak_ms']:g} ms")
            if "tx_raw" in kinds and "fastcam_tx_raw_partial_calls" in metrics:
                print(f"  raw partial calls: {metrics['fastcam_tx_raw_partial_calls']}; failed calls: {metrics['fastcam_tx_raw_failed_calls']}")
    if not found:
        parser.error("No usable latency histograms; enable net-tx-diag and capture completed measurements")


if __name__ == "__main__":
    main()
