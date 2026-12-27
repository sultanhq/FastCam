"""Prepare a private driver copy for ESPHome. Never patch a shared SDK cache."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import camera_diagnostics
import camera_lifecycle
import dma_ring
import jpeg_buffer

REVISION = "b3c2aa273a88c7debf2b1683448933ca2b28aad9"
UPSTREAM = "https://github.com/espressif/esp32-camera.git"


def patch(root):
    camera_lifecycle.apply(root, "check-stock")
    hal = root / "driver/cam_hal.c"
    ll = root / "target/esp32/ll_cam.c"
    source = jpeg_buffer.transform(hal.read_bytes().decode(), percent=200)
    source = camera_diagnostics.transform(source, integrity=True, detail=True, events=True)
    hal.write_bytes(source.encode())
    ll.write_bytes(dma_ring.transform(ll.read_bytes().decode(), block_kib=8, ring_kib=56).encode())
    camera_lifecycle.apply(root, "lifecycle")
    camera_lifecycle.apply(root, "check-lifecycle")
    # ESPHome builds without the standalone forced include. Declare the clock before diagnostics.
    hal.write_bytes(b'#include "esp_timer.h"\n' + hal.read_bytes())
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in camera_lifecycle.PINS}


def prepare(build):
    build.mkdir(parents=True, exist_ok=True)
    cache = build / "upstream.git"
    if not cache.exists():
        subprocess.run(["git", "clone", "--quiet", "--bare", "--depth=1", "--branch",
                        "v2.1.3", UPSTREAM, str(cache)], check=True)
    git = ["git", "--git-dir", str(cache)]
    revision = subprocess.check_output(git + ["rev-parse", "HEAD^{commit}"], text=True).strip()
    if revision != REVISION:
        raise ValueError("Unexpected esp32-camera revision")
    dest = build / "esp32-camera"
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        root = Path(tmp) / "source"
        root.mkdir()
        subprocess.run(git + ["--work-tree", str(root), "checkout", "-f", REVISION, "--", "."],
                       check=True)
        hashes = patch(root)
        if dest.exists():
            shutil.rmtree(dest)
        root.rename(dest)
    (build / "provenance.json").write_text(json.dumps(
        {"upstream": revision, "patched_sha256": hashes}, indent=2) + "\n")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
