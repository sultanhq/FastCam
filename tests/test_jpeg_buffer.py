import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from jpeg_buffer import OLD, NEW, transform


class JpegBufferTest(unittest.TestCase):
    def test_reversible(self):
        # Arrange - exact automatic JPEG allocation branch.
        source = "prefix\n" + OLD + "\ncustom allocation\n#endif\nsuffix"
        # Act
        patched = transform(source)
        # Assert - only the automatic calculation changes.
        self.assertEqual(patched, source.replace(OLD, NEW))
        self.assertEqual(transform(patched), patched)
        self.assertEqual(transform(patched, True), source)
        self.assertEqual(transform(source, True), source)

    def test_unexpected_source(self):
        # Arrange - missing or ambiguous target.
        for source in ("different source", OLD + "\n" + OLD, OLD + "\n" + NEW):
            # Act / Assert
            with self.assertRaises(ValueError):
                transform(source)


if __name__ == "__main__":
    unittest.main()
