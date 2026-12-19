"""Check generated ESP-IDF partition table against the USB migration contract."""
import csv
from pathlib import Path
import sys


def number(value):
    value = value.strip().lower()
    if value.endswith("k"):
        return int(value[:-1]) * 1024
    if value.endswith("m"):
        return int(value[:-1]) * 1024 * 1024
    return int(value, 0)


# Arrange - expected NVS/PHY locations from ESP-IDF single-app table and OTA slots.
expected = {"nvs": ("data", "nvs", 0x9000, 0x6000),
            "phy_init": ("data", "phy", 0xf000, 0x1000),
            "ota_0": ("app", "ota_0", 0x10000, 0x1f0000),
            "ota_1": ("app", "ota_1", 0x200000, 0x1f0000),
            "otadata": ("data", "ota", 0x3f0000, 0x2000)}
# Act - parse generated table, not just the source CSV.
with Path(sys.argv[1]).open() as f:
    actual = {r[0].strip(): (r[1].strip(), r[2].strip(), number(r[3]), number(r[4]))
              for r in csv.reader(line for line in f if line.strip() and not line.startswith("#"))}
# Assert - preserve NVS/PHY and exact nonoverlapping app slots.
assert actual == expected, actual
for a, b in zip(sorted(actual.values(), key=lambda r: r[2]), sorted(actual.values(), key=lambda r: r[2])[1:]):
    assert a[2] + a[3] <= b[2]
assert max(r[2]+r[3] for r in actual.values()) <= 0x400000
print("OTA partition layout verified")
