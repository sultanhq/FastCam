# Experimental v0.8.21.15: FPS versus JPEG image quality

The previous UXGA-only controller used fixed frame-size thresholds. In daylight with about 3.4–4.5 Mbps of payload, all six UXGA runs hit Q25 while SVGA/XGA held Q10. This version adds bandwidth-aware feedback across all MJPEG resolutions. Snapshots and capture-only benchmarks retain requested quality.

## Settings

In the camera page, select a preferred JPEG Q (lower number is better), then move **Adaptive priority**:

- 0: fixed requested Q; no adaptive changes.
- 1–99: target approximately 50–100% of the selected FPS cap, with increasing emphasis on FPS.
- 100: aim for the full FPS cap (not a bandwidth guarantee).

**Maximum adaptive compression (Q)** defaults to 25 and can be increased explicitly. Q30–35 should be evaluated visually first; larger values may lose recognition detail. The algorithm never makes Q worse than the configured limit unless the manually requested Q itself is already higher. It never changes resolution, requested FPS, requested quality or saved preferences during a stream. Like other camera settings, saving a change ends the stream; reconnect to apply it. Settings are stored separately from the unchanged v1 camera blob so a previous confirmed firmware can read its existing settings after rollback. The older image ignores the added preference record.

The existing HTTP endpoint accepts both settings. Read them with:

```bash
curl -fsS http://192.168.4.85/api/settings | python3 -m json.tool
```

To update them using the existing control token (do not paste the token into chat or URLs):

```bash
export FASTCAM_TOKEN="$(cat "$HOME/.config/fastcam/control-token")"
python3 - <<'PY'
import sys, os
sys.path.insert(0,"tools")
from quality_matrix import request
print(request("192.168.4.85", "/api/settings", os.environ["FASTCAM_TOKEN"],
              {"adaptive_priority":100,"adaptive_max_quality":35}))
PY
```

## Algorithm

The controller measures successful JPEG payload writes and wall-time frame completions in one-second windows. Application goodput and server write-service rate are estimates; TCP buffers can hide congestion and server write completion does not establish remote decode success or PHY rate. A shortfall versus the priority-adjusted FPS goal plus sustained write occupancy is necessary to degrade quality. Two consecutive pressure windows prompt a small Q increase, bounded by the user cap. Recover one Q step after ten healthy windows. A one-second settling interval follows a successful sensor write. Capture starvation and FPS pacing must not by themselves drive compression. No Wi-Fi/RSSI-based hardcoded frame budget, client acknowledgements, probe traffic, allocation, camera pipeline or transport changes. Live sensor register updates remain experimental.

Metrics include `fastcam_adaptive_bandwidth_config`, `fastcam_adaptive_priority`, `fastcam_adaptive_max_quality` (effective active session limit), `fastcam_adaptive_estimate_valid`, `fastcam_adaptive_payload_bps`, `fastcam_adaptive_write_rate_bps`, `fastcam_adaptive_target_bytes`, `fastcam_adaptive_goal_mfps`, `fastcam_adaptive_measured_mfps`, `fastcam_adaptive_limited`, current Q and existing change/error counters. Session metrics are retained after stream completion; inspect only the matching session, and treat zero/invalid estimates as unknown.

## Compare the image quality and FPS

Keep position, light, resolution and scene consistent. Stop Frigate and any other viewers. The tool explicitly saves private local JPEG still images (not video) and restores the original resolution and Q:

```bash
cd ~/fastcam/FastCam
export FASTCAM_TOKEN="$(cat "$HOME/.config/fastcam/control-token")"
python3 tools/quality_samples.py 192.168.4.85 --resolution 4 --qualities 10 25 30 35 --captures 2
```

Inspect images at native resolution; compare visible edges, faces, text and fine foliage. No sample quality claim is made before hardware inspection. The benchmark accepts temporary adaptive settings and restores them even if a case fails. Examples after installing and confirming the new firmware:

```bash
python3 tools/quality_matrix.py 192.168.4.85 --preset stability --label V082115-PRIO0-Q25 --seconds 60 --captures 1 --adaptive-priority 0 --adaptive-max-quality 25 --stop-on-low-heap
python3 tools/quality_matrix.py 192.168.4.85 --preset stability --label V082115-PRIO50-Q25 --seconds 60 --captures 1 --adaptive-priority 50 --adaptive-max-quality 25 --stop-on-low-heap
python3 tools/quality_matrix.py 192.168.4.85 --preset stability --label V082115-PRIO100-Q25 --seconds 60 --captures 1 --adaptive-priority 100 --adaptive-max-quality 25 --stop-on-low-heap
```

Only after visual checks test higher maximum Q using `--adaptive-max-quality 30` or `35`. Use repeated matched tests to assess decoded FPS, actual Q, payload Mbps, JPEG integrity, memory and temperature. Compare the existing 18 dBm profile; no radio change is introduced here.

## Deployment and recovery

Build using `./tools/deploy.sh 192.168.4.85 --version 0.8.21.15` and verify real video in the 180-second trial before manually confirming the exact ELF hash. Default priority is 50, max Q is inherited from the SDK's previous maximum (normally 25). For fixed Q select priority 0. To restore the legacy UXGA-only controller, `python3 tools/apply_profile.py net-adaptive-legacy` then rebuild/deploy; `net-adaptive-bandwidth` restores the new policy. Both are build-time profiles; USB flashing is not required on an existing OTA layout. Previously confirmed v0.8.21.14 artifact remains an alternative for recovery.
