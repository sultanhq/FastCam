"""Host tests for benchmark completeness and rate calculation."""
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import network_benchmark as b


class NetworkTest(unittest.TestCase):
    def test_compact_summary(self):
        # Arrange - completed measurements plus an interrupted transfer.
        base = dict(transport="direct", memory="internal", status="complete", valid=True)
        rows = [dict(base, mbps=20, metrics_after={"fastcam_tx_benchmark_block_peak_us": 1200000,
                                                  "fastcam_tx_benchmark_block_bucket_overflow": 2}),
                dict(base, mbps=10), dict(base, mbps=1, status="interrupted", valid=False)]
        # Act
        report = b.network_summary(rows)
        # Assert - incomplete rates excluded and diagnostics coverage explicit.
        self.assertIn("2/3 complete", report)
        self.assertIn("10.000/15.000/20.000 Mbps", report)
        self.assertIn(">1s transfers 1/1, blocks 2, peak 1200.000 ms", report)

    def test_complete(self):
        # Arrange - small mock response, controlled elapsed time.
        with patch.object(b, "PAYLOAD", 16), patch.object(b.urllib.request, "urlopen", return_value=io.BytesIO(b"x"*16)), patch.object(b.time, "monotonic", side_effect=[1, 2]):
            # Act
            result = b.network("camera", "psram", "private")
            # Assert
            self.assertEqual(result["bytes"], 16)
            self.assertEqual(result["seconds"], 1)
            self.assertNotIn("private", str(result))

    def test_deadline(self):
        # Arrange - a clean shorter response.
        with patch.object(b, "PAYLOAD", 16), patch.object(b.urllib.request, "urlopen", return_value=io.BytesIO(b"x"*8)), patch.object(b.time, "monotonic", side_effect=[1, 3]):
            # Act
            result = b.network("camera", "internal", "private")
            # Assert
            self.assertEqual(result["status"], "deadline")
            self.assertTrue(result["valid"])
            self.assertEqual(result["bytes"], 8)

    def test_interrupted(self):
        # Arrange - preserve both previously read bytes and exception partial bytes.
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = [b"x"*4, b.http.client.IncompleteRead(b"xx")]
        with patch.object(b, "PAYLOAD", 16), patch.object(b.urllib.request, "urlopen", return_value=response), patch.object(b.time, "monotonic", side_effect=[1, 3]):
            # Act
            result = b.network("camera", "internal", "private")
            # Assert
            self.assertEqual(result["status"], "interrupted")
            self.assertFalse(result["valid"])
            self.assertEqual(result["bytes"], 6)

    def test_short_direct_response_is_invalid(self):
        # Arrange - fixed Content-Length transport that closes early.
        response = io.BytesIO(b"x"*8)
        response.headers = {"Content-Length": "16"}
        with patch.object(b, "PAYLOAD", 16), patch.object(b.urllib.request, "urlopen", return_value=response) as request, patch.object(b.time, "monotonic", side_effect=[1, 3]):
            # Act
            result = b.network("camera", "internal", "private", "direct")
            # Assert - do not report incomplete direct responses as valid.
            self.assertIn("transport=direct", request.call_args.args[0].full_url)
            self.assertEqual(result["transport"], "direct")
            self.assertEqual(result["status"], "interrupted")
            self.assertFalse(result["valid"])

    def test_direct_rejects_chunked_firmware(self):
        # Arrange - old firmware silently returns a chunked response.
        response = io.BytesIO(b"x"*16)
        response.headers = {"Transfer-Encoding": "chunked"}
        # Act / Assert - never mislabel it as direct.
        with patch.object(b, "PAYLOAD", 16), patch.object(b.urllib.request, "urlopen", return_value=response):
            with self.assertRaises(ValueError):
                b.network("camera", "internal", "private", "direct")


if __name__ == "__main__":
    unittest.main()
