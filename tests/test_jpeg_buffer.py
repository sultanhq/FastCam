import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from jpeg_buffer import OLD, NEW, VARIANTS, transform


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

    def test_switch_profiles(self):
        # Arrange - stock and every existing experimental variant.
        source = "prefix\n" + OLD + "\ncustom allocation\n#endif\nsuffix"
        for initial in (source, *(transform(source, percent=p) for p in VARIANTS)):
            for percent, replacement in VARIANTS.items():
                # Act
                patched = transform(initial, percent=percent)
                # Assert - exact selected variant and reversible from any profile.
                self.assertEqual(patched, source.replace(OLD, replacement))
                self.assertEqual(transform(patched, percent=percent), patched)
                self.assertEqual(transform(patched, undo=True), source)

    def test_invalid_percent(self):
        # Arrange / Act / Assert - unrecognised capacity rejected.
        with self.assertRaises(ValueError):
            transform(OLD, percent=300)

    def test_unexpected_source(self):
        # Arrange - missing or ambiguous target.
        for source in ("different source", OLD + "\n" + OLD, OLD + "\n" + NEW):
            # Act / Assert
            with self.assertRaises(ValueError):
                transform(source)


if __name__ == "__main__":
    unittest.main()
