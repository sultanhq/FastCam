#!/usr/bin/env python3
"""Source transformation policy tests; real component roundtrip in firmware CI."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from camera_lifecycle import EDITS, transform

class LifecyclePatchTests(unittest.TestCase):
    def test_all_anchors_roundtrip(self):
        for path, edits in EDITS.items():
            with self.subTest(path=path):
                # Arrange - unique anchors, preserving unrelated bytes.
                original = "\n/* separator */\n".join(old for old,_ in edits)
                # Act
                patched = transform(path,original)
                # Assert
                self.assertNotEqual(original,patched)
                self.assertEqual(transform(path,patched,undo=True),original)

    def test_unknown_anchor_rejected(self):
        # Arrange
        for path,edits in EDITS.items():
            original = "\n".join(old for old,_ in edits)
            # Act / Assert - refuse missing and duplicated anchors.
            with self.assertRaises(ValueError):
                transform(path,original.replace(edits[0][0],"/* unknown */",1))
            with self.assertRaises(ValueError):
                transform(path,original+"\n"+edits[0][0])

if __name__=="__main__":
    unittest.main()
