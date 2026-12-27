# FastCam 0.9.2 for ESPHome

Experimental AI-Thinker ESP32-CAM with OV2640, 4 MB flash and working PSRAM. Use a spare board with USB serial recovery available. Keep the standalone camera in service. Installing ESPHome replaces the firmware and partition layout. Standalone preferences and OTA rollback do not carry over.

## Build without flashing

Use the full FastCam checkout, Git, Python 3.12 and internet access. Run from the repository root. The pins below match CI.

```sh
python3.12 -m venv ~/.venvs/fastcam-092
. ~/.venvs/fastcam-092/bin/activate
python -m pip install esphome==2026.12.2
umask 077
touch esphome/secrets.yaml
chmod 600 esphome/secrets.yaml
nano esphome/secrets.yaml
```

Set these four values privately. Generate the API key with `openssl rand -base64 32` and a separate OTA password with `openssl rand -hex 24`.

```yaml
wifi_ssid: "your network"
wifi_password: "your Wi-Fi password"
fastcam_api_key: "replace with the generated base64 key"
fastcam_ota_password: "replace with the generated OTA password"
```

```sh
esphome config esphome/fastcam.yaml &&
esphome compile esphome/fastcam.yaml &&
python tools/verify_esphome.py esphome/.esphome/build/fastcam-esp
```

Keep the build and images private. They contain credentials. The verifier checks the app descriptor and both OTA slot sizes and writes fastcam-esphome.json in the build directory. The component prepares esp32-camera v2.1.3 at a checked revision under fastcam/ in that directory. It checks stock source pins, applies the JPEG, integrity, DMA and lifecycle changes and records source hashes. Keep the adjacent engine/ and tools/ directories. Do not add esp32_camera or a second camera driver.

## First installation on a spare

1. Identify the USB serial port for that board and put it in download mode. Use `esphome upload esphome/fastcam.yaml --device /dev/ttyUSB0` only if that is the verified port. Return GPIO0 to normal boot and reset. Never feed this binary to the standalone uploader. Recovery to standalone requires the full standalone serial image and partition table.
2. In Home Assistant open Settings → Devices & services → ESPHome. Configure the discovered node or add its IP manually and supply the API encryption key. ESPHome owns networking, settings, API and subsequent OTA. Stop video before updating. OTA requests a stream shutdown asynchronously.
3. Give Frigate the sole upstream URL `http://<node-ip>:81/stream`. Use its restream for other viewers. This HTTP endpoint has no authentication or encryption. Limit access to trusted LAN clients. The native API exposes controls and diagnostics. It does not open a second video feed.
4. Changing a camera setting closes the current stream. Reconnect to apply it. Allow the ESPHome preferences write interval before rebooting. Higher JPEG Q means more compression. Priority zero selects fixed Q. The flash light is capped at 25% and switches off after ten seconds.

## Qualification still required

Match the standalone scene and network. Default UXGA uses 24 MHz, 15 fps, requested Q10, priority 100, cap 25, DVP14 and three buffers. ESPHome uses its own networking and task timing. Equivalent throughput remains unverified.

- With Frigate stopped, run one 30-minute FFmpeg decode in each lighting condition. Record frames per elapsed second, warnings, JPEG errors, DMA overflows, open failures and minimum observed free memory. Check native controls remain responsive.
- Test reconnect after disconnect, a second client, preference restoration, Wi-Fi loss and recovery. Verify the flash turns off. Check a subsequent native OTA and serial recovery on the spare.
- Repeat with Frigate alone. Check restream continuity and compare the results with standalone before migrating any installed board. Standalone quality_matrix.py requires its HTTP API and cannot target this node.

## Device Builder 2026.12.2

Copy fastcam.yaml into a new empty node. Use framework type `esp-idf` and version `5.4.3` under esp32.framework. Replace the local external_components block with the following for this experimental branch.

```yaml
external_components:
  - source:
      type: git
      url: https://github.com/sultanhq/FastCam
      ref: feature/v0.9.2-esphome
    components: [fastcam]
    refresh: 0s
```

Use the dashboard secrets editor for the four values above. Validate, then select Install → Manual download to build without flashing. During testing use a full tested commit SHA in place of the branch to pin the driver and adapter. The zero refresh interval checks for updates on every validation while following the branch. Restore a longer interval once pinned.

### Recovering the first 0.9.2 build

The early c1ada5a3 build can abort during setup when the MJPEG server opens a socket before ESPHome initialises lwIP. Use a revision containing the late setup fix. Leave FastCam's setup priority at its default. The native API and stream are unavailable in safe mode. After compiling the corrected configuration, install wirelessly while the board is online in safe mode, or use the factory image over USB. Check that the API remains up beyond the safe-mode boot window before starting a single video client.

### Diagnosing a connection with no video

Close all viewers and stop Frigate before this check. The HTTP server handles one request at a time. A second socket accommodates idle preconnections, and the server can discard idle sessions when full. A long-running stream still occupies the only worker, so the health endpoint can wait until it ends.

Run these commands on the LAN. Replace the hostname with the board IP if necessary.

```sh
curl -fsS --max-time 5 http://fastcam-esp.local:81/health
curl -sS --max-time 20 -D - -o /dev/null -w 'Received %{size_download} bytes\n' http://fastcam-esp.local:81/stream
sleep 3
curl -fsS --max-time 5 http://fastcam-esp.local:81/health
```

The stream normally times out with bytes received. Compare the two health samples. The counters start at boot. A GET reaching the stream handler increments requests. Successful camera claims increment opened. Failed claims increment open_errors. Only fully written frames increment frames. Rejected counts missing or invalid frame buffers. The health request itself leaves the camera idle.
