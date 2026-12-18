import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from quality_report import BOUNDS, percentile, format_case, format_capture

class ReportTest(unittest.TestCase):
    def test_histogram(self):
        # Arrange - consistent exclusive buckets and overflow.
        m={f"fastcam_adaptive_jpeg_bucket_{b}_bytes":0 for b in BOUNDS}
        m.update(fastcam_adaptive_jpeg_samples=10,fastcam_adaptive_jpeg_bucket_overflow=1)
        m["fastcam_adaptive_jpeg_bucket_65536_bytes"]=9
        # Act / Assert
        self.assertEqual(percentile(m,.5),"48–64")
        self.assertEqual(percentile(m,.95),">256")
        m["fastcam_adaptive_jpeg_samples"]=11
        self.assertEqual(percentile(m,.5),"-")

    def test_stale_and_legacy(self):
        # Arrange - stale diagnostics from an earlier stream.
        row={"stream":{"metrics_after":{"fastcam_adaptive_quality_config":1,
             "fastcam_adaptive_quality_changes":8,"fastcam_stream_active":0},
             "counter_delta":{"fastcam_frames_total":0}}}
        # Act / Assert
        self.assertIn("stale",format_case(row,"test"))
        self.assertNotIn("changes=8",format_case(row,"test"))
        row["stream"]["counter_delta"]["fastcam_frames_total"]=10
        self.assertIn("changes=8",format_case(row,"test"))
        self.assertNotIn("p50/p95/p99",format_case(row,"test"))

    def test_camera_event_report(self):
        # Arrange - valid saved stream with driver counter deltas.
        row={"stream":{"counter_delta":{"fastcam_frames_total":10,
             "fastcam_dma_eof_overflows_total":3},"metrics_after":{"fastcam_stream_active":0}}}
        # Act / Assert
        self.assertIn("EOF=3",format_case(row,"test"))
        self.assertIn("SOI=-",format_case(row,"test"))

    def test_session_memory_and_cpu(self):
        # Arrange - completed session, independent sampled and lifetime minima.
        row={"stream":{"counter_delta":{"fastcam_frames_total":10},"metrics_after":{
            "fastcam_stream_active":0,"fastcam_stream_fine_heap_samples":12,
            "fastcam_stream_fine_heap_min_bytes":50000,"fastcam_stream_heap_floor_handler_exit_bytes":2000,
            "fastcam_stream_cpu_samples":2,"fastcam_stream_cpu0_sum_percent":130,
            "fastcam_stream_cpu1_sum_percent":110,"fastcam_stream_cpu0_peak_percent":70}},
            "network_after":{"tcpip_task_core_config":1,"tcpip_task_priority":18}}
        # Act
        report=format_case(row,"test")
        # Assert - no confusion between sampled and historical floors.
        self.assertIn("sampled min=50000",report)
        self.assertIn("handler exit=2000",report)
        self.assertIn("mean CPU0=65.0% CPU1=55.0%",report)
        self.assertIn("TCP/IP affinity: 1",report)
        row["stream"]["metrics_after"]["fastcam_stream_cpu_samples"]=0
        self.assertNotIn("mean CPU0",format_case(row,"test"))

    def test_pressure_and_trace_report(self):
        # Arrange - completed session, one valid task and overflowed trace.
        row={"stream":{"counter_delta":{"fastcam_frames_total":10},"metrics_after":{
            "fastcam_stream_active":0,"fastcam_pressure_config":1,"fastcam_pressure_slow_count":2,
            "fastcam_pressure_task_video_samples":2,"fastcam_pressure_task_video_sum_percent":91,
            "fastcam_heap_trace_config":1,"fastcam_heap_trace_overflow":1}}}
        # Act
        report=format_case(row,"test")
        # Assert - show known task, missing task, trace incompleteness; reject stale.
        self.assertIn("mean 45.5%",report)
        self.assertIn("task wifi: unavailable",report)
        self.assertIn("overflow=1",report)
        row["stream"]["counter_delta"]["fastcam_frames_total"]=0
        self.assertNotIn("heap trace (serial records)",format_case(row,"test"))

    def test_tcp_no_session_sample(self):
        # Arrange - missing TCP snapshot and stale counter payload from earlier code.
        m={"fastcam_stream_active":0,"fastcam_pressure_config":1,
           "fastcam_pressure_tcp_stats_config":1,"fastcam_pressure_tcp_samples":0,
           "fastcam_pressure_tcp_skips":1,"fastcam_pressure_tcp_pending":1,
           "fastcam_pressure_tcp_xmit":999}
        row={"stream":{"counter_delta":{"fastcam_frames_total":10},"metrics_after":m}}
        # Act
        report=format_case(row,"test")
        # Assert - no stale values are presented as a sample.
        self.assertIn("TCP counters unavailable (no session sample)",report)
        self.assertNotIn("xmit=999",report)
        # Arrange / Act / Assert - a real sample can exist even if task snapshots failed.
        m.update(fastcam_pressure_tcp_samples=1,fastcam_pressure_tcp_xmit=23,
                 fastcam_pressure_task_snapshots=0,fastcam_pressure_task_skips=1)
        report=format_case(row,"test")
        self.assertIn("TCP cumulative sampled counters",report)
        self.assertIn("xmit=23",report)

    def test_network_buffer_report(self):
        # Arrange - completed stream and saved network settings.
        row={"stream":{"counter_delta":{"fastcam_frames_total":10},
             "metrics_after":{"fastcam_stream_active":0}},
             "network_after":{"wifi_dynamic_tx_buffers":24,"tcp_send_buffer_config":32120,"wifi_tx_ba_window":12}}
        # Act
        report=format_case(row,"test")
        # Assert - identify the experimental configuration from the device.
        self.assertIn("dynamic TX=24, TCP send=32120 bytes, BA=12",report)

    def test_frame_write_outcome_report(self):
        # Arrange - completed stream with a slow failed write.
        m={"fastcam_stream_active":0,"fastcam_successful_frame_write_peak_us":120000,
           "fastcam_successful_frame_writes_over_100ms":2,"fastcam_failed_frame_write_peak_us":610801}
        row={"stream":{"counter_delta":{"fastcam_frames_total":10},"metrics_after":m}}
        # Act
        report=format_case(row,"test")
        # Assert - distinguish actual successful writes from failed writes.
        self.assertIn("successful peak us=120000, successful >100ms=2, failed peak us=610801",report)
        row["stream"]["counter_delta"]["fastcam_frames_total"]=0
        self.assertNotIn("frame write outcome",format_case(row,"test"))
        row["stream"]["counter_delta"]["fastcam_frames_total"]=10
        m.pop("fastcam_successful_frame_write_peak_us")
        self.assertNotIn("frame write outcome",format_case(row,"test"))


    def test_integrity_metrics_are_opt_in_and_session_scoped(self):
        # Arrange - fresh stream with enhanced diagnostics and one missing SOI.
        m={"fastcam_stream_active":0,"fastcam_jpeg_integrity_config":1,
           "fastcam_jpeg_soi_absent":1,"fastcam_jpeg_soi_shifted":0,
           "fastcam_jpeg_soi_reject_age_peak_us":1200,"fastcam_jpeg_eoi_rejects":2}
        row={"stream":{"counter_delta":{"fastcam_frames_total":50},"metrics_after":m}}
        # Act
        report=format_case(row,"test")
        # Assert - present values preserved, unavailable metrics are not zero.
        self.assertIn("absent=1, shifted=0, max shift bytes=-",report)
        self.assertIn("rejection age peak us=1200",report)
        self.assertIn("JPEG EOI rejection (camera session): count=2",report)
        m["fastcam_jpeg_integrity_config"]=0
        self.assertNotIn("JPEG SOI rejection",format_case(row,"test"))
        m["fastcam_jpeg_integrity_config"]=1
        row["stream"]["counter_delta"]["fastcam_frames_total"]=0
        self.assertNotIn("JPEG SOI rejection",format_case(row,"test"))

    def test_capture_report_separates_timed_events_and_session_diagnostics(self):
        # Arrange - successful capture-only measurement; the rejected marker
        # session count includes an initialization/warmup error.
        row={"kind":"capture_only","requested":{"quality":16},
             "capture":{"completed":True,"frames":120,"capture_only_fps":15.,
                        "seconds":8.,"driver_counters_available":True,"driver_soi":2},
             "metrics_after":{"fastcam_stream_active":0,"fastcam_jpeg_integrity_config":1,
                              "fastcam_jpeg_soi_absent":3},
             "counter_delta":{"fastcam_frames_total":0},"network_after":{"camera_busy":False}}
        # Act
        report=format_capture(row,"test")
        # Assert - distinguish counts and skip stale diagnostics on failure.
        self.assertIn("timed capture driver events:",report)
        self.assertIn("SOI=2",report)
        self.assertIn("JPEG SOI rejection (camera session): absent=3",report)
        # Arrange - optional prefix and descriptor observations, plus clock readback.
        row["metrics_after"].update(fastcam_jpeg_reject_detail_config=1,
            fastcam_jpeg_reject_prefix_samples=3,fastcam_dma_reject_nodes_sampled=12)
        row["expected_dvp_divider"]=14
        row["capture"]["registers"]={"dvp_sp":14}
        # Act / Assert
        report=format_capture(row,"test")
        self.assertIn("DVP divider: requested=14, readback=14",report)
        self.assertIn("Rejected SOI prefix (camera session): samples=3",report)
        self.assertIn("Live DMA descriptor observations (camera session): nodes=12",report)
        row["capture"]["completed"]=False
        row["errors"]=["capture failed"]
        self.assertNotIn("JPEG SOI rejection",format_capture(row,"test"))
        self.assertIn("unavailable or stale",format_capture(row,"test"))

if __name__=="__main__":unittest.main()
