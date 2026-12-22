#!/usr/bin/env python3
"""Source transformation policy tests; real component roundtrip in firmware CI."""
import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from camera_lifecycle import EDITS, PINS, normalize, transform
from camera_diagnostics import transform as diagnostics
from dma_ring import transform as ring
from jpeg_buffer import transform as jpeg
from packed_dma import git_blob_sha

class LifecyclePatchTests(unittest.TestCase):
    def test_all_anchors_roundtrip(self):
        for path, edits in EDITS.items():
            with self.subTest(path=path):
                # Arrange - unique anchors, preserving unrelated bytes.
                original = "\n/* separator */\n".join(edit[0] for edit in edits for _ in range(edit[2] if len(edit)==3 else 1))
                # Act
                patched = transform(path,original)
                # Assert
                self.assertNotEqual(original,patched)
                self.assertEqual(transform(path,patched,undo=True),original)

    def test_unknown_anchor_rejected(self):
        # Arrange
        for path,edits in EDITS.items():
            original = "\n".join(edit[0] for edit in edits for _ in range(edit[2] if len(edit)==3 else 1))
            # Act / Assert - refuse missing and duplicated anchors.
            with self.assertRaises(ValueError):
                transform(path,original.replace(edits[0][0],"/* unknown */",1))
            with self.assertRaises(ValueError):
                transform(path,original+"\n"+edits[0][0])

    def test_pinned_driver_roundtrip_all_modes(self):
        # Arrange - real component resolved by IDF, not approximate fixtures.
        root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("set FASTCAM_CAMERA_COMPONENT to exact v2.1.3 source")
        for opts in (dict(contention=False), dict(contention=True),
                     dict(integrity=True), dict(detail=True), dict(events=True)):
            for path, sha in PINS.items():
                with self.subTest(path=path, diagnostics=opts):
                    source = (Path(root) / path).read_bytes().decode("utf-8")
                    self.assertEqual(git_blob_sha(source), sha)
                    if path == "driver/cam_hal.c":
                        source = diagnostics(jpeg(source, percent=200), **opts)
                    elif path == "target/esp32/ll_cam.c":
                        source = ring(source, ring_kib=56, block_kib=8)
                    # Act
                    patched = transform(path, source)
                    # Assert - exact round trip and pinned upstream identity.
                    self.assertEqual(transform(path, patched, undo=True), source)
                    self.assertEqual(git_blob_sha(normalize(path, source)), sha)

    def test_sensor_cache_and_failed_resolution(self):
        # Arrange
        edits = EDITS["sensors/ov2640.c"]
        source = "\n/* separator */\n".join(edit[0] for edit in edits)
        # Act
        patched = transform("sensors/ov2640.c", source)
        # Assert - only successful SCCB writes update cache, reset invalidates,
        # DSP restore does not mask original error, pixel format failure propagates.
        self.assertIn("reg_bank = res == 0 ? bank : BANK_MAX;", patched)
        self.assertIn("reg_bank = BANK_MAX; /* software reset", patched)
        self.assertIn("(void)write_reg(sensor, BANK_DSP, R_BYPASS, R_BYPASS_DSP_EN);", patched)
        self.assertIn("return set_pixformat(sensor, sensor->pixformat);", patched)
        self.assertIn("if (!ret) sensor->status.framesize = framesize;", patched)

    def test_deferred_start_precedes_only_warmup(self):
        # Arrange
        source = (Path(__file__).resolve().parents[1] / "main/main.c").read_text()
        # Act
        startup = source[source.rindex("static esp_err_t camera_open("):]
        # Assert - successful sensor config and settle before DMA starts.
        self.assertLess(startup.index("fastcam_camera_init_deferred(&c)"),
                        startup.index("sensor->set_special_effect"))
        self.assertLess(startup.index("FC_PHASE_AFTER_SETTLE"),
                        startup.index("fastcam_camera_start_deferred();"))
        self.assertLess(startup.index("fastcam_camera_start_deferred();"),
                        startup.index("esp_camera_fb_get()"))

    def test_recovery_stops_before_reset_and_waits_for_new_event(self):
        # Arrange
        edits = EDITS["driver/cam_hal.c"]
        source = "\n/* separator */\n".join(
            edit[0] for edit in edits for _ in range(edit[2] if len(edit)==3 else 1))
        # Act
        patched = transform("driver/cam_hal.c", source)
        # Assert - recovery stops DMA before discarding event backlog;
        # an overflowing ISR cannot publish or restart an incomplete frame.
        abort = patched.split("static void fc_abort_frame(", 1)[1].split("static bool cam_start_frame", 1)[0]
        self.assertLess(abort.index("ll_cam_stop(cam)"), abort.index("xQueueReset"))
        self.assertLess(abort.index("xQueueReset"), abort.index("__atomic_store_n(&fc_recovery_pending, 0"))
        self.assertIn("!fc_recovery_requested() && ll_cam_start", patched)
        self.assertIn("continue; /* incomplete DMA frame must not be published */", patched)
        self.assertIn("continue; /* wait for a new VSYNC, never replay backlog */", patched)

if __name__=="__main__":
    unittest.main()
