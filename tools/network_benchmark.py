#!/usr/bin/env python3
"""Compare synthetic TCP from internal RAM/PSRAM or an existing video stream.
No video decode, tokens, images or payloads stored. Standard library only."""
import argparse
import getpass
import http.client
import json
import statistics
import time
import urllib.request
from pathlib import Path

from record_benchmark import metrics, summarize

PAYLOAD = 16 * 1024 * 1024


def read_json(host, path):
    with urllib.request.urlopen("http://" + host + path, timeout=8) as response:
        return json.load(response)


def network(host, memory, token, transport="chunked"):
    if transport not in ("chunked", "direct"):
        raise ValueError("Invalid transport")
    suffix = "&transport=direct" if transport == "direct" else ""
    request = urllib.request.Request(
        f"http://{host}:81/api/network-benchmark?memory={memory}{suffix}",
        headers={"X-FastCam-Token": token},
    )
    start = time.monotonic()
    count = 0
    status = "complete"
    error = None
    with urllib.request.urlopen(request, timeout=35) as response:
        if transport == "direct":
            if response.headers.get("Content-Length") != str(PAYLOAD) or response.headers.get("Transfer-Encoding"):
                raise ValueError("Server did not return the requested fixed-length direct transport; check firmware")
        try:
            while chunk := response.read(65536):
                count += len(chunk)
        except http.client.IncompleteRead as exc:
            count += len(exc.partial)
            status = "interrupted"
            error = "Incomplete HTTP response"
        except (OSError, http.client.HTTPException) as exc:
            status = "interrupted"
            error = type(exc).__name__
    elapsed = time.monotonic() - start
    if count > PAYLOAD:
        raise ValueError(f"Unexpected payload size: {count}")
    if status == "complete" and count < PAYLOAD:
        status = "deadline" if count > 0 and transport == "chunked" else "interrupted"
    result = {"memory": memory, "transport": transport, "bytes": count, "target_bytes": PAYLOAD,
              "seconds": round(elapsed, 3), "mbps": round(count * 8 / elapsed / 1e6, 3),
              "status": status, "valid": status != "interrupted" and count > 0}
    if error:
        result["error"] = error
    return result


def active(host, seconds):
    before = metrics(host)
    start = time.monotonic()
    time.sleep(seconds)
    after = metrics(host)
    elapsed = time.monotonic() - start
    result = summarize(before, after, elapsed)
    kib = after["fastcam_jpeg_kib_total"] - before["fastcam_jpeg_kib_total"]
    if kib < 0 or not result["frames"]:
        raise ValueError("No frames or reset JPEG byte counter")
    result.update(mbps=round(kib * 8192 / elapsed / 1e6, 3),
                  mean_jpeg_bytes=round(kib * 1024 / result["frames"]),
                  before=before, after=after)
    return result


def network_summary(rows):
    lines = []
    for transport, memory in sorted({(r["transport"], r["memory"]) for r in rows}):
        group = [r for r in rows if (r["transport"], r["memory"]) == (transport, memory)]
        complete = [r for r in group if r["valid"] and r["status"] == "complete"]
        rates = [r["mbps"] for r in complete]
        diag = [r["metrics_after"] for r in complete if
                "fastcam_tx_benchmark_block_peak_us" in r.get("metrics_after", {}) and
                "fastcam_tx_benchmark_block_bucket_overflow" in r.get("metrics_after", {})]
        line = f"{transport}/{memory}: {len(complete)}/{len(group)} complete"
        if rates:
            line += f"; min/median/max {min(rates):.3f}/{statistics.median(rates):.3f}/{max(rates):.3f} Mbps"
        if diag:
            peak = max(m["fastcam_tx_benchmark_block_peak_us"] for m in diag)
            stalls = sum(m["fastcam_tx_benchmark_block_bucket_overflow"] for m in diag)
            affected = sum(m["fastcam_tx_benchmark_block_bucket_overflow"] > 0 for m in diag)
            line += f"; >1s transfers {affected}/{len(diag)}, blocks {int(stalls)}, peak {peak/1000:.3f} ms"
        lines.append(line)
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("mode", choices=("network", "active"))
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--transport", choices=("chunked", "direct", "both"), default="chunked")
    p.add_argument("--label", default="unnamed")
    p.add_argument("--output", type=Path)
    p.add_argument("--verbose-json", action="store_true", help="Print full JSON even when --output is supplied")
    a = p.parse_args()
    if not 10 <= a.seconds <= 3600 or not 1 <= a.runs <= 20:
        p.error("seconds 10–3600; runs 1–20")
    result = {"label": a.label, "mode": a.mode,
              "settings": read_json(a.host, "/api/settings"),
              "network_before": read_json(a.host, "/api/network")}
    if a.mode == "network":
        if result["network_before"]["camera_busy"]:
            p.error("Disable Frigate and close all camera viewers first")
        token = getpass.getpass("FastCam control token: ")
        result["runs"] = []
        transports = ("chunked", "direct") if a.transport == "both" else (a.transport,)
        for _ in range(a.runs):
            for transport in transports:
                for memory in ("internal", "psram"):
                    row = network(a.host, memory, token, transport)
                    # Separate snapshots for each completed transfer. No payload is saved.
                    if result["network_before"].get("tx_diagnostics") and row["valid"]:
                        # A direct client may finish reading before server cleanup.
                        for _poll in range(20):
                            if not read_json(a.host, "/api/network")["camera_busy"]:
                                break
                            time.sleep(0.1)
                        else:
                            raise RuntimeError("Benchmark still busy after transfer")
                        row["metrics_after"] = metrics(a.host)
                    result["runs"].append(row)
                    print(f"{transport}/{memory}: {row['mbps']} Mbps ({row['status']}, {row['bytes']} bytes)", flush=True)
                    if not row["valid"]:
                        print("Interrupted measurement; rate is diagnostic only. Check serial log and RSSI.", flush=True)
                    time.sleep(1)
    else:
        print(f"Measuring active video for {a.seconds} seconds...", flush=True)
        result["stream"] = active(a.host, a.seconds)
    result["network_after"] = read_json(a.host, "/api/network")
    result["settings_after"] = read_json(a.host, "/api/settings")
    payload = json.dumps(result, indent=2) + "\n"
    if not a.output or a.verbose_json:
        print(payload, end="")
    if a.output:
        a.output.parent.mkdir(parents=True, exist_ok=True)
        with a.output.open("x") as output:
            output.write(payload)
        print(f"Saved: {a.output}", flush=True)
    if a.mode == "network":
        print(network_summary(result["runs"]), flush=True)


if __name__ == "__main__":
    main()
