from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import prepare_esphome_camera as driver
from verify_esphome import verify


class AdapterTests(unittest.TestCase):
    def test_image_identity_and_capacity(self):
        # Arrange - build a minimal ESP-IDF app descriptor with two slots.
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp)
            image = build / ".pioenvs" / build.name / "firmware.bin"
            image.parent.mkdir(parents=True)
            data = bytearray(512)
            data[0] = 0xe9
            data[32:36] = bytes.fromhex("3254cdab")
            data[80:87] = b"example"
            image.write_bytes(data)
            (build / "fastcam").mkdir()
            (build / "fastcam/provenance.json").write_text("{}")
            csv = build / "partitions.csv"
            csv.write_text("a,app,ota_0,,0x400,\nb,app,ota_1,,0x300,\n")
            # Act - measure headroom in the smaller slot.
            manifest = verify(build)
            # Assert - the smaller slot governs and neither overflow nor cross-flash is accepted.
            self.assertEqual(manifest["free_bytes"], 256)
            # Arrange - ESPHome 2026.12 defaults to a native ESP-IDF output directory.
            native = build / "build" / f"{build.name}.bin"
            native.parent.mkdir()
            image.rename(native)
            # Act - read the native build, then model an old PlatformIO binary left behind.
            self.assertEqual(verify(build), manifest)
            image.write_bytes(data)
            # Assert - refuse to verify an ambiguous build.
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                verify(build)
            native.unlink()
            image.write_bytes(data * 2)
            with self.assertRaisesRegex(ValueError, "two ESPHome OTA slots"):
                verify(build)
            data[80:93] = b"esp32_fastcam"
            image.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "identity"):
                verify(build)

    def test_adaptive_controls(self):
        # Arrange - model new, partial and legacy standalone settings.
        import runpy
        numbers = runpy.run_path(str(ROOT / "custom_components/fastcam/const.py"))["supported_numbers"]
        partial = dict(adaptive_bandwidth_config=True, adaptive_priority=0)
        # Act - resolve entities from each payload.
        legacy, some, all_fields = numbers({}), numbers(partial), numbers(dict(partial, adaptive_max_quality=25))
        # Assert - zero priority is supported and missing controls stay hidden.
        self.assertIn("fps", legacy)
        self.assertNotIn("adaptive_priority", legacy)
        self.assertIn("adaptive_priority", some)
        self.assertNotIn("adaptive_max_quality", some)
        self.assertIn("adaptive_max_quality", all_fields)

    def test_session(self):
        # Arrange - use production adapter code and engine headers with a simulated client.
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "fastcam_engine").symlink_to(ROOT / "engine", target_is_directory=True)
            for header in ("esphome/core/component", "esphome/core/preferences", "esphome/core/hal",
                           "esphome/core/log", "esphome/components/ota/ota_backend",
                           "esp_http_server", "esp_heap_caps", "esp_timer", "esp_psram",
                           *(f"esphome/components/{name}/{name}" for name in
                             ("select", "number", "sensor", "switch"))):
                stub = directory / (header + ".h")
                stub.parent.mkdir(exist_ok=True, parents=True)
                stub.touch()
            # Act - compile the simulated client against the real adapter.
            exe = directory / "client"
            for flags in ([], ["-DFASTCAM_OTA_LISTENER"]):
                subprocess.run(["c++", *flags, "-std=gnu++20", "-Wall", "-Werror", "-I", tmp,
                                "-I", str(ROOT / "tests/engine"), str(ROOT / "tests/esphome/session.cpp"),
                                "-o", str(exe)], check=True)
                # Assert - exercise the data path, persisted settings, OTA and failure cleanup.
                subprocess.run([str(exe)], timeout=5, check=True)

    def test_driver_revision_guard(self):
        # Arrange - supply a repository with a different upstream commit.
        with tempfile.TemporaryDirectory() as tmp:
            from unittest.mock import patch
            with patch("subprocess.check_output", return_value="wrong"), patch("subprocess.run") as run:
                # Act - reject the unexpected revision before copying any driver sources.
                with self.assertRaises(ValueError):
                    driver.prepare(Path(tmp))
                # Assert - no component or checkout operation was produced.
                self.assertFalse((Path(tmp) / "esp32-camera").exists())
                self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
