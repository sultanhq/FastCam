#include <stdio.h>
#include <string.h>
#include <stdatomic.h>
#include <inttypes.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_camera.h"
#include "esp_app_desc.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_http_server.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "esp_heap_caps.h"
#ifdef CONFIG_FC_PRESSURE_DIAGNOSTICS
#include "pressure_diagnostics.h"
#ifdef CONFIG_LWIP_STATS
#include "lwip/stats.h"
#include "lwip/tcpip.h"
#endif
#endif
#ifdef CONFIG_FC_HEAP_TRACE_WINDOW
#include "esp_heap_trace.h"
#endif
#include "nvs_flash.h"
#include "nvs.h"
#include "settings.h"
#include "mjpeg_frame.h"
#include "frame_pacing.h"
#include "capture_duration.h"
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
#include "adaptive_quality.h"
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
#include "adaptive_diagnostics.h"
#endif
#endif
#ifdef CONFIG_FC_TX_DIAGNOSTICS
#include "tx_latency.h"
#endif
#ifndef CONFIG_FC_TX_SEGMENT_BYTES
#define CONFIG_FC_TX_SEGMENT_BYTES 0
#endif
#include "esp_mac.h"
#include "lwip/sockets.h"
#include "lwip/tcp.h"
#ifndef FASTCAM_NEWRENO_EXPERIMENT
#define FASTCAM_NEWRENO_EXPERIMENT 0
#endif
#ifdef CONFIG_FC_DISCOVERY
#include "mdns.h"
#endif
#include "fastcam.h"
#include "ota.h"
#include "wifi_mesh.h"
#if defined(CONFIG_FC_TIMING_DIAGNOSTICS) || CONFIG_FC_UXGA_DVP_DIVIDER > 0
#include "ov2640_timing.h"
#endif
#include "driver/ledc.h"
#include "driver/gpio.h"
#include "esp_system.h"
#include "freertos/semphr.h"
#include <stdlib.h>
static const char *TAG="fastcam";
static atomic_bool busy=false, streaming=false;
#ifndef CONFIG_FC_MJPEG_STAGING_BYTES
#define CONFIG_FC_MJPEG_STAGING_BYTES 0
#endif
static atomic_uint stage_active_bytes=0, staged_frames=0, stage_fallbacks=0;
static atomic_uint settings_generation=0;
static SemaphoreHandle_t settings_lock;
static fc_settings_t desired, active;
static unsigned active_generation;
static char device_id[13];
static const fc_settings_t defaults={
    .version=1,.resolution=CONFIG_FC_RESOLUTION,.xclk=CONFIG_FC_XCLK==24?24:20,
    .fps=CONFIG_FC_FPS,.quality=CONFIG_FC_QUALITY,.brightness=CONFIG_FC_BRIGHTNESS,
    .contrast=0,.saturation=0,.wb_mode=CONFIG_FC_WB_MODE,.ae_level=CONFIG_FC_AE_LEVEL,
    .auto_exposure=1,.auto_gain=1,.auto_wb=1,.aec_value=300,.agc_gain=15,
    .adaptive_priority=50,
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
    .adaptive_max_quality=CONFIG_FC_ADAPTIVE_MAX_QUALITY
#else
    .adaptive_max_quality=25
#endif
};
static void settings_init(void){
    desired=defaults;
    settings_lock=xSemaphoreCreateMutex();configASSERT(settings_lock);
    nvs_handle_t h;
    if(nvs_open("fastcam",NVS_READONLY,&h)==ESP_OK){
        // Retain the original v1 payload size so previous OTA images can
        // still read all existing camera settings after a rollback.
        fc_settings_t saved=defaults;size_t n=FC_SETTINGS_V1_BYTES;
        if(nvs_get_blob(h,"settings_v1",&saved,&n)==ESP_OK && n==FC_SETTINGS_V1_BYTES && fc_settings_valid(&saved))desired=saved;
        fc_adapt_prefs_t prefs; n=sizeof prefs;
        if(nvs_get_blob(h,"adapt_v1",&prefs,&n)==ESP_OK && n==sizeof prefs)
            fc_adapt_prefs_apply(&desired,&prefs);
        nvs_close(h);
    }
    uint8_t mac[6]={0};ESP_ERROR_CHECK(esp_read_mac(mac,ESP_MAC_WIFI_STA));
    snprintf(device_id,sizeof device_id,"%02x%02x%02x%02x%02x%02x",mac[0],mac[1],mac[2],mac[3],mac[4],mac[5]);
}
static esp_err_t settings_save(const fc_settings_t *next){
    nvs_handle_t h;esp_err_t e=nvs_open("fastcam",NVS_READWRITE,&h);
    if(e!=ESP_OK)return e;
    // Both records are validated before entry; do not change the legacy
    // key's layout. Older firmware ignores the independent preference key.
    e=nvs_set_blob(h,"settings_v1",next,FC_SETTINGS_V1_BYTES);
    fc_adapt_prefs_t prefs=fc_adapt_prefs(next);
    if(e==ESP_OK)e=nvs_set_blob(h,"adapt_v1",&prefs,sizeof prefs);
    if(e==ESP_OK)e=nvs_commit(h);
    nvs_close(h);return e;
}
static bool authorized(httpd_req_t *r){
    char auth[128];size_t n=strlen(CONFIG_FC_LED_TOKEN);
    return n && n<sizeof auth && httpd_req_get_hdr_value_str(r,"X-FastCam-Token",auth,sizeof auth)==ESP_OK && !strcmp(auth,CONFIG_FC_LED_TOKEN);
}
// Boot-lifetime Wi-Fi event counters; BSSID history is owned by the event loop.
static atomic_uint wifi_connects=0, wifi_disconnects=0, wifi_ap_changes=0;
static atomic_uint wifi_connect_errors=0, wifi_last_disconnect_reason=0;
static atomic_uint wifi_connected_since=0;
static atomic_bool wifi_associated=false, wifi_ip_ready=false;
static uint8_t wifi_previous_bssid[6];
static unsigned wifi_connection_age(void){
    if(!atomic_load(&wifi_associated))return 0;
    unsigned now=(unsigned)(esp_timer_get_time()/1000000);
    unsigned since=atomic_load(&wifi_connected_since);
    return now>=since?now-since:0;
}
static atomic_uint frames=0, failures=0;
static atomic_uint stream_capture_failures=0, stream_write_failures=0;
// Stream-local evidence; monotonically increasing claims at boot.
static atomic_uint stream_session_id=0, stream_end_reason=0, stream_elapsed_ms=0;
static atomic_uint stream_tx_heap_waits=0, stream_tx_heap_stops=0;
enum { FC_END_NONE, FC_END_SETTINGS, FC_END_FRAME_WRITE, FC_END_OTHER, FC_END_HEAP };

extern esp_err_t fastcam_camera_init_deferred(const camera_config_t *config) __attribute__((weak));
extern void fastcam_camera_start_deferred(void) __attribute__((weak));
extern void fastcam_driver_recovery(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_stats(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_samples(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_contention(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_integrity(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_integrity_detail(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_integrity_events(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_eoi_events(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_boundary(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_arm(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_v25(uint32_t *out) __attribute__((weak));
extern bool fastcam_driver_warmup(bool active) __attribute__((weak));
extern void fastcam_driver_tx_state(uint32_t state) __attribute__((weak));
extern void fastcam_driver_tx_events(uint32_t *out) __attribute__((weak));
static atomic_uint tx_yields,tx_post_low,qs_errors,qs_initial,dqt_initial;
static bool tx_prior_pressure;
static int64_t tx_next_yield;
extern bool fastcam_driver_pressure(void) __attribute__((weak));
extern void fastcam_driver_v28(uint32_t *out) __attribute__((weak));
extern uint32_t fastcam_driver_detached(void) __attribute__((weak));
extern void fastcam_driver_v26(uint32_t *out) __attribute__((weak));
extern uint32_t fastcam_driver_stale_boundary(void) __attribute__((weak));
static atomic_uint capture_peak=0, write_peak=0, slow_writes=0;
// Legacy all-attempt metrics include the final failed write. Keep them for
// comparisons, but separately classify completed frame writes.
static atomic_uint successful_write_peak=0, successful_slow_writes=0, failed_write_peak=0;
#ifdef CONFIG_FC_STALL_DIAGNOSTICS
#include "stall_diagnostics.h"
// Only the video task writes the log. Control HTTP reads completed sessions.
// Copy one record under a short lock; never hold the lock during HTTP writes.
static portMUX_TYPE stall_lock=portMUX_INITIALIZER_UNLOCKED;
static fc_stall_log_t stall_log;
static uint32_t stall_generation;
static bool stall_ready;
static void stall_begin(void){
    portENTER_CRITICAL(&stall_lock);
    stall_ready=false;
    stall_generation++;
    fc_stall_reset(&stall_log);
    portEXIT_CRITICAL(&stall_lock);
}
static void stall_finish(void){
    portENTER_CRITICAL(&stall_lock);
    stall_ready=true;
    portEXIT_CRITICAL(&stall_lock);
}
#endif
#ifdef CONFIG_FC_TX_DIAGNOSTICS
static fc_latency_t frame_latency, payload_latency, raw_latency, benchmark_latency;
static atomic_uint raw_partial=0, raw_errors=0;
static void reset_tx_diagnostics(void){
    fc_latency_reset(&frame_latency);fc_latency_reset(&payload_latency);
    fc_latency_reset(&raw_latency);atomic_store(&raw_partial,0);atomic_store(&raw_errors,0);
}
// Reuse the existing metrics buffer in bounded chunks.
static esp_err_t emit_latency(httpd_req_t *r,char *buf,size_t cap,const char *name,const fc_latency_t *h){
    int n=snprintf(buf,cap,"fastcam_%s_samples %u\nfastcam_%s_peak_us %u\n",
        name,atomic_load(&h->samples),name,atomic_load(&h->peak));
    if(n<0||(size_t)n>=cap)return ESP_FAIL;
    size_t used=(size_t)n;
    for(size_t i=0;i<FC_LATENCY_BINS;i++){
        if(i<FC_LATENCY_BOUNDS)
            n=snprintf(buf+used,cap-used,"fastcam_%s_bucket_%u_us %u\n",name,(unsigned)fc_latency_bounds[i],atomic_load(&h->bins[i]));
        else
            n=snprintf(buf+used,cap-used,"fastcam_%s_bucket_overflow %u\n",name,atomic_load(&h->bins[i]));
        if(n<0||(size_t)n>=cap-used)return ESP_FAIL;
        used+=(size_t)n;
    }
    return httpd_resp_send_chunk(r,buf,used);
}
#endif
// Stream-session phase averages; no per-frame allocation or logging.
static atomic_uint header_avg=0, payload_avg=0, trailer_avg=0, return_avg=0;
static atomic_uint pace_wait_avg=0, pace_overshoot_avg=0, pace_samples=0;
static atomic_uint pace_overruns=0, pace_fallbacks=0;
static atomic_uint video_stack_low_water=0;
static atomic_bool video_stack_sampled=false;
// Only the video HTTP task updates session heap samples. Other tasks read atomics.
static atomic_uint stream_heap_samples=0, stream_heap_min=0, stream_dma_largest_min=0;
static atomic_uint stream_heap_start=0, stream_heap_after_init=0;
static atomic_uint stream_heap_before_release=0, stream_heap_after_release=0;
// Session samples are written by the video task; lifetime region floors stay intact.
static atomic_uint stream_fine_samples=0, stream_fine_min=0;
static atomic_uint stream_heap_handler_exit=0, stream_heap_floor_after_init=0;
static atomic_uint stream_heap_floor_before_release=0, stream_heap_floor_handler_exit=0;
static atomic_uint stream_dma_floor_after_init=0, stream_dma_floor_handler_exit=0;
static atomic_uint stream_allocated_after_init=0, stream_allocated_before_release=0;
static atomic_uint stream_blocks_after_init=0, stream_blocks_before_release=0;
static atomic_uint alloc_failures=0, alloc_failure_max_bytes=0, alloc_failure_caps_or=0;
// Allocation hooks may run under allocator locks. No allocation, logging or heap queries.
static void allocation_failed(size_t bytes,uint32_t caps,const char *function_name){
    (void)function_name;
    unsigned old=atomic_load(&alloc_failure_max_bytes);
    while(bytes>old && !atomic_compare_exchange_weak(&alloc_failure_max_bytes,&old,(unsigned)bytes)){}
    atomic_fetch_or(&alloc_failure_caps_or,(unsigned)caps);
    atomic_fetch_add(&alloc_failures,1);
}
static atomic_uint control_stack_low_water=0, telemetry_stack_low_water=0, led_stack_low_water=0;
static void sample_video_stack(void){
    atomic_store(&video_stack_low_water,(unsigned)uxTaskGetStackHighWaterMark(NULL));
    atomic_store(&video_stack_sampled,true);
}
static unsigned internal_free(void){
    return (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT);
}
static unsigned internal_floor(void){
    return (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT);
}
static unsigned dma_floor(void){
    return (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_DMA);
}
static unsigned sample_fine_heap(void){
    unsigned free_bytes=internal_free();
    unsigned count=atomic_load(&stream_fine_samples);
    if(!count || free_bytes<atomic_load(&stream_fine_min))atomic_store(&stream_fine_min,free_bytes);
    atomic_fetch_add(&stream_fine_samples,1);
    return free_bytes;
}
static void sample_heap_allocated(atomic_uint *bytes,atomic_uint *blocks){
    multi_heap_info_t info;
    heap_caps_get_info(&info,MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT);
    atomic_store(bytes,(unsigned)info.total_allocated_bytes);
    atomic_store(blocks,(unsigned)info.allocated_blocks);
}
static void sample_stream_heap(void){
    unsigned free_bytes=internal_free();
    unsigned largest=(unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL|MALLOC_CAP_DMA);
    unsigned count=atomic_load(&stream_heap_samples);
    if(!count || free_bytes<atomic_load(&stream_heap_min))atomic_store(&stream_heap_min,free_bytes);
    if(!count || largest<atomic_load(&stream_dma_largest_min))atomic_store(&stream_dma_largest_min,largest);
    atomic_fetch_add(&stream_heap_samples,1);
}

#ifdef CONFIG_FC_PRESSURE_DIAGNOSTICS
// Video task owns all session updates. No new worker or per-frame allocation.
static atomic_uint pressure_count[2],pressure_min[2],pressure_low[2];
static atomic_uint pressure_peak_us,pressure_peak_before,pressure_peak_after;
static atomic_uint pressure_cpu_count[4],pressure_cpu_sum[4],pressure_cpu_peak[4];
static atomic_uint pressure_task_snapshots,pressure_task_skips;
static const char *const pressure_task_names[4]={"video","cam_task","tiT","wifi"};
// Bounded snapshot; if task count exceeds capacity the SDK returns zero.
static TaskStatus_t pressure_tasks[32];
static uint64_t pressure_previous[4];
static UBaseType_t pressure_identity[4];
static bool pressure_previous_valid[4];
static int64_t pressure_previous_us;
#if defined(CONFIG_LWIP_STATS) && TCP_STATS
// A nonblocking callback reads TCP counters on the TCP/IP thread. These are
// global cumulative snapshots, not per-connection or instantaneous queue sizes.
// Lock only short state copies/updates; never hold it while calling lwIP,
// posting a callback, formatting metrics, or sending a response.
static portMUX_TYPE pressure_tcp_lock=portMUX_INITIALIZER_UNLOCKED;
static fc_tcp_session_t pressure_tcp;
static void pressure_tcp_snapshot(void *arg){
    (void)arg;
    const fc_tcp_counters_t counters={
        .xmit=(unsigned)lwip_stats.tcp.xmit,.recv=(unsigned)lwip_stats.tcp.recv,
        .drop=(unsigned)lwip_stats.tcp.drop,.memerr=(unsigned)lwip_stats.tcp.memerr,
        .err=(unsigned)lwip_stats.tcp.err
    };
    portENTER_CRITICAL(&pressure_tcp_lock);
    fc_tcp_complete(&pressure_tcp,counters);
    portEXIT_CRITICAL(&pressure_tcp_lock);
}
static void pressure_tcp_request(void){
    portENTER_CRITICAL(&pressure_tcp_lock);
    bool post=fc_tcp_request(&pressure_tcp);
    portEXIT_CRITICAL(&pressure_tcp_lock);
    if(post && tcpip_try_callback(pressure_tcp_snapshot,NULL)!=ERR_OK){
        portENTER_CRITICAL(&pressure_tcp_lock);
        fc_tcp_post_failed(&pressure_tcp);
        portEXIT_CRITICAL(&pressure_tcp_lock);
    }
}
static void pressure_tcp_reset(void){
    portENTER_CRITICAL(&pressure_tcp_lock);
    fc_tcp_start(&pressure_tcp);
    portEXIT_CRITICAL(&pressure_tcp_lock);
}
static void pressure_tcp_finish(void){
    portENTER_CRITICAL(&pressure_tcp_lock);
    fc_tcp_finish(&pressure_tcp);
    portEXIT_CRITICAL(&pressure_tcp_lock);
}
static fc_tcp_session_t pressure_tcp_read(void){
    portENTER_CRITICAL(&pressure_tcp_lock);
    fc_tcp_session_t snapshot=pressure_tcp;
    portEXIT_CRITICAL(&pressure_tcp_lock);
    return snapshot;
}
#endif
static void pressure_reset(void){
    for(unsigned i=0;i<2;i++){
        atomic_store(&pressure_count[i],0);atomic_store(&pressure_min[i],0);atomic_store(&pressure_low[i],0);
    }
    atomic_store(&pressure_peak_us,0);atomic_store(&pressure_peak_before,0);atomic_store(&pressure_peak_after,0);
    for(unsigned i=0;i<4;i++){
        pressure_previous_valid[i]=false;
        atomic_store(&pressure_cpu_count[i],0);atomic_store(&pressure_cpu_sum[i],0);atomic_store(&pressure_cpu_peak[i],0);
    }
    pressure_previous_us=0;
    atomic_store(&pressure_task_snapshots,0);atomic_store(&pressure_task_skips,0);
#if defined(CONFIG_LWIP_STATS) && TCP_STATS
    pressure_tcp_reset();
#endif
}
static void pressure_write(unsigned before,unsigned after,unsigned us){
    unsigned group=fc_pressure_group(us),low=before<after?before:after;
    unsigned count=atomic_load(&pressure_count[group]);
    if(!count || low<atomic_load(&pressure_min[group]))atomic_store(&pressure_min[group],low);
    if(low<48u*1024u)atomic_fetch_add(&pressure_low[group],1);
    atomic_fetch_add(&pressure_count[group],1);
    if(us>atomic_load(&pressure_peak_us)){
        atomic_store(&pressure_peak_before,before);atomic_store(&pressure_peak_after,after);
        atomic_store(&pressure_peak_us,us);
    }
}
static void pressure_task_sample(void){
    // Only use the returned snapshot's numeric fields. Do not dereference task
    // names or handles after snapshot; the camera owner remains live here.
    TaskHandle_t wanted[4]={xTaskGetCurrentTaskHandle(),xTaskGetHandle("cam_task"),
        xTaskGetHandle("tiT"),xTaskGetHandle("wifi")};
    UBaseType_t count=uxTaskGetSystemState(pressure_tasks,32,NULL);
    int64_t now=esp_timer_get_time();
    uint64_t elapsed=pressure_previous_us && now>pressure_previous_us?(uint64_t)(now-pressure_previous_us):0;
    pressure_previous_us=now;
    if(!count){
        for(unsigned i=0;i<4;i++)pressure_previous_valid[i]=false;
        atomic_fetch_add(&pressure_task_skips,1);return;
    }
    atomic_fetch_add(&pressure_task_snapshots,1);
    for(unsigned i=0;i<4;i++){
        bool found=false;
        for(UBaseType_t j=0;wanted[i] && j<count;j++){
            const TaskStatus_t *t=&pressure_tasks[j];
            if(t->xHandle!=wanted[i])continue;
            unsigned percent;
            uint64_t current=t->ulRunTimeCounter;
            if(pressure_previous_valid[i] && pressure_identity[i]==t->xTaskNumber &&
                    fc_runtime_percent(pressure_previous[i],current,elapsed,&percent)){
                atomic_fetch_add(&pressure_cpu_sum[i],percent);
                if(percent>atomic_load(&pressure_cpu_peak[i]))atomic_store(&pressure_cpu_peak[i],percent);
                atomic_fetch_add(&pressure_cpu_count[i],1);
            }
            pressure_previous[i]=current;pressure_identity[i]=t->xTaskNumber;found=true;break;
        }
        pressure_previous_valid[i]=found;
    }
}
#endif
#ifdef CONFIG_FC_HEAP_TRACE_WINDOW
// Standalone SDK tracer is intentionally a separate experimental build.
// Fixed internal buffer; no heap allocation to start the trace.
static heap_trace_record_t trace_records[64];
static atomic_uint trace_started,trace_stopped,trace_errors,trace_count,trace_overflow;
static atomic_uint trace_allocs,trace_frees,trace_duration_us;
static bool trace_running;
static int64_t trace_start_us;
static void trace_reset(void){
    trace_running=false;
    atomic_store(&trace_started,0);atomic_store(&trace_stopped,0);atomic_store(&trace_errors,0);
    atomic_store(&trace_count,0);atomic_store(&trace_overflow,0);
    atomic_store(&trace_allocs,0);atomic_store(&trace_frees,0);atomic_store(&trace_duration_us,0);
}
static void trace_begin(int64_t now){
    if(heap_trace_init_standalone(trace_records,sizeof trace_records/sizeof trace_records[0])!=ESP_OK ||
            heap_trace_start(HEAP_TRACE_ALL)!=ESP_OK){
        atomic_fetch_add(&trace_errors,1);return;
    }
    trace_running=true;trace_start_us=now;atomic_store(&trace_started,1);
}
static void trace_end(void){
    if(!trace_running)return;
    trace_running=false;
    if(heap_trace_stop()!=ESP_OK){atomic_fetch_add(&trace_errors,1);return;}
    heap_trace_summary_t summary;
    if(heap_trace_summary(&summary)!=ESP_OK){atomic_fetch_add(&trace_errors,1);return;}
    atomic_store(&trace_count,(unsigned)summary.count);
    atomic_store(&trace_overflow,(unsigned)summary.has_overflowed);
    atomic_store(&trace_allocs,(unsigned)summary.total_allocations);
    atomic_store(&trace_frees,(unsigned)summary.total_frees);
    atomic_store(&trace_duration_us,(unsigned)(esp_timer_get_time()-trace_start_us));
    atomic_store(&trace_stopped,1);
}
#endif
#ifdef CONFIG_FC_PRECISE_PACING
static SemaphoreHandle_t pace_ready;
static esp_timer_handle_t pace_timer;
static void pace_signal(void *arg){xSemaphoreGive((SemaphoreHandle_t)arg);}
static void pace_init(void){
    pace_ready=xSemaphoreCreateBinary();
    if(!pace_ready)return;
    const esp_timer_create_args_t args={.callback=pace_signal,.arg=pace_ready,
        .dispatch_method=ESP_TIMER_TASK,.name="fc_pace"};
    if(esp_timer_create(&args,&pace_timer)!=ESP_OK){
        vSemaphoreDelete(pace_ready);pace_ready=NULL;pace_timer=NULL;
        ESP_LOGW(TAG,"Precise pacing unavailable; using tick fallback");
    }
}
#endif
static atomic_uint bytes_kib=0;
static size_t byte_remainder=0;
static atomic_uint stream_mfps=0, stream_bps=0, cpu0=0, cpu1=0;
static atomic_bool cpu_valid=false;
// One atomic publication contains sequence, validity, and both core readings.
static atomic_uint cpu_sample_pair=0;
static atomic_uint stream_cpu_samples=0, stream_cpu0_sum=0, stream_cpu1_sum=0;
static atomic_uint stream_cpu0_peak=0, stream_cpu1_peak=0;
static void sample_stream_cpu(unsigned *seen,bool *skip){
    unsigned pair=atomic_load(&cpu_sample_pair);
    unsigned seq=pair>>17;
    if(seq==*seen)return;
    *seen=seq;
    if(*skip){*skip=false;return;} // first interval can include pre-stream idle
    if(!(pair&0x10000u))return;
    unsigned a=pair&0xffu,b=(pair>>8)&0xffu;
    atomic_fetch_add(&stream_cpu0_sum,a);atomic_fetch_add(&stream_cpu1_sum,b);
    if(a>atomic_load(&stream_cpu0_peak))atomic_store(&stream_cpu0_peak,a);
    if(b>atomic_load(&stream_cpu1_peak))atomic_store(&stream_cpu1_peak,b);
    atomic_fetch_add(&stream_cpu_samples,1);
}
static atomic_int temperature_tenths=0;
static atomic_bool temperature_valid=false;
extern uint8_t temprature_sens_read(void);
static void telemetry_task(void *arg){
    (void)arg;
    uint32_t old_frames=atomic_load(&frames),old_kib=atomic_load(&bytes_kib);
    int64_t old_time=esp_timer_get_time();
#if CONFIG_FREERTOS_GENERATE_RUN_TIME_STATS && CONFIG_FREERTOS_USE_TRACE_FACILITY && CONFIG_FREERTOS_RUN_TIME_STATS_USING_ESP_TIMER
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
        atomic_store(&telemetry_stack_low_water,(unsigned)uxTaskGetStackHighWaterMark(NULL));
        uint8_t raw=temprature_sens_read();
        int temp=((int)raw-32)*50/9;
        // Original ESP32 ROM reading is uncalibrated; 128 is a known invalid constant.
        atomic_store(&temperature_tenths,temp);
        atomic_store(&temperature_valid,raw!=128 && raw!=0 && raw!=255 && temp>=-400 && temp<=1250);
#if CONFIG_FREERTOS_GENERATE_RUN_TIME_STATS && CONFIG_FREERTOS_USE_TRACE_FACILITY && CONFIG_FREERTOS_RUN_TIME_STATS_USING_ESP_TIMER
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
        unsigned seq=(atomic_load(&cpu_sample_pair)>>17)+1u;
        atomic_store(&cpu_sample_pair,(seq<<17)|(valid?0x10000u:0u)|atomic_load(&cpu0)|(atomic_load(&cpu1)<<8));
#endif
#ifdef CONFIG_FC_WIFI_IDLE_ROAM
        fc_wifi_mesh_tick(wifi_connection_age(),atomic_load(&streaming));
#endif
    }
}

static atomic_uint capture_avg=0, parse_avg=0, send_avg=0, quality_now=CONFIG_FC_QUALITY;
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
static atomic_bool adaptive_active=false;
static atomic_uint adaptive_changes=0, adaptive_errors=0;
static atomic_uint adaptive_jpeg_samples=0, adaptive_jpeg_mean=0, adaptive_jpeg_peak=0;
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
static atomic_uint adaptive_link_bps=0,adaptive_write_bps=0,adaptive_budget=0;
static atomic_uint adaptive_goal_mfps=0,adaptive_measured_mfps=0,adaptive_session_priority=0,adaptive_session_limit=0;
static atomic_bool adaptive_link_valid=false,adaptive_at_limit=false,adaptive_camera_feedback=false;
static atomic_uint adaptive_window_peak=0,adaptive_camera_fault_windows=0,adaptive_camera_changes=0;
static atomic_uint startup_budget=0,startup_preflight_changes=0,startup_preflight_drops=0;
static atomic_uint startup_preflight_bytes=0,startup_phase_heap_min=0,startup_healthy_ms=0;
static atomic_bool startup_healthy=false;
#endif
// Same measurements in seed-off and seed-on builds for a matched A/B.
static atomic_uint startup_requested=0,startup_initial=0,startup_samples=0;
static atomic_uint startup_jpeg_bytes=0,startup_jpeg_peak=0,startup_slow=0;
static atomic_uint startup_write_peak=0;
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
static fc_adaptive_diag_t adaptive_diag;
static void adaptive_transition_finish(uint64_t now,bool force){
    if(!adaptive_diag.transition_open || (!force && now-adaptive_diag.transition_since_us<1000000))return;
    uint32_t counters[9];fastcam_driver_stats(counters);
    fc_adaptive_diag_end(&adaptive_diag,counters,now);
}
#endif
#endif
static void peak_update(atomic_uint *value,uint32_t sample){
    // Single video writer; metrics readers only load the atomic value.
    if(sample>atomic_load(value))atomic_store(value,sample);
}
static void avg_update(atomic_uint *value,uint32_t sample){
    unsigned old=atomic_load(value);
    atomic_store(value,old ? (unsigned)(((uint64_t)old*7+sample)/8) : sample);
}
void fc_observe(uint32_t capture_us,uint32_t parse_us,uint32_t send_us){
    avg_update(&capture_avg,capture_us);avg_update(&parse_avg,parse_us);avg_update(&send_avg,send_us);
}
// Boot-lifetime, stage-specific camera lifecycle diagnostics. Only the
// serialized camera owner writes these; HTTP readers load atomic counters.
static atomic_uint camera_warmup_restarts=0,camera_warmup_recovered=0;
static atomic_uint stream_open_errors=0,stream_dma_throttles=0;
static atomic_uint camera_claims=0,camera_open_ok=0,camera_init_errors=0;
static atomic_uint camera_xclk_errors=0,camera_sensor_errors=0,camera_config_errors=0;
static atomic_uint camera_warmup_errors=0,camera_deinit_errors=0,camera_releases=0;
static atomic_int camera_last_error=0;
static atomic_uint camera_framesize_retries=0,camera_framesize_retry_ok=0;
static atomic_uint camera_last_driver_init_error=0;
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
static const char *const capture_phase_names[FC_PHASE_COUNT]={
    "before_init","after_init","before_dvp","after_config","after_settle",
    "capture_start","capture_end","before_release","after_release"
};
static void capture_phase_sample(fc_capture_trace_t *trace,fc_capture_phase_t phase){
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
static esp_err_t camera_open(unsigned initial_quality,fc_capture_trace_t *trace,bool *stalled);
static esp_err_t camera_close_driver(void){
    esp_err_t e=esp_camera_deinit();
    if(e!=ESP_OK){
        atomic_fetch_add(&camera_deinit_errors,1);
        ESP_LOGW(TAG,"Camera deinit: %s",esp_err_to_name(e));
    }
    return e;
}
static esp_err_t snapshot(httpd_req_t *r);
static void camera_idle(void){gpio_set_direction(GPIO_NUM_32,GPIO_MODE_OUTPUT);gpio_set_level(GPIO_NUM_32,1);}
// Keep exclusive ownership through a single cold reopen. Only a confirmed
// warmup stall after successful teardown permits another attempt.
static esp_err_t camera_open_owned(unsigned quality,bool mjpeg,fc_capture_trace_t *trace){
    bool stalled=false;
    esp_err_t result=camera_open(quality,trace,mjpeg && !trace ? &stalled : NULL);
    if(result==ESP_OK || !stalled)return result;
    atomic_fetch_add(&camera_warmup_restarts,1);
    camera_idle();
    vTaskDelay(pdMS_TO_TICKS(100)+1);
    result=camera_open(quality,NULL,NULL);
    if(result==ESP_OK)atomic_fetch_add(&camera_warmup_recovered,1);
    return result;
}
static esp_err_t fc_claim_mode(bool mjpeg,fc_capture_trace_t *trace){bool expected=false;if(!atomic_compare_exchange_strong(&busy,&expected,true))return ESP_ERR_INVALID_STATE;xSemaphoreTake(settings_lock,portMAX_DELAY);active=desired;active_generation=atomic_load(&settings_generation);xSemaphoreGive(settings_lock);
    unsigned initial_quality=(unsigned)active.quality;
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    initial_quality=fc_adaptive_link_seed(mjpeg,(unsigned)active.resolution,
        (unsigned)active.fps,initial_quality,(unsigned)active.adaptive_max_quality,
        (unsigned)active.adaptive_priority);
#ifdef CONFIG_FC_ADAPTIVE_STARTUP
    if(active.adaptive_priority<75)
        initial_quality=fc_adaptive_start_quality(active.adaptive_priority>0,mjpeg,
            (unsigned)active.resolution,(unsigned)active.fps,initial_quality,
            (unsigned)active.adaptive_max_quality);
#endif
#elif defined(CONFIG_FC_ADAPTIVE_STARTUP)
    initial_quality=fc_adaptive_start_quality(true,mjpeg,(unsigned)active.resolution,
        (unsigned)active.fps,initial_quality,CONFIG_FC_ADAPTIVE_MAX_QUALITY);
#else
    (void)mjpeg;
#endif
    atomic_store(&qs_initial,0);atomic_store(&dqt_initial,0);
    atomic_fetch_add(&camera_claims,1);
    esp_err_t e=camera_open_owned(initial_quality,mjpeg,trace);
    if(e!=ESP_OK){
        atomic_store(&camera_last_error,e);
        ESP_LOGE(TAG,"Camera init: %s",esp_err_to_name(e));
        camera_idle();atomic_store(&busy,false);
        return e==ESP_ERR_INVALID_STATE?ESP_FAIL:e;
    }
    atomic_fetch_add(&camera_open_ok,1);
    atomic_store(&capture_avg,0);atomic_store(&parse_avg,0);atomic_store(&send_avg,0);atomic_store(&capture_peak,0);atomic_store(&write_peak,0);atomic_store(&slow_writes,0);atomic_store(&successful_write_peak,0);atomic_store(&successful_slow_writes,0);atomic_store(&failed_write_peak,0);atomic_store(&quality_now,initial_quality);
atomic_store(&header_avg,0);atomic_store(&payload_avg,0);atomic_store(&trailer_avg,0);atomic_store(&return_avg,0);
atomic_store(&pace_wait_avg,0);atomic_store(&pace_overshoot_avg,0);atomic_store(&pace_samples,0);
atomic_store(&pace_overruns,0);atomic_store(&pace_fallbacks,0);
return ESP_OK;}
esp_err_t fc_claim(void){return fc_claim_mode(false,NULL);}
static void fc_release_camera(fc_capture_trace_t *trace){
    capture_phase_sample(trace,FC_PHASE_BEFORE_RELEASE);
    camera_close_driver();camera_idle();
    capture_phase_sample(trace,FC_PHASE_AFTER_RELEASE);
    atomic_fetch_add(&camera_releases,1);
}
static void fc_release_traced(fc_capture_trace_t *trace){
    fc_release_camera(trace);atomic_store(&busy,false);
}
void fc_release(void){fc_release_traced(NULL);}
void fc_count(size_t n,bool ok){if(ok){atomic_fetch_add(&frames,1);byte_remainder+=n;atomic_fetch_add(&bytes_kib,(unsigned)(byte_remainder/1024));byte_remainder%=1024;}else atomic_fetch_add(&failures,1);}
static void pace_tick(uint32_t left){
    if(left){TickType_t t=pdMS_TO_TICKS((left+999)/1000);vTaskDelay(t?t:1);}
}
static void phase_avg(atomic_uint *value,uint32_t sample,unsigned count){
    unsigned old=atomic_load(value);
    atomic_store(value,count?(unsigned)(((uint64_t)old*7+sample)/8):sample);
}
void fc_pace(int64_t start){
    const int64_t deadline=fc_frame_deadline_us(start,active.fps);
    int64_t before=esp_timer_get_time();
    uint32_t left=fc_pacing_remaining_us(deadline,before);
    if(!left)atomic_fetch_add(&pace_overruns,1);
    if(left){
#ifdef CONFIG_FC_PRECISE_PACING
        bool armed=false;
        if(pace_timer){
            // Timer and semaphore live for the entire boot. Stale callbacks
            // cannot access a freed session; recheck the absolute deadline.
            (void)xSemaphoreTake(pace_ready,0);
            left=fc_pacing_remaining_us(deadline,esp_timer_get_time());
            if(left)armed=esp_timer_start_once(pace_timer,left)==ESP_OK;
        }
        if(armed){
            for(;;){
                // Read remaining time once; do not block after the deadline.
                uint32_t remaining=fc_pacing_remaining_us(deadline,esp_timer_get_time());
                if(!remaining)break;
                // Bounded wait even if the timer callback is delayed or lost.
                if(xSemaphoreTake(pace_ready,pdMS_TO_TICKS((remaining+999)/1000+100)+1)!=pdTRUE){
                    atomic_fetch_add(&pace_fallbacks,1);
                    pace_tick(fc_pacing_remaining_us(deadline,esp_timer_get_time()));
                    break;
                }
            }
            // If the task resumed before the timer dispatch, cancel the
            // outstanding alarm. A callback already in flight is harmless.
            (void)esp_timer_stop(pace_timer);
        }else if(left){
            atomic_fetch_add(&pace_fallbacks,1);
            pace_tick(fc_pacing_remaining_us(deadline,esp_timer_get_time()));
        }
#else
        // Preserve the previous tick policy exactly, including integer floor.
        pace_tick(fc_pacing_remaining_us(start+1000000/active.fps,before));
#endif
    }
    int64_t after=esp_timer_get_time();
    unsigned count=atomic_load(&pace_samples);
    phase_avg(&pace_wait_avg,(uint32_t)(after-before),count);
    phase_avg(&pace_overshoot_avg,fc_pacing_overshoot_us(deadline,after),count);
    atomic_fetch_add(&pace_samples,1);
}
static esp_err_t status(httpd_req_t *r){
    // Only the serialized control HTTP server registers this handler.
    static char s[1024];
    esp_err_t e=ESP_OK;
    httpd_resp_set_type(r,"text/plain; version=0.0.4");
    // Each complete metric group is independently bounded and sent synchronously.
#define METRIC_CHUNK(...) do { \
    int written=snprintf(s,sizeof s,__VA_ARGS__); \
    if(written<0 || (size_t)written>=sizeof s){e=ESP_FAIL;goto metrics_done;} \
    e=httpd_resp_send_chunk(r,s,(size_t)written); \
    if(e!=ESP_OK)goto metrics_done; \
} while(0)
    wifi_ap_record_t ap={0};int rss=esp_wifi_sta_get_ap_info(&ap)==ESP_OK?ap.rssi:0;
    METRIC_CHUNK("fastcam_stream_active %d\nfastcam_frames_total %u\nfastcam_failed_frames_total %u\nfastcam_jpeg_kib_total %u\nfastcam_free_heap_bytes %u\nfastcam_free_psram_bytes %u\nfastcam_wifi_rssi_dbm %d\nfastcam_uptime_seconds %" PRId64 "\nfastcam_capture_wait_ewma_us %u\nfastcam_jpeg_parse_ewma_us %u\nfastcam_send_ewma_us %u\nfastcam_jpeg_quality_setting %u\nfastcam_largest_internal_block_bytes %u\n",atomic_load(&streaming),atomic_load(&frames),atomic_load(&failures),atomic_load(&bytes_kib),(unsigned)esp_get_free_heap_size(),(unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),rss,esp_timer_get_time()/1000000,atomic_load(&capture_avg),atomic_load(&parse_avg),atomic_load(&send_avg),atomic_load(&quality_now),(unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
    
    METRIC_CHUNK("fastcam_cpu_temperature_valid %d\nfastcam_cpu_usage_valid %d\nfastcam_stream_fps %.3f\nfastcam_jpeg_bitrate_bps %u\nfastcam_cpu_frequency_mhz %d\nfastcam_free_internal_heap_bytes %u\nfastcam_min_free_internal_heap_bytes %u\n",atomic_load(&temperature_valid),atomic_load(&cpu_valid),atomic_load(&stream_mfps)/1000.0,atomic_load(&stream_bps),CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ,(unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT),(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
    if(atomic_load(&temperature_valid))METRIC_CHUNK("fastcam_cpu_temperature_celsius %.1f\n",atomic_load(&temperature_tenths)/10.0);
    if(atomic_load(&cpu_valid))METRIC_CHUNK("fastcam_cpu0_usage_percent %u\nfastcam_cpu1_usage_percent %u\n",atomic_load(&cpu0),atomic_load(&cpu1));
    
    METRIC_CHUNK("fastcam_stream_capture_failures_total %u\nfastcam_stream_write_failures_total %u\nfastcam_driver_diagnostics %d\n",atomic_load(&stream_capture_failures),atomic_load(&stream_write_failures),fastcam_driver_stats!=NULL);
    METRIC_CHUNK("fastcam_deferred_capture_config %d\n",fastcam_camera_init_deferred!=NULL && fastcam_camera_start_deferred!=NULL);
    if(fastcam_driver_recovery){
        uint32_t recovery[3];fastcam_driver_recovery(recovery);
        METRIC_CHUNK("fastcam_dma_resyncs_total %u\nfastcam_dma_resync_discarded_events_total %u\nfastcam_dma_resync_suppressed_events_total %u\n",(unsigned)recovery[0],(unsigned)recovery[1],(unsigned)recovery[2]);
    }
    if(fastcam_driver_stats){
        uint32_t d[9];fastcam_driver_stats(d);
        METRIC_CHUNK("fastcam_dma_eof_overflows_total %u\nfastcam_dma_vsync_overflows_total %u\nfastcam_frame_buffer_overflows_total %u\nfastcam_jpeg_bad_soi_total %u\nfastcam_jpeg_missing_eoi_total %u\nfastcam_camera_timeouts_total %u\nfastcam_dma_ring_bytes %u\nfastcam_dma_block_bytes %u\nfastcam_jpeg_buffer_bytes %u\n",(unsigned)d[0],(unsigned)d[1],(unsigned)d[2],(unsigned)d[3],(unsigned)d[4],(unsigned)d[5],(unsigned)d[6],(unsigned)d[7],(unsigned)d[8]);
    }
    
    METRIC_CHUNK("fastcam_capture_wait_peak_us %u\nfastcam_frame_write_peak_us %u\nfastcam_frame_writes_over_100ms %u\n",atomic_load(&capture_peak),atomic_load(&write_peak),atomic_load(&slow_writes));
#ifdef CONFIG_FC_STALL_DIAGNOSTICS
    uint32_t stall_gen,stall_count,stall_total;
    bool stall_complete;
    portENTER_CRITICAL(&stall_lock);
    stall_gen=stall_generation;
    stall_complete=stall_ready;
    stall_count=stall_complete?stall_log.count:0;
    stall_total=stall_complete?stall_log.total:0;
    portEXIT_CRITICAL(&stall_lock);
    METRIC_CHUNK("fastcam_stall_config 1\nfastcam_stall_ready %u\nfastcam_stall_generation %u\nfastcam_stall_count %u\nfastcam_stall_total %u\n",
        (unsigned)stall_complete,(unsigned)stall_gen,(unsigned)stall_count,(unsigned)stall_total);
    for(unsigned i=0;i<stall_count;i++){
        fc_stall_event_t v;
        portENTER_CRITICAL(&stall_lock);
        bool same=stall_ready && stall_generation==stall_gen;
        if(same)v=stall_log.events[i];
        portEXIT_CRITICAL(&stall_lock);
        if(!same){e=ESP_FAIL;goto metrics_done;}
        // Numeric indexed metrics are retained by the existing JSON recorder.
        METRIC_CHUNK("fastcam_stall_%u_attempt %u\nfastcam_stall_%u_write_offset_us %" PRIu64 "\n"
            "fastcam_stall_%u_jpeg_bytes %u\nfastcam_stall_%u_capture_us %u\nfastcam_stall_%u_write_us %u\n"
            "fastcam_stall_%u_header_us %u\nfastcam_stall_%u_payload_us %u\nfastcam_stall_%u_trailer_us %u\n"
            "fastcam_stall_%u_return_us %u\nfastcam_stall_%u_heap_before %u\nfastcam_stall_%u_heap_after %u\n"
            "fastcam_stall_%u_dma_after %u\nfastcam_stall_%u_quality %u\nfastcam_stall_%u_success %u\n",
            i,(unsigned)v.attempt,i,v.write_offset_us,i,(unsigned)v.jpeg_bytes,
            i,(unsigned)v.capture_us,i,(unsigned)v.write_us,i,(unsigned)v.header_us,
            i,(unsigned)v.payload_us,i,(unsigned)v.trailer_us,i,(unsigned)v.return_us,
            i,(unsigned)v.heap_before,i,(unsigned)v.heap_after,i,(unsigned)v.dma_after,
            i,(unsigned)v.quality,i,(unsigned)v.success);
    }
#else
    METRIC_CHUNK("fastcam_stall_config 0\n");
#endif
    METRIC_CHUNK("fastcam_successful_frame_write_peak_us %u\nfastcam_successful_frame_writes_over_100ms %u\nfastcam_failed_frame_write_peak_us %u\n",atomic_load(&successful_write_peak),atomic_load(&successful_slow_writes),atomic_load(&failed_write_peak));
    if(fastcam_driver_samples){
        uint32_t d[4];fastcam_driver_samples(d);
        METRIC_CHUNK("fastcam_dma_event_queue_capacity %u\nfastcam_dma_sampled_pending_peak %u\nfastcam_dma_sampled_processing_peak_us %u\nfastcam_dma_processing_samples %u\n",(unsigned)d[0],(unsigned)d[1],(unsigned)d[2],(unsigned)d[3]);
    }
    
    METRIC_CHUNK("fastcam_dma_contention_config %u\n",(unsigned)(fastcam_driver_contention!=NULL));
    if(fastcam_driver_contention){
        uint32_t d[12];fastcam_driver_contention(d);
        METRIC_CHUNK("fastcam_dma_queue_wait_samples %u\nfastcam_dma_queue_wait_peak_us %u\n"
            "fastcam_dma_queue_wait_over_1ms %u\nfastcam_dma_queue_wait_over_5ms %u\n"
            "fastcam_dma_copy_samples %u\nfastcam_dma_copy_peak_us %u\n"
            "fastcam_dma_final_copy_samples %u\nfastcam_dma_final_copy_peak_us %u\n"
            "fastcam_jpeg_trim_samples %u\nfastcam_jpeg_trim_min_bytes %u\n"
            "fastcam_jpeg_trim_max_bytes %u\nfastcam_jpeg_trim_zero_samples %u\n",
            (unsigned)d[0],(unsigned)d[1],(unsigned)d[2],(unsigned)d[3],
            (unsigned)d[4],(unsigned)d[5],(unsigned)d[6],(unsigned)d[7],
            (unsigned)d[8],(unsigned)d[9],(unsigned)d[10],(unsigned)d[11]);
    }
    METRIC_CHUNK("fastcam_jpeg_integrity_config %u\n",(unsigned)(fastcam_driver_integrity!=NULL));
    if(fastcam_driver_integrity){
        uint32_t d[11];fastcam_driver_integrity(d);
        METRIC_CHUNK("fastcam_jpeg_soi_absent %u\nfastcam_jpeg_soi_shifted %u\n"
            "fastcam_jpeg_soi_shift_max_bytes %u\nfastcam_jpeg_soi_reject_age_peak_us %u\n"
            "fastcam_jpeg_soi_reject_age_over_1ms %u\nfastcam_jpeg_soi_reject_pending_peak %u\n",
            (unsigned)d[0],(unsigned)d[1],(unsigned)d[2],(unsigned)d[3],(unsigned)d[4],(unsigned)d[5]);
        METRIC_CHUNK("fastcam_jpeg_eoi_rejects %u\nfastcam_jpeg_eoi_reject_min_bytes %u\n"
            "fastcam_jpeg_eoi_reject_max_bytes %u\nfastcam_jpeg_empty_vsync %u\n"
            "fastcam_frame_queue_evictions %u\n",
            (unsigned)d[6],(unsigned)d[7],(unsigned)d[8],(unsigned)d[9],(unsigned)d[10]);
    }
    METRIC_CHUNK("fastcam_jpeg_reject_detail_config %u\n",(unsigned)(fastcam_driver_integrity_detail!=NULL));
    if(fastcam_driver_integrity_detail){
        uint32_t d[10];fastcam_driver_integrity_detail(d);
        METRIC_CHUNK("fastcam_jpeg_reject_prefix_samples %u\nfastcam_jpeg_reject_prefix_empty %u\n"
            "fastcam_jpeg_reject_prefix_all_zero %u\nfastcam_jpeg_reject_prefix_all_ff %u\n"
            "fastcam_jpeg_reject_prefix_starts_ff %u\nfastcam_jpeg_reject_prefix_eoi %u\n",
            (unsigned)d[0],(unsigned)d[1],(unsigned)d[2],(unsigned)d[3],(unsigned)d[4],(unsigned)d[5]);
        METRIC_CHUNK("fastcam_dma_reject_nodes_sampled %u\nfastcam_dma_reject_nodes_owned %u\n"
            "fastcam_dma_reject_nodes_zero_length %u\nfastcam_dma_reject_nodes_length_gt_size %u\n",
            (unsigned)d[6],(unsigned)d[7],(unsigned)d[8],(unsigned)d[9]);
    }
    METRIC_CHUNK("fastcam_soi_event_config %u\n",(unsigned)(fastcam_driver_integrity_events!=NULL));
    if(fastcam_driver_integrity_events){
        static uint32_t d[82];fastcam_driver_integrity_events(d);
        unsigned stored=d[1]<=8?d[1]:8;
        METRIC_CHUNK("fastcam_soi_event_total %u\nfastcam_soi_event_stored %u\n",
            (unsigned)d[0],stored);
        for(unsigned i=0;i<stored;i++){
            const uint32_t *v=&d[2+10*i];
            METRIC_CHUNK("fastcam_soi_event_%u_seq %u\nfastcam_soi_event_%u_prev_vsync_seq %u\n"
                "fastcam_soi_event_%u_prev_eof_seq %u\nfastcam_soi_event_%u_eof %u\n"
                "fastcam_soi_event_%u_queue_wait_us %u\nfastcam_soi_event_%u_age_us %u\n"
                "fastcam_soi_event_%u_pending %u\nfastcam_soi_event_%u_offset_plus_one %u\n"
                "fastcam_soi_event_%u_eof_total %u\nfastcam_soi_event_%u_vsync_total %u\n",
                i,(unsigned)v[0],i,(unsigned)v[1],i,(unsigned)v[2],i,(unsigned)v[3],
                i,(unsigned)v[4],i,(unsigned)v[5],i,(unsigned)v[6],i,(unsigned)v[7],
                i,(unsigned)v[8],i,(unsigned)v[9]);
        }
    }
    METRIC_CHUNK("fastcam_eoi_event_config %u\n",(unsigned)(fastcam_driver_eoi_events!=NULL));
    if(fastcam_driver_eoi_events){
        static uint32_t d[66];fastcam_driver_eoi_events(d);
        unsigned stored=d[1]<=8?d[1]:8;
        METRIC_CHUNK("fastcam_eoi_event_total %u\nfastcam_eoi_event_stored %u\n",
            (unsigned)d[0],stored);
        for(unsigned i=0;i<stored;i++){
            const uint32_t *v=&d[2+8*i];
            METRIC_CHUNK("fastcam_eoi_event_%u_length_bytes %u\nfastcam_eoi_event_%u_time_us_low32 %u\n"
                "fastcam_eoi_event_%u_dma_block_bytes %u\nfastcam_eoi_event_%u_pending_dma %u\n"
                "fastcam_eoi_event_%u_pending_frames %u\nfastcam_eoi_event_%u_eof_overflows_total %u\n"
                "fastcam_eoi_event_%u_vsync_overflows_total %u\nfastcam_eoi_event_%u_fb_overflows_total %u\n",
                i,(unsigned)v[0],i,(unsigned)v[1],i,(unsigned)v[2],i,(unsigned)v[3],
                i,(unsigned)v[4],i,(unsigned)v[5],i,(unsigned)v[6],i,(unsigned)v[7]);
        }
    }
    METRIC_CHUNK("fastcam_dma_v29_config %u\nfastcam_dma_v29_qs_plus_one %u\n"
                 "fastcam_dma_v29_dqt %u\nfastcam_dma_v29_qs_errors_total %u\n"
                 "fastcam_dma_v29_yields_total %u\nfastcam_dma_v29_post_low_total %u\n",
                 (unsigned)(fastcam_driver_tx_state && fastcam_driver_tx_events),
                 atomic_load(&qs_initial),atomic_load(&dqt_initial),atomic_load(&qs_errors),
                 atomic_load(&tx_yields),atomic_load(&tx_post_low));
    METRIC_CHUNK("fastcam_dma_boundary_config %u\n",(unsigned)(fastcam_driver_boundary!=NULL));
    if(fastcam_driver_boundary){
        /* Version 24: 5 groups, 4 records each, 14 fields per record. */
        static uint32_t d[291],tx[20];fastcam_driver_boundary(d);
        if(fastcam_driver_tx_events)fastcam_driver_tx_events(tx);
        static const char *const kinds[]={"soi","eoi","stale","good","overflow"};
        static const char *const fields[]={
            "generation","flags","vsync_to_arm_us","arm_us",
            "arm_to_first_eof_us","vsync_span_us","end_queue_wait_us",
            "eof_blocks","length_bytes","event_time_us_low32",
            "observed_generation","start_vsync_us_low32","pending_events","last_eof_to_vsync_us"
        };
        METRIC_CHUNK("fastcam_dma_stale_boundary_events_total %u\n",(unsigned)d[0]);
        for(unsigned g=0;g<5;g++){
            const uint32_t *group=&d[1+58*g];
            unsigned stored=group[1]<=4?group[1]:4;
            METRIC_CHUNK("fastcam_dma_boundary_%s_total %u\nfastcam_dma_boundary_%s_stored %u\n",
                         kinds[g],(unsigned)group[0],kinds[g],stored);
            for(unsigned i=0;i<stored;i++){
                const uint32_t *v=&group[2+14*i];
                for(unsigned f=0;f<12;f+=3){
                    METRIC_CHUNK("fastcam_dma_boundary_%s_%u_%s %u\n"
                                 "fastcam_dma_boundary_%s_%u_%s %u\n"
                                 "fastcam_dma_boundary_%s_%u_%s %u\n",
                                 kinds[g],i,fields[f],(unsigned)v[f],
                                 kinds[g],i,fields[f+1],(unsigned)v[f+1],
                                 kinds[g],i,fields[f+2],(unsigned)v[f+2]);
                }
                if(fastcam_driver_tx_events){
                    unsigned state=tx[g*4+i];
                    METRIC_CHUNK("fastcam_dma_v29_%s_%u_tx_bytes %u\nfastcam_dma_v29_%s_%u_heap_kib %u\n"
                                 "fastcam_dma_v29_%s_%u_backlog %u\n",kinds[g],i,state&32767u,
                                 kinds[g],i,(state>>15)&65535u,kinds[g],i,state>>31);
                }
                METRIC_CHUNK("fastcam_dma_boundary_%s_%u_%s %u\nfastcam_dma_boundary_%s_%u_%s %u\n",
                             kinds[g],i,fields[12],(unsigned)v[12],kinds[g],i,fields[13],(unsigned)v[13]);
            }
        }
    }
    METRIC_CHUNK("fastcam_dma_v28_config %u\n",(unsigned)(fastcam_driver_v28!=NULL));
    if(fastcam_driver_v28){
        static uint32_t v[36];fastcam_driver_v28(v);
        static const char *const stages[]={"generation","start_vsync_us_low32","vsync_to_arm_us",
            "sender_to_dequeue_us","dequeue_to_lock_us","lock_wait_us","start_us","tail_copy_us"};
        METRIC_CHUNK("fastcam_dma_v28_task_cpu_plus_one %u\nfastcam_dma_v28_priority %u\n"
                     "fastcam_dma_v28_gpio_cpu_plus_one %u\nfastcam_dma_v28_stored %u\n",
                     (unsigned)v[0],(unsigned)v[1],(unsigned)v[35],(unsigned)v[2]);
        for(unsigned i=0;i<v[2] && i<4;i++)
            for(unsigned j=0;j<8;j++){
                METRIC_CHUNK("fastcam_dma_v28_%u_%s %u\n",i,stages[j],(unsigned)v[3+8*i+j]);
            }
    }
    METRIC_CHUNK("fastcam_dma_arm_config %u\n",(unsigned)(fastcam_driver_arm!=NULL));
    if(fastcam_driver_arm){
        uint32_t d[16];fastcam_driver_arm(d);
        static const char *const names[]={
            "samples","le250_us","250_to_500_us","500_to_1000_us","1000_to_2000_us",
            "2000_to_3000_us","gt3000_us","peak_us","sender_to_dequeue_peak_us",
            "dequeue_to_lock_peak_us","lock_wait_peak_us","start_peak_us","tail_copy_peak_us",
            "early_restart","fallback_restart","no_restart"
        };
        for(unsigned i=0;i<16;i++)
            METRIC_CHUNK("fastcam_dma_arm_%s %u\n",names[i],(unsigned)d[i]);
    }
    METRIC_CHUNK("fastcam_camera_driver_init_errors_total %u\nfastcam_camera_framesize_retries_total %u\nfastcam_camera_framesize_retry_ok_total %u\nfastcam_camera_last_driver_init_error %u\n",
        atomic_load(&camera_init_errors),atomic_load(&camera_framesize_retries),
        atomic_load(&camera_framesize_retry_ok),atomic_load(&camera_last_driver_init_error));
    METRIC_CHUNK("fastcam_dma_v25_config %u\n",(unsigned)(fastcam_driver_v25!=NULL));
    if(fastcam_driver_v25){
        uint32_t d[20];fastcam_driver_v25(d);
        static const char *const names[]={
            "long_eoi","resync_requested","resync_applied","stale_prearm_eof",
            "late_vsync","eoi_snapshot_count","eoi_generation","eoi_irq_raw",
            "eoi_irq_enabled","eoi_rx_running","eoi_last_gap_us","eoi_span_us",
            "eoi_length_bytes","eoi_blocks","eoi_pending","eoi_arm_us",
            "eoi_tail_nodes","eoi_tail_owned","eoi_tail_empty","eoi_tail_invalid"
        };
        for(unsigned i=0;i<20;i++)
            METRIC_CHUNK("fastcam_dma_v25_%s %u\n",names[i],(unsigned)d[i]);
    }
    METRIC_CHUNK("fastcam_dma_v27_config %u\nfastcam_dma_v27_detached_total %u\nfastcam_dma_v27_tx_throttles_total %u\n",
        (unsigned)(fastcam_driver_warmup && fastcam_driver_pressure && fastcam_driver_detached),
        fastcam_driver_detached?(unsigned)fastcam_driver_detached():0u,atomic_load(&stream_dma_throttles));
    METRIC_CHUNK("fastcam_camera_warmup_errors_total %u\nfastcam_camera_warmup_restarts_total %u\nfastcam_camera_warmup_recovered_total %u\nfastcam_stream_open_errors_total %u\n",
        atomic_load(&camera_warmup_errors),atomic_load(&camera_warmup_restarts),
        atomic_load(&camera_warmup_recovered),atomic_load(&stream_open_errors));
    METRIC_CHUNK("fastcam_dma_v26_config %u\n",(unsigned)(fastcam_driver_v26!=NULL));
    if(fastcam_driver_v26){
        uint32_t d[3];fastcam_driver_v26(d);
        METRIC_CHUNK("fastcam_dma_v26_descriptor_errors_total %u\nfastcam_dma_v26_ring_guard_total %u\nfastcam_dma_v26_jpeg_structure_rejects_total %u\n",
                     (unsigned)d[0],(unsigned)d[1],(unsigned)d[2]);
    }
    METRIC_CHUNK("fastcam_stream_session_id %u\nfastcam_stream_end_reason %u\nfastcam_stream_elapsed_ms %u\nfastcam_stream_tx_heap_waits %u\nfastcam_stream_tx_heap_stops %u\n",
        atomic_load(&stream_session_id),atomic_load(&stream_end_reason),atomic_load(&stream_elapsed_ms),
        atomic_load(&stream_tx_heap_waits),atomic_load(&stream_tx_heap_stops));
    unsigned connections=atomic_load(&wifi_connects);
    METRIC_CHUNK("fastcam_wifi_associations_total %u\nfastcam_wifi_reconnections_total %u\nfastcam_wifi_disconnects_total %u\nfastcam_wifi_ap_changes_total %u\nfastcam_wifi_connect_errors_total %u\nfastcam_wifi_last_disconnect_reason %u\nfastcam_wifi_connection_age_seconds %u\n",connections,connections?connections-1:0,atomic_load(&wifi_disconnects),atomic_load(&wifi_ap_changes),atomic_load(&wifi_connect_errors),atomic_load(&wifi_last_disconnect_reason),wifi_connection_age());
    
    METRIC_CHUNK(
        "fastcam_header_write_ewma_us %u\nfastcam_payload_write_ewma_us %u\nfastcam_trailer_write_ewma_us %u\n"
        "fastcam_fb_return_ewma_us %u\nfastcam_pace_wait_ewma_us %u\nfastcam_pace_overshoot_ewma_us %u\n"
        "fastcam_pace_samples %u\nfastcam_pace_overruns %u\nfastcam_pace_fallbacks %u\n"
        "fastcam_video_stack_sampled %u\nfastcam_video_stack_high_water %u\n",
        atomic_load(&header_avg),atomic_load(&payload_avg),atomic_load(&trailer_avg),atomic_load(&return_avg),
        atomic_load(&pace_wait_avg),atomic_load(&pace_overshoot_avg),atomic_load(&pace_samples),
        atomic_load(&pace_overruns),atomic_load(&pace_fallbacks),(unsigned)atomic_load(&video_stack_sampled),atomic_load(&video_stack_low_water));
    
    METRIC_CHUNK(
        "fastcam_video_stack_config_bytes %u\n"
        "fastcam_telemetry_stack_high_water %u\nfastcam_led_stack_high_water %u\n"
        "fastcam_stream_heap_samples %u\nfastcam_stream_heap_start_bytes %u\n"
        "fastcam_stream_heap_after_init_bytes %u\nfastcam_stream_heap_min_bytes %u\n"
        "fastcam_stream_dma_largest_min_bytes %u\n",
        (unsigned)CONFIG_FC_VIDEO_STACK_BYTES,
        atomic_load(&telemetry_stack_low_water),atomic_load(&led_stack_low_water),
        atomic_load(&stream_heap_samples),atomic_load(&stream_heap_start),
        atomic_load(&stream_heap_after_init),atomic_load(&stream_heap_min),atomic_load(&stream_dma_largest_min));
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
    METRIC_CHUNK("fastcam_adaptive_quality_config 1\nfastcam_adaptive_quality_active %u\n"
        "fastcam_adaptive_quality_changes %u\nfastcam_adaptive_quality_errors %u\n"
        "fastcam_adaptive_jpeg_samples %u\nfastcam_adaptive_jpeg_mean_bytes %u\n"
        "fastcam_adaptive_jpeg_peak_bytes %u\n",
        (unsigned)atomic_load(&adaptive_active),atomic_load(&adaptive_changes),
        atomic_load(&adaptive_errors),atomic_load(&adaptive_jpeg_samples),
        atomic_load(&adaptive_jpeg_mean),atomic_load(&adaptive_jpeg_peak));
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    METRIC_CHUNK("fastcam_adaptive_bandwidth_config 1\nfastcam_adaptive_priority %u\n"
        "fastcam_adaptive_max_quality %u\nfastcam_adaptive_estimate_valid %u\n"
        "fastcam_adaptive_payload_bps %u\nfastcam_adaptive_write_rate_bps %u\n"
        "fastcam_adaptive_target_bytes %u\nfastcam_adaptive_goal_mfps %u\n"
        "fastcam_adaptive_measured_mfps %u\nfastcam_adaptive_limited %u\n",
        atomic_load(&adaptive_session_priority),atomic_load(&adaptive_session_limit),
        (unsigned)atomic_load(&adaptive_link_valid),atomic_load(&adaptive_link_bps),
        atomic_load(&adaptive_write_bps),atomic_load(&adaptive_budget),
        atomic_load(&adaptive_goal_mfps),atomic_load(&adaptive_measured_mfps),
        (unsigned)atomic_load(&adaptive_at_limit));
    METRIC_CHUNK("fastcam_adaptive_camera_feedback %u\nfastcam_adaptive_camera_fault_windows %u\n"
        "fastcam_adaptive_camera_changes %u\nfastcam_adaptive_window_peak_bytes %u\n",
        (unsigned)atomic_load(&adaptive_camera_feedback),atomic_load(&adaptive_camera_fault_windows),
        atomic_load(&adaptive_camera_changes),atomic_load(&adaptive_window_peak));
    METRIC_CHUNK("fastcam_adaptive_startup_preflight_config 1\nfastcam_startup_budget_bytes %u\n"
        "fastcam_startup_preflight_changes %u\nfastcam_startup_preflight_drops %u\n"
        "fastcam_startup_preflight_dropped_bytes %u\n",
        atomic_load(&startup_budget),atomic_load(&startup_preflight_changes),
        atomic_load(&startup_preflight_drops),atomic_load(&startup_preflight_bytes));
    METRIC_CHUNK("fastcam_startup_phase_heap_min_bytes %u\nfastcam_startup_healthy_window %u\n"
        "fastcam_startup_healthy_window_ms %u\n",
        atomic_load(&startup_phase_heap_min),(unsigned)atomic_load(&startup_healthy),
        atomic_load(&startup_healthy_ms));
#else
    METRIC_CHUNK("fastcam_adaptive_bandwidth_config 0\n");
#endif
#ifdef CONFIG_FC_ADAPTIVE_STARTUP
    METRIC_CHUNK("fastcam_adaptive_startup_config 1\n");
#else
    METRIC_CHUNK("fastcam_adaptive_startup_config 0\n");
#endif
    METRIC_CHUNK("fastcam_startup_requested_quality %u\nfastcam_startup_initial_quality %u\n"
        "fastcam_startup_samples %u\nfastcam_startup_jpeg_bytes %u\n"
        "fastcam_startup_jpeg_peak_bytes %u\nfastcam_startup_slow_writes %u\n"
        "fastcam_startup_write_peak_us %u\n",
        atomic_load(&startup_requested),atomic_load(&startup_initial),atomic_load(&startup_samples),
        atomic_load(&startup_jpeg_bytes),atomic_load(&startup_jpeg_peak),atomic_load(&startup_slow),
        atomic_load(&startup_write_peak));
#else
    METRIC_CHUNK("fastcam_adaptive_quality_config 0\nfastcam_adaptive_bandwidth_config 0\n");
#endif
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
    METRIC_CHUNK("fastcam_adaptive_diagnostics_config 1\n"
        "fastcam_adaptive_size_changes %u\nfastcam_adaptive_size_latency_changes %u\n"
        "fastcam_adaptive_recovery_changes %u\nfastcam_adaptive_transition_supported %u\n"
        "fastcam_adaptive_transition_windows %u\nfastcam_adaptive_transition_truncated %u\n"
        "fastcam_adaptive_transition_ms %u\nfastcam_adaptive_transition_eof %u\n"
        "fastcam_adaptive_transition_vsync %u\nfastcam_adaptive_transition_soi %u\n"
        "fastcam_adaptive_transition_eoi %u\n",
        atomic_load(&adaptive_diag.size_changes),atomic_load(&adaptive_diag.latency_changes),
        atomic_load(&adaptive_diag.recovery_changes),(unsigned)(fastcam_driver_stats!=NULL),
        atomic_load(&adaptive_diag.transition_windows),atomic_load(&adaptive_diag.transition_truncated),
        atomic_load(&adaptive_diag.transition_ms),atomic_load(&adaptive_diag.transition_eof),
        atomic_load(&adaptive_diag.transition_vsync),atomic_load(&adaptive_diag.transition_soi),
        atomic_load(&adaptive_diag.transition_eoi));
    for(unsigned i=0;i<FC_JPEG_BINS-1;i++)
        METRIC_CHUNK("fastcam_adaptive_jpeg_bucket_%u_bytes %u\n",fc_jpeg_bounds[i],atomic_load(&adaptive_diag.bins[i]));
    METRIC_CHUNK("fastcam_adaptive_jpeg_bucket_overflow %u\n",atomic_load(&adaptive_diag.bins[FC_JPEG_BINS-1]));
    for(unsigned i=0;i<FC_QUALITY_LEVELS;i++){
        unsigned ms=atomic_load(&adaptive_diag.quality_ms[i]);
        if(ms)METRIC_CHUNK("fastcam_adaptive_quality_q%u_ms %u\n",i,ms);
    }
#else
    METRIC_CHUNK("fastcam_adaptive_diagnostics_config 0\n");
#endif
    METRIC_CHUNK("fastcam_stream_fine_heap_samples %u\nfastcam_stream_fine_heap_min_bytes %u\n"
        "fastcam_stream_heap_handler_exit_bytes %u\nfastcam_stream_heap_floor_after_init_bytes %u\n"
        "fastcam_stream_heap_floor_before_release_bytes %u\nfastcam_stream_heap_floor_handler_exit_bytes %u\n"
        "fastcam_stream_dma_floor_after_init_bytes %u\nfastcam_stream_dma_floor_handler_exit_bytes %u\n",
        atomic_load(&stream_fine_samples),atomic_load(&stream_fine_min),atomic_load(&stream_heap_handler_exit),
        atomic_load(&stream_heap_floor_after_init),atomic_load(&stream_heap_floor_before_release),atomic_load(&stream_heap_floor_handler_exit),
        atomic_load(&stream_dma_floor_after_init),atomic_load(&stream_dma_floor_handler_exit));
    METRIC_CHUNK("fastcam_stream_allocated_after_init_bytes %u\nfastcam_stream_allocated_before_release_bytes %u\n"
        "fastcam_stream_allocated_blocks_after_init %u\nfastcam_stream_allocated_blocks_before_release %u\n"
        "fastcam_stream_cpu_samples %u\nfastcam_stream_cpu0_sum_percent %u\nfastcam_stream_cpu1_sum_percent %u\n"
        "fastcam_stream_cpu0_peak_percent %u\nfastcam_stream_cpu1_peak_percent %u\n",
        atomic_load(&stream_allocated_after_init),atomic_load(&stream_allocated_before_release),
        atomic_load(&stream_blocks_after_init),atomic_load(&stream_blocks_before_release),
        atomic_load(&stream_cpu_samples),atomic_load(&stream_cpu0_sum),atomic_load(&stream_cpu1_sum),
        atomic_load(&stream_cpu0_peak),atomic_load(&stream_cpu1_peak));
#ifdef CONFIG_FC_PRESSURE_DIAGNOSTICS
    METRIC_CHUNK("fastcam_pressure_config 1\nfastcam_pressure_normal_count %u\nfastcam_pressure_normal_min_bytes %u\n"
        "fastcam_pressure_normal_low_count %u\nfastcam_pressure_slow_count %u\nfastcam_pressure_slow_min_bytes %u\n"
        "fastcam_pressure_slow_low_count %u\nfastcam_pressure_peak_us %u\n"
        "fastcam_pressure_peak_before_bytes %u\nfastcam_pressure_peak_after_bytes %u\n",
        atomic_load(&pressure_count[0]),atomic_load(&pressure_min[0]),atomic_load(&pressure_low[0]),
        atomic_load(&pressure_count[1]),atomic_load(&pressure_min[1]),atomic_load(&pressure_low[1]),
        atomic_load(&pressure_peak_us),atomic_load(&pressure_peak_before),atomic_load(&pressure_peak_after));
    METRIC_CHUNK("fastcam_pressure_task_snapshots %u\nfastcam_pressure_task_skips %u\n",
        atomic_load(&pressure_task_snapshots),atomic_load(&pressure_task_skips));
    for(unsigned i=0;i<4;i++)
        METRIC_CHUNK("fastcam_pressure_task_%s_samples %u\nfastcam_pressure_task_%s_sum_percent %u\nfastcam_pressure_task_%s_peak_percent %u\n",
            pressure_task_names[i],atomic_load(&pressure_cpu_count[i]),pressure_task_names[i],atomic_load(&pressure_cpu_sum[i]),
            pressure_task_names[i],atomic_load(&pressure_cpu_peak[i]));
#if defined(CONFIG_LWIP_STATS) && TCP_STATS
    const fc_tcp_session_t tcp=pressure_tcp_read();
    METRIC_CHUNK("fastcam_pressure_tcp_stats_config 1\nfastcam_pressure_tcp_samples %u\nfastcam_pressure_tcp_skips %u\n"
        "fastcam_pressure_tcp_pending %u\n",tcp.samples,tcp.skips,(unsigned)tcp.pending);
    if(tcp.samples)
        METRIC_CHUNK("fastcam_pressure_tcp_xmit %u\nfastcam_pressure_tcp_recv %u\nfastcam_pressure_tcp_drop %u\n"
            "fastcam_pressure_tcp_memerr %u\nfastcam_pressure_tcp_err %u\n",
            tcp.counters.xmit,tcp.counters.recv,tcp.counters.drop,tcp.counters.memerr,tcp.counters.err);
#else
    METRIC_CHUNK("fastcam_pressure_tcp_stats_config 0\n");
#endif
#else
    METRIC_CHUNK("fastcam_pressure_config 0\n");
#endif
#ifdef CONFIG_FC_HEAP_TRACE_WINDOW
    METRIC_CHUNK("fastcam_heap_trace_stack_depth %u\nfastcam_heap_trace_frame_limit %u\n",
        (unsigned)CONFIG_HEAP_TRACING_STACK_DEPTH,
#ifdef CONFIG_FC_HEAP_TRACE_SINGLE_FRAME
        1u
#else
        4u
#endif
        );
    METRIC_CHUNK("fastcam_heap_trace_config 1\nfastcam_heap_trace_buffer_bytes %u\nfastcam_heap_trace_started %u\n"
        "fastcam_heap_trace_stopped %u\nfastcam_heap_trace_errors %u\nfastcam_heap_trace_records %u\n"
        "fastcam_heap_trace_overflow %u\nfastcam_heap_trace_allocations %u\nfastcam_heap_trace_frees %u\n"
        "fastcam_heap_trace_duration_us %u\n",
        (unsigned)sizeof trace_records,atomic_load(&trace_started),atomic_load(&trace_stopped),atomic_load(&trace_errors),
        atomic_load(&trace_count),atomic_load(&trace_overflow),atomic_load(&trace_allocs),atomic_load(&trace_frees),
        atomic_load(&trace_duration_us));
#else
    METRIC_CHUNK("fastcam_heap_trace_config 0\n");
#endif
    METRIC_CHUNK("fastcam_alloc_failures_total %u\nfastcam_alloc_failure_max_bytes %u\nfastcam_alloc_failure_caps_or %u\n"
        "fastcam_stream_heap_before_release_bytes %u\nfastcam_stream_heap_after_release_bytes %u\n",
        atomic_load(&alloc_failures),atomic_load(&alloc_failure_max_bytes),atomic_load(&alloc_failure_caps_or),
        atomic_load(&stream_heap_before_release),atomic_load(&stream_heap_after_release));
#ifdef CONFIG_FC_TX_DIAGNOSTICS
    if(e==ESP_OK)e=emit_latency(r,s,sizeof s,"tx_frame",&frame_latency);
    if(e==ESP_OK)e=emit_latency(r,s,sizeof s,"tx_payload",&payload_latency);
    if(e==ESP_OK)e=emit_latency(r,s,sizeof s,"tx_raw",&raw_latency);
    if(e==ESP_OK)e=emit_latency(r,s,sizeof s,"tx_benchmark_block",&benchmark_latency);
    if(e==ESP_OK){
        METRIC_CHUNK("fastcam_tx_raw_partial_calls %u\nfastcam_tx_raw_failed_calls %u\n",
            atomic_load(&raw_partial),atomic_load(&raw_errors));
    }
#endif
    // Sample this request after the diagnostic formatting, not the preceding request.
    atomic_store(&control_stack_low_water,(unsigned)uxTaskGetStackHighWaterMark(NULL));
    if(e==ESP_OK)METRIC_CHUNK("fastcam_control_stack_high_water %u\n",
        atomic_load(&control_stack_low_water));
    if(e==ESP_OK)e=httpd_resp_send_chunk(r,NULL,0);
metrics_done:
#undef METRIC_CHUNK
    atomic_store(&control_stack_low_water,(unsigned)uxTaskGetStackHighWaterMark(NULL));
    return e;
}
static SemaphoreHandle_t led_lock;
static unsigned led_level;
static int64_t led_deadline;
static esp_err_t led_set(unsigned percent){
    esp_err_t e=ledc_set_duty(LEDC_HIGH_SPEED_MODE,LEDC_CHANNEL_1,percent*1023/100);
    if(e==ESP_OK)e=ledc_update_duty(LEDC_HIGH_SPEED_MODE,LEDC_CHANNEL_1);
    if(e==ESP_OK){led_level=percent;led_deadline=percent?esp_timer_get_time()+CONFIG_FC_LED_TIMEOUT*1000000LL:0;}
    return e;
}
static void led_watch(void *arg){(void)arg;unsigned loops=0;for(;;){vTaskDelay(pdMS_TO_TICKS(500));xSemaphoreTake(led_lock,portMAX_DELAY);if(led_deadline&&esp_timer_get_time()>=led_deadline)led_set(0);xSemaphoreGive(led_lock);if(++loops%20==0)atomic_store(&led_stack_low_water,(unsigned)uxTaskGetStackHighWaterMark(NULL));}}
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
static void led_init(void){led_lock=xSemaphoreCreateMutex();configASSERT(led_lock);ledc_timer_config_t t={.speed_mode=LEDC_HIGH_SPEED_MODE,.duty_resolution=LEDC_TIMER_10_BIT,.timer_num=LEDC_TIMER_1,.freq_hz=5000,.clk_cfg=LEDC_AUTO_CLK};ESP_ERROR_CHECK(ledc_timer_config(&t));ledc_channel_config_t c={.gpio_num=4,.speed_mode=LEDC_HIGH_SPEED_MODE,.channel=LEDC_CHANNEL_1,.timer_sel=LEDC_TIMER_1,.duty=0,.hpoint=0};ESP_ERROR_CHECK(ledc_channel_config(&c));ESP_ERROR_CHECK(led_set(0));configASSERT(xTaskCreate(led_watch,"led_guard",CONFIG_FC_LED_STACK_BYTES,NULL,3,NULL)==pdPASS);}
// Raw JPEG diagnostic, not another video server. The video client owns the camera during playback.
static esp_err_t claim_error(httpd_req_t *r,esp_err_t e){
    if(e==ESP_ERR_INVALID_STATE){
        httpd_resp_set_status(r,"409 Conflict");
        return httpd_resp_sendstr(r,"Camera busy");
    }
    httpd_resp_set_status(r,"503 Service Unavailable");
    char message[96];
    snprintf(message,sizeof message,"Camera initialization failed: %s (0x%x)",esp_err_to_name(e),(unsigned)e);
    return httpd_resp_sendstr(r,message);
}
static esp_err_t snapshot(httpd_req_t *r){
    char auth[128];size_t len=strlen(CONFIG_FC_LED_TOKEN);
    if(!len||len>=sizeof auth||httpd_req_get_hdr_value_str(r,"X-FastCam-Token",auth,sizeof auth)!=ESP_OK||strcmp(auth,CONFIG_FC_LED_TOKEN)){
        httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    esp_err_t claimed=fc_claim();if(claimed!=ESP_OK)return claim_error(r,claimed);
    camera_fb_t *fb=esp_camera_fb_get();
    if(!fb){fc_release();return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Capture failed");}
    httpd_resp_set_type(r,"image/jpeg");httpd_resp_set_hdr(r,"Cache-Control","no-store");
    esp_err_t e=httpd_resp_send(r,(const char *)fb->buf,fb->len);esp_camera_fb_return(fb);fc_release();return e;
}
// Capture-only benchmark: no video transport, no JPEG parsing, no payload transmission.
// Run with all video clients disconnected, under the same scene and settings.
static esp_err_t capture_benchmark_run(httpd_req_t *r,bool extended,unsigned seconds){
    // Only the serialized video HTTP server calls the extended handler.
    // Static scratch avoids consuming the already measured video task stack.
    // Legacy short captures on the control server never touch this storage.
    static fc_capture_trace_t extended_trace;
    fc_capture_trace_t *trace=extended?&extended_trace:NULL;
    if(trace)memset(trace,0,sizeof(*trace));
    esp_err_t claimed=fc_claim_mode(false,trace);if(claimed!=ESP_OK)return claim_error(r,claimed);
    unsigned count=0,failed=0;uint64_t bytes=0;
    unsigned heap_min=0,heap_samples=0;
    int64_t next_heap_sample=0;
    capture_phase_sample(trace,FC_PHASE_CAPTURE_START);
    unsigned width=0,height=0;size_t max_jpeg=0;
#ifdef CONFIG_FC_TIMING_DIAGNOSTICS
    fc_frame_timing_t timing={0};
#endif
    int64_t start=esp_timer_get_time();
    while((extended || count<60) && esp_timer_get_time()-start<(int64_t)seconds*1000000 &&
            (!extended || atomic_load(&settings_generation)==active_generation)){
        if(extended && esp_timer_get_time()>=next_heap_sample){
            unsigned free_now=(unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT);
            if(!heap_samples || free_now<heap_min)heap_min=free_now;
            heap_samples++;next_heap_sample=esp_timer_get_time()+1000000;
        }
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
    bool completed=extended && !failed && elapsed>=(int64_t)seconds*1000000 &&
        atomic_load(&settings_generation)==active_generation;
    capture_phase_sample(trace,FC_PHASE_CAPTURE_END);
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
#endif
    char out[512];
    unsigned actual_xclk=ledc_get_freq(LEDC_LOW_SPEED_MODE,LEDC_TIMER_0);
#ifdef CONFIG_FC_TIMING_DIAGNOSTICS
    const fc_settings_t measured=active;
#endif
    fc_release_traced(trace);
    httpd_resp_set_type(r,"application/json");httpd_resp_set_hdr(r,"Cache-Control","no-store");
    esp_err_t e=ESP_OK;int n;
#define CAPTURE_CHUNK(...) do { \
    n=snprintf(out,sizeof out,__VA_ARGS__); \
    if(n<0||(size_t)n>=sizeof out)return ESP_FAIL; \
    e=httpd_resp_send_chunk(r,out,(size_t)n);if(e!=ESP_OK)return e; \
} while(0)
    CAPTURE_CHUNK("{\"frames\":%u,\"failed\":%u,\"seconds\":%.3f,\"capture_only_fps\":%.3f,\"mean_jpeg_bytes\":%u,\"max_jpeg_bytes\":%u,\"width\":%u,\"height\":%u,\"xclk_configured_hz\":%u,\"cpu_mhz\":%d",count,failed,elapsed/1000000.0,elapsed>0?count*1000000.0/elapsed:0.0,count?(unsigned)(bytes/count):0,(unsigned)max_jpeg,width,height,actual_xclk,CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ);
    if(extended){
        const uint32_t *driver_start=trace->samples[FC_PHASE_CAPTURE_START].counters;
        const uint32_t *driver_end=trace->samples[FC_PHASE_CAPTURE_END].counters;
        CAPTURE_CHUNK(",\"requested_seconds\":%u,\"completed\":%s,\"heap_samples\":%u,\"heap_min_bytes\":%u,\"driver_counters_available\":%s,\"driver_eof\":%u,\"driver_vsync\":%u,\"driver_fb\":%u,\"driver_soi\":%u,\"driver_eoi\":%u,\"driver_timeouts\":%u",
            seconds,completed?"true":"false",heap_samples,heap_min,fastcam_driver_stats?"true":"false",
            (unsigned)(driver_end[0]-driver_start[0]),(unsigned)(driver_end[1]-driver_start[1]),
            (unsigned)(driver_end[2]-driver_start[2]),(unsigned)(driver_end[3]-driver_start[3]),
            (unsigned)(driver_end[4]-driver_start[4]),(unsigned)(driver_end[5]-driver_start[5]));
        CAPTURE_CHUNK(",\"capture_phase_trace_available\":%s,\"capture_phase_trace\":[",
            fastcam_driver_stats?"true":"false");
        if(fastcam_driver_stats){
            for(unsigned i=0;i<FC_PHASE_COUNT;i++){
                const fc_capture_phase_sample_t *v=&trace->samples[i];
                CAPTURE_CHUNK("%s{\"boundary\":\"%s\",\"time_us\":%" PRId64 ",\"counters\":[%u,%u,%u,%u,%u,%u]}",
                    i?",":"",capture_phase_names[i],v->time_us,
                    (unsigned)v->counters[0],(unsigned)v->counters[1],(unsigned)v->counters[2],
                    (unsigned)v->counters[3],(unsigned)v->counters[4],(unsigned)v->counters[5]);
            }
        }
        CAPTURE_CHUNK("]");
    }
#ifdef CONFIG_FC_TIMING_DIAGNOSTICS
    CAPTURE_CHUNK(",\"xclk_mhz\":%d,\"fps_cap\":%d,\"buffers\":%d,\"trim_lines_requested\":%d,\"timestamp_intervals\":%u,\"timestamp_invalid\":%u,\"sensor_timestamp_fps\":%.3f,\"frame_interval_min_us\":%" PRId64 ",\"frame_interval_max_us\":%" PRId64 ",\"frame_interval_mean_us\":%.1f,\"registers\":{",(int)measured.xclk,(int)measured.fps,CONFIG_FC_BUFFERS,0,timing.intervals,timing.invalid,timing.total>0?timing.intervals*1000000.0/timing.total:0.0,timing.min,timing.max,timing.intervals?(double)timing.total/timing.intervals:0.0);
    for(unsigned i=0;i<sizeof regs/sizeof regs[0];i++){
        CAPTURE_CHUNK("%s\"%s\":%d",i?",":"",regs[i].name,values[i]);
    }
    CAPTURE_CHUNK("}}\n");
#else
    CAPTURE_CHUNK("}\n");
#endif
#undef CAPTURE_CHUNK
    return httpd_resp_send_chunk(r,NULL,0);
}
static esp_err_t capture_benchmark(httpd_req_t *r){
    if(!authorized(r)){httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    return capture_benchmark_run(r,false,5);
}
static esp_err_t capture_extended(httpd_req_t *r){
    if(!authorized(r)){httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    char query[24];unsigned seconds=0;
    if(httpd_req_get_url_query_str(r,query,sizeof query)!=ESP_OK || !fc_capture_duration(query,&seconds))
        return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Expected seconds=10..600");
    esp_err_t e=capture_benchmark_run(r,true,seconds);
    // Extended capture runs on the video HTTP server even without MJPEG.
    sample_video_stack();
    return e;
}
extern const char settings_html_start[] asm("_binary_settings_html_start");
static esp_err_t home(httpd_req_t *r){
    httpd_resp_set_type(r,"text/html; charset=utf-8");
    httpd_resp_set_hdr(r,"Cache-Control","no-store");
    return httpd_resp_sendstr(r,settings_html_start);
}
static esp_err_t settings_get(httpd_req_t *r){
    fc_settings_t cfg;xSemaphoreTake(settings_lock,portMAX_DELAY);cfg=desired;xSemaphoreGive(settings_lock);
    char out[1152];size_t used=0;
    int n=snprintf(out,sizeof out,"{\"id\":\"%s\",\"firmware\":\"%s\",\"stream_port\":81,\"uxga_dvp_divider_requested\":%d",device_id,esp_app_get_description()->version,CONFIG_FC_UXGA_DVP_DIVIDER);
    if(n<0||(size_t)n>=sizeof out)return ESP_FAIL;
    used=n;
#define FIELD(k,lo,hi) n=snprintf(out+used,sizeof out-used,",\""#k"\":%" PRId32,cfg.k);if(n<0||(size_t)n>=sizeof out-used)return ESP_FAIL;used+=(size_t)n;
    FC_FIELDS(FIELD)
#undef FIELD
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    n=snprintf(out+used,sizeof out-used,",\"adaptive_bandwidth_config\":true,\"adaptive_active\":%s,"
        "\"adaptive_estimate_valid\":%s,\"adaptive_current_quality\":%u,\"adaptive_target_bytes\":%u,"
        "\"adaptive_payload_bps\":%u,\"adaptive_goal_mfps\":%u,\"adaptive_limited\":%s",
        atomic_load(&adaptive_active)?"true":"false",atomic_load(&adaptive_link_valid)?"true":"false",
        atomic_load(&quality_now),atomic_load(&adaptive_budget),atomic_load(&adaptive_link_bps),
        atomic_load(&adaptive_goal_mfps),atomic_load(&adaptive_at_limit)?"true":"false");
#else
    n=snprintf(out+used,sizeof out-used,",\"adaptive_bandwidth_config\":false,\"adaptive_current_quality\":%u",atomic_load(&quality_now));
#endif
    if(n<0||(size_t)n>=sizeof out-used)return ESP_FAIL;
    used+=(size_t)n;
    xSemaphoreTake(led_lock,portMAX_DELAY);unsigned led=led_level;xSemaphoreGive(led_lock);
    wifi_ap_record_t ap={0};int rss=esp_wifi_sta_get_ap_info(&ap)==ESP_OK?ap.rssi:0;
    n=snprintf(out+used,sizeof out-used,",\"led\":%u,\"led_max\":%d,\"streaming\":%s,\"fps_actual\":%.3f,\"bitrate_bps\":%u,\"rssi\":%d,\"temperature\":%.1f,\"temperature_valid\":%s,\"free_internal\":%u}",led,CONFIG_FC_LED_MAX,atomic_load(&streaming)?"true":"false",atomic_load(&stream_mfps)/1000.0,atomic_load(&stream_bps),rss,atomic_load(&temperature_tenths)/10.0,atomic_load(&temperature_valid)?"true":"false",(unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
    if(n<0||(size_t)n>=sizeof out-used)return ESP_FAIL;
    httpd_resp_set_type(r,"application/json");httpd_resp_set_hdr(r,"Cache-Control","no-store");
    return httpd_resp_sendstr(r,out);
}
static esp_err_t auth_get(httpd_req_t *r){
    if(!authorized(r)){httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    return httpd_resp_sendstr(r,"OK");
}
static esp_err_t settings_post(httpd_req_t *r){
    if(!authorized(r)){httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    char body[512];
    if(!r->content_len||r->content_len>=sizeof body)return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Expected key=value lines");
    size_t got=0;while(got<r->content_len){int n=httpd_req_recv(r,body+got,r->content_len-got);if(n<=0)return ESP_FAIL;got+=n;}
    if(memchr(body,0,got))return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Embedded NUL");
    body[got]=0;
    xSemaphoreTake(settings_lock,portMAX_DELAY);fc_settings_t next;bool valid;
    if(!strcmp(body,"reset=1")){next=defaults;valid=true;}
    else valid=fc_settings_parse(&desired,body,&next);
    esp_err_t e=ESP_OK;
    if(valid && memcmp(&next,&desired,sizeof next)){
        e=settings_save(&next);
        if(e==ESP_OK){desired=next;atomic_fetch_add(&settings_generation,1);}
    }
    xSemaphoreGive(settings_lock);
    if(!valid)return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Invalid setting or range");
    if(e!=ESP_OK)return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Settings not saved");
    return settings_get(r);
}
// Dedicated HTTP server handles the long-lived stream; the settings HTTP server
// remains available. Exactly one camera owner, with no full-frame copy.
static void configure_video_socket(httpd_req_t *r){
#ifdef CONFIG_FC_TCP_NODELAY
    int one=1;
    if(setsockopt(httpd_req_to_sockfd(r),IPPROTO_TCP,TCP_NODELAY,&one,sizeof one)!=0)
        ESP_LOGW(TAG,"TCP_NODELAY unavailable");
#else
    (void)r;
#endif
}
// Report configured affinities, not a sampled task's execution core.
#if defined(CONFIG_CAMERA_CORE0) && CONFIG_CAMERA_CORE0
#define FC_CAMERA_TASK_CORE 0
#elif defined(CONFIG_CAMERA_CORE1) && CONFIG_CAMERA_CORE1
#define FC_CAMERA_TASK_CORE 1
#else
#define FC_CAMERA_TASK_CORE -1
#endif
#if defined(CONFIG_ESP_WIFI_TASK_PINNED_TO_CORE_1) && CONFIG_ESP_WIFI_TASK_PINNED_TO_CORE_1
#define FC_WIFI_TASK_CORE 1
#elif defined(CONFIG_ESP_WIFI_TASK_PINNED_TO_CORE_0) && CONFIG_ESP_WIFI_TASK_PINNED_TO_CORE_0
#define FC_WIFI_TASK_CORE 0
#else
#define FC_WIFI_TASK_CORE -1
#endif
static esp_err_t network_info(httpd_req_t *r){
    wifi_ap_record_t ap={0};
    bool connected=esp_wifi_sta_get_ap_info(&ap)==ESP_OK;
    wifi_bandwidth_t bw=WIFI_BW_HT20;uint8_t protocols=0;int8_t power=0;
    esp_wifi_get_bandwidth(WIFI_IF_STA,&bw);
    esp_wifi_get_protocol(WIFI_IF_STA,&protocols);
    esp_wifi_get_max_tx_power(&power);
    char out[1536];
    unsigned connections=atomic_load(&wifi_connects);
    int n=snprintf(out,sizeof out,
        "{\"connected\":%s,\"rssi\":%d,\"channel\":%u,\"secondary_channel\":%u,"
        "\"station_bandwidth_mhz\":%d,\"station_protocol_mask\":%u,\"ap_11n\":%s,"
        "\"tx_power_quarter_dbm\":%d,\"tcp_send_buffer_config\":%d,"
        "\"wifi_static_tx_buffers\":%d,\"wifi_tx_ba_window\":%d,\"tcp_nodelay\":%s,"
        "\"wifi_dynamic_tx_buffers\":%d,\"mjpeg_transport\":\"%s\","
        "\"association_bandwidth_mhz\":%u,\"bssid\":\"%02x:%02x:%02x:%02x:%02x:%02x\","
        "\"staging_config_bytes\":%u,\"staging_active_bytes\":%u,\"staged_frames_total\":%u,\"staging_fallbacks_total\":%u,"
        "\"dma_free_bytes\":%u,\"dma_largest_bytes\":%u,\"internal_min_bytes\":%u,\"camera_busy\":%s,"
        "\"camera_task_core_config\":%d,\"wifi_task_core_config\":%d,\"video_task_core_config\":%d,"
        "\"lwip_iram_optimization\":%s,\"lwip_extra_iram_optimization\":%s,"
        "\"wifi_scan_policy\":\"%s\",\"wifi_associations_total\":%u,\"wifi_reconnections_total\":%u,"
        "\"wifi_disconnects_total\":%u,\"wifi_ap_changes_total\":%u,\"wifi_connect_errors_total\":%u,"
        "\"wifi_last_disconnect_reason\":%u,\"wifi_connection_age_seconds\":%u,"
        "\"precise_pacing_config\":%s,\"precise_pacing_available\":%s,\"early_fb_return\":%s,\"video_stack_config_bytes\":%u,"
        "\"tx_diagnostics\":%s,\"fold_trailer\":%s,\"tx_segment_bytes\":%u,\"telemetry_stack_config_bytes\":%u,\"led_stack_config_bytes\":%u",
        connected?"true":"false",connected?ap.rssi:0,(unsigned)ap.primary,(unsigned)ap.second,
        bw==WIFI_BW_HT40?40:20,(unsigned)protocols,ap.phy_11n?"true":"false",(int)power,
        CONFIG_LWIP_TCP_SND_BUF_DEFAULT,
#ifdef CONFIG_ESP_WIFI_STATIC_TX_BUFFER_NUM
        CONFIG_ESP_WIFI_STATIC_TX_BUFFER_NUM,
#else
        0,
#endif
#ifdef CONFIG_ESP_WIFI_TX_BA_WIN
        CONFIG_ESP_WIFI_TX_BA_WIN,
#else
        0,
#endif
#ifdef CONFIG_FC_TCP_NODELAY
        "true",
#else
        "false",
#endif
#ifdef CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM
        CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM,
#else
        0,
#endif
#ifdef CONFIG_FC_DIRECT_MJPEG
        "direct",
#else
        "chunked",
#endif
        connected?(ap.second==WIFI_SECOND_CHAN_NONE?20u:40u):0u,
        (unsigned)ap.bssid[0],(unsigned)ap.bssid[1],(unsigned)ap.bssid[2],
        (unsigned)ap.bssid[3],(unsigned)ap.bssid[4],(unsigned)ap.bssid[5],
        (unsigned)CONFIG_FC_MJPEG_STAGING_BYTES,atomic_load(&stage_active_bytes),
        atomic_load(&staged_frames),atomic_load(&stage_fallbacks),
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_DMA),
        (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL|MALLOC_CAP_DMA),
        (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT),
        atomic_load(&busy)?"true":"false",FC_CAMERA_TASK_CORE,FC_WIFI_TASK_CORE,CONFIG_FC_VIDEO_TASK_CORE,
#ifdef CONFIG_LWIP_IRAM_OPTIMIZATION
        "true",
#else
        "false",
#endif
#ifdef CONFIG_LWIP_EXTRA_IRAM_OPTIMIZATION
        "true",
#else
        "false",
#endif
#ifdef CONFIG_FC_WIFI_STRONGEST_AP
        "all_channels_signal",
#else
        "fast_scan",
#endif
        connections,connections?connections-1:0,atomic_load(&wifi_disconnects),
        atomic_load(&wifi_ap_changes),atomic_load(&wifi_connect_errors),
        atomic_load(&wifi_last_disconnect_reason),wifi_connection_age(),
#ifdef CONFIG_FC_PRECISE_PACING
        "true",pace_timer?"true":"false",
#else
        "false","false",
#endif
#ifdef CONFIG_FC_EARLY_FB_RETURN
        "true",
#else
        "false",
#endif
        (unsigned)CONFIG_FC_VIDEO_STACK_BYTES,
#ifdef CONFIG_FC_TX_DIAGNOSTICS
        "true",
#else
        "false",
#endif
#ifdef CONFIG_FC_FOLD_TRAILER
        "true",
#else
        "false",
#endif
        (unsigned)CONFIG_FC_TX_SEGMENT_BYTES,(unsigned)CONFIG_FC_TELEMETRY_STACK_BYTES,
        (unsigned)CONFIG_FC_LED_STACK_BYTES
        );
    if(n<0||(size_t)n>=sizeof out)return ESP_FAIL;
    httpd_resp_set_type(r,"application/json");httpd_resp_set_hdr(r,"Cache-Control","no-store");
    esp_err_t e=httpd_resp_send_chunk(r,out,(size_t)n);
    if(e!=ESP_OK)return e;
    wifi_ps_type_t ps;
    const char *mode="unknown";
    if(esp_wifi_get_ps(&ps)==ESP_OK){
        if(ps==WIFI_PS_NONE)mode="none";
        else if(ps==WIFI_PS_MIN_MODEM)mode="min_modem";
        else if(ps==WIFI_PS_MAX_MODEM)mode="max_modem";
    }
    n=snprintf(out,sizeof out,",\"tcp_timer_interval_ms\":%d,\"tcp_initial_rto_ms\":%d,\"wifi_power_save\":\"%s\",\"tcpip_task_core_config\":%d,\"tcpip_task_priority\":%d,\"tcp_newreno_experiment\":%d",
        CONFIG_LWIP_TCP_TMR_INTERVAL,CONFIG_LWIP_TCP_RTO_TIME,mode,
        (CONFIG_LWIP_TCPIP_TASK_AFFINITY==0?0:CONFIG_LWIP_TCPIP_TASK_AFFINITY==1?1:-1),CONFIG_LWIP_TCPIP_TASK_PRIO,FASTCAM_NEWRENO_EXPERIMENT);
    if(n<0||(size_t)n>=sizeof out)return ESP_FAIL;
    e=httpd_resp_send_chunk(r,out,(size_t)n);
    if(e!=ESP_OK)return e;
    n=snprintf(out,sizeof out,
        ",\"camera_lifecycle\":{\"claims\":%u,\"opened\":%u,\"released\":%u,"
        "\"driver_init_errors\":%u,\"xclk_errors\":%u,\"sensor_errors\":%u,"
        "\"sensor_config_errors\":%u,\"warmup_errors\":%u,\"deinit_errors\":%u,"
        "\"last_open_error\":%d}}",
        atomic_load(&camera_claims),atomic_load(&camera_open_ok),atomic_load(&camera_releases),
        atomic_load(&camera_init_errors),atomic_load(&camera_xclk_errors),atomic_load(&camera_sensor_errors),
        atomic_load(&camera_config_errors),atomic_load(&camera_warmup_errors),atomic_load(&camera_deinit_errors),
        atomic_load(&camera_last_error));
    if(n<0||(size_t)n>=sizeof out)return ESP_FAIL;
    e=httpd_resp_send_chunk(r,out,(size_t)n);
    return e==ESP_OK?httpd_resp_send_chunk(r,NULL,0):e;
}
static int raw_http_write(void *ctx,const char *buf,size_t len){
    return httpd_send((httpd_req_t *)ctx,buf,len);
}
// Idle-only, authenticated, bounded throughput measurement. Use the same HTTP
// server/socket path as video, but no capture or frame processing.
static esp_err_t network_benchmark_impl(httpd_req_t *r){
    if(!authorized(r)){httpd_resp_set_status(r,"403 Forbidden");return httpd_resp_sendstr(r,"Invalid token");}
    char query[64],mode[16],transport[16];
    if(httpd_req_get_url_query_str(r,query,sizeof query)!=ESP_OK ||
       httpd_query_key_value(query,"memory",mode,sizeof mode)!=ESP_OK ||
       (strcmp(mode,"internal")&&strcmp(mode,"psram")))
        return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Use memory=internal or memory=psram");
    esp_err_t transport_result=httpd_query_key_value(query,"transport",transport,sizeof transport);
    if(transport_result!=ESP_OK && transport_result!=ESP_ERR_NOT_FOUND)
        return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Invalid transport");
    bool direct=transport_result==ESP_OK && !strcmp(transport,"direct");
    if(transport_result==ESP_OK && !direct && strcmp(transport,"chunked"))
        return httpd_resp_send_err(r,HTTPD_400_BAD_REQUEST,"Use transport=direct or chunked");
    bool expected=false;
    if(!atomic_compare_exchange_strong(&busy,&expected,true)){
        httpd_resp_set_status(r,"409 Conflict");return httpd_resp_sendstr(r,"Camera busy");
    }
    const size_t block=16384,total=16u*1024u*1024u;
    const uint32_t caps=MALLOC_CAP_8BIT|(!strcmp(mode,"internal")?MALLOC_CAP_INTERNAL:MALLOC_CAP_SPIRAM);
    uint8_t *buf=heap_caps_malloc(block,caps);
    if(!buf){atomic_store(&busy,false);return httpd_resp_send_err(r,HTTPD_500_INTERNAL_SERVER_ERROR,"Benchmark allocation failed");}
    // Fixed pseudo-random bytes; generate once, outside the measured transfer.
    uint32_t seed=0x2468ace1;
    for(size_t i=0;i<block;i++){seed^=seed<<13;seed^=seed>>17;seed^=seed<<5;buf[i]=(uint8_t)seed;}
    configure_video_socket(r);
    size_t sent=0;esp_err_t e=ESP_OK;
#ifdef CONFIG_FC_TX_DIAGNOSTICS
    fc_latency_reset(&benchmark_latency);
#endif
    int64_t start=esp_timer_get_time();
    if(direct){
        char hdr[160];
        int n=snprintf(hdr,sizeof hdr,"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: %zu\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",total);
        if(n<0||(size_t)n>=sizeof hdr || !fc_write_all(raw_http_write,r,hdr,(size_t)n))e=ESP_FAIL;
    }else{
        httpd_resp_set_type(r,"application/octet-stream");
        httpd_resp_set_hdr(r,"Cache-Control","no-store");httpd_resp_set_hdr(r,"Connection","close");
    }
    while(e==ESP_OK && sent<total && esp_timer_get_time()-start<30000000LL){
#ifdef CONFIG_FC_TX_DIAGNOSTICS
        int64_t block_start=esp_timer_get_time();
#endif
        e=direct?(fc_write_segmented(raw_http_write,r,(const char *)buf,block,CONFIG_FC_TX_SEGMENT_BYTES)?ESP_OK:ESP_FAIL):
            httpd_resp_send_chunk(r,(const char *)buf,block);
#ifdef CONFIG_FC_TX_DIAGNOSTICS
        fc_latency_record(&benchmark_latency,(uint32_t)(esp_timer_get_time()-block_start));
#endif
        if(e!=ESP_OK)break;
        sent+=block;
    }
    // Chunked deadline-limited transfers terminate normally; a short direct
    // Content-Length response is deliberately incomplete and rejected by the client.
    bool deadline=sent<total && e==ESP_OK;
    if(e==ESP_OK && !direct)e=httpd_resp_send_chunk(r,NULL,0);
    ESP_LOGI(TAG,"Network benchmark %s: %u bytes in %" PRId64 " us, status=%s, deadline=%d",
        mode,(unsigned)sent,esp_timer_get_time()-start,esp_err_to_name(e),(int)deadline);
    free(buf);atomic_store(&busy,false);
    // Always close the benchmark socket.
    return ESP_FAIL;
}
static esp_err_t network_benchmark(httpd_req_t *r){
    esp_err_t e=network_benchmark_impl(r);
    sample_video_stack();
    return e;
}
static int stream_http_write(void *ctx,const char *buf,size_t len){
#ifdef CONFIG_FC_TX_DIAGNOSTICS
    int64_t start=esp_timer_get_time();
#endif
    int n=raw_http_write(ctx,buf,len);
#ifdef CONFIG_FC_TX_DIAGNOSTICS
    fc_latency_record(&raw_latency,(uint32_t)(esp_timer_get_time()-start));
    if(n<=0 || (size_t)n>len)atomic_fetch_add(&raw_errors,1);
    else if((size_t)n<len)atomic_fetch_add(&raw_partial,1);
#endif
    return n;
}
// Direct MJPEG only. Recheck budget even after a short socket write.
#define FC_TX_HEAP_RESERVE (16u*1024u)
#define FC_TX_HEADROOM (FC_TX_HEAP_RESERVE+8u*1024u)
#define FC_TX_DRAIN (FC_TX_HEADROOM+8u*1024u)
static int stream_budget_write(void *ctx,const char *data,size_t len){
    size_t cap=CONFIG_FC_TX_SEGMENT_BYTES;
    if(!cap || cap>8192)cap=8192;
    bool backlog=fastcam_driver_pressure && fastcam_driver_pressure();
    if(backlog){
        if(cap>2048)cap=2048;
        atomic_fetch_add(&stream_dma_throttles,1);
        // Only sustained backlog earns a tick, at most once per 100 ms.
        // The video server is serialized. Never sleep with a driver lock held.
        int64_t now=esp_timer_get_time();
        if(tx_prior_pressure && now>=tx_next_yield){
            vTaskDelay(1);
            tx_next_yield=esp_timer_get_time()+100000;
            atomic_fetch_add(&tx_yields,1);
        }
    }
    tx_prior_pressure=backlog;
    unsigned avail=sample_fine_heap();
    if(avail<FC_TX_DRAIN){
        atomic_fetch_add(&stream_tx_heap_waits,1);
        int64_t deadline=esp_timer_get_time()+50000;
        do{
            vTaskDelay(1);
            avail=sample_fine_heap();
        }while(avail<FC_TX_DRAIN && esp_timer_get_time()<deadline);
        if(avail<=FC_TX_HEADROOM+2048){
            atomic_fetch_add(&stream_tx_heap_stops,1);
            return -1;
        }
    }
    // Allow two bytes of instantaneous allocation per payload byte above
    // reserve + cushion. This is a budget, not a guarantee about lwIP.
    size_t budget=(avail-FC_TX_HEADROOM)/2;
    if(cap>budget)cap=budget;
    size_t part=len<cap?len:cap;
    if(fastcam_driver_tx_state){
        unsigned kib=avail/1024;
        fastcam_driver_tx_state((uint32_t)part | ((kib>65535?65535:kib)<<15) |
                                (backlog?0x80000000u:0u));
    }
    int n=stream_http_write(ctx,data,part);
    if(fastcam_driver_tx_state)fastcam_driver_tx_state(0);
    if(sample_fine_heap()<FC_TX_HEAP_RESERVE)atomic_fetch_add(&tx_post_low,1);
    return n>0 && (size_t)n<=part?n:-1;
}
static bool stream_payload_guarded(httpd_req_t *r,const char *data,size_t len){
    return fc_write_all(stream_budget_write,r,data,len);
}
static esp_err_t video_write(httpd_req_t *r,bool direct,const char *buf,size_t len){
    if(!direct)return httpd_resp_send_chunk(r,buf,len);
    return fc_write_all(stream_budget_write,r,buf,len)?ESP_OK:ESP_FAIL;
}
static void stage_drop(char **stage){
    if(*stage){free(*stage);*stage=NULL;atomic_store(&stage_active_bytes,0);}
}
static char *stage_start(void){
    const size_t cap=CONFIG_FC_MJPEG_STAGING_BYTES;
    const uint32_t caps=MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT;
    if(!cap)return NULL;
    char *stage=NULL;
    if(fc_stage_can_allocate(heap_caps_get_free_size(caps),heap_caps_get_largest_free_block(caps),cap))
        stage=heap_caps_malloc(cap,caps);
    if(stage && heap_caps_get_free_size(caps)<FC_STAGE_RESERVE)stage_drop(&stage);
    if(stage){atomic_store(&stage_active_bytes,(unsigned)cap);ESP_LOGI(TAG,"JPEG staging: %u bytes",(unsigned)cap);}
    else{atomic_fetch_add(&stage_fallbacks,1);ESP_LOGW(TAG,"JPEG staging unavailable; using direct PSRAM");}
    return stage;
}
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
static bool fc_adaptive_apply_quality(fc_adaptive_t *policy,sensor_t *sensor,unsigned proposal){
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
    uint64_t before_set=(uint64_t)esp_timer_get_time();
    adaptive_transition_finish(before_set,true);
    uint32_t driver_before[9];
    if(fastcam_driver_stats)fastcam_driver_stats(driver_before);
#endif
    if(sensor->set_quality(sensor,(int)proposal)!=0 || !fc_check_qs(sensor,proposal)){
        atomic_fetch_add(&adaptive_errors,1);
        ESP_LOGW(TAG,"Adaptive sensor quality write failed; closing stream");
        return false;
    }
    uint64_t applied_at=(uint64_t)esp_timer_get_time();
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
    fc_adaptive_diag_occupancy(&adaptive_diag,policy->current,applied_at);
    fc_adaptive_diag_changed(&adaptive_diag,policy->reason);
    if(fastcam_driver_stats)fc_adaptive_diag_begin(&adaptive_diag,driver_before,before_set);
#endif
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    if(policy->reason==FC_ADAPT_INTEGRITY)atomic_fetch_add(&adaptive_camera_changes,1);
#endif
    fc_adaptive_applied(policy,proposal,applied_at);
    atomic_store(&quality_now,proposal);
    atomic_fetch_add(&adaptive_changes,1);
    return true;
}
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
static void sample_startup_heap(const fc_adaptive_t *policy,uint64_t now){
    if(!policy->startup_budget || now-policy->startup_begin_us>=4000000ULL)return;
    unsigned sample=internal_free(),old=atomic_load(&startup_phase_heap_min);
    if(!old || sample<old)atomic_store(&startup_phase_heap_min,sample);
}
#endif
#endif
static esp_err_t mjpeg(httpd_req_t *r){
    int64_t session_start=esp_timer_get_time();
    unsigned before_init=internal_free();
    esp_err_t claimed=fc_claim_mode(true,NULL);
    if(claimed!=ESP_OK){
        atomic_fetch_add(&stream_open_errors,1);
        esp_err_t e=claim_error(r,claimed);
        sample_video_stack();
        return e;
    }
#ifdef CONFIG_FC_TX_DIAGNOSTICS
    reset_tx_diagnostics();
#endif
#ifdef CONFIG_FC_STALL_DIAGNOSTICS
    stall_begin();
    int64_t stall_anchor=0;
    uint32_t stall_attempt=0;
#endif
    atomic_fetch_add(&stream_session_id,1);
    atomic_store(&stream_end_reason,FC_END_NONE);atomic_store(&stream_elapsed_ms,0);
    tx_prior_pressure=false;tx_next_yield=0;
    atomic_store(&stream_tx_heap_waits,0);atomic_store(&stream_tx_heap_stops,0);
    atomic_store(&stream_heap_samples,0);
    atomic_store(&stream_fine_samples,0);atomic_store(&stream_fine_min,0);
    atomic_store(&stream_heap_handler_exit,0);atomic_store(&stream_heap_floor_handler_exit,0);
    atomic_store(&stream_dma_floor_handler_exit,0);atomic_store(&stream_heap_floor_before_release,0);
    atomic_store(&stream_allocated_before_release,0);atomic_store(&stream_blocks_before_release,0);
    atomic_store(&stream_heap_floor_after_init,internal_floor());
    atomic_store(&stream_dma_floor_after_init,dma_floor());
    sample_heap_allocated(&stream_allocated_after_init,&stream_blocks_after_init);
    atomic_store(&stream_cpu_samples,0);atomic_store(&stream_cpu0_sum,0);atomic_store(&stream_cpu1_sum,0);
    atomic_store(&stream_cpu0_peak,0);atomic_store(&stream_cpu1_peak,0);
    unsigned cpu_seen=atomic_load(&cpu_sample_pair)>>17;bool cpu_skip=true;
    atomic_store(&stream_heap_start,before_init);
    atomic_store(&stream_heap_after_init,internal_free());
    atomic_store(&stream_heap_before_release,0);
    atomic_store(&stream_heap_after_release,0);
    sample_stream_heap();sample_fine_heap();
    configure_video_socket(r);
    atomic_store(&streaming,true);
#ifdef CONFIG_FC_DIRECT_MJPEG
    const bool direct=true;
#else
    const bool direct=false;
#endif
    char *stage=direct?stage_start():NULL;
    esp_err_t e=ESP_OK;unsigned bad=0;
#ifdef CONFIG_FC_FOLD_TRAILER
    bool pending_trailer=false;
#endif
    if(direct)e=video_write(r,true,FC_DIRECT_HTTP_HEADER,sizeof FC_DIRECT_HTTP_HEADER-1);
    else{
        httpd_resp_set_type(r,"multipart/x-mixed-replace; boundary=fastcam");
        httpd_resp_set_hdr(r,"Cache-Control","no-store");
        httpd_resp_set_hdr(r,"Connection","close");
    }
    sample_stream_heap();sample_fine_heap();
    int64_t next_heap_sample=esp_timer_get_time()+1000000;
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
    // Camera remains owned by this task until fc_release(). No NVS writes.
    sensor_t *adaptive_sensor=esp_camera_sensor_get();
    // The stream owns busy through the last policy access. Reinitialise on
    // every claim and keep policy storage off the video task's call stack.
    static fc_adaptive_t policy;
    memset(&policy,0,sizeof policy);
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    bool adapt=active.adaptive_priority>0 && adaptive_sensor && adaptive_sensor->set_quality;
    fc_adaptive_link_init(&policy,(unsigned)active.quality,(unsigned)active.adaptive_max_quality,
        (unsigned)active.fps,(unsigned)active.adaptive_priority,(uint64_t)esp_timer_get_time());
    atomic_store(&adaptive_session_priority,(unsigned)active.adaptive_priority);
    atomic_store(&adaptive_session_limit,policy.limit);
    atomic_store(&adaptive_goal_mfps,policy.goal_mfps);
    atomic_store(&adaptive_link_bps,0);atomic_store(&adaptive_write_bps,0);
    atomic_store(&adaptive_budget,0);atomic_store(&adaptive_measured_mfps,0);
    atomic_store(&adaptive_link_valid,false);atomic_store(&adaptive_at_limit,false);
    // The weak driver hook is absent in stock builds. Sample at window
    // boundaries only, rather than acquiring the driver lock on every frame.
    bool camera_feedback=adapt && fastcam_driver_stats!=NULL;
    uint32_t integrity_before[9]={0};
    if(camera_feedback)fastcam_driver_stats(integrity_before);
    atomic_store(&adaptive_camera_feedback,camera_feedback);
    atomic_store(&adaptive_window_peak,0);
    atomic_store(&adaptive_camera_fault_windows,0);
    atomic_store(&adaptive_camera_changes,0);
#else
    bool adapt=active.resolution==4 && active.quality<CONFIG_FC_ADAPTIVE_MAX_QUALITY &&
        adaptive_sensor && adaptive_sensor->set_quality;
    fc_adaptive_init(&policy,(unsigned)active.quality,CONFIG_FC_ADAPTIVE_MAX_QUALITY,
        CONFIG_FC_ADAPTIVE_TARGET_KIB*1024u,CONFIG_FC_ADAPTIVE_UPPER_KIB*1024u,
        CONFIG_FC_ADAPTIVE_RECOVERY_KIB*1024u,
        (1000000u+(unsigned)active.fps-1)/(unsigned)active.fps,
        (uint64_t)esp_timer_get_time());
#endif
    fc_adaptive_seed(&policy,atomic_load(&quality_now));
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
    if(adapt)fc_adaptive_startup_begin(&policy,(uint64_t)esp_timer_get_time());
    atomic_store(&startup_budget,policy.startup_budget);
    atomic_store(&startup_preflight_changes,0);atomic_store(&startup_preflight_drops,0);
    atomic_store(&startup_preflight_bytes,0);atomic_store(&startup_phase_heap_min,0);
    atomic_store(&startup_healthy,false);atomic_store(&startup_healthy_ms,0);
#endif
    uint64_t jpeg_total=0;
    int64_t startup_anchor=-1;
    atomic_store(&startup_requested,(unsigned)active.quality);
    atomic_store(&startup_initial,policy.current);
    atomic_store(&startup_samples,0);atomic_store(&startup_jpeg_bytes,0);
    atomic_store(&startup_jpeg_peak,0);atomic_store(&startup_slow,0);
    atomic_store(&startup_write_peak,0);
    atomic_store(&adaptive_changes,0);atomic_store(&adaptive_errors,0);
    atomic_store(&adaptive_jpeg_samples,0);atomic_store(&adaptive_jpeg_mean,0);
    atomic_store(&adaptive_jpeg_peak,0);atomic_store(&adaptive_active,adapt);
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
    fc_adaptive_diag_reset(&adaptive_diag,(uint64_t)esp_timer_get_time());
#endif
#endif
#ifdef CONFIG_FC_PRESSURE_DIAGNOSTICS
    pressure_reset();
    int64_t next_task_sample=esp_timer_get_time();
#endif
#ifdef CONFIG_FC_HEAP_TRACE_WINDOW
    trace_reset();
    int64_t trace_due=esp_timer_get_time()+10000000;
    unsigned trace_frames=0;bool trace_attempted=false;
#endif
    while(e==ESP_OK && atomic_load(&settings_generation)==active_generation){
        int64_t start=esp_timer_get_time();
#ifdef CONFIG_FC_PRESSURE_DIAGNOSTICS
        if(start>=next_task_sample){
            // TCP diagnostics are independent of the bounded task array.
#if defined(CONFIG_LWIP_STATS) && TCP_STATS
            pressure_tcp_request();
#endif
            pressure_task_sample();next_task_sample=start+10000000;
        }
#endif
#ifdef CONFIG_FC_HEAP_TRACE_WINDOW
#ifdef CONFIG_FC_HEAP_TRACE_SINGLE_FRAME
        const unsigned trace_frame_limit=1;
#else
        const unsigned trace_frame_limit=4;
#endif
        if(trace_running && (trace_frames>=trace_frame_limit || start-trace_start_us>=250000))trace_end();
        if(!trace_attempted && start>=trace_due){
            trace_attempted=true;
            if(internal_free()>=48u*1024u)trace_begin(start);
            else atomic_fetch_add(&trace_errors,1);
        }
        if(trace_running)trace_frames++;
#endif
        sample_fine_heap();sample_stream_cpu(&cpu_seen,&cpu_skip);
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
        adaptive_transition_finish((uint64_t)start,false);
#endif
        if(start>=next_heap_sample){
            sample_stream_heap();
            next_heap_sample=start+1000000;
        }
        camera_fb_t *fb=esp_camera_fb_get();
        int64_t captured=esp_timer_get_time();
        peak_update(&capture_peak,(uint32_t)(captured-start));
        if(!fb){atomic_fetch_add(&stream_capture_failures,1);fc_count(0,false);if(++bad>=3){e=ESP_FAIL;break;}continue;}
        size_t len=fb->len;
        // esp32-camera checks JPEG boundaries; confirm framing in O(1).
        if(!fc_jpeg_framed(fb->buf,len)){
            atomic_fetch_add(&stream_capture_failures,1);fc_count(0,false);esp_camera_fb_return(fb);if(++bad>=3){e=ESP_FAIL;break;}continue;
        }
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
        sample_startup_heap(&policy,(uint64_t)captured);
        if(adapt && atomic_load(&settings_generation)==active_generation){
            unsigned proposal=fc_adaptive_startup_preflight(&policy,(uint64_t)captured,(unsigned)len);
            if(proposal!=policy.current){
                // No multipart header has been written. Do not count this as
                // an integrity or transport failure; report the discard separately.
                esp_camera_fb_return(fb);bad=0;
                atomic_fetch_add(&startup_preflight_drops,1);
                atomic_fetch_add(&startup_preflight_bytes,(unsigned)len);
                if(!fc_adaptive_apply_quality(&policy,adaptive_sensor,proposal)){e=ESP_FAIL;break;}
                atomic_store(&startup_preflight_changes,policy.startup_changes);
                sample_startup_heap(&policy,(uint64_t)esp_timer_get_time());
                fc_pace(start);continue;
            }
        }
#endif
        // Only switch between frames; never replay a partially sent JPEG.
        if(stage && heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT)<FC_STAGE_RESERVE){
            stage_drop(&stage);atomic_fetch_add(&stage_fallbacks,1);
            ESP_LOGW(TAG,"JPEG staging released under memory pressure; direct PSRAM for rest of session");
        }
        bad=0;
        // One video handler owns this header through the synchronous write.
        static char hdr[112];
#ifdef CONFIG_FC_FOLD_TRAILER
        int n=fc_mjpeg_header_prefix(hdr,sizeof hdr,len,direct && pending_trailer);
#else
        int n=fc_mjpeg_header(hdr,sizeof hdr,len);
#endif
#ifdef CONFIG_FC_PRESSURE_DIAGNOSTICS
        unsigned pressure_before=internal_free();
#endif
#ifdef CONFIG_FC_STALL_DIAGNOSTICS
        unsigned stall_heap_before=internal_free();
#endif
        int64_t writing=esp_timer_get_time(), header_done, payload_done, finished;
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
        if(startup_anchor<0)startup_anchor=writing;
#endif
#ifdef CONFIG_FC_STALL_DIAGNOSTICS
        if(!stall_attempt)stall_anchor=writing;
        stall_attempt++;
#endif
        uint32_t return_us=0;
        if(n<0||(size_t)n>=sizeof hdr)e=ESP_FAIL;
        else e=video_write(r,direct,hdr,n);
        header_done=esp_timer_get_time();
#ifdef CONFIG_FC_TX_DIAGNOSTICS
        bool header_ok=e==ESP_OK;
#endif
        if(e==ESP_OK){
            if(stage)e=fc_write_staged(stream_budget_write,r,(const char *)fb->buf,len,stage,CONFIG_FC_MJPEG_STAGING_BYTES)?ESP_OK:ESP_FAIL;
            else if(direct)
                e=stream_payload_guarded(r,(const char *)fb->buf,len)?ESP_OK:ESP_FAIL;
            else e=video_write(r,direct,(const char *)fb->buf,len);
        }
        payload_done=esp_timer_get_time();
#ifdef CONFIG_FC_TX_DIAGNOSTICS
        if(n>=0 && (size_t)n<sizeof hdr && header_ok)fc_latency_record(&payload_latency,(uint32_t)(payload_done-header_done));
#endif
#ifdef CONFIG_FC_EARLY_FB_RETURN
        // All synchronous JPEG writes have returned. Never touch fb again.
        esp_camera_fb_return(fb);fb=NULL;
        return_us=(uint32_t)(esp_timer_get_time()-payload_done);
#endif
        int64_t trailer_start=esp_timer_get_time();
#ifdef CONFIG_FC_FOLD_TRAILER
        if(e==ESP_OK && direct)pending_trailer=true;
        else if(e==ESP_OK)e=video_write(r,direct,"\r\n",2);
#else
        if(e==ESP_OK)e=video_write(r,direct,"\r\n",2);
#endif
        finished=esp_timer_get_time();
        uint32_t write_us=(uint32_t)((payload_done-writing)+(finished-trailer_start));
#ifdef CONFIG_FC_TX_DIAGNOSTICS
        fc_latency_record(&frame_latency,write_us);
#endif
        peak_update(&write_peak,write_us);
        if(write_us>100000)atomic_fetch_add(&slow_writes,1);
        if(e==ESP_OK){
            peak_update(&successful_write_peak,write_us);
            if(write_us>100000)atomic_fetch_add(&successful_slow_writes,1);
        }else peak_update(&failed_write_peak,write_us);
        if(fb){
            esp_camera_fb_return(fb);
            return_us=(uint32_t)(esp_timer_get_time()-finished);
        }
        if(e==ESP_OK){
            unsigned count=atomic_load(&pace_samples);
            phase_avg(&header_avg,(uint32_t)(header_done-writing),count);
            phase_avg(&payload_avg,(uint32_t)(payload_done-header_done),count);
            phase_avg(&trailer_avg,(uint32_t)(finished-trailer_start),count);
            phase_avg(&return_avg,return_us,count);
        }
#if defined(CONFIG_FC_PRESSURE_DIAGNOSTICS) || defined(CONFIG_FC_STALL_DIAGNOSTICS)
        unsigned frame_heap_after=sample_fine_heap();
#ifdef CONFIG_FC_PRESSURE_DIAGNOSTICS
        pressure_write(pressure_before,frame_heap_after,write_us);
#endif
#ifdef CONFIG_FC_STALL_DIAGNOSTICS
        if(fc_stall_slow((uint32_t)(captured-start),write_us)){
            fc_stall_event_t event={
                .write_offset_us=(uint64_t)(writing-stall_anchor),.attempt=stall_attempt,
                .jpeg_bytes=(uint32_t)len,.capture_us=(uint32_t)(captured-start),.write_us=write_us,
                .header_us=(uint32_t)(header_done-writing),.payload_us=(uint32_t)(payload_done-header_done),
                .trailer_us=(uint32_t)(finished-trailer_start),.return_us=return_us,
                .heap_before=stall_heap_before,.heap_after=frame_heap_after,
                .dma_after=(uint32_t)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL|MALLOC_CAP_DMA),
                .quality=atomic_load(&quality_now),.success=e==ESP_OK
            };
            portENTER_CRITICAL(&stall_lock);
            fc_stall_offer(&stall_log,&event);
            portEXIT_CRITICAL(&stall_lock);
        }
#endif
#else
        sample_fine_heap();
#endif
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
        sample_startup_heap(&policy,(uint64_t)esp_timer_get_time());
#endif
        if(e!=ESP_OK){
            atomic_store(&stream_end_reason,atomic_load(&stream_tx_heap_stops)?FC_END_HEAP:FC_END_FRAME_WRITE);
            atomic_fetch_add(&stream_write_failures,1);fc_count(0,false);break;
        }
        if(stage)atomic_fetch_add(&staged_frames,1);
        fc_count(len,true);fc_observe(captured-start,0,(writing-captured)+write_us);
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
        // All framebuffer references have been returned. The sensor setter
        // writes a register while capture may be ongoing; hardware validation
        // of transitional JPEGs is required. Never retry a failed write.
        // Successful writes whose start lies in the first two seconds.
        // A write completing after the window still belongs to this cohort.
        if(writing-startup_anchor<2000000){
            atomic_fetch_add(&startup_samples,1);
            atomic_fetch_add(&startup_jpeg_bytes,(unsigned)len);
            peak_update(&startup_jpeg_peak,(unsigned)len);
            peak_update(&startup_write_peak,write_us);
            if(write_us>100000)atomic_fetch_add(&startup_slow,1);
        }
        unsigned samples=atomic_load(&adaptive_jpeg_samples)+1;
        jpeg_total+=len;
        atomic_store(&adaptive_jpeg_mean,(unsigned)(jpeg_total/samples));
        peak_update(&adaptive_jpeg_peak,(unsigned)len);
        atomic_store(&adaptive_jpeg_samples,samples);
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
        fc_adaptive_diag_frame(&adaptive_diag,(unsigned)len);
#endif
        if(adapt && atomic_load(&settings_generation)==active_generation){
#ifdef CONFIG_FC_ADAPTIVE_BANDWIDTH
            uint64_t now=(uint64_t)esp_timer_get_time(),window_start=policy.start_us;
            uint64_t total=now-(uint64_t)start;
            unsigned overhead=total>write_us?(unsigned)(total-write_us):0;
            bool camera_fault=false;
            if(camera_feedback && now>=window_start && now-window_start>=1000000ULL){
                uint32_t integrity_after[9];
                fastcam_driver_stats(integrity_after);
                camera_fault=fc_adaptive_driver_fault(integrity_before,integrity_after);
                memcpy(integrity_before,integrity_after,sizeof integrity_before);
                if(camera_fault)atomic_fetch_add(&adaptive_camera_fault_windows,1);
            }
            unsigned proposal=fc_adaptive_link_observe(&policy,now,(unsigned)len,write_us,overhead,camera_fault);
            if(policy.start_us!=window_start){
                atomic_store(&adaptive_link_valid,policy.link_valid);
                atomic_store(&adaptive_link_bps,policy.link_bps);atomic_store(&adaptive_write_bps,policy.write_bps);
                atomic_store(&adaptive_budget,policy.budget_bytes);atomic_store(&adaptive_measured_mfps,policy.measured_mfps);
                atomic_store(&adaptive_at_limit,policy.limit_reached);
                atomic_store(&adaptive_window_peak,policy.window_peak_bytes);
                if(policy.startup_healthy && camera_feedback){
                    atomic_store(&startup_healthy_ms,policy.startup_healthy_ms);
                    atomic_store(&startup_healthy,true);
                }
            }
#else
            unsigned proposal=fc_adaptive_observe(&policy,(uint64_t)esp_timer_get_time(),
                (unsigned)len,write_us);
#endif
            if(proposal!=policy.current && !fc_adaptive_apply_quality(&policy,adaptive_sensor,proposal)){
                e=ESP_FAIL;break;
            }
        }
#endif
        fc_pace(start);
    }
    atomic_store(&stream_elapsed_ms,(unsigned)((esp_timer_get_time()-session_start)/1000));
    if(atomic_load(&stream_end_reason)==FC_END_NONE)
        atomic_store(&stream_end_reason,e==ESP_OK?FC_END_SETTINGS:FC_END_OTHER);
#ifdef CONFIG_FC_ADAPTIVE_QUALITY
#ifdef CONFIG_FC_ADAPTIVE_DIAGNOSTICS
    uint64_t diag_end=(uint64_t)esp_timer_get_time();
    adaptive_transition_finish(diag_end,true);
    fc_adaptive_diag_occupancy(&adaptive_diag,policy.current,diag_end);
#endif
    atomic_store(&adaptive_active,false);
#endif
#if defined(CONFIG_FC_PRESSURE_DIAGNOSTICS) && defined(CONFIG_LWIP_STATS) && TCP_STATS
    pressure_tcp_finish(); // no late callback may mutate a completed session
#endif
#ifdef CONFIG_FC_HEAP_TRACE_WINDOW
    trace_end(); // also on early disconnect, camera or write failure
#endif
    sample_stream_heap();sample_fine_heap(); // camera and staging are still live
    atomic_store(&stream_heap_floor_before_release,internal_floor());
    sample_heap_allocated(&stream_allocated_before_release,&stream_blocks_before_release);
    atomic_store(&stream_heap_before_release,internal_free());
    stage_drop(&stage);
    atomic_store(&streaming,false);fc_release_camera(NULL);
    atomic_store(&stream_heap_after_release,internal_free());
    // A changed configuration terminates the response; reconnect applies it.
    if(e==ESP_OK){
#ifdef CONFIG_FC_FOLD_TRAILER
        if(direct && pending_trailer)e=video_write(r,direct,"\r\n--fastcam--\r\n",sizeof "\r\n--fastcam--\r\n"-1);
        else
#endif
        e=video_write(r,direct,"--fastcam--\r\n",sizeof "--fastcam--\r\n"-1);
        if(e==ESP_OK && !direct)e=httpd_resp_send_chunk(r,NULL,0);
    }
#ifdef CONFIG_FC_HEAP_TRACE_WINDOW
    // Print allocation PCs only to the local serial console, after tracing and
    // camera release. Never expose allocation addresses on the unauthenticated API.
    if(atomic_load(&trace_stopped))heap_trace_dump_caps(MALLOC_CAP_INTERNAL);
#endif
    atomic_store(&stream_heap_handler_exit,internal_free());
    atomic_store(&stream_heap_floor_handler_exit,internal_floor());
    atomic_store(&stream_dma_floor_handler_exit,dma_floor());
    sample_video_stack();
#ifdef CONFIG_FC_STALL_DIAGNOSTICS
    stall_finish();
#endif
    // Publish idle only after all session metrics and closing writes are done.
    atomic_store(&busy,false);
    // Return an error to HTTPD after ending the multipart response to close
    // the session even if the peer ignores Connection: close.
    return ESP_FAIL;
}
static void discovery_start(void){
#ifdef CONFIG_FC_DISCOVERY
    char host[24];snprintf(host,sizeof host,"fastcam-%s",device_id);
    esp_err_t e=mdns_init();
    if(e==ESP_OK)e=mdns_hostname_set(host);
    if(e==ESP_OK)e=mdns_instance_name_set(host);
    mdns_txt_item_t txt[]={{"id",device_id},{"path","/api/settings"},{"stream_port","81"}};
    if(e==ESP_OK)e=mdns_service_add(host,"_fastcam","_tcp",80,txt,3);
    if(e!=ESP_OK)ESP_LOGW(TAG,"mDNS unavailable: %s",esp_err_to_name(e));
#endif
}
static void wifi_connect(void){
    esp_err_t e=esp_wifi_connect();
    if(e!=ESP_OK){
        atomic_fetch_add(&wifi_connect_errors,1);
        ESP_LOGW(TAG,"Wi-Fi connect request: %s",esp_err_to_name(e));
    }
}
static void wifi_event(void *arg,esp_event_base_t base,int32_t id,void *data){
    (void)arg;
    if(base==WIFI_EVENT){
        if(id==WIFI_EVENT_STA_START){
            wifi_connect();
        }else if(id==WIFI_EVENT_STA_CONNECTED){
            const wifi_event_sta_connected_t *e=data;
            if(atomic_load(&wifi_connects)&&memcmp(wifi_previous_bssid,e->bssid,6))
                atomic_fetch_add(&wifi_ap_changes,1);
            memcpy(wifi_previous_bssid,e->bssid,6);
            atomic_store(&wifi_connected_since,(unsigned)(esp_timer_get_time()/1000000));
            atomic_store(&wifi_ip_ready,false);
            atomic_fetch_add(&wifi_connects,1);
            atomic_store(&wifi_associated,true);
            ESP_LOGI(TAG,"Wi-Fi associated: " MACSTR " channel %u",MAC2STR(e->bssid),(unsigned)e->channel);
        }else if(id==WIFI_EVENT_STA_DISCONNECTED){
            const wifi_event_sta_disconnected_t *e=data;
            atomic_store(&wifi_ip_ready,false);
            atomic_store(&wifi_associated,false);
            atomic_fetch_add(&wifi_disconnects,1);
            atomic_store(&wifi_last_disconnect_reason,e->reason);
            ESP_LOGW(TAG,"Wi-Fi disconnected: reason %u",(unsigned)e->reason);
            wifi_connect();
        }else if(id==WIFI_EVENT_STA_STOP){
            atomic_store(&wifi_ip_ready,false);
            atomic_store(&wifi_associated,false);
        }
    }else if(base==IP_EVENT&&id==IP_EVENT_STA_LOST_IP){
        atomic_store(&wifi_ip_ready,false);
    }else if(base==IP_EVENT&&id==IP_EVENT_STA_GOT_IP){
        atomic_store(&wifi_ip_ready,true);
        ip_event_got_ip_t *e=data;
        ESP_LOGI(TAG,"IP: " IPSTR,IP2STR(&e->ip_info.ip));
    }
}
static esp_err_t camera_open(unsigned initial_quality,fc_capture_trace_t *trace,bool *stalled){
    camera_config_t c={.pin_pwdn=32,.pin_reset=-1,.pin_xclk=0,.pin_sccb_sda=26,.pin_sccb_scl=27,.pin_d7=35,.pin_d6=34,.pin_d5=39,.pin_d4=36,.pin_d3=21,.pin_d2=19,.pin_d1=18,.pin_d0=5,.pin_vsync=25,.pin_href=23,.pin_pclk=22,.xclk_freq_hz=active.xclk*1000000,.ledc_timer=LEDC_TIMER_0,.ledc_channel=LEDC_CHANNEL_0,.pixel_format=PIXFORMAT_JPEG,.jpeg_quality=(int)initial_quality,.fb_count=CONFIG_FC_BUFFERS,.fb_location=CAMERA_FB_IN_PSRAM,.grab_mode=CONFIG_FC_BUFFERS>1?CAMERA_GRAB_LATEST:CAMERA_GRAB_WHEN_EMPTY};
    const framesize_t sizes[]={FRAMESIZE_VGA,FRAMESIZE_SVGA,FRAMESIZE_XGA,FRAMESIZE_HD,FRAMESIZE_UXGA,FRAMESIZE_CIF,FRAMESIZE_QVGA};c.frame_size=sizes[active.resolution];
    capture_phase_sample(trace,FC_PHASE_BEFORE_INIT);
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
            camera_idle();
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
    capture_phase_sample(trace,FC_PHASE_AFTER_INIT);
    if(active.xclk>20){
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
    rc |= sensor->set_whitebal(sensor,active.auto_wb);
    rc |= sensor->set_awb_gain(sensor,active.auto_wb);
    rc |= sensor->set_wb_mode(sensor,active.wb_mode);
    rc |= sensor->set_exposure_ctrl(sensor,active.auto_exposure);
    rc |= sensor->set_gain_ctrl(sensor,active.auto_gain);
    if(!active.auto_exposure)rc |= sensor->set_aec_value(sensor,active.aec_value);
    if(!active.auto_gain)rc |= sensor->set_agc_gain(sensor,active.agc_gain);
    rc |= sensor->set_ae_level(sensor,active.ae_level);
    rc |= sensor->set_brightness(sensor,active.brightness);
    rc |= sensor->set_contrast(sensor,active.contrast);
    rc |= sensor->set_saturation(sensor,active.saturation);
    rc |= sensor->set_hmirror(sensor,active.hmirror);
    rc |= sensor->set_vflip(sensor,active.vflip);
    if(rc){atomic_fetch_add(&camera_config_errors,1);ESP_LOGE(TAG,"Sensor colour/exposure configuration failed");camera_close_driver();return ESP_FAIL;}
    capture_phase_sample(trace,FC_PHASE_BEFORE_DVP);
#if CONFIG_FC_UXGA_DVP_DIVIDER > 0
    if(active.resolution==4 && active.xclk==24){
        int result=fc_uxga_dvp_divider(sensor,CONFIG_FC_UXGA_DVP_DIVIDER);
        if(result!=FC_TIMING_APPLIED){
            atomic_fetch_add(&camera_config_errors,1);
            ESP_LOGE(TAG,"UXGA DVP experiment rejected (%d)",result);
            camera_close_driver();return ESP_FAIL;
        }
        ESP_LOGI(TAG,"Experimental UXGA DVP divider: %d",CONFIG_FC_UXGA_DVP_DIVIDER);
    }
#endif
    capture_phase_sample(trace,FC_PHASE_AFTER_CONFIG);
    // Settle sensor output before arming capture in the patched driver.
    // Stock builds still discard buffered startup frames.
    vTaskDelay(pdMS_TO_TICKS(1000));
    if(!fc_check_qs(sensor,initial_quality)){
        atomic_fetch_add(&camera_config_errors,1);
        camera_close_driver();return ESP_FAIL;
    }
    atomic_store(&qs_initial,initial_quality+1);
    capture_phase_sample(trace,FC_PHASE_AFTER_SETTLE);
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
void app_main(void){
#ifdef CONFIG_FC_OTA
    fc_ota_boot();
#endif
    ESP_ERROR_CHECK(heap_caps_register_failed_alloc_callback(allocation_failed));
    esp_err_t n=nvs_flash_init();
#ifndef CONFIG_FC_OTA
    if(n==ESP_ERR_NVS_NO_FREE_PAGES||n==ESP_ERR_NVS_NEW_VERSION_FOUND){ESP_ERROR_CHECK(nvs_flash_erase());n=nvs_flash_init();}
#endif
    // OTA builds never erase persisted settings on an NVS initialization error.
    ESP_ERROR_CHECK(n);
    settings_init();camera_idle();led_init();
    ESP_ERROR_CHECK(esp_netif_init());ESP_ERROR_CHECK(esp_event_loop_create_default());esp_netif_create_default_wifi_sta();wifi_init_config_t w=WIFI_INIT_CONFIG_DEFAULT();ESP_ERROR_CHECK(esp_wifi_init(&w));ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT,ESP_EVENT_ANY_ID,wifi_event,NULL));ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT,IP_EVENT_STA_GOT_IP,wifi_event,NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT,IP_EVENT_STA_LOST_IP,wifi_event,NULL));
    wifi_config_t cfg={0};if(!strlen(CONFIG_FC_SSID)||strlen(CONFIG_FC_SSID)>sizeof cfg.sta.ssid||strlen(CONFIG_FC_PASSWORD)>sizeof cfg.sta.password){ESP_LOGE(TAG,"Set Wi-Fi credentials via menuconfig");return;}
    memcpy(cfg.sta.ssid,CONFIG_FC_SSID,strlen(CONFIG_FC_SSID));memcpy(cfg.sta.password,CONFIG_FC_PASSWORD,strlen(CONFIG_FC_PASSWORD));cfg.sta.threshold.authmode=WIFI_AUTH_WPA2_PSK;
    // Scan the entire configured regulatory channel set before selecting an AP.
    // No hardcoded BSSID or minimum RSSI: weaker APs remain a fallback.
#ifdef CONFIG_FC_WIFI_STRONGEST_AP
    cfg.sta.scan_method=WIFI_ALL_CHANNEL_SCAN;
    cfg.sta.sort_method=WIFI_CONNECT_AP_BY_SIGNAL;
#else
    cfg.sta.scan_method=WIFI_FAST_SCAN;
#endif
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA,&cfg));ESP_ERROR_CHECK(esp_wifi_start());ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(CONFIG_FC_WIFI_POWER));
#ifdef CONFIG_FC_WIFI_PS
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_MIN_MODEM));
#else
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
#endif
#ifdef CONFIG_FC_PRECISE_PACING
    // Initialise before either HTTP task can read the timer handle.
    pace_init();
#endif
    httpd_handle_t a=NULL;httpd_config_t h=HTTPD_DEFAULT_CONFIG();h.max_open_sockets=3;h.max_uri_handlers=10;
#ifdef CONFIG_FC_OTA
    h.max_uri_handlers=13;
#endif
#ifdef CONFIG_FC_WIFI_MESH_DIAGNOSTICS
    h.max_uri_handlers+=3;
#endif
    h.stack_size=6144;h.send_wait_timeout=3;h.recv_wait_timeout=3;ESP_ERROR_CHECK(httpd_start(&a,&h));httpd_uri_t u={.uri="/",.method=HTTP_GET,.handler=home};ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/metrics";u.handler=status;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/led";u.handler=led_get;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.method=HTTP_POST;u.handler=led_post;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/snapshot";u.method=HTTP_GET;u.handler=snapshot;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/benchmark";u.handler=capture_benchmark;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/settings";u.handler=settings_get;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.method=HTTP_POST;u.handler=settings_post;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/auth";u.method=HTTP_GET;u.handler=auth_get;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));u.uri="/api/network";u.handler=network_info;ESP_ERROR_CHECK(httpd_register_uri_handler(a,&u));
#ifdef CONFIG_FC_OTA
    ESP_ERROR_CHECK(fc_ota_register(a,&busy));
#endif
#ifdef CONFIG_FC_WIFI_MESH_DIAGNOSTICS
    ESP_ERROR_CHECK(fc_wifi_mesh_register(a,&busy,&wifi_connects,&wifi_ip_ready,authorized));
#endif
    httpd_handle_t video=NULL;httpd_config_t v=HTTPD_DEFAULT_CONFIG();v.server_port=81;v.ctrl_port=32769;v.max_open_sockets=1;v.backlog_conn=1;v.stack_size=CONFIG_FC_VIDEO_STACK_BYTES;v.send_wait_timeout=3;v.recv_wait_timeout=3;v.lru_purge_enable=false;
    if(CONFIG_FC_VIDEO_TASK_CORE>=0)v.core_id=CONFIG_FC_VIDEO_TASK_CORE;
    ESP_ERROR_CHECK(httpd_start(&video,&v));httpd_uri_t stream={.uri="/stream",.method=HTTP_GET,.handler=mjpeg};ESP_ERROR_CHECK(httpd_register_uri_handler(video,&stream));stream.uri="/api/network-benchmark";stream.handler=network_benchmark;ESP_ERROR_CHECK(httpd_register_uri_handler(video,&stream));stream.uri="/api/capture-benchmark";stream.handler=capture_extended;ESP_ERROR_CHECK(httpd_register_uri_handler(video,&stream));
    discovery_start();configASSERT(xTaskCreate(telemetry_task,"telemetry",CONFIG_FC_TELEMETRY_STACK_BYTES,NULL,2,NULL)==pdPASS);
#ifdef CONFIG_FC_OTA
    fc_ota_ready();
#endif
}
