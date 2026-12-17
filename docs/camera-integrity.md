# v0.8.21.10 camera integrity — lifecycle first

## Evidence and scope

On v0.8.21.9 NewReno/Timer25, three 600 s dark UXGA sessions completed
with median 14.854 FPS, zero decoder warnings and no stream capture
failure. One pre-stream still capture returned HTTP 503 ("Camera
initialization failed: ERROR"). Earlier serial logs showed repeated GPIO
ISR service already installed and LEDC GPIO0 reservation warnings. These
messages alone do not establish the cause of the HTTP 503. The Timer25
trial had 49 EOF, 6 VSYNC and 92 SOI events; workload differs from the
historical Timer50 reference. Do not conflate those with JPEG corruption.

Inspect exact esp32-camera v2.1.3 source:
- target/esp32/ll_cam.c (414c7959): GPIO service installed each claim,
  handler registration return ignored; VSYNC is configured before event
  queue allocation. IDF 5.4.2 gpio_isr_handler_add enables the pin.
- driver/cam_hal.c (768d93ae): ignores ll_cam_set_pin and xTaskCreate
  returns; failed low-level configuration frees the camera object without
  removing its handler.
- driver/esp_camera.c (6fb7a980): ignores camera_enable_out_clock result.
- target/xclk.c (b8ae9af0): ledc_stop doesn't revoke GPIO reservation;
  IDF 5.4.2 gpio_reset_pin revokes it. GPIO0 is the reserved camera XCLK,
  not GPIO4 flash LED.

Opt-in source-pinned lifecycle patch addresses these specific paths:
reuse the shared GPIO ISR service (never uninstall it), disable VSYNC
before registration and leave it disabled until normal cam_start,
propagate GPIO/clock and camera task creation errors, remove the VSYNC
handler on low-level configuration failure, release owned XCLK GPIO
after stopping LEDC. No changes to DMA geometry, filter, JPEG buffer,
task priorities, sensor settings, startup warmup or network algorithms.
Driver remains single-owner. GPIO0 is a strapping pin; verify idle and
reset behavior on hardware. This is not a comprehensive teardown/ISR
cross-core synchronization redesign; runtime and failure-path validation
are required. No automatic retry or silent masking of initialisation errors.

Application diagnostics available in /api/network camera_lifecycle:
boot counters for claims, opened, released, driver-init errors, XCLK
validation errors, sensor identity errors, sensor configuration errors,
warmup errors, deinit errors and last open error (ESP error integer).
Driver probe and clock failures are counted in driver_init_errors;
XCLK errors is the application's post-init frequency validation.
Counters are independent atomic snapshots, not a transaction. Do not
interpret an in-progress claim as a leak. A success does not clear the
last recorded failure. These counters work with or without driver patch.
No per-frame hot-path instrumentation.

## Build/rollback

Retain NewReno, Timer50, TX16, prio18, Q14, DMA56/block8, JPEG200%,
no-contention diagnostics. The lifecycle patch is separate and reversible.
Always undo lifecycle FIRST if already applied, before undoing or
changing existing DMA/JPEG/diagnostics patches or reconfiguring.
On fresh managed component, apply existing patches in normal order,
then `python tools/camera_lifecycle.py lifecycle` last.
Use `check-lifecycle` before and after build; it verifies exact upstream
hashes after normalizing the supported other patches. To run the old
DMA/JPEG/diagnostic check commands, undo lifecycle first (they do not
know about its changes); the dedicated workflow verifies all patches
by checking lifecycle then reversing it and checking the underlying
patches. Never build using partial/mixed states. To rollback use
`python tools/camera_lifecycle.py stock` and a clean rebuild.
No new patch to lwIP. Do not combine with the packed DMA experiment.
Host tests verify transformations, not real hardware error paths.

## Hardware acceptance

1. Compare same-version unpatched vs patched lifecycle builds, with
   all networking and camera parameters matched. Record network API
   before/after and serial logs; avoid other clients and LED changes.
2. Repeated short snapshot and stream reconnect cycles, alternating
   control/video endpoints. Track HTTP failures without hiding retries,
   boot lifetime counters, min heap/DMA, released heap, serial warnings.
   Verify no stuck busy, no watchdog/reset, flash LED remains off, no
   new alloc failures and no repeated XCLK reservation/ISR install warning.
3. Sustained capture-only and MJPEG at UXGA Q10, 24 MHz, 15 FPS with
   same scene. Compare EOF/VSYNC/SOI/EOI, decoder warnings and FPS, CPU,
   heap and stack. Avoid attributing changes to lifecycle absent matched
   workloads. Test daylight separately before promoting.
4. DMA backlog, task contention, JPEG structure and corruption are next
   investigations; do not tune buffer sizes or scheduling in this phase.

No on-device test has been run for this change.
