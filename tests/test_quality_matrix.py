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
    def test_v28_correlates_within_current_claim_only(self):
        # Arrange - five slow starts, four retained. Same generation alone is ambiguous.
        p = "fastcam_dma_v28_"
        b = "fastcam_dma_boundary_soi_"
        s = {p+"config":1,p+"task_cpu_plus_one":2,p+"gpio_cpu_plus_one":2,p+"priority":23,
             p+"stored":4,"fastcam_dma_arm_gt3000_us":5,"fastcam_dma_arm_samples":99,
             b+"stored":2,b+"total":2,"fastcam_stream_session_id":4}
        for i in range(4):
            base = p+str(i)+"_"
            s.update({base+"generation":13649+i,base+"vsync_to_arm_us":3937,
                      base+"start_vsync_us_low32":100+i,base+"sender_to_dequeue_us":3806,
                      base+"dequeue_to_lock_us":120,base+"lock_wait_us":11,
                      base+"start_us":23,base+"tail_copy_us":62})
            if i < 2:
                s.update({b+str(i)+"_generation":13649+i,b+str(i)+"_vsync_to_arm_us":3937,
                          b+str(i)+"_start_vsync_us_low32":100})
        stream = dict(metrics_before={"fastcam_stream_session_id":3},metrics_after=s,
                      counter_delta={"fastcam_frames_total":80})
        # Act - replay a stale session then corrupt an individual timing stage.
        valid = qm.v28_stream_trace(stream)
        s["fastcam_stream_session_id"] = 3
        stale = qm.v28_stream_trace(stream)
        s[p+"1_lock_wait_us"] = 12
        invalid = qm.v28_trace(s)
        # Assert - only a full timestamp/generation/latency match counts.
        self.assertIn("stored=4, SOI matches in stored records=1/2",valid)
        self.assertIsNone(stale)
        self.assertIsNone(invalid)

    def test_v27_failed_open_and_guard_detail(self):
        # Arrange - replay v26 dark 503 followed by a full window with ring faults.
        def row(session,guards):
            return dict(label="UXGA",errors=[],capture_counters={qm.V26_COUNTERS[1]:0},
                        stream=dict(metrics_before={"fastcam_stream_session_id":1},
                                    metrics_after={"fastcam_stream_session_id":session},
                                    counter_delta={qm.V26_COUNTERS[1]:guards}))
        # Act
        failed=summary([row(1,0)])
        completed=summary([row(2,115)])
        # Assert - stale stream data is identified and capture/stream never conflated.
        self.assertIn("No new stream session",failed)
        self.assertNotIn("No new stream session",completed)
        self.assertIn("dma_v26_ring_guard=115",completed)
        self.assertIn("dma_v26_ring_guard=0",completed)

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

    def test_v29_per_claim_readback_and_payload_comparison(self):
        # Arrange - same settings, different payloads, independently verified claims.
        p=qm.V29
        sample={p+"config":1,p+"qs_plus_one":17,p+"dqt":123}
        row=dict(label="UXGA",requested={"quality":16},settings={"firmware":"0.8.21.29"},
                 requested_captures=1,capture_sessions=[{"diagnostics":sample.copy()}],
                 metrics_before=sample,metrics_after=sample,capture_counters=dict.fromkeys(qm.V29_COUNTERS,0),
                 stream=dict(status="completed_window",wall_fps=11.311,mean_sent_jpeg_bytes=139934))
        with tempfile.TemporaryDirectory() as folder:
            old=dict(label="UXGA",stream=dict(status="completed_window",wall_fps=14.82,mean_sent_jpeg_bytes=65307))
            (Path(folder)/"oldfps.json").write_text(json.dumps(old))
            # Act - corrupt only the first claim and record a guard breach.
            report=compare([row],Path(folder))
            verified=qm.v29_verified(row,"capture")
            row["capture_sessions"][0]["diagnostics"][p+"qs_plus_one"]=9
            row["capture_counters"][p+"post_low_total"]=1
            flags=qm.integrity_flags(row)
            # Assert - never infer equivalent work from labels or reuse last readback.
            self.assertTrue(verified)
            self.assertIn("different payload load",report)
            self.assertIn("capture-v29-unverified",flags)
            self.assertIn("capture-integrity",flags)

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

    def test_capture_only_stack_guard_uses_real_metrics(self):
        # Arrange - no stream, but successful capture metrics and TX diagnostics.
        row = {"capture_only": True, "network_after": {"tx_diagnostics": True},
               "metrics_before": {"fastcam_alloc_failures_total": 0},
               "metrics_after": {"fastcam_control_stack_high_water": 1200,
                                 "fastcam_video_stack_sampled": 1,
                                 "fastcam_video_stack_high_water": 2000,
                                 "fastcam_alloc_failures_total": 0}}
        # Act / Assert - a healthy measured stack must not stop the matrix.
        self.assertEqual(memory_flags(row), [])
        # Act / Assert - low measured and missing control stack still fail closed.
        row["metrics_after"]["fastcam_control_stack_high_water"] = 767
        self.assertEqual(memory_flags(row), ["low-control-stack"])
        del row["metrics_after"]["fastcam_control_stack_high_water"]
        self.assertEqual(memory_flags(row), ["low-control-stack"])
        # Act / Assert - the capture-only allocation failure check also works.
        row["metrics_after"]["fastcam_alloc_failures_total"] = 1
        self.assertEqual(memory_flags(row), ["allocation-failure", "low-control-stack"])

    def test_v26_heap_floor_and_terminal_write(self):
        # Arrange - a complete runner window, matching session and late write.
        stream={"status":"completed_window","requested_seconds":300,"exit_code":255,
                "runner_sigint":True,"counter_delta":{"fastcam_frames_total":100},
                "metrics_before":{"fastcam_stream_session_id":5},
                "metrics_after":{"fastcam_stream_session_id":6,"fastcam_stream_end_reason":2,
                    "fastcam_stream_elapsed_ms":300123,"fastcam_stream_tx_heap_stops":0,
                    "fastcam_stream_heap_samples":10,"fastcam_stream_heap_min_bytes":17000,
                    "fastcam_stream_fine_heap_samples":100,"fastcam_stream_fine_heap_min_bytes":16383,
                    "fastcam_min_free_internal_heap_bytes":15000}}
        # Act / Assert - 16 KiB gate and correlated end are independent.
        self.assertEqual(memory_flags({"stream":stream}),["low-boot-heap","low-stream-fine-heap"])
        self.assertTrue(qm.terminal_write_verified(stream))
        # Arrange - premature write or pressure termination.
        for key,val in (("fastcam_stream_elapsed_ms",10000),("fastcam_stream_end_reason",5),
                        ("fastcam_stream_session_id",7),("fastcam_stream_tx_heap_stops",1)):
            before=stream["metrics_after"][key]
            stream["metrics_after"][key]=val
            # Act / Assert - never excuse the wrong session or failure reason.
            self.assertFalse(qm.terminal_write_verified(stream))
            stream["metrics_after"][key]=before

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
        row["stream"]["metrics_after"]["fastcam_stream_heap_min_bytes"] = 16384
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


class IntegrityEventTests(unittest.TestCase):
    def test_bounded_event_patch_roundtrip(self):
        from camera_diagnostics import EVENT_REPLACEMENTS, event_transform
        # Arrange - exact sites in an existing reject-detail source.
        source = "\n".join("\n".join([old] * count) for old, new, count in EVENT_REPLACEMENTS)
        # Act
        patched = event_transform(source)
        # Assert - no ISR additions and bounded first eight records.
        self.assertIn("#define FC_EVENT_RECORDS 8", patched)
        self.assertIn("fc_events[1] < FC_EVENT_RECORDS", patched)
        self.assertNotIn("portENTER_CRITICAL_ISR", patched)
        self.assertEqual(event_transform(patched, undo=True), source)
        with self.assertRaises(ValueError):
            event_transform(source.replace("cam_event = queued.event;", ""))

    def test_event_records_cap_and_timestamp_wrap(self):
        import shutil
        import subprocess
        from camera_diagnostics import EVENT_REPLACEMENTS, EVENT_MARKER
        compiler = shutil.which("cc")
        if not compiler:
            self.skipTest("host C compiler unavailable")
        # Arrange - compile the actual generated record helper with host stubs.
        helper = EVENT_REPLACEMENTS[0][1].split(EVENT_MARKER, 1)[1]
        preamble = r"""
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <assert.h>
typedef struct { void *event_queue; } cam_obj_t;
static uint32_t fc_diag[9];
static unsigned now_us, pending;
#define portENTER_CRITICAL(x) ((void)0)
#define portEXIT_CRITICAL(x) ((void)0)
static unsigned esp_timer_get_time(void){return now_us;}
static unsigned uxQueueMessagesWaiting(void *q){(void)q; return pending;}
"""
        harness = r"""
int main(void){
    // Arrange - wrap of the 32-bit timestamp, then nine further rejects.
    cam_obj_t cam={0};uint32_t out[82];fc_diag[0]=4;fc_diag[1]=2;
    now_us=9;pending=3;
    // Act
    fc_event_reject(&cam,-1,UINT32_MAX-5,3,10,8,7,true);
    for(unsigned i=1;i<10;i++)fc_event_reject(&cam,400,0,4,10+i,8,7,true);
    fastcam_driver_integrity_events(out);
    // Assert - first eight retained, total counts all, timestamp wrap works.
    assert(out[0]==10 && out[1]==8);
    assert(out[2]==10 && out[3]==8 && out[4]==7 && out[5]==1);
    assert(out[6]==9 && out[7]==15 && out[8]==3 && out[9]==0);
    assert(out[10]==4 && out[11]==2);
    assert(out[12+7]==401 && out[72]==17);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "events.c"
            binary = Path(folder) / "events"
            source.write_text(preamble + helper + harness)
            subprocess.run([compiler, "-Wall", "-Wextra", "-Werror", str(source),
                            "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)

    def test_eoi_record_patch_roundtrip(self):
        from camera_diagnostics import EOI_EVENT_REPLACEMENTS, eoi_event_transform
        # Arrange - exact sites in the existing v19 event instrumentation.
        source = "\n".join(old for old, _, _ in EOI_EVENT_REPLACEMENTS)
        # Act
        patched = eoi_event_transform(source)
        # Assert - bounded records, no ISR work, reversible and fail closed.
        self.assertIn("fc_eoi_events[1] < FC_EOI_RECORDS", patched)
        self.assertNotIn("portENTER_CRITICAL_ISR", patched)
        self.assertEqual(eoi_event_transform(patched, undo=True), source)
        with self.assertRaises(ValueError):
            eoi_event_transform(source.replace("fc_integrity_eoi(dma_buffer->len);", ""))

    def test_eoi_records_cap_and_values(self):
        import shutil
        import subprocess
        from camera_diagnostics import EOI_EVENT_REPLACEMENTS, EOI_EVENT_MARKER
        compiler = shutil.which("cc")
        if not compiler:
            self.skipTest("host C compiler unavailable")
        # Arrange - compile actual generated helper with host stubs.
        helper = EOI_EVENT_REPLACEMENTS[0][1].split(EOI_EVENT_MARKER, 1)[1]
        preamble = r"""
#include <stdint.h>
#include <string.h>
#include <assert.h>
typedef struct {
    unsigned *event_queue, *frame_buffer_queue;
    uint32_t dma_half_buffer_size;
} cam_obj_t;
static uint32_t fc_diag[9];
#define portENTER_CRITICAL(x) ((void)0)
#define portEXIT_CRITICAL(x) ((void)0)
static uint64_t esp_timer_get_time(void){return UINT64_C(4294967305);}
static unsigned uxQueueMessagesWaiting(unsigned *q){return *q;}
"""
        harness = r"""
int main(void){
    // Arrange
    unsigned dma=3, frames=2;
    cam_obj_t cam={&dma,&frames,2048};uint32_t out[66];
    fc_diag[0]=4;fc_diag[1]=5;fc_diag[2]=6;
    // Act
    for(unsigned i=0;i<10;i++)fc_eoi_event_reject(&cam,8192+i*2048);
    fastcam_driver_eoi_events(out);
    // Assert - retain first eight, count every rejection; timestamp wraps.
    assert(out[0]==10 && out[1]==8);
    assert(out[2]==8192 && out[3]==9 && out[4]==2048);
    assert(out[5]==3 && out[6]==2 && out[7]==4 && out[8]==5 && out[9]==6);
    assert(out[58]==8192+7*2048);
    memset(fc_eoi_events,0,sizeof(fc_eoi_events));
    fastcam_driver_eoi_events(out);
    assert(out[0]==0 && out[1]==0);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "eoi.c"
            binary = Path(folder) / "eoi"
            source.write_text(preamble + helper + harness)
            subprocess.run([compiler, "-Wall", "-Wextra", "-Werror", str(source),
                            "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)

    def test_fixed_matrix_and_fault_rate(self):
        # Arrange / Act - each of five qualities at both unchanged modes.
        self.assertEqual(len(qm.UXGA_INTEGRITY), 10)
        self.assertEqual({q for _, q, _, _ in qm.UXGA_INTEGRITY}, {8, 10, 16, 20, 25})
        counters = dict.fromkeys(qm.DIAG_KEYS[:6], 0)
        counters["fastcam_jpeg_bad_soi_total"] = 3
        # Assert - fault events, not percent of corrupt frames.
        self.assertEqual(qm.fault_rate(counters, 600), 5)
        self.assertIsNone(qm.fault_rate({}, 600))
        self.assertIsNone(qm.fault_rate(counters, 0))

    def test_capture_only_keeps_per_session_diagnostics(self):
        from types import SimpleNamespace
        # Arrange - two timed captures; second claim resets the event gauges.
        case = (4, 25, 24, 15)
        settings = dict(zip(qm.FIELDS, case))
        response = {"frames": 150, "completed": True, "capture_only_fps": 15,
                    "heap_samples": 10, "heap_min_bytes": 50000}
        args = SimpleNamespace(captures=2, capture_seconds=10, capture_only=True, seconds=30)
        counters = dict.fromkeys(qm.DIAG_KEYS, 0)
        def sample(soi, seq):
            return dict(counters, fastcam_jpeg_bad_soi_total=soi,
                        fastcam_uptime_seconds=100, fastcam_frames_total=0,
                        fastcam_failed_frames_total=0, fastcam_jpeg_kib_total=0,
                        fastcam_soi_event_config=1, fastcam_soi_event_total=1,
                        fastcam_soi_event_0_seq=seq, fastcam_eoi_event_0_length_bytes=seq*2048,
                        fastcam_control_stack_high_water=1024)
        with tempfile.TemporaryDirectory() as root, patch.object(qm, "idle"), \
                patch.object(qm.time, "sleep"), patch.object(qm, "decode") as decode, \
                patch.object(qm, "request", side_effect=[settings, {}, response, response, {}, settings]) as req, \
                patch.object(qm, "metrics", side_effect=[sample(0, 0), sample(0, 0), sample(1, 5),
                                                         sample(1, 5), sample(2, 9), sample(2, 9)]):
            # Act
            row = qm.run_case("camera.local", "test", case, args, Path(root))
            # Assert - correct endpoint, ordered snapshots, no streaming.
            self.assertTrue(row["capture_only_completed"])
            decode.assert_not_called()
            self.assertEqual(req.call_args_list[2].args[:2],
                             ("camera.local:81", "/api/capture-benchmark?seconds=10"))
            self.assertEqual([s["diagnostics"]["fastcam_soi_event_0_seq"]
                              for s in row["capture_sessions"]], [5, 9])
            self.assertEqual([s["diagnostics"]["fastcam_eoi_event_0_length_bytes"]
                              for s in row["capture_sessions"]], [10240, 18432])
            self.assertEqual(row["metrics_after"]["fastcam_control_stack_high_water"], 1024)
            self.assertEqual(qm.integrity_flags(row), ["capture-integrity"])
            self.assertIn("capture_only_completed", qm.summary([row]))
            self.assertIn("1/1 capture-only windows completed", qm.repeat_summary([[row]]))

    def test_v25_reports_failed_attempt_and_partial_session(self):
        from types import SimpleNamespace
        # Arrange - same failure pattern as v24 (one failed claim, one short
        # response, then one completed capture).
        case = (4,8,24,15)
        settings = dict(zip(qm.FIELDS, case))
        args = SimpleNamespace(captures=2,capture_seconds=60,capture_only=True,seconds=60)
        partial = {"frames":100,"seconds":14,"completed":False,"capture_only_fps":7}
        complete = {"frames":900,"seconds":60,"completed":True,"capture_only_fps":15}
        def sample(errors):
            return dict.fromkeys(qm.DIAG_KEYS + qm.INIT_COUNTERS,0) | {
                "fastcam_camera_driver_init_errors_total":errors,
                "fastcam_uptime_seconds":100,"fastcam_frames_total":0,
                "fastcam_failed_frames_total":0,"fastcam_jpeg_kib_total":0}
        with tempfile.TemporaryDirectory() as root, patch.object(qm,"idle"), \
                patch.object(qm.time,"sleep"), patch.object(qm,"request",side_effect=[
                    settings,{},RuntimeError("HTTP 503: 0x20002"),partial,complete,{},settings]), \
                patch.object(qm,"metrics",side_effect=[sample(0),sample(0),sample(1),sample(1),
                    sample(1),sample(1),sample(1),sample(1)]):
            # Act
            row = qm.run_case("camera.local","test",case,args,Path(root))
            # Assert - failure stays attributable and partial FPS cannot masquerade as complete.
            self.assertEqual(row["completed_captures"],1)
            self.assertEqual(row["median_capture_fps"],15)
            self.assertFalse(row["capture_only_completed"])
            self.assertEqual([a["outcome"] for a in row["capture_attempts"]],
                             ["request_failed","incomplete","completed"])
            self.assertEqual(row["capture_attempts"][0]["counter_delta"][qm.INIT_COUNTERS[0]],1)
            self.assertEqual(row["capture_sessions"][0]["attempt"],2)
            self.assertIn("Completed sessions: 1/2; HTTP attempts: 3",qm.summary([row]))
            self.assertIn("capture-integrity",qm.integrity_flags(row))

    def test_v25_recovered_init_failure_is_not_integrity_pass(self):
        # Arrange - the internal retry succeeded, but the initial attempt failed.
        before = dict.fromkeys(qm.DIAG_KEYS+qm.INIT_COUNTERS,0)
        before.update(fastcam_uptime_seconds=10,fastcam_frames_total=0,
                      fastcam_failed_frames_total=0,fastcam_jpeg_kib_total=0)
        after = dict(before,fastcam_camera_driver_init_errors_total=1,
                     fastcam_camera_framesize_retries_total=1, fastcam_camera_framesize_retry_ok_total=1)
        # Act
        delta = qm.counter_delta(before,after)
        # Assert
        self.assertEqual(delta[qm.INIT_COUNTERS[0]],1)
        self.assertIn("capture-integrity",qm.integrity_flags({"capture_only":True,"capture_counters":delta}))

    def test_phase_trace_distinguishes_startup_and_timed_faults(self):
        # Arrange - an EOI burst during configuration, a SOI during the timed
        # window, and an additional EOI after timed capture.
        base = 2**32 - 100
        cumulative = [
            [0,0,0,0,0,0], [0,0,0,0,2,0], [0,0,0,0,12,0],
            [0,0,0,0,12,0], [0,0,0,0,14,0], [0,0,0,0,14,0], [0,0,0,1,14,0],
            [0,0,0,1,15,0], [0,0,0,1,15,0]]
        capture = {"capture_phase_trace_available": True,
                   "capture_phase_trace": [
                       {"boundary": name, "time_us": base+i*100, "counters": counts}
                       for i,(name,counts) in enumerate(zip(qm.PHASE_BOUNDARIES,cumulative))],
                   **{"driver_"+key: value for key,value in
                      zip(qm.PHASE_FAULT_KEYS,[0,0,0,1,0,0])}}
        # Act
        phases = qm.capture_phase_deltas(capture)
        # Assert - do not silently count startup events as sustained corruption.
        self.assertEqual(phases["driver_init"]["faults"]["eoi"], 2)
        self.assertEqual(phases["sensor_config"]["faults"]["eoi"], 10)
        self.assertEqual(phases["dvp_config"]["faults"]["eoi"], 0)
        self.assertEqual(phases["settle"]["faults"]["eoi"], 2)
        self.assertEqual(phases["timed_capture"]["faults"]["eoi"], 0)
        self.assertEqual(phases["timed_capture"]["faults"]["soi"], 1)
        self.assertEqual(phases["post_capture"]["faults"]["eoi"], 1)
        # Act - low-32 event timestamps must map across the wrap.
        events = qm.eoi_event_phases(phases, {"fastcam_eoi_event_stored": 3.0,
                  "fastcam_eoi_event_0_time_us_low32": float(2**32-50),
                  "fastcam_eoi_event_1_time_us_low32": 50.0,
                  "fastcam_eoi_event_2_time_us_low32": 999.0})
        # Assert
        self.assertEqual([e["phase"] for e in events],
                         ["driver_init", "sensor_config", "outside_trace"])
        row = {"label":"UXGA", "errors":[], "capture_only":True,
               "captures":[dict(capture, phase_deltas=phases)]}
        self.assertIn("Verified phase traces: 1/1", qm.summary([row]))
        self.assertEqual(qm.phase_fault_summary(row["captures"]),
                         {"startup": 14, "timed": 1, "after_timed": 1})
        self.assertIsNone(qm.phase_fault_summary([row["captures"][0], {}]))

        self.assertIn("sensor_config: eof=0, vsync=0, fb=0, soi=0, eoi=10", qm.summary([row]))

    def test_arm_summary_rejects_incomplete_or_inconsistent_histogram(self):
        # Arrange
        fields = {"config":1,"samples":3,"le250_us":1,"250_to_500_us":0,
                  "500_to_1000_us":0,"1000_to_2000_us":0,"2000_to_3000_us":2,
                  "gt3000_us":0,"peak_us":2300,"sender_to_dequeue_peak_us":100,
                  "dequeue_to_lock_peak_us":2200,"lock_wait_peak_us":1,
                  "start_peak_us":3,"tail_copy_peak_us":40}
        session = {"diagnostics":{"fastcam_dma_arm_"+k:v for k,v in fields.items()}}
        # Act / Assert - sums per claim, not boot deltas
        self.assertIn("6 samples, >2ms=4", qm.arm_summary([session, session]))
        self.assertIn("incomplete", qm.arm_summary([session, {}]))
        session["diagnostics"]["fastcam_dma_arm_samples"] = 4
        self.assertIn("invalid", qm.arm_summary([session]))
        self.assertIsNone(qm.arm_summary([{}]))

    def test_phase_trace_missing_malformed_and_mismatch_fail_closed(self):
        # Arrange - older firmware has no trace; new firmware must verify it.
        self.assertIsNone(qm.capture_phase_deltas({}))
        capture = {"capture_phase_trace_available": True,
                   "capture_phase_trace": [
                       {"boundary": name, "time_us": i*100, "counters": [0]*6}
                       for i,name in enumerate(qm.PHASE_BOUNDARIES)],
                   **{"driver_"+k:0 for k in qm.PHASE_FAULT_KEYS}}
        # Act / Assert - counter mismatch, reset, invalid sequence and unavailable
        # diagnostics all remain unverified, never a synthetic zero.
        self.assertIsNotNone(qm.capture_phase_deltas(capture))
        capture["driver_eoi"] = 1
        with self.assertRaisesRegex(ValueError, "mismatch"):
            qm.capture_phase_deltas(capture)
        capture["driver_eoi"] = 0
        capture["capture_phase_trace"][2]["counters"][4] = 1
        with self.assertRaisesRegex(ValueError, "regressed"):
            qm.capture_phase_deltas(capture)
        capture["capture_phase_trace"][2]["counters"][4] = 0
        capture["capture_phase_trace"][2]["boundary"] = "wrong"
        with self.assertRaisesRegex(ValueError, "boundary"):
            qm.capture_phase_deltas(capture)
        capture["capture_phase_trace_available"] = False
        with self.assertRaisesRegex(ValueError, "unavailable"):
            qm.capture_phase_deltas(capture)

    def test_invalid_capture_phase_trace_preserves_capture_and_failure(self):
        from types import SimpleNamespace
        # Arrange - camera delivers a timed capture but trace is malformed.
        case = (4,8,24,15)
        settings = dict(zip(qm.FIELDS,case))
        response = {"frames":150, "completed":True, "capture_only_fps":15,
                    "capture_phase_trace_available":True, "capture_phase_trace":[]}
        args = SimpleNamespace(captures=1,capture_seconds=10,capture_only=True,seconds=30)
        metric = dict.fromkeys(qm.DIAG_KEYS,0)
        metric.update(fastcam_uptime_seconds=100,fastcam_frames_total=0,
                      fastcam_failed_frames_total=0,fastcam_jpeg_kib_total=0)
        with tempfile.TemporaryDirectory() as folder, patch.object(qm,"idle"), \
                patch.object(qm.time,"sleep"), patch.object(qm,"decode") as decode, \
                patch.object(qm,"request",side_effect=[settings,{},response,{},settings]) as req, \
                patch.object(qm,"metrics",return_value=metric):
            # Act
            row = qm.run_case("camera.local","test",case,args,Path(folder))
            # Assert - preserve the measurement, no retry or streaming, fail closed.
            self.assertEqual(len(row["captures"]),1)
            self.assertEqual(req.call_count,5)
            self.assertFalse(row["capture_only_completed"])
            self.assertIn("phase trace: incomplete",row["errors"][0])
            decode.assert_not_called()

    def test_capture_heap_guard(self):
        # Arrange / Act / Assert - timed capture heap is checked without a stream.
        self.assertIn("low-capture-heap", qm.memory_flags(
            {"captures": [{"heap_samples": 4, "heap_min_bytes": 7000}]}))


if __name__ == "__main__":
    unittest.main()
