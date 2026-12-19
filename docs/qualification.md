# FastCam dual-target qualification (Epic #30)

This gate is intentionally **before** the ESPHome refactor: establish a reproducible reference on the existing confirmed standalone build. Then require both a matched fixed-Q and adaptive comparison, plus hardware/Frigate evidence, before adopting ESPHome. This is a host-only change; no new firmware version or camera code is introduced.

## Acceptance rules

| Check | Proposed gate |
|---|---|
| Decoded FPS | Every mode: candidate median >=95% reference median; candidate worst of three >=90% reference worst. Both fixed Q (priority 0) and adaptive full FPS priority (100) required, same max Q; investigate variations rather than hiding them in averages. |
| Camera integrity | Completed 60–600 s windows, 3 captures and 3 rounds of the four stability modes; no decoder warnings, camera/driver/quality errors or unexpected failures. One write failure at intentional FFmpeg disconnect is permitted only in a completed window. Matched camera claims/open/release counts. |
| Conditions | Exact physical camera, operator-attested same scene/light/position, same recorded image controls and LED off, same BSSID/channel/association width/TX power/power save; observed RSSI spread within 5 dB per mode, no Wi-Fi events across each entire case (including gaps between capture and stream), verified by both phase deltas and cumulative endpoint counters; reboot or missing evidence blocks a comparison. Weak but stable Wi-Fi is allowed. These are conservative matching checks, not proof the RF environment is identical. |
| Memory | >=16 KiB boot-lifetime and active internal free heap floor, >=1536 B video stack watermark, >=768 B control/telemetry/LED stack watermarks (standalone); ESPHome loop/API must publish measured task watermarks instead of invented placeholders; no boot-lifetime allocation failures. Watermarks must be sampled, positive and measured—not merely configured. |
| Frigate | From HA host (not Nimbus): >=10 min with detection and recording active plus another restream viewer; >=120 sampled socket counts, exactly one camera upstream connection, no streaming errors. Operator-recorded observations. |
| Persistence | Compare all saved camera settings before and after a full power cycle with test settings; LED off after restart. Operator evidence with exact device/ELF. |
| OTA / recovery | Distinct firmware update, explicit confirmation and running matching ELF after reboot; documented recovery/rollback verification on a USB-accessible test camera. No experimental migration on the relocated camera. |
| Flash | Exact app SHA + running ELF/version; retained verified generated partition CSV and recorded binary partition-table SHA; image within live 0x1f0000 slot and existing 4 MiB layout. ESPHome adapter must verify its own image and layout rather than reuse a standalone manifest. |

All thresholds above are initial conservative acceptance criteria, not claims that a board passes automatically. A FAIL rejects adoption; a BLOCKED means missing/incomparable evidence and requires investigation or retesting. A tool PASS for a **reference benchmark** is not an ESPHome adoption pass. An overall adoption PASS additionally requires both matched paired runs and operator evidence for each build.

## Standalone reference (on Nimbus)

Use the same confirmed v0.8.21.15+ build for both tests, preferably the tested 18 dBm profile. If firmware has not been updated, deploy and confirm the normal short trial first. Keep camera position, illumination/LED off and scene fixed; direct matrix requires Frigate and all other video clients stopped. Use fresh confirmed reboot before starting each qualification run so prior allocation failures/low heap do not pollute the result. Allow ~30–35 minutes per 120-second reference. If daylight has changed, do not claim a matched daytime comparison.

```bash
cd ~/fastcam/FastCam
git pull --ff-only
export FASTCAM_TOKEN="$(cat "$HOME/.config/fastcam/control-token")"
python3 tools/ota_update.py 192.168.4.85 status
./tools/deploy.sh --list

# Full adaptive reference. Exact retained image is selected from its running ELF.
python3 tools/qualification.py record 192.168.4.85 \
  --label V082115-REFERENCE-ADAPTIVE --scene garden-fixed-daylight \
  --priority 100 --max-quality 25 --seconds 120

# Fixed-Q control: proves the shared engine has not hidden a regression with
# extra compression. Match scene and settings; if the Q8 case itself fails,
# investigate and repeat rather than weakening the gate after the fact.
python3 tools/qualification.py record 192.168.4.85 \
  --label V082115-REFERENCE-FIXED --scene garden-fixed-daylight \
  --priority 0 --max-quality 25 --seconds 120
```

For shorter matched tests use `--seconds 60` on **both** targets. If automatic image selection is ambiguous pass `--artifact /home/rob/.local/state/fastcam/deploy/<exact-dir>` to bind the running ELF. The recorder verifies the actual binary SHA and descriptor and generated partition CSV, checks the confirmed OTA identity both before and after the run, invokes the existing stability matrix, and verifies restored settings. It writes only private local JSON and benchmark output, not images, video or credentials. A stopped/incomplete run stays incomplete. Save `qualification-results/<label>-<timestamp>/` on Nimbus.

```bash
python3 tools/qualification.py check qualification-results/<run-dir> --verbose
python3 tools/qualification.py evidence-template qualification-results/<adaptive-run-dir> \
  --output qualification-results/standalone-service-evidence.json
```

## Hardware evidence (operator checks, not an automated assertion)

Do not fill fields as passed merely because the matrix completed. The template is deliberately empty except for device/firmware identity. Record actual results and notes/timestamps. An empty template blocks adoption. The tool validates evidence format/identity and applies thresholds; it cannot independently certify physical observations.

### Frigate single upstream connection

Resume Frigate on the **Home Assistant Docker host**, using the existing direct MJPEG/go2rtc source. Enable detection and recording, and open an additional viewer of the **go2rtc restream**, not a direct camera URL. Confirm go2rtc has a usable stream and no independent native-camera stream is opening the sensor. In Frigate's UI check live video, detection, playable recording and stream errors. Sample socket counts on the HA host (adjust the Docker container name and camera IP/port if different):

```bash
FRIGATE_CONTAINER=frigate
docker ps --format '{{.Names}}'
set -o pipefail
PID="$(docker inspect -f '{{.State.Pid}}' "$FRIGATE_CONTAINER")"
test "$PID" -gt 0 || exit 1
sudo -v
# One upstream TCP connection should remain established in the Frigate namespace.
# Do not run in Nimbus's namespace. The raw go2rtc config may contain credentials;
# collect only socket counts, not URLs or full configuration.
(
  set -euo pipefail
  for i in $(seq 1 120); do
    sudo nsenter -t "$PID" -n ss -Htn state established dst 192.168.4.85:81 | wc -l
    sleep 5
  done
) | tee fastcam-frigate-connection-counts.txt
awk 'NR==1{min=max=$1} {if($1<min)min=$1;if($1>max)max=$1} END {print "samples=" NR, "min=" min, "max=" max}' fastcam-frigate-connection-counts.txt
```

Check this actually ran >=600 seconds and produced 120 observations, min=max=1. Record those counts and actual error observations; this is sampled evidence in the Frigate container network namespace, not proof other hosts never connect. Also check no additional direct camera clients from Home Assistant and camera integrity counters/lifecycle. If the stream uses a different go2rtc process/network namespace, sample that namespace instead. If there is no reliable permission to inspect connections, keep the gate BLOCKED.

### Persistence and OTA

On the same confirmed image, with viewers stopped, set known non-default, safe values for existing controls (e.g. adaptive priority/quality cap and orientation). Save the settings response locally before and after a full power cycle. Copy **only** these camera controls into `persistence.before/after`: resolution, quality, xclk, fps, brightness, contrast, saturation, wb_mode, ae_level, hmirror, vflip, auto_exposure, auto_gain, auto_wb, aec_value, agc_gain, adaptive_priority, adaptive_max_quality. The LED intentionally must be off on restart. Return to your normal settings. Record actual power-cycle test notes. Record distinct before/after ELF hashes from the actual OTA deployment, the confirmed and post-reboot ELF, and recovery test results from the USB-accessible test setup; do not attempt a partition/target migration as a qualification shortcut. Do not claim recovery has been exercised unless it has.

## Candidate adapter and final paired gate

The recorder currently uses the **existing standalone** authenticated OTA status to bind identity. The ESPHome external component does not exist yet. It must supply equivalent normalized benchmark controls, metrics, true measured loop/API stack watermarks (`fastcam_esphome_loop_stack_high_water` and `fastcam_esphome_api_stack_high_water`, explicitly map if shared task), target/image identity including confirmed boot and slot capacity, and validated candidate artifact/partition evidence. Do not fake FastCam OTA protocol or wrap ESPHome in a second camera engine. Add a native ESPHome identity adapter when implementing it. The offline gate accepts the same JSON schema and requires `target: esphome` by default.

The current host harness does not flash anything. A reference PASS is the starting point for the shared-engine refactor; after the candidate exists, record the equivalent two candidate runs and its service evidence. Then:

```bash
python3 tools/qualification.py compare \
  --baseline qualification-results/<standalone-adaptive> \
  --fixed-baseline qualification-results/<standalone-fixed> \
  --candidate qualification-results/<esphome-adaptive> \
  --fixed-candidate qualification-results/<esphome-fixed> \
  --baseline-evidence qualification-results/standalone-service-evidence.json \
  --candidate-evidence qualification-results/esphome-service-evidence.json \
  --confirm-matched-conditions \
  --output qualification-results/adoption-report.json
```

The attestation flag asserts the same physical camera/position/lighting; never use it merely to force a pass. Use `--candidate-target standalone` to evaluate a shared-engine standalone refactor with the same criteria. The gate returns 0 PASS, 1 FAIL, 2 BLOCKED. Missing pairs/service records or mismatched conditions cannot pass. The release process should require PASS before recommending the ESPHome target for actual use, not before compiling an experimental prototype.
