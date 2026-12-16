import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("recovery", Path(__file__).resolve().parents[1] / "tools/lwip_recovery.py")
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


class TestRecovery(unittest.TestCase):
    def test_round_trip(self):
        # Arrange - all exact anchor lines from a representative source file.
        for edits in recovery.EDITS.values():
            original = "\n".join(old for old, _ in edits)
            # Act
            patched = recovery.transform(original, edits)
            restored = recovery.transform(patched, edits, reverse=True)
            # Assert
            self.assertEqual(restored, original)
            self.assertEqual(patched.count("FASTCAM_RECOVERY_TRACE"), len(edits))

    def test_ambiguous_anchor(self):
        # Arrange
        anchor = "  original();\n"
        # Act / Assert
        with self.assertRaises(ValueError):
            recovery.replace_once(anchor * 2, anchor, "changed\n")

    def test_indented_anchor(self):
        # Arrange - similar lines at different indent levels must not collide.
        original = "    original();\n  original();\n"
        # Act
        result = recovery.replace_once(original, "  original();\n", "  changed();\n")
        # Assert
        self.assertEqual(result, "    original();\n  changed();\n")


if __name__ == "__main__":
    unittest.main()
