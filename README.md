# FastCam v0.8.9 — native MJPEG

Original AI-Thinker ESP32-CAM / OV2640. Hardware JPEG, single active HTTP MJPEG stream, no RTSP or H.264 encoder, no Nimbus gateway. All settings and video run on the ESP32.

- Video: http://CAMERA_IP:81/stream (VLC, browser, HA MJPEG IP Camera, FFmpeg)
- Settings: http://CAMERA_IP/ (no automatic preview)
- API: GET /api/settings; POST /api/settings with text key=value lines and X-FastCam-Token header. Validated atomic batch, persisted only when changed; reconnect video to apply. POST reset=1 restores build defaults. GET/POST /api/led, GET /metrics, authenticated idle /api/snapshot and /api/benchmark.
- mDNS: fastcam-MAC.local, _fastcam._tcp port 80. Optional discovery integration under custom_components/fastcam. Manual HA video setup uses built-in MJPEG IP Camera; YAML package for REST controls under homeassistant/. No MQTT broker or separate server required.
- Video and control have separate HTTP server tasks; the MJPEG path sends complete sensor JPEG frames without RTP fragmentation or full-payload JPEG scanning/copying. A second video client cannot stream simultaneously. LAN-only HTTP; video/status are unauthenticated, control writes and diagnostics require a nonempty token. Use a strong token, trusted network, no Internet exposure.
- Settings persist in NVS; changing saved settings closes the video connection after the current frame. A reconnect uses new settings. If camera init fails, restore defaults via web/API; no automatic persistent rollback. Do not erase NVS for normal updates.
- 20 MHz XCLK, stock DVP, 40 MHz flash/PSRAM and stock DMA remain reference. 24 MHz is optional experimental (scope validation and sustained testing outstanding). All other failed clock and DMA experiments remain out of the default path. No automatic quality changes. Color/gain/white balance adjustments are provided for investigation, not a verified fix for the green cast.

## Upgrade from configured v0.6.x

    git pull origin main
    python tools/packed_dma.py --undo
    python tools/apply_profile.py mjpeg net-stable
    idf.py reconfigure
    idf.py build && idf.py -p /dev/ttyUSB0 -b 115200 flash monitor

The undo command is only necessary if the local driver was modified. Keep the known-good sdkconfig backup private; preserve Wi-Fi credentials and control token. 240 MHz CPU profile requires a rated compatible chip. Use menuconfig to set a strong control token. First build only; change resolution, quality, FPS and sensor clock via web UI thereafter. Fresh build: idf.py -D SDKCONFIG_DEFAULTS='sdkconfig.defaults;profiles/mjpeg.defaults;profiles/net-stable.defaults' set-target esp32.

## Home Assistant / Frigate

See [HA setup](homeassistant/README.md). Video uses native HTTP MJPEG, not a second stream. Frigate can ingest with HTTP MJPEG input preset; recording compatibility may require encoding on the Frigate host. FastCam does not do that encoding, and no Nimbus gateway is needed. When Frigate owns video, HA controls still work; HA direct live view requires releasing the single active stream first.

## Performance

Run python3 tools/record_benchmark.py CAMERA_IP MJPEG-01 and open http://CAMERA_IP:81/stream in VLC. Compare 20 MHz UXGA with UXGA-01 RTSP baseline; test experimental 24 MHz separately. Confirm decoded video, no reboots, control latency during streaming, settings persistence and 10+ minute stability before selecting a profile. See [historical benchmark ledger](docs/PERFORMANCE.md). Prior RTSP firmware remains in Git history at v0.6.1.

## Network optimisation (v0.8.0)
See [network experiment instructions](docs/NETWORK.md). No runtime benchmark overhead: the authenticated synthetic endpoint is on port 81, uses a single reusable 16 KiB buffer, sends 16 MiB per request (30-second soft deadline plus socket timeout), and requires video stopped. /api/network on port 80 reports configured TCP/Wi-Fi parameters and current DMA memory, not actual negotiated PHY bitrate. net-max is an aggressive candidate, not the stable default. Runtime NVS camera settings survive firmware flashes.

Network benchmark v0.8.1: cleanly terminate deadline-limited responses; host recorder distinguishes complete/deadline/interrupted results. Interrupted rates are not valid benchmark results.

## Preferred network profile (v0.8.2)
Use `python tools/apply_profile.py mjpeg net-stable` for provisional NET-32. The historical mjpeg profile remains a reference. Append `net-direct` to test close-delimited multipart HTTP with the same stream URL and JPEG payload. Revert by applying `mjpeg net-stable`. Synthetic benchmark remains chunked. /api/network now includes dynamic TX buffer count, BSSID, association bandwidth inferred from secondary channel, selected MJPEG transport and internal heap minimum. Direct mode and long-term stability require hardware verification.

## Optional internal RAM staging (v0.8.3)
Apply `mjpeg net-stable net-direct net-stage4` for a 4 KiB staging experiment; replace `net-stage4` with `net-stage8` for 8 KiB. Each stream allocates a single internal buffer after camera init, copies one segment at a time, and releases it on exit or when sampled free internal heap falls below 48 KiB. Allocation requires 48 KiB plus the buffer and a sufficiently large contiguous block. Fallback to direct PSRAM occurs between frames and lasts until reconnect. This is a guard, not a guaranteed heap floor. No NVS changes. `/api/network` reports configured/active staging bytes, completed staged frames and fallback counters. The idle network benchmark is unchanged. Roll back to `mjpeg net-stable net-direct` (no staging). Hardware benefit unverified.

## CIF/QVGA capture exploration (v0.8.4)
Two new resolution values, 5 = CIF 400x296 and 6 = QVGA 320x240, select the existing esp32-camera 2.1.3 CIF readout path. Existing IDs 0–4 and NVS blob layout are unchanged. FPS cap accepts 1–60; defaults and current pacing implementation are unchanged. Higher cap does not change sensor timing. Web and optional HA controls expose the new values; upgrade firmware before selecting new options in HA. Sensor 60 FPS is a specified CIF mode limit, not a measured FastCam result. See [sensor research and benchmark plan](docs/SENSOR-MODES.md). No driver register writes, clock changes or network profile changes were added. Use existing `mjpeg net-stable net-direct` profile. Restore resolution0–4 and fps<=30 before downgrading to old firmware to preserve saved settings.

## JPEG quality exploration (v0.8.5)
The authenticated settings API, web UI and HA controls accept JPEG quality 0–63. Q0–9 are experimental; Q0 is not lossless. Default Q16, NVS layout, resolution IDs, sensor timing, JPEG buffer allocation and network settings are unchanged. Driver auto JPEG capacity is width × height / 5 bytes per buffer; high-detail scenes at low Q can overflow. Test Q10,8,6,4,2,0 in descending order using fixed scene/light, capture-only and decoded streaming measurements. If capture fails, frame corruption occurs or the stream stalls, restore Q10 via the control endpoint before retrying. Keep Frigate stopped when using a separate FFmpeg consumer. Restore Q10–40 before firmware downgrade. Upgrade camera firmware before using the new HA range. No hardware performance improvement is claimed until tested.

## Experimental larger JPEG buffers (v0.8.6)
Confirmed XGA Q2 repeated FB-OVF at stock 157286 bytes, then startup timeout. The opt-in `tools/jpeg_buffer.py` applies a reversible, exact upstream blob-verified patch to esp32-camera v2.1.3 `cam_hal.c` after reconfigure. It changes only the auto JPEG receive/frame capacity from pixels/5 to pixels*3/10 (150%); no fixed custom size or driver timing change. Use `python tools/jpeg_buffer.py` after `idf.py reconfigure`, then `idf.py build`, `python tools/jpeg_buffer.py --check`, and flash. Ensure automatic JPEG sizing is enabled (`CONFIG_CAMERA_JPEG_MODE_FRAME_SIZE_AUTO=y`). Recheck serial allocation sizes after flash (UXGA576000, XGA235929, SVGA144000, VGA92160 bytes). Stock remains default unless the patch is applied; firmware version alone does not identify buffer sizing. Undo with `python tools/jpeg_buffer.py --undo`, rebuild and flash. A component refresh may restore stock source; check patch and serial allocation. This experiment consumes more PSRAM, and larger receive capacity changes derived DMA copy counts. Compare capture failures, decoded JPEGs, PSRAM heap and throughput. No claim of Q2/Q0 success until hardware results. CI builds the patched variant. Do not use alongside experimental packed DMA changes during the comparison.

## Selectable JPEG capacity (v0.8.7)
The 150% experiment still produced XGA Q2 FB-OVF, EV-EOF-OVF and incomplete JPEG markers. `python tools/jpeg_buffer.py --percent 200` selects pixels*2/5; `--percent 250` selects pixels/2. With no argument the previous 150% profile is retained. Switching from any supported variant or undoing is hash-checked against exact stock driver. Use the same percentage with `--check` after building. Start with XGA Q2 at 200% (314572 bytes per buffer), only try 250% (393216) if necessary. Three UXGA buffers at 250% consume 2.88MB nominal PSRAM; avoid UXGA at that setting until memory headroom is validated. Larger buffers cannot correct event queue overflow, missing markers or bandwidth saturation; check serial logs and decoded output. No automatic application of patch by version number. CI builds 200% configuration.

## Capture affinity experiment (v0.8.8)
Pinned esp32-camera 2.1.3 defaults to camera task core0; ESP-IDF 5.4.2 defaults Wi-Fi to core0. The opt-in `cam-core1` overlay moves only the camera task to core1, using the existing driver Kconfig choice. Camera task priority stays configMAX_PRIORITIES-2; DMA and interrupt allocation unchanged. Base `mjpeg` restores core0. Check prior sdkconfig for camera and Wi-Fi affinity before applying, and verify `/api/network` fields `camera_task_core_config` and `wifi_task_core_config` (configured affinity, -1 unknown/no affinity). Do not claim actual interrupt or HTTP task affinity from these fields. Keep 200% JPEG patch applied and verify after build, direct NET-32 no staging. Test full XGA Q2 capture at24MHz against 12.641 FPS previous sample, inspect event/marker/FB errors; compare controlled repeated runs and full JSON. Then decoded streaming at Q10/8/6 in UXGA/XGA/SVGA. Camera task moving cores may change PSRAM contention; no guaranteed gain. CI builds core1 + 200% without staging. Reapply base without cam-core1 to roll back. LwIP IRAM stays separate until capture tested. No default quality or clock changes.

## Basic lwIP IRAM experiment (v0.8.9)
Optional `net-iram` overlay enables `CONFIG_LWIP_IRAM_OPTIMIZATION` only, as documented in ESP-IDF 5.4.2 components/lwip/Kconfig (~10KB IRAM, less benefit expected on dual-core). Extra TCP IRAM (~17KB) remains disabled. Use `mjpeg net-stable net-direct cam-core1 net-iram` and retain the 200% JPEG driver patch. Compare `/api/network` (lwip flags, heap and affinity), `idf.py size`, idle synthetic TCP from PSRAM/internal memory and matched streaming tests against the previous build. Do not infer a fix for send error11: inspect receiver log and compare raw HTTP download before attributing failure to firmware. Keep the 3s send timeout unchanged; no DMA changes. Reapplying base without net-iram disables it. CI builds this combination. Monitor internal heap and reject if stability/headroom worsens.
