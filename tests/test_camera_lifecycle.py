#!/usr/bin/env python3
"""Source transformation policy tests; real component roundtrip in firmware CI."""
import os
import sys
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from camera_lifecycle import EDITS, PINS, inspect, normalize, transform
from camera_boundary import EDITS as BOUNDARY_EDITS, MARKER as BOUNDARY_MARKER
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
                    if path == "driver/cam_hal.c":
                        self.assertEqual(BOUNDARY_MARKER in patched, opts.get("events", False))
                        if opts.get("events"):
                            task = patched.split("static void cam_task(void *arg)", 1)[1]
                            guard = task.index("queued.generation != fc_boundary_active.generation")
                            self.assertLess(guard, task.index("fc_timed_copy"))
                            self.assertLess(task.index("fc_boundary_slots[frame_pos] = fc_boundary_active"),
                                            task.index("xQueueSend(cam_obj->frame_buffer_queue"))
                            self.assertIn("fc_boundary_fb(cam_obj, dma_buffer, FC_BOUNDARY_EOI);", patched)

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

    def test_boundary_inspection_on_real_component(self):
        # Arrange - IDF-resolved exact sources with the preferred diagnostic stack.
        root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("set FASTCAM_CAMERA_COMPONENT to exact v2.1.3 source")
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            for path in PINS:
                source = (Path(root) / path).read_bytes().decode("utf-8")
                if path == "driver/cam_hal.c":
                    source = diagnostics(jpeg(source, percent=200), events=True)
                elif path == "target/esp32/ll_cam.c":
                    source = ring(source, ring_kib=56, block_kib=8)
                dest = temp / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(source)
            # Act / Assert - inspection authorizes only canonical pinned states.
            state, changes = inspect(temp)
            self.assertEqual(state, "stock")
            for path, (_, patched) in changes.items():
                (temp / path).write_text(patched)
            self.assertEqual(inspect(temp)[0], "lifecycle")
            cam = temp / "driver/cam_hal.c"
            cam.write_text(cam.read_text() + "\n/* unexpected change */\n")
            with self.assertRaises(ValueError):
                inspect(temp)

    def test_boundary_records_host_c(self):
        # Arrange - compile the actual inserted C helpers with a minimal driver
        # stub, rather than duplicating the record arithmetic in Python.
        cc = shutil.which("cc")
        self.assertIsNotNone(cc)
        helpers = BOUNDARY_EDITS[1][1].split("static bool cam_start_frame", 1)[0]
        harness = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef struct { unsigned len; } camera_fb_t;
typedef struct { camera_fb_t fb; } frame_t;
typedef struct { unsigned frame_cnt; frame_t *frames; void *event_queue; } cam_obj_t;
static int fc_diag_mux;
#define portENTER_CRITICAL(x) ((void)(x))
#define portEXIT_CRITICAL(x) ((void)(x))
static unsigned uxQueueMessagesWaiting(void *q) { (void)q; return 2; }
static uint32_t esp_timer_get_time(void) { return 140; }
"""
        main = r"""
int main(void) {
    // Arrange - wrap the timer while a frame is in progress.
    fc_boundary_active = (fc_boundary_frame_t){
        .generation=2, .flags=7, .start_vsync=UINT32_MAX-9,
        .arm_begin=UINT32_MAX-4, .arm_end=1, .first_eof=5,
        .end_vsync=99, .end_wait=13, .blocks=9, .bytes=20480
    };
    fc_boundary_vsync = fc_boundary_active.start_vsync;
    assert(fc_boundary_vsync == UINT32_MAX-9);
    fc_boundary_generation = 2;
    assert(fc_boundary_gen() == 2);
    fc_boundary_slots[0] = fc_boundary_active;
    frame_t f[1] = {{{20480}}};
    cam_obj_t cam = {1, f, 0};
    // Act - overflow the bounded history, capture good and EOI records,
    // and simulate an event from a previous generation.
    for (unsigned i=0; i<6; i++)
        fc_boundary_fb(&cam, &f[0].fb, FC_BOUNDARY_EOI);
    for (unsigned i=0; i<6; i++)
        fc_boundary_fb(&cam, &f[0].fb, FC_BOUNDARY_GOOD);
    fc_boundary_record(FC_BOUNDARY_STALE, &fc_boundary_active, 1, 110, 3);
    uint32_t out[1 + FC_BOUNDARY_GROUPS * FC_BOUNDARY_GROUP_WORDS];
    fastcam_driver_boundary(out);
    // Assert - exact ABI, no lost totals, bounded first four records,
    // unsigned wrap-safe intervals and actual old generation.
    assert(sizeof(out)/sizeof(out[0]) == 271);
    assert(out[0] == 1);
    const uint32_t *eoi = out+1+FC_BOUNDARY_EOI*FC_BOUNDARY_GROUP_WORDS;
    assert(eoi[0] == 6 && eoi[1] == 4);
    const uint32_t *r = eoi+2;
    assert(r[0] == 2 && r[1] == 7 && r[2] == 5 && r[3] == 6);
    assert(r[4] == 10 && r[5] == 109 && r[6] == 13);
    assert(r[7] == 9 && r[8] == 20480 && r[9] == 140 && r[12] == 2);
    const uint32_t *stale = out+1+FC_BOUNDARY_STALE*FC_BOUNDARY_GROUP_WORDS;
    assert(stale[0] == 1 && stale[1] == 1 && stale[2+10] == 1);
    const uint32_t *good = out+1+FC_BOUNDARY_GOOD*FC_BOUNDARY_GROUP_WORDS;
    assert(good[0] == 4 && good[1] == 4);
    // Act / Assert - unmatched frame has unavailable flags, not valid zero timing.
    camera_fb_t unmatched = {123};
    fc_boundary_fb(&cam, &unmatched, FC_BOUNDARY_SOI);
    fastcam_driver_boundary(out);
    const uint32_t *soi = out+1+FC_BOUNDARY_SOI*FC_BOUNDARY_GROUP_WORDS;
    assert(soi[0] == 1 && soi[2+1] == 0 && soi[2+8] == 123);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "boundary.c"
            exe = Path(temp) / "boundary"
            src.write_text(harness + helpers + main)
            # Act / Assert - run the actual embedded C on the host.
            subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_stale_boundary_event_is_counted(self):
        # Arrange
        from quality_matrix import BOUNDARY_COUNTER, DIAG_KEYS, counter_delta, fault_rate, integrity_flags
        before = {"fastcam_uptime_seconds": 1, "fastcam_frames_total": 0,
                  "fastcam_failed_frames_total": 0, "fastcam_jpeg_kib_total": 0,
                  **{key: 0 for key in DIAG_KEYS}, BOUNDARY_COUNTER: 5}
        after = dict(before, fastcam_uptime_seconds=2, fastcam_frames_total=1000)
        after[BOUNDARY_COUNTER] = 7
        # Act
        delta = counter_delta(before, after)
        # Assert - dropped stale events cannot make a run look clean.
        self.assertEqual(delta[BOUNDARY_COUNTER], 2)
        self.assertEqual(fault_rate(delta, 1000), 2)
        self.assertIn("capture-integrity", integrity_flags({"capture_only": True,
                                                            "capture_counters": delta}))
        # Act / Assert - v23 evidence with a missing stale counter is unverified.
        delta.pop(BOUNDARY_COUNTER)
        self.assertIn("capture-integrity-unverified", integrity_flags({
            "capture_only": True, "capture_counters": delta,
            "metrics_after": {"fastcam_dma_boundary_config": 1},
        }))

if __name__=="__main__":
    unittest.main()
