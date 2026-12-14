import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from quality_report import BOUNDS, percentile, format_case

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

if __name__=="__main__":unittest.main()
