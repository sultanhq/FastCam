#!/usr/bin/env python3
"""Verify the optional integrity layer, with pinned-source checks when available."""
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import camera_diagnostics as diag
import camera_lifecycle as lifecycle
import dma_ring
import jpeg_buffer
from packed_dma import git_blob_sha


class IntegrityPatchTest(unittest.TestCase):
    def test_anchors_roundtrip_and_refusal(self):
        # Arrange - independent exact anchors, including both SOI branches.
        source = "\n/* separator */\n".join(old for old, _, n in
            diag.INTEGRITY_REPLACEMENTS for _ in range(n))
        # Act
        patched = diag.integrity_transform(source)
        # Assert
        self.assertIn(diag.INTEGRITY_MARKER, patched)
        self.assertEqual(diag.integrity_transform(patched, undo=True), source)
        old = diag.INTEGRITY_REPLACEMENTS[0][0]
        for invalid in (source.replace(old, "/* missing */"), source+"\n"+old):
            with self.assertRaises(ValueError):
                diag.integrity_transform(invalid)

    def test_incompatible_mode(self):
        # Arrange - integrity requires enqueue timestamps.
        # Act / Assert
        with self.assertRaises(ValueError):
            diag.transform("", contention=False, integrity=True)

    @unittest.skipUnless(shutil.which("cc"), "host C compiler not available")
    def test_counter_semantics_and_timer_wrap(self):
        # Arrange - compile the actual injected task-context helpers against
        # minimal timer/queue/locking stubs; no emulated camera data path.
        declaration = diag.INTEGRITY_REPLACEMENTS[0][1].split(
            "static uint32_t fc_contention[12];",1)[1]
        helpers = diag.INTEGRITY_REPLACEMENTS[1][1].split(
            "static inline size_t fc_timed_copy",1)[0]
        program = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <assert.h>
typedef struct { unsigned event_queue; } cam_obj_t;
static int fc_diag_mux;
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
static int64_t now_us;
static unsigned uxQueueMessagesWaiting(unsigned queue) { return queue; }
static int64_t esp_timer_get_time(void) { return now_us; }
""" + declaration + helpers + r"""
int main(void) {
    cam_obj_t cam = {3};
    uint32_t out[11];
    // Arrange - first rejected marker is absent; 32-bit enqueue clock wraps.
    now_us = (int64_t)UINT32_MAX + 101;
    // Act
    fc_integrity_soi(&cam, -1, UINT32_MAX-99);
    // Assert
    fastcam_driver_integrity(out);
    assert(out[0]==1 && out[1]==0 && out[3]==200 && out[4]==0 && out[5]==3);
    // Arrange - shifted marker at offset 7, older event, lower backlog.
    cam.event_queue=1;
    now_us=2000;
    // Act
    fc_integrity_soi(&cam, 7, 500);
    fc_integrity_eoi(8192);
    fc_integrity_eoi(0);
    fc_integrity_eoi(16384);
    fc_integrity_inc(9);
    fc_integrity_inc(10);
    // Assert - separate causes, max age/backlog, actual zero minimum.
    fastcam_driver_integrity(out);
    assert(out[0]==1 && out[1]==1 && out[2]==7 && out[3]==1500);
    assert(out[4]==1 && out[5]==3 && out[6]==3 && out[7]==0 && out[8]==16384);
    assert(out[9]==1 && out[10]==1);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"test.c"; exe=Path(d)/"test"
            src.write_text(program)
            # Act / Assert - compile and run the real counter helpers.
            subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(exe)],check=True)
            subprocess.run([str(exe)],check=True)

    @unittest.skipUnless(shutil.which("cc"), "host C compiler not available")
    def test_reject_detail_bounds_and_observations(self):
        # Arrange - compile the injected helper; synthetic bounded buffers and descriptors.
        program = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <assert.h>
typedef struct { unsigned size, length, owner; } lldesc_t;
typedef struct { unsigned psram_mode; lldesc_t *dma;
    size_t dma_node_buffer_size, dma_half_buffer_size, dma_node_cnt; } cam_obj_t;
static int fc_diag_mux;
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
""" + diag.DETAIL_DECL.split("static uint32_t fc_integrity[11];",1)[1] + diag.DETAIL_HELPER + r"""
int main(void) {
    lldesc_t descriptors[5] = {{4,0,1},{4,4,0},{4,5,1},{4,4,0},{4,9,1}};
    cam_obj_t cam = {0,descriptors,4,20,5};
    uint8_t zeros[32]={0}, ones[32], short_prefix[]={255,217};
    memset(ones,255,sizeof ones);
    uint32_t out[10];
    // Act - examine up to four nodes, never the fifth.
    fc_integrity_detail(&cam,zeros,sizeof zeros);
    // Assert - categorical prefix, observation counts.
    fastcam_driver_integrity_detail(out);
    assert(out[0]==1 && out[2]==1 && out[6]==4 && out[7]==2 && out[8]==1 && out[9]==1);
    // Arrange - PSRAM uses a different ring; no descriptor reads.
    cam.psram_mode=1; cam.dma=NULL;
    // Act - short and empty prefix, no out-of-bounds access.
    fc_integrity_detail(&cam,ones,sizeof ones);
    fc_integrity_detail(&cam,short_prefix,sizeof short_prefix);
    fc_integrity_detail(&cam,NULL,0);
    // Assert
    fastcam_driver_integrity_detail(out);
    assert(out[0]==4 && out[1]==1 && out[2]==1 && out[3]==1 && out[4]==2 && out[5]==1 && out[6]==4);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"test.c"; exe=Path(d)/"test"
            src.write_text(program)
            # Act / Assert
            subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(exe)],check=True)
            subprocess.run([str(exe)],check=True)

    @unittest.skipUnless(os.environ.get("FASTCAM_CAMERA_COMPONENT"), "real component not supplied")
    def test_pinned_component_modes_and_lifecycle_roundtrip(self):
        # Arrange - actual esp32-camera v2.1.3 sources, not synthetic anchors.
        source = Path(os.environ["FASTCAM_CAMERA_COMPONENT"])
        cam = (source/"driver/cam_hal.c").read_text()
        self.assertEqual(git_blob_sha(cam), diag.UPSTREAM_BLOB)
        jpeg = jpeg_buffer.transform(cam, percent=200)
        modes = [dict(contention=False), dict(contention=True), dict(integrity=True), dict(detail=True)]
        variants = [diag.transform(jpeg, **mode) for mode in modes]
        self.assertEqual(len(set(variants)), 4)
        # Act / Assert - every mode and legacy contention can switch exactly.
        for original in [jpeg, *variants]:
            for mode, expected in zip(modes, variants):
                patched = diag.transform(original, **mode)
                self.assertEqual(patched, expected)
                self.assertEqual(diag.transform(patched), patched)
                self.assertEqual(diag.strip_diagnostics(patched), jpeg)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"cam_hal.c"
            path.write_text(jpeg)
            tool=Path(diag.__file__)
            # Act / Assert - exercise flags, including preserving the enhanced
            # state by default and reverting an existing patched checkout.
            for flags in (("--integrity-detail",), ("--integrity-detail","--check"), ("--check",), ("--integrity",), ("--integrity","--check"), ("--check",),
                          ("--contention",), ("--contention","--check"),
                          ("--no-contention",), ("--no-contention","--check"), ("--undo",)):
                subprocess.run([sys.executable,str(tool),"--driver",str(path),*flags],
                               check=True,capture_output=True,text=True)
            self.assertEqual(path.read_text(),jpeg)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for path, expected in lifecycle.PINS.items():
                original = (source/path).read_text()
                self.assertEqual(git_blob_sha(original), expected)
                target = root/path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source/path, target)
            ll = root/"target/esp32/ll_cam.c"
            ll.write_text(dma_ring.transform(ll.read_text(), ring_kib=56, block_kib=8))
            hal = root/"driver/cam_hal.c"
            for variant in variants:
                # Act - lifecycle must normalize and reverse each supported mode.
                hal.write_text(variant)
                before = {path: (root/path).read_bytes() for path in lifecycle.PINS}
                self.assertEqual(lifecycle.apply(root, "check-stock"), "stock")
                self.assertEqual(lifecycle.apply(root, "lifecycle"), "lifecycle")
                self.assertEqual(lifecycle.apply(root, "check-lifecycle"), "lifecycle")
                self.assertEqual(lifecycle.apply(root, "stock"), "stock")
                # Assert - byte-for-byte restoration of the underlying patches.
                self.assertEqual(before, {path: (root/path).read_bytes() for path in lifecycle.PINS})


if __name__ == "__main__":
    unittest.main()
