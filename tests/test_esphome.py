from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import prepare_esphome_camera as driver


class AdapterTests(unittest.TestCase):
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
            subprocess.run(["c++", "-std=gnu++20", "-Wall", "-Werror", "-I", tmp,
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
