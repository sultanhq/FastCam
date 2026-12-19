#!/usr/bin/env python3
"""Opt-in private JPEG samples for comparing compression against visual detail."""
import argparse
import datetime as dt
import getpass
import os
from pathlib import Path
import urllib.request

from quality_matrix import idle, request

MAX_JPEG = 2 * 1024 * 1024

def snapshot(host, token):
    req = urllib.request.Request("http://" + host + "/api/snapshot",
                                 headers={"X-FastCam-Token": token})
    with urllib.request.urlopen(req, timeout=30) as response:
        jpeg = response.read(MAX_JPEG + 1)
    if len(jpeg) > MAX_JPEG or not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
        raise RuntimeError("Invalid or oversized JPEG")
    return jpeg

def private_write(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as output:
        output.write(data)

def take_samples(host, token, folder, resolution, qualities, captures):
    idle(host)
    settings = request(host, "/api/settings")
    original = {key: settings[key] for key in ("resolution", "quality")}
    try:
        for q in qualities:
            idle(host)
            target = {"resolution": resolution, "quality": q}
            actual = request(host, "/api/settings", token, target)
            if any(actual.get(k) != v for k, v in target.items()):
                raise RuntimeError("Camera settings did not match")
            for i in range(captures):
                idle(host)
                jpeg = snapshot(host, token)
                name = folder / f"Q{q:02d}-{i+1:02d}.jpg"
                private_write(name, jpeg)
                print(f"{name}: {len(jpeg)} bytes", flush=True)
    finally:
        try:
            idle(host)
            actual = request(host, "/api/settings", token, original)
            if any(actual.get(k) != v for k, v in original.items()):
                raise RuntimeError("Original settings did not match")
        except Exception as exc:
            raise RuntimeError(f"WARNING: settings restoration failed: {exc}") from exc

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--resolution", type=int, choices=range(7), default=4)
    p.add_argument("--qualities", nargs="+", type=int, default=[10,25,30,35])
    p.add_argument("--captures", type=int, choices=range(1,4), default=1)
    p.add_argument("--output", type=Path, default=None, help="new private directory; cannot already exist")
    a = p.parse_args()
    if not 1 <= len(a.qualities) <= 6 or len(set(a.qualities)) != len(a.qualities) or any(not 0 <= q <= 63 for q in a.qualities):
        p.error("Specify 1–6 distinct Q values in 0–63")
    if not a.host or any(not (ch.isascii() and (ch.isalnum() or ch in ".-")) for ch in a.host):
        p.error("Use an IPv4 address or LAN hostname")
    token = os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam token: ")
    if not token or len(token) >= 128 or any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
        p.error("Invalid control token")
    folder = a.output or Path("quality-samples") / dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=False)
        take_samples(a.host, token, folder, a.resolution, a.qualities, a.captures)
    except (OSError, RuntimeError, ValueError) as exc:
        p.exit(1, f"{exc}\n")
    print(f"Saved private still images: {folder}\nOriginal resolution and quality restored.")

if __name__ == "__main__":
    main()
