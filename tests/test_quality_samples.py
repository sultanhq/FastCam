from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import quality_samples as qs

class SampleTests(unittest.TestCase):
    def test_samples_restore_and_private(self):
        # Arrange - two successful still images.
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            original={"resolution":2,"quality":10}
            with patch.object(qs,"idle"), patch.object(qs,"request",side_effect=[
                original,{"resolution":4,"quality":25},{"resolution":4,"quality":35},original
            ]) as req, patch.object(qs,"snapshot",return_value=b"\xff\xd8example\xff\xd9"):
                # Act
                qs.take_samples("camera.local","token",folder,4,[25,35],1)
                # Assert - restoration and private output.
                self.assertEqual(req.call_args.args,("camera.local","/api/settings","token",original))
                self.assertEqual(sorted(p.name for p in folder.iterdir()),["Q25-01.jpg","Q35-01.jpg"])
                self.assertEqual((folder/"Q25-01.jpg").stat().st_mode & 0o777,0o600)
    def test_restore_on_error(self):
        # Arrange - snapshot fails after temporary quality change.
        with tempfile.TemporaryDirectory() as tmp:
            original={"resolution":2,"quality":10}
            with patch.object(qs,"idle"),patch.object(qs,"request",side_effect=[
                original,{"resolution":4,"quality":30},original
            ]) as req,patch.object(qs,"snapshot",side_effect=RuntimeError("capture failed")):
                # Act / Assert - failure does not abandon restoration.
                with self.assertRaisesRegex(RuntimeError,"capture failed"):
                    qs.take_samples("camera.local","token",Path(tmp),4,[30],1)
                self.assertEqual(req.call_args.args,("camera.local","/api/settings","token",original))

if __name__=="__main__":
    unittest.main()
