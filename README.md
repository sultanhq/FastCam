# FastCam v0.3.0 (experimental)

Native RTSP/JPEG firmware for the original AI-Thinker ESP32-CAM (ESP32-S, OV2640). No cloud, Home Assistant dependency or overclocking. One RTSP consumer; use Frigate/go2rtc to restream to other clients. JPEG over RTP/TCP, not H.264. The baseline v0.2.0 reached 18.73 FPS at SVGA on real hardware. This revision is not yet hardware-validated.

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
- Compare batch 1 vs 4, same scene, exposure, signal and quality; measure FPS, send EWMA and internal free memory. Keep changes only if they improve performance. Compare physical temperature using a contact probe, stable ambient temperature, and power with a USB meter. No measured v0.3.0 gain yet.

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

Local host tests: `python tests/test_jpeg.py`, `python tests/test_rtsp.py`, `python tests/test_dma_patch.py` (Python Pillow, C compiler, FFmpeg). GitHub workflow only builds with ESP-IDF v5.4.2 (no full E2E). Cross-compile and physical validation of v0.3.0 pending. OTA, runtime configuration and thermal governor deferred until a stable build and safe rollback layout are verified.
