# FastCam performance ledger
Original AI-Thinker ESP32-CAM / OV2640, JPEG over RTSP/TCP. Historical measurements supplied by hardware tester; scene, RSSI and temperatures were not fully controlled. Zero reported failures does not count every driver drop or visual defect.

| Firmware / mode | Capture FPS | Streaming FPS | Send EWMA ms | RSSI dBm | Notes |
|---|---:|---:|---:|---:|---|
| v0.2 initial SVGA | — | 15.30 | — | — | 160 MHz CPU, 20 MHz XCLK |
| v0.2 tuned SVGA | — | 18.73 | 42.542 | -53 | JPEG 16, two buffers |
| v0.3 SVGA | — | 20.77 | 20.626 | -48 | Four-vector batching |
| v0.4 SVGA, 2 buffers, 8 vectors | 25.015 | 23.40 | 12.534 | -55 | Larger TCP send buffer |
| v0.4 SVGA, 10 MHz XCLK | 12.505 | 3.00 | 672.457 | -83 | Rejected; weak Wi-Fi confounds streaming |
| v0.4 SVGA, 2 buffers, packed | 25.011 | 23.30 | 6.362 | -54 | Packed network path |
| v0.4 SVGA, 3 buffers, packed | 25.014 | 25.10 | 5.603 | -53 | 24.898 telemetry FPS, 1749 sent, zero reported failures; internal free 140923 bytes, min 78551, 58.3 C at 98 s |
| v0.5 SVGA | 25.009 | — | — | — | 59 valid intervals, mean 39984 us, CLKRC=0, COM7=64, extra blanking zero, DVP=8 |

Interrupted 9.03 FPS excluded. 10 MHz and frame trimming rejected for measured SVGA. Green/dark picture unresolved.

## Phase 1: full native 4:3 UXGA
Drop 720p from benchmark plan: driver uses 1600x900 source window, cropping 300 rows from active 1600x1200 image. Preserve optional HD code. Aim for rated 15 FPS without compromising picture quality.

| ID | Profile arguments | Output | XCLK MHz | DVP | Capture FPS | RTSP FPS | Status |
|---|---|---|---:|---:|---:|---:|---|
| UXGA-01 | uxga | 1600x1200 | 20 | 12 | 12.507 | 11.414 | Measured; smooth, slight green tint |
| UXGA-02 | uxga uxga-dvp10 | 1600x1200 | 20 | 10 | 12.508 | — | Capture passed; reboot reported opening VLC; suspended |
| UXGA-03 | uxga uxga-dvp8 | 1600x1200 | 20 | 8 | — | — | Pending |
| UXGA-04 | uxga uxga-clock24 | 1600x1200 | nominal 24 | 12 | 14.998 | 11.153 | Short test passed; electrical compliance and extended stability unverified |
| UXGA-05 | uxga uxga-clock24 plus best validated DVP overlay | 1600x1200 | nominal 24 | 8 or 10 | — | — | Conditional after independent tests |
| UXGA-06 | uxga + packed DMA patch | 1600x1200 | 20 | 12 | — | — | Slow playback then stopped; revert |
| UXGA-07 | uxga, 80 MHz flash and PSRAM | 1600x1200 | 20 | 12 | — | — | Crash loading VLC; reject pending diagnosis |

Profiles use 240 MHz CPU on compatible chips, 40 MHz PSRAM, three buffers, JPEG 16, eight packed RTP packets, 30 FPS cap. DVP divider changes JPEG transfer timing, not array cadence. Nominal 24 MHz LEDC requires electrical waveform validation before use; readback is not a physical waveform measurement. Keep 20 MHz if validation unavailable. No PLL doubling.

Inside existing ESP-IDF container:

    git pull origin main
    cp -n sdkconfig sdkconfig.svga
    python tools/apply_profile.py uxga
    idf.py build && idf.py -p /dev/ttyUSB0 -b 115200 flash monitor

Replace profile arguments for each row; always apply base uxga first. Exit monitor Ctrl+]. Stop all RTSP consumers. Run from repository checkout on Mac or Nimbus:

    python3 tools/record_benchmark.py 192.168.4.45 UXGA-01

Helper prompts privately for token, collects three idle captures, prompts for VLC, waits 30 seconds, measures frame deltas over 30 seconds and saves local JSON. Paste JSON back to record here. Check decoded resolution, color, artifacts and dropped frames separately. Repeat anomalies, control scene, RSSI and uptime. Do not commit sdkconfig backups; restore verified original with cp sdkconfig.svga sdkconfig then rebuild and flash.

## Phase 2: driver after UXGA sweep
- Compare full UXGA and SVGA for coverage, FPS, bitrate, decoded quality, internal RAM, CPU and stability. Fifteen FPS is reasonable for recording; Frigate detection can be lower.
- Sensor is 4:3, not square. 1200x1200 crops 400 columns, not necessarily shortening rolling shutter. Deprioritise unless region of interest is square.
- Investigate actual sensor ROI/windowing only if preserving coverage and improving cadence. DSP cropping/scaling does not prove faster rolling shutter.
- Prototype a narrow original ESP32/OV2640/JPEG backend only if measurements reveal driver overhead, missed frames, excessive latency or memory use. Retain stock driver fallback. Start with version-pinned packed DMA patch, then interrupt rate, DMA chunk size, frame queue and ownership. Original ESP32 requires internal DMA staging.
- Share frame interface and RTSP packetizer; require byte-for-byte tests, capture/decoded FPS, no visual corruption, long stability test. No new services; full rewrite only if incremental path demonstrates limitation.

### UXGA-01 measured 2026-11-27 21:59:59 UTC
- Three 60-frame capture runs: 12.507, 12.507, 12.508 FPS; no failures or invalid timestamps; mean interval approximately 79.955 ms. Mean JPEG sizes 121264, 123745, 123504 bytes; maximum 157759 bytes. 1600x1200 confirmed; CPU 240 MHz; XCLK 20000000 Hz; buffers 3; JPEG quality 16; cap 30; CLKRC=0, COM7=0, DVP=12; extra blanking registers zero.
- 343 frames sent over 30.051 s, 11.414 FPS, zero reported failures; RSSI -50 dBm. Final telemetry FPS 11.199, JPEG bitrate 7040913 bps; capture wait 620 us, parser 12632 us, send 71742 us. Counter delta 26340 KiB, approximately 78638 bytes per sent frame, distinct from idle capture sizes.
- Final free internal heap 98303 bytes, minimum 68755, largest block 77824; free PSRAM 3038392. CPU0 52%, CPU1 30%, indicative die temperature 64.4 C at 129 s (65.0 C at 99 s).
- Visual: 1600x1200, smooth playback, slight green tint, no visible corruption. No independent decoded frame count yet. Approximately 91.3% delivery relative to capture-only FPS; the parser/send EWMA sum exceeds nominal frame interval, so network delivery and parsing are important next optimisation candidates, not just DMA. Capture JPEG size differs from streaming; compare scene and exposure across tests. Next: UXGA-02, then UXGA-03, preserving all other settings.

### UXGA-02 provisional result
Three idle capture runs: 12.507, 12.508, 12.508 FPS (median 12.508). No meaningful sensor throughput increase. User reported a camera crash after opening VLC. No completed streaming record or serial crash log available; cause unknown. Suspend DVP=8 testing until diagnosis; stock DVP=12 remains the reference. Do not classify capture-only success as streaming stability.

UXGA-02 follow-up: uptime reset reported. Serial log confirms OV2640 detection, 32768-byte internal DMA ring, 4096-byte half buffer, three 384000-byte PSRAM frame buffers, stock PLL configuration and successful DVP=10 write/readback (result=1). No panic, watchdog, brownout or ROM reset reason included in supplied excerpt; root cause remains unknown. Revert to DVP=12 and reproduce with serial monitor open if further diagnosis is needed. Do not advance to DVP=8 on this evidence.

### UXGA-06 packed DMA provisional result
User reported very slow FPS followed by VLC playback stopping. No numerical capture/stream results or serial log supplied. Rejected for current configuration pending diagnosis; no evidence of a reboot or specific failure mechanism. Revert local patch with `python tools/packed_dma.py --undo`, restore `uxga` profile, rebuild and verify brief playback. Retain upstream DMA implementation for the next controlled test. Prioritise JPEG parser profiling and PSRAM/TCP efficiency; 24 MHz experiment remains conditional on physical waveform validation.

### UXGA-07: 80 MHz flash/PSRAM experiment
User reported crash loading VLC. No numerical FPS, confirmed register/config readback or serial reset reason supplied. Revert both flash and PSRAM to 40 MHz and retain original DMA driver and DVP=12. Board-specific 80 MHz component rating not verified. Do not treat the crash as proof of a particular mechanism. Consider power supply/brownout, driver memory and concurrent capture/network load; collect serial reset reason before further clock experiments. Prioritise software-only JPEG parser and RTP/TCP profiling on UXGA-01 baseline.

### UXGA-04 measured 2026-11-27 22:36:29 UTC
- Configured LEDC XCLK 23981265 Hz (nominal 24 MHz, not 25); CPU 240 MHz, 1600x1200, three buffers, quality 16, DVP=12, CLKRC=0, COM7=0, extra blanking zero. Three runs of 60 frames: 14.997, 15.001, 14.998 FPS, no failures or invalid timestamps; mean intervals 66679.0, 66665.3, 66678.6 us. Mean JPEG sizes 114099, 73056, 104483 bytes; max 115648. YAVG=1 on all runs versus 8–9 at 20 MHz, AEC=55 and gain=15 unchanged; investigate illumination/clock/exposure before inferring causality.
- 335 frames over 30.038 s, 11.153 FPS, zero reported failures; RSSI -54 dBm. Final telemetry 13.701 FPS, 6837601 bps, capture wait 6698 us, parse 9984 us, send 58411 us (initial send 115279 us). 20349 KiB counter delta, about 62201 bytes per sent frame. Final CPU0/1 51/31%, temperature 62.7 C at 130 s, free internal 89131 bytes, minimum 60795, largest block 73728; free PSRAM 3038392. Visual notes: same as before. No independent decoded counts.
- Sensor capture increased 19.9% over UXGA-01, but average delivered FPS fell 2.3%; final short telemetry improved, not a sustained 15 FPS stream. Scene/JPEG size and RSSI differ. Retain 20 MHz baseline; 24 MHz remains experimental pending physical XCLK waveform validation and longer stream tests. Do not combine with failed DVP or packed-DMA experiments.

## v0.7.0 MJPEG-only transition
Repeat UXGA-01 at stock 20 MHz, DVP=12 and 40 MHz memory as MJPEG-01; then nominal 24 MHz as MJPEG-02 only after waveform validation. Compare actual decoded video, throughput, failed frames, CPU, free heap, and control API response during streaming. Re-test image quality with identical lighting; no claim of a performance improvement before hardware measurement. Prior RTSP-specific experiments remain historical.

### MJPEG preliminary Frigate measurements (2026-11-28)
- First active telemetry at uptime 338 s: 12.600 FPS, 5,678,694 bps, 261 total frames, zero failures, quality 16, RSSI -53 dBm, capture wait 31384 us, parser 0, send 47077 us, CPU0/1 33/19%, indicative temperature 58.3 C, free internal 142379 bytes (minimum 75595), largest block 77824, free PSRAM 3038392. Preceding settings read showed UXGA, XCLK 20 MHz, cap 30, quality 16, CPU 240 MHz; no independent decoded frame count. Initial TCP connection timeout on port 81 resolved in subsequent telemetry; cause unknown.
- Subsequent 60-second Frigate-active counter-delta benchmark: 656 frames, 10.898 FPS, zero additional failed frames, 10.038 Mbps JPEG payload (approximately 115 KB/frame). End uptime 603 s, 2128 lifetime frames, 2 lifetime failures, 200989 KiB lifetime payload; final telemetry 11.1 FPS, 9980188 bps, capture wait 299 us, parser 0, send 111758 us, quality 16, RSSI -54 dBm, CPU 240 MHz, CPU0/1 63/42%, indicative temperature 66.1 C, free internal 89143 bytes (minimum 60239), largest block 77824, PSRAM free 3038392. Runtime resolution and XCLK were not read alongside this run; do not assign a 20/24 MHz benchmark ID yet. No independent decoded FPS, lighting or visual observations supplied. Larger transmitted JPEGs and/or TCP receiver backpressure are consistent with the longer send times; Wi-Fi link capacity alone is not established. At this payload size 15 FPS would require about 13.8 Mbps JPEG payload excluding overhead. Repeat with recorded settings, fixed scene, matched quality, and a local fast-draining client versus Frigate before changing transport or compression defaults.

### MJPEG-02 / MJPEG-03: nominal 24 MHz, quality comparison (2026-11-28)
- User confirmed that the preceding 10.898 FPS, 10.038 Mbps, quality 16 sustained Frigate benchmark was at nominal 24 MHz XCLK (MJPEG-02). Resolution assumed unchanged from UXGA; actual XCLK waveform not measured. The earlier 12.600 FPS reading followed a settings read at 20 MHz, but is not a controlled benchmark.
- MJPEG-03: user reports 24 MHz, quality 12, otherwise same camera. 481 frames in approximately 60 s, 8.007 FPS, zero additional failures, 8.717 Mbps JPEG payload, approximately 136.1 kB/frame. End uptime 808 s, 4223 lifetime frames, 2 lifetime failures, 434818 KiB cumulative JPEG payload. Final telemetry: 7.999 FPS, 8758884 bps, capture wait 24775 us, parse 0, send 94525 us, RSSI -53 dBm, 240 MHz CPU, CPU0/1 53/36%, indicative temperature 68.3 C, free internal RAM 104519 bytes, minimum 60239, largest block 69632, free heap 3117756, free PSRAM 3038392. Compared with quality 16: approx 18.2% larger mean payload and 26.5% lower delivered FPS. At this mean size, 15 FPS requires ~16.3 Mbps JPEG payload excluding overhead. Endpoint EWMAs are not whole-run averages. No independent decoder counts, capture drop counts or visual quality comparison; scene/lighting and receiver throughput not controlled. Next: quality 20, then 14 or 18 to bracket the quality/FPS tradeoff; compare Frigate against a single fast-draining local client with Frigate disabled to isolate receiver backpressure.

### MJPEG-04: nominal 24 MHz, quality 20 (2026-11-28)
- Frigate-active 60-second counter-delta benchmark: 797 frames, 13.247 FPS, zero additional failures, 10.893 Mbps JPEG payload (~102.8 kB/frame). Same 1600x1200 and nominal 24 MHz assumed from ongoing comparison; quality 20 confirmed by telemetry. End uptime 950 s, 5667 lifetime frames, 2 lifetime failures, 598758 KiB cumulative JPEG payload. Final telemetry: 13.301 FPS, 10662527 bps, capture wait 6925 us, parser 0, send 74360 us, RSSI -53 dBm, CPU 240 MHz, CPU0/1 70/45%, indicative temperature 70.0 C, free internal RAM 89115 bytes, minimum 58699, largest block 77824, free heap 3122684, free PSRAM 3038392. Compared with Q16: 21.6% more delivered frames, ~10.7% smaller mean JPEG. Approximately 88.3% of nominal 15 FPS sensor capture rate; 15 FPS at measured mean size requires ~12.33 Mbps payload excluding overhead. No independent decoder count, visual comparison or controlled illumination; endpoint EWMAs not whole-run averages. Temperature reading uncalibrated and rises with uptime/load; monitor over sustained tests. Next: Q18 for quality/throughput compromise, optional Q24 to locate transmission ceiling; do not select a permanent quality setting without visual assessment.

### MJPEG receiver isolation — preliminary Mac test (2026-11-28)
- Direct curl to /stream, discarding data, 60-second timeout: 53,205,081 bytes received, reported average 886,744 bytes/s (~7.094 Mbps including multipart framing). Executed from Mac, not Nimbus. Runtime settings, client network medium, camera frame counters, and same-run visual/scene conditions not supplied. Lower throughput than prior Frigate tests does not identify the bottleneck; a wireless receiver may introduce another airtime cost if on the same channel. Repeat on Nimbus with Frigate camera disabled, fixed scene, confirmed 24 MHz/UXGA/Q16 and before/after camera metrics. This is not a controlled quality comparison.

### MJPEG receiver isolation — Nimbus follow-up (2026-11-28)
- Direct curl on Nimbus, discarding received MJPEG: 56,571,012 bytes, 942,842 bytes/s (~7.543 Mbps including multipart framing); approximately 6.3% higher than the Mac test. Runtime settings, frame counters, scene and actual receiver link characteristics not supplied. Both direct receiver tests remain below prior Frigate Q16/Q20 payload rates; no evidence that Frigate alone limits throughput. These are camera-plus-network tests, not independent network capacity benchmarks. Next: bounded authenticated idle TCP throughput test using reusable synthetic payload in internal RAM versus PSRAM, followed by controlled buffer and camera streaming comparisons. No performance claim until measured.

## v0.8.0 network experiments
Added authenticated, idle-only internal-RAM and PSRAM synthetic TCP tests and network diagnostics. Reference 23360-byte TCP buffer, 16 static TX buffers, BA window 6; test 32120, 46720, 64240 bytes; BA12; TX24; combined net-max, optional socket NODELAY independently. No measured v0.8 results yet. Record matched Q16 Frigate 60-second tests, network-only results, actual config and DMA memory. Keep proven camera timing and watchdogs unchanged.

### NET-MAX first hardware boot (2026-11-28)
- Successful v0.8.0 build, flash, boot and HTTP settings/network response. ESP32-D0WD-V3 rev3.1, 8 MiB PSRAM detected, 4 MiB mapped, 40 MHz flash/PSRAM, 240 MHz CPU. Saved UXGA/24 MHz/Q16/cap30 intact. TCP send buffer 64240, TX BA window 12. **Correction:** hardware build uses dynamic Wi-Fi TX buffers (32), so the static TX24 profile setting is inactive (reported static count 0). Do not attribute any improvement to static TX allocation; future profile should target actual dynamic buffer mode or deliberately change mode in a separate experiment. Idle DMA free 182259 bytes, largest 110592. Station configured bandwidth 40 MHz but actual association BW20, channel 6, no secondary channel, BSSID 40:49:7c:82:d9:c5, configured TX power 15 dBm. RSSI -78 at association, -82 at API check, vs previous -53; association/AP/placement change not confirmed. Recheck RSSI before benchmarking; do not compare runs as controlled at different signal strengths. No throughput results yet.

### NET-MAX benchmark interruption
User reported HTTP IncompleteRead on first synthetic transfer after v0.8.0 flash; no bytes/rate, serial failure log or contemporaneous RSSI supplied. Original code omitted final HTTP chunk on 30-second deadline even without a socket error. v0.8.1 fixes clean deadline termination and host script records interrupted byte counts as diagnostic only. No valid throughput result yet. Retest unchanged profile, compare RSSI and serial log.

### NET-MAX synthetic diagnostic results (2026-11-28)
- Hardware still v0.8.0; updated v0.8.1 Python recorder. UXGA/24 MHz/Q16/cap30, camera idle before and after. TCP send buffer 64240, TX BA12, static TX count 0 (dynamic mode), NODELAY off, TX power limit 15 dBm, channel 6, no secondary channel. RSSI -82 before/-81 after. Idle DMA free 181871 before/181235 after, largest block 110592. Indicative temperature 56.1 to 61.1 C.
- Internal RAM: 2686976 bytes/31.701 s = 0.678 Mbps; 1458176 bytes/33.671 s = 0.346 Mbps. PSRAM: 1179648 bytes/34.465 s = 0.274 Mbps; 2310144 bytes/31.288 s = 0.591 Mbps. All interrupted, missing terminating HTTP chunk, invalid as completed benchmarks. Durations consistent with soft deadline but actual socket errors not excluded without serial log. No consistent evidence of PSRAM bottleneck. RSSI much worse than historical -53 dBm; no controlled comparison of profile performance. Restore prior signal/placement/AP if possible, flash v0.8.1 reference mjpeg profile, measure network and stream, then compare net-max under matched conditions. No further buffer escalation until baseline recovered.

### NET-MAX successful synthetic throughput (2026-11-28 morning)
- Hardware v0.8.0, host v0.8.1 recorder; UXGA, nominal 24 MHz, Q16, cap30, camera idle. RSSI -49 dBm both endpoints, channel 6, no secondary channel, configured station bandwidth 40 MHz (actual association bandwidth not independently measured in this run), TX power limit 15 dBm, TCP send buffer 64240, TX BA12, static TX count 0 (dynamic TX mode), NODELAY off. Four complete valid 16777216-byte transfers. Internal RAM: 7.159 s/18.747 Mbps and 7.247 s/18.521 Mbps, mean 18.634 Mbps. PSRAM: 8.408 s/15.964 Mbps and 8.389 s/16.000 Mbps, mean 15.982 Mbps (~14.2% below internal RAM). Idle DMA free 182079 -> 181231 bytes, largest block unchanged 110592; free internal heap 182079 -> 181035; indicative temperature 56.1 -> 58.3 C. No camera contention, no independent PHY/retransmission data. Signal recovered from previous -81/-82 dBm; cause of recovery not supplied. No matched synthetic baseline yet, so improvement attributable to TCP/aggregation tuning cannot be quantified. At prior frame sizes Q16/15 FPS requires ~13.81 Mbps, Q12 ~16.33 Mbps payload; synthetic throughput is not a guarantee of actual concurrent streaming. Next run active Frigate Q16 60 s on current firmware and profile, then Q12 under same scene and RSSI; compare reference profile later. Do not change clocks or buffers before active test.

### NET-MAX-Q16 active Frigate (2026-11-28)
- Firmware v0.8.0, UXGA/24 MHz/Q16/cap30, TCP send buffer 64240, TX BA12, dynamic TX mode, NODELAY off. RSSI -49 to -50 dBm. 899 frames in 60.918 s, 14.757 FPS, zero additional failures, 8.942 Mbps JPEG payload, mean JPEG 75740 bytes. Final telemetry 14.999 FPS, 9096022 bps, capture wait 35971 us, parse 0, send 30273 us, CPU0/1 51/33%, indicative temperature 64.4 C, uptime 22347 s. Before telemetry 15 FPS, send 31944 us, CPU0/1 52/33%, temp 61.6 C. Free PSRAM 3038392 throughout. Internal heap 51155 -> 143271 at metric boundaries; separate settings/network samples range 71495–143059, DMA largest 77824 -> 30720, metric largest 15360 -> 77824. **Lifetime internal heap low-water mark 1555 bytes**, already present before the test: significant allocation pressure; timing/cause not determined. Do not increase buffers further without establishing stable memory headroom. Compare smaller TCP buffer profiles if low-water recurs; reboot to establish fresh low-water mark before controlled test. 35.4% higher measured FPS than earlier Q16 v0.7.0, but JPEG payload substantially smaller and RSSI stronger; cannot isolate firmware benefit. No independent decoded frame count. Next manually select Q12 in settings, allow Frigate reconnect and settle, run active benchmark; label does not set quality.
