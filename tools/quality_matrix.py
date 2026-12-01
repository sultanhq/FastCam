#!/usr/bin/env python3
"""Run bounded capture and FFmpeg benchmarks without storing video or secrets.

Stop Frigate and all other clients first. Only one video client is supported.
Each case saves JSON even if capture/stream fails; restore settings on exit.
"""
import argparse
import datetime as dt
import getpass
import json
import os
from pathlib import Path
import shutil
import signal
import statistics
import subprocess
import time
import urllib.error
import urllib.request

from record_benchmark import metrics

FIELDS = ("resolution", "quality", "xclk", "fps")
QUICK = [(4, 10, 20, 12), (4, 8, 20, 12), (4, 6, 20, 12), (4, 10, 24, 15)]
FULL = QUICK + [(r, q, 24, fps) for r, fps in ((2, 15), (1, 30)) for q in (10, 8, 6)]
NAMES = {4: "UXGA", 2: "XGA", 1: "SVGA"}


def request(host, path, token=None, settings=None):
    headers = {} if token is None else {"X-FastCam-Token": token}
    data = None
    if settings is not None:
        data = "\n".join(f"{k}={v}" for k, v in settings.items()).encode()
        headers["Content-Type"] = "text/plain"
    req = urllib.request.Request("http://" + host + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        # Keep useful firmware error text, not tokens or request headers.
        raise RuntimeError(f"HTTP {exc.code}: {exc.read(256).decode(errors='replace')}") from exc


def idle(host, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not request(host, "/api/network")["camera_busy"]:
            return
        time.sleep(1)
    raise RuntimeError("Camera busy; stop all other viewers")


def parse_progress(data):
    frames = []
    for line in data.splitlines():
        key, sep, value = line.partition("=")
        if sep and key == "frame":
            try:
                frames.append(int(value.strip()))
            except ValueError:
                pass
    return max(frames, default=0)


def counter_delta(before, after):
    if after["fastcam_uptime_seconds"] < before["fastcam_uptime_seconds"]:
        raise ValueError("Camera rebooted")
    keys = ("fastcam_frames_total", "fastcam_failed_frames_total", "fastcam_jpeg_kib_total")
    values = {k: after[k] - before[k] for k in keys}
    if min(values.values()) < 0:
        raise ValueError("Counter reset")
    return values


def decode(host, seconds, path):
    before = metrics(host)
    if before["fastcam_stream_active"]:
        raise RuntimeError("Another video stream is active")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning",
           "-nostats", "-progress", "pipe:1", "-i", f"http://{host}:81/stream",
           "-an", "-fps_mode", "passthrough", "-f", "null", "-"]
    start = time.monotonic()
    timed = False
    forced = False
    with path.open("w") as err:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True) as proc:
            try:
                output, _ = proc.communicate(timeout=seconds)
            except subprocess.TimeoutExpired:
                timed = True
                proc.send_signal(signal.SIGINT)
                try:
                    output, _ = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    forced = True
                    proc.kill()
                    output, _ = proc.communicate()
            except BaseException:
                proc.kill()
                proc.communicate()
                raise
            code = proc.returncode
    elapsed = time.monotonic() - start
    frames = parse_progress(output)
    warnings = [line for line in path.read_text(errors="replace").splitlines() if line.strip()]
    row = {"frames": frames, "wall_seconds": round(elapsed, 3),
           "requested_seconds": seconds, "wall_fps": round(frames / elapsed, 3),
           "status": "completed_window" if timed and not forced and frames else "failed_or_short",
           "exit_code": code, "warning_lines": len(warnings),
           "metrics_before": before, "ffmpeg_log": path.name}
    try:
        idle(host)
        after = metrics(host)
        row["metrics_after"] = after
        row["counter_delta"] = counter_delta(before, after)
        sent = row["counter_delta"]["fastcam_frames_total"]
        kib = row["counter_delta"]["fastcam_jpeg_kib_total"]
        row["mean_sent_jpeg_bytes"] = round(kib * 1024 / sent) if sent else None
        row["approx_payload_mbps"] = round(kib * 8192 / elapsed / 1e6, 3)
    except Exception as exc:
        row["counter_error"] = str(exc)
    return row


def run_case(host, token, case, args, folder):
    r, q, clock, fps = case
    label = f"{NAMES[r]}-Q{q}-{clock}MHz-{fps}fps"
    row = {"label": label, "requested": dict(zip(FIELDS, case)), "captures": [], "errors": []}
    print(f"Testing {label}", flush=True)
    try:
        idle(host)
        row["settings"] = request(host, "/api/settings", token, row["requested"])
        if any(row["settings"][k] != v for k, v in row["requested"].items()):
            raise RuntimeError("Settings did not match request")
        time.sleep(10)
        row["network_before"] = request(host, "/api/network")
        for i in range(args.captures):
            for attempt in range(2):
                try:
                    idle(host)
                    capture = request(host, "/api/benchmark", token)
                    row["captures"].append(capture)
                    break
                except Exception as exc:
                    row["errors"].append(f"capture {i+1} attempt {attempt+1}: {exc}")
                    if attempt == 0:
                        time.sleep(3)
        if row["captures"]:
            row["median_capture_fps"] = statistics.median(c["capture_only_fps"] for c in row["captures"])
        idle(host)
        row["stream"] = decode(host, args.seconds, folder / (label + "-ffmpeg.log"))
        row["network_after"] = request(host, "/api/network")
        row["settings_after"] = request(host, "/api/settings")
    except Exception as exc:
        row["errors"].append(str(exc))
    finally:
        (folder / (label + ".json")).write_text(json.dumps(row, indent=2) + "\n")
    return row


def summary(rows):
    lines = ["Mode                      Capture   Decode  Warnings   Sent KB  Status"]
    for row in rows:
        stream = row.get("stream", {})
        cap = row.get("median_capture_fps")
        size = stream.get("mean_sent_jpeg_bytes")
        status = stream.get("status", "failed")
        if row["errors"] or stream.get("counter_error"):
            status += "/errors"
        if stream.get("warning_lines"):
            status += "/warnings"
        if stream.get("counter_delta", {}).get("fastcam_failed_frames_total", 0):
            status += "/send-fail"
        lines.append(f"{row['label']:<26} {cap if cap is not None else '-':>7} "
                     f"{stream.get('wall_fps', '-'):>8} {stream.get('warning_lines', '-'):>9} "
                     f"{round(size/1000,1) if size is not None else '-':>9}  {status}")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--preset", choices=("quick", "full"), default="quick")
    p.add_argument("--label", default="quality")
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--captures", type=int, default=3)
    p.add_argument("--output", type=Path, default=Path("benchmark-results"))
    a = p.parse_args()
    if not 10 <= a.seconds <= 600 or not 1 <= a.captures <= 5:
        p.error("seconds 10–600; captures 1–5")
    if not a.label or not all(c.isascii() and (c.isalnum() or c in "-_") for c in a.label):
        p.error("label must contain only ASCII letters, numbers, hyphens or underscores")
    if not shutil.which("ffmpeg"):
        p.error("ffmpeg is required")
    token = os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam token: ")
    idle(a.host)
    initial = request(a.host, "/api/settings")
    original = {k: initial[k] for k in FIELDS}
    folder = a.output / (a.label + "-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    folder.mkdir(parents=True)
    (folder / "initial.json").write_text(json.dumps({"settings": initial, "network": request(a.host, "/api/network")}, indent=2))
    rows = []
    try:
        for case in (QUICK if a.preset == "quick" else FULL):
            rows.append(run_case(a.host, token, case, a, folder))
            print(summary(rows[-1:]), flush=True)
            time.sleep(10)
    finally:
        try:
            idle(a.host)
            request(a.host, "/api/settings", token, original)
        except Exception as exc:
            print(f"WARNING: settings restoration failed: {exc}", flush=True)
        report = summary(rows)
        (folder / "summary.txt").write_text(report + "\n")
        print("\n" + report + "\nSaved: " + str(folder), flush=True)


if __name__ == "__main__":
    main()
