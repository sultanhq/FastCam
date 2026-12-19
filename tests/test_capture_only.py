import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import capture_only

INITIAL = {"firmware": "0.8.21.1", "resolution": 2, "quality": 10, "xclk": 20, "fps": 15}
ORIGINAL = {k: INITIAL[k] for k in capture_only.FIELDS}
REQUESTED = dict(zip(capture_only.FIELDS, (4, 14, 24, 15)))


class CaptureOnlyTests(unittest.TestCase):
    def run_case(self, responses, before_after=(), stop_on_low_heap=False, expect_dvp_divider=None):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "capture.json"
            with patch.object(capture_only, "idle"), patch.object(capture_only, "request", side_effect=responses) as req, patch.object(capture_only, "metrics", side_effect=before_after), patch.object(capture_only, "counter_delta", return_value={}), contextlib.redirect_stdout(io.StringIO()):
                ok = capture_only.run("camera", "token", 600, 14, 24, 15, path, stop_on_low_heap, expect_dvp_divider)
                return ok, json.loads(path.read_text()), req.call_args_list

    def test_success_and_restore(self):
        # Arrange - camera accepts requested settings and completes the window.
        responses = [INITIAL, REQUESTED, {}, {"completed": True}, {}, ORIGINAL]
        # Act
        ok, row, calls = self.run_case(responses, [{}, {}])
        # Assert - dedicated server, sufficient timeout, restored settings and saved result.
        self.assertTrue(ok)
        self.assertEqual(row["capture"], {"completed": True})
        self.assertEqual(calls[3].args, ("camera:81", "/api/capture-benchmark?seconds=600", "token"))
        self.assertEqual(calls[3].kwargs["timeout"], 660)
        self.assertEqual(calls[-1].args, ("camera", "/api/settings", "token", ORIGINAL))
        self.assertNotIn("token", json.dumps(row))

    def test_supported_patch_versions(self):
        # Arrange - both newer compatible firmware releases.
        for version in ("0.8.21.2", "0.8.21.3", "0.8.21.4", "0.8.21.5", "0.8.21.6", "0.8.21.7", "0.8.21.8", "0.8.21.9", "0.8.21.10", "0.8.21.11", "0.8.21.12", "0.8.21.13", "0.8.21.14", "0.8.21.15"):
            # Act
            ok, row, calls = self.run_case([dict(INITIAL, firmware=version),
                REQUESTED, {}, {"completed": True}, {}, ORIGINAL], [{}, {}])
            # Assert
            self.assertTrue(ok)
            self.assertEqual(calls[-1].args, ("camera", "/api/settings", "token", ORIGINAL))

    def test_expected_dvp_configuration_and_readback(self):
        # Arrange - verified stock or experimental divider.
        for divider in (0,14,16):
            initial = dict(INITIAL, firmware="0.8.21.12", uxga_dvp_divider_requested=divider)
            responses = [initial, REQUESTED, {}, {"completed":True,"registers":{"dvp_sp":divider or 12}}, {}, ORIGINAL]
            # Act / Assert
            ok, row, _ = self.run_case(responses, [{}, {}], expect_dvp_divider=divider)
            self.assertTrue(ok)
            self.assertEqual(row["expected_dvp_divider"], divider)
            # Arrange - missing or incorrect register readback.
            for registers in ({}, {"dvp_sp":99}):
                responses[3]["registers"]=registers
                # Act / Assert - reject run but restore original settings.
                ok, row, calls = self.run_case(responses, [{}, {}], expect_dvp_divider=divider)
                self.assertFalse(ok)
                self.assertIn("Unexpected DVP readback", row["errors"][0])
                self.assertEqual(calls[-1].args, ("camera","/api/settings","token",ORIGINAL))
        # Arrange / Act / Assert - wrong firmware config never mutates settings.
        ok, row, calls = self.run_case([INITIAL], expect_dvp_divider=14)
        self.assertFalse(ok)
        self.assertEqual(len(calls),1)

    def test_request_timeout_still_restores(self):
        # Arrange - settings may have changed despite the POST timing out.
        responses = [INITIAL, TimeoutError("settings timed out"), ORIGINAL]
        # Act
        ok, row, calls = self.run_case(responses)
        # Assert - failure saved and original settings restored.
        self.assertFalse(ok)
        self.assertIn("settings timed out", row["errors"])
        self.assertEqual(calls[-1].args, ("camera", "/api/settings", "token", ORIGINAL))

    def test_incomplete_capture(self):
        # Arrange - firmware reports cancellation or capture failure.
        responses = [INITIAL, REQUESTED, {}, {"completed": False}, {}, ORIGINAL]
        # Act
        ok, row, calls = self.run_case(responses, [{}, {}])
        # Assert - a partial result is retained but not marked as success.
        self.assertFalse(ok)
        self.assertFalse(row["capture"]["completed"])
        self.assertIn("Capture window incomplete", row["errors"])
        self.assertEqual(calls[-1].args, ("camera", "/api/settings", "token", ORIGINAL))

    def test_wrong_firmware_does_not_write(self):
        # Arrange - legacy firmware without the extended endpoint.
        # Act
        ok, row, calls = self.run_case([dict(INITIAL, firmware="0.8.21")])
        # Assert - no settings mutation.
        self.assertFalse(ok)
        self.assertEqual(len(calls), 1)
        self.assertIn("Expected extended capture firmware v0.8.21.1–0.8.21.15", row["errors"])

    def test_failed_restoration_is_visible(self):
        # Arrange - otherwise successful capture, but original settings not restored.
        responses = [INITIAL, REQUESTED, {}, {"completed": True}, {}, REQUESTED]
        # Act
        ok, row, _ = self.run_case(responses, [{}, {}])
        # Assert - failure is not hidden.
        self.assertFalse(ok)
        self.assertTrue(any("restoration failed" in s for s in row["errors"]))


    def test_capture_guard_uses_capture_not_stale_stream_minimum(self):
        # Arrange - healthy capture, stale low streaming heap.
        responses = [INITIAL, REQUESTED, {}, {"completed":True,"heap_min_bytes":50000}, {}, ORIGINAL]
        observed = [{"fastcam_alloc_failures_total":0},
                    {"fastcam_alloc_failures_total":0,"fastcam_stream_heap_min_bytes":1}]
        # Act / Assert
        ok, row, calls = self.run_case(responses, observed, stop_on_low_heap=True)
        self.assertTrue(ok)
        # Arrange - new allocation failure and low capture heap.
        responses[3]["heap_min_bytes"]=7000
        observed[1]["fastcam_alloc_failures_total"]=1
        # Act
        ok, row, calls = self.run_case(responses, observed, stop_on_low_heap=True)
        # Assert - save measurement, stop and restore settings.
        self.assertFalse(ok)
        self.assertTrue(any("sampled capture heap, allocation failure" in e for e in row["errors"]))
        self.assertEqual(calls[-1].args, ("camera", "/api/settings", "token", ORIGINAL))


if __name__ == "__main__":
    unittest.main()
