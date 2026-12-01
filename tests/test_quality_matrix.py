import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from quality_matrix import parse_progress, counter_delta, summary
from dma_ring import OLD, NEW, BLOCK8, transform
from camera_diagnostics import REPLACEMENTS, transform as diag_transform


class MatrixTest(unittest.TestCase):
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

    def test_failed_case_summary(self):
        # Arrange
        row = {"label": "UXGA-Q10", "errors": ["HTTP 503"]}
        # Act / Assert
        self.assertIn("failed/errors", summary([row]))

    def test_diagnostics_roundtrip(self):
        # Arrange - synthetic exact error sites.
        source = "\n".join("\n".join([old] * count) for old, new, count in REPLACEMENTS)
        # Act
        patched = diag_transform(source)
        # Assert
        self.assertEqual(diag_transform(patched), patched)
        self.assertEqual(diag_transform(patched, undo=True), source)

    def test_dma_block_switch(self):
        # Arrange
        source = "prefix\n" + OLD + "\nsuffix"
        # Act
        patched = transform(transform(source), block_kib=8)
        # Assert
        self.assertIn(BLOCK8, patched)
        self.assertEqual(transform(patched), transform(source))
        self.assertEqual(transform(patched, undo=True), source)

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


if __name__ == "__main__":
    unittest.main()
