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
/* Per claim: task core, priority, number stored, then four slow starts.
 * ISR core is stable for the lifetime of the shared GPIO service. */
static uint32_t fc_v28[35], fc_v28_gpio_cpu;
void fastcam_driver_v28(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_v28, sizeof(fc_v28));
    portEXIT_CRITICAL(&fc_diag_mux);
    out[35] = __atomic_load_n(&fc_v28_gpio_cpu, __ATOMIC_RELAXED);
}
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
    if (bucket == 5 && fc_v28[2] < 4) {
        uint32_t *record = fc_v28 + 3 + 8 * fc_v28[2]++;
        record[0] = fc_boundary_active.generation;
        record[1] = sender;
        memcpy(record + 2, stages, sizeof(stages));
    }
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
/* One atomic word published by the video owner. Record at fault observation,
 * never sample the heap or call the socket layer from the camera task. */
static uint32_t fc_tx_live, fc_tx_events[FC_BOUNDARY_GROUPS * FC_BOUNDARY_RECORDS];
void fastcam_driver_tx_state(uint32_t state)
{
    __atomic_store_n(&fc_tx_live, state, __ATOMIC_RELAXED);
}
void fastcam_driver_tx_events(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_tx_events, sizeof(fc_tx_events));
    portEXIT_CRITICAL(&fc_diag_mux);
}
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
        fc_tx_events[kind * FC_BOUNDARY_RECORDS + group[1]] =
            __atomic_load_n(&fc_tx_live, __ATOMIC_RELAXED);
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
static uint32_t fc_v25_resync;
/* Single consumer, enabled explicitly around a stream's warmup gets only.
 * A good JPEG or a short-gap reject breaks the consecutive failure run. */
static unsigned fc_v27_long_run;
static bool fc_v27_warming;
bool fastcam_driver_warmup(bool active)
{
    bool stalled = fc_v27_warming && fc_v27_long_run >= 6;
    fc_v27_warming = active;
    fc_v27_long_run = 0;
    return stalled;
}
void fastcam_driver_v25(uint32_t *out)
{
    portENTER_CRITICAL(&fc_diag_mux);
    memcpy(out, fc_v25, sizeof(fc_v25));
    portEXIT_CRITICAL(&fc_diag_mux);
}
static bool fc_v25_take_resync(void)
{
    /* A pending request is still consumed exactly once under the diagnostics
     * lock. Avoid that cross-core spinlock on every healthy VSYNC. */
    if (!__atomic_load_n(&fc_v25_resync, __ATOMIC_ACQUIRE)) return false;
    portENTER_CRITICAL(&fc_diag_mux);
    bool take = __atomic_load_n(&fc_v25_resync, __ATOMIC_RELAXED);
    if (take) {
        __atomic_store_n(&fc_v25_resync, 0, __ATOMIC_RELAXED);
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
    fc_v27_long_run = (fc_v27_warming && long_gap) ? fc_v27_long_run + 1 : 0;
    if (long_gap) {
        ++fc_v25[0];
        if (++fc_v25_eoi_run >= 3 && !__atomic_load_n(&fc_v25_resync, __ATOMIC_RELAXED) && fc_v25[1] < 3) {
            __atomic_store_n(&fc_v25_resync, 1, __ATOMIC_RELEASE);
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
    memset(fc_tx_events, 0, sizeof(fc_tx_events));
    fastcam_driver_tx_state(0);
    memset(fc_v28, 0, sizeof(fc_v28));
    fc_v28[0] = fc_task_cpu;
    fc_v28[1] = fc_task_priority;
    __atomic_store_n(&fc_v28_gpio_cpu, 0, __ATOMIC_RELAXED);
    memset(fc_v25, 0, sizeof(fc_v25));
    fc_v25_eoi_run = 0;
    __atomic_store_n(&fc_v25_resync, 0, __ATOMIC_RELAXED);"""),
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
                fc_v27_long_run = 0;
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


# v26: check producer ownership and stop the physical transfer at the observed
# VSYNC, before the task wakes. No larger ring, queue, framebuffer or stack.
V26_JPEG = r"""
/* OV2640 baseline sequential JPEG: validate marker structure and dimensions,
 * then find the FIRST unstuffed EOI in entropy data. APP/table payloads are
 * length-delimited; literal FF00 and ordered restart markers are legal.
 * A word-at-a-time scan avoids a byte branch on ordinary entropy data.
 * This is not a Huffman decoder; arbitrary bit errors can still be legal. */
static int fc_v26_jpeg_end(const uint8_t *p, size_t n, unsigned width, unsigned height)
{
    if (n < 4 || p[0] != 0xff || p[1] != 0xd8) return -1;
    size_t i = 2;
    bool sof = false, scan = false, entropy = false, restart = false;
    unsigned components = 0, next_restart = 0;
    while (i < n) {
        if (scan) {
            while (i < n && ((uintptr_t)(p+i) & 3) && p[i] != 0xff) { ++i; entropy = true; }
            /* Alignment loop can also stop early on a marker. Promise
             * word alignment to Xtensa only on the aligned branch. */
            while (n-i >= 4 && !((uintptr_t)(p+i) & 3)) {
                uint32_t w;
                __builtin_memcpy(&w, __builtin_assume_aligned(p+i, 4), 4);
                uint32_t x = ~w;
                if ((x - 0x01010101u) & ~x & 0x80808080u) break;
                i += 4; entropy = true;
            }
            while (i < n && p[i] != 0xff) { ++i; entropy = true; }
        }
        if (i >= n || p[i++] != 0xff) return -1;
        while (i < n && p[i] == 0xff) ++i;
        if (i >= n) return -1;
        unsigned marker = p[i++];
        if (scan) {
            if (marker == 0) { entropy = true; continue; }
            if (marker >= 0xd0 && marker <= 0xd7 && restart && entropy &&
                marker == 0xd0 + next_restart) {
                next_restart = (next_restart + 1) & 7; entropy = false; continue;
            }
            return marker == 0xd9 && entropy ? (int)(i-2) : -1;
        }
        if (n-i < 2) return -1;
        size_t len = ((size_t)p[i] << 8) | p[i+1];
        if (len < 2 || len > n-i) return -1;
        switch (marker) {
        case 0xc0: /* SOF0 */
            if (sof || len < 11 || p[i+2] != 8 ||
                (((unsigned)p[i+3]<<8)|p[i+4]) != height ||
                (((unsigned)p[i+5]<<8)|p[i+6]) != width) return -1;
            components = p[i+7];
            if ((components != 1 && components != 3) || len != 8+3*components) return -1;
            sof = true;
            break;
        case 0xda: /* SOS */
            if (!sof || len != 6+2*components || p[i+2] != components ||
                p[i+len-3] != 0 || p[i+len-2] != 63 || p[i+len-1] != 0) return -1;
            scan = true;
            break;
        case 0xdd: /* DRI */
            if (len != 4) return -1;
            restart = p[i+2] || p[i+3];
            break;
        case 0xc4: case 0xdb: case 0xfe: /* DHT, DQT, COM */
            break;
        default:
            if (marker < 0xe0 || marker > 0xef) return -1;
        }
        i += len;
    }
    return -1;
}
"""
EDITS += [
    ("typedef struct { cam_event_t event; uint32_t enqueued_us; uint32_t generation; } fc_timed_event_t;",
     "typedef struct { cam_event_t event; uint32_t enqueued_us; uint32_t generation; uint32_t raw, enabled, running; } fc_timed_event_t;"),
    ("    fc_timed_event_t queued = {cam_event, sender_us, generation};",
     """    fc_timed_event_t queued = {.event=cam_event, .enqueued_us=sender_us, .generation=generation};
    if (cam_event == CAM_VSYNC_EVENT) {
        queued.raw=fc_v26_end[0]; queued.enabled=fc_v26_end[1]; queued.running=fc_v26_end[2];
    }"""),
    ("static void fc_abort_frame(cam_obj_t *cam)\n{\n    portENTER_CRITICAL(&fc_recovery_mux);",
     """static bool fc_v26_active;
static void fc_abort_frame(cam_obj_t *cam)
{
    portENTER_CRITICAL(&fc_recovery_mux);
    fc_v26_active = false;"""),
    ("static uint32_t fc_boundary_generation, fc_boundary_vsync;",
     """static uint32_t fc_boundary_generation, fc_boundary_vsync;
/* ISR and task share these fields only under fc_recovery_mux. Count the
 * in-flight copy as outstanding until the task finishes it. */
static uint32_t fc_v26_produced, fc_v26_consumed, fc_v26_node, fc_v26_step;
static uint32_t fc_v26_end[3]; /* written under mux, copied into VSYNC event */
static uint32_t fc_v26[3]; /* lifetime: descriptor, ring, structure */
static uint32_t fc_v27_detached;
uint32_t fastcam_driver_detached(void)
{
    return __atomic_load_n(&fc_v27_detached, __ATOMIC_RELAXED);
}
bool fastcam_driver_pressure(void)
{
    portENTER_CRITICAL(&fc_recovery_mux);
    bool busy = fc_v26_active && fc_v26_produced - fc_v26_consumed >= 2;
    portEXIT_CRITICAL(&fc_recovery_mux);
    return busy;
}
void fastcam_driver_v26(uint32_t *out)
{
    portENTER_CRITICAL(&fc_recovery_mux);
    memcpy(out, fc_v26, sizeof(fc_v26));
    portEXIT_CRITICAL(&fc_recovery_mux);
}
static inline __attribute__((always_inline)) bool fc_v26_room(uint32_t produced, uint32_t consumed, unsigned blocks)
{
    /* Leave one block for the DMA writer. Stop before it can lap a copy. */
    return blocks > 1 && produced-consumed < blocks-1;
}"""),
    ("            started = ll_cam_start(cam_obj, *frame_pos);",
     """            fc_v26_produced = fc_v26_consumed = 0;
            fc_v26_step = cam_obj->dma_node_buffer_size ?
                cam_obj->dma_half_buffer_size / cam_obj->dma_node_buffer_size : 0;
            fc_v26_node = fc_v26_step ? fc_v26_step-1 : 0;
            fc_v26_active = cam_obj->jpeg_mode && !cam_obj->psram_mode &&
                fc_v26_step && cam_obj->dma && cam_obj->dma_half_buffer_cnt > 1;
            started = ll_cam_start(cam_obj, *frame_pos);
            if (!started) fc_v26_active = false;"""),
    ("""    uint32_t epoch = fc_epoch();
    /* Sample before waiting on the recovery mux. An old ISR already in
       flight or already queued must not advance the replacement DMA ring. */
    uint32_t sender_us = (uint32_t)esp_timer_get_time();
    portENTER_CRITICAL_ISR(&fc_recovery_mux);
    if (fc_recovery_requested() || epoch != fc_epoch()) {
        ++fc_recovery_stats[2];
        portEXIT_CRITICAL_ISR(&fc_recovery_mux);
        return;
    }""",
     """    /* Caller holds the same mux from hardware status read through enqueue.
       Recovery and rearm cannot split observation from publication. */
    uint32_t sender_us = (uint32_t)esp_timer_get_time();
    if (fc_recovery_requested() || generation != fc_boundary_gen()) {
        ++fc_recovery_stats[2];
        return;
    }"""),
    ("""        __atomic_store_n(&fc_recovery_pending, 1, __ATOMIC_RELAXED);
        portEXIT_CRITICAL_ISR(&fc_recovery_mux);
#if CAM_LOG_SPAM_EVERY_FRAME""",
     """        fc_v26_active = false;
        __atomic_store_n(&fc_recovery_pending, 1, __ATOMIC_RELAXED);
#if CAM_LOG_SPAM_EVERY_FRAME"""),
    ("""    } else {
        portEXIT_CRITICAL_ISR(&fc_recovery_mux);
    }
}

void IRAM_ATTR fastcam_dma_send_stamped(cam_obj_t *cam, BaseType_t *awoken, uint32_t generation)
{
    fc_send_stamped(cam, CAM_IN_SUC_EOF_EVENT, awoken, generation);
}
void IRAM_ATTR ll_cam_send_event(cam_obj_t *cam, cam_event_t event, BaseType_t *awoken)
{
    fc_send_stamped(cam, event, awoken, fc_boundary_gen());
}""",
     """    }
}

/* EOF address comes from I2S IN_EOF_DES_ADDR while status is locked.
 * Compare the ring-relative hardware descriptor identity (same 20-bit
 * address representation used to arm I2S). Missing/coalesced completions
 * must never silently advance cnt into the wrong DMA block. */
void IRAM_ATTR fastcam_dma_send_stamped(cam_obj_t *cam, BaseType_t *awoken, uint32_t generation,
                                      uint32_t addr)
{
    if (cam->jpeg_mode && !cam->psram_mode) {
        if (!fc_v26_active || fc_recovery_requested()) return;
        bool descriptor_ok = (addr & 0xfffffu) ==
            ((uintptr_t)&cam->dma[fc_v26_node] & 0xfffffu);
        bool room = fc_v26_room(fc_v26_produced, fc_v26_consumed, cam->dma_half_buffer_cnt);
        if (!descriptor_ok || !room) {
            if (!descriptor_ok) ++fc_v26[0];
            if (!room) ++fc_v26[1];
            portENTER_CRITICAL_ISR(&fc_diag_mux);
            ++fc_diag[0];
            portEXIT_CRITICAL_ISR(&fc_diag_mux);
            ll_cam_stop(cam);
            fc_v26_active = false;
            __atomic_store_n(&fc_recovery_pending, 1, __ATOMIC_RELAXED);
            /* Wake a blocked producer even if there is no queued backlog. */
            fc_timed_event_t wake = {.event=CAM_IN_SUC_EOF_EVENT, .enqueued_us=(uint32_t)esp_timer_get_time(), .generation=generation};
            (void)xQueueSendFromISR(cam->event_queue, &wake, awoken);
            return;
        }
        ++fc_v26_produced;
        fc_v26_node += fc_v26_step;
        if (fc_v26_node >= cam->dma_node_cnt) fc_v26_node = fc_v26_step-1;
    }
    fc_send_stamped(cam, CAM_IN_SUC_EOF_EVENT, awoken, generation);
}
void IRAM_ATTR fastcam_dma_vsync_stamped(cam_obj_t *cam, BaseType_t *awoken,
                                       uint32_t generation, uint32_t raw,
                                       uint32_t enabled, uint32_t running)
{
    /* The low-level ISR has already queued any latched EOF and stopped RX.
     * Preserve the pre-stop register observation for v25 diagnostics. */
    __atomic_store_n(&fc_v28_gpio_cpu, 1u + xPortGetCoreID(), __ATOMIC_RELAXED);
    fc_v26_end[0]=raw; fc_v26_end[1]=enabled; fc_v26_end[2]=running;
    fc_v26_active = false;
    fc_send_stamped(cam, CAM_VSYNC_EVENT, awoken, generation);
}
void IRAM_ATTR ll_cam_send_event(cam_obj_t *cam, cam_event_t event, BaseType_t *awoken)
{
    portENTER_CRITICAL_ISR(&fc_recovery_mux);
    fc_send_stamped(cam, event, awoken, fc_boundary_gen());
    portEXIT_CRITICAL_ISR(&fc_recovery_mux);
}"""),
    ("""                            cam_obj->dma_half_buffer_size, fc_sample_start != 0, false);
                    } else {""",
     """                            cam_obj->dma_half_buffer_size, fc_sample_start != 0, false);
                        portENTER_CRITICAL(&fc_recovery_mux);
                        ++fc_v26_consumed;
                        bool copy_fault = fc_recovery_requested();
                        portEXIT_CRITICAL(&fc_recovery_mux);
                        if (copy_fault) { fc_abort_frame(cam_obj); cnt = 0; continue; }
                    } else {"""),
    ("""                        frame_buffer_event->len += fc_timed_copy(cam_obj,
                            &frame_buffer_event->buf[frame_buffer_event->len],
                            &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size],
                            cam_obj->dma_half_buffer_size, fc_sample_start != 0, false);
                        portENTER_CRITICAL(&fc_recovery_mux);
                        ++fc_v26_consumed;
                        bool copy_fault = fc_recovery_requested();
                        portEXIT_CRITICAL(&fc_recovery_mux);
                        if (copy_fault) { fc_abort_frame(cam_obj); cnt = 0; continue; }""",
     """                        /* Single producer task. With another event waiting, detach
                         * the packed block into the existing internal tail scratch.
                         * Release the ring slot only after the last DMA read and
                         * before a potentially stalled PSRAM write. */
                        bool detach = cam_obj->jpeg_mode && cam_obj->dma_half_buffer_size == 8192 &&
                            pixels_per_dma == sizeof(fc_tail) && uxQueueMessagesWaiting(cam_obj->event_queue);
                        uint8_t *dst = frame_buffer_event->buf + frame_buffer_event->len;
                        size_t copied = fc_timed_copy(cam_obj, detach ? fc_tail : dst,
                            &cam_obj->dma_buffer[(cnt % cam_obj->dma_half_buffer_cnt) * cam_obj->dma_half_buffer_size],
                            cam_obj->dma_half_buffer_size, fc_sample_start != 0, false);
                        portENTER_CRITICAL(&fc_recovery_mux);
                        ++fc_v26_consumed;
                        bool copy_fault = fc_recovery_requested();
                        portEXIT_CRITICAL(&fc_recovery_mux);
                        if (copy_fault) { fc_abort_frame(cam_obj); cnt = 0; continue; }
                        if (detach) {
                            memcpy(dst, fc_tail, copied);
                            __atomic_store_n(&fc_v27_detached, fastcam_driver_detached()+1, __ATOMIC_RELAXED);
                        }
                        frame_buffer_event->len += copied;"""),
    ("""                        fastcam_dma_end_snapshot(&fc_boundary_active.irq_raw,
                            &fc_boundary_active.irq_enabled, &fc_boundary_active.rx_running);""",
     """                        fc_boundary_active.irq_raw = queued.raw;
                        fc_boundary_active.irq_enabled = queued.enabled;
                        fc_boundary_active.rx_running = queued.running;"""),
    ("""                                    cnt--;
                                } else {
                                    uint32_t tail_begin""",
     """                                    fc_abort_frame(cam_obj); /* never publish truncated full buffer */
                                    cnt = 0;
                                    continue;
                                } else {
                                    uint32_t tail_begin"""),
    ("        cam_event = queued.event;",
     """        if (__atomic_load_n(&fc_shutdown, __ATOMIC_ACQUIRE)) continue;
        cam_event = queued.event;"""),
    ("                        fc_integrity_inc(9); /* VSYNC without a complete EOF block */",
     """                        fc_integrity_inc(9); /* VSYNC without a complete EOF block */
                        fc_diag_inc(4); /* incomplete JPEG; no candidate to validate */"""),
    ("""            cam_give(dma_buffer);
            continue; /* wait for another frame */""",
     """            cam_give(dma_buffer);
            /* Two runs of three long-silence rejects. Permit a cold
             * restart before the four-second get timeout. Never deliver
             * a rejected frame or reset a running stream here. */
            if (fc_v27_warming && fc_v27_long_run >= 6) return NULL;
            continue; /* wait for another frame */"""),
    # Guard publication from incomplete/overwritten DMA and malformed JPEG.
    ("static void cam_task(void *arg)\n{", V26_JPEG+"\nstatic void cam_task(void *arg)\n{"),
    ("""                offset_e = cam_verify_jpeg_eoi(dma_buffer->buf, dma_buffer->len, false);""",
     """                offset_e = fc_v26_jpeg_end(dma_buffer->buf, dma_buffer->len,
                                             cam_obj->width, cam_obj->height);
                if (offset_e < 0) {
                    portENTER_CRITICAL(&fc_recovery_mux);
                    ++fc_v26[2];
                    portEXIT_CRITICAL(&fc_recovery_mux);
                }"""),
    ("""#if CAM_LOG_SPAM_EVERY_FRAME
        ESP_DRAM_LOGD(TAG, "EV-%s-OVF", cam_event==CAM_IN_SUC_EOF_EVENT ? "EOF" : "VSYNC");
#else
        static uint16_t ovf_cnt = 0;
        CAM_WARN_THROTTLE(ovf_cnt,
                          cam_event==CAM_IN_SUC_EOF_EVENT ? "EV-EOF-OVF" : "EV-VSYNC-OVF");
#endif""",
     "        /* Exact overflow counters replace logging inside the ISR mux. */"),
]

EDITS += [
    ("    unsigned fc_sample_seq = 0;",
     """    const uint32_t fc_task_cpu = 1u + xPortGetCoreID();
    const uint32_t fc_task_priority = uxTaskPriorityGet(NULL);
    unsigned fc_sample_seq = 0;"""),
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
