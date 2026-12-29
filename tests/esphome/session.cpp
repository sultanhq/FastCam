// Small host doubles for the real ESPHome adapter. No network or SDK required.
#include <cassert>
#include <cstdint>
#include <functional>
#include <string>
#include <vector>
#include "fastcam_engine/camera_engine.h"
using portMUX_TYPE = int;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(x) ((void)(x))
#define portEXIT_CRITICAL(x) ((void)(x))
#define ESP_LOGE(tag,...) ((void)(tag))
#define ESP_LOGW ESP_LOGE
#define MALLOC_CAP_INTERNAL 1
#define MALLOC_CAP_8BIT 2
#define HTTPD_DEFAULT_CONFIG() {}
#define HTTP_GET 1

static int64_t clock_us;
static int64_t esp_timer_get_time() { return clock_us; }
static uint32_t millis() { return clock_us/1000; }
static void vTaskDelay(unsigned) { clock_us += 1000; }
static bool esp_psram_is_initialized() { return true; }
static unsigned heap_caps_get_free_size(int) { return 65536; }
struct httpd_req_t { void *user_ctx; };
using httpd_handle_t = void *;
struct httpd_config_t {
  int server_port,ctrl_port,core_id,stack_size,max_open_sockets,backlog_conn;
  bool lru_purge_enable;
  int send_wait_timeout,recv_wait_timeout;
};
struct httpd_uri_t {
  const char *uri; int method; void *user_ctx; esp_err_t (*handler)(httpd_req_t *);
};
static httpd_uri_t route,health;
static bool network_ready;
int httpd_start(void **s,httpd_config_t *cfg) {
  assert(network_ready);
  assert(cfg->server_port==81 && cfg->max_open_sockets>=2 && cfg->lru_purge_enable && cfg->backlog_conn>=2); *s=&route; return ESP_OK;
}
void httpd_stop(void *) {}
int httpd_register_uri_handler(void *,httpd_uri_t *r) { if (std::string(r->uri)=="/health") health=*r;
  else route=*r;
  return ESP_OK; }
static std::string status;
void httpd_resp_set_status(httpd_req_t *, const char *s){status=s;}
void httpd_resp_set_type(httpd_req_t *, const char *){}
static std::string response;
void httpd_resp_set_hdr(httpd_req_t *, const char *, const char *){}
void httpd_resp_sendstr(httpd_req_t *, const char *body){response=body;}
static int writes, fail_write;
static std::string wire;
int httpd_send(httpd_req_t *,const char *p,size_t n) {
  if(++writes==fail_write)return -1;
  wire.append(p,n);return n;
}
namespace esphome {
namespace setup_priority {
constexpr float DATA=600, AFTER_BLUETOOTH=300, WIFI=250, AFTER_WIFI=200, LATE=-100;
}
struct PollingComponent {
  virtual float get_setup_priority() const {return setup_priority::DATA;}
  virtual void setup(){} virtual void update(){} virtual void on_shutdown(){}
  void mark_failed(){assert(false);}
};
namespace number {struct Number {virtual void control(float)=0; void publish_state(float){} };}
namespace select {struct Select {virtual void control(size_t)=0; void publish_state(size_t){} };}
namespace switch_ {struct Switch {virtual void write_state(bool)=0; void publish_state(bool){} };}
namespace sensor {struct Sensor {float value{}; void publish_state(float v){value=v;} };}
namespace ota {
enum OTAState {OTA_STARTED,OTA_ERROR,OTA_ABORT,OTA_COMPLETED};
struct OTAComponent {};
struct OTAGlobalStateListener {
  virtual void on_ota_global_state(OTAState,float,uint8_t,OTAComponent *)=0;
};
struct Handler {
  std::function<void(OTAState,float,uint8_t,OTAComponent *)> fn;
#ifdef FASTCAM_OTA_LISTENER
  void add_global_state_listener(OTAGlobalStateListener *listener){
    fn=[listener](auto... args){listener->on_ota_global_state(args...);};
  }
#else
  void add_on_state_callback(decltype(fn) f){fn=f;}
#endif
} callback;
Handler *get_global_ota_callback(){return &callback;}
}
static fc_settings_t saved{};
static bool writable=true;
struct ESPPreferenceObject {
  bool load(fc_settings_t *s) {*s=saved;return true;}
  bool save(fc_settings_t *s) {if(writable)saved=*s;return writable;}
};
struct Preferences {
  template<typename T> ESPPreferenceObject make_preference(unsigned){return {};}
} prefs, *global_preferences=&prefs;
}

#include "../../components/fastcam/fastcam.cpp"
using namespace esphome;
static unsigned opens,closed,finished,gets,returns;
static uint8_t jpeg[]={255,216,1,2,255,217};
static camera_fb_t frame{jpeg,sizeof(jpeg)};
static fc_settings_t observed;
static fastcam::FastCam camera;
static bool change_during_capture;
esp_err_t fc_engine_claim(fc_settings_snapshot_fn snapshot,fc_settings_t *s,bool stream,
                          fc_capture_trace_t *,unsigned *quality) {
  assert(stream && opens==finished);
  snapshot(s);observed=*s;*quality=s->quality;opens++;return ESP_OK;
}
void fc_engine_idle(){}
void fc_engine_close(fc_capture_trace_t *){assert(gets==returns);closed++;}
void fc_engine_finish(){assert(closed==opens);finished++;}
bool fc_engine_set_quality(sensor_t *,unsigned){assert(gets==returns);return true;}
sensor_t *esp_camera_sensor_get(){return nullptr;}
camera_fb_t *esp_camera_fb_get(){
  if(change_during_capture)camera.change(2,12);
  gets++;return &frame;
}
void esp_camera_fb_return(camera_fb_t *f){assert(f==&frame);returns++;}
int main(){
  // Arrange - invalid stored settings and a writer that fails after one JPEG.
  sensor::Sensor fps;
  camera.set_metric(0,&fps);
  // Arrange - ESPHome runs higher priorities first, including network and API setup.
  const PollingComponent &component = camera;
  // Act - model the state of ESPHome at the time the camera server starts.
  const float priority = component.get_setup_priority();
  network_ready = priority < setup_priority::AFTER_BLUETOOTH && priority < setup_priority::WIFI;
  camera.setup();
  // Assert - HTTP starts only after the native API has had its setup turn.
  assert(priority < setup_priority::AFTER_WIFI && route.handler);
  httpd_req_t req{route.user_ctx};
  // Arrange - a health check arrives before the first stream.
  httpd_req_t probe{health.user_ctx};
  // Act - dispatch through the registered diagnostic route.
  health.handler(&probe);
  // Assert - reading counters never starts capture.
  assert(response==R"({"requests":0,"opened":0,"open_errors":0,"frames":0,"rejected":0})" && opens==0);
  fail_write=5;
  // Act - start the actual HTTP handler and sample throughput after one second.
  route.handler(&req);
  clock_us=1000000;camera.update();
  // Assert - one delivered frame, both borrowed frames returned, cleanup complete.
  assert(observed.resolution==4 && observed.fps==15 && observed.quality==10);
  assert(wire.find("Content-Length: 6\r\n\r\n")!=std::string::npos);
  assert(gets==2 && finished==1 && fps.value==1);
  // Arrange - update settings while idle, then switch FPS during capture.
  camera.change(0,2);camera.change(1,0);camera.change(6,0);
  writable=false;camera.change(3,25);writable=true;
  change_during_capture=true;wire.clear();
  // Act - new generation during acquire must drop the frame.
  route.handler(&req);
  // Assert - preferences persist valid changes and never publish the stale payload.
  assert(observed.resolution==2 && observed.xclk==20 && observed.auto_exposure==0);
  assert(observed.quality==10 && saved.fps==12 && wire==FC_DIRECT_HTTP_HEADER);
  assert(finished==2 && gets==3);
  // Arrange - a native OTA followed by an abort and corrupt frames.
  change_during_capture=false;jpeg[0]=0;wire.clear();
  // Act - refuse new clients until abort.
  ota::callback.fn(ota::OTA_STARTED,0,0,nullptr);
  int busy=route.handler(&req);
  ota::callback.fn(ota::OTA_ABORT,0,0,nullptr);
  route.handler(&req);
  // Assert - three corrupt frames end the stream without transmitting a JPEG.
  assert(busy==ESP_FAIL && status=="503 Service Unavailable" && observed.fps==12 && opens==3 && finished==3);
  assert(gets==6 && returns==gets && wire==FC_DIRECT_HTTP_HEADER);
  // Arrange - the disconnected writer, OTA refusal and corrupt stream have ended.
  response.clear();
  // Act - inspect totals without reopening the camera.
  health.handler(&probe);
  // Assert - only actual open sessions and successfully sent frames count.
  assert(response==R"({"requests":4,"opened":3,"open_errors":0,"frames":1,"rejected":3})" && opens==3);
}
