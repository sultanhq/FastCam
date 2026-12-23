#!/usr/bin/env python3
"""Reversible v23 frame-boundary layer for the pinned event-diagnostic build.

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
#define FC_BOUNDARY_FIELDS 13
#define FC_BOUNDARY_GROUP_WORDS (2 + FC_BOUNDARY_RECORDS * FC_BOUNDARY_FIELDS)
enum { FC_BOUNDARY_SOI, FC_BOUNDARY_EOI, FC_BOUNDARY_STALE, FC_BOUNDARY_GOOD, FC_BOUNDARY_OVERFLOW, FC_BOUNDARY_GROUPS };
typedef struct {
    uint32_t generation, flags, start_vsync, arm_begin, arm_end, first_eof;
    uint32_t end_vsync, end_wait, blocks, bytes;
} fc_boundary_frame_t;
/* Producer owns the active trace. Once queued, the corresponding slot belongs
 * to the framebuffer consumer until cam_give; never publish buffer addresses. */
static fc_boundary_frame_t fc_boundary_active;
static fc_boundary_frame_t fc_boundary_slots[FC_BOUNDARY_SLOTS];
static uint32_t fc_boundary_generation, fc_boundary_vsync;
static uint32_t fc_boundary_stale_total;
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
                        if (frame_pos >= 0 && frame_pos < FC_BOUNDARY_SLOTS) {
                            fc_boundary_slots[frame_pos] = fc_boundary_active;
                        }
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
