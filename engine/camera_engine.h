#pragma once
#include "esp_camera.h"
#include "settings.h"

#ifdef __cplusplus
extern "C" {
#endif

// Extended capture only: retain boot-lifetime counter snapshots at explicit
// owner-held boundaries. No work in the DMA ISR or per-frame hot path.
typedef enum {
    FC_PHASE_BEFORE_INIT, FC_PHASE_AFTER_INIT, FC_PHASE_BEFORE_DVP, FC_PHASE_AFTER_CONFIG,
    FC_PHASE_AFTER_SETTLE, FC_PHASE_CAPTURE_START, FC_PHASE_CAPTURE_END,
    FC_PHASE_BEFORE_RELEASE, FC_PHASE_AFTER_RELEASE, FC_PHASE_COUNT
} fc_capture_phase_t;
typedef struct {
    int64_t time_us;
    uint32_t counters[9];
} fc_capture_phase_sample_t;
typedef struct {
    fc_capture_phase_sample_t samples[FC_PHASE_COUNT];
} fc_capture_trace_t;

typedef struct {
    unsigned camera_warmup_restarts;
    unsigned camera_warmup_recovered;
    unsigned camera_claims;
    unsigned camera_open_ok;
    unsigned camera_init_errors;
    unsigned camera_xclk_errors;
    unsigned camera_sensor_errors;
    unsigned camera_config_errors;
    unsigned camera_warmup_errors;
    unsigned camera_deinit_errors;
    unsigned camera_releases;
    int camera_last_error;
    unsigned camera_framesize_retries;
    unsigned camera_framesize_retry_ok;
    unsigned camera_last_driver_init_error;
    unsigned qs_errors;
    unsigned qs_initial;
    unsigned dqt_initial;
} fc_engine_stats_t;

// One physical camera per firmware. Snapshot runs synchronously under the
// exclusive gate. The adapter owns the storage until it finishes the session.
typedef void (*fc_settings_snapshot_fn)(fc_settings_t *out);
esp_err_t fc_engine_claim(fc_settings_snapshot_fn snapshot, fc_settings_t *settings,
                          bool mjpeg, fc_capture_trace_t *trace, unsigned *quality);
// Only the successful claimant calls close, then finish. Keep the gate held
// between them when writing a final trailer or publishing session telemetry.
void fc_engine_close(fc_capture_trace_t *trace);
void fc_engine_finish(void);
void fc_engine_idle(void);
void fc_engine_stats(fc_engine_stats_t *out);
void fc_engine_sample(fc_capture_trace_t *trace, fc_capture_phase_t phase);
bool fc_engine_set_quality(sensor_t *sensor, unsigned proposal);

// Borrow a driver buffer and return it exactly once before closing.
static inline camera_fb_t *fc_engine_acquire(void) { return esp_camera_fb_get(); }
static inline void fc_engine_return(camera_fb_t *frame) { esp_camera_fb_return(frame); }
static inline sensor_t *fc_engine_sensor(void) { return esp_camera_sensor_get(); }
#ifdef __cplusplus
}
#else
#include <stdatomic.h>
// C-only arbitration for standalone OTA, network benchmarks and idle scans.
extern atomic_bool fc_engine_busy;
#endif
