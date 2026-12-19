import hashlib
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ota_update as ota


def firmware():
    data = bytearray(512)
    data[0] = 0xE9
    struct.pack_into("<I", data, 32, 0xABCD5432)
    data[48:57] = b"0.8.21.13"
    data[80:93] = b"esp32_fastcam"
    data[176:208] = bytes(range(32))
    data[300:300+len(ota.PROTOCOL)] = ota.PROTOCOL.encode()
    return bytes(data)


class OtaTests(unittest.TestCase):
    def test_image_metadata(self):
        # Arrange - a representative ESP32 FastCam app descriptor.
        image = firmware()
        # Act
        meta = ota.parse_image(image)
        # Assert - exact version and two different hashes.
        self.assertEqual(meta["version"], "0.8.21.13")
        self.assertEqual(meta["elf_sha256"], bytes(range(32)).hex())
        self.assertEqual(meta["sha256"], hashlib.sha256(image).hexdigest())

    def test_incompatible_images(self):
        # Arrange - wrong chip, missing marker, wrong project, oversized and truncated.
        wrong_chip = bytearray(firmware())
        wrong_chip[12] = 1
        wrong_project = bytearray(firmware())
        wrong_project[80] = ord("x")
        missing_marker = firmware()[:288]
        # Act / Assert - all fail before networking.
        for image in (bytes(wrong_chip), bytes(wrong_project), missing_marker,
                      b"x" * (ota.SLOT_BYTES+1), b"\xe9"):
            with self.subTest(length=len(image)), self.assertRaises(ValueError):
                ota.parse_image(image)

    def test_preflight_rejects_busy_or_unverified_target(self):
        # Arrange - valid metadata and camera with known slot.
        image = ota.parse_image(firmware())
        status = {"pending": False, "camera_busy": False, "can_update": True,
                  "max_bytes": ota.SLOT_BYTES, "slot": "ota_0", "next_slot": "ota_1",
                  "elf_sha256": "f"*64}
        # Act / Assert
        ota.check_target(status, image, 512)
        for changes in ({"camera_busy": True}, {"pending": True}, {"can_update": False},
                        {"max_bytes": 500}, {"next_slot": "ota_0"}, {"elf_sha256": image["elf_sha256"]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                ota.check_target(dict(status, **changes), image, 512)

    def test_confirmation_checks_exact_image_and_final_state(self):
        # Arrange - ready trial and successfully confirmed state.
        sha = "a"*64
        trial = {"pending": True, "ready": True, "elf_sha256": sha}
        confirmed = dict(trial, pending=False, can_update=True)
        # Act
        with patch.object(ota, "status", side_effect=[trial, confirmed]), patch.object(
                ota, "request", return_value={"confirmed": True}) as request:
            result = ota.confirm("camera.local", "private-token-example", sha)
        # Assert
        self.assertEqual(result, confirmed)
        self.assertEqual(request.call_args.args[5], {"X-FastCam-ELF-SHA256": sha})

    def test_confirmation_does_not_send_for_wrong_image(self):
        # Arrange
        with patch.object(ota, "status", return_value={"pending": True, "ready": True, "elf_sha256": "b"*64}), patch.object(ota, "request") as request:
            # Act / Assert
            with self.assertRaises(ValueError):
                ota.confirm("camera.local", "private-token-example", "a"*64)
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
