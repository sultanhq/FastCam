# Network throughput experiments

Use wired Nimbus if possible and keep the same camera scene, 1600x1200, nominal 24 MHz and Q16 (check settings). Keep the same 240 MHz CPU, 40 MHz flash/PSRAM and stock DMA. No watchdog changes. Disable Frigate and any HA/VLC viewer for synthetic tests; re-enable Frigate for active measurements.

1. Build reference: python tools/apply_profile.py mjpeg
2. Build TCP-only candidates: python tools/apply_profile.py mjpeg net-tcp32 (then net-tcp48, net-tcp64).
3. Test aggregation: python tools/apply_profile.py mjpeg net-tcp48 net-ampdu
4. Test additional static Wi-Fi buffers: python tools/apply_profile.py mjpeg net-tcp48 net-ampdu net-tx24
5. Aggressive combination: python tools/apply_profile.py mjpeg net-max
6. Optional separate socket experiment: append net-nodelay to a winning profile.

After each apply: idf.py reconfigure && idf.py build && idf.py -p /dev/ttyUSB0 -b 115200 flash monitor. Do not erase NVS. Profile changes need flash; ordinary imaging settings do not.

On Nimbus from repo: python3 tools/network_benchmark.py CAMERA_IP network --label NET-BASE --output benchmark-results/NET-BASE.json

Then restart Frigate and wait 30 seconds: python3 tools/network_benchmark.py CAMERA_IP active --label NET-BASE-Q16 --output benchmark-results/NET-BASE-Q16.json

The synthetic test measures received TCP/HTTP payload over a transfer of up to 16 MiB (cleanly terminated at the 30-second soft deadline in v0.8.1) from internal and PSRAM memory separately; no camera capture or re-encoding. It measures client elapsed time including request setup. No synthetic traffic runs in the background. The active test measures sent JPEG counter deltas, not independent decode FPS. Compare medians, scene, camera settings, DMA free/largest blocks, heap low-water mark, reconnects and sustained temperature. If a profile reboots, stalls, fails allocations or degrades video, revert to mjpeg; do not increase buffers further. The 24 MHz waveform remains unverified. Do not use maximum synthetic throughput as a guarantee of camera throughput.

IDF v5.4.2 reference: components/esp_wifi/Kconfig (static TX default 16, ~1.6 KB each, TX BA default 6, suggested 9–12 for iperf); components/lwip/Kconfig (send buffer maximum 65535 without window scaling). We deliberately do not copy the iperf example's watchdog disabling or extreme task priorities.

Results report complete, deadline, or interrupted. Clean nonempty deadline-limited transfers are valid; interrupted results are diagnostic only. The updated Python script also works with v0.8.0 and preserves received byte counts when its response ends prematurely. Check the serial log to distinguish timeout from send failure; flash v0.8.1 for clean deadline handling.

## v0.8.2 preferred profile and direct transport A/B
NET-32 is the preferred provisional profile after short hardware tests (47.5 KB heap minimum, 14.951 FPS Q12). Apply `mjpeg net-stable` for chunked, or `mjpeg net-stable net-direct` for experimental direct HTTP. Both retain TCP buffer32120 and BA12; synthetic benchmark remains unchanged. Compare matched Q12/Q10 active runs with fixed scene and RSSI; check Frigate decode, control latency, heap minimum, reconnects and visual quality. The static TX overlay was inactive on hardware because dynamic TX mode was used. No buffer increase recommended. Revert with `mjpeg net-stable`. Adaptive quality and staging are separate future experiments.

## v0.8.3 bounded staging experiment
Keep NET-32 and direct HTTP. Compare `mjpeg net-stable net-direct net-stage4` against the previously measured direct reference and optionally `net-stage8` after successful 4 KiB testing. Flash per overlay. Reuse one internal buffer per video session, no full-frame copies. Guard allocation with 48 KiB reserve plus buffer size and contiguous block; drop staging between frames if free internal heap falls below 48 KiB. This is sampled headroom, not a hard memory floor. Check `staging_active_bytes`, delta `staged_frames_total` and `staging_fallbacks_total` in active benchmarks; zero active bytes means direct fallback. Do not attribute fallback runs to staging. Q12/Q10 with fixed scene and comparable RSSI/BSSID, verify Frigate decoding and no new errors. Compare bytes, FPS, send EWMA (includes copy), CPU, temperature and heap minimum. Roll back with `mjpeg net-stable net-direct`. Synthetic benchmark unchanged. Prefer no staging unless measured benefit outweighs memory/copy cost.
