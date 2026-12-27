"""Check real ESPHome app and slot sizes and record a private build manifest."""
import csv
import hashlib
import json
from pathlib import Path
import sys

from ota_update import parse_image


def verify(build):
    native = build / "build" / f"{build.name}.bin"
    legacy = build / ".pioenvs" / build.name / "firmware.bin"
    if native.exists() and legacy.exists():
        raise ValueError("Ambiguous firmware outputs. Clean the build directory and compile again")
    image = native if native.exists() else legacy
    data = image.read_bytes()
    if len(data) < 288 or data[0] != 0xe9 or data[32:36] != bytes.fromhex("3254cdab"):
        raise ValueError("Expected ESP-IDF application")
    project = data[80:112].split(b"\0")[0].decode()
    if not project or project == "esp32_fastcam":
        raise ValueError("Wrong target identity")
    try:
        parse_image(data)
    except ValueError:
        pass
    else:
        raise ValueError("ESPHome image accepted by the standalone updater")
    rows = csv.reader((build / "partitions.csv").read_text().splitlines(), skipinitialspace=True)
    slots = {row[2].strip(): int(row[4].strip(), 0) for row in rows
             if len(row) >= 5 and row[1].strip() == "app" and row[2].strip() in ("ota_0", "ota_1")}
    if len(slots) != 2 or len(data) > min(slots.values()):
        raise ValueError("Expected two ESPHome OTA slots large enough for this image")
    manifest = dict(target="esphome", project=project, node=build.name,
                    sha256=hashlib.sha256(data).hexdigest(), app_bytes=len(data),
                    slots=slots, free_bytes=min(slots.values()) - len(data),
                    sdk=data[144:176].split(b"\0")[0].decode(),
                    driver=json.loads((build / "fastcam/provenance.json").read_text()))
    (build / "fastcam-esphome.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


if __name__ == "__main__":
    print(json.dumps(verify(Path(sys.argv[1]).resolve()), indent=2))
