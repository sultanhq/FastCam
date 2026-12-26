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

## v0.8.21.26 — standalone qualification candidate

Based on merged PR #41 (v25, 0d8171a5), main 8ea9b098. v25 capture-only
was substantially improved (18 completed controlled sessions, one SOI,
no missing EOI); streaming remains the blocker. Five-minute Q8 lit
24/20 MHz runs decoded 9.804/11.035 FPS with 160/63 EOF overflows.
Q16 dark 24/20 MHz decoded 13.047/11.888 with 110/0 EOF overflows.
Q16 lit 24/20 MHz decoded 14.822/11.897 with 7/0 EOF overflows,
5/1 SOI and 11/1 stale events; neither FFmpeg log contained warnings.
At Q16 lit 24 MHz the arm peak was 6981 us and sender/dequeue peak
6864 us; capture-only arm peak was 864 us. This is evidence of a
stream-load interaction, not proof that Wi-Fi throughput or a particular
scheduler lock is the root cause. Boot low-water as low as 10691 B
on Q16 dark; the Q16 lit boot floor was 22395 B. These are cumulative
per-region minima, not simultaneous or session-local free heap.

Changes, without changing clocks, FPS, requested JPEG Q, DVP14,
56 KiB/8 KiB ring, framebuffer count/size, TCP window, Wi-Fi TX/BA,
task priorities or flash/PSRAM configuration:

* Keep the generation mux from hardware IRQ read/clear through enqueue;
  at observed VSYNC stop RX/link before submitting the close, flush any
  latched EOF before the VSYNC, and retain pre-stop registers in the
  queued event. The producer still owns arm, copy, publication and recovery.
  This prevents an old IRQ snapshot from being delivered after a new arm
  and narrows the time during which the next sensor frame could overwrite
  the stopped frame's tail. No GPIO ISR service relocation; the ESP-IDF
  GPIO installation internally uses IPC. Allocate only the I2S EOF IRQ on
  the configured camera core via existing SDK IPC, without a new task.
* The classic ESP32 IRQ checks ring-relative I2S IN_EOF_DES_ADDR against
  the expected last descriptor of each block and refuses skipped or
  repeated completion identities. Reserve one block for the DMA writer,
  counting the copy in progress as outstanding until the task finishes;
  any mismatch/backlog forces existing recovery and increments the legacy
  EOF counter. The pinned IDF 5.4.2 I2S structure exposes the address as
  uint32_t. Correct hardware address/descriptor correspondence and IRQ
  timing must be proven by the first physical trial; no bypass on mismatch.
* Drop a full-buffer tail rather than publish a truncated candidate.
  Non-PSRAM OV2640 JPEG consumer validates baseline frame dimensions,
  length-delimited markers and scan structure (including FF00 and ordered
  restart markers), selecting the first genuine EOI rather than the last
  stale one in a padded block. No new frame buffer or full IDCT/Huffman
  decode, so legal entropy corruption remains possible; FFmpeg and
  controlled visual/service evidence are still required.
* Quiesce IRQs and require task shutdown acknowledgement before deallocating
  queue/ring/framebuffers. A timeout is an error, not permission to free
  still-owned memory. Longer bounded PWDN/wake dwell and deferred OV2640
  sensor programming before DMA/task allocation reduce startup concurrency
  and failure-path allocation churn; the exact 0x20002 retry is retained
  and still counted. The underlying SCCB/NACK cause is not yet proven.
* Direct-stream writes use bounded 16 KiB segments (4 KiB under measured
  live heap pressure) and a bounded 50 ms drain wait below 32 KiB, closing
  rather than replaying a partial multipart frame if live free remains
  under 16 KiB. TCP/BA allocation configuration is unchanged; this guard
  cannot guarantee against transient allocations inside a socket write.
  Measure throughput and memory impact. Hold exclusive camera ownership
  until session teardown and final heap/stack counters are frozen.
* New lifetime descriptor/ring/structure rejection counters are required
  for v26 qualification; they overlap legacy EOF/EOI counters and must
  not be summed as independent corrupt-frame counts. Stream-local ID,
  elapsed time, end reason and TX heap guard counters distinguish a
  runner-correlated terminal write (reason 2) from other failures
  (reason 3) or pressure termination (reason 4). A matching window and
  SIGINT are correlation, not proof of TCP causality.
  Align matrix stop guard with existing 16 KiB qualification floor,
  including fine sampled stream minimum and TX guard termination.

First gate: trial OTA, real video and successful short FFmpeg decode,
zero descriptor/ring/structure rejects and allocation failures, ready
and comfortable heap/stack. Confirm explicitly only if clean. Run Q8 and
Q16 at both clocks, lights off then on, three 60-second capture windows
and 300 seconds streaming per case with fixed Q and stable scene/BSSID.
All sessions must complete, zero driver/init/retry/stale/structure faults,
zero decoder warnings, 16 KiB boot/fine/live heap and existing stack
thresholds; only a runner-correlated final write is permissible.
Require at least 95% of the matched capture and decoded FPS baseline
without accepting a previously corrupt baseline as qualified; assess
throughput limits of high-Q JPEG independently. Then repeat stability,
adaptive priority sweeps, Frigate soak and settings/OTA recovery evidence
under Epic #30. Do not extract ESPHome or merge before validation.

## v0.8.21.27 corrective experiment

In the v26 Q8 dark run the 24 MHz stream received HTTP 503 before the
session ID advanced. All 53 structural rejects had prolonged EOF silence.
The first snapshot had five full blocks, a 62.18 ms gap in a 66.68 ms
frame and 94 us to arm. At 20 MHz the capture phase was clean. Streaming
recorded 115 ring guard trips counted within the 115 EOF errors, 15
structural rejects, one VSYNC overflow and no TX heap stops. Do not add
the detailed counters to the aggregate counts. The saved snapshots do
not distinguish a sensor stall from a peripheral or interrupt failure.

* Use the original init caller for EOF interrupt allocation. Keep the
  serialized EOF/VSYNC publication and physical stop at the frame edge.
  While RX is stopped after reset, restore the DMA descriptor metadata
  before starting the same ring. Keep address and capacity checks.
* During MJPEG warmup only, six consecutive long-gap rejects return the
  rejected buffer and end that get early. After successful teardown the
  owner may reopen once at the same settings. A failed reopen returns
  an error. Capture benchmarks keep their original, independent phase
  traces. Every failed warmup and recovery remains a qualification fault.
* With a pending event, detach an 8 KiB DMA block into the producer's
  existing 2 KiB packed tail scratch. Release the slot after reading it,
  before writing detached bytes to PSRAM. Under two or more outstanding
  blocks cap new direct payload writes at 4 KiB until pressure falls.
  Detach and throttle counts measure activity, not dropped frames.
* Require the v27 hooks, separate phase deltas and one new session for
  qualification. Keep the v26 JPEG checks and heap guard. Check the
  per-phase details even if a stream eventually opens after a retry.

Run a short fixed Q8 dark trial at both clocks first. Repeat the full
v26 gate above on the confirmed ELF if clean. Compare session starts,
fault deltas, decoded throughput, arm and copy times, heap and BSSID.
The cold reopen adds startup time when triggered. Measure the cost of
descriptor preparation and extra copies on hardware before adoption.

## v0.8.21.28 • VSYNC dispatch experiment

On v27 all twelve timed Q16 captures were clean. Four 300-second streams
decoded 16,027 frames. Of 16,059 arm samples, four exceeded 3 ms and the
four recorded SOI rejects had matching delays (3937, 3379, 4760 and 4039 µs).
The largest sender-to-dequeue delays were 3806, 3223 and 4631 µs in the
affected runs. Aggregate peaks can belong to different frames. These times
start inside the GPIO handler and cannot measure latency before ISR entry.

On the dual-core event profile, install the GPIO service on CPU1 beside
cam_task (priority 23). Preserve existing shared services. The temporary
installer uses no caller storage and the serialized owner waits at most 50
one-tick delays per call. A late worker cannot register a handler or touch
a camera. No new tasks run during steady capture. The I2S EOF allocator,
IRQ flags, interrupt yield, recovery ordering, queue and task priorities
are unchanged. Keep the prior locked ordering of latched EOF, RX stop
and VSYNC. The normal no-resync path skips the diagnostics lock. The video
owner resets its static adaptive state for each claim and owns the header
through each synchronous send. Check internal heap alongside stack margin.

The v28 getter returns task CPU+1, task priority, stored count, four
eight-word records and GPIO CPU+1 (zero means unobserved). Each record
holds generation, VSYNC timestamp low word, total delay, queue delay,
task work before lock, lock wait, start duration and tail copy duration.
Tail copy is part of task work. Start duration follows the measured delay.
Only the first four >3000 µs starts are retained per claim. The histogram
still counts every arm. Match SOI by generation, timestamp and delay in
the same claim. A threshold crossing alone never discards a frame. A
missing hook, wrong affinity or unverified stream session blocks qualification.

Keep Frigate and other clients stopped. Compare dark then lit Q16 at both
UXGA clocks, three 60-second captures and one 300-second stream per mode,
adaptive priority zero. Require no retries, faults, decoder warnings or
resource warnings and comparable throughput. Inspect any late events.
Repeat with Q8, verify SVGA/XGA and sustained Frigate operation before
promotion. Keep standalone qualification open and ESPHome extraction deferred.

## v0.8.21.29 • standalone Q16 decision

In the v28 dark run all six timed captures were clean. During the 24 MHz
stream the camera sent 139,934 bytes per frame on average versus 65,307
on v27. The 20 MHz fine heap sample reached 15,091 bytes despite no
payload guard wait. The different payloads limit direct FPS comparisons.

- Retain CPU placement, clocks, Q selection, ring and framebuffer ownership.
  Check the OV2640 DSP QS register (0x44) after settle before deferred
  capture, and after adaptive changes. A mismatch closes the claim.
  QS+1 uses zero for unavailable. A raw zero cannot distinguish Q0 from
  some SCCB read failures. The warmup DQT value is an FNV-1a fingerprint
  of the first quantisation segment payload within the first 1,024 header
  bytes. It is diagnostic only. Missing evidence blocks qualification.
  Equal tables do not imply identical lighting, sensor noise or image size.
- Budget direct MJPEG writes, including headers, trailers and short-send
  continuations. Allow at most 8 KiB per send and half the available heap
  above 24 KiB. At less than 32 KiB, wait for drain for up to 50 ms rounded
  to scheduler ticks. Stop at or below 26 KiB after that wait. Count any
  post-write observation below 16 KiB as a fault. This does not reserve
  memory against unrelated asynchronous allocations.
- With at least two outstanding DMA blocks, cap the send at 2 KiB. After
  consecutive pressure samples yield one tick at most every 100 ms. Never
  move camera ownership to the socket task or modify JPEG acceptance.
- For each retained boundary slot, record requested send size, pre-send
  internal heap in KiB and backlog flag at fault observation. Zero bytes
  means no active direct send observed. A sample does not prove causality.
  Inspect completed idle snapshots, since metric groups are read separately.
- Compare matching labels with --baseline and review changes above 10%
  in mean JPEG size as workload differences. This annotation is not a gate.

Proposed stopping point for engine changes: fixed UXGA Q16 dark then lit,
three 60-second captures plus 300 seconds of decoding per clock, clean
integrity and resource checks, verified sessions, no retries or warnings,
at least 14.8 and 11.8 decoded FPS respectively. Review slow-arm records
separately. Verify repeat starts, SVGA/XGA and a sustained Frigate run
before standalone promotion. Q8 remains a stress case. Keep ESPHome work
deferred. A CI pass alone cannot establish hardware stability.
