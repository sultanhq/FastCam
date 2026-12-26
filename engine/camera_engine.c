#include "sdkconfig.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "camera_engine.h"
#include "driver_hooks.h"
#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_log.h"
#include "esp_timer.h"
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
#include "adaptive_quality.h"
#endif
#if CONFIG_FC_UXGA_DVP_DIVIDER > 0
#include "ov2640_timing.h"
#endif

static const char *TAG="fastcam";
atomic_bool fc_engine_busy=false;
// Boot-lifetime, stage-specific camera lifecycle diagnostics. Only the
// serialized camera owner writes these; adapters read atomic counters.
static atomic_uint camera_warmup_restarts=0,camera_warmup_recovered=0;
static atomic_uint camera_claims=0,camera_open_ok=0,camera_init_errors=0;
static atomic_uint camera_xclk_errors=0,camera_sensor_errors=0,camera_config_errors=0;
static atomic_uint camera_warmup_errors=0,camera_deinit_errors=0,camera_releases=0;
static atomic_int camera_last_error=0;
static atomic_uint camera_framesize_retries=0,camera_framesize_retry_ok=0;
static atomic_uint camera_last_driver_init_error=0;
static atomic_uint qs_errors=0,qs_initial=0,dqt_initial=0;

// Each field is an atomic observation. This is not a transaction over all counters.
void fc_engine_stats(fc_engine_stats_t *out){
    out->camera_warmup_restarts=atomic_load(&camera_warmup_restarts);
    out->camera_warmup_recovered=atomic_load(&camera_warmup_recovered);
    out->camera_claims=atomic_load(&camera_claims);
    out->camera_open_ok=atomic_load(&camera_open_ok);
    out->camera_init_errors=atomic_load(&camera_init_errors);
    out->camera_xclk_errors=atomic_load(&camera_xclk_errors);
    out->camera_sensor_errors=atomic_load(&camera_sensor_errors);
    out->camera_config_errors=atomic_load(&camera_config_errors);
    out->camera_warmup_errors=atomic_load(&camera_warmup_errors);
    out->camera_deinit_errors=atomic_load(&camera_deinit_errors);
    out->camera_releases=atomic_load(&camera_releases);
    out->camera_last_error=atomic_load(&camera_last_error);
    out->camera_framesize_retries=atomic_load(&camera_framesize_retries);
    out->camera_framesize_retry_ok=atomic_load(&camera_framesize_retry_ok);
    out->camera_last_driver_init_error=atomic_load(&camera_last_driver_init_error);
    out->qs_errors=atomic_load(&qs_errors);
    out->qs_initial=atomic_load(&qs_initial);
    out->dqt_initial=atomic_load(&dqt_initial);
}
void fc_engine_sample(fc_capture_trace_t *trace,fc_capture_phase_t phase){
    if(!trace)return;
    trace->samples[phase].time_us=esp_timer_get_time();
    if(fastcam_driver_stats)fastcam_driver_stats(trace->samples[phase].counters);
}
// OV2640 DSP bank 0, QS register 0x44. The driver's cached quality is
// updated before the SCCB write, so compare the actual register instead.
static bool fc_check_qs(sensor_t *sensor,unsigned q){
    int value=sensor->get_reg?sensor->get_reg(sensor,0x44,0xff):-1;
    if(value<0 || (unsigned)value!=q){
        atomic_fetch_add(&qs_errors,1);
        return false;
    }
    return true;
}
// Observe the first quantisation segment once during warmup. This bounded
// header walk never alters the driver validation or frame acceptance.
static uint32_t fc_dqt_signature(const uint8_t *p,size_t n){
    if(!p || n<4 || p[0]!=0xff || p[1]!=0xd8)return 0;
    if(n>1024)n=1024;
    for(size_t i=2;i+4<=n;){
        if(p[i++]!=0xff)return 0;
        unsigned marker=p[i++];
        if(marker==0xda || marker==0xd9)return 0;
        size_t size=((size_t)p[i]<<8)|p[i+1];
        if(size<2 || size>n-i)return 0;
        if(marker==0xdb){
            if(size<67)return 0;
            uint32_t signature=2166136261u;
            for(size_t j=2;j<size;++j)signature=(signature^p[i+j])*16777619u;
            return signature;
        }
        i+=size;
    }
    return 0;
}
static esp_err_t camera_open(const fc_settings_t *active,unsigned initial_quality,fc_capture_trace_t *trace,bool *stalled);
static esp_err_t camera_close_driver(void){
    esp_err_t e=esp_camera_deinit();
    if(e!=ESP_OK){
        atomic_fetch_add(&camera_deinit_errors,1);
        ESP_LOGW(TAG,"Camera deinit: %s",esp_err_to_name(e));
    }
    return e;
}
void fc_engine_idle(void){gpio_set_direction(GPIO_NUM_32,GPIO_MODE_OUTPUT);gpio_set_level(GPIO_NUM_32,1);}
// Keep exclusive ownership through a single cold reopen. Only a confirmed
// warmup stall after successful teardown permits another attempt.
static esp_err_t camera_open_owned(const fc_settings_t *active,unsigned quality,bool mjpeg,fc_capture_trace_t *trace){
    bool stalled=false;
    esp_err_t result=camera_open(active,quality,trace,mjpeg && !trace ? &stalled : NULL);
    if(result==ESP_OK || !stalled)return result;
    atomic_fetch_add(&camera_warmup_restarts,1);
    fc_engine_idle();
    vTaskDelay(pdMS_TO_TICKS(100)+1);
    result=camera_open(active,quality,NULL,NULL);
    if(result==ESP_OK)atomic_fetch_add(&camera_warmup_recovered,1);
    return result;
}
bool fc_engine_set_quality(sensor_t *sensor,unsigned proposal){
    return sensor && sensor->set_quality && proposal<=63 &&
        sensor->set_quality(sensor,(int)proposal)==0 && fc_check_qs(sensor,proposal);
}

esp_err_t fc_engine_claim(fc_settings_snapshot_fn snapshot,fc_settings_t *active,
                          bool mjpeg,fc_capture_trace_t *trace,unsigned *quality){
    if(!snapshot || !active || !quality)return ESP_ERR_INVALID_ARG;
    bool expected=false;
    if(!atomic_compare_exchange_strong(&fc_engine_busy,&expected,true))return ESP_ERR_INVALID_STATE;
    snapshot(active);
    if(!fc_settings_valid(active)){
        atomic_store(&fc_engine_busy,false);
        return ESP_ERR_INVALID_ARG;
    }
    unsigned initial_quality=(unsigned)active->quality;
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    initial_quality=fc_adaptive_link_seed(mjpeg,(unsigned)active->resolution,
        (unsigned)active->fps,initial_quality,(unsigned)active->adaptive_max_quality,
        (unsigned)active->adaptive_priority);
#ifdef CONFIG_FC_ADAPTIVE_STARTUP
    if(active->adaptive_priority<75)
        initial_quality=fc_adaptive_start_quality(active->adaptive_priority>0,mjpeg,
            (unsigned)active->resolution,(unsigned)active->fps,initial_quality,
            (unsigned)active->adaptive_max_quality);
#endif
#elif defined(CONFIG_FC_ADAPTIVE_STARTUP)
    initial_quality=fc_adaptive_start_quality(true,mjpeg,(unsigned)active->resolution,
        (unsigned)active->fps,initial_quality,CONFIG_FC_ADAPTIVE_MAX_QUALITY);
#else
    (void)mjpeg;
#endif
    atomic_store(&qs_initial,0);atomic_store(&dqt_initial,0);
    atomic_fetch_add(&camera_claims,1);
    esp_err_t e=camera_open_owned(active,initial_quality,mjpeg,trace);
    if(e!=ESP_OK){
        atomic_store(&camera_last_error,e);
        ESP_LOGE(TAG,"Camera init: %s",esp_err_to_name(e));
        fc_engine_idle();atomic_store(&fc_engine_busy,false);
        return e==ESP_ERR_INVALID_STATE?ESP_FAIL:e;
    }
    atomic_fetch_add(&camera_open_ok,1);
    *quality=initial_quality;
    return ESP_OK;
}

void fc_engine_close(fc_capture_trace_t *trace){
    fc_engine_sample(trace,FC_PHASE_BEFORE_RELEASE);
    camera_close_driver();fc_engine_idle();
    fc_engine_sample(trace,FC_PHASE_AFTER_RELEASE);
    atomic_fetch_add(&camera_releases,1);
}
void fc_engine_finish(void){
    atomic_store(&fc_engine_busy,false);
}

static esp_err_t camera_open(const fc_settings_t *active,unsigned initial_quality,fc_capture_trace_t *trace,bool *stalled){
    camera_config_t c={.pin_pwdn=32,.pin_reset=-1,.pin_xclk=0,.pin_sccb_sda=26,.pin_sccb_scl=27,.pin_d7=35,.pin_d6=34,.pin_d5=39,.pin_d4=36,.pin_d3=21,.pin_d2=19,.pin_d1=18,.pin_d0=5,.pin_vsync=25,.pin_href=23,.pin_pclk=22,.xclk_freq_hz=active->xclk*1000000,.ledc_timer=LEDC_TIMER_0,.ledc_channel=LEDC_CHANNEL_0,.pixel_format=PIXFORMAT_JPEG,.jpeg_quality=(int)initial_quality,.fb_count=CONFIG_FC_BUFFERS,.fb_location=CAMERA_FB_IN_PSRAM,.grab_mode=CONFIG_FC_BUFFERS>1?CAMERA_GRAB_LATEST:CAMERA_GRAB_WHEN_EMPTY};
    const framesize_t sizes[]={FRAMESIZE_VGA,FRAMESIZE_SVGA,FRAMESIZE_XGA,FRAMESIZE_HD,FRAMESIZE_UXGA,FRAMESIZE_CIF,FRAMESIZE_QVGA};c.frame_size=sizes[active->resolution];
    fc_engine_sample(trace,FC_PHASE_BEFORE_INIT);
    const bool deferred=fastcam_camera_init_deferred && fastcam_camera_start_deferred;
    esp_err_t err=deferred?fastcam_camera_init_deferred(&c):esp_camera_init(&c);
    if(err!=ESP_OK){
        atomic_fetch_add(&camera_init_errors,1);
        atomic_store(&camera_last_driver_init_error,(unsigned)err);
        ESP_LOGE(TAG,"Driver init failed: %s (0x%x)",esp_err_to_name(err),(unsigned)err);
        // The pinned driver has already deinitialized on a frame-size error.
        // Retry the entire claim once, with a powered-down sensor, not a
        // partially programmed register sequence. Keep the failed attempt visible.
        if(err==ESP_ERR_CAMERA_FAILED_TO_SET_FRAME_SIZE && deferred){
            atomic_fetch_add(&camera_framesize_retries,1);
            fc_engine_idle();
            vTaskDelay(pdMS_TO_TICKS(100));
            err=fastcam_camera_init_deferred(&c);
            if(err==ESP_OK)atomic_fetch_add(&camera_framesize_retry_ok,1);
            else{
                atomic_fetch_add(&camera_init_errors,1);
                atomic_store(&camera_last_driver_init_error,(unsigned)err);
                ESP_LOGE(TAG,"Driver init retry failed: %s (0x%x)",esp_err_to_name(err),(unsigned)err);
            }
        }
        if(err!=ESP_OK)return err;
    }
    fc_engine_sample(trace,FC_PHASE_AFTER_INIT);
    if(active->xclk>20){
    // LEDC reports the configured average frequency, not measured pulse widths.
    uint32_t actual=ledc_get_freq(LEDC_LOW_SPEED_MODE,LEDC_TIMER_0);
    if(!actual || actual>24000000){ESP_LOGE(TAG,"XCLK outside rated range: %u",(unsigned)actual);atomic_fetch_add(&camera_xclk_errors,1);camera_close_driver();return ESP_ERR_NOT_SUPPORTED;}
    ESP_LOGI(TAG,"Experimental fractional XCLK: %u Hz",(unsigned)actual);
    }
    sensor_t *sensor=esp_camera_sensor_get();
    if(!sensor || sensor->id.PID!=OV2640_PID){atomic_fetch_add(&camera_sensor_errors,1);camera_close_driver();return ESP_ERR_NOT_SUPPORTED;}
    // Explicitly restore neutral effects and automatic gain/exposure/white balance after each wake.
    int rc=0;
    rc |= sensor->set_special_effect(sensor,0);
    rc |= sensor->set_colorbar(sensor,0);
    rc |= sensor->set_whitebal(sensor,active->auto_wb);
    rc |= sensor->set_awb_gain(sensor,active->auto_wb);
    rc |= sensor->set_wb_mode(sensor,active->wb_mode);
    rc |= sensor->set_exposure_ctrl(sensor,active->auto_exposure);
    rc |= sensor->set_gain_ctrl(sensor,active->auto_gain);
    if(!active->auto_exposure)rc |= sensor->set_aec_value(sensor,active->aec_value);
    if(!active->auto_gain)rc |= sensor->set_agc_gain(sensor,active->agc_gain);
    rc |= sensor->set_ae_level(sensor,active->ae_level);
    rc |= sensor->set_brightness(sensor,active->brightness);
    rc |= sensor->set_contrast(sensor,active->contrast);
    rc |= sensor->set_saturation(sensor,active->saturation);
    rc |= sensor->set_hmirror(sensor,active->hmirror);
    rc |= sensor->set_vflip(sensor,active->vflip);
    if(rc){atomic_fetch_add(&camera_config_errors,1);ESP_LOGE(TAG,"Sensor colour/exposure configuration failed");camera_close_driver();return ESP_FAIL;}
    fc_engine_sample(trace,FC_PHASE_BEFORE_DVP);
#if CONFIG_FC_UXGA_DVP_DIVIDER > 0
    if(active->resolution==4 && active->xclk==24){
        int result=fc_uxga_dvp_divider(sensor,CONFIG_FC_UXGA_DVP_DIVIDER);
        if(result!=FC_TIMING_APPLIED){
            atomic_fetch_add(&camera_config_errors,1);
            ESP_LOGE(TAG,"UXGA DVP experiment rejected (%d)",result);
            camera_close_driver();return ESP_FAIL;
        }
        ESP_LOGI(TAG,"Experimental UXGA DVP divider: %d",CONFIG_FC_UXGA_DVP_DIVIDER);
    }
#endif
    fc_engine_sample(trace,FC_PHASE_AFTER_CONFIG);
    // Settle sensor output before arming capture in the patched driver.
    // Stock builds still discard buffered startup frames.
    vTaskDelay(pdMS_TO_TICKS(1000));
    if(!fc_check_qs(sensor,initial_quality)){
        atomic_fetch_add(&camera_config_errors,1);
        camera_close_driver();return ESP_FAIL;
    }
    atomic_store(&qs_initial,initial_quality+1);
    fc_engine_sample(trace,FC_PHASE_AFTER_SETTLE);
    if(deferred)fastcam_camera_start_deferred();
    const bool monitor=stalled && deferred && fastcam_driver_warmup;
    if(monitor)fastcam_driver_warmup(true);
    // v24: require a consecutive clean warmup, not just N returned buffers.
    // Rejected marker/overflow events remain counted; no extra settling delay
    // or sensor register changes. The deadline bounds starting additional gets;
    // a single driver fb_get has its existing 4-second timeout.
    unsigned clean=0;
    const bool verified_warmup=fastcam_driver_arm && fastcam_driver_stats && fastcam_driver_stale_boundary;
    const unsigned attempts=verified_warmup?CONFIG_FC_BUFFERS*2+3:CONFIG_FC_BUFFERS;
    const int64_t deadline=esp_timer_get_time()+6000000;
    for(unsigned i=0;i<attempts && clean<CONFIG_FC_BUFFERS;i++){
        if(verified_warmup && esp_timer_get_time()>=deadline)break;
        uint32_t before[9],after[9];
        uint32_t stale_before=0;
        if(verified_warmup){
            fastcam_driver_stats(before);
            stale_before=fastcam_driver_stale_boundary();
        }
        camera_fb_t *fb=esp_camera_fb_get();
        if(!fb)break;
        if(i==0)atomic_store(&dqt_initial,fc_dqt_signature(fb->buf,fb->len));
        esp_camera_fb_return(fb);
        bool fault=false;
        if(verified_warmup){
            fastcam_driver_stats(after);
            for(unsigned k=0;k<6;k++)if(after[k]!=before[k])fault=true;
            if(fastcam_driver_stale_boundary()!=stale_before)fault=true;
        }
        clean=fault?0:clean+1;
    }
    bool long_stall=monitor && fastcam_driver_warmup(false);
    if(clean<CONFIG_FC_BUFFERS){
        atomic_fetch_add(&camera_warmup_errors,1);
        ESP_LOGE(TAG,"Camera warmup did not produce a clean frame run (%u)",clean);
        esp_err_t closed=camera_close_driver();
        if(long_stall && closed==ESP_OK)*stalled=true;
        return ESP_FAIL;
    }
    return ESP_OK;
}
