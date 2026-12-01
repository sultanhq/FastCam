#!/usr/bin/env python3
"""Original ESP32 JPEG DMA ring experiment; exact upstream v2.1.3 only.

40 KiB ring (10 x 4096 bytes), unchanged DMA block and descriptor sizes.
The driver derives its event queue from the ring count. No queue-only patch.
"""
import argparse
from pathlib import Path
from packed_dma import git_blob_sha

UPSTREAM_BLOB = "414c79595efb0425000682801012ae444dcfc17a"
OLD = """        cam->dma_half_buffer_cnt = 8;
        cam->dma_node_buffer_size = 2048;
        cam->dma_half_buffer_size = cam->dma_node_buffer_size * 2;"""
NEW = OLD.replace("dma_half_buffer_cnt = 8;", "dma_half_buffer_cnt = 10;")
BLOCK8 = OLD.replace("dma_half_buffer_cnt = 8;", "dma_half_buffer_cnt = 5;").replace("dma_node_buffer_size * 2;", "dma_node_buffer_size * 4;")


def transform(source, undo=False, block_kib=4):
    if block_kib not in (4, 8):
        raise ValueError("Unsupported DMA block size")
    matches = [(s, source.count(s)) for s in (OLD, NEW, BLOCK8) if s in source]
    if len(matches) != 1 or matches[0][1] != 1:
        raise ValueError("Unexpected DMA ring source; no changes made")
    return source.replace(matches[0][0], OLD if undo else (NEW if block_kib == 4 else BLOCK8), 1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--undo", action="store_true")
    mode.add_argument("--check", action="store_true")
    p.add_argument("--block-kib", type=int, choices=(4, 8), default=4)
    p.add_argument("--driver", type=Path,
                   default=Path("managed_components/espressif__esp32-camera/target/esp32/ll_cam.c"))
    a = p.parse_args()
    source = a.driver.read_bytes().decode("utf-8")
    stock = transform(source, True)
    if git_blob_sha(stock) != UPSTREAM_BLOB:
        raise SystemExit("Expected exact upstream v2.1.3 ll_cam.c; no changes made")
    if a.check:
        if source != transform(stock, block_kib=a.block_kib):
            raise SystemExit("40KiB DMA ring not applied")
    else:
        updated = transform(source, a.undo, a.block_kib)
        if updated != source:
            a.driver.write_bytes(updated.encode("utf-8"))
    print("Stock 32KiB DMA ring" if a.undo else f"Experimental 40KiB ring, {a.block_kib}KiB blocks verified")


if __name__ == "__main__":
    main()
