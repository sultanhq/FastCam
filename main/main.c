#include <stdio.h>
#include <string.h>
#include <stdatomic.h>
#include <inttypes.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_camera.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_http_server.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "esp_heap_caps.h"
#include "nvs_flash.h"
#include "fastcam.h"
#if defined(CONFIG_FC_TIMING_DIAGNOSTICS) || ((CONFIG_FC_RESOLUTION == 3 || CONFIG_FC_RESOLUTION == 4) && CONFIG_FC_HD_DVP_DIV < 12)
#include "ov2640_timing.h"
#endif
#include "driver/ledc.h"
#include "driver/gpio.h"
#include "esp_system.h"
#include "freertos/semphr.h"
#include <stdlib.h>
static const char *TAG="fastcam";
static atomic_bool busy=false;
static atomic_uint frames=0, failures=0;
static atomic_uint bytes_kib=0;
static size_t byte_remainder=0;
static atomic_uint stream_mfps=0, stream_bps=0, cpu0=0, cpu1=0;
static atomic_bool cpu_valid=false;
static atomic_int temperature_tenths=0;
static atomic_bool temperature_valid=false;
extern uint8_t temprature_sens_read(void);
static void telemetry_task(void *arg){
    (void)arg;
    uint32_t old_frames=atomic_load(&frames),old_kib=atomic_load(&bytes_kib);
    int64_t old_time=esp_timer_get_time();
#if CONFIG_FREERTOS_GENERATE_RUN_TIME_STATS && CONFIG_FREERTOS_USE_TRACE_FACILITY
    uint64_t previous[2]={0};bool have_previous=false;
#endif
    for(;;){
        vTaskDelay(pdMS_TO_TICKS(10000));
        int64_t now=esp_timer_get_time(),elapsed=now-old_time;
        uint32_t f=atomic_load(&frames),k=atomic_load(&bytes_kib);
        if(elapsed>0){
            atomic_store(&stream_mfps,(unsigned)((uint64_t)(f-old_frames)*1000000000ULL/elapsed));
            atomic_store(&stream_bps,(unsigned)((uint64_t)(k-old_kib)*8192000000ULL/elapsed));
        }
        old_frames=f;old_kib=k;old_time=now;
        uint8_t raw=temprature_sens_read();
        int temp=((int)raw-32)*50/9;
        // Original ESP32 ROM reading is uncalibrated; 128 is a known invalid constant.
        atomic_store(&temperature_tenths,temp);
        atomic_store(&temperature_valid,raw!=128 && raw!=0 && raw!=255 && temp>=-400 && temp<=1250);
#if CONFIG_FREERTOS_GENERATE_RUN_TIME_STATS && CONFIG_FREERTOS_USE_TRACE_FACILITY
        TaskStatus_t info[2];bool valid=have_previous&&elapsed>0;
        for(unsigned core=0;core<2;core++){
            vTaskGetInfo(xTaskGetIdleTaskHandleForCore(core),&info[core],pdFALSE,eInvalid);
            uint64_t value=info[core].ulRunTimeCounter;
            // 32-bit ESP timer wraps; do not report a sample across a counter reset.
            if(value<previous[core])valid=false;
            uint64_t delta=value>=previous[core]?value-previous[core]:0;
            if(delta>(uint64_t)elapsed)delta=elapsed;
            atomic_store(core?&cpu1:&cpu0,(unsigned)(100-delta*100/(elapsed>0?elapsed:1)));
            previous[core]=value;
        }
        have_previous=true;atomic_store(&cpu_valid,valid);
#endif
    }
}

static atomic_uint capture_avg=0, parse_avg=0, send_avg=0, quality_now=CONFIG_FC_QUALITY;
#ifdef CONFIG_FC_ADAPT_QUALITY
static unsigned observe_count,quality_cooldown;
#endif
static void avg_update(atomic_uint *value,uint32_t sample){
    unsigned old=atomic_load(value);
    atomic_store(value,old ? (unsigned)(((uint64_t)old*7+sample)/8) : sample);
}
void fc_observe(uint32_t capture_us,uint32_t parse_us,uint32_t send_us){
    avg_update(&capture_avg,capture_us);avg_update(&parse_avg,parse_us);avg_update(&send_avg,send_us);
#ifdef CONFIG_FC_ADAPT_QUALITY
    // Only the RTSP task calls this, after returning the frame to the driver.
    if(++observe_count<CONFIG_FC_FPS)return;
    observe_count=0;
    if(quality_cooldown){quality_cooldown--;return;}
    unsigned q=atomic_load(&quality_now),next=q;
    unsigned budget=1000000/CONFIG_FC_FPS;
    unsigned tx=atomic_load(&send_avg);
    unsigned cap=atomic_load(&capture_avg),parse=atomic_load(&parse_avg);
    if(tx>budget*65/100 && cap+parse+tx>budget*90/100 && q<CONFIG_FC_QUALITY_LIMIT)next=q+1;
    else if(tx<budget*35/100 && cap+parse+tx<budget*70/100 && q>CONFIG_FC_QUALITY)next=q-1;
    sensor_t *sensor=esp_camera_sensor_get();
    if(next!=q && sensor){
        if(sensor->set_quality(sensor,next)==0)atomic_store(&quality_now,next);
        quality_cooldown=4;
    }
#endif
}
static esp_err_t camera_open(void);
static esp_err_t snapshot(httpd_req_t *r);
static void camera_idle(void){gpio_set_direction(GPIO_NUM_32,GPIO_MODE_OUTPUT);gpio_set_level(GPIO_NUM_32,1);}
bool fc_claim(void){bool expected=false;if(!atomic_compare_exchange_strong(&busy,&expected,true))return false;esp_err_t e=camera_open();if(e!=ESP_OK){ESP_LOGE(TAG,"Camera init: %s",esp_err_to_name(e));camera_idle();atomic_store(&busy,false);return false;}atomic_store(&capture_avg,0);atomic_store(&parse_avg,0);atomic_store(&send_avg,0);atomic_store(&quality_now,CONFIG_FC_QUALITY);
#ifdef CONFIG_FC_ADAPT_QUALITY
observe_count=quality_cooldown=0;
#endif
return true;}
void fc_release(void){esp_err_t e=esp_camera_deinit();if(e!=ESP_OK)ESP_LOGW(TAG,"Camera deinit: %s",esp_err_to_name(e));camera_idle();atomic_store(&busy,false);}
void fc_count(size_t n,bool ok){if(ok){atomic_fetch_add(&frames,1);byte_remainder+=n;atomic_fetch_add(&bytes_kib,(unsigned)(byte_remainder/1024));byte_remainder%=1024;}else atomic_fetch_add(&failures,1);}
void fc_pace(int64_t start){int64_t left=1000000/CONFIG_FC_FPS-(esp_timer_get_time()-start);if(left>0){TickType_t t=pdMS_TO_TICKS((left+999)/1000);vTaskDelay(t?t:1);}}
static esp_err_t status(httpd_req_t *r){char s[2048];wifi_ap_record_t ap={0};int rss=esp_wifi_sta_get_ap_info(&ap)==ESP_OK?ap.rssi:0;
    snprintf(s,sizeof s,"fastcam_stream_active %d\nfastcam_frames_total %u\nfastcam_failed_frames_total %u\nfastcam_jpeg_kib_total %u\nfastcam_free_heap_bytes %u\nfastcam_free_psram_bytes %u\nfastcam_wifi_rssi_dbm %d\nfastcam_uptime_seconds %" PRId64 "\nfastcam_capture_wait_ewma_us %u\nfastcam_jpeg_parse_ewma_us %u\nfastcam_send_ewma_us %u\nfastcam_jpeg_quality_setting %u\nfastcam_largest_internal_block_bytes %u\n",atomic_load(&busy),atomic_load(&frames),atomic_load(&failures),atomic_load(&bytes_kib),(unsigned)esp_get_free_heap_size(),(unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),rss,esp_timer_get_time()/1000000,atomic_load(&capture_avg),atomic_load(&parse_avg),atomic_load(&send_avg),atomic_load(&quality_now),(unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
    size_t used=strlen(s);
    snprintf(s+used,sizeof s-used,"fastcam_cpu_temperature_valid %d\nfastcam_cpu_usage_valid %d\nfastcam_stream_fps %.3f\nfastcam_jpeg_bitrate_bps %u\nfastcam_cpu_frequency_mhz %d\nfastcam_free_internal_heap_bytes %u\nfastcam_min_free_internal_heap_bytes %u\n",atomic_load(&temperature_valid),atomic_load(&cpu_valid),atomic_load(&stream_mfps)/1000.0,atomic_load(&stream_bps),CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ,(unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT),(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
    used=strlen(s);if(atomic_load(&temperature_valid))snprintf(s+used,sizeof s-used,"fastcam_cpu_temperature_celsius %.1f\n",atomic_load(&temperature_tenths)/10.0);
    used=strlen(s);if(atomic_load(&cpu_valid))snprintf(s+used,sizeof s-used,"fastcam_cpu0_usage_percent %u\nfastcam_cpu1_usage_percent %u\n",atomic_load(&cpu0),atomic_load(&cpu1));
    httpd_resp_set_type(r,"text/plain; version=0.0.4");return httpd_resp_sendstr(r,s);}
static SemaphoreHandle_t led_lock;
static unsigned led_level;
static int64_t led_deadline;
static esp_err_t led_set(unsigned percent){
    esp_err_t e=ledc_set_duty(LEDC_HIGH_SPEED_MODE,LEDC_CHANNEL_1,percent*1023/100);
    if(e==ESP_OK)e=ledc_update_duty(LEDC_HIGH_SPEED_MODE,LEDC_CHANNEL_1);
    if(e==ESP_OK){led_level=percent;led_deadline=percent?esp_timer_get_time()+CONFIG_FC_LED_TIMEOUT*1000000LL:0;}
    return e;
}
static void led_watch(void *arg){(void)arg;for(;;){vTaskDelay(pdMS_TO_TICKS(500));xSemaphoreTake(led_lock,portMAX_DELAY);if(led_deadline&&esp_timer_get_time()>=led_deadline)led_set(0);xSemaphoreGive(led_lock);}}
static esp_err_t led_get(httpd_req_t *r){char out[80];xSemaphoreTake(led_lock,portMAX_DELAY);unsigned level=led_level;xSemaphoreGive(led_lock);snprintf(out,sizeof out,"{\"brightness\":%u,\"max_brightness\":%d}",level,CONFIG_FC_LED_MAX);httpd_resp_set_type(r,"application/json");return httpd_resp_sendstr(r,out);}
static esp_err_t led_post(httpd_req_t *r){
    char auth[128],body[12];size_t len=strlen(CONFIG_FC_LED_TOKEN);
    if(!len||len>=sizeof auth||httpd_req_get_hdr_value_str(r,"X-FastCam-Token",auth,sizeof auth)!=ESP_OK||strcmp(auth,CONFIG_FC_LED_TOKEN)){httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"LED control disabled or invalid token");}
    if(r->content_len==0||r->content_len>=sizeof body)return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Send brightness as integer percent");
    size_t got=0;while(got<r->content_len){int n=httpd_req_recv(r,body+got,r->content_len-got);if(n<=0)return ESP_FAIL;got+=n;}body[got]=0;
    for(size_t i=0;i<got;i++)if(body[i]<'0'||body[i]>'9')return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Invalid brightness");
    long level=strtol(body,NULL,10);if(level<0||level>CONFIG_FC_LED_MAX)return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Brightness exceeds configured maximum");
    xSemaphoreTake(led_lock,portMAX_DELAY);esp_err_t e=led_set(level);xSemaphoreGive(led_lock);if(e!=ESP_OK)return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"PWM failed");return led_get(r);
}
static void led_init(void){led_lock=xSemaphoreCreateMutex();configASSERT(led_lock);ledc_timer_config_t t={.speed_mode=LEDC_HIGH_SPEED_MODE,.duty_resolution=LEDC_TIMER_10_BIT,.timer_num=LEDC_TIMER_1,.freq_hz=5000,.clk_cfg=LEDC_AUTO_CLK};ESP_ERROR_CHECK(ledc_timer_config(&t));ledc_channel_config_t c={.gpio_num=4,.speed_mode=LEDC_HIGH_SPEED_MODE,.channel=LEDC_CHANNEL_1,.timer_sel=LEDC_TIMER_1,.duty=0,.hpoint=0};ESP_ERROR_CHECK(ledc_channel_config(&c));ESP_ERROR_CHECK(led_set(0));configASSERT(xTaskCreate(led_watch,"led_guard",2048,NULL,3,NULL)==pdPASS);}
// Raw JPEG diagnostic, not another video server. The RTSP client owns the camera during playback.
static esp_err_t snapshot(httpd_req_t *r){
    char auth[128];size_t len=strlen(CONFIG_FC_LED_TOKEN);
    if(!len||len>=sizeof auth||httpd_req_get_hdr_value_str(r,"X-FastCam-Token",auth,sizeof auth)!=ESP_OK||strcmp(auth,CONFIG_FC_LED_TOKEN)){
        httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    if(!fc_claim()){httpd_resp_set_status(r,"409 Conflict");return httpd_resp_sendstr(r,"Stop RTSP playback before requesting raw JPEG");}
    camera_fb_t *fb=esp_camera_fb_get();
    if(!fb){fc_release();return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Capture failed");}
    httpd_resp_set_type(r,"image/jpeg");httpd_resp_set_hdr(r,"Cache-Control","no-store");
    esp_err_t e=httpd_resp_send(r,(const char *)fb->buf,fb->len);esp_camera_fb_return(fb);fc_release();return e;
}
// Capture-only benchmark: no RTSP, no JPEG parsing, no payload transmission.
// Run with all video clients disconnected, under the same scene and settings.
static esp_err_t capture_benchmark(httpd_req_t *r){
    char auth[128];size_t len=strlen(CONFIG_FC_LED_TOKEN);
    if(!len||len>=sizeof auth||httpd_req_get_hdr_value_str(r,"X-FastCam-Token",auth,sizeof auth)!=ESP_OK||strcmp(auth,CONFIG_FC_LED_TOKEN)){
        httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    if(!fc_claim()){httpd_resp_set_status(r,"409 Conflict");return httpd_resp_sendstr(r,"Stop RTSP playback before benchmarking");}
    unsigned count=0,failed=0;size_t bytes=0;
    unsigned width=0,height=0;size_t max_jpeg=0;
#ifdef CONFIG_FC_TIMING_DIAGNOSTICS
    fc_frame_timing_t timing={0};
#endif
    int64_t start=esp_timer_get_time();
    while(count<60 && esp_timer_get_time()-start<5000000){
        camera_fb_t *fb=esp_camera_fb_get();
        if(!fb){failed++;break;}
#ifdef CONFIG_FC_TIMING_DIAGNOSTICS
        fc_frame_timing_add(&timing,(int64_t)fb->timestamp.tv_sec*1000000+fb->timestamp.tv_usec);
#endif
        width=fb->width;height=fb->height;
        if(fb->len>max_jpeg)max_jpeg=fb->len;
        bytes+=fb->len;count++;esp_camera_fb_return(fb);
    }
    int64_t elapsed=esp_timer_get_time()-start;
#ifdef CONFIG_FC_TIMING_DIAGNOSTICS
    // Read only after the timed interval, while the benchmark owns the camera.
    sensor_t *sensor=esp_camera_sensor_get();
    static const struct { const char *name; int address; } regs[]={
        {"clkrc",0x111},{"com7",0x112},{"com3",0x10c},{"com8",0x113},
        {"reg32",0x132},{"reg2a",0x12a},{"frarl",0x12b},
        {"addvsl",0x12d},{"addvsh",0x12e},{"fll",0x146},{"flh",0x147},
        {"aec",0x110},{"reg04",0x104},{"reg45",0x145},
        {"yavg",0x12f},{"gain",0x100},{"bd50",0x14f},{"bd60",0x150},
        {"dvp_sp",0x0d3}
    };
    int values[sizeof regs/sizeof regs[0]];
    for(unsigned i=0;i<sizeof regs/sizeof regs[0];i++)
        values[i]=sensor?sensor->get_reg(sensor,regs[i].address,0xff):-1;
    char out[1200];
#else
    char out[256];
#endif
    unsigned actual_xclk=ledc_get_freq(LEDC_LOW_SPEED_MODE,LEDC_TIMER_0);
    fc_release();
    int n=snprintf(out,sizeof out,"{\"frames\":%u,\"failed\":%u,\"seconds\":%.3f,\"capture_only_fps\":%.3f,\"mean_jpeg_bytes\":%u,\"max_jpeg_bytes\":%u,\"width\":%u,\"height\":%u,\"xclk_configured_hz\":%u,\"cpu_mhz\":%d",count,failed,elapsed/1000000.0,elapsed>0?count*1000000.0/elapsed:0.0,count?(unsigned)(bytes/count):0,(unsigned)max_jpeg,width,height,actual_xclk,CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ);
    if(n<0||(size_t)n>=sizeof out)return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Benchmark output overflow");
#ifdef CONFIG_FC_TIMING_DIAGNOSTICS
    size_t used=(size_t)n;
    n=snprintf(out+used,sizeof out-used,",\"xclk_mhz\":%d,\"fps_cap\":%d,\"buffers\":%d,\"trim_lines_requested\":%d,\"timestamp_intervals\":%u,\"timestamp_invalid\":%u,\"sensor_timestamp_fps\":%.3f,\"frame_interval_min_us\":%" PRId64 ",\"frame_interval_max_us\":%" PRId64 ",\"frame_interval_mean_us\":%.1f,\"registers\":{",CONFIG_FC_XCLK,CONFIG_FC_FPS,CONFIG_FC_BUFFERS,CONFIG_FC_FRAME_TRIM_LINES,timing.intervals,timing.invalid,timing.total>0?timing.intervals*1000000.0/timing.total:0.0,timing.min,timing.max,timing.intervals?(double)timing.total/timing.intervals:0.0);
    if(n<0||(size_t)n>=sizeof out-used)return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Benchmark output overflow");
    used+=(size_t)n;
    for(unsigned i=0;i<sizeof regs/sizeof regs[0];i++){
        n=snprintf(out+used,sizeof out-used,"%s\"%s\":%d",i?",":"",regs[i].name,values[i]);
        if(n<0||(size_t)n>=sizeof out-used)return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Benchmark output overflow");
        used+=(size_t)n;
    }
    if(sizeof out-used<4)return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Benchmark output overflow");
    memcpy(out+used,"}}\n",4);
#else
    if(sizeof out-(size_t)n<3)return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Benchmark output overflow");
    memcpy(out+n,"}\n",3);
#endif
    httpd_resp_set_type(r,"application/json");httpd_resp_set_hdr(r,"Cache-Control","no-store");return httpd_resp_sendstr(r,out);
}
static esp_err_t home(httpd_req_t *r){return httpd_resp_sendstr(r,"FastCam 0.6.1\nRTSP: port 554 /live (TCP)\nMetrics: /metrics\nLED: GET/POST /api/led\nRaw JPEG diagnostic: GET /api/snapshot (idle, token required)\nCapture benchmark: GET /api/benchmark (idle, token required)\nOnly one video client at a time.\n");}
static void wifi_event(void *arg,esp_event_base_t base,int32_t id,void *data){if(base==WIFI_EVENT&&(id==WIFI_EVENT_STA_START||id==WIFI_EVENT_STA_DISCONNECTED))esp_wifi_connect();else if(base==IP_EVENT&&id==IP_EVENT_STA_GOT_IP){ip_event_got_ip_t *e=data;ESP_LOGI(TAG,"IP: " IPSTR,IP2STR(&e->ip_info.ip));}}
static esp_err_t camera_open(void){
    camera_config_t c={.pin_pwdn=32,.pin_reset=-1,.pin_xclk=0,.pin_sccb_sda=26,.pin_sccb_scl=27,.pin_d7=35,.pin_d6=34,.pin_d5=39,.pin_d4=36,.pin_d3=21,.pin_d2=19,.pin_d1=18,.pin_d0=5,.pin_vsync=25,.pin_href=23,.pin_pclk=22,.xclk_freq_hz=CONFIG_FC_XCLK*1000000,.ledc_timer=LEDC_TIMER_0,.ledc_channel=LEDC_CHANNEL_0,.pixel_format=PIXFORMAT_JPEG,.jpeg_quality=CONFIG_FC_QUALITY,.fb_count=CONFIG_FC_BUFFERS,.fb_location=CAMERA_FB_IN_PSRAM,.grab_mode=CONFIG_FC_BUFFERS>1?CAMERA_GRAB_LATEST:CAMERA_GRAB_WHEN_EMPTY};
    const framesize_t sizes[]={FRAMESIZE_VGA,FRAMESIZE_SVGA,FRAMESIZE_XGA,FRAMESIZE_HD,FRAMESIZE_UXGA};c.frame_size=sizes[CONFIG_FC_RESOLUTION];
    esp_err_t err=esp_camera_init(&c);if(err!=ESP_OK)return err;
#if CONFIG_FC_XCLK > 20
    // LEDC reports the configured average frequency, not measured pulse widths.
    uint32_t actual=ledc_get_freq(LEDC_LOW_SPEED_MODE,LEDC_TIMER_0);
    if(!actual || actual>24000000){ESP_LOGE(TAG,"XCLK outside rated range: %u",(unsigned)actual);esp_camera_deinit();return ESP_ERR_NOT_SUPPORTED;}
    ESP_LOGI(TAG,"Experimental fractional XCLK: %u Hz",(unsigned)actual);
#endif
    sensor_t *sensor=esp_camera_sensor_get();
    if(!sensor || sensor->id.PID!=OV2640_PID){esp_camera_deinit();return ESP_ERR_NOT_SUPPORTED;}
    // Explicitly restore neutral effects and automatic gain/exposure/white balance after each wake.
    int rc=0;
    rc |= sensor->set_special_effect(sensor,0);
    rc |= sensor->set_colorbar(sensor,0);
    rc |= sensor->set_whitebal(sensor,1);
    rc |= sensor->set_awb_gain(sensor,1);
    rc |= sensor->set_wb_mode(sensor,CONFIG_FC_WB_MODE);
    rc |= sensor->set_exposure_ctrl(sensor,1);
    rc |= sensor->set_gain_ctrl(sensor,1);
    rc |= sensor->set_ae_level(sensor,CONFIG_FC_AE_LEVEL);
    rc |= sensor->set_brightness(sensor,CONFIG_FC_BRIGHTNESS);
    if(rc){ESP_LOGE(TAG,"Sensor colour/exposure configuration failed");esp_camera_deinit();return ESP_FAIL;}
#if CONFIG_FC_SENSOR_DIV_EXTRA > 0
    // OV2640 sensor bank 1, CLKRC 0x11, six-bit divider. Preserve upper bits.
    if(sensor && sensor->id.PID==OV2640_PID){
        int stock=sensor->get_reg(sensor,0x111,0x3f);
        int target=stock+CONFIG_FC_SENSOR_DIV_EXTRA;
        if(target>63)target=63;
        if(stock>=0&&target>stock){
            if(sensor->set_reg(sensor,0x111,0x3f,target)==0 && sensor->get_reg(sensor,0x111,0x3f)==target){
                ESP_LOGI(TAG,"Sensor divider %d -> %d",stock,target);
            }else{
                ESP_LOGW(TAG,"Sensor divider verification failed; restoring stock");
                if(sensor->set_reg(sensor,0x111,0x3f,stock)!=0){esp_camera_deinit();return ESP_FAIL;}
            }
        }
    }
#endif
#if defined(CONFIG_FC_TIMING_DIAGNOSTICS) && CONFIG_FC_FRAME_TRIM_LINES > 0
    if(CONFIG_FC_XCLK==20 && CONFIG_FC_RESOLUTION==1 && CONFIG_FC_SENSOR_DIV_EXTRA==0){
        int result=fc_trim_frame_length(sensor,CONFIG_FC_FRAME_TRIM_LINES);
        ESP_LOGI(TAG,"Frame length trim requested=%d result=%d",CONFIG_FC_FRAME_TRIM_LINES,result);
        if(result==FC_TIMING_UNSAFE){ESP_LOGE(TAG,"Sensor timing restore failed");esp_camera_deinit();return ESP_FAIL;}
    }
#endif
#if (CONFIG_FC_RESOLUTION == 3 || CONFIG_FC_RESOLUTION == 4) && CONFIG_FC_HD_DVP_DIV < 12
    int dvp=fc_hd_dvp_divider(sensor,CONFIG_FC_HD_DVP_DIV);
    ESP_LOGI(TAG,"UXGA-mode DVP divider requested=%d result=%d",CONFIG_FC_HD_DVP_DIV,dvp);
    if(dvp==FC_TIMING_UNSAFE){esp_camera_deinit();return ESP_FAIL;}
#endif
    // Allow auto-exposure and white balance to converge and discard buffered startup frames.
    vTaskDelay(pdMS_TO_TICKS(1000));
    for(unsigned i=0;i<CONFIG_FC_BUFFERS;i++){camera_fb_t *fb=esp_camera_fb_get();if(!fb){esp_camera_deinit();return ESP_FAIL;}esp_camera_fb_return(fb);}
    return ESP_OK;
}
void app_main(void){esp_err_t n=nvs_flash_init();if(n==ESP_ERR_NVS_NO_FREE_PAGES||n==ESP_ERR_NVS_NEW_VERSION_FOUND){ESP_ERROR_CHECK(nvs_flash_erase());n=nvs_flash_init();}ESP_ERROR_CHECK(n);
    camera_idle();led_init();
    ESP_ERROR_CHECK(esp_netif_init());ESP_ERROR_CHECK(esp_event_loop_create_default());esp_netif_create_default_wifi_sta();wifi_init_config_t w=WIFI_INIT_CONFIG_DEFAULT();ESP_ERROR_CHECK(esp_wifi_init(&w));ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT,ESP_EVENT_ANY_ID,wifi_event,NULL));ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT,IP_EVENT_STA_GOT_IP,wifi_event,NULL));
    wifi_config_t cfg={0};if(!strlen(CONFIG_FC_SSID)||strlen(CONFIG_FC_SSID)>sizeof cfg.sta.ssid||strlen(CONFIG_FC_PASSWORD)>sizeof cfg.sta.password){ESP_LOGE(TAG,"Set Wi-Fi credentials via menuconfig");return;}
    memcpy(cfg.sta.ssid,CONFIG_FC_SSID,strlen(CONFIG_FC_SSID));memcpy(cfg.sta.password,CONFIG_FC_PASSWORD,strlen(CONFIG_FC_PASSWORD));cfg.sta.threshold.authmode=WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA,&cfg));ESP_ERROR_CHECK(esp_wifi_start());ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(CONFIG_FC_WIFI_POWER));
#ifdef CONFIG_FC_WIFI_PS
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_MIN_MODEM));
#else
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
#endif
    httpd_handle_t a=NULL;httpd_config_t h=HTTPD_DEFAULT_CONFIG();h.max_open_sockets=2;h.stack_size=6144;h.send_wait_timeout=3;h.recv_wait_timeout=3;ESP_ERROR_CHECK(httpd_start(&a,&h));httpd_uri_t u={.uri="/",.method=HTTP_GET,.handler=home};ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/metrics";u.handler=status;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/led";u.handler=led_get;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.method=HTTP_POST;u.handler=led_post;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/snapshot";u.method=HTTP_GET;u.handler=snapshot;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/benchmark";u.handler=capture_benchmark;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));configASSERT(xTaskCreate(telemetry_task,"telemetry",3072,NULL,2,NULL)==pdPASS);rtsp_start();}
