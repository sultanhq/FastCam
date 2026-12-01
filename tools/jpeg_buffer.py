#!/usr/bin/env python3
"""Opt-in resolution-dependent JPEG buffer experiments, exact driver v2.1.3.

Run after idf.py reconfigure and before build. Custom sizes unaffected.
Without --percent the original 150% experiment is selected.
"""
import argparse
from pathlib import Path
from packed_dma import git_blob_sha
from camera_diagnostics import strip_diagnostics

UPSTREAM_BLOB = "768d93ae87c277b101ba97b28a7da8586c8ea509"
OLD = """#ifdef CONFIG_CAMERA_JPEG_MODE_FRAME_SIZE_AUTO
        cam_obj->recv_size = cam_obj->width * cam_obj->height / 5;
#else"""
def variant(percent, expression):
    return f"""#ifdef CONFIG_CAMERA_JPEG_MODE_FRAME_SIZE_AUTO
        // FastCam experimental {percent}% automatic JPEG capacity.
        cam_obj->recv_size = cam_obj->width * cam_obj->height {expression};
#else"""

VARIANTS = {
    150: variant(150, "* 3 / 10"),
    200: variant(200, "* 2 / 5"),
    250: variant(250, "/ 2"),
}
NEW = VARIANTS[150]


def transform(source, undo=False, percent=150):
    if percent not in VARIANTS:
        raise ValueError("Unsupported capacity percentage")
    matches = [(s, source.count(s)) for s in (OLD, *VARIANTS.values()) if s in source]
    if len(matches) != 1 or matches[0][1] != 1:
        raise ValueError("Unexpected JPEG allocation source; no changes made")
    return source.replace(matches[0][0], OLD if undo else VARIANTS[percent], 1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--undo", action="store_true")
    mode.add_argument("--check", action="store_true", help="Verify selected percentage without writing")
    p.add_argument("--percent", type=int, choices=sorted(VARIANTS), default=150)
    p.add_argument("--driver", type=Path,
                   default=Path("managed_components/espressif__esp32-camera/driver/cam_hal.c"))
    args = p.parse_args()
    source = args.driver.read_bytes().decode("utf-8")
    stock = transform(strip_diagnostics(source), True)
    if git_blob_sha(stock) != UPSTREAM_BLOB:
        raise SystemExit("Expected exact upstream v2.1.3 cam_hal.c; no changes made")
    if args.check:
        if strip_diagnostics(source) != transform(stock, percent=args.percent):
            raise SystemExit("Requested JPEG buffer experiment is not applied")
        print(f"{args.percent}% JPEG auto buffer patch verified")
        return
    updated = transform(source, args.undo, args.percent)
    if updated != source:
        args.driver.write_bytes(updated.encode("utf-8"))
    print("Stock JPEG buffers restored" if args.undo else f"{args.percent}% JPEG auto buffer patch applied")


if __name__ == "__main__":
    main()
