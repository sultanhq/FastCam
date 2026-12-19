# Mesh diagnostics (experimental v0.8.21.14)

FastCam already scans all allowed channels and sorts compatible APs by RSSI on association with the strongest-AP profile. It does not continuously roam. In the daylight test the camera achieved near-target capture FPS but only about 2–4 decoded FPS at weak Wi-Fi. A restart changed BSSID, but the observed signals were -75 and -79 dBm. These are observations, not proof that the mesh has a better node or that RSSI alone explains all throughput loss.

## Deploy and inspect

Stop Frigate and other video clients first. Keep the previous confirmed OTA image and USB recovery backup. From Nimbus, after merging the experimental version:

```bash
cd ~/fastcam/FastCam
git pull --ff-only
export FASTCAM_TOKEN="$(cat "$HOME/.config/fastcam/control-token")"
./tools/deploy.sh 192.168.4.85 --version 0.8.21.14
```

During the 180-second trial, immediately run a short real camera test:

```bash
python3 tools/quality_matrix.py 192.168.4.85 --preset integrity --label V082114-MESH-TRIAL --seconds 30 --captures 1 --stop-on-low-heap
```

Only confirm if the real stream and camera are working, using the exact ELF confirmation command printed by deploy. A pending trial refuses mesh scans and reselection. After confirmation:

```bash
python3 tools/wifi_mesh.py 192.168.4.85 scan
python3 tools/wifi_mesh.py 192.168.4.85 status
```

The scan lists at most 16 visible same-SSID records, including BSSID, channel, RSSI, auth-mode compatibility and preferred candidate. It reports whether the original association remained stable and whether results were truncated. It never returns the network password or token. Scan RSSI is a short observation, not a measure of backhaul bandwidth, interference or sustained throughput. Only run it while idle; off-channel scans can briefly interrupt Wi-Fi traffic. Repeat after at least ten seconds to compare readings.

If the scan shows a substantially better compatible AP, and the camera has no active video client, wait at least ten seconds after the scan and request a fresh checked reselection:

```bash
python3 tools/wifi_mesh.py 192.168.4.85 reselect
sleep 25
python3 tools/wifi_mesh.py 192.168.4.85 status
curl -fsS http://192.168.4.85/api/network | python3 -m json.tool
```

The request queues a scan, not an unconditional disconnect. It only requests a normal strongest-signal reconnect if current RSSI is <= -70 dBm, an alternate compatible BSSID is >= -75 dBm and at least 10 dB stronger, and the association is stable. It does not pin a BSSID or modify saved settings. The driver may select the original AP again. Reconnection can temporarily make HTTP unavailable. Do not blindly retry a timed-out POST. Wait and check the status first. A reselect has a 60-second cooldown; ongoing camera/OTA ownership and pending trial boots reject scans or reselection. Low idle internal heap also rejects scans.

If no stronger AP is found, improve coverage, camera orientation or placement before changing encoding settings or repeating the full matrix.

## Opt-in automatic idle checks

Automatic reselection defaults off. Only experiment after verifying manual scan/reselection and continuing hardware validation. Apply the optional profile before building the next OTA artifact:

```bash
python3 tools/apply_profile.py wifi-idle-roam
./tools/deploy.sh 192.168.4.85 --version 0.8.21.14
```

The firmware must first observe six consecutive idle/weak telemetry samples, with connection age >=60 seconds, and at least five minutes between checks. The same candidate and exclusive-claim rules apply. The check is idle-only but an operation starting during it can be rejected, and a reconnect temporarily interrupts network availability. No ongoing stream is deliberately disconnected. The normal reconnect policy remains responsible for reconnecting if Wi-Fi drops. To disable automatic checks, apply `wifi-idle-roam-off` and rebuild/deploy with the normal confirmation process. Compare ELF hashes because profile changes may retain the same version number.

## Validation

Host regression tests exercise candidate selection, cooldown, idle observations and authenticated CLI request behavior. CI builds both OTA variants (automatic checks off and on). Hardware qualification still requires a real mesh, safe OTA trials, repeated RSSI observations, a scan while a client holds the camera (expect busy), and representative idle/stream benchmark comparisons. No claim of stronger signal or better FPS is made without those tests.
