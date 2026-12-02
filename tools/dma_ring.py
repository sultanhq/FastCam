#!/usr/bin/env python3
"""Original ESP32 JPEG DMA ring experiment; exact upstream v2.1.3 only.

40 KiB ring with 4 or 8 KiB blocks; opt-in 56/64 KiB rings with 8 KiB blocks.
The driver derives its event queue from the ring count. No queue-only patch.
Descriptors remain 2 KiB. Larger ring requires more contiguous internal DMA RAM.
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


DMA64_BLOCK8 = BLOCK8.replace("dma_half_buffer_cnt = 5;", "dma_half_buffer_cnt = 8;")
DMA56_BLOCK8 = BLOCK8.replace("dma_half_buffer_cnt = 5;", "dma_half_buffer_cnt = 7;")
GEOMETRIES = {(40, 4): NEW, (40, 8): BLOCK8, (56, 8): DMA56_BLOCK8, (64, 8): DMA64_BLOCK8}


def transform(source, undo=False, block_kib=4, ring_kib=40):
    if (ring_kib, block_kib) not in GEOMETRIES:
        raise ValueError("Unsupported DMA ring/block combination")
    matches = [(s, source.count(s)) for s in (OLD, *GEOMETRIES.values()) if s in source]
    if len(matches) != 1 or matches[0][1] != 1:
        raise ValueError("Unexpected DMA ring source; no changes made")
    return source.replace(matches[0][0], OLD if undo else GEOMETRIES[(ring_kib, block_kib)], 1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--undo", action="store_true")
    mode.add_argument("--check", action="store_true")
    p.add_argument("--block-kib", type=int, choices=(4, 8), default=4)
    p.add_argument("--ring-kib", type=int, choices=(40, 56, 64), default=40)
    p.add_argument("--driver", type=Path,
                   default=Path("managed_components/espressif__esp32-camera/target/esp32/ll_cam.c"))
    a = p.parse_args()
    if (a.ring_kib, a.block_kib) not in GEOMETRIES:
        p.error("56/64KiB rings require --block-kib 8")
    source = a.driver.read_bytes().decode("utf-8")
    stock = transform(source, True)
    if git_blob_sha(stock) != UPSTREAM_BLOB:
        raise SystemExit("Expected exact upstream v2.1.3 ll_cam.c; no changes made")
    if a.check:
        if source != transform(stock, block_kib=a.block_kib, ring_kib=a.ring_kib):
            raise SystemExit(f"{a.ring_kib}KiB DMA ring with {a.block_kib}KiB blocks not applied")
    else:
        updated = transform(source, a.undo, a.block_kib, a.ring_kib)
        if updated != source:
            a.driver.write_bytes(updated.encode("utf-8"))
    print("Stock 32KiB DMA ring" if a.undo else f"Experimental {a.ring_kib}KiB ring, {a.block_kib}KiB blocks verified")


if __name__ == "__main__":
    main()
