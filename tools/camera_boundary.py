#!/usr/bin/env python3
"""Reversible v23/v24 frame-boundary layer for the pinned event-diagnostic build.

Applied only after v22 camera_lifecycle + integrity-events. Capture timestamps
are observations at the driver event sender/task, not measured sensor pin edges.
No extra SCCB transactions, JPEG scans, DMA geometry or capture-rate changes.
"""
MARKER = "/* FastCam frame boundary correlation v23. */"
EVENT_MARKER = "/* FastCam EOI rejection records. */"
EDITS = [
    ("typedef struct { cam_event_t event; uint32_t enqueued_us; } fc_timed_event_t;",
     "typedef struct { cam_event_t event; uint32_t enqueued_us; uint32_t generation; } fc_timed_event_t;"),
    ("static bool cam_start_frame(int * frame_pos)",
     """/* FastCam frame boundary correlation v23. */
#define FC_BOUNDARY_SLOTS 8
#define FC_BOUNDARY_RECORDS 4
#define FC_BOUNDARY_FIELDS 14
#define FC_BOUNDARY_GROUP_WORDS (2 + FC_BOUNDARY_RECORDS * FC_BOUNDARY_FIELDS)
enum { FC_BOUNDARY_SOI, FC_BOUNDARY_EOI, FC_BOUNDARY_STALE, FC_BOUNDARY_GOOD, FC_BOUNDARY_OVERFLOW, FC_BOUNDARY_GROUPS };
typedef struct {
    uint32_t generation, flags, start_vsync, arm_begin, arm_end, first_eof;
    uint32_t end_vsync, end_wait, blocks, bytes, last_eof;
} fc_boundary_frame_t;
/* Producer owns the active trace. Once queued, the corresponding slot belongs
 * to the framebuffer consumer until cam_give; never publish buffer addresses. */
static fc_boundary_frame_t fc_boundary_active;
static fc_boundary_frame_t fc_boundary_slots[FC_BOUNDARY_SLOTS];
static uint32_t fc_boundary_generation, fc_boundary_vsync;
static uint32_t fc_boundary_stale_total;
static uint32_t fc_arm_dequeued, fc_arm_tail_us;
static uint32_t fc_arm_stats[16]; /* per-claim samples, buckets, peaks, paths */
/* Buckets: <=250, <=500, <=1000, <=2000, <=3000, >3000 us. */
static void fc_arm_record(uint32_t sender, uint32_t dequeue, uint32_t lock_begin,
                          uint32_t begin, uint32_t end, uint32_t tail)
{
    uint32_t total = begin - sender;
    unsigned bucket = total <= 250 ? 0 : total <= 500 ? 1 :
                      total <= 1000 ? 2 : total <= 2000 ? 3 : total <= 3000 ? 4 : 5;
    uint32_t stages[] = {total, dequeue - sender, lock_begin - dequeue,
                         begin - lock_begin, end - begin, tail};
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_arm_stats[0];
    ++fc_arm_stats[1 + bucket];
    for (unsigned i = 0; i < 6; ++i)
        if (stages[i] > fc_arm_stats[7+i]) fc_arm_stats[7+i] = stages[i];
    portEXIT_CRITICAL(&fc_diag_mux);
}
void fastcam_driver_arm(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_arm_stats, sizeof(fc_arm_stats));
    portEXIT_CRITICAL(&fc_diag_mux);
}
uint32_t fastcam_driver_stale_boundary(void)
{
    portENTER_CRITICAL(&fc_diag_mux);
    uint32_t total = fc_boundary_stale_total;
    portEXIT_CRITICAL(&fc_diag_mux);
    return total;
}
static void fc_arm_path(unsigned index)
{
    portENTER_CRITICAL(&fc_diag_mux);
    ++fc_arm_stats[index];
    portEXIT_CRITICAL(&fc_diag_mux);
}
static unsigned fc_boundary_good_count;
static uint32_t fc_boundary_records[FC_BOUNDARY_GROUPS * FC_BOUNDARY_GROUP_WORDS];

static inline __attribute__((always_inline)) uint32_t fc_boundary_gen(void)
{
    return __atomic_load_n(&fc_boundary_generation, __ATOMIC_RELAXED);
}
void fastcam_driver_boundary(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    out[0] = fc_boundary_stale_total;
    memcpy(out + 1, fc_boundary_records, sizeof(fc_boundary_records));
    portEXIT_CRITICAL(&fc_diag_mux);
}
static void fc_boundary_record(unsigned kind, const fc_boundary_frame_t *f,
                               uint32_t observed_gen, uint32_t event_us, uint32_t pending)
{
    portENTER_CRITICAL(&fc_diag_mux);
    if (kind == FC_BOUNDARY_STALE) ++fc_boundary_stale_total;
    uint32_t *group = &fc_boundary_records[kind * FC_BOUNDARY_GROUP_WORDS];
    ++group[0];
    if (group[1] < FC_BOUNDARY_RECORDS) {
        uint32_t *r = &group[2 + FC_BOUNDARY_FIELDS * group[1]++];
        r[0] = f->generation; r[1] = f->flags;
        r[2] = (f->flags & 1) ? f->arm_begin - f->start_vsync : 0;
        r[3] = (f->flags & 1) ? f->arm_end - f->arm_begin : 0;
        r[4] = (f->flags & 2) ? f->first_eof - f->arm_begin : 0;
        r[5] = (f->flags & 4) ? f->end_vsync - f->start_vsync : 0;
        r[6] = f->end_wait; r[7] = f->blocks; r[8] = f->bytes;
        r[9] = event_us; r[10] = observed_gen; r[11] = f->start_vsync;
        r[12] = pending;
        r[13] = (f->flags & 6) == 6 ? f->end_vsync - f->last_eof : 0;
    }
    portEXIT_CRITICAL(&fc_diag_mux);
}
static void fc_boundary_fb(cam_obj_t *cam, camera_fb_t *fb, unsigned kind)
{
    /* While this framebuffer is still owned by cam_take. Keep only the
       first four good references per claim; failures remain independently bounded. */
    if (kind == FC_BOUNDARY_GOOD && fc_boundary_good_count++ >= FC_BOUNDARY_RECORDS) return;
    uint32_t pending = uxQueueMessagesWaiting(cam->event_queue);
    for (unsigned i = 0; i < cam->frame_cnt && i < FC_BOUNDARY_SLOTS; ++i) {
        if (&cam->frames[i].fb == fb) {
            fc_boundary_record(kind, &fc_boundary_slots[i],
                               fc_boundary_slots[i].generation, (uint32_t)esp_timer_get_time(), pending);
            return;
        }
    }
    /* Missing metadata cannot be confused with a measured zero interval. */
    fc_boundary_frame_t unavailable = {0};
    unavailable.bytes = fb->len;
    fc_boundary_record(kind, &unavailable, 0, (uint32_t)esp_timer_get_time(), pending);
}
static bool cam_start_frame(int * frame_pos)"""),
    ("        bool started = !fc_recovery_requested() && ll_cam_start(cam_obj, *frame_pos);",
     """        bool started = false;
        if (!fc_recovery_requested()) {
            uint32_t generation = fc_boundary_gen() + 1;
            __atomic_store_n(&fc_boundary_generation, generation, __ATOMIC_RELAXED);
            uint32_t begin = (uint32_t)esp_timer_get_time();
            started = ll_cam_start(cam_obj, *frame_pos);
            uint32_t end = (uint32_t)esp_timer_get_time();
            fc_boundary_active = (fc_boundary_frame_t){
                .generation = generation, .flags = started ? 1U : 0U,
                .start_vsync = fc_boundary_vsync, .arm_begin = begin, .arm_end = end,
            };
        }"""),
    ("    uint32_t epoch = fc_epoch();\n    portENTER_CRITICAL_ISR(&fc_recovery_mux);",
     """    uint32_t epoch = fc_epoch();
    /* Sample before waiting on the recovery mux. An old ISR already in
       flight or already queued must not advance the replacement DMA ring. */
    uint32_t generation = fc_boundary_gen();
    portENTER_CRITICAL_ISR(&fc_recovery_mux);"""),
    ("    fc_timed_event_t queued = {cam_event, (uint32_t)esp_timer_get_time()};",
     "    fc_timed_event_t queued = {cam_event, (uint32_t)esp_timer_get_time(), generation};"),
    ("    memset(fc_eoi_events, 0, sizeof(fc_eoi_events));",
     """    memset(fc_eoi_events, 0, sizeof(fc_eoi_events));
    memset(fc_boundary_records, 0, sizeof(fc_boundary_records));
    fc_boundary_good_count = 0;"""),
    ("        if (cam_event == CAM_VSYNC_EVENT) fc_last_vsync = fc_event_seq;",
     """        if (cam_event == CAM_VSYNC_EVENT) {
            fc_last_vsync = fc_event_seq;
            fc_boundary_vsync = queued.enqueued_us;
        }"""),
    ("                if (cam_event == CAM_IN_SUC_EOF_EVENT) {",
     """                if (queued.generation != fc_boundary_active.generation) {
                    /* Proven old software event; do not copy or terminate a
                       replacement DMA frame using an obsolete boundary. */
                    fc_boundary_active.blocks = cnt;
                    fc_boundary_active.bytes = frame_buffer_event->len;
                    if (cam_event == CAM_VSYNC_EVENT) fc_boundary_active.flags |= 8;
                    fc_boundary_record(FC_BOUNDARY_STALE, &fc_boundary_active,
                                       queued.generation, queued.enqueued_us,
                                       uxQueueMessagesWaiting(cam_obj->event_queue));
                    fc_abort_frame(cam_obj);
                    cnt = 0;
                    continue;
                }
                if (cam_event == CAM_IN_SUC_EOF_EVENT) {
                    if (!(fc_boundary_active.flags & 2)) {
                        fc_boundary_active.first_eof = queued.enqueued_us;
                        fc_boundary_active.flags |= 2;
                    }"""),
    ("if (soi_off != 0) { fc_diag_inc(3);",
     """if (soi_off != 0) { fc_diag_inc(3);
                                fc_boundary_active.blocks = cnt + 1;
                                fc_boundary_active.bytes = frame_buffer_event->len;
                                fc_boundary_record(FC_BOUNDARY_SOI, &fc_boundary_active,
                                                   queued.generation, queued.enqueued_us,
                                       uxQueueMessagesWaiting(cam_obj->event_queue));""", 2),
    ("                    //DBG_PIN_SET(1);\n                    ll_cam_stop(cam_obj);",
     """                    //DBG_PIN_SET(1);
                    ll_cam_stop(cam_obj);
                    fc_boundary_active.end_vsync = queued.enqueued_us;
                    fc_boundary_active.end_wait = fc_dequeued_us - queued.enqueued_us;
                    fc_boundary_active.blocks = cnt; /* completed EOF events before final copy */
                    fc_boundary_active.flags |= 4;"""),
    ("                        //send frame",
     """                        /* Metadata is frozen before publishing the pointer. */
                        fc_boundary_active.bytes = frame_buffer_event->len;
                        //send frame"""),
    ("        if (fc_recovery_requested()) {\n            fc_abort_frame(cam_obj);",
     """        if (fc_recovery_requested()) {
            fc_boundary_frame_t fault = {0};
            if (cam_obj->state == CAM_STATE_READ_BUF) {
                fault = fc_boundary_active;
                fault.blocks = cnt;
                fault.bytes = cam_obj->frames[frame_pos].fb.len;
            }
            fc_boundary_record(FC_BOUNDARY_OVERFLOW, &fault, queued.generation,
                               (uint32_t)esp_timer_get_time(), uxQueueMessagesWaiting(cam_obj->event_queue));
            fc_abort_frame(cam_obj);"""),
    ("                        if (fc_recovery_requested()) {\n                            fc_abort_frame(cam_obj);",
     """                        if (fc_recovery_requested()) {
                            fc_boundary_active.bytes = frame_buffer_event->len;
                            fc_boundary_record(FC_BOUNDARY_OVERFLOW, &fc_boundary_active,
                                               queued.generation, (uint32_t)esp_timer_get_time(),
                                               uxQueueMessagesWaiting(cam_obj->event_queue));
                            fc_abort_frame(cam_obj);"""),
    ("                dma_buffer->len = offset_e + JPEG_EOI_MARKER_LEN;",
     """                if (fc_boundary_good_count < FC_BOUNDARY_RECORDS)
                    fc_boundary_fb(cam_obj, dma_buffer, FC_BOUNDARY_GOOD);
                dma_buffer->len = offset_e + JPEG_EOI_MARKER_LEN;"""),
    ("            fc_eoi_event_reject(cam_obj, dma_buffer->len);",
     """            fc_eoi_event_reject(cam_obj, dma_buffer->len);
            fc_boundary_fb(cam_obj, dma_buffer, FC_BOUNDARY_EOI);"""),
]


# v24: keep old framebuffer ownership until publication; preserve the stopped
# DMA ring's final bytes in internal RAM before resetting it. Only use the
# staging path for the measured classic ESP32 8 KiB -> 2 KiB JPEG geometry.
EDITS += [
    ("        portENTER_CRITICAL(&fc_recovery_mux);\n        bool started = false;",
     "        uint32_t lock_begin = (uint32_t)esp_timer_get_time();\n        portENTER_CRITICAL(&fc_recovery_mux);\n        bool started = false;"),
    ("        if(started){\n            // Vsync the frame manually",
     """        if(started){
            fc_arm_record(fc_boundary_vsync, fc_arm_dequeued, lock_begin,
                          fc_boundary_active.arm_begin, fc_boundary_active.arm_end, fc_arm_tail_us);
            // Vsync the frame manually"""),
    ("    uint32_t generation = fc_boundary_gen();\n    portENTER_CRITICAL_ISR",
     """    uint32_t generation = fc_boundary_gen();
    uint32_t sender_us = (uint32_t)esp_timer_get_time();
    portENTER_CRITICAL_ISR"""),
    ("fc_timed_event_t queued = {cam_event, (uint32_t)esp_timer_get_time(), generation};",
     "fc_timed_event_t queued = {cam_event, sender_us, generation};"),
    ("    memset(fc_boundary_records, 0, sizeof(fc_boundary_records));",
     """    memset(fc_boundary_records, 0, sizeof(fc_boundary_records));
    memset(fc_arm_stats, 0, sizeof(fc_arm_stats));"""),
    ("            fc_boundary_vsync = queued.enqueued_us;",
     """            fc_boundary_vsync = queued.enqueued_us;
            fc_arm_dequeued = fc_dequeued_us;
            fc_arm_tail_us = 0;"""),
    ("                    if (!(fc_boundary_active.flags & 2)) {",
     """                    fc_boundary_active.last_eof = queued.enqueued_us;
                    if (!(fc_boundary_active.flags & 2)) {"""),
    ("    int cnt = 0;\n    int frame_pos = 0;",
     """    /* Static internal BSS, not task stack or a new runtime allocation. */
    static uint8_t fc_tail[2048] __attribute__((aligned(4)));
    int cnt = 0;
    int frame_pos = 0;"""),
    ("                    fc_boundary_active.flags |= 4;",
     """                    fc_boundary_active.flags |= 4;
                    const int completed_pos = frame_pos;
                    int next_pos = frame_pos;
                    bool armed = false;
                    size_t staged = 0;"""),
    ("""                                    frame_buffer_event->len += fc_timed_copy(cam_obj,
                                        &frame_buffer_event->buf[frame_buffer_event->len],
                                        &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size],
                                        cam_obj->dma_half_buffer_size, fc_sample_start != 0, true);""",
     """                                    uint32_t tail_begin = (uint32_t)esp_timer_get_time();
                                    const uint8_t *tail = &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size];
                                    if (cam_obj->dma_half_buffer_size == 8192 &&
                                        pixels_per_dma == sizeof(fc_tail)) {
                                        staged = fc_timed_copy(cam_obj, fc_tail, tail,
                                            cam_obj->dma_half_buffer_size, fc_sample_start != 0, true);
                                    } else {
                                        frame_buffer_event->len += fc_timed_copy(cam_obj,
                                            &frame_buffer_event->buf[frame_buffer_event->len], tail,
                                            cam_obj->dma_half_buffer_size, fc_sample_start != 0, true);
                                    }
                                    fc_arm_tail_us = (uint32_t)esp_timer_get_time() - tail_begin;"""),
    ("""                        //send frame
                        if(!cam_obj->frames[frame_pos].en && xQueueSend""",
     """                        /* Freeze the final length before arming. The tail is already
                         * detached from the DMA ring; only the old PSRAM write remains. */
                        fc_boundary_active.bytes += staged;
                        if (completed_pos >= 0 && completed_pos < FC_BOUNDARY_SLOTS)
                            fc_boundary_slots[completed_pos] = fc_boundary_active;
                        if (cam_obj->jpeg_mode && !cam_obj->psram_mode &&
                            !cam_obj->frames[completed_pos].en) {
                            armed = cam_start_frame(&next_pos);
                        }
                        if (!armed && fc_recovery_requested()) {
                            cam_obj->frames[completed_pos].en = 1;
                            fc_abort_frame(cam_obj);
                            cnt = 0;
                            continue;
                        }
                        if (staged) {
                            memcpy(frame_buffer_event->buf + frame_buffer_event->len, fc_tail, staged);
                            frame_buffer_event->len += staged;
                        }
                        //send frame
                        if(!cam_obj->frames[completed_pos].en && xQueueSend"""),
    ("                                    cam_obj->frames[frame_pos].en = 1;\n                                    ESP_CAMERA_ETS_PRINTF(DRAM_STR(\"cam_hal: FBQ-SND",
     "                                    cam_obj->frames[completed_pos].en = 1;\n                                    ESP_CAMERA_ETS_PRINTF(DRAM_STR(\"cam_hal: FBQ-SND"),
    ("                                cam_obj->frames[frame_pos].en = 1;\n                                ESP_CAMERA_ETS_PRINTF(DRAM_STR(\"cam_hal: FBQ-RCV",
     "                                cam_obj->frames[completed_pos].en = 1;\n                                ESP_CAMERA_ETS_PRINTF(DRAM_STR(\"cam_hal: FBQ-RCV"),
    ("""                    if(!cam_start_frame(&frame_pos)){
                        cam_obj->state = CAM_STATE_IDLE;
                    } else {
                        cam_obj->frames[frame_pos].fb.len = 0;
                    }
                    cnt = 0;""",
     """                    if (armed) {
                        frame_pos = next_pos;
                        cam_obj->frames[frame_pos].fb.len = 0;
                        fc_arm_path(13); /* early arm */
                    } else if (!cam_start_frame(&frame_pos)) {
                        cam_obj->state = CAM_STATE_IDLE;
                        fc_arm_path(15); /* no buffer or recovery pending */
                    } else {
                        cam_obj->frames[frame_pos].fb.len = 0;
                        fc_arm_path(14); /* fallback after publication */
                    }
                    cnt = 0;"""),
]

# v25: retain a hardware observation from the ending generation, not the
# replacement DMA transfer. Recovery is requested by the JPEG consumer but
# applied only by the producer at a subsequent VSYNC.
EDITS += [
    ("    uint32_t end_vsync, end_wait, blocks, bytes, last_eof;",
     "    uint32_t end_vsync, end_wait, blocks, bytes, last_eof;\n    uint32_t irq_raw, irq_enabled, rx_running, end_pending;\n    uint32_t tail_nodes, tail_owned, tail_empty, tail_invalid;"),
    ("static unsigned fc_boundary_good_count;",
     """extern void fastcam_dma_end_snapshot(uint32_t *raw, uint32_t *enabled, uint32_t *running);
static uint32_t fc_v25[20];
static unsigned fc_v25_eoi_run;
static bool fc_v25_resync;
void fastcam_driver_v25(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_v25, sizeof(fc_v25));
    portEXIT_CRITICAL(&fc_diag_mux);
}
static bool fc_v25_take_resync(void)
{
    portENTER_CRITICAL(&fc_diag_mux);
    bool take = fc_v25_resync;
    if (take) {
        fc_v25_resync = false;
        ++fc_v25[2];
    }
    portEXIT_CRITICAL(&fc_diag_mux);
    return take;
}
static void fc_v25_tail_nodes(cam_obj_t *cam, fc_boundary_frame_t *f, unsigned cnt)
{
    /* Inspect only the ending DMA block after stop, before ring rearm.
       Descriptors can retain previous contents: observations, not proof
       that the sensor transmitted these bytes in this generation. */
    if (cam->psram_mode || !cam->dma || !cam->dma_node_buffer_size ||
        !cam->dma_half_buffer_cnt) return;
    size_t count = cam->dma_half_buffer_size / cam->dma_node_buffer_size;
    size_t first = (cnt % cam->dma_half_buffer_cnt) * count;
    for (size_t i = 0; i < count && i < 4 && first+i < cam->dma_node_cnt; ++i) {
        const volatile lldesc_t *d = &cam->dma[first+i];
        unsigned length=d->length, size=d->size;
        ++f->tail_nodes;
        f->tail_owned += d->owner != 0;
        f->tail_empty += length == 0;
        f->tail_invalid += length > size;
    }
}
static void fc_v25_eoi(const fc_boundary_frame_t *f)
{
    /* A long quiet interval alone is not a fault: short valid JPEGs are
       legal. Ask for a fresh boundary only after three actual EOI rejects. */
    uint32_t gap = f->end_vsync - f->last_eof;
    uint32_t span = f->end_vsync - f->start_vsync;
    bool long_gap = (f->flags & 7) == 7 && gap > 20000 && gap > span / 2 && gap <= span;
    portENTER_CRITICAL(&fc_diag_mux);
    if ((f->flags & 16) && fc_v25[5]++ == 0) {
        fc_v25[6] = f->generation;
        fc_v25[7] = f->irq_raw;
        fc_v25[8] = f->irq_enabled;
        fc_v25[9] = f->rx_running;
        fc_v25[10] = gap;
        fc_v25[11] = span;
        fc_v25[12] = f->bytes;
        fc_v25[13] = f->blocks;
        fc_v25[14] = f->end_pending;
        fc_v25[15] = f->arm_begin - f->start_vsync;
        fc_v25[16] = f->tail_nodes;
        fc_v25[17] = f->tail_owned;
        fc_v25[18] = f->tail_empty;
        fc_v25[19] = f->tail_invalid;
    }
    if (long_gap) {
        ++fc_v25[0];
        if (++fc_v25_eoi_run >= 3 && !fc_v25_resync && fc_v25[1] < 3) {
            fc_v25_resync = true;
            ++fc_v25[1];
            fc_v25_eoi_run = 0;
        }
    } else {
        fc_v25_eoi_run = 0;
    }
    portEXIT_CRITICAL(&fc_diag_mux);
}
static unsigned fc_boundary_good_count;"""),
    ("            fc_boundary_record(kind, &fc_boundary_slots[i],",
     """            if (kind == FC_BOUNDARY_EOI) fc_v25_eoi(&fc_boundary_slots[i]);
            fc_boundary_record(kind, &fc_boundary_slots[i],"""),
    ("    memset(fc_arm_stats, 0, sizeof(fc_arm_stats));",
     """    memset(fc_arm_stats, 0, sizeof(fc_arm_stats));
    memset(fc_v25, 0, sizeof(fc_v25));
    fc_v25_eoi_run = 0;
    fc_v25_resync = false;"""),
    ("        DBG_PIN_SET(1);\n        switch (cam_obj->state)",
     """        if (cam_event == CAM_VSYNC_EVENT && fc_v25_take_resync()) {
            fc_abort_frame(cam_obj);
            cnt = 0;
            continue; /* discard backlog and wait for a genuinely new VSYNC */
        }
        DBG_PIN_SET(1);
        switch (cam_obj->state)"""),
    ("            fc_arm_record(fc_boundary_vsync, fc_arm_dequeued, lock_begin,",
     """            if (fc_boundary_active.arm_begin - fc_boundary_vsync > 2000) {
                portENTER_CRITICAL(&fc_diag_mux);
                ++fc_v25[4];
                portEXIT_CRITICAL(&fc_diag_mux);
            }
            fc_arm_record(fc_boundary_vsync, fc_arm_dequeued, lock_begin,"""),
    ("                    fc_abort_frame(cam_obj);\n                    cnt = 0;\n                    continue;\n                }\n                if (cam_event == CAM_IN_SUC_EOF_EVENT)",
     """                    /* An old EOF whose sender timestamp precedes the
                       new arm cannot be a completion of the new DMA ring.
                       Count it, but do not stop that otherwise valid frame.
                       Ambiguous EOF and all stale VSYNC still force recovery. */
                    if (cam_event == CAM_IN_SUC_EOF_EVENT &&
                        (int32_t)(queued.enqueued_us - fc_boundary_active.arm_begin) < 0) {
                        portENTER_CRITICAL(&fc_diag_mux);
                        ++fc_v25[3];
                        portEXIT_CRITICAL(&fc_diag_mux);
                        continue;
                    }
                    fc_abort_frame(cam_obj);
                    cnt = 0;
                    continue;
                }
                if (cam_event == CAM_IN_SUC_EOF_EVENT)"""),
    ("                    //DBG_PIN_SET(1);\n                    ll_cam_stop(cam_obj);\n                    fc_boundary_active.end_vsync",
     """                    //DBG_PIN_SET(1);
                    portENTER_CRITICAL(&fc_recovery_mux);
                    /* Only sample registers for unusual EOF silence, before
                       stop/reset changes them. No extra GPIO or SCCB polling. */
                    if ((fc_boundary_active.flags & 2) &&
                        queued.enqueued_us - fc_boundary_active.last_eof > 20000) {
                        fastcam_dma_end_snapshot(&fc_boundary_active.irq_raw,
                            &fc_boundary_active.irq_enabled, &fc_boundary_active.rx_running);
                        fc_boundary_active.flags |= 16;
                        fc_boundary_active.end_pending = uxQueueMessagesWaiting(cam_obj->event_queue);
                    }
                    ll_cam_stop(cam_obj);
                    portEXIT_CRITICAL(&fc_recovery_mux);
                    if (fc_boundary_active.flags & 16)
                        fc_v25_tail_nodes(cam_obj, &fc_boundary_active, cnt);
                    fc_boundary_active.end_vsync"""),
    ("                        if (!armed && fc_recovery_requested()) {",
     """                        if (fc_recovery_requested()) { /* even after early arm */"""),
    ("                        //send frame\n                        if(!cam_obj->frames[completed_pos].en",
     """                        /* The replacement may have overflowed during
                           tail publication. Do not publish either candidate
                           if recovery is already pending. */
                        if (fc_recovery_requested()) {
                            cam_obj->frames[completed_pos].en = 1;
                            fc_abort_frame(cam_obj);
                            cnt = 0;
                            continue;
                        }
                        //send frame
                        if(!cam_obj->frames[completed_pos].en"""),
    ("            if (offset_e >= 0) {\n                /* Only one camera consumer.",
     """            if (offset_e >= 0) {
                fc_v25_eoi_run = 0; /* consecutive rejected JPEGs only */
                /* Only one camera consumer."""),
    ("void IRAM_ATTR ll_cam_send_event(cam_obj_t *cam, cam_event_t cam_event, BaseType_t * HPTaskAwoken)\n{\n    uint32_t epoch = fc_epoch();",
     """/* Stamp before the low-level ISR reads/clears the DMA interrupt.
       A previously entered ISR must not relabel its EOF after rearm. */
uint32_t IRAM_ATTR fastcam_dma_generation(void)
{
    portENTER_CRITICAL_ISR(&fc_recovery_mux);
    return fc_boundary_gen();
}
void IRAM_ATTR fastcam_dma_snapshot_done(void)
{
    portEXIT_CRITICAL_ISR(&fc_recovery_mux);
}
static void IRAM_ATTR fc_send_stamped(cam_obj_t *cam, cam_event_t cam_event,
                                      BaseType_t *HPTaskAwoken, uint32_t generation)
{
    uint32_t epoch = fc_epoch();"""),
    ("    uint32_t generation = fc_boundary_gen();\n    uint32_t sender_us = (uint32_t)esp_timer_get_time();",
     "    uint32_t sender_us = (uint32_t)esp_timer_get_time();"),
    ("//Copy fram from DMA dma_buffer to fram dma_buffer",
     """void IRAM_ATTR fastcam_dma_send_stamped(cam_obj_t *cam, BaseType_t *awoken, uint32_t generation)
{
    fc_send_stamped(cam, CAM_IN_SUC_EOF_EVENT, awoken, generation);
}
void IRAM_ATTR ll_cam_send_event(cam_obj_t *cam, cam_event_t event, BaseType_t *awoken)
{
    fc_send_stamped(cam, event, awoken, fc_boundary_gen());
}

//Copy fram from DMA dma_buffer to fram dma_buffer"""),

]


def transform(source, undo=False):
    """Caller verifies the exact normalized upstream hash."""
    for edit in (reversed(EDITS) if undo else EDITS):
        old, new = edit[:2]
        count = edit[2] if len(edit) == 3 else 1
        a, b = (new, old) if undo else (old, new)
        if source.count(a) != count:
            raise ValueError("Unexpected frame boundary patch anchor")
        source = source.replace(a, b, count)
    return source
