# UXGA DVP experiment (0.8.21.12)

Capture-only integrity testing observed 34 SOI rejections at 24 MHz versus 2 at 20 MHz over 36 minutes each. This motivates testing a slower manual DVP divider without changing XCLK. It does not establish the cause. One run may have had a lighting change.

## Build settings

Apply one profile to existing sdkconfig with tools/apply_profile.py:

- cam-dvp-stock: divider 0 (stock register 12), timing diagnostics on.
- cam-dvp14: divider 14, timing diagnostics on.
- cam-dvp16: divider 16, timing diagnostics on.

The override is scoped to UXGA at 24 MHz and requires stock register 0xd3=12 and UXGA COM7 mode. It verifies readback and attempts rollback on failure; any failure aborts camera open. Settings API exposes the requested build value; timing diagnostics report the actual register after capture. Physical PCLK and frame rate are not guaranteed by register readback. Default divider remains 0.

Keep the existing preferred profile (NewReno, Timer50, Q14 startup, DMA56/block8, JPEG200%, lifecycle). Apply the same camera diagnostic mode to all three variants: either existing --integrity or the new --integrity-detail. When switching a previously patched tree, restore lifecycle to stock first, undo diagnostics/JPEG/DMA before fullclean/reconfigure, and reapply lifecycle last. Verify the chosen diagnostic mode and lifecycle both before and after build. Do not overwrite Wi-Fi credentials.

## Additional rejection detail

The separately selectable --integrity-detail mode extends --integrity with a bounded classification of up to 32 already available bytes at each SOI rejection: empty, all zero, all FF, starts FF, contains EOI. No raw bytes are retained or exported. On the original non-PSRAM copy path, also observe up to four descriptors from the first DMA half-buffer: owner, zero length and length greater than size counts. These live observations are not a coherent hardware snapshot and cannot establish a DMA ownership violation. No ISR instrumentation, frame handling changes, or descriptor mutation. Session counters reset with the camera task and include warmup. Undo or select --integrity to restore previous behavior.

## Hardware sequence

Stop other clients, fix camera position and lighting, keep the same AP, verify RSSI and use Q16 capture-only first. Run the following for each flashed profile, replacing both the label and expected divider as appropriate:

```sh
FASTCAM_TOKEN=1 python3 tools/capture_only.py 192.168.4.85 --label V082112-DVP-STOCK-CAPTURE --seconds 120 --quality 16 --xclk 24 --fps 15 --stop-on-low-heap --expect-dvp-divider 0
```

The host refuses a mismatched build value before changing settings; a missing/wrong post-capture register readback fails the saved result. Run three 120-second windows per variant, alternating controls where practical. Short trials are for smoke testing and cannot reliably confirm a reduction in rare SOI errors. For variants retaining capture FPS >=14.95 without memory faults or worse EOF/VSYNC/EOI, run at least 36 minutes per variant (e.g. four 540-second windows) and compare SOI per frame, actual JPEG sizes, register values and memory. Aim for >=90% fewer SOI rejections, not a guaranteed outcome. Proceed to matched MJPEG only after capture remains healthy; keep adaptive settings identical. Roll back with cam-dvp-stock. No changes to DMA, TCP, or task priorities.

Host tests exercise valid dividers, invalid/mismatched stock state, rollback, failed restore, register verification, and the exact diagnostic patch round trip. CI compiles all three divider profiles with the extra diagnostic getter linked. Hardware results are required before promoting any divider.
