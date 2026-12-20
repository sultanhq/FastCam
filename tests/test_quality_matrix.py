import sys
import json
import tempfile
import unittest
from unittest.mock import patch
import os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import quality_matrix as qm
from quality_matrix import compare, parse_progress, counter_delta, summary, repeat_summary, STABILITY, wifi_flags, memory_flags
from dma_ring import OLD, NEW, BLOCK8, DMA56_BLOCK8, DMA64_BLOCK8, transform
from camera_diagnostics import (REPLACEMENTS, SAMPLE_REPLACEMENTS,
                                LEGACY_SAMPLE_REPLACEMENTS, transform as diag_transform)


class MatrixTest(unittest.TestCase):
    def test_adaptive_overrides_restore_after_failure(self):
        # Arrange - v0.8.21.15 camera with a previous priority/cap.
        settings={"resolution":4,"quality":10,"xclk":24,"fps":15,
                  "adaptive_bandwidth_config":True,"adaptive_priority":50,"adaptive_max_quality":25}
        override={"adaptive_priority":100,"adaptive_max_quality":35}
        original={k:settings[k] for k in (*qm.FIELDS,*override)}
        with tempfile.TemporaryDirectory() as folder, patch.object(sys,"argv",[
            "quality_matrix.py","camera.local","--preset","integrity","--adaptive-priority","100",
            "--adaptive-max-quality","35","--output",folder]), patch.dict(os.environ,{"FASTCAM_TOKEN":"test"}), \
            patch.object(qm.shutil,"which",return_value="/fake/ffmpeg"), patch.object(qm,"idle"), \
            patch.object(qm,"request",side_effect=[settings,{},override,original]) as req, \
            patch.object(qm,"run_case",side_effect=RuntimeError("test failure")):
            # Act / Assert - restore temporary quality settings even on error.
            with self.assertRaisesRegex(RuntimeError,"test failure"):
                qm.main()
            self.assertEqual(req.call_args_list[2].args,("camera.local","/api/settings","test",override))
            self.assertEqual(req.call_args.args,("camera.local","/api/settings","test",original))

    def test_compare_repeated_baseline(self):
        # Arrange - repeated baseline including one failed window.
        def row(fps, status="completed_window"):
            return {"label":"UXGA", "stream":{"wall_fps":fps,"status":status,"warning_lines":0}}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for i, old in enumerate((row(5),row(9),row(0,"failed_or_short")),1):
                sub = root / f"round-{i:02d}"
                sub.mkdir()
                (sub/"UXGA-15fps.json").write_text(json.dumps(old))
            # Act
            result = compare([row(12)],root)
            # Assert - failed window excluded; median not last file.
            self.assertIn("7.000 -> 12.000 FPS",result)
            self.assertIn("baseline n=2",result)
            self.assertIn("5.000–9.000",result)
            self.assertIn("No matching results",compare([row(0,"failed_or_short")],root))

    def test_progress(self):
        # Arrange
        data = "frame=0\nprogress=continue\nframe=31\nframe=broken\nframe=60\nprogress=end\n"
        # Act / Assert
        self.assertEqual(parse_progress(data), 60)
        self.assertEqual(parse_progress("progress=end\n"), 0)

    def test_counters_and_reset(self):
        # Arrange
        before = dict(fastcam_uptime_seconds=100, fastcam_frames_total=50,
                      fastcam_failed_frames_total=2, fastcam_jpeg_kib_total=500)
        after = dict(before, fastcam_uptime_seconds=160, fastcam_frames_total=650,
                     fastcam_jpeg_kib_total=60500)
        # Act
        delta = counter_delta(before, after)
        # Assert
        self.assertEqual(delta["fastcam_frames_total"], 600)
        with self.assertRaises(ValueError):
            counter_delta(before, dict(after, fastcam_uptime_seconds=1))

    def test_wifi_flags(self):
        # Arrange - weak connection, AP change and a disconnect within the window.
        row = {"network_before": {"connected": True, "rssi": -78, "bssid": "a"},
               "network_after": {"connected": True, "rssi": -50, "bssid": "b"},
               "stream": {"counter_delta": {"fastcam_wifi_disconnects_total": 1}}}
        # Act
        flags = wifi_flags(row)
        # Assert
        self.assertEqual(flags, ["weak-wifi", "ap-changed", "wifi-disconnect"])

    def test_wifi_flags_legacy_and_transient_change(self):
        # Arrange - absent metrics are not a signal of failure; AP can change and return.
        row = {"stream": {"counter_delta": {"fastcam_wifi_ap_changes_total": 2}}}
        # Act
        flags = wifi_flags(row)
        # Assert
        self.assertEqual(flags, ["ap-changed"])
        self.assertEqual(wifi_flags({}), [])
        self.assertEqual(wifi_flags({"network_before": {"connected": False, "rssi": -90}}), [])

    def test_wifi_flags_capture_phase(self):
        # Arrange - Wi-Fi changes AP and returns during capture, then streams cleanly.
        endpoint = {"connected": True, "rssi": -50, "bssid": "a"}
        row = {"label": "UXGA", "errors": [],
               "network_before": dict(endpoint), "network_after": dict(endpoint),
               "capture_counters": {"fastcam_wifi_disconnects_total": 2,
                                    "fastcam_wifi_ap_changes_total": 2},
               "stream": {"status": "completed_window", "counter_delta": {
                   "fastcam_wifi_disconnects_total": 0, "fastcam_wifi_ap_changes_total": 0}}}
        # Act
        flags = wifi_flags(row)
        report = summary([row])
        # Assert
        self.assertEqual(flags, ["ap-changed", "wifi-disconnect"])
        self.assertIn("/ap-changed/wifi-disconnect", report)

    def test_wifi_flags_between_phases(self):
        # Arrange - endpoint counters record events missed by both measurement windows.
        row = {"network_before": {"wifi_disconnects_total": 2, "wifi_ap_changes_total": 1},
               "network_after": {"wifi_disconnects_total": 4, "wifi_ap_changes_total": 3}}
        # Act
        flags = wifi_flags(row)
        # Assert
        self.assertEqual(flags, ["ap-changed", "wifi-disconnect"])

    def test_wifi_counter_delta(self):
        # Arrange
        before = dict(fastcam_uptime_seconds=10, fastcam_frames_total=0,
                      fastcam_failed_frames_total=0, fastcam_jpeg_kib_total=0,
                      fastcam_wifi_disconnects_total=3)
        after = dict(before, fastcam_wifi_disconnects_total=5)
        # Act
        delta = counter_delta(before, after)
        # Assert
        self.assertEqual(delta["fastcam_wifi_disconnects_total"], 2)
        self.assertNotIn("fastcam_wifi_ap_changes_total", delta)

    def test_allocation_failure_guard(self):
        # Arrange - one new failure during the stream.
        row = {"stream": {"metrics_before": {"fastcam_alloc_failures_total": 2},
                          "metrics_after": {"fastcam_alloc_failures_total": 3}}}
        # Act
        flags = memory_flags(row)
        # Assert - fail only on new observed failures, not legacy counters.
        self.assertIn("allocation-failure", flags)
        row["stream"]["metrics_before"]["fastcam_alloc_failures_total"] = 3
        self.assertNotIn("allocation-failure", memory_flags(row))

    def test_memory_flags(self):
        # Arrange - boot floor, sampled live heap and stack below test thresholds.
        row = {"label": "UXGA", "errors": [], "stream": {
            "status": "completed_window", "counter_delta": {"fastcam_frames_total": 100},
            "metrics_after": {"fastcam_min_free_internal_heap_bytes": 907,
                              "fastcam_stream_heap_samples": 4,
                              "fastcam_stream_heap_min_bytes": 4096,
                              "fastcam_video_stack_sampled": 1,
                              "fastcam_video_stack_high_water": 1024}}}
        # Act
        flags = memory_flags(row)
        # Assert
        self.assertEqual(flags, ["low-boot-heap", "low-stream-heap", "low-video-stack"])
        self.assertIn("/low-boot-heap/low-stream-heap/low-video-stack", summary([row]))

    def test_experimental_stack_guards(self):
        # Arrange - reduced auxiliary stacks and diagnostic response.
        row = {"network_after": {"telemetry_stack_config_bytes": 2048,
                                 "led_stack_config_bytes": 1536,
                                 "tx_diagnostics": True},
               "stream": {"metrics_after": {
                   "fastcam_telemetry_stack_high_water": 900,
                   "fastcam_led_stack_high_water": 500,
                   "fastcam_control_stack_high_water": 700}}}
        # Act / Assert - only low experimental watermarks flag.
        self.assertEqual(memory_flags(row), ["low-led-stack", "low-control-stack"])
        # Act / Assert - unknown reduced-stack watermark is not accepted.
        del row["stream"]["metrics_after"]["fastcam_telemetry_stack_high_water"]
        self.assertEqual(memory_flags(row), ["low-telemetry-stack", "low-led-stack", "low-control-stack"])
        # Act / Assert - default settings preserve older behavior.
        row["network_after"] = {}
        self.assertEqual(memory_flags(row), [])

    def test_memory_flags_legacy_and_stale(self):
        # Arrange - missing metrics and an old sample from a stream that sent no frames.
        row = {"stream": {"counter_delta": {"fastcam_frames_total": 0},
                          "metrics_after": {"fastcam_stream_heap_samples": 3,
                                            "fastcam_stream_heap_min_bytes": 0}}}
        # Act / Assert
        self.assertEqual(memory_flags({}), [])
        self.assertEqual(memory_flags(row), [])
        row["stream"]["counter_delta"]["fastcam_frames_total"] = 1
        self.assertEqual(memory_flags(row), ["low-stream-heap"])
        row["stream"]["metrics_after"]["fastcam_stream_heap_min_bytes"] = 8192
        self.assertEqual(memory_flags(row), [])

    def test_failed_case_summary(self):
        # Arrange
        row = {"label": "UXGA-Q10", "errors": ["HTTP 503"]}
        # Act / Assert
        self.assertIn("failed/errors", summary([row]))

    def test_diagnostics_roundtrip(self):
        # Arrange - synthetic exact error sites.
        source = "\n".join("\n".join([old] * count) for old, new, count in REPLACEMENTS + SAMPLE_REPLACEMENTS[1:])
        # Act
        patched = diag_transform(source)
        # Assert
        self.assertEqual(diag_transform(patched), patched)
        self.assertEqual(diag_transform(patched, undo=True), source)

    def test_repeat_summary(self):
        # Arrange - two completed windows and one early failure.
        def row(fps, status):
            return {"label": "UXGA", "stream": {"wall_fps": fps, "status": status}}
        rounds = [[row(12.0, "completed_window")], [row(6.0, "completed_window")],
                  [row(0.0, "failed_or_short")]]
        # Act
        report = repeat_summary(rounds)
        # Assert
        self.assertIn("2/3 completed", report)
        self.assertIn("6.000/9.000/12.000 FPS", report)
        self.assertEqual(len(STABILITY), len(set(STABILITY)))

    def test_diagnostics_migrate_legacy(self):
        # Arrange - previous patch and exact unmodified sampling sites.
        source = "\n".join("\n".join([old] * count) for old, new, count in REPLACEMENTS + SAMPLE_REPLACEMENTS[1:])
        legacy = source
        for old, new, count in REPLACEMENTS:
            legacy = legacy.replace(old, new)
        # Act
        patched = diag_transform(legacy)
        # Assert
        self.assertEqual(patched, diag_transform(source))
        self.assertEqual(diag_transform(patched, undo=True), source)

    def test_diagnostics_migrate_previous_sampled_patch(self):
        # Arrange - exact earlier sampled diagnostic replacement set.
        source = "\n".join("\n".join([old] * count) for old, new, count
                           in REPLACEMENTS + SAMPLE_REPLACEMENTS[1:])
        legacy = source
        for old, new, count in REPLACEMENTS + LEGACY_SAMPLE_REPLACEMENTS:
            legacy = legacy.replace(old, new)
        # Act
        patched = diag_transform(legacy)
        # Assert
        self.assertEqual(patched, diag_transform(source))
        self.assertEqual(diag_transform(patched), patched)
        self.assertEqual(diag_transform(patched, undo=True), source)
        sample_path = SAMPLE_REPLACEMENTS[2][1]
        self.assertEqual(sample_path.count("portENTER_CRITICAL(&fc_diag_mux)"), 1)
        self.assertIn("fc_sample_pending = uxQueueMessagesWaiting", sample_path)

    def test_dma_block_switch(self):
        # Arrange
        source = "prefix\n" + OLD + "\nsuffix"
        # Act
        patched = transform(transform(source), block_kib=8)
        # Assert
        self.assertIn(BLOCK8, patched)
        self.assertEqual(transform(patched), transform(source))
        self.assertEqual(transform(patched, undo=True), source)

    def test_dma64_switch_and_rollback(self):
        # Arrange - each existing geometry including unmodified upstream.
        source = "prefix\n" + OLD + "\nsuffix"
        for original in (OLD, NEW, BLOCK8, DMA64_BLOCK8):
            with self.subTest(original=original):
                existing = source.replace(OLD, original)
                # Act
                patched = transform(existing, block_kib=8, ring_kib=64)
                # Assert
                self.assertEqual(patched, source.replace(OLD, DMA64_BLOCK8))
                self.assertIn("dma_half_buffer_cnt = 8;", patched)
                self.assertIn("dma_half_buffer_size = cam->dma_node_buffer_size * 4;", patched)
                self.assertEqual(transform(patched, block_kib=8, ring_kib=64), patched)
                self.assertEqual(transform(patched, block_kib=8), source.replace(OLD, BLOCK8))
                self.assertEqual(transform(patched, undo=True), source)

    def test_dma56_switch_and_rollback(self):
        # Arrange - each previously supported ring plus the new geometry.
        source = "prefix\n" + OLD + "\nsuffix"
        for original in (OLD, NEW, BLOCK8, DMA56_BLOCK8, DMA64_BLOCK8):
            with self.subTest(original=original):
                existing = source.replace(OLD, original)
                # Act
                patched = transform(existing, block_kib=8, ring_kib=56)
                # Assert
                self.assertEqual(patched, source.replace(OLD, DMA56_BLOCK8))
                self.assertIn("dma_half_buffer_cnt = 7;", patched)
                self.assertIn("dma_half_buffer_size = cam->dma_node_buffer_size * 4;", patched)
                self.assertEqual(transform(patched, block_kib=8, ring_kib=56), patched)
                self.assertEqual(transform(patched, block_kib=8, ring_kib=64),
                                 source.replace(OLD, DMA64_BLOCK8))
                self.assertEqual(transform(patched, block_kib=8), source.replace(OLD, BLOCK8))
                self.assertEqual(transform(patched, undo=True), source)
        with self.assertRaises(ValueError):
            transform(source, ring_kib=56)
        with self.assertRaises(ValueError):
            transform(source + DMA56_BLOCK8, ring_kib=56, block_kib=8)

    def test_dma64_invalid_geometry_and_duplicate(self):
        # Arrange
        source = "prefix\n" + OLD + "\nsuffix"
        # Act / Assert
        with self.assertRaises(ValueError):
            transform(source, ring_kib=64)
        with self.assertRaises(ValueError):
            transform(source + DMA64_BLOCK8, ring_kib=64, block_kib=8)
        with self.assertRaises(ValueError):
            transform(source, ring_kib=48, block_kib=8)

    def test_ring_roundtrip(self):
        # Arrange
        source = "prefix\n" + OLD + "\nsuffix"
        # Act
        patched = transform(source)
        # Assert
        self.assertEqual(patched, source.replace(OLD, NEW))
        self.assertEqual(transform(patched), patched)
        self.assertEqual(transform(patched, True), source)
        with self.assertRaises(ValueError):
            transform("different driver")
        with self.assertRaises(ValueError):
            transform(OLD + "\n" + OLD)


class QualityMatrixTests(unittest.TestCase):
    def test_capture_fault_separate_from_stream(self):
        # Arrange - camera-only SOI errors with otherwise clean streaming.
        counters = dict.fromkeys(qm.DIAG_KEYS, 0)
        row = {"capture_counters": dict(counters), "stream": {"counter_delta": counters}}
        row["capture_counters"]["fastcam_jpeg_bad_soi_total"] = 4
        # Act
        flags = qm.integrity_flags(row)
        # Assert
        self.assertEqual(flags, ["capture-integrity"])

    def test_stream_fault_and_missing_counters(self):
        # Arrange - streaming DMA overflow and missing capture counters.
        row = {"stream": {"counter_delta": {"fastcam_dma_eof_overflows_total": 2}}}
        # Act
        flags = qm.integrity_flags(row)
        # Assert
        self.assertEqual(flags, ["capture-integrity-unverified", "stream-integrity",
                                 "stream-integrity-unverified"])

    def test_startup_detail_ignores_stale_metrics(self):
        # Arrange - a failed stream with stale metrics from an earlier run.
        row = {"stream": {"counter_delta": {"fastcam_frames_total": 0},
                          "metrics_after": {"fastcam_adaptive_startup_preflight_config": 1,
                                            "fastcam_startup_healthy_window": 1}}}
        # Act
        detail = qm.startup_detail(row)
        # Assert
        self.assertIsNone(detail)

    def test_startup_detail_healthy_flag_and_time(self):
        # Arrange - valid current stream, but no confirmed healthy window.
        row = {"stream": {"counter_delta": {"fastcam_frames_total": 1},
                          "metrics_after": {"fastcam_adaptive_startup_preflight_config": 1,
                                            "fastcam_startup_initial_quality": 16,
                                            "fastcam_startup_healthy_window": 0,
                                            "fastcam_startup_healthy_window_ms": 0}}}
        # Act
        detail = qm.startup_detail(row)
        # Assert
        self.assertIn("initial Q16", detail)
        self.assertIn("healthy=not confirmed", detail)
        self.assertNotIn("(0 ms)", detail)
        # Arrange - a confirmed healthy window.
        row["stream"]["metrics_after"].update(fastcam_startup_healthy_window=1,
                                              fastcam_startup_healthy_window_ms=1100)
        # Act / Assert
        self.assertIn("healthy=yes (1100 ms)", qm.startup_detail(row))

    def test_uxga_preset_preserves_requested_modes(self):
        # Arrange / Act - focused preset skips SVGA and XGA.
        # Assert
        self.assertEqual(qm.UXGA, [(4, 10, 24, 15), (4, 8, 20, 12)])


    def test_quality_override_uses_requested_q_and_restores_settings(self):
        # Arrange - fixed quality override on the focused UXGA preset.
        settings = {"resolution": 2, "quality": 10, "xclk": 24, "fps": 15,
                    "adaptive_bandwidth_config": True, "adaptive_priority": 50,
                    "adaptive_max_quality": 25}
        row = {"label": "UXGA", "errors": [], "stream": {}}
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, "argv", [
            "quality_matrix.py", "camera.local", "--preset", "uxga", "--quality", "25",
            "--adaptive-priority", "0", "--output", folder]), patch.dict(os.environ, {"FASTCAM_TOKEN": "test"}), \
            patch.object(qm.shutil, "which", return_value="/fake/ffmpeg"), patch.object(qm, "idle"), \
            patch.object(qm, "request", side_effect=[settings, {}, {"adaptive_priority": 0}, settings]) as req, \
            patch.object(qm, "run_case", return_value=row) as run, patch.object(qm.time, "sleep"):
            # Act
            qm.main()
            # Assert - both focused cases receive Q25 and original settings restored.
            self.assertEqual([call.args[2] for call in run.call_args_list],
                             [(4, 25, 24, 15), (4, 25, 20, 12)])
            self.assertEqual(req.call_args.args[3],
                             {k: settings[k] for k in (*qm.FIELDS, "adaptive_priority")})


if __name__ == "__main__":
    unittest.main()
