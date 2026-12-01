#!/usr/bin/env python3
"""Instrument exact esp32-camera 2.1.3; compatible with JPEG capacity patches.

Boot-lifetime counters, incremented at the actual error sites before log throttling.
Use ISR-safe critical sections only on errors; no work added to successful DMA events.
"""
import argparse
from pathlib import Path
from packed_dma import git_blob_sha

UPSTREAM_BLOB = "768d93ae87c277b101ba97b28a7da8586c8ea509"
DECL = """#include "cam_hal.h" """
DECL = DECL.rstrip()
ADDED = DECL + """

/* FastCam boot-lifetime driver diagnostics (original ESP32). */
static portMUX_TYPE fc_diag_mux = portMUX_INITIALIZER_UNLOCKED;
static uint32_t fc_diag[9];
static void fc_diag_inc(unsigned index)
{
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_diag[index];
    portEXIT_CRITICAL(&fc_diag_mux);
}
void fastcam_driver_stats(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_diag, sizeof(fc_diag));
    portEXIT_CRITICAL(&fc_diag_mux);
}
"""
REPLACEMENTS = [
    (DECL, ADDED, 1),
    ("if (xQueueSendFromISR(cam->event_queue, (void *)&cam_event, HPTaskAwoken) != pdTRUE) {",
     """if (xQueueSendFromISR(cam->event_queue, (void *)&cam_event, HPTaskAwoken) != pdTRUE) {
        portENTER_CRITICAL_ISR(&fc_diag_mux);
        ++fc_diag[cam_event == CAM_IN_SUC_EOF_EVENT ? 0 : 1];
        portEXIT_CRITICAL_ISR(&fc_diag_mux);""", 1),
    ('ESP_CAMERA_ETS_PRINTF(DRAM_STR("cam_hal: FB-OVF\\r\\n"));',
     'fc_diag_inc(2); ESP_CAMERA_ETS_PRINTF(DRAM_STR("cam_hal: FB-OVF\\r\\n"));', 2),
    ("if (soi_off != 0) {", "if (soi_off != 0) { fc_diag_inc(3);", 2),
    ("skip_eoi_check:", "skip_eoi_check:\n            fc_diag_inc(4);", 1),
    ('ESP_LOGW(TAG, "Failed to get frame: timeout");',
     'fc_diag_inc(5); ESP_LOGW(TAG, "Failed to get frame: timeout");', 1),
    ('ESP_LOGI(TAG, "cam config ok");', """portENTER_CRITICAL(&fc_diag_mux);
    fc_diag[6] = cam_obj->dma_buffer_size;
    fc_diag[7] = cam_obj->dma_half_buffer_size;
    fc_diag[8] = cam_obj->fb_size;
    portEXIT_CRITICAL(&fc_diag_mux);
    ESP_LOGI(TAG, "cam config ok");""", 1),
]


def strip_diagnostics(source):
    if "/* FastCam boot-lifetime driver diagnostics" not in source:
        return source
    for old, new, count in reversed(REPLACEMENTS):
        if source.count(new) != count:
            raise ValueError("Unexpected diagnostic patch; no changes made")
        source = source.replace(new, old)
    return source


def transform(source, undo=False):
    stock = strip_diagnostics(source)
    if undo:
        return stock
    for old, new, count in REPLACEMENTS:
        if stock.count(old) != count:
            raise ValueError("Unexpected camera diagnostic site; no changes made")
        stock = stock.replace(old, new)
    return stock


def main():
    from jpeg_buffer import transform as jpeg_transform
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--undo", action="store_true")
    p.add_argument("--driver", type=Path, default=Path("managed_components/espressif__esp32-camera/driver/cam_hal.c"))
    a = p.parse_args()
    source = a.driver.read_bytes().decode()
    stock = jpeg_transform(strip_diagnostics(source), undo=True)
    if git_blob_sha(stock) != UPSTREAM_BLOB:
        raise SystemExit("Expected exact upstream v2.1.3 cam_hal.c; no changes made")
    updated = transform(source, a.undo)
    if a.check:
        if source != updated:
            raise SystemExit("Driver diagnostics not applied")
    elif source != updated:
        a.driver.write_bytes(updated.encode())
    print("Driver diagnostics removed" if a.undo else "Driver diagnostics verified")


if __name__ == "__main__":
    main()
