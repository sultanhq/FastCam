#!/usr/bin/env python3
"""FastCam LAN-only OTA: upload, inspect trial, then explicitly confirm."""
import argparse
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import struct
import sys
import time

PROTOCOL = "FASTCAM-OTA-V1-ROLLBACK-REQUIRED"
SLOT_BYTES = 0x1f0000
MIN_TOKEN = 16


def parse_image(data):
    """Reject common mistakes before sending any bytes to a camera."""
    if not 288 <= len(data) <= SLOT_BYTES or data[0] != 0xE9:
        raise ValueError("Invalid ESP application image length or magic")
    if struct.unpack_from("<H", data, 12)[0] != 0:
        raise ValueError("Expected ESP32 image, not a different ESP target")
    # ESP-IDF app descriptor follows the 24-byte image and 8-byte segment headers.
    if struct.unpack_from("<I", data, 32)[0] != 0xABCD5432:
        raise ValueError("Missing ESP-IDF application descriptor")
    def field(start, size):
        return data[start:start+size].split(b"\0", 1)[0].decode("ascii")
    if field(80, 32) != "esp32_fastcam":
        raise ValueError("Not an esp32_fastcam application image")
    if PROTOCOL.encode() not in data:
        raise ValueError("Image does not include FastCam OTA support")
    return {"version": field(48, 32), "elf_sha256": data[176:208].hex(),
            "sha256": hashlib.sha256(data).hexdigest()}


class Rejected(RuntimeError):
    pass


def request(host, token, path="/api/ota", method="GET", body=None, extra=None, timeout=10):
    conn = http.client.HTTPConnection(host, port=80, timeout=timeout)
    try:
        headers = {"X-FastCam-Token": token, "Connection": "close"}
        headers.update(extra or {})
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read(8192)
        if response.status != 200:
            raise Rejected(f"Camera rejected {method} {path}: HTTP {response.status}: {raw.decode(errors='replace')}")
        return json.loads(raw)
    finally:
        conn.close()


def status(host, token):
    result = request(host, token)
    if result.get("protocol") != PROTOCOL:
        raise RuntimeError("Unexpected OTA protocol; use USB recovery if necessary")
    return result


def check_target(before, image, size):
    if before.get("pending") or not before.get("can_update"):
        raise ValueError("Current boot is unconfirmed or has no verified rollback slot")
    if before.get("camera_busy"):
        raise ValueError("Stop Frigate and all other video/capture clients")
    if not isinstance(before.get("max_bytes"), int) or size > before["max_bytes"]:
        raise ValueError("Image exceeds inactive slot capacity")
    if before.get("slot") not in {"ota_0", "ota_1"} or before.get("next_slot") not in {"ota_0", "ota_1"} or before["next_slot"] == before["slot"]:
        raise ValueError("Unexpected OTA partition layout")
    if before.get("elf_sha256") == image["elf_sha256"]:
        raise ValueError("Identical build; use a distinct build for trial validation")


def upload(host, token, path):
    if path.stat().st_size > SLOT_BYTES:
        raise ValueError("Image larger than OTA slot")
    data = path.read_bytes()
    image = parse_image(data)
    before = status(host, token)
    check_target(before, image, len(data))
    print(f"Uploading {len(data)} bytes, {image['version']}, {before['slot']} -> {before['next_slot']}", flush=True)
    try:
        result = request(host, token, method="POST", body=data, extra={
            "Content-Type": "application/octet-stream", "X-FastCam-SHA256": image["sha256"]
        }, timeout=195)
        if result.get("accepted") is not True:
            raise RuntimeError("Unexpected upload response; inspect status before retrying")
    except (OSError, http.client.HTTPException, ValueError):
        # A reboot may close the connection before the response arrives.
        # Never re-upload automatically; check the actual running image.
        print("Upload response lost; checking running firmware without retrying", file=sys.stderr)
    until = time.monotonic() + 60
    while time.monotonic() < until:
        time.sleep(2)
        try:
            after = status(host, token)
        except (OSError, http.client.HTTPException, ValueError, Rejected):
            continue
        if (after.get("slot") == before["next_slot"] and
                after.get("elf_sha256") == image["elf_sha256"] and after.get("pending") is True and after.get("ready") is True):
            print(json.dumps(after, indent=2))
            print("Trial boot verified. Test camera/stream immediately, then CONFIRM explicitly:")
            print(f"python3 tools/ota_update.py {host} confirm --expect-elf-sha {image['elf_sha256']}")
            return after
    raise RuntimeError("Could not verify trial boot; do not retry blindly. Check OTA status/USB and allow rollback deadline.")


def confirm(host, token, expected):
    if not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise ValueError("Expected 64-character ELF SHA256")
    expected = expected.lower()
    current = status(host, token)
    if not current.get("pending") or current.get("elf_sha256") != expected or not current.get("ready"):
        raise ValueError("No matching, ready trial image")
    if current.get("camera_busy"):
        raise ValueError("Stop test stream before confirming")
    result = request(host, token, "/api/ota/confirm", "POST", b"",
                     {"X-FastCam-ELF-SHA256": expected})
    if result.get("confirmed") is not True:
        raise RuntimeError("Confirmation not acknowledged; check status")
    final = status(host, token)
    if final.get("pending") or final.get("elf_sha256") != expected or not final.get("can_update"):
        raise RuntimeError("Confirmation could not be verified")
    return final


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="camera IPv4 address or LAN hostname (port 80)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    up = sub.add_parser("upload")
    up.add_argument("image", type=Path)
    confirm_parser = sub.add_parser("confirm")
    confirm_parser.add_argument("--expect-elf-sha", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9.-]+", args.host):
        parser.error("Use a camera IPv4 address or LAN hostname, not a URL")
    token = os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam control token: ")
    if not MIN_TOKEN <= len(token) < 128 or any(not 33 <= ord(c) <= 126 for c in token):
        parser.error("OTA requires a strong 16–127 character printable ASCII token without spaces")
    try:
        if args.command == "upload":
            upload(args.host, token, args.image)
        else:
            result = confirm(args.host, token, args.expect_elf_sha) if args.command == "confirm" else status(args.host, token)
            print(json.dumps(result, indent=2))
    except (OSError, ValueError, RuntimeError, http.client.HTTPException) as exc:
        parser.exit(1, f"OTA: {exc}\n")


if __name__ == "__main__":
    main()
