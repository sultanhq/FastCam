"""Host tests for benchmark completeness and rate calculation."""
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import network_benchmark as b


class NetworkTest(unittest.TestCase):
    def test_complete(self):
        # Arrange - small mock response, controlled elapsed time.
        with patch.object(b, "PAYLOAD", 16), patch.object(b.urllib.request, "urlopen", return_value=io.BytesIO(b"x"*16)), patch.object(b.time, "monotonic", side_effect=[1, 2]):
            # Act
            result = b.network("camera", "psram", "private")
            # Assert
            self.assertEqual(result["bytes"], 16)
            self.assertEqual(result["seconds"], 1)
            self.assertNotIn("private", str(result))

    def test_incomplete(self):
        # Arrange
        with patch.object(b, "PAYLOAD", 16), patch.object(b.urllib.request, "urlopen", return_value=io.BytesIO(b"x"*8)):
            # Act / Assert
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                b.network("camera", "internal", "private")


if __name__ == "__main__":
    unittest.main()
