#include "sdkconfig.h"
#ifdef CONFIG_FC_OTA
#include "ota.h"
#include "ota_protocol.h"
#include <stdio.h>
#include <stdlib.h>
#include "esp_app_desc.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/sha256.h"

#if !CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE || !CONFIG_PARTITION_TABLE_CUSTOM
#error FastCam OTA requires the custom dual-slot table and bootloader rollback
#endif

static const char *TAG="fastcam_ota";
static atomic_bool *busy;
enum { TRIAL_NONE, TRIAL_PENDING, TRIAL_CONFIRMING, TRIAL_EXPIRING };
static atomic_int trial=TRIAL_NONE;
static atomic_bool ready=false;
static int64_t deadline_us;

static esp_err_t reply(httpd_req_t *r, const char *status, const char *message) {
    httpd_resp_set_status(r,status);
    httpd_resp_set_type(r,"text/plain");
    httpd_resp_set_hdr(r,"Connection","close");
    httpd_resp_sendstr(r,message);
    // Close on error, including rejected uploads with unread request bytes.
    return ESP_FAIL;
}

static bool auth(httpd_req_t *r) {
    char value[128];
    size_t n=strlen(CONFIG_FC_LED_TOKEN);
    if(n<FC_OTA_MIN_TOKEN || n>=sizeof value ||
       httpd_req_get_hdr_value_str(r,"X-FastCam-Token",value,sizeof value)!=ESP_OK ||
       strlen(value)!=n) return false;
    unsigned diff=0;
    for(size_t i=0;i<n;i++) diff|=(unsigned char)value[i]^(unsigned char)CONFIG_FC_LED_TOKEN[i];
    return diff==0;
}

static bool claim(void) {
    bool expected=false;
    return atomic_compare_exchange_strong(busy,&expected,true);
}

static bool valid_layout(const esp_partition_t *running, const esp_partition_t *next) {
    const esp_partition_t *metadata=esp_partition_find_first(ESP_PARTITION_TYPE_DATA,ESP_PARTITION_SUBTYPE_DATA_OTA,NULL);
    if(!metadata || metadata->address!=0x3f0000 || metadata->size!=0x2000) return false;
    if(!running || !next || running->size!=FC_OTA_SLOT_BYTES || next->size!=FC_OTA_SLOT_BYTES) return false;
    return (running->address==0x10000 && next->address==0x200000 &&
            running->subtype==ESP_PARTITION_SUBTYPE_APP_OTA_0 && next->subtype==ESP_PARTITION_SUBTYPE_APP_OTA_1) ||
           (running->address==0x200000 && next->address==0x10000 &&
            running->subtype==ESP_PARTITION_SUBTYPE_APP_OTA_1 && next->subtype==ESP_PARTITION_SUBTYPE_APP_OTA_0);
}

static bool running_valid(const esp_partition_t *p) {
    esp_ota_img_states_t state;
    return esp_ota_get_state_partition(p,&state)==ESP_OK && state==ESP_OTA_IMG_VALID;
}

static void trial_watch(void *arg) {
    (void)arg;
    for (;;) {
        int state=atomic_load(&trial);
        if(state==TRIAL_NONE) break;
        if(state==TRIAL_PENDING && esp_timer_get_time()>=deadline_us) {
            int expected=TRIAL_PENDING;
            if(atomic_compare_exchange_strong(&trial,&expected,TRIAL_EXPIRING)) {
                ESP_LOGW(TAG,"New firmware not confirmed; rolling back");
                esp_err_t err=esp_ota_mark_app_invalid_rollback_and_reboot();
                ESP_LOGE(TAG,"Rollback returned: %s; resetting pending image",esp_err_to_name(err));
                esp_restart();
            }
        }
        vTaskDelay(pdMS_TO_TICKS(250));
    }
    vTaskDelete(NULL);
}

void fc_ota_boot(void) {
    esp_ota_img_states_t state;
    const esp_partition_t *p=esp_ota_get_running_partition();
    if(esp_ota_get_state_partition(p,&state)==ESP_OK && state==ESP_OTA_IMG_PENDING_VERIFY) {
        deadline_us=esp_timer_get_time()+(int64_t)FC_OTA_TRIAL_SECONDS*1000000;
        atomic_store(&trial,TRIAL_PENDING);
        if(xTaskCreate(trial_watch,"ota_trial",3072,NULL,3,NULL)!=pdPASS) {
            ESP_LOGE(TAG,"Cannot allocate trial monitor; resetting for rollback");
            esp_restart();
        }
    }
}

bool fc_ota_pending(void) { return atomic_load(&trial)!=TRIAL_NONE; }
void fc_ota_ready(void) { atomic_store(&ready,true); }

static esp_err_t status(httpd_req_t *r) {
    if(!auth(r)) return reply(r,"403 Forbidden","OTA requires a strong control token");
    const esp_partition_t *p=esp_ota_get_running_partition(), *next=esp_ota_get_next_update_partition(NULL);
    const esp_app_desc_t *desc=esp_app_get_description();
    char sha[65], out[512];
    fc_ota_hex(desc->app_elf_sha256,sha);
    bool pending=fc_ota_pending(), layout=valid_layout(p,next);
    int64_t remaining=pending ? (deadline_us-esp_timer_get_time())/1000000 : 0;
    if(remaining<0) remaining=0;
    snprintf(out,sizeof out,
        "{\"protocol\":\"%s\",\"version\":\"%s\",\"elf_sha256\":\"%s\",\"slot\":\"%s\","
        "\"next_slot\":\"%s\",\"max_bytes\":%u,\"pending\":%s,\"remaining_seconds\":%lld,"
        "\"ready\":%s,\"camera_busy\":%s,\"can_update\":%s}",
        FC_OTA_PROTOCOL,desc->version,sha,p->label,layout?next->label:"",
        layout?(unsigned)next->size:0,pending?"true":"false",(long long)remaining,
        atomic_load(&ready)?"true":"false",atomic_load(busy)?"true":"false",
        layout && !pending && running_valid(p) && atomic_load(&ready)?"true":"false");
    httpd_resp_set_type(r,"application/json");
    return httpd_resp_sendstr(r,out);
}

static esp_err_t upload(httpd_req_t *r) {
    if(!auth(r)) return reply(r,"403 Forbidden","OTA requires a strong control token");
    if(!atomic_load(&ready) || fc_ota_pending()) return reply(r,"409 Conflict","Confirm current boot before updating");
    const esp_partition_t *p=esp_ota_get_running_partition(), *next=esp_ota_get_next_update_partition(NULL);
    if(!valid_layout(p,next) || !running_valid(p)) return reply(r,"409 Conflict","No verified rollback slot/layout");
    if(!fc_ota_length_valid(r->content_len,next->size)) return reply(r,"413 Payload Too Large","Invalid firmware size");
    char hex[65]; uint8_t expected[32], actual[32];
    if(httpd_req_get_hdr_value_str(r,"X-FastCam-SHA256",hex,sizeof hex)!=ESP_OK ||
       !fc_ota_parse_sha(hex,expected)) return reply(r,"400 Bad Request","SHA256 header required");
    if(!claim()) return reply(r,"409 Conflict","Camera busy; stop all clients");

    // Camera and synthetic benchmark share this exclusive claim. No flash
    // operation occurs during active camera capture or stream transmission.
    const char *error="Firmware update failed";
    uint8_t *chunk=heap_caps_malloc(4096,MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT);
    esp_ota_handle_t handle=0;
    bool opened=false;
    mbedtls_sha256_context hash;
    mbedtls_sha256_init(&hash);
    fc_ota_marker_t marker={0};
    if(!chunk) { error="Insufficient update memory"; goto fail; }
    if(mbedtls_sha256_starts(&hash,0)!=0) goto fail;
    int64_t until=esp_timer_get_time()+180LL*1000000;
    if(esp_ota_begin(next,r->content_len,&handle)!=ESP_OK) goto fail;
    opened=true;
    size_t left=r->content_len;
    while(left) {
        if(esp_timer_get_time()>=until) { error="Upload deadline"; goto fail; }
        int received=httpd_req_recv(r,(char *)chunk,left<4096?left:4096);
        if(received<=0) { error="Incomplete upload"; goto fail; }
        if(mbedtls_sha256_update(&hash,chunk,(size_t)received)!=0) goto fail;
        fc_ota_marker_feed(&marker,chunk,(size_t)received);
        if(esp_ota_write(handle,chunk,(size_t)received)!=ESP_OK) { error="Image write/validation failure"; goto fail; }
        left-=(size_t)received;
    }
    if(mbedtls_sha256_finish(&hash,actual)!=0 || memcmp(expected,actual,sizeof actual)) {
        error="Firmware SHA256 mismatch"; goto fail;
    }
    if(!marker.found) { error="Image lacks FastCam OTA protocol"; goto fail; }
    // esp_ota_end validates the ESP image and frees its handle even on failure.
    esp_err_t err=esp_ota_end(handle);
    opened=false;
    if(err!=ESP_OK) { error="ESP image validation failed"; goto fail; }
    esp_app_desc_t candidate;
    if(esp_ota_get_partition_description(next,&candidate)!=ESP_OK ||
       strncmp(candidate.project_name,esp_app_get_description()->project_name,sizeof candidate.project_name)) {
        error="Not a FastCam application"; goto fail;
    }
    if(esp_ota_set_boot_partition(next)!=ESP_OK) { error="Cannot select new boot slot"; goto fail; }
    mbedtls_sha256_free(&hash);
    free(chunk);
    ESP_LOGI(TAG,"Verified update staged in %s; rebooting for trial",next->label);
    httpd_resp_set_type(r,"application/json");
    httpd_resp_sendstr(r,"{\"accepted\":true,\"rebooting\":true}");
    // Keep the camera claim through reset; a lost HTTP response is ambiguous.
    vTaskDelay(pdMS_TO_TICKS(250));
    esp_restart();
    return ESP_OK;
fail:
    if(opened) esp_ota_abort(handle);
    mbedtls_sha256_free(&hash);
    free(chunk);
    atomic_store(busy,false);
    ESP_LOGW(TAG,"%s",error);
    return reply(r,"400 Bad Request",error);
}

static esp_err_t confirm(httpd_req_t *r) {
    if(!auth(r)) return reply(r,"403 Forbidden","OTA requires a strong control token");
    if(r->content_len || !atomic_load(&ready)) return reply(r,"400 Bad Request","Not ready or unexpected body");
    char hex[65]; uint8_t expected[32];
    if(httpd_req_get_hdr_value_str(r,"X-FastCam-ELF-SHA256",hex,sizeof hex)!=ESP_OK ||
       !fc_ota_parse_sha(hex,expected) ||
       memcmp(expected,esp_app_get_description()->app_elf_sha256,sizeof expected))
        return reply(r,"409 Conflict","Running firmware does not match expected ELF");
    if(!claim()) return reply(r,"409 Conflict","Camera busy; stop clients before confirmation");
    int state=TRIAL_PENDING;
    if(esp_timer_get_time()>=deadline_us || !atomic_compare_exchange_strong(&trial,&state,TRIAL_CONFIRMING)) {
        atomic_store(busy,false);
        return reply(r,"409 Conflict","No confirmable trial");
    }
    esp_err_t err=esp_ota_mark_app_valid_cancel_rollback();
    atomic_store(&trial,err==ESP_OK?TRIAL_NONE:TRIAL_PENDING);
    atomic_store(busy,false);
    if(err!=ESP_OK) return reply(r,"500 Internal Server Error","Cannot confirm trial");
    httpd_resp_set_type(r,"application/json");
    return httpd_resp_sendstr(r,"{\"confirmed\":true}");
}

esp_err_t fc_ota_register(httpd_handle_t server, atomic_bool *camera_busy) {
    busy=camera_busy;
    const httpd_uri_t endpoints[]={
        {.uri="/api/ota",.method=HTTP_GET,.handler=status},
        {.uri="/api/ota",.method=HTTP_POST,.handler=upload},
        {.uri="/api/ota/confirm",.method=HTTP_POST,.handler=confirm},
    };
    for(size_t i=0;i<sizeof endpoints/sizeof endpoints[0];++i) {
        esp_err_t err=httpd_register_uri_handler(server,&endpoints[i]);
        if(err!=ESP_OK) return err;
    }
    return ESP_OK;
}
#endif
