# FastCam v0.9.1 development — native MJPEG

## Shared camera engine

This is still the standalone ESP-IDF firmware. Version 0.9.1 moves the OV2640 session lifecycle into [engine/](engine/README.md). Standalone retains its settings keys, HTTP routes, single MJPEG stream, Wi-Fi management and OTA protocol. ESPHome support will follow separately. Use the same DVP14 OTA settings and the same room lighting when comparing with 0.9.0.

## Standalone Wi-Fi recovery

The planned 0.8.22 work is part of 0.9. Standalone FastCam owns its ESP-IDF station. The future ESPHome adapter will use ESPHome's native Wi-Fi component. Keep AP selection, scans, credentials and reconnect handling outside the shared camera engine.

The standalone-recovery profile enables automatic checks. Existing builds keep their configured choice (off by default). To try it from this revision on Nimbus with your existing private DVP14 sdkconfig, run the following build-only command.

```bash
cd ~/fastcam/FastCam
(
  set -eu
  config=$(mktemp)
  trap 'rm -f "$config"' EXIT
  cp sdkconfig "$config"
  python3 tools/apply_profile.py standalone-recovery --config "$config"
  python3 tools/deploy.py 192.168.4.85 --version 0.9.1 --ref "$(git rev-parse HEAD)" --config "$config" --build-only
)
```

After the normal OTA trial and explicit confirmation, run `python3 tools/wifi_mesh.py 192.168.4.85 status` with FASTCAM_TOKEN set. Verify `auto_roam_enabled`. The status request does not scan.

- After 60 seconds on one association, six consecutive readings at or below −70 dBm qualify it for a check. The ten-second telemetry tick can read RSSI during streaming. If Frigate holds the camera continuously, recovery waits until an idle tick. Pause the upstream client for a check if necessary.
- Check that `weak_samples` reaches `required_samples` while streaming without an increase in `auto_checks` or `scans`. A better signal, different association, lost IP, non-stream camera operation or OTA trial resets the run when observed.
- Once idle, expect one check subject to the 300-second automatic cooldown and 10-second scan cooldown. A new stream can be busy while the check owns the camera. With only one weak AP, expect `no_better_ap` and no deliberate disconnect.
- With a matching SSID and authentication mode at least 10 dB stronger and at least −75 dBm, check `last_result` and `/api/network` after reconnect. The driver can choose the same AP. Success requires a new association and IP. Check Frigate resumes and repeat with a pending OTA trial to verify suppression. No BSSID is pinned or saved.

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

The current firmware is the standalone ESP-IDF target. Native ESPHome support (external component, YAML, native API/entities and OTA) is tracked separately in [dual-target Epic #30](https://github.com/sultanhq/FastCam/issues/30); it is not yet a buildable firmware target. The existing HACS integration and HA YAML controls below are not an ESPHome port. See [v23 boundary experiment](docs/CAMERA_BOUNDARY.md) for the ongoing standalone hardware qualification work.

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

## v0.8.10 automated quality matrix and DMA ring
Run `FASTCAM_TOKEN=... python3 tools/quality_matrix.py CAMERA_IP --label baseline --preset quick` on the host with all other video clients stopped (or omit env var to prompt once). Quick tests UXGA Q10/Q8/Q6 at20MHz cap12, plus Q10 at24MHz cap15. Full adds XGA24MHz cap15 and SVGA24MHz cap30 at Q10/Q8/Q6. Three capture-only runs, bounded60s FFmpeg decode and before/after metrics, 10s settling, per-case JSON/logs and summary.txt. Retries capture once; failed cases recorded; original four settings restored on exit if camera reachable/idle. Decoder warnings counted as lines (not bad-frame counts); output FPS includes startup/termination, counter deltas cover whole session including teardown. No video or credentials saved. Run same preset/scene on baseline and experimental firmware. `python tools/dma_ring.py` after reconfigure applies exact v2.1.3 stock source verified opt-in JPEG ring increase from8 to10 4KiB blocks; queue derives from count (7 to9). No change to block/descriptor size, IRQ frequency, or JPEG filter. ~8KiB extra internal DMA plus descriptors/queue; serial should show buffer_size40960/half4096/node2048/node_cnt20. Keep JPEG200%, core1, IRAM, direct NET32. `--check` verifies applied, `--undo` restores stock. Do not combine with packed DMA patch. CI builds experimental variant. Camera claims now distinguish busy409 vs startup503 with ESP error name. Exact driver overflow counters not implemented yet; inspect serial. No claim of improved FPS until matched hardware tests.

## v0.8.11 diagnostics and DMA block experiment
Apply JPEG200%, `python tools/camera_diagnostics.py`, and `python tools/dma_ring.py --block-kib 8` after reconfigure; build and check all three patches. Diagnostics report boot-lifetime driver EOF/VSYNC queue overflow, FB overflow, rejected SOI, missing EOI, get-frame timeout counters and last configured ring/block/JPEG bytes via /metrics. Counter increments occur before log throttling; counts are events, not unique dropped frames. Stream capture and write failures separate, legacy aggregate preserved. A single write failure at completed-window termination remains ambiguous, labelled final-write?. Diagnostic patch can be removed with --undo; stock builds report diagnostics unavailable. Experimental DMA40 8KiB blocks means 5 blocks/4 queue slots vs 10/9 at4KiB, same40KiB ring/2KiB descriptors; expected lower EOF interrupt frequency, less queue slots, not guaranteed faster. Use `python tools/dma_ring.py --block-kib 4` for same-firmware control. `quality_matrix.py --preset fine` adds Q9/Q7 UXGA20/XGA24, Q9/Q8 UXGA24 and SVGA Q4/Q2 to full; `--baseline PATH` appends matched decode FPS/warning comparisons. Capture and streaming counter deltas saved separately; metrics include intentional shutdown. Keep scene fixed. CI builds block8; verify hardware and heap before adopting. No exact lost-frame or clean-decode count claimed.

## v0.8.12 stall diagnostics and repeatability
Retain DMA40 block4 and block8 as separate profiles. Apply the same JPEG200%, diagnostics and DMA ring commands as v0.8.11; the diagnostics patch upgrades the previous exact patch. Driver metrics sample one in 32 dequeued camera events in task context: queue capacity, peak sampled pending events **after dequeue** (not true high-water), peak sampled processing elapsed time (includes preemption, excludes waiting for the next event), and completed samples. Reset per camera task session. No ISR sampling or queue capacity/priority change. Stream metrics expose session peak capture wait, peak frame write duration including failed attempts and count of frame writes exceeding 100ms; reset on successful claim. Frame write duration includes staging and HTTP framing, not just network time. Existing EWMA retained. Run repeated fixed-scene tests with other viewers stopped:

```sh
FASTCAM_TOKEN=... python3 tools/quality_matrix.py CAMERA_IP --label DMA40-BLOCK8-STABILITY --preset stability --repeat 3 --seconds 120 --captures 1
```

Repeat folders preserve raw per-case data; aggregate reports min/median/max completed-window FPS and completion counts for attempted windows. A completed window is not a quality pass. Compare matched block4 and block8 using the same scene and settings; no automatic performance claim. Hardware testing required.

## v0.8.13 strongest-AP selection and Wi-Fi diagnostics
The v0.8.12 BLOCK8 runs completed 0/12 windows on an AP at -76 to -79 dBm and 12/12 after reboot on a different AP at -49 to -52 dBm. Prefer the strongest compatible AP at startup and on disconnect using ESP-IDF all-channel scan and signal ordering (CONFIG_FC_WIFI_STRONGEST_AP=y, default). Keep existing WPA2 minimum, no BSSID pin or new RSSI cutoff; weaker matching APs remain fallback candidates. Disable the option in menuconfig to restore fast scan. No periodic scans, intentional disconnections, active roaming or automatic reboot in this iteration. No DMA, TCP or camera scheduling changes. Association may take longer. Association is not proof of IP connectivity or sustained throughput.

/metrics and /api/network report boot-lifetime associations, reconnections (associations after first), disconnect events (including connection failures), AP changes between successful associations, immediate connect API errors, last disconnect reason (0 before any), and association age (0 disconnected). /api/network also reports scan policy. Benchmark deltas include new counters when present; summary flags weak-wifi (connected RSSI <= -70 at either endpoint), ap-changed and wifi-disconnect. These flags indicate potential confounding, not causation. Compare repeated cold boots with the same scene and two APs in range, then the v0.8.12 stability preset without moving the camera. Verify no connection failures on a single weak AP, and verify reconnect after AP loss. Hardware verification outstanding. Do not use automatic roaming until the connection policy has been tested.

## v0.8.14 opt-in DMA64-BLOCK8
Five v0.8.13 serial resets selected the stronger AP (-49 to -51 dBm, zero disconnect/connect errors at each observation). Actual AP loss/recovery remains untested. The v0.8.12 DMA40-BLOCK8 reference completed 12/12 windows; UXGA Q10 at 24 MHz median 13.232 FPS with 317 EOF overflows over three 120s windows. Sampled pending peak 3 after dequeue, queue capacity 4. The larger ring is an isolated experiment: 8 x 8192 byte blocks, 32 x 2048 byte descriptors, 7 event slots instead of 4. Exact upstream v2.1.3 blob verification retained. No changes to Wi-Fi, camera scheduling or TCP. Default patch remains DMA40; unpatched builds remain stock. CI builds both experimental geometries.

After reconfigure and applying JPEG200% and camera diagnostics:

```sh
python tools/dma_ring.py --ring-kib 64 --block-kib 8
idf.py build
python tools/dma_ring.py --ring-kib 64 --block-kib 8 --check
```

Requires another 24 KiB of contiguous DMA buffer allocation plus descriptors and queue overhead. The driver reports allocation failure; this experiment does not automatically fall back at runtime. Before testing, stop other video clients; confirm the same strong AP and inspect /api/network for DMA free/largest blocks and internal minimum. Start a short test, then verify /metrics reports ring 65536, block 8192, event capacity 7 during or immediately after capture and no camera startup errors. Check the internal heap low-water mark, resets and serial allocation errors. Stop and roll back if init fails, heap becomes critically low or instability appears. A pre-stream largest block alone does not guarantee successful allocation; do not treat a successful compile as a memory safety proof.

Run a same-scene DMA40-BLOCK8 control on v0.8.14 before or after DMA64, using identical settings, AP and stability preset with repeat 3, seconds 120, captures 1. Compare completion, decoded FPS, driver overflow counters per window, JPEG warnings, send latency and internal memory. Keep all raw results. Do not claim improvements until compared. Roll back by applying `python tools/dma_ring.py --block-kib 8`, rebuilding and reflashing (preserve NVS). `--undo` restores stock, not DMA40. No automatic runtime fallback or changes to the default profile.

## v0.8.15 opt-in video task affinity
DMA64-BLOCK8 completed all 12 windows; UXGA Q10 24MHz median 14.296 FPS (best 14.687), 22 EOF overflow events and zero decoder warning lines, versus DMA40 median 13.232 FPS and 317 EOF events. JPEG payload sizes differed; this is not an isolated causal comparison. The DMA64 diagnostics report queue capacity 7, sampled pending peak up to 6 after dequeue, stable strong AP and boot-lifetime internal heap low-water 10531 bytes. Post-teardown free memory is not active-stream headroom. Retain DMA64 for the scheduling experiment but do not increase its allocation; do not add staging or increase TCP buffers. If the experiment produces allocation errors, resets, or a lower memory low-water mark, stop and restore the unpinned control; if DMA64 itself lacks headroom, use DMA40. The port 81 HTTP server previously used ESP-IDF HTTPD_DEFAULT_CONFIG() with tskNO_AFFINITY. Optional `net-video-core0` and `net-video-core1` overlays set only its configured core; control server unchanged. /api/network reports video_task_core_config (-1 unpinned, 0 or 1 configured). This is not a measured execution-core field. Camera initialisation runs in the HTTP request task for streaming, so pinning may also change the context of camera/DMA interrupt allocation; the camera processing task remains configured core1. This is a combined stream/init affinity experiment, not proof of PSRAM contention or a change to the camera task itself. No new frame buffers, no TCP changes, no priority changes. Core0 may contend with Wi-Fi; core1 may contend with camera processing. Neither is guaranteed faster. The idle synthetic network benchmark also runs on port 81 and follows the same affinity.

For a controlled A/B/C, apply `mjpeg net-stable net-direct cam-core1 net-iram` (unpinned control), then append `net-video-core0` or `net-video-core1` for each experimental build. Reconfigure, apply JPEG200%, camera diagnostics and DMA64-BLOCK8, verify patches, build and flash each time. Reapplying the base sequence restores -1. Preserve NVS, fixed scene, same BSSID, same camera settings, and no competing viewers. Verify /api/network configuration, ring 65536/block 8192/capacity 7 during or after a capture, compare three 120s stability rounds and inspect heap low-water, EOF/VSYNC/SOI counts, sampled queue occupancy, capture and send timings, warnings and bitrate. Start with core0 versus unpinned; test core1 if needed. Stop on startup allocation failure, resets or stream instability. No runtime memory fallback. CI compiles both pinned variants and checks rollback configuration; physical performance unknown.

## v0.8.16 precise pacing and transmission phase timing
The unpinned DMA64 baseline remains the preferred control (UXGA Q10 median 14.296 FPS, zero decoder warning lines; core0 14.148, core1 14.158 and three warnings each). Boot-lifetime heap low-water was 10531 bytes; do not expand DMA ring, TCP buffers or staging. Default pacing and frame return ordering are retained. Apply `mjpeg net-stable net-direct cam-core1 net-iram net-precise-pace` to opt into a one-shot ESP timer with a boot-lifetime semaphore. The existing video task blocks for the remaining frame-start period, rounded up to microseconds; no spin or catch-up bursts. Late frames skip pacing. Timer callback runs in existing esp_timer task; timer/semaphore are small boot allocations, not a new stack, and allocation/start/timeout failure falls back to tick pacing. This is a frame-start cap, not an exact receiver-side FPS guarantee. Scheduler latency still applies. `/api/network` reports precise_pacing_config and precise_pacing_available. The legacy tick path remains the control; reapply base without overlay to roll back.

Optional independent `net-early-fb` returns the framebuffer after the synchronous JPEG payload write (or failed header/payload), before the multipart trailer. There is no JPEG modification or extra copying. The buffer is returned exactly once even on failure; no replay. This can reduce framebuffer hold time but cannot remove network backpressure. Test pacing alone first, then the early-return overlay. Both options disabled by the base profile. `/api/network` reports early_fb_return. DMA algorithm and ring geometry remain unchanged. The diagnostic patch now records sampled queue backlog locally and publishes pending and processing duration under a single critical section per completed sample (previously two); this reduces instrumentation lock overhead, not DMA copy cost. The sampled pending peak now includes completed samples only, so an unfinished final sample may be omitted. Sampling rate and error counters are unchanged. Re-running camera_diagnostics.py migrates the exact old sampled patch; check/undo and upstream blob validation remain supported.

New metrics: header_write, payload_write, trailer_write, fb_return, pace_wait, pace_overshoot EWMAs in microseconds; pace_samples, pace_overruns (no remaining budget on entry), pace_fallbacks (timer unavailable/start failure/timeout), video_stack_sampled and video_stack_high_water (native FreeRTOS watermark, sampled after stream teardown, task lifetime). Phase EWMAs describe completed frames only, reset on camera claim. Pacing wait includes bookkeeping, overshoot includes frames already late; neither is pure scheduler latency. Payload time includes staging when configured and socket backpressure, not a measurement of Wi-Fi airtime. Existing send EWMA includes post-capture framing overhead and combined writes, excluding framebuffer return; frame-write peak and >100ms counts include failed attempts and exclude return. Exact microsecond timing adds a few timestamp reads per frame. No stack reduction yet; measure watermark under real workloads before reducing stack allocation. Do not infer heap headroom from post-teardown free memory.

Keep JPEG200%, DMA64-BLOCK8, strongest AP, unpinned video, camera core1, NET32 and IRAM unchanged. Build and flash the v0.8.16 base first for matched control, then enable precise pacing, then optionally early return. Run the same stability preset three 120s rounds with fixed scene and no other viewers. Verify firmware/config in /api/settings and /api/network, compare phase metrics, EOF/VSYNC/SOI, decoded FPS, warnings and boot-lifetime internal heap minimum. Stop on allocation failures, new resets or degraded headroom; roll back overlay or DMA40 if necessary. No verified performance improvement or recovered memory yet. CI compiles the control and both experimental options; hardware verification required.

## v0.8.17 internal memory recovery
v0.8.16 precise pacing completed 12/12 windows, UXGA Q10 median 14.481 FPS and zero decoder warnings, but Q8 fell to 11.732 FPS. The boot-lifetime internal heap low-water was 907 bytes (versus 10531 previously). ESP-IDF tracks minima per heap region and sums them, so this is a conservative floor, not necessarily simultaneous free memory. JPEG sizes and firmware diagnostics also changed; do not attribute the floor to pacing alone. The video HTTP task watermark was 5272 bytes free on its 8192-byte stack during the tested workload. Do not adopt a smaller stack without testing all routes/error paths.

Independent, reversible options: `net-video-stack6` sets CONFIG_FC_VIDEO_STACK_BYTES=6144 (nominal 2048-byte saving). The default remains 8192. Other task stacks are unchanged. `python tools/dma_ring.py --ring-kib 56 --block-kib 8` selects 7 x 8192-byte blocks, 28 descriptors and 6 event queue slots (8192-byte ring saving versus 64; descriptors/queue also smaller). Default patch remains DMA40; --undo restores stock. Existing exact upstream guards and migration work with all geometries. Together these reduce configured allocation sizes by 10240 bytes before overhead, not a guaranteed heap-floor improvement. Smaller DMA ring may increase drops. No JPEG quality, sensor, TCP or PSRAM buffer changes. Precise pacing and early return remain independent opt-in overlays.

New metrics: fastcam_video_stack_config_bytes, fastcam_control_stack_high_water, fastcam_telemetry_stack_high_water, fastcam_led_stack_high_water; native ESP-IDF task-lifetime byte watermarks, zero initially for the additional tasks until sampled (zero may also indicate exhaustion). Video watermark also sampled after synthetic network benchmark, camera claim failures and normal stream termination. Control watermark sampled after /metrics response and reported on next request. Other task watermarks sampled approximately every 10 seconds. /api/network reports video_stack_config_bytes. Active stream samples are reset on successful video camera claim, first sample after response setup, approximately once per second at the frame loop boundary, and again before camera teardown. Report fastcam_stream_heap_samples, fastcam_stream_heap_start_bytes (before camera init), fastcam_stream_heap_after_init_bytes (after camera init), fastcam_stream_heap_min_bytes (minimum sampled total free internal 8-bit heap) and fastcam_stream_dma_largest_min_bytes (minimum sampled largest contiguous internal DMA block). Samples are not simultaneous with each other or a guarantee against transient troughs; gaps during blocked writes may exceed one second. No new task or heap buffer allocated for sampling. Sample count zero means no sample; failed claims preserve last successful session samples. Boot low-water remains separate.

Benchmark summary now flags low-boot-heap or low-stream-heap below 8192 bytes and low-video-stack below 1536 bytes. These conservative thresholds are test criteria, not proven safe minimums. Optional --stop-on-low-heap stops after saving the affected case, preserving summary and attempting settings restoration; it does not abort the ongoing device stream immediately or guarantee memory safety.

Recommended first hardware test: reflash fresh boot with `mjpeg net-stable net-direct cam-core1 net-iram net-video-stack6` and JPEG200%, driver diagnostics, DMA56-BLOCK8, precise pacing disabled, early return disabled. Stop competing clients; verify settings/network and ring geometry 57344/8192/6, then use stability preset with --repeat 3 --seconds 120 --captures 1 --stop-on-low-heap. Compare live sampled heap, boot floor, stack margins, FPS and warnings. Stop on allocation failures, resets or low memory; lower to DMA40 or restore 8192 stack as appropriate. Exercise both idle network benchmark memory modes, malformed/auth failure paths, snapshot, settings and normal/reconnect/disconnect streaming; recheck stack watermark. If memory margin is good, test same firmware DMA56 with precise pacing, then compare DMA64 with 6KiB stack only if headroom supports it. Reapply base without net-video-stack6 to restore 8192; use --ring-kib 64 --block-kib 8 to restore DMA64. Fresh boot per comparison, identical scene, BSSID and clients. Further stack cuts, HTTP framing changes and DMA copy algorithm experiments deferred until memory and performance are measured. Hardware savings unverified.


## v0.8.18 — transmission latency experiments

The December DMA64 run completed 12/12 windows with no decoder warnings, but UXGA Q10 median fell to 13.526 FPS; 59 frame writes exceeded 100 ms in round 3. Boot heap low-water was 8671 bytes vs 30451 for DMA56 precise (different scenes). Idle synthetic median was 20.172 Mbps internal and 17.075 Mbps PSRAM, not concurrent-camera throughput. Use DMA56-BLOCK8 + 6 KiB video stack + precise pacing as the provisional experimental control. Keep defaults unchanged; each experimental overlay is reversible. No measured FPS improvement is claimed.

- `net-tx-diag`: fixed-size atomic exclusive histograms for frame write attempts, attempted JPEG payload writes, direct HTTP send callback calls (including headers and close), and synthetic benchmark block attempts. Samples include failures, so the last disconnect can influence peak. Histogram samples/bins are session-local and may be inconsistent during concurrent reads; read after stream ends. Raw partial/failed calls are HTTPD callback results, not TCP retransmission counts or physical packet timings. Chunked stream does not expose raw callback counts. The extra metrics response is chunked, reusing the existing buffer. No extra task or per-frame allocation. Diagnostics add small CPU and static RAM overhead; keep enabled for both sides of an A/B comparison.
- `net-fold-trailer`: for direct MJPEG only, combine previous CRLF with next part header, or closing boundary on clean exit. First header has no prefix. Wire bytes are unchanged on graceful completion, but delimiter delivery is deferred; a disconnected client may not receive the final separator. Payload completion is counted before the deferred separator, and per-frame latency shifts its cost to the next header. Validate ffmpeg, VLC and Frigate before adopting.
- `net-nodelay` and `net-early-fb`: reuse existing independent experiments. NODELAY is configured per socket; failure is logged. Early return happens only after synchronous JPEG writes complete or fail.
- `net-segment8`: cap direct payload write requests at 8192 bytes without allocating or copying; partial sends advance only accepted bytes, no retry of a whole JPEG. Staging takes precedence while allocated. This does not directly set TCP packet size.
- `net-telemetry-stack2` and `net-led-stack1536`: independent optional 1024 and 512 byte nominal stack savings; do not combine before hardware validation. Exercise LED PWM, timeout, telemetry and reconnect/error paths. Control/video stacks unchanged. Benchmark flags experimental task watermark <768 bytes (or missing) and diagnostic control watermark <768 bytes; --stop-on-low-heap stops after the case, not instantaneously. These thresholds are not safety guarantees.

First flash diagnostic-only control (inside the IDF container, with existing configured credentials):

```sh
python3 tools/apply_profile.py mjpeg net-stable net-direct cam-core1 net-iram net-video-stack6 net-precise-pace net-tx-diag
idf.py reconfigure
python3 tools/jpeg_buffer.py --percent 200
python3 tools/camera_diagnostics.py
python3 tools/dma_ring.py --ring-kib 56 --block-kib 8
python3 tools/dma_ring.py --ring-kib 56 --block-kib 8 --check
idf.py build
idf.py -p /dev/ttyUSB0 -b 115200 flash
```

On host, stop all viewers and keep scene, lighting and BSSID fixed:

```sh
FASTCAM_TOKEN=1 python3 tools/quality_matrix.py 192.168.4.85 --label V0818-DMA56-TXDIAG --preset stability --repeat 3 --seconds 120 --captures 1 --stop-on-low-heap
python3 tools/latency_report.py benchmark-results/<saved-matrix-directory>
python3 tools/network_benchmark.py 192.168.4.85 network --runs 3 --transport both --label V0818-NETWORK --output benchmark-results/V0818-NETWORK.json
python3 tools/latency_report.py benchmark-results/V0818-NETWORK.json
```

The new direct synthetic transport uses a fixed 16 MiB Content-Length response and the same raw HTTP write helper as MJPEG, but 16 KiB repeated blocks without camera capture. The existing chunked mode is default; a prematurely closed direct transfer is invalid. Client rejects old firmware silently returning chunked. When diagnostics enabled, valid network runs save separate post-transfer metrics snapshots. Benchmark deadline is checked between blocks; socket timeouts still apply. The percentile tool reports bounded intervals from exclusive bins (not exact percentiles), exact recorded peaks and partial/failed calls, rejecting inconsistent snapshots. Raw metrics are retained in existing quality matrix JSON.

Next test one overlay at a time by repeating the full base profile command with exactly one additional overlay: net-early-fb, net-nodelay, net-fold-trailer, net-segment8, then reduced stacks separately. Reflash/reboot between tests. Compare median/minimum FPS, latency tails, driver counters, decoder warnings, stack watermarks and boot/live heap. Reapply base plus diagnostic-only overlays to roll back each experiment. Compare diagnostics off vs on before final production selection. Hardware validation and low-light sensor/DMA copy algorithm changes remain outstanding.

### v0.8.19: memory safety and TCP experiments

Default TCP timer remains 250 ms. Use `net-timer100` or `net-timer50` independently; `net-timer250` restores the reference. Initial RTO remains 1500 ms. `net-ba6` / `net-ba12`, `net-snd23` / `net-snd32`, and `net-nodelay` / `net-nodelay-off` are independent overlays. Apply after base profiles, reconfigure, verify sdkconfig, rebuild and flash. No change to camera settings or DMA geometry.

`/api/network` reports configured TCP timer, initial RTO and actual Wi-Fi power-save mode (unknown if the driver query fails). The metrics handler emits bounded chunks instead of keeping 3 KiB on the control stack. Allocation-failure count, maximum requested bytes and OR of requested capability masks are boot-lifetime aggregates, not a coherent last-failure record. Heap readings at init, pre-release and post-release are samples; the ESP-IDF lifetime minimum aggregates region low-water marks and is not a simultaneous minimum. The matrix stops on new allocation failures with the existing safety option. Actual TCP retransmission counts are not inferred from write latencies; use receiver-side packet capture until a safe sender-side counter is available.

Network benchmark supports 1–20 rounds; with --output it prints a compact summary and saves full JSON, with --verbose-json also printing full JSON. Compare matched lighting, AP, and settings; the 100 ms timer is promising but not yet streaming validated, and 50 ms is unvalidated. Do not lower memory safeguards.

### v0.8.20: experimental adaptive UXGA JPEG compression

The opt-in `cam-adaptive` overlay adjusts OV2640 JPEG compression only during UXGA MJPEG streams, using the requested quality as the best-quality floor. It starts at that setting on every connection; the automatic limit defaults to Q25 (a request at or above that limit remains fixed). `cam-adaptive-off` restores fixed quality without resetting other profiles. The base mjpeg profile also disables adaptation. Thresholds are build-time menuconfig settings, not persisted runtime controls. No changes to resolution, FPS cap, NVS schema, sensor exposure, DMA or TCP settings. Snapshots and capture-only benchmarks use the original requested quality.

The video task evaluates completed frames in roughly one-second windows: mean JPEG above 90 KiB, or above 70 KiB with at least a quarter of writes taking a frame interval, proposes +2 compression. Ten consecutive healthy windows (mean below 55 KiB, no late writes, at least four samples and window no longer than two seconds) propose -1, never better than the requested quality. One second of feedback is ignored after a successful change to allow queued frames to clear; this is not a guarantee of sensor settling. Small JPEGs with stalls alone do not force increased compression. No extra framebuffer, task or per-frame allocation. All sensor writes occur after framebuffer return in the owning video task; capture may still be in progress. Live QS register updates are experimental and not claimed frame-synchronous. A failed sensor setter ends the stream; the next connection starts from the saved preferred quality. No automatic reconnect loop is added.

Metrics: `fastcam_adaptive_quality_config` (build), `fastcam_adaptive_quality_active` (current eligible stream), `fastcam_jpeg_quality_setting` (last successfully requested sensor quality, not read-back), `fastcam_adaptive_quality_changes` and `fastcam_adaptive_quality_errors` (per stream), `fastcam_adaptive_jpeg_samples`, `fastcam_adaptive_jpeg_mean_bytes` and `fastcam_adaptive_jpeg_peak_bytes` (completed frames in last/current stream when compiled in). Read after teardown for stable aggregates. They are not a JPEG size distribution or a claim of effective quality for every buffered frame.

Hardware validation: build and flash a fixed-quality control and then the same configuration with only `cam-adaptive` added. Keep LED off, scene and AP fixed, DMA56/block8, JPEG200%, SND32, timer50, Nagle enabled, precise pacing and TX diagnostics. Run repeated 120s UXGA Q10 24MHz/15fps windows in bright and dark conditions, and a single longer stream through a lighting transition. Inspect actual sensor quality metric, adjustment/failure counters, FPS, JPEG size, warnings, DMA errors, heap/stack and latency; confirm reconnect starts at preferred Q10 and fixed Q18 comparison. Capture-only FPS is not adaptive streaming FPS. Reject on corruption, setter failures, allocation failures, reset, inadequate headroom or significant quality loss. Existing occasional network stalls, exposure/gain diagnostics and LED PWM investigation remain separate. No hardware performance claim yet.

### v0.8.21: optional adaptive diagnostics and benchmark reporting

Apply `cam-adaptive cam-adaptive-diag` after the existing transport profiles; `cam-adaptive-diag-off` disables extra counters without changing adaptation. Fixed-quality base remains unchanged. Thresholds, adaptation policy and camera/TCP configuration are unchanged. Extra counters use bounded static RAM; compare heap/stack, FPS and latency with diagnostics off versus on before adopting.

The exclusive JPEG histogram (`fastcam_adaptive_jpeg_bucket_<bytes>_bytes` and overflow) counts completed framed JPEGs, not capture-only frames. Quality occupancy (`fastcam_adaptive_quality_q<N>_ms`) is elapsed time at the last successfully commanded quality, not sensor read-back or the quality of queued JPEGs. Missing occupancy levels mean zero completed interval; the current open interval appears only after a change or teardown. Successful adjustment reasons distinguish size, size+latency and recovery. All counters are per MJPEG session. Read after idle for consistent aggregates; concurrent scrapes are not atomic snapshots. Occupancy uses 32-bit millisecond counters and wraps after roughly 49 days at one setting.

If driver statistics are available, successful updates open a non-overlapping counter window starting immediately before the setter, closed at the next video-loop boundary after at least one second, before a subsequent setter or at teardown. Transition counters expose number of windows, truncated windows, total observed milliseconds, EOF/VSYNC/SOI/EOI deltas. Window duration can exceed one second when capture or writes stall; errors near changes are correlation, not proof of corruption caused by the setter. Failed setters are not counted as successful transition windows. No live sensor register reads were added.

Capture-only benchmark already records raw OV2640 AEC/REG04/REG45/GAIN/YAVG after the timed interval with timing diagnostics enabled. The compact report surfaces those raw register values (not calibrated exposure time or gain; not measurements from the streaming session). Actual live exposure/gain telemetry remains deferred.

`python3 tools/quality_report.py benchmark-results/<run>` prints a compact per-case report from existing or new saved results without talking to the camera. It includes actual sent JPEG mean in KiB, quality adjustments, histogram percentile intervals and commanded occupancy where available, memory, stack, pacing, latency and raw capture register snapshots. Missing/stale data is not treated as zero. The matrix summary's legacy sent size column is explicitly decimal kB; repeated baseline directories are compared against the median of completed matching windows, with count and range. Different scenes and durations still confound direct comparison.

### v0.8.21.1: extended capture-only contention investigation

The legacy 60-frame capture API is unchanged. The authenticated video-server endpoint
`GET http://CAMERA:81/api/capture-benchmark?seconds=600` runs fixed-quality unpaced capture
for 10–600 seconds without JPEG payload transmission or adaptive sensor updates.
It claims the same camera owner as MJPEG and occupies the video server until completion;
control/metrics remain available. A changed settings generation stops the capture at the next
frame boundary. Client disconnect alone is not cancellation; the bounded request can continue
until its deadline (plus any in-flight camera timeout). Keep Frigate and other viewers disabled.
The output reports timed-window driver deltas when supported, actual duration, completion,
mean/peak JPEG bytes (64-bit accumulation), sampled free internal heap, and existing raw
capture-only sensor register snapshots. Host before/after metrics also include initialization and
teardown; do not confuse these with the timed-window deltas. No frames are stored.

```sh
FASTCAM_TOKEN=... python3 tools/capture_only.py CAMERA --seconds 600 --quality 14
```

Use the same darkness and fixed sensor settings for a matched streaming comparison;
Q14 is a useful reference, not proof of equal payload distributions. Adaptive streaming
and fixed-quality capture differ in policy, pacing and framebuffer retention. An interrupted
or timed-out client may leave a bounded capture running; changing settings can terminate
it, and the script attempts to restore original settings. Keep the original benchmark
configuration for comparisons. The additional DMA timing patch described below is opt-in;
measure its overhead separately.

#### Optional DMA queue, copy and tail diagnostics

After the normal JPEG and camera driver patches, apply
`python3 tools/camera_diagnostics.py --contention` and rebuild/flash.
`--no-contention` restores the ordinary diagnostics; the default invocation
preserves the selected contention mode and `--check` validates the selected
patch. The exact pinned upstream blob is checked before any edits.
CI compiles both states and checks compatibility with JPEG capacity and DMA56.

For original ESP32/IDF 5.4.2 only, this experimental patch extends each event
queue item by a 32-bit microsecond enqueue timestamp (not its event capacity).
Every enqueue pays a timestamp cost; one in 32 dequeued events samples
enqueue-to-dequeue latency including queue send/scheduling time. Peak and
threshold counts are sampled, not exact maxima; elapsed copy times include
preemption. Full and final DMA copy peaks have separate sample counts. One in
32 successful JPEG EOI trims samples the existing padding removed from the
original length, not an independent integrity check. No JPEG bytes are changed.
Driver session counters reset with camera initialization and may include
warmup/teardown; use the timed capture driver error deltas for error-rate
comparison. There are no extra framebuffers or per-frame logs, but ISR timer,
queue memory and diagnostic lock overhead require an A/B hardware test.
The capture endpoint remains useful with contention diagnostics disabled.

Actual JPEG entropy integrity, exact scheduling-vs-PSRAM attribution, and
allocation site tracing are follow-up investigations. The existing boot
watermark and new capture-local sampled heap do not identify allocation sites.
CPU affinity experiments use the existing `net-video-core0` and
`net-video-core1` profiles, independently of these diagnostics.

### v0.8.21.2: session memory and CPU affinity diagnostics

Independent overlays: `net-tcpip-core0`, `net-tcpip-core1`, `net-tcpip-unpinned`; the base mjpeg profile restores unpinned. No priority change. /api/network exposes tcpip_task_core_config (-1/0/1) and tcpip_task_priority. Start with video core0 / TCP-IP core1, video stack 8192, adaptive quality enabled, contention instrumentation off, DMA56/block8, and identical dark scene. Keep the existing low-heap guard; do not retry unsafe core0 network isolation until memory is understood.

The new fine heap minimum is a per-session sampled sum of internal free bytes at frame-loop entry and after synchronous frame writes, plus setup and pre-release. It may miss troughs within blocked writes and is not an atomic snapshot across heap regions. Existing one-second samples and DMA largest-block metrics retain their original meaning. Lifetime region floors (internal 8-bit and internal DMA capability sets overlap) are captured after camera init, before release, and/or at handler exit. Post-stream host metrics may include HTTPD socket cleanup and control requests. Handler exit is not a socket-close event. Allocation byte/block snapshots after init and before release identify net outstanding pressure, not allocation sites, peaks or leaks. No heap allocation hook, tracing buffer, global minimum reset, or custom HTTPD socket-close callback. The IDF 5.4.2 local minimum monitor allocates a snapshot array and can assert on failure; it also changes the global watermark, so it is deliberately not used. The boot guard is unchanged.

CPU averages and peaks are over distinct valid 10-second idle-counter intervals observed during the stream, skipping the first interval (may include idle before the stream). No CPU report when no valid interval is observed; blocked writes may skip intervals. These are not instantaneous scheduler utilisation measurements.

Capture-only JSON is emitted as bounded synchronous HTTP chunks after camera release rather than a 1600-byte stack response. JSON fields, auth, timing, duration limits and single-camera ownership are retained. Transport now uses chunked HTTP; standard HTTP clients reconstruct the JSON. Retain the 8 KiB stack for first hardware tests, then independently validate 6 KiB including extended capture, legacy capture, network benchmark, errors and streaming. No claimed stack savings until measured.

No changes to adaptive policy, frame payload, LED, NVS, or camera driver geometry. Exact successful allocation-site tracing and per-region allocator inspection remain follow-up work; capability-level snapshots are not an allocation trace.

### v0.8.21.3: optional memory/write correlation and short allocation trace

`python tools/apply_profile.py mjpeg net-preferred` reproduces the provisional v0.8.21.2 build configuration (video/Wi-Fi CPU0, camera/TCP-IP CPU1, 6KiB video stack, direct, BA12, TCP send 32120, 50ms timer, adaptive enabled, extra diagnostics off). Driver patches are independent: JPEG200%, DMA56/block8, base driver diagnostics with contention off. Apply/check using existing tools. Runtime UXGA Q10/24MHz/15fps/LED0 is selected for the dark test, not forced into NVS.

Start with diagnostics off to verify the build; then independently apply `net-pressure` and rebuild. Frame write/heap correlation groups attempted writes at >100ms versus <=100ms, recording the smaller of pre-write and post-frame samples and count below 48KiB. The peak write has its own before/after samples. These are boundary samples, not a minimum inside a blocked send. Failed attempts are included. The additional heap query and task snapshot have overhead.

Task runtime is sampled on the video task at approximately ten-second boundaries while the camera is owned. Pressure diagnostics require the 1 MHz ESP timer runtime-statistics clock; the profile explicitly selects it. Existing per-core utilisation also remains invalid when the CPU-cycle clock is selected. Fixed 32-task snapshot; insufficient capacity, missing task names, task identity changes, counter reset or inconsistent elapsed interval leave unavailable/skipped samples. The Wi-Fi task name is best-effort; the pinned SDK TCP/IP name is tiT and camera name cam_task. Task percentages reflect accounted runtime on one core, not ISR attribution. SDK accounting can lag a running task. No new task. The optional LWIP_STATS profile publishes cumulative TCP protocol counters from a nonblocking TCP/IP callback, independently of task snapshot capacity. Counts/skips reset per stream; pending callbacks remain bounded to one, and results arriving after handler loop exit or from a previous stream are discarded. A session with zero completed samples reports TCP counters unavailable rather than repeating older counters. Counters are global, may wrap, and do not measure per-socket retransmissions, queue depths, or proprietary Wi-Fi TX buffers. ESP-IDF uses dynamic lwIP allocation; stock pool counts may not be available. No private driver APIs. Exact packet-buffer occupancy and Wi-Fi retry/queue counters remain unavailable; inspect heap trace and external packet capture for attribution.

For a separate short experiment, apply `net-heap-trace` (recommend restoring video stack to 8192 for the first trace build, verify memory before use). Uses SDK standalone trace with 64 fixed internal records and depth 2. One attempt per successful stream at approximately 10s if internal free >=48KiB; stop after four loop iterations or 250ms at a frame boundary, including cleanup on errors. Blocked writes can extend the interval. Records may overflow and are not a complete allocation history; counts include all capabilities, serial dump is filtered to internal memory. Capture serial console and retain matching ELF for PC resolution. Dump only after camera release; may delay socket closure. Addresses never exposed via HTTP metrics. No claim of leak or peak from incomplete trace. Standalone heap tracing and task snapshot storage add static RAM and instrumentation overhead; compare independently, preserve the existing hard memory guard, and never use these builds as production defaults.

Rollback: `net-pressure-off net-heap-trace-off`, rebuild/reflash; `net-preferred` also restores diagnostics-off configuration. Capture-only tool supports v0.8.21.1, .2 and .3 without source substitution. No change to pacing, adaptive policy, LED, driver ring, settings schema or HTTP payload.

### v0.8.21.4: controlled network buffer experiments

The v0.8.21.3 dark trace recorded 1288 allocations and 1284 frees in 267.3ms, 64 retained records with overflow. Large repeated 1626-byte Wi-Fi/coexistence allocator and 1532-byte malloc/lwIP-free records accounted for most retained allocation bytes. These are allocation volume, not simultaneous outstanding memory. CPU runtime for Wi-Fi/TCP-IP dominated; moving both to core0 saturated that core. No allocation failures were observed. Treat transient internal heap pressure as a stability constraint, not proof that heap exhaustion causes slow writes.

- `net-txbuf24`, `net-txbuf16`, `net-txbuf32` alter only the dynamic Wi-Fi TX buffer limit (requires dynamic TX mode; apply to net-preferred). The SDK copies each outgoing frame into a TX buffer; the limit does not reserve a fixed amount of RAM, nor guarantee savings. Lower limits can increase backpressure, retries or throughput loss. Start at 24; try 16 only if headroom and FPS support it. Do not change BA12 or TCP send capacity at the same time.
- `net-snd28` sets global TCP send capacity to 28032 bytes, between existing net-snd23 (23360) and net-snd32 (32120). Test with Wi-Fi TX32 restored first. It is a capacity limit, not measured socket occupancy; smaller capacity can reduce outstanding data but also throughput.
- `net-heap-trace-deep` is independent, optional SDK depth 4 and one loop iteration (64 records). The window can still overflow and miss stalls. It increases static record memory and tracing overhead; use 8KiB video stack initially, disable pressure diagnostics, retain matching ELF/serial log. Ordinary net-heap-trace explicitly restores depth 2/four loops. Trace metrics now state depth and frame limit.
- quality_report prints actual saved network limits and trace configuration. Capture-only accepts v0.8.21.4.

Test protocol: build `mjpeg net-preferred` (diagnostics off; 6KiB video stack); verify actual network settings, JPEG200%, DMA56/block8 and base camera diagnostics with contention off. Use the same dark scene, LED0, Frigate disabled, UXGA Q10/24MHz/15fps, three 120-second windows, existing hard guard. Collect a fresh reference, then apply only net-txbuf24 and repeat. If memory worsens, decoder warnings increase or repeatable FPS declines, restore net-txbuf32; prefer at least 16KiB lifetime/48KiB sampled/40KiB DMA largest and zero allocation failures with video/control stack margins >=2048/1536 bytes. Fine/DMA goals were not consistently met by earlier reference. Compare JPEG bytes and adaptive quality; repeat with closely matched payloads if confounded. Test net-snd28 independently only after restoring TX32. No change to default firmware behavior or adaptive policy; no unsupported private driver APIs, no claim of zero-copy or exact queue occupancy. JPEG entropy/driver integrity remains a separate investigation.

### v0.8.21.5: TX16 preferred and scheduling experiments

TX16 is now the preferred *development* overlay, not a claim of daylight or production validation. Restore the historical TX32 limit with net-txbuf32. Other preferred settings remain unchanged (SND32120, BA12, video0, Wi-Fi0, camera1, TCP/IP1 priority18, video stack6144). No change to generic stock defaults, camera driver, adaptive policy, LED or hard guards. Historical v0.8.21.4 buffer test instructions above require explicit net-txbuf32 to reproduce TX32 after the new net-preferred overlay.

Dark tests, December 15 2026:
- TX16 3x120s UXGA: median decode 14.670 FPS, median JPEG 73.6 KiB; worst lifetime heap 29743 B, fine heap 57283 B, DMA largest 47104 B. TX32 14.539 FPS, 85.2 KiB, 20119/48267/34816 B; payload differences confound FPS.
- TX16 direct PSRAM synthetic median 28.297 Mbps versus previous TX32 28.159 Mbps; 12/12 complete. Camera inactive.
- TX16 600s UXGA: 14.654 decoded, 14.997 captured FPS, no warnings, lifetime/fine/DMA 25127/57247/47104 B; 19 SOI, one EOF, one VSYNC. Peak attempted write 610801 us includes possible failed final write.
- TX16 additional modes 9/9 windows completed, zero decoder warnings/capture failures/alloc failures; median decode SVGA30 29.409, XGA15 14.760, UXGA12 11.751. Worst fine 46271 B (SVGA), DMA 45056 B, inherited lifetime 25127 B. Fine 48KiB target not met in every window. Long-tail attempted write spikes remain.

New outcome-specific frame latency metrics distinguish peak successful frame write, successful writes >100ms and peak failed frame write. Existing all-attempt metrics/histograms stay unchanged; failed final writes can inflate those peaks. Counters reset at camera claim and refer to synchronous application writes (success does not mean acknowledged or decoded). Folded trailer follows existing accounting. No socket-level RTT or retransmission attribution. Report shows the new values only for a fresh completed stream, and accepts older saved files.

Independent scheduling overlays net-tcpip-prio20 and net-tcpip-prio16, rollback net-tcpip-prio18. Supported IDF 5.4.2 Kconfig range 1–24; experiment stays below the pinned camera driver priority configMAX_PRIORITIES-2 on the usual ESP32 25-priority configuration. First measure priority18 with new outcome metrics; then 20, then 16 only if necessary. Keep camera and TCP/IP on core1 and Wi-Fi/video on core0, TX16/SND32/BA12 unchanged, diagnostics off. Measure matched dark payloads with three 120s windows and the existing hard guard; compare successful write stalls, decode FPS and memory. Priority may shift work rather than reduce CPU cost. Do not promote a scheduling change without hardware results.

### v0.8.21.6 phase 1: slow-frame diagnostics (experimental)

`python tools/apply_profile.py net-preferred net-stall` enables bounded
per-session event recording. `net-stall-off` or `net-preferred` disables it.
Generic defaults and preferred TCP settings remain unchanged: TX16,
SND32120, BA12, TCP/IP CPU1 priority18, timer50, initial RTO1500.
No changes to camera driver, adaptive quality, LED or HTTP wire format.

Retains the twelve largest qualifying attempted JPEG writes by max(capture
wait, synchronous write time), strictly above 100ms; total counts every
qualifying attempt, including failures. The retained set is not a complete
history. Capture failures or rejected frames before writing are counted by
existing counters, not this log. Timestamps are microseconds relative to the
first attempted multipart header write, not SYN time or wall clock. Align
with the first actual multipart header in the host pcap; transport scheduling
adds uncertainty. Attempt numbers are one-based and not decoded frame numbers.
Quality is the commanded setting, not proof of sensor register application.
Heap before writing and after framebuffer return, and DMA largest block
after a slow event, are point samples, not the minimum during the stall.
The log is static, lock-protected and exported as indexed numeric metrics
after handler cleanup, so existing benchmark JSON retains events without
serial capture. A new stream resets it. Do not concurrently start another
stream while collecting the previous result. The extra heap read before each
attempt and the event snapshot can affect performance; compare diagnostics
off versus on. The threshold and existing hard guards are unchanged.

Recovery development (separate follow-up; **not implemented in phase 1**):
the 2026-12-16 three-session trace shows first fast retransmit followed by
another retransmission 286/294/342ms later. The camera SYN/ACK did not offer
SACK or window scaling; the pinned ESP-IDF 5.4.2 excerpts show fast-recovery
exit on a newly advancing ACK. This is consistent with Reno-style recovery,
not proof of the exact RTO trigger. The source must be audited in full before
changing congestion control. RFC 6582 (https://www.rfc-editor.org/rfc/rfc6582.html)
defines partial-ACK recovery; do not merely retain TF_INFR or lower initial RTO.

Follow-up acceptance: pin the exact esp-lwIP commit and inspect ACK processing,
unacked/unsent queues, fast retransmit, timeout path and PCB lifecycle.
Implement an independently reversible experimental patch with an explicit
recovery boundary, wrap-safe sequence comparisons, partial ACK retransmit
after acknowledged segments are removed, congestion-window deflation,
first-partial-ACK timer handling, correct full-ACK/timeout exit, and counters.
Test single loss, two adjacent losses, nonadjacent loss, partial/full ACK,
duplicate ACK, sequence wrap, timeout and retransmit allocation failure in
a deterministic packet-loss test setup before hardware use. Use an isolated
test path, not global traffic shaping on Nimbus. Measure recovery time and
spurious retransmissions alongside existing memory/FPS guards. Keep stock
build and rollback available; target <100ms recovery, not guaranteed.

Hardware phase 1: same darkness, LED0, Frigate disabled, UXGA Q10/24MHz/15fps,
three 600s windows with matching packet capture and the diagnostic profile.
Confirm retained event timings, no allocation failures, video/control stack
>=2048/1536 bytes, sampled heap >=48KiB, DMA largest >=40KiB and lifetime
>=24KiB preferred (existing hard guard unchanged). Compare diagnostics-off
baseline, JPEG sizes and quality transitions. Do not claim daylight validation.

### v0.8.21.7: experimental adaptive startup seed

The 2026-12-16 native UART trace benchmark retained all 30 successful writes
over 100ms; 18 began within the first two seconds, often with 160–203 kB
JPEGs. Later timeout stalls are distinct (300ms RTO followed by 600ms
backoff). This experiment addresses startup only.

Apply `net-preferred net-stall cam-adaptive-startup` for a Q14-seeded
UXGA 15 FPS MJPEG stream. The camera initializer receives
max(requested Q, 14), bounded by the existing adaptive maximum without
altering higher requested Q values. The existing warmup and buffer drain
run at that setting. No additional live sensor setter during startup.
Other resolutions/FPS, snapshots, capture-only, settings and NVS are
unchanged. The adaptive policy starts at the initialized quality but its
preferred quality remains the requested Q; existing pressure thresholds,
settling after live changes and ten healthy-window recovery rule are
unchanged. Q14 is a trial based on dark Q14 steady-state observations, not
a universal optimum or a guarantee of image quality. Starting with more
compression can lower detail, and the existing recovery policy may keep
it there if healthy-window thresholds are not met.

Default off; apply `cam-adaptive-startup-off` or `net-preferred` to restore
old behavior. Both enabled and disabled adaptive builds export requested
and initialized quality plus first-two-second successful JPEG count, total
and peak bytes, slow-write count and peak write duration. Window begins at
first attempted multipart header write; frame membership uses its write
start time, not completion; failed writes are excluded. These are aggregate
metrics, not sensor register readback. They remain available until the next
MJPEG session resets them. No lwIP SDK patch is required: use a fresh
disposable ESP-IDF 5.4.2 container, verify stock sources if desired, and
do not apply the recovery trace patch for this comparison.

Validation: use stock lwIP, same camera/scene/LED0, Frigate stopped,
TX16/SND32120/BA12/prio18, DMA56/block8/JPEG200%, 3x600s UXGA Q10/24MHz/15fps.
First run seed-off v0.8.21.7 as matched baseline, then seed-on; compare
startup metrics, decoded FPS, steady JPEG size/fidelity, final Q, total
slow writes and camera errors. Additional short reconnect trials may
improve startup sample size. Target fewer startup >100ms writes without
regressing steady performance or decoder integrity. Existing preferred
heap/stack targets and hard guards remain unchanged. Hardware and daylight
validation outstanding. No change to congestion control, RTO, network
buffers or camera driver.

#### Preferred experimental startup configuration (2026-12-17)

Retain Q14 startup as the preferred opt-in experiment for UXGA Q10,
24 MHz, 15 FPS in darkness. Use `mjpeg net-preferred cam-adaptive-startup`
(add `net-stall` for bounded stall diagnostics), stock lwIP, DMA56/block8,
JPEG200%, base camera diagnostics without contention. Apply the startup
overlay last, since `net-preferred` deliberately resets it to off.
No stock/default profile promotion yet.

- Matched 10 x 30 s dark sessions: median decoded FPS 13.331 (off) to
  14.085 (on), minimum 12.839 to 13.633; decoder warnings 2 to 0.
  Results: `V08217-STARTUP-OFF-DARK-20261217T092620618509Z` and
  `V08217-STARTUP-ON-DARK-20261217T094808883500Z`.
- Seed-on 3 x 600 s: min/median/max decoded FPS
  14.857/14.878/14.885, 19 successful writes >100 ms, peak 156.158 ms,
  9 startup slow writes, zero decoder warnings or allocation failures.
  Result: `V08217-STARTUP-ON-LONG-DARK-20261217T100204036888Z`.
  Lifetime heap minimum 23,587 bytes remains below the preferred 24 KiB.
- The older trace-enabled v0.8.21.6 long run is a historical comparison,
  not a controlled A/B. Scene, payload and network conditions may differ.
  Daylight and visual-fidelity validation are outstanding; no conclusion
  that TCP timeout recovery is fixed.

## Continuous integration

`ESP32 build` runs on branch pushes (including PR branch updates) and
manual dispatch: all existing host suites plus the lwIP recovery host
suite and four independent firmware smoke builds in parallel, each with
a fresh SDK/component checkout.

| Variant | Purpose |
| --- | --- |
| stock | Unpatched defaults, fixed quality/chunked transport |
| legacy-direct | Historical direct sender, DMA40/block8, JPEG200% |
| preferred | TX16, prio18, DMA56/block8, adaptive startup off |
| startup | Preferred experimental startup plus stall diagnostics |

The final `esp32-build` check succeeds only when host tests and every
matrix build succeed. Existing push-based triggering is retained rather
than duplicating the same check on both push and pull_request events.
Compiler cache is optional, isolated by SDK/target/variant; only ccache
entries are persisted, not sdkconfig, managed components or build output.
Cache stats are printed for comparison. Cancel obsolete routine runs on
the same branch.

`ESP32 full regression` preserves the original sequential firmware
build/check/rollback sequence, including less common diagnostics and
network/camera overlays. Runs nightly at 03:20 UTC, on tag pushes, or
manually on a selected branch. It does not cancel active full regressions.
Run it manually before merging changes to SDK patches, profile behavior,
or network recovery; routine checks do not substitute for full coverage.
The existing separate lwIP recovery trace workflow remains in place.
No firmware version or behavior changes in the CI optimisation.

### v0.8.21.8: experimental NewReno recovery

See [lwIP recovery investigation](docs/lwip-recovery.md). Stock lwIP remains
the default. In a fresh disposable ESP-IDF 5.4.2 container, run
`python tools/lwip_newreno.py newreno` after reconfiguration and before
a clean build. Use `check-newreno` to verify, or `stock` / `check-stock`
to restore and verify. Never combine with the UART trace patch. The
network API and quality report identify the compiled recovery mode.
Only established local port 81 connections enter the experimental recovery
path; the patch changes PCB layout, so do not reuse incompatible build
objects. Retain Q14 startup, TX16, DMA56/block8, JPEG200%, priority 18 and
existing timers. Hardware and broader protocol validation outstanding.

### Preferred experimental recovery (2026-12-17)

Controlled hardware loss tests demonstrate NewReno's multi-loss recovery
benefit. Retain Q14 startup and NewReno as the preferred **experimental**
combination, with 50 ms TCP timer (100 ms slow tick), not production
defaults. Apply `net-preferred net-stall cam-adaptive-startup` after
`mjpeg` as appropriate, and explicitly apply the NewReno source patch in
the disposable SDK container. Stock remains the default SDK and rollback
option. See [results and limitations](docs/lwip-recovery.md).

### v0.8.21.9: independent RTO timer experiment

Apply `net-timer25` last to select a 25 ms TCP timer (50 ms slow tick).
Rollback with `net-timer50` without resetting Q14 or diagnostics.
No change to the estimator, initial 1500 ms RTO, exponential backoff,
NewReno source patch or stock defaults. The timer is global to TCP on
the camera, unlike the port-81-specific NewReno behavior. Both timer
variants are checked in the real lwIP host harness and built in the
NewReno workflow. Use `--expect-timer 25` in the controlled-loss harness
for the trial, `--expect-timer 50` for reference. This is an experiment,
not a guarantee of a halved observed RTO. See the recovery document for
the isolated A/B and promotion criteria.


### v0.8.21.10: camera lifecycle integrity

Keep Timer50 with NewReno and Q14 startup as preferred experimental
reference. Timer25 remains available but is not promoted. Add the
opt-in source-pinned `tools/camera_lifecycle.py lifecycle` experiment
after the existing component patches, and undo it FIRST before
reconfiguration. Stage-specific lifecycle counters in /api/network
help distinguish driver init, frequency, sensor and warmup errors.
See [camera integrity](docs/camera-integrity.md) for exact scope,
rollback and hardware validation. No DMA/JPEG data-path changes.

### v0.8.21.11: experimental JPEG integrity and DMA contention

The v0.8.21.10 lifecycle reconnect and 30-minute dark validation support
retaining lifecycle + NewReno/Timer50 + Q14 as the preferred experimental
reference (14.876 median decoded FPS). No generic default promotion.
`tools/camera_diagnostics.py --integrity` opts into existing sampled DMA
contention timing plus SOI absent/shifted, age and backlog at rejection,
EOI rejected buffer lengths, empty VSYNC and queued-frame eviction
counts. This does not repair or modify JPEG data. The older
`--contention` and `--no-contention` modes remain independently
selectable, including rollback of existing patched component trees.
Undo lifecycle first; reapply it last. Capture-only reporting and
`--preset integrity` (single UXGA Q10/24MHz/15fps case) support the
controlled diagnostic OFF/ON measurements. See
[hardware evidence, build order and test plan](docs/camera-integrity.md).
No change to DMA geometry, adaptive quality, network or scheduling
defaults; no new hardware validation yet.

### v0.8.21.13: opt-in dual-slot OTA (experimental)

See [OTA migration, operation and rollback tests](docs/ota.md). The optional
`ota` profile preserves the existing NVS/PHY layout and requires one initial
USB flash. Subsequent authenticated app uploads target only the inactive slot;
new firmware must be explicitly confirmed after a real camera test. Current
camera/network profiles are unchanged. Not hardware-validated; retain USB access.

Experimental mesh scan and idle reselection: [Wi-Fi mesh diagnostics](docs/wifi-mesh.md).
