import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from packed_dma import OLD,NEW,transform
class PatchTest(unittest.TestCase):
    def test_patch_and_revert(self):
        # Arrange - exact upstream filter body.
        source='static size_t IRAM_ATTR ll_cam_dma_filter_jpeg(\n'+OLD+'\n}\n'
        # Act - apply twice, then revert.
        patched=transform(source)
        # Assert - idempotent and reversible.
        self.assertIn(NEW,patched);self.assertEqual(transform(patched),patched);self.assertEqual(transform(patched,True),source)
    def test_unknown_source(self):
        # Arrange - changed driver body.
        source='static size_t IRAM_ATTR ll_cam_dma_filter_jpeg(\n'+OLD.replace('dst[0]','dst[9]')+'\n}\n'
        # Act / Assert - fail closed rather than modifying unexpected code.
        with self.assertRaises(ValueError):transform(source)
if __name__=='__main__':unittest.main()
