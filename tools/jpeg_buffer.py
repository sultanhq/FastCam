#!/usr/bin/env python3
"""Opt-in 50% JPEG buffer increase for the exact esp32-camera v2.1.3 driver.

Run after idf.py reconfigure and before idf.py build. Use --undo to restore.
Only changes the automatic JPEG buffer calculation; custom sizes unaffected.
"""
import argparse
from pathlib import Path
from packed_dma import git_blob_sha

UPSTREAM_BLOB = "768d93ae87c277b101ba97b28a7da8586c8ea509"
OLD = """#ifdef CONFIG_CAMERA_JPEG_MODE_FRAME_SIZE_AUTO
        cam_obj->recv_size = cam_obj->width * cam_obj->height / 5;
#else"""
NEW = """#ifdef CONFIG_CAMERA_JPEG_MODE_FRAME_SIZE_AUTO
        // FastCam experimental 150% automatic JPEG capacity.
        cam_obj->recv_size = cam_obj->width * cam_obj->height * 3 / 10;
#else"""


def transform(source, undo=False):
    old, new = (NEW, OLD) if undo else (OLD, NEW)
    if source.count(new) == 1 and old not in source:
        return source
    if source.count(old) != 1 or new in source:
        raise ValueError("Unexpected JPEG allocation source; no changes made")
    return source.replace(old, new, 1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--undo", action="store_true")
    mode.add_argument("--check", action="store_true", help="Verify experiment is applied without writing")
    p.add_argument("--driver", type=Path,
                   default=Path("managed_components/espressif__esp32-camera/driver/cam_hal.c"))
    args = p.parse_args()
    source = args.driver.read_bytes().decode("utf-8")
    stock = transform(source, True)
    if git_blob_sha(stock) != UPSTREAM_BLOB:
        raise SystemExit("Expected exact upstream v2.1.3 cam_hal.c; no changes made")
    if args.check:
        if source != transform(stock):
            raise SystemExit("JPEG buffer experiment is not applied")
        print("150% JPEG auto buffer patch verified")
        return
    updated = transform(source, args.undo)
    if updated != source:
        args.driver.write_bytes(updated.encode("utf-8"))
    print("Stock JPEG buffers restored" if args.undo else "150% JPEG auto buffer patch applied")


if __name__ == "__main__":
    main()
