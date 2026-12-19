# Versioned private deployments on Nimbus

The helper builds an explicit FastCam version from Git and can initiate an
OTA trial. It does not merge Git history, change your checkout, perform a
USB flash or confirm an OTA trial. It is currently scoped to the preferred
DVP14 OTA development profile: ESP-IDF 5.4.2, NewReno, Timer50,
DMA56/block8, JPEG200%, camera lifecycle and integrity-detail. Existing
private camera/network settings (including adaptive startup and stall
diagnostic choices) are copied; the helper applies only OTA and DVP14 and
checks the expected profile after reconfiguration.

## Where versions live

- **GitHub source versions:** prefer immutable annotated tags such as
  `v0.8.21.13` on the exact verified release commit. A maintainer should
  create the tag after merge/CI, not on an unverified build. Keep older
  tags; never retag a version to different code. The helper fetches tags
  and uses the matching tag; if there is no tag, it uses origin/main only
  when its declared version matches exactly. For an unreleased experiment
  explicitly specify its branch or exact commit with `--ref`.
- **Private built firmware:** each build gets its own mode-0700 directory
  under `~/.local/state/fastcam/deploy/`, named by version and Git SHA.
  The directory contains source, a private sdkconfig, managed component
  source, binary, ELF/debug symbols, partition table, and deployment.json
  with version, Git commit, profile, SDK image, binary SHA256, ELF SHA256,
  and configuration SHA256. A version can have more than one local build;
  choose the exact directory to reuse it. These files contain Wi-Fi
  credentials and the control token. **Never publish them as GitHub
  Releases/assets or commit the directory.** Keep them private on Nimbus.
  Remove obsolete directories manually only when no longer needed.
- **Camera:** two application slots retain the current confirmed image and
  previous candidate/rollback image. This is not an archive of every version.

To list fetched tags and completed local builds:

```sh
./tools/deploy.sh --list
```

Once a release is merged, for example, a maintainer can tag the exact
verified merge commit from a clean/up-to-date trusted checkout:

```sh
git fetch origin --tags
# Substitute the actual verified release commit, not an arbitrary HEAD.
git tag -a v0.8.21.13 VERIFIED_COMMIT_SHA -m "FastCam v0.8.21.13"
git push origin refs/tags/v0.8.21.13
```

The helper never creates or pushes tags. The version in the selected
source and binary must both match the command argument; the manifest
retains the resolved exact SHA even for a branch build.

## Build and OTA

After the initial USB migration and rollback validation in [ota.md](ota.md),
with all viewers stopped and your strong control token configured in the
private sdkconfig:

```sh
cd ~/fastcam/FastCam
./tools/deploy.sh 192.168.4.85 --version 0.8.21.13
```

Use a different release or build from the currently running image (OTA
refuses an identical ELF). Before tagging, select an exact experimental ref:

```sh
./tools/deploy.sh 192.168.4.85 --version 0.8.21.13 --ref origin/experimental/v0.8.21.13-ota
```

The script uses the same Docker workflow as the existing Nimbus build.
It defaults to `sudo docker` (use `--no-sudo` if rootful Docker already works
without sudo). Run the helper as your normal Nimbus user, not with sudo.
The disposable container starts with root only to give your UID/GID write
access to its pinned SDK's lwIP component; it drops to your UID/GID before
running project code or compiling. It never changes ownership on the host
bind mount. Rootless Docker UID mappings have not been validated. It reads the strong token from your private sdkconfig
instead of printing/prompting for it. If FASTCAM_TOKEN is set it must match
that configuration. If you use a separate configuration, pass
`--config /private/path/sdkconfig`. The script fetches the trusted origin,
builds in a fresh private directory, checks the generated partition table
and app image/version, verifies camera status and launches OTA. It prints
the exact confirmation command after the new image boots. **Test a real
camera stream and then confirm manually** before the 180-second limit.
Do not run another update until the current trial is confirmed or rolled
back. The CLI assumes trusted LAN access and does not use TLS/signatures.

## Initial USB migration or build without upload

```sh
./tools/deploy.sh 192.168.4.85 --version 0.8.21.13 --build-only
```

This produces and verifies a private build with no camera/network contact
(other than Git fetch and Docker dependencies); it does not flash the
device. Use the printed build directory and follow [ota.md](ota.md) for
the separately controlled one-time USB partition migration (backup,
partition and flash argument checks, metadata erase restricted to initial
migration). Never automatically erase flash or change partitions over OTA.

## Reuse a specific compiled image without building again

```sh
./tools/deploy.sh 192.168.4.85 --version 0.8.21.13 --artifact "$HOME/.local/state/fastcam/deploy/EXACT_DIRECTORY"
```

The manifest, sdkconfig SHA, project, OTA marker, version and binary/ELF
digest must still match. No Git fetch or Docker build is performed in this
mode. The artifact's compiled credentials must match the target camera.
Keep the actual earlier validated binary if you want to deploy a particular
known-good older OTA-compatible release rather than rebuilding it.
Do not deploy firmware before OTA support was added, a single-app image,
or a release with an incompatible bootloader/layout with this tool.

The helper does not verify hardware runtime behavior, nor is artifact
hashing a signature. A trusted Git checkout/SDK host and real webcam test
are still required; new OTA/SDK layout changes may need a new deployment
profile before this helper is suitable.
