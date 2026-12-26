#include "sdkconfig.h"
#ifdef CONFIG_FC_WIFI_MESH_DIAGNOSTICS
#include "wifi_mesh.h"
#include "wifi_mesh_policy.h"
#include "ota.h"
#include "esp_wifi.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FC_SCAN_MAX 16
#define FC_SCAN_COOLDOWN 10
#define FC_SCAN_MIN_HEAP (48u*1024u)
static const char *TAG="fastcam_mesh";

// The camera, synthetic benchmark, OTA and mesh operations share this same
// exclusive claim. All scans run while idle, and no scan/reselection is
// allowed during a pending OTA boot. Existing STA reconnect handlers own
// connection policy; never change stored Wi-Fi configuration or pin BSSID.
static atomic_bool *busy;
static atomic_uint *associations;
static atomic_bool *ip_ready;
static atomic_uint weak_samples=0,auto_checks=0;
// Written under the exclusive claim and consumed before the worker releases it.
static fc_mesh_idle_t request;
static bool (*auth)(httpd_req_t *);
static atomic_uint last_scan=0,last_roam=0,scans=0,scan_errors=0;
static atomic_uint roam_checks=0,reselects=0,ap_changes=0,reselect_timeouts=0,same_ap=0;
enum { NONE, QUEUED, SCANNING, NO_BETTER_AP, SCAN_FAILED, RESELECTING,
       CHANGED, SAME, RECONNECT_TIMEOUT, RESELECT_FAILED, CANCELLED };
static atomic_int last_result=NONE;

typedef struct {
    wifi_ap_record_t before,after;
    wifi_ap_record_t records[FC_SCAN_MAX];
    uint16_t total,count;
    bool stable;
    int best;
} mesh_scan_t;

static unsigned now_seconds(void) {
    return (unsigned)(esp_timer_get_time()/1000000);
}
static bool trial_pending(void) {
#ifdef CONFIG_FC_OTA
    return fc_ota_pending();
#else
    return false;
#endif
}
static bool claim(void) {
    bool expected=false;
    if(trial_pending() || !busy || !atomic_compare_exchange_strong(busy,&expected,true)) return false;
    if(trial_pending()) {
        atomic_store(busy,false);
        return false;
    }
    return true;
}
static void release(void) { atomic_store(busy,false); }
static bool same_bssid(const wifi_ap_record_t *a, const wifi_ap_record_t *b) {
    return !memcmp(a->bssid,b->bssid,6);
}
static bool same_ssid(const wifi_ap_record_t *ap) {
    // Driver scan is filtered by configured SSID, but check again before
    // reporting a candidate; do not disclose unrelated neighbouring SSIDs.
    return !strncmp((const char *)ap->ssid,CONFIG_FC_SSID,sizeof ap->ssid);
}

static bool auto_enabled(void) {
#ifdef CONFIG_FC_WIFI_IDLE_ROAM
    return true;
#else
    return false;
#endif
}
static const char *result_name(int result) {
    switch(result) {
        case CANCELLED:return "cancelled";
        case QUEUED:return "queued";
        case SCANNING:return "scanning";
        case NO_BETTER_AP:return "no_better_ap";
        case SCAN_FAILED:return "scan_failed";
        case RESELECTING:return "reselecting";
        case CHANGED:return "ap_changed";
        case SAME:return "same_ap";
        case RECONNECT_TIMEOUT:return "reconnect_timeout";
        case RESELECT_FAILED:return "reselect_failed";
        default:return "none";
    }
}

static esp_err_t scan(mesh_scan_t *out) {
    out->best=-1;
    if(esp_wifi_sta_get_ap_info(&out->before)!=ESP_OK || !same_ssid(&out->before))
        return ESP_ERR_INVALID_STATE;
    if(heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT)<FC_SCAN_MIN_HEAP)
        return ESP_ERR_NO_MEM;
    unsigned generation=atomic_load(associations);
    unsigned start=now_seconds();
    atomic_store(&last_scan,start?start:1);
    atomic_fetch_add(&scans,1);
    // Filter by SSID on the driver side. Connected background scan uses
    // short bounded per-channel dwell and returns to the home channel.
    wifi_scan_config_t config={.ssid=(uint8_t *)CONFIG_FC_SSID,.channel=0,
        .show_hidden=false,.scan_type=WIFI_SCAN_TYPE_ACTIVE,
        .scan_time.active={.min=40,.max=100},.home_chan_dwell_time=30};
    esp_err_t e=esp_wifi_scan_start(&config,true);
    if(e!=ESP_OK) {
        if(e==ESP_ERR_WIFI_TIMEOUT) {
            // Only stop/clear our timed-out scan, not an ongoing connect scan.
            if(esp_wifi_scan_stop()==ESP_OK) esp_wifi_clear_ap_list();
        }
        atomic_fetch_add(&scan_errors,1);
        return e;
    }
    e=esp_wifi_scan_get_ap_num(&out->total);
    if(e!=ESP_OK) {
        esp_wifi_clear_ap_list();
        atomic_fetch_add(&scan_errors,1);
        return e;
    }
    out->count=out->total<FC_SCAN_MAX?out->total:FC_SCAN_MAX;
    if(out->count) {
        e=esp_wifi_scan_get_ap_records(&out->count,out->records);
        if(e!=ESP_OK) {
            esp_wifi_clear_ap_list();
            atomic_fetch_add(&scan_errors,1);
            return e;
        }
    } else esp_wifi_clear_ap_list();
    bool connected=esp_wifi_sta_get_ap_info(&out->after)==ESP_OK;
    out->stable=connected && generation==atomic_load(associations) && same_bssid(&out->before,&out->after);
    for(unsigned i=0;i<out->count;i++) {
        wifi_ap_record_t *ap=&out->records[i];
        // An exact match of advertised auth mode is conservative; report
        // other matching-SSID APs but don't automatically choose them.
        bool compatible=same_ssid(ap) && ap->authmode==out->before.authmode;
        if(fc_mesh_candidate(out->after.rssi,ap->rssi,same_bssid(&out->before,ap),compatible,out->stable) &&
           (out->best<0 || ap->rssi>out->records[out->best].rssi))
            out->best=(int)i;
    }
    return ESP_OK;
}

static esp_err_t reject(httpd_req_t *r,const char *status,const char *message) {
    httpd_resp_set_status(r,status);
    httpd_resp_set_type(r,"text/plain");
    return httpd_resp_sendstr(r,message);
}

static esp_err_t scan_get(httpd_req_t *r) {
    if(!auth(r))return reject(r,"403 Forbidden","Invalid token");
    if(!claim())return reject(r,"409 Conflict","Camera/OTA busy or pending trial; stop clients first");
    if(!fc_mesh_cooldown(now_seconds(),atomic_load(&last_scan),FC_SCAN_COOLDOWN)) {
        release();
        return reject(r,"429 Too Many Requests","Wait 10 seconds between Wi-Fi scans");
    }
    mesh_scan_t *out=calloc(1,sizeof *out);
    if(!out) {
        release();
        return reject(r,"503 Service Unavailable","Scan allocation failed");
    }
    esp_err_t err=scan(out);
    release();
    if(err!=ESP_OK) {
        free(out);
        return reject(r,"503 Service Unavailable",esp_err_to_name(err));
    }
    // Only our scan buffer is read after releasing the camera. Bounded
    // chunks keep the control HTTP stack small and avoid disclosing SSIDs.
    char chunk[320];
    wifi_ap_record_t *current=&out->before;
    snprintf(chunk,sizeof chunk,
        "{\"current_bssid\":\"%02x:%02x:%02x:%02x:%02x:%02x\",\"current_rssi\":%d,"
        "\"stable_association\":%s,\"post_scan_rssi\":%d,\"auto_roam_enabled\":%s,"
        "\"found\":%u,\"truncated\":%s,\"aps\":[",
        current->bssid[0],current->bssid[1],current->bssid[2],current->bssid[3],current->bssid[4],current->bssid[5],
        current->rssi,out->stable?"true":"false",out->after.rssi,auto_enabled()?"true":"false",
        (unsigned)out->total,out->total>out->count?"true":"false");
    httpd_resp_set_type(r,"application/json");
    err=httpd_resp_sendstr_chunk(r,chunk);
    bool first=true;
    for(unsigned i=0;err==ESP_OK && i<out->count;i++) {
        wifi_ap_record_t *ap=&out->records[i];
        if(!same_ssid(ap)) continue;
        snprintf(chunk,sizeof chunk,
            "%s{\"bssid\":\"%02x:%02x:%02x:%02x:%02x:%02x\",\"rssi\":%d,\"channel\":%u,"
            "\"authmode\":%d,\"compatible_auth\":%s,\"current\":%s,\"preferred_candidate\":%s}",
            first?"":",",ap->bssid[0],ap->bssid[1],ap->bssid[2],ap->bssid[3],ap->bssid[4],ap->bssid[5],
            ap->rssi,(unsigned)ap->primary,(int)ap->authmode,ap->authmode==current->authmode?"true":"false",
            same_bssid(current,ap)?"true":"false",(int)i==out->best?"true":"false");
        err=httpd_resp_sendstr_chunk(r,chunk);
        first=false;
    }
    if(err==ESP_OK)err=httpd_resp_sendstr_chunk(r,"]}");
    if(err==ESP_OK)err=httpd_resp_sendstr_chunk(r,NULL);
    free(out);
    return err;
}

static esp_err_t roam_get(httpd_req_t *r) {
    if(!auth(r))return reject(r,"403 Forbidden","Invalid token");
    char out[640];
    int n=snprintf(out,sizeof out,
        "{\"auto_roam_enabled\":%s,\"weak_rssi\":%d,\"minimum_gain_db\":%d,\"minimum_candidate_rssi\":%d,"
        "\"weak_samples\":%u,\"required_samples\":%u,\"auto_checks\":%u,"
        "\"scans\":%u,\"scan_errors\":%u,\"roam_checks\":%u,\"reselects\":%u,"
        "\"ap_changes\":%u,\"same_ap\":%u,\"reconnect_timeouts\":%u,\"last_result\":\"%s\"}",
        auto_enabled()?"true":"false",FC_MESH_WEAK_RSSI,FC_MESH_MIN_GAIN_DB,FC_MESH_MIN_CANDIDATE_RSSI,
        atomic_load(&weak_samples),FC_MESH_IDLE_SAMPLES,atomic_load(&auto_checks),
        atomic_load(&scans),atomic_load(&scan_errors),atomic_load(&roam_checks),atomic_load(&reselects),
        atomic_load(&ap_changes),atomic_load(&same_ap),atomic_load(&reselect_timeouts),result_name(atomic_load(&last_result)));
    if(n<0 || (size_t)n>=sizeof out)return reject(r,"500 Internal Server Error","Status too large");
    httpd_resp_set_type(r,"application/json");
    return httpd_resp_sendstr(r,out);
}

static void roam_worker(void *arg) {
    (void)arg;
    // Give the POST response time to leave before a possible disconnect.
    if(!request.samples)vTaskDelay(pdMS_TO_TICKS(750));
    wifi_ap_record_t now={0};
    if(esp_wifi_sta_get_ap_info(&now)!=ESP_OK ||
       !fc_mesh_still_valid(&request,atomic_load(associations),now.bssid,now.rssi,
                            atomic_load(ip_ready),trial_pending())) {
        atomic_store(&last_result,request.samples?CANCELLED:NO_BETTER_AP);
        release();
        vTaskDelete(NULL);
        return;
    }
    atomic_store(&last_result,SCANNING);
    mesh_scan_t *out=calloc(1,sizeof *out);
    if(out && scan(out)==ESP_OK) {
        if(out->best<0) {
            atomic_store(&last_result,NO_BETTER_AP);
        } else {
            unsigned connections=request.generation;
            if(esp_wifi_sta_get_ap_info(&now)!=ESP_OK || !same_bssid(&now,&out->before) ||
               !fc_mesh_still_valid(&request,atomic_load(associations),now.bssid,now.rssi,
                                    atomic_load(ip_ready),trial_pending()) ||
               !fc_mesh_candidate(now.rssi,out->records[out->best].rssi,false,true,true)) {
                atomic_store(&last_result,NO_BETTER_AP);
            } else {
                atomic_store(&last_result,RESELECTING);
                // Existing disconnect event invokes all-channel signal-sorted
                // reconnect. Deliberately do not pin a BSSID or persist config:
                // the driver may select the same AP and must retain fallback.
                esp_err_t e=esp_wifi_disconnect();
                if(e!=ESP_OK) {
                    atomic_store(&last_result,RESELECT_FAILED);
                    ESP_LOGW(TAG,"Reselection request failed: %s",esp_err_to_name(e));
                } else {
                    atomic_fetch_add(&reselects,1);
                    int64_t deadline=esp_timer_get_time()+20000000LL;
                    bool connected=false;
                    while(esp_timer_get_time()<deadline) {
                        vTaskDelay(pdMS_TO_TICKS(250));
                        if(atomic_load(associations)!=connections && atomic_load(ip_ready) && esp_wifi_sta_get_ap_info(&now)==ESP_OK) {
                            connected=true;
                            if(!same_bssid(&now,&out->before)) {
                                atomic_fetch_add(&ap_changes,1);
                                atomic_store(&last_result,CHANGED);
                            } else {
                                atomic_fetch_add(&same_ap,1);
                                atomic_store(&last_result,SAME);
                            }
                            break;
                        }
                    }
                    if(!connected) {
                        // Release camera ownership even when connection has
                        // not recovered. Existing event reconnect stays active.
                        atomic_fetch_add(&reselect_timeouts,1);
                        atomic_store(&last_result,RECONNECT_TIMEOUT);
                    }
                }
            }
        }
    } else atomic_store(&last_result,SCAN_FAILED);
    free(out);
    release();
    vTaskDelete(NULL);
}

// Called with the camera claim held. The worker owns it on success.
static bool queue_roam(const fc_mesh_idle_t *trigger) {
    request=*trigger;
    if(trigger->samples)atomic_fetch_add(&auto_checks,1);
    unsigned now=now_seconds();
    atomic_store(&last_roam,now?now:1);
    atomic_fetch_add(&roam_checks,1);
    atomic_store(&last_result,QUEUED);
    if(xTaskCreate(roam_worker,"mesh_roam",4096,NULL,2,NULL)!=pdPASS) {
        atomic_store(&last_result,SCAN_FAILED);
        release();
        return false;
    }
    return true;
}

static esp_err_t roam_post(httpd_req_t *r) {
    if(!auth(r))return reject(r,"403 Forbidden","Invalid token");
    if(r->content_len)return reject(r,"400 Bad Request","Expected empty body");
    if(!claim())return reject(r,"409 Conflict","Camera/OTA busy or pending trial; stop clients first");
    unsigned now=now_seconds();
    if(!fc_mesh_cooldown(now,atomic_load(&last_roam),FC_MESH_MANUAL_COOLDOWN) ||
       !fc_mesh_cooldown(now,atomic_load(&last_scan),FC_SCAN_COOLDOWN)) {
        release();
        return reject(r,"429 Too Many Requests","Wait at least 60 seconds between reselection checks and 10 seconds after scans");
    }
    fc_mesh_idle_t manual={.generation=atomic_load(associations)};
    wifi_ap_record_t ap={0};
    if(!atomic_load(ip_ready) || esp_wifi_sta_get_ap_info(&ap)!=ESP_OK) {
        release();
        return reject(r,"409 Conflict","Station offline");
    }
    memcpy(manual.bssid,ap.bssid,6);
    if(!queue_roam(&manual))return reject(r,"503 Service Unavailable","Cannot allocate reselection worker");
    httpd_resp_set_type(r,"application/json");
    return httpd_resp_sendstr(r,"{\"queued\":true,\"note\":\"Check /api/wifi/roam after reconnection; a better AP is not guaranteed\"}");
}

#ifdef CONFIG_FC_WIFI_IDLE_ROAM
// Existing telemetry task calls this once per ~10 seconds. A worker exists
// only while an actual check is running; no permanently allocated task stack.
void fc_wifi_mesh_tick(unsigned connection_age, bool streaming) {
    static fc_mesh_idle_t observed={0};
    wifi_ap_record_t current={0};
    unsigned generation=atomic_load(associations);
    bool occupied=atomic_load(busy), trial=trial_pending();
    bool online=!trial && (!occupied || streaming) && atomic_load(ip_ready) &&
        esp_wifi_sta_get_ap_info(&current)==ESP_OK && generation==atomic_load(associations);
    bool due=fc_mesh_due(&observed,generation,connection_age,current.bssid,current.rssi,
                         online,occupied,streaming,trial);
    atomic_store(&weak_samples,observed.samples);
    if(!due || !claim())return;
    // Recheck cooldowns after claiming, in case a manual check won the race.
    unsigned now=now_seconds();
    if(!fc_mesh_cooldown(now,atomic_load(&last_roam),FC_MESH_AUTO_COOLDOWN) ||
       !fc_mesh_cooldown(now,atomic_load(&last_scan),FC_SCAN_COOLDOWN)) {
        release();
        return;
    }
    queue_roam(&observed);
    observed.samples=0;
    atomic_store(&weak_samples,0);
}
#endif

esp_err_t fc_wifi_mesh_register(httpd_handle_t server,atomic_bool *camera_busy,
    atomic_uint *connections,atomic_bool *ready,bool (*authorized)(httpd_req_t *)) {
    busy=camera_busy;associations=connections;ip_ready=ready;auth=authorized;
    const httpd_uri_t routes[]={
        {.uri="/api/wifi/scan",.method=HTTP_GET,.handler=scan_get},
        {.uri="/api/wifi/roam",.method=HTTP_GET,.handler=roam_get},
        {.uri="/api/wifi/roam",.method=HTTP_POST,.handler=roam_post},
    };
    for(unsigned i=0;i<sizeof routes/sizeof routes[0];i++){
        esp_err_t e=httpd_register_uri_handler(server,&routes[i]);
        if(e!=ESP_OK)return e;
    }
    return ESP_OK;
}
#endif
