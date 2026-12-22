#!/usr/bin/env python3
"""Instrument exact esp32-camera 2.1.3; compatible with JPEG capacity patches.

Boot-lifetime counters, incremented at the actual error sites before log throttling.
Use ISR-safe critical sections on errors; sample every 32 dequeued events in task context.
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


# Sample one in 32 dequeued events in task context, never in the ISR.
# Processing elapsed time includes preemption but excludes waiting for events.
LEGACY_SAMPLE_REPLACEMENTS = [
    ("static uint32_t fc_diag[9];", """static uint32_t fc_diag[9];
static uint32_t fc_sample[4];
void fastcam_driver_samples(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_sample, sizeof(fc_sample));
    portEXIT_CRITICAL(&fc_diag_mux);
}""", 1),
    ("    xQueueReset(cam_obj->event_queue);", """    xQueueReset(cam_obj->event_queue);
    /* FastCam sampled task backlog and processing duration. */
    unsigned fc_sample_seq = 0;
    int64_t fc_sample_start = 0;
    portENTER_CRITICAL(&fc_diag_mux);
    memset(fc_sample, 0, sizeof(fc_sample));
    fc_sample[0] = cam_obj->dma_half_buffer_cnt > 1 ? cam_obj->dma_half_buffer_cnt - 1 : 1;
    portEXIT_CRITICAL(&fc_diag_mux);""", 1),
    ("        xQueueReceive(cam_obj->event_queue, (void *)&cam_event, portMAX_DELAY);",
     """        if (fc_sample_start) {
            uint32_t elapsed = (uint32_t)(esp_timer_get_time() - fc_sample_start);
            portENTER_CRITICAL(&fc_diag_mux);
            if (elapsed > fc_sample[2]) fc_sample[2] = elapsed;
            ++fc_sample[3];
            portEXIT_CRITICAL(&fc_diag_mux);
            fc_sample_start = 0;
        }
        xQueueReceive(cam_obj->event_queue, (void *)&cam_event, portMAX_DELAY);
        if ((++fc_sample_seq & 31U) == 0) {
            uint32_t pending = uxQueueMessagesWaiting(cam_obj->event_queue);
            portENTER_CRITICAL(&fc_diag_mux);
            if (pending > fc_sample[1]) fc_sample[1] = pending;
            portEXIT_CRITICAL(&fc_diag_mux);
            fc_sample_start = esp_timer_get_time();
        }""", 1),
]


# Keep the exact v0.8.12 patch reversible. Publish pending and elapsed
# together, reducing the sampled diagnostic path to one critical section.
SAMPLE_REPLACEMENTS = [
    LEGACY_SAMPLE_REPLACEMENTS[0],
    (LEGACY_SAMPLE_REPLACEMENTS[1][0],
     LEGACY_SAMPLE_REPLACEMENTS[1][1].replace(
         "unsigned fc_sample_seq = 0;",
         "unsigned fc_sample_seq = 0;\n    uint32_t fc_sample_pending = 0;"),
     1),
    (LEGACY_SAMPLE_REPLACEMENTS[2][0],
     """        if (fc_sample_start) {
            uint32_t elapsed = (uint32_t)(esp_timer_get_time() - fc_sample_start);
            portENTER_CRITICAL(&fc_diag_mux);
            if (fc_sample_pending > fc_sample[1]) fc_sample[1] = fc_sample_pending;
            if (elapsed > fc_sample[2]) fc_sample[2] = elapsed;
            ++fc_sample[3];
            portEXIT_CRITICAL(&fc_diag_mux);
            fc_sample_start = 0;
        }
        xQueueReceive(cam_obj->event_queue, (void *)&cam_event, portMAX_DELAY);
        if ((++fc_sample_seq & 31U) == 0) {
            fc_sample_pending = uxQueueMessagesWaiting(cam_obj->event_queue);
            fc_sample_start = esp_timer_get_time();
        }""", 1),
]


# Optional original ESP32 / IDF 5.4.2 timing instrumentation. Timestamp every
# event immediately before enqueue; sample one in 32 dequeues and copies.
# Queue item grows from enum to enum + uint32_t; no change to queue capacity.
# The monotonic low 32 bits of esp_timer_get_time are safe for intervals
# shorter than its ~71 minute wrap period. No additional ISR critical section.
CONTENTION_MARKER = "/* FastCam optional DMA contention instrumentation. */"
CONTENTION_REPLACEMENTS = [
    ("static uint32_t fc_sample[4];", """static uint32_t fc_sample[4];
/* FastCam optional DMA contention instrumentation. */
typedef struct { cam_event_t event; uint32_t enqueued_us; } fc_timed_event_t;
static uint32_t fc_contention[12];
void fastcam_driver_contention(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_contention, sizeof(fc_contention));
    portEXIT_CRITICAL(&fc_diag_mux);
}""", 1),
    ("    if (xQueueSendFromISR(cam->event_queue, (void *)&cam_event, HPTaskAwoken) != pdTRUE) {",
     """    fc_timed_event_t queued = {cam_event, (uint32_t)esp_timer_get_time()};
    if (xQueueSendFromISR(cam->event_queue, &queued, HPTaskAwoken) != pdTRUE) {""", 1),
    ("xQueueCreate(queue_size, sizeof(cam_event_t))",
     "xQueueCreate(queue_size, sizeof(fc_timed_event_t))", 1),
    ("static void cam_task(void *arg)", """#if !CONFIG_IDF_TARGET_ESP32
#error "FastCam contention instrumentation requires original ESP32"
#endif
static inline size_t fc_timed_copy(cam_obj_t *cam, uint8_t *out, const uint8_t *in,
                            size_t len, bool sampled, bool final)
{
    if (!sampled) return ll_cam_memcpy(cam, out, in, len);
    int64_t start = esp_timer_get_time();
    size_t copied = ll_cam_memcpy(cam, out, in, len);
    uint32_t us = (uint32_t)(esp_timer_get_time() - start);
    unsigned i = final ? 6 : 4;
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_contention[i];
    if (us > fc_contention[i+1]) fc_contention[i+1] = us;
    portEXIT_CRITICAL(&fc_diag_mux);
    return copied;
}
static void cam_task(void *arg)""", 1),
    ("    memset(fc_sample, 0, sizeof(fc_sample));",
     "    memset(fc_sample, 0, sizeof(fc_sample));\n    memset(fc_contention, 0, sizeof(fc_contention));", 1),
    ("""        xQueueReceive(cam_obj->event_queue, (void *)&cam_event, portMAX_DELAY);
        if ((++fc_sample_seq & 31U) == 0) {
            fc_sample_pending = uxQueueMessagesWaiting(cam_obj->event_queue);
            fc_sample_start = esp_timer_get_time();
        }""",
     """        fc_timed_event_t queued;
        if (xQueueReceive(cam_obj->event_queue, &queued, portMAX_DELAY) != pdTRUE) continue;
        cam_event = queued.event;
        if ((++fc_sample_seq & 31U) == 0) {
            uint32_t wait_us = (uint32_t)esp_timer_get_time() - queued.enqueued_us;
            portENTER_CRITICAL(&fc_diag_mux);
            ++fc_contention[0];
            if (wait_us > fc_contention[1]) fc_contention[1] = wait_us;
            if (wait_us > 1000) ++fc_contention[2];
            if (wait_us > 5000) ++fc_contention[3];
            portEXIT_CRITICAL(&fc_diag_mux);
            fc_sample_pending = uxQueueMessagesWaiting(cam_obj->event_queue);
            fc_sample_start = esp_timer_get_time();
        }""", 1),
    ("""frame_buffer_event->len += ll_cam_memcpy(cam_obj,
                            &frame_buffer_event->buf[frame_buffer_event->len],
                            &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size],
                            cam_obj->dma_half_buffer_size);""",
     """frame_buffer_event->len += fc_timed_copy(cam_obj,
                            &frame_buffer_event->buf[frame_buffer_event->len],
                            &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size],
                            cam_obj->dma_half_buffer_size, fc_sample_start != 0, false);""", 1),
    ("""frame_buffer_event->len += ll_cam_memcpy(cam_obj,
                                        &frame_buffer_event->buf[frame_buffer_event->len],
                                        &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size],
                                        cam_obj->dma_half_buffer_size);""",
     """frame_buffer_event->len += fc_timed_copy(cam_obj,
                                        &frame_buffer_event->buf[frame_buffer_event->len],
                                        &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size],
                                        cam_obj->dma_half_buffer_size, fc_sample_start != 0, true);""", 1),
    ("""            if (offset_e >= 0) {
                dma_buffer->len = offset_e + JPEG_EOI_MARKER_LEN;""",
     """            if (offset_e >= 0) {
                /* Only one camera consumer. Sample successful EOI trimming,
                 * before the original length assignment; no extra scan. */
                static unsigned fc_trim_seq;
                if ((++fc_trim_seq & 31U) == 0) {
                    uint32_t trim = (uint32_t)(dma_buffer->len - (size_t)offset_e - JPEG_EOI_MARKER_LEN);
                    portENTER_CRITICAL(&fc_diag_mux);
                    if (!fc_contention[8] || trim < fc_contention[9]) fc_contention[9] = trim;
                    if (trim > fc_contention[10]) fc_contention[10] = trim;
                    ++fc_contention[8];
                    if (!trim) ++fc_contention[11];
                    portEXIT_CRITICAL(&fc_diag_mux);
                }
                dma_buffer->len = offset_e + JPEG_EOI_MARKER_LEN;""", 1),
]



# Enhanced, separately selectable integrity diagnostics. Keep the original
# contention patch recognizable so existing managed component trees can be
# verified and reverted. The extra work is in task context, not in the ISR.
INTEGRITY_MARKER = "/* FastCam optional JPEG rejection diagnostics. */"
INTEGRITY_REPLACEMENTS = [
    ("static uint32_t fc_contention[12];", """static uint32_t fc_contention[12];
/* FastCam optional JPEG rejection diagnostics. */
static uint32_t fc_integrity[11];
void fastcam_driver_integrity(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_integrity, sizeof(fc_integrity));
    portEXIT_CRITICAL(&fc_diag_mux);
}""", 1),
    ("static inline size_t fc_timed_copy", """static void fc_integrity_inc(unsigned index)
{
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_integrity[index];
    portEXIT_CRITICAL(&fc_diag_mux);
}
static void fc_integrity_soi(cam_obj_t *cam, int offset, uint32_t enqueued_us)
{
    /* Age at rejection includes queue wait, copy, marker scan and preemption.
       Pending is sampled at rejection, not at enqueue or dequeue. */
    uint32_t age = (uint32_t)esp_timer_get_time() - enqueued_us;
    uint32_t pending = uxQueueMessagesWaiting(cam->event_queue);
    portENTER_CRITICAL(&fc_diag_mux);
    if (offset < 0) {
        ++fc_integrity[0];
    } else {
        ++fc_integrity[1];
        if ((uint32_t)offset > fc_integrity[2]) fc_integrity[2] = (uint32_t)offset;
    }
    if (age > fc_integrity[3]) fc_integrity[3] = age;
    if (age > 1000) ++fc_integrity[4];
    if (pending > fc_integrity[5]) fc_integrity[5] = pending;
    portEXIT_CRITICAL(&fc_diag_mux);
}
static void fc_integrity_eoi(size_t length)
{
    portENTER_CRITICAL(&fc_diag_mux);
    if (!fc_integrity[6] || length < fc_integrity[7]) fc_integrity[7] = length;
    if (length > fc_integrity[8]) fc_integrity[8] = length;
    ++fc_integrity[6];
    portEXIT_CRITICAL(&fc_diag_mux);
}
static inline size_t fc_timed_copy""", 1),
    ("    memset(fc_contention, 0, sizeof(fc_contention));",
     "    memset(fc_contention, 0, sizeof(fc_contention));\n    memset(fc_integrity, 0, sizeof(fc_integrity));", 1),
    ("if (soi_off != 0) { fc_diag_inc(3);",
     "if (soi_off != 0) { fc_diag_inc(3);\n                                fc_integrity_soi(cam_obj, soi_off, queued.enqueued_us);", 2),
    ("skip_eoi_check:\n            fc_diag_inc(4);",
     "skip_eoi_check:\n            fc_diag_inc(4);\n            fc_integrity_eoi(dma_buffer->len);", 1),
    ("                    if (cnt || !cam_obj->jpeg_mode || cam_obj->psram_mode) {",
     """                    if (!cnt && cam_obj->jpeg_mode && !cam_obj->psram_mode) {
                        fc_integrity_inc(9); /* VSYNC without a complete EOF block */
                    }
                    if (cnt || !cam_obj->jpeg_mode || cam_obj->psram_mode) {""", 1),
    ("if(xQueueReceive(cam_obj->frame_buffer_queue, &fb2, 0) == pdTRUE) {",
     "if(xQueueReceive(cam_obj->frame_buffer_queue, &fb2, 0) == pdTRUE) {\n                                fc_integrity_inc(10); /* old queued frame evicted */", 1),
]


# Separate opt-in layer: inspect only rejected prefixes and a bounded
# descriptor group. No raw image bytes, addresses, or extra ISR work.
DETAIL_MARKER = "/* FastCam rejected JPEG prefix and DMA observations. */"
DETAIL_DECL = """static uint32_t fc_integrity[11];
/* FastCam rejected JPEG prefix and DMA observations. */
static uint32_t fc_detail[10];
void fastcam_driver_integrity_detail(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_detail, sizeof(fc_detail));
    portEXIT_CRITICAL(&fc_diag_mux);
}"""
DETAIL_HELPER = """static void fc_integrity_detail(cam_obj_t *cam, const uint8_t *prefix, size_t len)
{
    // Already copied or cache-invalidated by the normal SOI check.
    // At most 32 bytes; never expose actual image payload.
    size_t n = len < 32 ? len : 32;
    unsigned zeros = 0, ones = 0, eoi = 0;
    for (size_t i = 0; i < n; ++i) {
        zeros += prefix[i] == 0;
        ones += prefix[i] == 255;
        if (i && prefix[i-1] == 255 && prefix[i] == 217) eoi = 1;
    }
    // First EOF of the non-PSRAM ring only. Hardware may still update
    // descriptors; these are observations, not ownership/fault proofs.
    unsigned nodes = 0, owned = 0, empty = 0, invalid = 0;
    if (!cam->psram_mode && cam->dma && cam->dma_node_buffer_size) {
        size_t count = cam->dma_half_buffer_size / cam->dma_node_buffer_size;
        if (count > cam->dma_node_cnt) count = cam->dma_node_cnt;
        if (count > 4) count = 4;
        for (size_t i = 0; i < count; ++i) {
            const volatile lldesc_t *d = &cam->dma[i];
            unsigned length = d->length, size = d->size;
            owned += d->owner != 0;
            empty += length == 0;
            invalid += length > size;
            ++nodes;
        }
    }
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_detail[0];
    fc_detail[1] += n == 0;
    fc_detail[2] += n && zeros == n;
    fc_detail[3] += n && ones == n;
    fc_detail[4] += n && prefix[0] == 255;
    fc_detail[5] += eoi;
    fc_detail[6] += nodes;
    fc_detail[7] += owned;
    fc_detail[8] += empty;
    fc_detail[9] += invalid;
    portEXIT_CRITICAL(&fc_diag_mux);
}
"""
DETAIL_REPLACEMENTS = [
    ("static uint32_t fc_integrity[11];", DETAIL_DECL, 1),
    ("static void fc_integrity_inc(unsigned index)",
     DETAIL_HELPER + "static void fc_integrity_inc(unsigned index)", 1),
    ("    memset(fc_integrity, 0, sizeof(fc_integrity));",
     "    memset(fc_integrity, 0, sizeof(fc_integrity));\n    memset(fc_detail, 0, sizeof(fc_detail));", 1),
    ("fc_integrity_soi(cam_obj, soi_off, queued.enqueued_us);\n                                static uint16_t warn_psram_soi_cnt",
     "fc_integrity_soi(cam_obj, soi_off, queued.enqueued_us);\n                                fc_integrity_detail(cam_obj, soi_probe, probe_len);\n                                static uint16_t warn_psram_soi_cnt", 1),
    ("fc_integrity_soi(cam_obj, soi_off, queued.enqueued_us);\n                                static uint16_t warn_soi_bad_cnt",
     "fc_integrity_soi(cam_obj, soi_off, queued.enqueued_us);\n                                fc_integrity_detail(cam_obj, frame_buffer_event->buf, frame_buffer_event->len);\n                                static uint16_t warn_soi_bad_cnt", 1),
]


# Bounded SOI correlation using the existing ISR timestamp. All added work
# is in task context. Keep the first eight rejects per camera session.
EVENT_MARKER = "/* FastCam SOI event correlation. */"
EVENT_REPLACEMENTS = [
    ("static uint32_t fc_detail[10];", """static uint32_t fc_detail[10];
/* FastCam SOI event correlation. */
#define FC_EVENT_RECORDS 8
#define FC_EVENT_FIELDS 10
static uint32_t fc_events[2 + FC_EVENT_RECORDS * FC_EVENT_FIELDS];
void fastcam_driver_integrity_events(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_events, sizeof(fc_events));
    portEXIT_CRITICAL(&fc_diag_mux);
}
static void fc_event_reject(cam_obj_t *cam, int offset, uint32_t enqueued_us,
                            uint32_t dequeued_us, uint32_t seq,
                            uint32_t prev_vsync, uint32_t prev_eof, bool eof)
{
    uint32_t age = (uint32_t)esp_timer_get_time() - enqueued_us;
    uint32_t pending = uxQueueMessagesWaiting(cam->event_queue);
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_events[0];
    if (fc_events[1] < FC_EVENT_RECORDS) {
        uint32_t *r = &fc_events[2 + FC_EVENT_FIELDS * fc_events[1]++];
        r[0] = seq; r[1] = prev_vsync; r[2] = prev_eof; r[3] = eof;
        r[4] = dequeued_us - enqueued_us; r[5] = age; r[6] = pending;
        r[7] = offset < 0 ? 0 : (uint32_t)offset + 1;
        r[8] = fc_diag[0]; r[9] = fc_diag[1];
    }
    portEXIT_CRITICAL(&fc_diag_mux);
}""", 1),
    ("    unsigned fc_sample_seq = 0;", """    unsigned fc_sample_seq = 0;
    uint32_t fc_event_seq = 0, fc_last_vsync = 0, fc_last_eof = 0;""", 1),
    ("    memset(fc_detail, 0, sizeof(fc_detail));",
     "    memset(fc_detail, 0, sizeof(fc_detail));\n    memset(fc_events, 0, sizeof(fc_events));", 1),
    ("        cam_event = queued.event;", """        cam_event = queued.event;
        uint32_t fc_dequeued_us = (uint32_t)esp_timer_get_time();
        uint32_t fc_prev_vsync = fc_last_vsync, fc_prev_eof = fc_last_eof;
        ++fc_event_seq;
        if (cam_event == CAM_VSYNC_EVENT) fc_last_vsync = fc_event_seq;
        if (cam_event == CAM_IN_SUC_EOF_EVENT) fc_last_eof = fc_event_seq;""", 1),
    ("uint32_t wait_us = (uint32_t)esp_timer_get_time() - queued.enqueued_us;",
     "uint32_t wait_us = fc_dequeued_us - queued.enqueued_us;", 1),
    ("fc_integrity_soi(cam_obj, soi_off, queued.enqueued_us);",
     """fc_event_reject(cam_obj, soi_off, queued.enqueued_us, fc_dequeued_us,
                                                fc_event_seq, fc_prev_vsync, fc_prev_eof,
                                                cam_event == CAM_IN_SUC_EOF_EVENT);
                                fc_integrity_soi(cam_obj, soi_off, queued.enqueued_us);""", 2),
]


# EOI records are collected at the existing consumer rejection site, not in
# the DMA ISR. Keep the first eight; record lengths and queue/counter context,
# not raw frame content. Queue depths are observations at rejection, not at VSYNC.
EOI_EVENT_MARKER = "/* FastCam EOI rejection records. */"
EOI_EVENT_REPLACEMENTS = [
    ("static uint32_t fc_events[2 + FC_EVENT_RECORDS * FC_EVENT_FIELDS];",
     """static uint32_t fc_events[2 + FC_EVENT_RECORDS * FC_EVENT_FIELDS];
/* FastCam EOI rejection records. */
#define FC_EOI_RECORDS 8
#define FC_EOI_FIELDS 8
static uint32_t fc_eoi_events[2 + FC_EOI_RECORDS * FC_EOI_FIELDS];
void fastcam_driver_eoi_events(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_eoi_events, sizeof(fc_eoi_events));
    portEXIT_CRITICAL(&fc_diag_mux);
}
static void fc_eoi_event_reject(cam_obj_t *cam, size_t length)
{
    uint32_t now = (uint32_t)esp_timer_get_time();
    uint32_t dma_pending = uxQueueMessagesWaiting(cam->event_queue);
    uint32_t frames_pending = uxQueueMessagesWaiting(cam->frame_buffer_queue);
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_eoi_events[0];
    if (fc_eoi_events[1] < FC_EOI_RECORDS) {
        uint32_t *r = &fc_eoi_events[2 + FC_EOI_FIELDS * fc_eoi_events[1]++];
        r[0] = length; r[1] = now; r[2] = cam->dma_half_buffer_size;
        r[3] = dma_pending; r[4] = frames_pending;
        r[5] = fc_diag[0]; r[6] = fc_diag[1]; r[7] = fc_diag[2];
    }
    portEXIT_CRITICAL(&fc_diag_mux);
}""", 1),
    ("    memset(fc_events, 0, sizeof(fc_events));",
     "    memset(fc_events, 0, sizeof(fc_events));\n    memset(fc_eoi_events, 0, sizeof(fc_eoi_events));", 1),
    ("fc_integrity_eoi(dma_buffer->len);",
     "fc_integrity_eoi(dma_buffer->len);\n            fc_eoi_event_reject(cam_obj, dma_buffer->len);", 1),
]


def eoi_event_transform(source, undo=False):
    for old, new, count in (reversed(EOI_EVENT_REPLACEMENTS) if undo else EOI_EVENT_REPLACEMENTS):
        old, new = (new, old) if undo else (old, new)
        if source.count(old) != count:
            raise ValueError("Unexpected EOI record site; no changes made")
        source = source.replace(old, new)
    return source


def event_transform(source, undo=False):
    for old, new, count in (reversed(EVENT_REPLACEMENTS) if undo else EVENT_REPLACEMENTS):
        old, new = (new, old) if undo else (old, new)
        if source.count(old) != count:
            raise ValueError("Unexpected event-correlation site; no changes made")
        source = source.replace(old, new)
    return source


def detail_transform(source, undo=False):
    for old, new, count in (reversed(DETAIL_REPLACEMENTS) if undo else DETAIL_REPLACEMENTS):
        old, new = (new, old) if undo else (old, new)
        if source.count(old) != count:
            raise ValueError("Unexpected reject-detail diagnostic site; no changes made")
        source = source.replace(old, new)
    return source


def integrity_transform(source, undo=False):
    patches = reversed(INTEGRITY_REPLACEMENTS) if undo else INTEGRITY_REPLACEMENTS
    for old, new, count in patches:
        old, new = (new, old) if undo else (old, new)
        if source.count(old) != count:
            raise ValueError("Unexpected JPEG integrity diagnostic site; no changes made")
        source = source.replace(old, new)
    return source


def contention_transform(source, undo=False):
    patches = reversed(CONTENTION_REPLACEMENTS) if undo else CONTENTION_REPLACEMENTS
    for old, new, count in patches:
        old, new = (new, old) if undo else (old, new)
        if source.count(old) != count:
            raise ValueError("Unexpected contention diagnostic site; no changes made")
        source = source.replace(old, new)
    return source


def strip_diagnostics(source):
    if EOI_EVENT_MARKER in source:
        source = eoi_event_transform(source, undo=True)
    if EVENT_MARKER in source:
        source = event_transform(source, undo=True)
    if DETAIL_MARKER in source:
        source = detail_transform(source, undo=True)
    if INTEGRITY_MARKER in source:
        source = integrity_transform(source, undo=True)
    if CONTENTION_MARKER in source:
        source = contention_transform(source, undo=True)
    if "/* FastCam boot-lifetime driver diagnostics" not in source:
        return source
    if "uint32_t fc_sample_pending = 0;" in source:
        patches = REPLACEMENTS + SAMPLE_REPLACEMENTS
    elif "FastCam sampled task backlog" in source:
        patches = REPLACEMENTS + LEGACY_SAMPLE_REPLACEMENTS
    else:
        patches = REPLACEMENTS
    for old, new, count in reversed(patches):
        if source.count(new) != count:
            raise ValueError("Unexpected diagnostic patch; no changes made")
        source = source.replace(new, old)
    return source


def transform(source, undo=False, contention=None, integrity=None, detail=None, events=None):
    if events is None:
        events = contention is None and integrity is None and detail is None and EVENT_MARKER in source
    if events:
        if detail is False:
            raise ValueError("Event correlation requires reject-detail diagnostics")
        detail = True
    if detail is None:
        detail = contention is None and integrity is None and DETAIL_MARKER in source
    if detail:
        if integrity is False or contention is False:
            raise ValueError("Reject detail requires integrity diagnostics")
        integrity = True
    if integrity is None:
        integrity = contention is None and INTEGRITY_MARKER in source
    if contention is None:
        contention = integrity or CONTENTION_MARKER in source
    if integrity and not contention:
        raise ValueError("Integrity diagnostics require contention timing")
    stock = strip_diagnostics(source)
    if undo:
        return stock
    for old, new, count in REPLACEMENTS + SAMPLE_REPLACEMENTS:
        if stock.count(old) != count:
            raise ValueError("Unexpected camera diagnostic site; no changes made")
        stock = stock.replace(old, new)
    if contention:
        stock = contention_transform(stock)
    if integrity:
        stock = integrity_transform(stock)
    if detail:
        stock = detail_transform(stock)
    return eoi_event_transform(event_transform(stock)) if events else stock


def main():
    from jpeg_buffer import transform as jpeg_transform
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--undo", action="store_true")
    contention = p.add_mutually_exclusive_group()
    contention.add_argument("--contention", dest="contention", action="store_true", default=None)
    contention.add_argument("--no-contention", dest="contention", action="store_false")
    contention.add_argument("--integrity", action="store_true", help="Contention timing plus JPEG rejection diagnostics")
    contention.add_argument("--integrity-detail", action="store_true", help="Integrity plus bounded rejected-prefix and DMA observations")
    contention.add_argument("--integrity-events", action="store_true", help="Integrity detail plus bounded SOI and EOI rejection records")
    p.add_argument("--driver", type=Path, default=Path("managed_components/espressif__esp32-camera/driver/cam_hal.c"))
    contention.set_defaults(contention=None)
    a = p.parse_args()
    if a.undo and (a.contention is not None or a.integrity or a.integrity_detail or a.integrity_events):
        p.error("--undo removes all diagnostics; do not combine it with a diagnostic mode")
    source = a.driver.read_bytes().decode()
    stock = jpeg_transform(strip_diagnostics(source), undo=True)
    if git_blob_sha(stock) != UPSTREAM_BLOB:
        raise SystemExit("Expected exact upstream v2.1.3 cam_hal.c; no changes made")
    updated = transform(source, a.undo, a.contention,
                        True if a.integrity or a.integrity_detail or a.integrity_events else None,
                        True if a.integrity_detail or a.integrity_events else None,
                        True if a.integrity_events else None)
    if a.check:
        if source != updated:
            raise SystemExit("Driver diagnostics not applied")
    elif source != updated:
        a.driver.write_bytes(updated.encode())
    print("Driver diagnostics removed" if a.undo else
          "Driver diagnostics verified; contention " + ("on" if CONTENTION_MARKER in updated else "off") +
          "; integrity " + ("on" if INTEGRITY_MARKER in updated else "off") +
          "; reject detail " + ("on" if DETAIL_MARKER in updated else "off") +
          "; event correlation " + ("on" if EVENT_MARKER in updated else "off") +
          "; EOI records " + ("on" if EOI_EVENT_MARKER in updated else "off"))


if __name__ == "__main__":
    main()
