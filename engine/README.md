# FastCam camera engine 0.9.2

Build camera_engine.c once as C with the engine directory on the include path and the existing ESP-IDF camera driver and sdkconfig. The public camera_engine.h supports C and C++ callers. The current hardware profile is AI-Thinker ESP32-CAM with OV2640. The standalone main component registers this source. The [ESPHome adapter](../esphome/README.md) stages the same C source in its own build and compiles it once through engine_bridge.c.

## Session contract

1. Call fc_engine_idle at board startup before any camera clients. Call fc_engine_claim from a task with a settings snapshot callback. Only the successful gate owner invokes the callback. Copy the complete settings and record any adapter generation under the same settings lock. Release the lock before returning. The engine validates the snapshot before indexing the resolution table. Keep this storage private and unchanged throughout the session.
2. On failure the caller owns nothing. On success, use the returned initial compression setting for the adaptive controller. Only the owner may borrow the sensor or frames. Return each buffer once, including after a rejected JPEG or a failed write. Retain the patched driver checks and the stream's fc_jpeg_framed guard.
3. Call fc_engine_close once after returning all frames. Finish transport cleanup and publish session metrics, then call fc_engine_finish once. This split keeps OTA, idle Wi-Fi checks, benchmarks and other clients excluded through the final trailer. The standalone services share the same atomic flag. Do not release the gate on a rejected claim.
4. Read fc_engine_stats for lifecycle and quantisation counters. Counters are atomic individually and may advance during a read. For per-session measurements, use the capture trace and compare counter deltas.

The settings layout, MJPEG framing and write helpers, compression controller, deadline calculations and OV2640 timing live here. Headers in main forward to these sources for compatibility. The HTTP stream loop, socket pressure handling, task scheduling, NVS, OTA, Wi-Fi, LED and discovery belong to each adapter. ESPHome uses a private copy of the patched driver.

## Verification

Run python3 tests/test_camera_lifecycle.py for host tests including stock and deferred sessions and a C++ header check. Build the ESP-IDF matrix as well, since the host double does not model physical sensor timing.

For a hardware comparison keep the configured UXGA 24 MHz, 15 fps, Q10, adaptive priority 100 and cap 25, DVP14 profile and single upstream client. Confirm the trial before the soak. Verify a second client is rejected, that snapshot and benchmark requests work after stream shutdown, and that preferences survive a reboot. Record initial and final counters, decoded frames over wall time, memory and stack minima, disconnects, and any driver faults. The 0.9.0 reference delivered 27,094 frames over 1,819 seconds on the device. Its separate FFmpeg process could not open the occupied endpoint, so there is no matching client decode baseline.
