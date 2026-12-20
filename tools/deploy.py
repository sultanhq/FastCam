#!/usr/bin/env python3
"""Build an exact FastCam version privately on Nimbus and optionally start an OTA trial."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from ota_update import parse_image, status, upload, SLOT_BYTES

ROOT = Path(__file__).resolve().parents[1]
STATE = Path.home() / ".local/state/fastcam/deploy"
IMAGE = "espressif/idf:v5.4.2"
VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:\.\d+)?")
CONFIG_KEYS = {
    "CONFIG_FC_OTA": "y",
    "CONFIG_PARTITION_TABLE_CUSTOM": "y",
    "CONFIG_PARTITION_TABLE_CUSTOM_FILENAME": '"partitions_ota.csv"',
    "CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE": "y",
    "CONFIG_FC_UXGA_DVP_DIVIDER": "14",
    "CONFIG_FC_TIMING_DIAGNOSTICS": "y",
    "CONFIG_FC_DIRECT_MJPEG": "y",
    "CONFIG_FC_VIDEO_TASK_CORE": "0",
    "CONFIG_FC_VIDEO_STACK_BYTES": "6144",
    "CONFIG_CAMERA_CORE1": "y",
    "CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM": "16",
    "CONFIG_ESP_WIFI_TX_BA_WIN": "12",
    "CONFIG_LWIP_TCP_SND_BUF_DEFAULT": "32120",
    "CONFIG_LWIP_TCP_TMR_INTERVAL": "50",
    "CONFIG_LWIP_TCP_RTO_TIME": "1500",
    "CONFIG_LWIP_TCPIP_TASK_AFFINITY_CPU1": "y",
    "CONFIG_LWIP_TCPIP_TASK_PRIO": "18",
    "CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ_240": "y",
    "CONFIG_SPIRAM_SPEED_40M": "y",
    "CONFIG_ESPTOOLPY_FLASHSIZE_4MB": "y",
}

# Docker's pinned SDK is root-owned. Prepare only the disposable SDK
# component that our NewReno patch modifies, then irrevocably drop to the
# caller's host UID/GID before any mounted project code is executed.
SDK_BOOTSTRAP = r"""
import os
from pathlib import Path
import subprocess
import sys

uid, gid = int(sys.argv[1]), int(sys.argv[2])
if os.geteuid() != 0 or uid <= 0 or gid < 0:
    sys.exit("SDK bootstrap requires container root and a non-root build UID")
sdk = Path(os.environ["IDF_PATH"]).resolve()
if sdk != Path("/opt/esp/idf"):
    sys.exit("Unexpected SDK location; refusing to change ownership")
component = sdk / "components/lwip"
if not component.is_dir() or component.is_symlink() or component.resolve() != component:
    sys.exit("Unexpected lwIP component location")
# Do not follow symlinks or touch /project (the host bind mount).
subprocess.run(["chown", "-R", "-P", "-h", "--", f"{uid}:{gid}", str(component)], check=True)
os.setgroups([])
os.setgid(gid)
os.setuid(uid)
if os.getuid() != uid or os.geteuid() != uid or os.getgid() != gid or os.getegid() != gid:
    sys.exit("Failed to drop build privileges")
os.umask(0o077)
os.execvpe("bash", ["bash", "-c", sys.argv[3]], os.environ)
"""

BUILD_SCRIPT = r"""
set -euo pipefail
. "$IDF_PATH/export.sh"
python tools/apply_profile.py ota cam-dvp14
idf.py reconfigure
python tools/deploy.py --check-config sdkconfig
python tools/jpeg_buffer.py --percent 200
python tools/dma_ring.py --ring-kib 56 --block-kib 8
# Older compatible refs do not have event correlation; preserve their original profile.
if grep -q -- '--integrity-events' tools/camera_diagnostics.py; then
    DIAG_MODE=--integrity-events
else
    DIAG_MODE=--integrity-detail
fi
python tools/camera_diagnostics.py "$DIAG_MODE"
python tools/lwip_newreno.py newreno
python tools/jpeg_buffer.py --percent 200 --check
python tools/dma_ring.py --ring-kib 56 --block-kib 8 --check
python tools/camera_diagnostics.py "$DIAG_MODE" --check
python tools/camera_lifecycle.py check-stock
python tools/camera_lifecycle.py lifecycle
idf.py build
python tools/camera_lifecycle.py check-lifecycle
python tools/lwip_newreno.py check-newreno
python "$IDF_PATH/components/partition_table/gen_esp32part.py" build/partition_table/partition-table.bin > build/ota-partitions.csv
python tests/test_ota_layout.py build/ota-partitions.csv
"""


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], text=True, capture_output=True, check=False)


def version_at(root, sha):
    result = git(root, "show", f"{sha}:CMakeLists.txt")
    if result.returncode:
        raise ValueError("Selected revision has no readable CMakeLists.txt")
    matches = re.findall(r"(?im)^\s*project\s*\(\s*esp32_fastcam\s+VERSION\s+([\d.]+)\s*\)", result.stdout)
    if len(matches) != 1:
        raise ValueError("Could not identify a unique FastCam project version")
    return matches[0]


def resolve_ref(root, version, explicit=None):
    if not VERSION_RE.fullmatch(version):
        raise ValueError("Specify an exact numeric firmware version (e.g. 0.8.21.13)")
    def rev(ref):
        result = git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        sha = result.stdout.strip()
        return sha if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", sha) else None

    if explicit:
        selected = rev(explicit)
        if not selected:
            raise ValueError("Requested ref or commit was not found; use origin/<branch>, tag or SHA")
    else:
        tags = {r for name in (f"refs/tags/v{version}", f"refs/tags/{version}") if (r := rev(name))}
        if len(tags) > 1:
            raise ValueError("Conflicting version tags; specify an exact --ref")
        selected = next(iter(tags), None)
        if selected is None:
            # A tag is preferred. Allow current main only if it declares the
            # exact requested version, never silently deploy latest.
            selected = rev("refs/remotes/origin/main")
            if not selected or version_at(root, selected) != version:
                raise ValueError("No matching version tag or main version; specify --ref origin/<branch> or a commit SHA")
    actual = version_at(root, selected)
    if actual != version:
        raise ValueError(f"Revision declares {actual}; requested {version}. Nothing flashed.")
    return selected


def read_config(path):
    values = {}
    for line in path.read_text().splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            k, v = line.split("=", 1)
            values[k] = v
    return values


def private_token(values):
    try:
        ssid = json.loads(values.get("CONFIG_FC_SSID", '""'))
        token = json.loads(values.get("CONFIG_FC_LED_TOKEN", '""'))
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid credential configuration; open sdkconfig in menuconfig") from exc
    if not isinstance(ssid, str) or not ssid or not isinstance(token, str) or not 16 <= len(token) < 128 or any(not 33 <= ord(c) <= 126 for c in token):
        raise ValueError("Private sdkconfig needs a Wi-Fi SSID and a strong 16–127 character printable ASCII OTA token")
    # If the user has supplied a token, ensure it agrees with the compiled
    # credential rather than silently deploying an unreachable image.
    if os.environ.get("FASTCAM_TOKEN") and os.environ["FASTCAM_TOKEN"] != token:
        raise ValueError("FASTCAM_TOKEN does not match the selected private sdkconfig")
    return token


def verify_config(values):
    differences = [key for key, expected in CONFIG_KEYS.items() if values.get(key) != expected]
    if differences:
        raise ValueError("Not the expected DVP14 experimental profile: " + ", ".join(differences))
    private_token(values)


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_image(path, expected_version):
    if path.stat().st_size > SLOT_BYTES:
        raise ValueError("App exceeds the OTA partition")
    meta = parse_image(path.read_bytes())
    if meta["version"] != expected_version:
        raise ValueError(f"Built image is {meta['version']}, not requested {expected_version}. Nothing flashed.")
    return meta


def preflight(host, token):
    current = status(host, token)
    if current.get("pending") or not current.get("can_update") or current.get("camera_busy"):
        raise ValueError("Camera is busy or not on a confirmed OTA slot. Stop clients/confirm or complete the USB migration first.")
    print(f"Camera currently runs {current.get('version')} on {current.get('slot')}", flush=True)


def docker_build_command(work, script, no_sudo):
    uid, gid = os.getuid(), os.getgid()
    if uid <= 0:
        raise ValueError("Run deploy.sh as your normal Nimbus user, not sudo; Docker elevates only the container bootstrap")
    return ([] if no_sudo else ["sudo"]) + [
        "docker", "run", "--rm", "--user", "0:0",
        "-e", "HOME=/tmp", "-v", f"{work}:/project", "-w", "/project",
        IMAGE, "python3", "-I", "-c", SDK_BOOTSTRAP, str(uid), str(gid), script,
    ]


def prepare_build(root, sha, version, config, no_sudo):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    # mkdtemp is 0700 even if the parent directory already existed.
    work = Path(tempfile.mkdtemp(prefix=f"{version}-{sha[:12]}-", dir=STATE))
    print(f"Private build directory: {work}", flush=True)
    archive = work / "source.tar"
    subprocess.run(["git", "-C", str(root), "archive", "--format=tar", "-o", str(archive), sha], check=True)
    subprocess.run(["tar", "-xf", str(archive), "-C", str(work)], check=True)
    archive.unlink()
    # Do not reuse mutable component/build trees or edit the original sdkconfig.
    config_copy = work / "sdkconfig"
    shutil.copyfile(config, config_copy)
    config_copy.chmod(0o600)
    # The following launcher is taken from the current trusted checkout.
    # It verifies config inside the build even when deploying an older
    # compatible revision that did not itself contain the deployment helper.
    checker = work / "tools" / "_deploy_config_check.py"
    checker.write_bytes(Path(__file__).read_bytes())
    script = BUILD_SCRIPT.replace("python tools/deploy.py --check-config", "python tools/_deploy_config_check.py --check-config")
    argv = docker_build_command(work, script, no_sudo)
    try:
        subprocess.run(argv, check=True)
    finally:
        checker.unlink(missing_ok=True)
    verify_config(read_config(config_copy))
    binary = work / "build/esp32_fastcam.bin"
    meta = verify_image(binary, version)
    manifest = dict(meta, git_commit=sha, profile="dvp14-ota", sdk_image=IMAGE,
                    app="build/esp32_fastcam.bin", elf="build/esp32_fastcam.elf",
                    config_sha256=sha256(config_copy))
    (work / "deployment.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({k: v for k, v in manifest.items() if k != "config_sha256"}, indent=2))
    return work, manifest


def read_artifact(directory, version):
    # Select a specific retained build, not the newest folder.
    manifest = json.loads((directory / "deployment.json").read_text())
    if manifest.get("version") != version or manifest.get("profile") != "dvp14-ota":
        raise ValueError("Artifact manifest does not match requested version/profile")
    config = directory / "sdkconfig"
    if manifest.get("config_sha256") != sha256(config):
        raise ValueError("Artifact sdkconfig has changed")
    binary = directory / "build/esp32_fastcam.bin"
    actual = verify_image(binary, version)
    if any(manifest.get(key) != actual[key] for key in ("sha256", "elf_sha256")):
        raise ValueError("Artifact binary has changed since build")
    verify_config(read_config(config))
    return manifest


def list_versions(root=ROOT, state=STATE):
    tags = git(root, "tag", "--list")
    versions = sorted(tag for tag in tags.stdout.splitlines()
                      if VERSION_RE.fullmatch(tag.removeprefix("v")))
    print("Local Git version tags (refreshed on deploy fetch):")
    print("\n".join(versions) if versions else "  No version tags fetched yet")
    print(f"\nRetained private builds in {state}:")
    found = False
    for path in sorted(state.glob("*/deployment.json")):
        try:
            data = json.loads(path.read_text())
            print(f"  {data['version']}  {data['git_commit'][:12]}  ELF {data['elf_sha256'][:12]}  {path.parent}")
            found = True
        except (ValueError, OSError, KeyError, TypeError):
            print(f"  Unreadable manifest: {path}")
    if not found:
        print("  No completed build manifests")

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--list"]:
        list_versions()
        return
    if len(argv) == 2 and argv[0] == "--check-config":
        # Called only inside the clean SDK container. Never dump credentials.
        verify_config(read_config(Path(argv[1])))
        print("DVP14 OTA configuration verified")
        return
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host", help="camera IPv4 address or LAN hostname")
    p.add_argument("--version", required=True, help="exact firmware version, e.g. 0.8.21.13")
    p.add_argument("--ref", help="explicit origin/<branch>, tag or Git SHA when not released")
    p.add_argument("--config", type=Path, default=ROOT/"sdkconfig", help="private SDK configuration (default sdkconfig)")
    p.add_argument("--artifact", type=Path, help="reuse one exact retained deployment directory instead of rebuilding")
    p.add_argument("--build-only", action="store_true", help="build and save artifacts, do not contact or flash camera")
    p.add_argument("--no-sudo", action="store_true", help="run Docker without sudo")
    args = p.parse_args(argv)
    if not VERSION_RE.fullmatch(args.version) or not re.fullmatch(r"[A-Za-z0-9.-]+", args.host):
        p.error("Use an exact numeric version and a camera IPv4 address/LAN hostname")
    if args.artifact and args.ref:
        p.error("--artifact and --ref are mutually exclusive")
    try:
        os.umask(0o077)
        if args.artifact:
            work = args.artifact.resolve()
            manifest = read_artifact(work,args.version)
            token = private_token(read_config(work/"sdkconfig"))
        else:
            config = args.config.resolve()
            token = private_token(read_config(config))
            if not args.build_only:
                preflight(args.host,token)
            # Fetch without changing the user's checked-out files or branch.
            subprocess.run(["git","-C",str(ROOT),"fetch","--tags","origin"],check=True)
            sha = resolve_ref(ROOT,args.version,args.ref)
            print(f"Selected firmware {args.version}, commit {sha}",flush=True)
            work, manifest = prepare_build(ROOT,sha,args.version,config,args.no_sudo)
            if private_token(read_config(work/"sdkconfig")) != token:
                raise ValueError("Build changed the token unexpectedly")
        print(f"Firmware: {work / 'build/esp32_fastcam.bin'}",flush=True)
        print(f"Manifest: {work / 'deployment.json'}",flush=True)
        if args.build_only:
            print("Build only: nothing uploaded or USB-flashed.")
            return
        # Recheck after build (other viewers or updates may have started).
        preflight(args.host,token)
        upload(args.host,token,work/"build/esp32_fastcam.bin")
        print("Trial only. Verify real camera video and run the printed manual confirmation command before expiry.")
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError, http.client.HTTPException) as exc:
        # CalledProcessError can include command arguments; these never contain
        # credentials. Do not print SDK configuration content.
        p.exit(1, f"Deployment stopped: {exc}\n")


if __name__ == "__main__":
    main()
