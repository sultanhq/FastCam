#!/usr/bin/env python3
"""Compare synthetic TCP from internal RAM/PSRAM or an existing video stream.
No video decode, tokens, images or payloads stored. Standard library only."""
import argparse
import getpass
import json
import time
import urllib.request
from pathlib import Path

from record_benchmark import metrics, summarize

PAYLOAD = 16 * 1024 * 1024


def read_json(host, path):
    with urllib.request.urlopen("http://" + host + path, timeout=8) as response:
        return json.load(response)


def network(host, memory, token):
    request = urllib.request.Request(
        f"http://{host}:81/api/network-benchmark?memory={memory}",
        headers={"X-FastCam-Token": token},
    )
    start = time.monotonic()
    count = 0
    with urllib.request.urlopen(request, timeout=35) as response:
        while chunk := response.read(65536):
            count += len(chunk)
    elapsed = time.monotonic() - start
    if count != PAYLOAD:
        raise ValueError(f"Incomplete {memory} transfer: {count} of {PAYLOAD} bytes")
    return {"memory": memory, "bytes": count, "seconds": round(elapsed, 3),
            "mbps": round(count * 8 / elapsed / 1e6, 3)}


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


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("mode", choices=("network", "active"))
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--label", default="unnamed")
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    if not 10 <= a.seconds <= 3600 or not 1 <= a.runs <= 5:
        p.error("seconds 10–3600; runs 1–5")
    result = {"label": a.label, "mode": a.mode,
              "settings": read_json(a.host, "/api/settings"),
              "network_before": read_json(a.host, "/api/network")}
    if a.mode == "network":
        if result["network_before"]["camera_busy"]:
            p.error("Disable Frigate and close all camera viewers first")
        token = getpass.getpass("FastCam control token: ")
        result["runs"] = []
        for _ in range(a.runs):
            for memory in ("internal", "psram"):
                row = network(a.host, memory, token)
                result["runs"].append(row)
                print(f"{memory}: {row['mbps']} Mbps", flush=True)
                time.sleep(1)
    else:
        print(f"Measuring active video for {a.seconds} seconds...", flush=True)
        result["stream"] = active(a.host, a.seconds)
    result["network_after"] = read_json(a.host, "/api/network")
    result["settings_after"] = read_json(a.host, "/api/settings")
    payload = json.dumps(result, indent=2) + "\n"
    print(payload, end="")
    if a.output:
        a.output.parent.mkdir(parents=True, exist_ok=True)
        with a.output.open("x") as output:
            output.write(payload)


if __name__ == "__main__":
    main()
