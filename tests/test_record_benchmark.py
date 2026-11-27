import sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from record_benchmark import summarize
class BenchmarkTest(unittest.TestCase):
    def test_delta(self):
        # Arrange - two active samples 30 seconds apart.
        before={"fastcam_uptime_seconds":30,"fastcam_stream_active":1,"fastcam_frames_total":300,"fastcam_failed_frames_total":0}
        after={**before,"fastcam_uptime_seconds":60,"fastcam_frames_total":750}
        # Act
        result=summarize(before,after,30)
        # Assert
        self.assertEqual(result["streaming_fps"],15)
        self.assertEqual(result["failed"],0)
    def test_reset_or_inactive(self):
        # Arrange
        before={"fastcam_uptime_seconds":30,"fastcam_stream_active":1,"fastcam_frames_total":300,"fastcam_failed_frames_total":0}
        # Act / Assert
        for change in [{"fastcam_uptime_seconds":1},{"fastcam_stream_active":0},{"fastcam_frames_total":1}]:
            with self.assertRaises(ValueError):summarize(before,{**before,**change},30)
if __name__=="__main__":unittest.main()
