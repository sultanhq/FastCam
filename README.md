# FastCam v0.6.1 (experimental)

Native RTSP/JPEG firmware for the original AI-Thinker ESP32-CAM (ESP32-S, OV2640). No cloud, Home Assistant dependency or overclocking. One RTSP consumer; use Frigate/go2rtc to restream to other clients. JPEG over RTP/TCP, not H.264. The baseline v0.2.0 reached 18.73 FPS at SVGA on real hardware; v0.3.0 reached 20.77 FPS with a send-time EWMA of 20.63 ms. v0.4.0 achieved 25.10 FPS over 30 seconds and 24.898 FPS on its 10-second telemetry window with three buffers, packed batches and 20 MHz XCLK; capture-only 25.014 FPS. Zero reported failures in 1,749 transmitted frames. v0.5.0 timing experiments are not yet hardware validated.

## Current priority: full native UXGA (1600x1200)

720p is no longer the benchmark target because it crops the native 4:3 image. Use the full native UXGA profile and benchmark the stock sensor mode before experimenting with DSP timing. See [hardware results and benchmark plan](docs/PERFORMANCE.md).

    git pull origin main
    cp -n sdkconfig sdkconfig.svga
    python tools/apply_profile.py uxga
    idf.py build && idf.py -p /dev/ttyUSB0 -b 115200 flash monitor

## v0.6.0: optional 720p experiments (deprioritised)

The OV2640 has no native 1080p readout; HD mode uses the full-resolution UXGA sensor path, cropped and scaled in the sensor DSP to 1280x720. It is not upscaled SVGA. UXGA/SXGA are rated at 15 fps at 24 MHz XCLK; 30 fps at native 720p is not established. See [OV2640 data sheet](https://dl.espressif.com/dl/schematics/Camera_OV2640.pdf) and [upstream driver](https://github.com/espressif/esp32-camera/blob/v2.1.3/sensors/ov2640.c).

Existing configured checkout, from the ESP-IDF container:

    git pull origin main
    cp -n sdkconfig sdkconfig.svga
    python tools/apply_profile.py hd
    idf.py build
    idf.py -p /dev/ttyUSB0 -b 115200 flash monitor

Only run this on an ESP32 variant rated for 240 MHz. The HD profile sets 240 MHz CPU, 20 MHz XCLK, 3 PSRAM frame buffers, JPEG quality 16, 8 packed RTP packets, 23360 TCP send buffer, 30 FPS cap and performance compiler optimisation. Flash and PSRAM stay at their verified speeds. No new tasks or endpoints. The existing benchmark reports actual framebuffer dimensions, max JPEG size, CPU clock and LEDC-configured XCLK. Compare raw JPEG/decoded dimensions and 30-second streaming rate with VLC; zero reported errors alone does not prove image integrity.

After establishing a baseline, apply **one** overlay at a time:

    python tools/apply_profile.py hd hd-dvp10
    # rebuild, flash, measure; compare with stock 12
    python tools/apply_profile.py hd hd-dvp8
    # rebuild, flash, measure; compare with stock 12
    python tools/apply_profile.py hd hd-clock24
    # rebuild, flash, measure; compare with stock 20 MHz

The DSP divider changes only the JPEG output bus, not native sensor frame cadence. It is verified on startup and restored on failure; failed restoration aborts camera init. The nominal 24 MHz clock is fractional LEDC, not a verified physical waveform; firmware refuses a calculated frequency above 24 MHz. Duty cycle and pulse widths need a scope for electrical validation. Keep the 20 MHz baseline if there is corruption or instability; never enable the 2x PLL or exceed 24 MHz input. Do not test all changes simultaneously. The clock experiment is opt-in, not the HD default.

Restore original settings: cp sdkconfig.svga sdkconfig; idf.py build; flash as before. Keep the backup private; it contains credentials. Profile application preserves those values and can be repeated. A clean build can use SDKCONFIG_DEFAULTS with sdkconfig.defaults and profiles/hd.defaults.

The existing optional packed DMA patch now verifies the exact pinned upstream ll_cam.c Git blob before modifying it. It remains disabled by default; driver integrity, actual DMA speedup and hardware colour quality are not yet verified. Host regression supports python tests/test_rtsp.py --batch 8 --packed --resolution 1280x720 (requires Pillow and FFmpeg). Lightweight CI compiles the experimental HD branch and runs timing, profile and DMA patch tests.

## v0.5.0: sensor timing, no streaming overhead

The pinned esp32-camera v2.1.3 driver configures JPEG SVGA with CLKRC divider 0, multiplier off, and DSP output divider 8. Hardware measurements at 20 MHz (~25 FPS) and 10 MHz (~12.5 FPS) strongly suggest clock-proportional frame timing, not a software cap. Do not increase clocks. See [driver source](https://github.com/espressif/esp32-camera/blob/v2.1.3/sensors/ov2640.c) and [OV2640 datasheet](https://dl.espressif.com/dl/schematics/Camera_OV2640.pdf), pp. 5, 24–25.

- verified.defaults records the best hardware-tested v0.4 settings without changing existing sdkconfig or baseline defaults.
- Enable FC_TIMING_DIAGNOSTICS in menuconfig, or use profiles/timing.defaults for a fresh build. The existing authenticated /api/benchmark includes frame DMA timestamp intervals, actual register values (decimal, negative on reported read failure), configuration and capture FPS. Reads occur after timing the capture loop, while the benchmark owns the camera; no new tasks, endpoints or per-stream-frame work. Timestamp gaps can include driver-dropped frames, not just sensor timing.
- Keep FC_FRAME_TRIM_LINES=0 initially. If FLL is nonzero with FLH=0, test FC_FRAME_TRIM_LINES=16 (up to 32) as a separate build. Only already-added frame lines are reduced, with clock/mode checks, write verification and restoration on error. No writes when FLL is zero. If restoration fails, camera initialisation fails safely. Exposure and image quality may change; compare raw snapshots and revert if worse. Automatic exposure may change the register later; the benchmark reports final readback.
- The 10 MHz experiment was rejected: 12.505 FPS capture-only, compared with 25.015 at 20 MHz.

Existing installation: git pull, run idf.py menuconfig, enable timing diagnostics and leave trim at zero. Build and flash as before. Stop VLC/Frigate and run curl --fail -H "X-FastCam-Token: $TOKEN" http://CAMERA_IP/api/benchmark. Capture three comparable runs; inspect registers and timestamp intervals before enabling trim. Keep 20 MHz XCLK, 3 buffers, 30 FPS cap, 8 packed RTP packets, JPEG quality 16. No OTA, UI, new service, or register polling during streaming. Host timing tests: cc -std=c11 -Wall -Wextra -Werror tests/test_timing.c -o /tmp/fastcam-timing-test && /tmp/fastcam-timing-test.

## v0.4.0 performance experiments (no overclock)

- Up to eight RTP packets per TCP batch, and an optional contiguous batch buffer (up to 11,232 bytes per connected session; falls back to vectors if allocation fails). Default four-packet scatter/gather remains unchanged. The packed path adds a copy; it is an A/B experiment, not a proven speedup.
- Optional maximum profile: 30 FPS cap, eight-packet batches, 23,360-byte TCP send buffer, performance compiler optimisation. Stock 160 MHz CPU, 40 MHz PSRAM/flash and 20 MHz XCLK. JPEG quality, colour and exposure settings unchanged. More TCP buffering may cost internal RAM.
- Authenticated capture-only benchmark: stop VLC/Frigate, then `curl --fail -H "X-FastCam-Token: $TOKEN" http://CAMERA_IP/api/benchmark`. Captures up to 60 frames or about 5 seconds (a blocking camera call can extend this); returns FPS, mean JPEG bytes and capture failures, excluding warm-up and TCP transmission. No extra video stream. An HTTP 409 means the camera is busy.
- Optional 10 MHz XCLK experiment uses the stock driver at a reduced external clock. Do not adjust sensor PLL registers or increase any clocks. Test separately: it may slow the sensor or change exposure.

On an existing configured checkout, `git pull` and use `idf.py menuconfig` to change the maximum FPS to 30, RTP batch to 8, and Component config > LWIP > TCP > default send buffer to 23360. Under Compiler options, select performance optimisation. Save, build and flash as usual. Keep the contiguous batch option disabled initially; then enable it for a separate A/B test. Compare at the same scene, quality and resolution. Test three buffers or 10 MHz XCLK independently, not simultaneously. Revert to batch 4/send buffer 11680 if performance or memory worsens. Do not run `set-target` again on an already configured checkout.

For a **fresh** build, `idf.py -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;profiles/maximum.defaults" set-target esp32` loads the profile; append `;profiles/packed.defaults` or `;profiles/sensor-10mhz.defaults` to the defaults list for separate experiments. Defaults do not override an existing sdkconfig. Configure Wi-Fi and token locally after selecting the target. Never commit the resulting sdkconfig.

Suggested measurement order: v0.3 baseline, v0.4 maximum vector profile, v0.4 maximum packed profile, then three frame buffers and lower XCLK individually. Record capture-only FPS, 30-second delivered FPS, send/capture EWMAs, free internal heap, failures and steady-state temperature. Keep the fastest configuration that does not compromise picture quality or reliability.

## Changes

- Batch up to four RTP packets per scatter/gather socket call (set batch=1 to compare), handling short writes and EINTR. Larger TCP send buffer; extra internal RAM trade-off.
- Ten-second streaming FPS, JPEG bitrate, internal heap, approximate per-core CPU load, and indicative ESP32 ROM die temperature. Invalid temperature samples omitted; no thermal shutdown based on that reading. Original ESP32 readings may be inaccurate, and do not measure the regulator or OV2640.
- Explicit automatic exposure, gain and white balance; 1-second initial settling, discard startup buffers. Exposure compensation defaults to +1; adjust in menuconfig. White balance modes Auto, Sunny, Cloudy, Office, Home. Raw JPEG diagnostic (not a second video stream) to isolate sensor vs RTP colour issues.
- Existing LED PWM control, timeout, idle camera power-down, configurable frame buffers, experimental sensor divider and adaptive quality retained. No OTA yet; settings require recompilation. CPU 160 MHz, flash DIO/40 MHz, PSRAM 40 MHz, flash size defaults to 4 MB (verify hardware). Do not increase clocks.

## Build and flash on Nimbus (ESP32-CAM-MB)

1. Clone without committing credentials. For an existing checkout, `git pull` instead.

   ```sh
   git clone https://github.com/sultanhq/FastCam.git
   cd FastCam
   ```

2. Connect the camera to the MB programmer and USB data cable. Find the serial device: `ls -l /dev/serial/by-id/` or `ls /dev/ttyUSB* /dev/ttyACM*`. Substitute the actual device below. Do not attach a second power supply while USB is powering the programmer.

   ```sh
   sudo docker run --rm -it --device=/dev/ttyUSB0 \
     -v "$PWD:/project" -w /project espressif/idf:v5.4.2 bash
   ```

3. Check flash capacity (hold IO0 at reset if required).

   ```sh
   esptool.py --chip esp32 --port /dev/ttyUSB0 flash_id
   ```

4. Optional backup for a verified 4 MB board: `esptool.py --chip esp32 --port /dev/ttyUSB0 read_flash 0 0x400000 /tmp/esphome-backup.bin` (copy to a secure persistent location before exiting container). Or keep the original ESPHome YAML to reinstall later. Never publish backups or sdkconfig; both can contain secrets.

5. Only on a fresh checkout: `idf.py set-target esp32`. Then `idf.py menuconfig`. Enter Wi-Fi SSID/password, LED control token (strong unique secret), 800x600, 25 FPS cap for throughput comparison (15 for conservative baseline), JPEG quality 16, two buffers, sensor XCLK 20 MHz, CPU 160 MHz, PSRAM 40 MHz, verified flash size. Keep experimental adaptive quality and divider off for initial comparison. Save. If upgrading from the v0.2.0 checkout, copy your private sdkconfig or configure again; do not run set-target again if already configured.

6. Build; do not flash if the build fails. No erase required for a normal upgrade.

   ```sh
   idf.py build
   idf.py -p /dev/ttyUSB0 -b 115200 flash monitor
   ```

   If the programmer cannot automatically reset, hold IO0, press/release reset, release IO0, then flash. Remove boot jumper/IO0 and reset after flash if necessary. Exit monitor with Ctrl+]. Check PSRAM, Wi-Fi IP and camera detection when connecting to RTSP.

## Test video and image quality

- VLC: Cmd+N, `rtsp://192.168.4.45:554/live` (substitute IP). Use RTSP over TCP. On macOS Window > Media Information > Statistics. Compare displayed and lost frames over 60 seconds. One RTSP client only.
- With the stream running, `curl http://192.168.4.45/metrics` after 30 seconds. `fastcam_stream_fps` is the 10-second rate; `fastcam_jpeg_bitrate_bps` is JPEG payload only, not wire bitrate. `fastcam_cpu_temperature_valid` and `fastcam_cpu_usage_valid` gate the corresponding approximate readings. Internal temperature invalid sentinel 128 (53.3 C) is not reported. Do not rely on ROM readings for thermal safety.
- If the image is green/dark: stop VLC AND Frigate/go2rtc from consuming this camera. Request a raw JPEG using the configured token (do not post the token in public):

  ```sh
  read -rs TOKEN; echo
  curl --fail -H "X-FastCam-Token: $TOKEN" http://192.168.4.45/api/snapshot -o raw.jpg
  unset TOKEN
  ```

  If raw.jpg is also green, investigate sensor auto exposure/WB, room lighting, lens and ribbon connection (power off before reseating). If raw.jpg is correct but RTSP is green, investigate RTP/JPEG decoding and colour sampling. Try WB mode 3 (Office) or 4 (Home) individually, then exposure/brightness adjustments. No clocks changed. A 409 means a client is still connected.
- Compare batch 1 vs 4, same scene, exposure, signal and quality; measure FPS, send EWMA and internal free memory. Keep changes only if they improve performance. Compare physical temperature using a contact probe, stable ambient temperature, and power with a USB meter. v0.3.0 measured 20.77 FPS on one board; the tests above are needed to establish whether further changes help.

## LED

`GET /api/led` returns current brightness and maximum. `POST /api/led` with integer percentage as body and `X-FastCam-Token` header sets brightness; 0 turns off. Default max 25%, timeout 60s. Token empty disables remote control and raw JPEG. LAN only, do not expose HTTP/RTSP publicly; HTTP token is not encrypted and RTSP has no authentication.

## Frigate and Home Assistant

Frigate/go2rtc should be the sole RTSP client. For example, transcode on Nimbus if necessary:

```yaml
go2rtc:
  streams:
    esp32_camera:
      - "ffmpeg:rtsp://192.168.4.45:554/live#video=h264"
```

Use `rtsp://127.0.0.1:8554/esp32_camera` in Frigate with `preset-rtsp-restream` and detect/record roles, 800x600 at 5 FPS for detection. Use Frigate integration for live viewing. Verify continuous recording before changing the other camera. Monitor /metrics via your existing scraper. Do not expose camera outside trusted network.

## Validation

Local host tests: `python tests/test_jpeg.py`, `python tests/test_rtsp.py`, `python tests/test_dma_patch.py` (Python Pillow, C compiler, FFmpeg). GitHub workflow only builds with ESP-IDF v5.4.2 (no full E2E). v0.3.0 cross-compiled and streamed on physical hardware; v0.4.0 hardware measurements are recorded above; v0.5.0 host timing regression and ESP32 compile are checked by the build workflow, with physical validation pending. Host RTSP regression: `python tests/test_rtsp.py --batch 8 --packed` and `python tests/test_rtsp.py --batch 8` test both batch implementations with short writes and EINTR. OTA, runtime configuration and thermal governor deferred until a stable build and safe rollback layout are verified.
