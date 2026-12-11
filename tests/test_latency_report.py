import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from latency_report import BOUNDS, histogram


class LatencyTest(unittest.TestCase):
    def test_percentile_intervals(self):
        # Arrange - 95 observations in the first bin, four in the second,
        # and one over the last finite bound.
        p = "fastcam_tx_frame"
        m = {f"{p}_bucket_{b}_us": 0 for b in BOUNDS}
        m.update({p+"_bucket_1000_us": 95, p+"_bucket_2000_us": 4,
                  p+"_bucket_overflow": 1, p+"_samples": 100,
                  p+"_peak_us": 1200000})
        # Act
        result = histogram(m, "tx_frame")
        # Assert - bounded estimates and exact peak.
        self.assertEqual(result["p50_ms"], "0–1")
        self.assertEqual(result["p95_ms"], "0–1")
        self.assertEqual(result["p99_ms"], "1.001–2")
        self.assertEqual(result["peak_ms"], 1200)
        # Act / Assert - overflow percentile remains a bounded interval.
        m[p+"_bucket_1000_us"] = 94
        m[p+"_bucket_overflow"] = 2
        self.assertEqual(histogram(m, "tx_frame")["p99_ms"], "1000.001–1200")
        # Act / Assert - inconsistent snapshots are rejected.
        m[p+"_samples"] = 99
        with self.assertRaises(ValueError):
            histogram(m, "tx_frame")

    def test_missing(self):
        # Arrange / Act / Assert - older firmware has no histogram.
        self.assertIsNone(histogram({}, "tx_frame"))


if __name__ == "__main__":
    unittest.main()
