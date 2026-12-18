# UXGA DVP experiment (0.8.21.12)

Capture-only integrity testing observed 34 SOI rejections at 24 MHz versus 2 at 20 MHz over 36 minutes each. This motivates testing a slower manual DVP divider without changing XCLK. It does not establish the cause.

Set CONFIG_FC_UXGA_DVP_DIVIDER=0 (stock), 14 or 16 using menuconfig. Other nonzero values are rejected when opening UXGA at 24 MHz. Rebuild and flash for each setting. The override is scoped to UXGA at 24 MHz and requires stock register 0xd3=12 and UXGA COM7 mode. It verifies readback and attempts rollback on failure; any failure aborts camera open. Settings API exposes the requested build value; timing diagnostics report the actual register after capture. Physical PCLK and frame rate are not guaranteed by register readback.

Keep the existing preferred profile and integrity instrumentation. Run three 120-second Q16 capture-only windows per configuration, alternating controls where practical. Compare actual register, capture FPS, JPEG sizes, SOI per frame, EOF/VSYNC/EOI and memory. Proceed to MJPEG and longer runs only if capture remains healthy. Aim for >=14.95 FPS and >=90% fewer SOI rejections, not a guaranteed outcome. Roll back with divider 0. No changes to DMA, TCP, or task priorities.

Initial scope: divider experiment and version reporting. Rejected JPEG byte sampling and DMA descriptor diagnostics remain follow-up work; do not infer their implementation from this experiment.
