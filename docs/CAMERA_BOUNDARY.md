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
