# v0.8.21.23 — frame-boundary experiment

Controlled v22 Q8 UXGA sessions: 12/12 completed. No init errors across 13
camera claims; zero allocation failures. At 24 MHz lights-on, 69 missing EOI
events occurred during warmup and 18 missing SOI in timed capture; at 20 MHz,
20 warmup EOI and one timed SOI. Dark: zero EOI, 39 SOI + 3 EOF overflows at
24 MHz, one SOI at 20 MHz. Rejected EOI lengths were much shorter than valid
frames, with no pending DMA at sampled rejection. SOI samples were missing
the marker on the first EOF with usually 13–14 us sender-to-dequeue time.

The v23 experiment preserves v22's sensor cache, deferred capture and task
recovery fixes and its 56 KiB / 8 KiB DMA geometry, 200% JPEG capacity,
DVP14, clocks, network and quality settings. It does not change sensor
register programming or attempt to reconstruct missing JPEG markers.

## Diagnostic contract

The pinned lifecycle source patch adds boundary correlation only when
`--integrity-events` is selected (the preferred deploy profile).
Each event carries the generation sampled at entry to the event sender.
The generation advances before a new DMA arm. A queued EOF/VSYNC from a
different generation while a frame is active is counted and that partial
frame is aborted using the existing recovery path; it is never copied or
published. This proves a stale *software event* only, not physical edge
provenance: an old peripheral interrupt first serviced after the generation
changed can still be indistinguishable from a new interrupt.

`fastcam_dma_boundary_config=1` identifies the linked experiment.
`fastcam_dma_stale_boundary_events_total` is a boot-lifetime counter and is
included in benchmark integrity flags and fault rates. Do not subtract
SOI/EOI errors to estimate it. Other boundary groups are session-local,
reset together with existing integrity diagnostics. Each records up to
four samples, separately for SOI, EOI, stale, marker-valid good reference,
and overflow recovery. Good total is deliberately capped at four samples,
not a frame counter. Overflow timestamps and pending-event count describe
task observation just before resync, not ISR overflow time.

For each sample:
- generation, observed generation (event sender generation; EOI/good use
  the completed frame generation)
- flags: bit 0 = valid arm metadata, bit 1 = first EOF observed, bit 2 =
  ending VSYNC observed, bit 3 = stale VSYNC (otherwise stale EOF)
- VSYNC-to-arm, arm duration, arm-to-first-EOF, VSYNC-to-VSYNC span,
  end queue wait (microseconds, unsigned wrap-safe short deltas)
- completed EOF blocks before final copy for completed frames; includes
  the rejected first block for SOI; length is assembled pre-trim bytes
- event time and starting VSYNC sender time (low 32 bits of microseconds),
  pending DMA events at the record site.

Unset flags mean unsupported/missing observations, not zero measured time.
The task copies metadata into a bounded slot corresponding to a framebuffer
before queue publication; the consumer reads it before returning the frame.
Frames outside the diagnostic slot capacity are explicitly marked unavailable.
No addresses, pixel data or extra sensor bus operations are exported.

The first good samples provide a local timing reference. Compare EOI samples
against good samples of the same claim: short spans or old generation suggest
boundary errors; full spans with very few complete EOFs suggest sensor output
or DMA transfer issues, not proof of either. Compare existing rejection prefix
and overflow records as well. These are software timings, not oscilloscope
measurements. Added event metadata and time reads have a small but measurable
cost; actual frame rates and minimum memory/stack remain acceptance gates.

## Validation

Use the existing verified OTA procedure. Check `fastcam_dma_boundary_config 1`
and existing diagnostics after OTA, strict FFmpeg smoke test and explicit
confirmation. Stop every video client before benchmark. Repeat controlled
lit/dark UXGA Q8 3 x 60s per mode with fixed quality/adaptive priority zero.
Inspect all capture session metrics and exact firmware identity, compare
boundary samples and old error totals (new stale events are separate). Run
single-client streaming and decode tests only after the capture-only
comparison. No qualification or physical fix claim from source tests alone.

## v0.8.21.24 — shorten the DMA restart critical path

The v23 controlled Q8 UXGA 3 x 60 s per mode lit/dark evidence completed
12/12 sessions. At 24 MHz: lit 4 SOI, 52 EOI, 0 stale; dark 33 SOI, 16 EOI,
1 VSYNC overflow, 2 stale (14.980 and 14.764 capture FPS). At 20 MHz both
lighting runs were fault-free (12.507 FPS). 67 of 68 EOI rejects were in
warmup. Sampled dark SOI failures armed 2308–2387 us after sender VSYNC;
good references armed at 60–736 us, with first EOF 2095–2767 us after arm
versus 712–876 us for SOI failures. These observations support late arming,
but do not prove physical sensor timing. Short sampled EOI rejects had
normal ~66.7 ms VSYNC spans, no pending DMA and ~10–14 KiB assembled bytes
versus ~210–220 KiB good frames in that session.

The previous task path stopped DMA, unpacked the final DMA block directly
to PSRAM, then published the frame and potentially evicted another queued
frame, before arming. v24 detaches the last 8 KiB raw block into a 2 KiB
internal static JPEG tail (same unpack filter), freezes metadata and arms
a different free framebuffer before copying the detached bytes to old PSRAM
and publishing. If no other slot is free, the existing queue eviction and
post-publication restart are retained. Other DMA geometry uses the old direct
copy; no ring/block/framebuffer count, clocks, JPEG Q, DVP, network, pacing
or sensor register changes. The camera task remains the sole owner of the
ring and publication. Stop/reset/recovery and strict SOI/EOI validation stay
in place; pending recovery before a new successful arm prevents publication.
EOF latched during peripheral reset is cleared while RX is still stopped
before unmasking, to reduce the chance of an obsolete hardware interrupt.

The final tail scratch consumes 2048 B of internal BSS, with a small
additional diagnostic footprint. The PSRAM transfer now occurs during the
next frame; check first-EOF queue latency/overflow and memory floor for
regressions. The change cannot eliminate scheduler/ISR delay or earlier
EOF-copy stalls by itself. No ISR affinity, task priorities or clock changes.

New metrics:
- `fastcam_dma_arm_config=1`; per-claim `fastcam_dma_arm_samples` and six
  mutually exclusive buckets (<=250, 250–500, 500–1000, 1000–2000, 2000–3000,
  >3000 us). Upper endpoints included in preceding buckets.
- Peaks: sender to arm, sender to dequeue, dequeue to recovery-lock attempt,
  lock wait, actual arm call and final tail copy. Individual maxima are not
  necessarily from the same frame. Timings start before the ISR recovery mux
  (v23 sampled inside it); actual physical edge timing is still unknown.
- Early/fallback/no-restart path counts; idle starts count in histogram
  but not these path counts. Diagnostic snapshots reset each claim.
- Boundary records add field 14, last EOF to ending VSYNC in microseconds
  (valid when both EOF and ending VSYNC flags are set). Compare with frame
  size/EOF blocks to distinguish a long period without data from earlier
  termination; neither proves sensor vs peripheral causality.

Warmup now requires CONFIG_FC_BUFFERS consecutive accepted frames with
no observed six driver-counter or stale-counter changes during each get,
bounded to 2 * CONFIG_FC_BUFFERS + 3 attempts and a six-second deadline for
starting further gets (a get retains its existing four-second timeout).
This avoids proceeding immediately after a fault burst; it does NOT hide
rejected frames, relax JPEG validation, or establish that warmup corruption
is solved. No sensor register speculation. Phase summaries report startup,
timed, and post-timed faults separately, including timed faults/1000 frames.
Stale generation events remain counted separately and qualification still
fails for ANY positive integrity counter including warmup.

Compare v24 lit/dark against v23 with exactly the same settings, scene and
BSSID. Require arm config and histogram consistency, zero faults including
warmup, sustained 15 FPS target at 24 MHz with no memory/stack regression.
If EOI persists, inspect last-EOF gaps and rejected sizes; if SOI persists,
use the split delay peaks to choose whether to investigate task scheduling,
DMA copy or recovery locking. Do not infer root cause from host tests.

## v0.8.21.25 — distinguish initialization, EOF cessation and late rearm

Controlled v24 Q8 UXGA evidence (23 December): 11/12 timed sessions completed.
The lit 24 MHz mode captured 900 frames per 60.013 s, with zero driver or
stale faults; both 20 MHz modes completed 3/3 at 12.507 FPS, zero faults.
The dark 24 MHz mode had an initial HTTP 503, error 0x20002 (the pinned
camera driver's frame-size programming error); a subsequent session ended
after 14.333 s / 108 frames with 104 missing EOI, two SOI and one timeout.
Two later 60.013 s sessions returned 892 and 889 frames, eight and ten SOI
respectively; the last included one stale EOF. The first three returned
phase traces cannot account for the failed HTTP claim. Do not treat the
median of those three FPS values as a successful three-session test.

Dark SOI samples armed ~2.1–2.6 ms after sender VSYNC, and first EOF
~0.4–0.7 ms after arm (good reference ~2.5–2.7 ms). Of 2027 arm samples,
33 exceeded 2 ms; sender-to-dequeue peak 2547 us, lock wait peak 9 us.
The 104 EOI failures are a separate signature: sampled frames had normal
~66.3 ms VSYNC span, ~59 ms between last EOF and ending VSYNC, 11–12
completed blocks and ~24–26 KiB assembled, versus ~234 KiB good JPEGs.
No sampled pending event backlog; this is evidence of premature EOF
cessation, not proof of sensor versus I2S/DMA fault. One stale EOF sender
timestamp preceded the replacement arm; it must not drive that ring.

Changes (all existing profile values unchanged):

* Retry only the exact frame-size init error, once, after the pinned
  driver's failed-init teardown and 100 ms PWDN assertion. Full init is
  repeated, not a partially failed SCCB sequence. SCCB failures log bank,
  register/table index and return code and invalidate the bank cache.
  Every error remains a boot-lifetime fault even after a successful retry.
* Use the pinned packed JPEG copy path for aligned destination stores,
  with unaligned and remainder fallback. This is an experimental software
  throughput change to reduce camera-task copy pressure; no instruction
  scheduling or measured latency improvement is assumed.
* Serialize the DMA ISR register observation with task stop/rearm/recovery;
  stamp its generation before reading/clearing status. Count all stale
  events. Only a mismatched-generation EOF with a wrap-safe sender timestamp
  strictly before current arm can be discarded without aborting the
  replacement; ambiguous EOF and stale VSYNC still abort. No old event
  advances the new DMA ring.
* Recheck recovery after successful early rearm and after the staged-tail
  copy; release old unpublished slot and abort replacement if pending.
  Preserve old metadata and guard against queue publication of a candidate
  already known to require recovery.
* For unusually long EOF gaps, snapshot raw/enabled interrupt status and
  RX-running before stop (flag bit 4), then inspect at most four descriptors
  from the final DMA block before rearm. The first sampled EOI rejection
  retains the old generation, span, final gap, length, blocks, pending and
  arm delay, plus descriptor counts. Descriptors may retain older contents;
  neither register snapshots nor descriptor fields prove sensor output.
* Three consecutive consumer-rejected EOI frames with a last-EOF gap
  >20 ms and >half the frame span request a producer-owned queue/ring
  resync on the next VSYNC. Maximum three requests per claim. A valid EOI
  resets the consecutive rejection streak, and a new claim resets the
  local evidence. No forced EOI insertion, shorter marker scan, dropped
  fault counters or new hardware clock/sensor register values.
* Timed benchmark records every HTTP attempt separately, attributes failed
  claims only via boot-lifetime counter deltas, distinguishes returned
  incomplete sessions from complete sessions and excludes partial sessions
  from the reported capture FPS median. A recovered init failure is still
  an integrity failure in both the matrix and standalone qualification.

New metrics: `fastcam_camera_driver_init_errors_total`,
`fastcam_camera_framesize_retries_total`,
`fastcam_camera_framesize_retry_ok_total`,
`fastcam_camera_last_driver_init_error` (retains most recent failure);
`fastcam_dma_v25_config` and per-claim `fastcam_dma_v25_*` gauges,
including long EOI, resync requested/applied, stale pre-arm EOF,
late VSYNC (>2 ms sender-to-arm), snapshot count and first snapshot fields.
These are software observations, not a logic-analyzer trace. The v24
boundary and arm metric ABI remains intact. A positive stale/init/marker
fault is still a qualification failure.

Physical gate: repeat the same fixed Q8 lit and dark 24/20 MHz captures
3 x 60 s, with identical camera position, BSSID, room scene and LED setting.
Require all 12 windows complete, no init retries/errors, no driver or stale
faults across all phases, no allocation failures or stack/heap regressions,
and maintained capture rates. Repeat if clean; then single-client 60 s
streaming with strict decoding and longer soak/standalone qualification.
If the 24 MHz dark mode still fails, preserve all per-session JSON and serial
SCCB logs (if accessible), compare sensor/DMA observations, and instrument
physical HREF/PCLK/VSYNC if necessary. Do not merge on host tests alone;
ESPHome extraction stays deferred until standalone qualification.
