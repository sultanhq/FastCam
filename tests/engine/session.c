#include <assert.h>
#include "camera_engine.h"

static unsigned snapshots,opens,closes,gets,returns;
static int quality,divider;
static bool invalid,fail_init,stale_q;
static void snapshot(fc_settings_t *out){
    assert(atomic_load(&fc_engine_busy));
    snapshots++;
    *out=(fc_settings_t){.version=1,.resolution=invalid?7:4,.xclk=24,.fps=15,
        .quality=10,.adaptive_priority=100,.adaptive_max_quality=25};
}
static int set(sensor_t *s,int value){(void)s;(void)value;return 0;}
static int set_q(sensor_t *s,int value){(void)s;if(!stale_q)quality=value;return 0;}
static int read_reg(sensor_t *s,int address,int mask){
    (void)s;(void)mask;
    return address==0x44?quality:address==0xd3?divider:0;
}
static int write_reg(sensor_t *s,int address,int mask,int value){
    (void)s;(void)mask;assert(address==0xd3);divider=value;return 0;
}
sensor_t *esp_camera_sensor_get(void){
    static sensor_t sensor={
        .id={OV2640_PID},.set_special_effect=set,.set_colorbar=set,.set_whitebal=set,
        .set_awb_gain=set,.set_wb_mode=set,.set_exposure_ctrl=set,.set_gain_ctrl=set,
        .set_aec_value=set,.set_agc_gain=set,.set_ae_level=set,.set_brightness=set,
        .set_contrast=set,.set_saturation=set,.set_hmirror=set,.set_vflip=set,
        .set_quality=set_q,.get_reg=read_reg,.set_reg=write_reg};
    return &sensor;
}
esp_err_t esp_camera_init(const camera_config_t *c){
    opens++;
    assert(c->frame_size==FRAMESIZE_UXGA && c->xclk_freq_hz==24000000);
    assert(c->fb_count==3 && c->grab_mode==CAMERA_GRAB_LATEST);
    quality=c->jpeg_quality;divider=12;
    return fail_init?ESP_ERR_INVALID_STATE:ESP_OK;
}
esp_err_t esp_camera_deinit(void){assert(gets==returns);closes++;return ESP_OK;}
static camera_fb_t frame;
camera_fb_t *esp_camera_fb_get(void){gets++;return &frame;}
void esp_camera_fb_return(camera_fb_t *fb){assert(fb==&frame);returns++;}
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
static unsigned starts;
esp_err_t fastcam_camera_init_deferred(const camera_config_t *c){return esp_camera_init(c);}
void fastcam_camera_start_deferred(void){assert(divider==14);starts++;}
#endif

int main(void){
    // Arrange - an external OTA or Wi-Fi owner has already taken the gate.
    fc_settings_t settings;
    unsigned q=99;
    atomic_store(&fc_engine_busy,true);
    // Act - request a new stream.
    int result=fc_engine_claim(snapshot,&settings,true,NULL,&q);
    // Assert - reject before reading settings or touching the driver.
    assert(result==ESP_ERR_INVALID_STATE && !snapshots && !opens && q==99);

    // Arrange - a bad resolution followed by an internal driver failure.
    atomic_store(&fc_engine_busy,false);
    invalid=true;
    // Act - try both, without a manual unlock between them.
    int bad=fc_engine_claim(snapshot,&settings,true,NULL,&q);
    invalid=false;fail_init=true;
    int failed=fc_engine_claim(snapshot,&settings,true,NULL,&q);
    // Assert - invalid settings never reach the driver and errors release the gate.
    assert(bad==ESP_ERR_INVALID_ARG && failed==ESP_FAIL && opens==1);
    assert(!atomic_load(&fc_engine_busy) && !closes && q==99);

    // Arrange - a healthy stream with a competing snapshot request.
    fail_init=false;
    fc_capture_trace_t trace={0};
    // Act - claim, borrow one frame, simulate stale QS, close before the trailer.
    assert(fc_engine_claim(snapshot,&settings,true,&trace,&q)==ESP_OK);
    fc_engine_return(fc_engine_acquire());
    stale_q=true;
    bool changed=fc_engine_set_quality(fc_engine_sensor(),21);
    fc_engine_close(&trace);
    int blocked=fc_engine_claim(snapshot,&settings,false,NULL,&q);
    fc_engine_finish();
    // Assert - warmup plus one frame, ownership through close and readback enforced.
    assert(!changed && gets==4 && returns==4 && closes==1);
    assert(blocked==ESP_ERR_INVALID_STATE && snapshots==3 && !atomic_load(&fc_engine_busy));
    assert(trace.samples[FC_PHASE_AFTER_RELEASE].time_us>trace.samples[FC_PHASE_BEFORE_RELEASE].time_us);
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    assert(q==18 && starts==1);
#else
    assert(q==10);
#endif
    // Arrange - a snapshot after final stream cleanup.
    fc_engine_stats_t stats;
    // Act - open with requested quality and read lifecycle diagnostics.
    assert(fc_engine_claim(snapshot,&settings,false,NULL,&q)==ESP_OK);
    fc_engine_close(NULL);
    fc_engine_finish();
    fc_engine_stats(&stats);
    // Assert - snapshots stay fixed and driver errors remain visible.
    assert(q==10 && stats.camera_claims==3 && stats.camera_open_ok==2);
    assert(stats.camera_releases==2 && stats.camera_init_errors==1 && stats.qs_errors==1);
}
