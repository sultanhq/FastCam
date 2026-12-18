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

## v0.8.21.10 hardware outcome (2026-12-17/18)

Same-version stock versus lifecycle reconnect test (10 x 10 s, one
still-capture per round): 20/20/20 claims/opens/releases in both builds,
zero lifecycle and allocation errors; 19 repeated GPIO ISR install errors
and 19 GPIO0 LEDC warnings in stock, none in the enabled serial log.
Median decoded FPS 12.514 -> 12.552; minimum contiguous DMA headroom
46 -> 42 KiB. JPEG sizes differ, so no FPS improvement is established.

An overnight Wi-Fi update coincided with a poor 3 x 600 s result
(0.533 median FPS, weak Wi-Fi flags); a camera restart restored 14.508
FPS in a 60 s check. The subsequent 3 x 600 s run completed with
14.815/14.876/14.892 min/median/max decoded FPS, versus historical
NewReno/Timer50 median 14.880. No decoder warnings, capture failures,
allocation failures or lifecycle errors (8/8/8 boot claims/opens/releases,
including the preceding short test). Minimum lifetime/sampled heap
38,859/54,543 bytes; DMA largest minimum 43,008 bytes; video/control
stack minimum 3,048/2,200 bytes. One release temporarily showed 151,823
bytes, subsequent releases recovered to ~182 KB; not proof of a leak fix.
The weak-Wi-Fi run is retained but not a controlled regression test.
Retain lifecycle as preferred **experimental** reference, not a generic
production default. Daylight and deliberate failure injection remain open.

The stable long run still showed 17 EOF, 6 VSYNC, 71 bad SOI, 2 missing
EOI events, and 34 successful writes above 100 ms (32 in one window,
peak 235.376 ms). Four capture waits over 100 ms in the first window
coincided with ordinary writes. Capture and delivery stalls are distinct
observations, not proof of a specific scheduling or PSRAM root cause.
Raw result: V082110-LIFECYCLE-ON-LONG-RETEST-20261218T080754172986Z.

## v0.8.21.11 — JPEG rejection and DMA contention

### Instrumentation, not a data-path change

Retain the validated experimental NewReno/Timer50, Q14 startup, TX16,
SND32120, BA12, TCP/IP core1 priority18, DMA56/block8, JPEG200%,
and lifecycle fixes. Default firmware and default diagnostics behaviour
remain unchanged. Use the existing source-pinned camera patch tool:

- `--no-contention`: reference error counters and sampled task backlog.
- `--contention`: existing sampled enqueue-to-dequeue and copy timing.
- `--integrity`: existing contention timing plus task-context JPEG
  rejection diagnostics and frame-flow counters.
- With no mode argument, preserve the applied mode. Explicit selection
  switches between modes; `--check` verifies them. `--undo` removes all
  camera diagnostics. Revert lifecycle **first** before using these
  commands and reapply lifecycle **last**. `--integrity --check` must
  be run before applying lifecycle or after temporarily reversing it.

The integrity layer records 11 unsigned 32-bit session statistics from
existing driver decisions (44 bytes of static counters, no new frame
buffer, JPEG scan, ISR hook, raw pixel capture or per-event logging):

- SOI absent (existing search found no marker) versus shifted (positive
  offset); maximum observed positive offset in bytes.
- Rejection age peak and count above 1 ms, measured from the existing
  EOF enqueue timestamp **at the rejection site**. This includes
  queue wait, copy, marker scan, and preemption; it is not dequeue
  latency. Pending peak is the queue occupancy sampled at rejection,
  not the occupancy when the ISR ran.
- EOI rejection count and min/max assembled buffer length before
  trimming; these are not valid decoded JPEG lengths.
- VSYNC in read-buffer state without a completed EOF block (original
  ESP32 JPEG path) and successful old-frame queue evictions.
  Either can be a normal consequence of short JPEGs or consumer
  pacing; neither is a corruption counter.

As with the existing timing instrumentation, the counter lock, ISR
timestamp and larger queue items can perturb scheduling. No additional
ISR timing is introduced by the integrity layer itself. All new metrics
are session snapshots, reset with the camera task and possibly including
warmup/teardown. Zero min/max with no corresponding observations is
not evidence of zero-byte corruption. Queue and copy peaks from the
existing contention instrumentation are sampled every 32 dequeue
events, not exact maxima. Copy elapsed time includes preemption and
does not isolate PSRAM bandwidth. Missing/shifted markers are driver
rejections, not proof of corrupt JPEG entropy; FFmpeg warnings are
useful but not comprehensive integrity validation.

`/metrics` identifies the optional layer with
`fastcam_jpeg_integrity_config`. The host report reads both ordinary
matrix runs and extended capture-only JSON, distinguishing timed
capture-window error deltas from whole-session samples. No raw video
or credentials are retained.

### Hardware test protocol (pending)

Keep Frigate and all other viewers stopped, LED0, same scene, Wi-Fi AP
and stable RSSI. Begin with the **same-version** no-contention control,
then enable only `--integrity`. Reflash each variant with the same
network and camera settings. Record the build mode, camera lifecycle
counters, AP/RSSI and workload sizes.

For each variant, first run one fixed Q16 extended capture-only window
(120 s), inspect diagnostics, and repeat twice if healthy. Then run
3 x 120 s UXGA Q10 / 24 MHz / 15 FPS MJPEG with the existing adaptive
Q14 startup policy. Replace MODE with OFF or ON in the example labels:

```sh
FASTCAM_TOKEN=1 python3 tools/capture_only.py CAMERA --label V082111-MODE-CAPTURE --seconds 120 --quality 16 --xclk 24 --fps 15 --stop-on-low-heap
FASTCAM_TOKEN=1 python3 tools/quality_matrix.py CAMERA --label V082111-MODE-MJPEG --preset integrity --repeat 3 --seconds 120 --captures 1 --stop-on-low-heap
python3 tools/quality_report.py benchmark-results/<capture-only-result.json>
python3 tools/quality_report.py benchmark-results/<matrix-directory>
```

The guard operates after a saved window, not during capture. Do not
poll the camera during capture-only timing. Keep the firmware's
existing safeguards. Compare same-workload OFF/ON to quantify
instrumentation overhead, then capture-only versus MJPEG by error
rates, sampled queue processing/wait, copy timings, JPEG size, CPU,
heap and stack. Capture-only is fixed and unpaced, whereas MJPEG is
paced and adaptive; the two are not a controlled PSRAM-only A/B.
If confounded by payload or quality changes, defer any root-cause
claim and run a separate explicitly fixed-quality comparison before
changing the driver. Use the intermediate `--contention` variant if
necessary to separate measurement overhead.

Proceed to 600 s windows only if matched short windows maintain
acceptable FPS and JPEG size, no decoder or lifecycle errors, no
allocation failures, lifetime/sampled/contiguous DMA headroom
>=24/48/40 KiB and video/control stack margin >=2048/1536 bytes.
Reject weak Wi-Fi, AP-change, reboot, incomplete or otherwise
confounded runs as controlled comparisons. For rollback, undo lifecycle
first, select `--no-contention`, then reapply lifecycle last and rebuild.
Before fullclean or reconfigure, reverse lifecycle, diagnostics, JPEG
and DMA patches in that order; a disposable SDK container must be
writable for NewReno but do not leave root-owned project files.
Do not tune DMA geometry, JPEG buffer size, CPU affinities, priorities
or TCP settings in this diagnostic phase.

Host tests verify the exact pinned source transformations, reversibility
with the other patches, counter arithmetic and report behavior. Firmware
CI separately compiles the existing lifecycle reference and the new
integrity variant. No v0.8.21.11 hardware results yet.
