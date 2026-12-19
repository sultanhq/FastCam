# v0.8.21.16 experimental camera-aware adaptive feedback

Stage 0 of #30; qualification harness delivered in #31. This is an experimental firmware candidate, not a qualified standalone reference or an ESPHome release.

## Evidence from 19 December 2026

Same reported indoor lit scene near mesh, 18 dBm, UXGA 24 MHz / 15 FPS. On .14 RSSI was -53 dBm, and tested Wi-Fi counters had no events. The following are operator-pasted bounded measurements, not a complete matched qualification package.

| Firmware / mode | Decoded FPS | Mean JPEG kB | Stream EOF / VSYNC / SOI |
|---|---:|---:|---|
| .14 legacy adaptive, three-run median FPS | 14.117 | 71.0 | 2 / 1 / 2 summed |
| .15 adaptive, priority 100, startup seed off | 12.608 | 126.2 | 8 / 1 / 4 |
| .15 fixed Q18 | 14.137 | 62.3 | 0 / 0 / 3 |
| .15 fixed Q22 | 14.217 | 53.7 | 0 / 0 / 0 |

The .15 adaptive session's final estimated budget was 92,799 bytes and its cumulative peak was 210,733 bytes. The cumulative mean includes different compression settings, so it is not a direct measurement of the final window. The .15 Q10 capture-only phase also recorded three bad SOI events, independently of network streaming.

## Proposed policy changes

- For bandwidth-aware MJPEG with nonzero priority, read the existing six boot-lifetime driver fault counters once at a completed feedback window boundary if the driver hook exists. A change (including wrap) is evidence of a fault; buffer geometry is not a fault counter. Changes during setter settling are included in the next observation to avoid hiding them.
- Driver fault feedback takes priority over network pressure; compression increases by 2 points, or 3 for priority >=75, clamped to the existing user cap. The sensor write is still performed by the video owner after returning the framebuffer, with the same post-change settling interval and failure handling.
- Two consecutive network-pressure windows are still required. Window peak sizes distinguish severe pressure; at priority >=75, severe mean (>1.5x budget) or peak (>2x budget) pressure takes a 4-point rather than 2-point step. Ordinary pressure keeps the existing steps. No pressure due solely to camera starvation with no evidence of errors/write congestion.
- Recover by one point only after ten consecutive healthy windows, with peak within budget as well as mean headroom. Faults reset recovery. Priority zero, requested Q, user maximum, camera-only capture, snapshots, NVS, the legacy policy and single-client transport remain unchanged.
- New metrics: `fastcam_adaptive_camera_feedback` (active session had driver feedback available), `fastcam_adaptive_camera_fault_windows`, `fastcam_adaptive_camera_changes` (successful sensor writes caused by camera feedback), `fastcam_adaptive_window_peak_bytes` (last completed settled feedback window). Existing lifetime/session metrics still report actual errors; they are not suppressed to pass qualification.

These thresholds are proposed conservative heuristics, not measured safe frame-size limits. No fixed Q22 floor or permanent resolution downgrade. An integrity-triggered change can itself have transition costs; the observer only reacts after successful frame completions and does not retry failed captures or prevent every initial fault. Fixed-Q and capture-only Q10/Q8 errors may require separate driver/timing work. Unavailable driver feedback does not imply that the camera is error-free.

## Hardware next steps

Build an exact .16 image retaining 18 dBm, DVP14, bandwidth-aware adaptive policy and startup seed off, and run a bounded OTA trial with adaptive priority 100, max Q25, UXGA Q10, 24 MHz, 15 FPS (30 seconds, one capture). Confirm only after verifying real video and a satisfactory smoke test before expiry; otherwise roll back. Compare decoded FPS, JPEG sizes, camera fault windows, camera-driven quality changes, window peaks, and all original integrity counters. A single clean Q22 test does not qualify the new policy.

If clean, repeat the full fixed/adaptive standalone reference protocol in [qualification.md](qualification.md) with matched conditions and the same confirmed ELF. If fixed or capture-only modes still record integrity errors, diagnose those separately without loosening the acceptance gate. Do not adopt the ESPHome target until the complete matched performance, memory, integrity, service and OTA evidence passes.
