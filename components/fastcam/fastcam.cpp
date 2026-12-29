#include "fastcam.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"
#include "esphome/components/ota/ota_backend.h"
#include "fastcam_engine/camera_engine.h"
#include "fastcam_engine/mjpeg_frame.h"
#include "fastcam_engine/adaptive_quality.h"
#include "fastcam_engine/frame_pacing.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "esp_psram.h"
extern "C" {
#include "fastcam_engine/driver_hooks.h"
}

namespace esphome::fastcam {
static const char *const TAG = "fastcam";
FastCam *FastCam::instance_ = nullptr;

void FastCam::setup() {
  if (instance_ || !esp_psram_is_initialized()) {
    ESP_LOGE(TAG, "One FastCam with PSRAM is required");
    mark_failed();
    return;
  }
  instance_ = this;
  fc_engine_idle();
  prefs_ = global_preferences->make_preference<fc_settings_t>(0xfca00921);
  if (!prefs_.load(&settings_) || !fc_settings_valid(&settings_)) {
    settings_ = {1, 4, 24, 15, 10, 0, 0, 0, 0, 1, 0, 0, 1, 1, 1, 300, 15, 100, 25};
  }
  publish_settings_();
  last_ms_ = millis();
#ifdef FASTCAM_OTA_LISTENER
  ota::get_global_ota_callback()->add_global_state_listener(this);
#else
  ota::get_global_ota_callback()->add_on_state_callback(
      [this](ota::OTAState state, float, uint8_t, ota::OTAComponent *) { handle_ota_(state); });
#endif
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 81;
  config.ctrl_port = 32769;
  config.core_id = 0;
  config.stack_size = 6144;
  // An idle browser preconnect must not monopolise the only HTTP slot.
  // HTTPD dispatches synchronously. Only one handler can own the camera.
  config.max_open_sockets = 2;
  config.backlog_conn = 2;
  config.lru_purge_enable = true;
  config.send_wait_timeout = 3;
  config.recv_wait_timeout = 3;
  httpd_uri_t route{};
  route.uri = "/stream";
  route.method = HTTP_GET;
  route.user_ctx = this;
  route.handler = [](httpd_req_t *r) { return static_cast<FastCam *>(r->user_ctx)->stream_(r); };
  httpd_uri_t health = route;
  health.uri = "/health";
  health.handler = [](httpd_req_t *r) { return static_cast<FastCam *>(r->user_ctx)->health_(r); };
  if (httpd_start(&server_, &config) != ESP_OK ||
      httpd_register_uri_handler(server_, &route) != ESP_OK ||
      httpd_register_uri_handler(server_, &health) != ESP_OK) {
    if (server_) httpd_stop(server_);
    server_ = nullptr;
    ESP_LOGE(TAG, "MJPEG server setup failed");
    mark_failed();
  }
}

void FastCam::suspend_(bool pause) {
  suspended_.store(pause);
  if (pause) generation_.fetch_add(1);
}

void FastCam::snapshot_(fc_settings_t *out) {
  auto &cam = *instance_;
  portENTER_CRITICAL(&cam.lock_);
  *out = cam.settings_;
  cam.session_generation_ = cam.generation_.load();
  portEXIT_CRITICAL(&cam.lock_);
}

void FastCam::publish_settings_() {
  if (choices_[0]) choices_[0]->publish_state(static_cast<size_t>(settings_.resolution));
  if (choices_[1]) choices_[1]->publish_state(static_cast<size_t>(settings_.xclk == 24));
  const int values[] = {settings_.fps, settings_.quality, settings_.adaptive_priority,
                        settings_.adaptive_max_quality};
  const bool flags[] = {settings_.auto_exposure != 0, settings_.auto_wb != 0, settings_.auto_gain != 0, settings_.vflip != 0, settings_.hmirror != 0};
  for (unsigned i = 0; i < 4; ++i) if (numbers_[i]) numbers_[i]->publish_state(values[i]);
  for (unsigned i = 0; i < 5; ++i) if (toggles_[i]) toggles_[i]->publish_state(flags[i]);
}

// ESPHome owns all writes and preferences. The worker only reads a locked snapshot.
void FastCam::change(unsigned field, int value) {
  if (!instance_ || suspended_.load()) return;
  fc_settings_t next = settings_;
  switch (field) {
    case 0: next.resolution = value; break;
    case 1: if (value != 0 && value != 1) return; next.xclk = value ? 24 : 20; break;
    case 2: next.fps = value; break;
    case 3: next.quality = value; break;
    case 4: next.adaptive_priority = value; break;
    case 5: next.adaptive_max_quality = value; break;
    case 6: next.auto_exposure = value; break;
    case 7: next.auto_wb = value; break;
    case 8: next.auto_gain = value; break;
    case 9: next.vflip = value; break;
    case 10: next.hmirror = value; break;
    default: return;
  }
  if (!fc_settings_valid(&next) || memcmp(&settings_, &next, sizeof(next)) == 0) return;
  if (!prefs_.save(&next)) {
    ESP_LOGW(TAG, "Preference save failed");
    publish_settings_();
    return;
  }
  portENTER_CRITICAL(&lock_);
  settings_ = next;
  generation_.fetch_add(1);
  portEXIT_CRITICAL(&lock_);
  publish_settings_();
}

void FastCam::update() {
  const uint32_t now = millis(), elapsed = now - last_ms_;
  if (!elapsed) return;
  const unsigned frames = frames_.load(), bytes = bytes_.load();
  uint32_t driver[9]{};
  if (fastcam_driver_stats) fastcam_driver_stats(driver);
  const float values[] = {1000.0f * (frames - last_frames_) / elapsed,
      0.008f * (bytes - last_bytes_) / elapsed, static_cast<float>(quality_.load()),
      static_cast<float>(rejected_.load()), static_cast<float>(errors_.load()),
      static_cast<float>(heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)),
      static_cast<float>(driver[3]), static_cast<float>(driver[4]),
      static_cast<float>(driver[0] + driver[1])};
  last_ms_ = now;
  last_frames_ = frames;
  last_bytes_ = bytes;
  for (unsigned i = 0; i < 9; ++i) if (metrics_[i]) metrics_[i]->publish_state(values[i]);
}

static int send_part(void *ctx, const char *data, size_t len) {
  return httpd_send(static_cast<httpd_req_t *>(ctx), data, len);
}

static esp_err_t unavailable(httpd_req_t *req, const char *message) {
  httpd_resp_set_status(req, "503 Service Unavailable");
  httpd_resp_set_type(req, "text/plain");
  httpd_resp_sendstr(req, message);
  return ESP_FAIL;  // free the only client socket even with HTTP keep-alive
}

esp_err_t FastCam::health_(httpd_req_t *req) {
  char body[192];
  snprintf(body, sizeof(body),
           R"({"requests":%u,"opened":%u,"open_errors":%u,"frames":%u,"rejected":%u})",
           requests_, opened_, errors_.load(), frames_.load(), rejected_.load());
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  httpd_resp_set_hdr(req, "Connection", "close");
  httpd_resp_sendstr(req, body);
  return ESP_FAIL;  // release the diagnostic connection immediately
}

esp_err_t FastCam::stream_(httpd_req_t *req) {
  ++requests_;
  if (suspended_.load()) return unavailable(req, "Updating");
  fc_settings_t active{};
  unsigned initial;
  if (fc_engine_claim(snapshot_, &active, true, nullptr, &initial) != ESP_OK) {
    errors_.fetch_add(1);
    return unavailable(req, "Camera unavailable");
  }
  ++opened_;
  quality_.store(initial);
  auto current = [this]() { return !suspended_.load() && generation_.load() == session_generation_; };
  fc_adaptive_t policy{};
  fc_adaptive_link_init(&policy, active.quality, active.adaptive_max_quality,
                        active.fps, active.adaptive_priority, esp_timer_get_time());
  fc_adaptive_seed(&policy, initial);
  const bool adaptive = active.adaptive_priority > 0;
  if (adaptive) fc_adaptive_startup_begin(&policy, esp_timer_get_time());
  uint32_t counters[9]{};
  if (fastcam_driver_stats) fastcam_driver_stats(counters);
  unsigned bad = 0;
  bool ok = current() && fc_write_all(send_part, req, FC_DIRECT_HTTP_HEADER, sizeof(FC_DIRECT_HTTP_HEADER)-1);
  while (ok && current()) {
    const int64_t start = esp_timer_get_time();
    camera_fb_t *fb = fc_engine_acquire();
    if (!fb || !fc_jpeg_framed(fb->buf, fb->len)) {
      if (fb) fc_engine_return(fb);
      rejected_.fetch_add(1);
      if (++bad >= 3) break;
      continue;
    }
    bad = 0;
    const size_t len = fb->len;
    unsigned proposal = adaptive ? fc_adaptive_startup_preflight(&policy, esp_timer_get_time(), len)
                                 : policy.current;
    if (proposal == policy.current && current()) {
      char header[112];
      int n = fc_mjpeg_header(header, sizeof(header), len);
      const int64_t sending = esp_timer_get_time();
      ok = n > 0 && static_cast<size_t>(n) < sizeof(header) &&
           fc_write_all(send_part, req, header, n) &&
           fc_write_segmented(send_part, req, reinterpret_cast<const char *>(fb->buf), len, 8192) &&
           fc_write_all(send_part, req, "\r\n", 2);
      fc_engine_return(fb);
      if (!ok) break;
      frames_.fetch_add(1);
      bytes_.fetch_add(len);
      const uint64_t now = esp_timer_get_time();
      bool fault = false;
      if (adaptive && fastcam_driver_stats && now - policy.start_us >= 1000000ULL) {
        uint32_t after[9];
        fastcam_driver_stats(after);
        fault = fc_adaptive_driver_fault(counters, after);
        memcpy(counters, after, sizeof(counters));
      }
      if (adaptive)
        proposal = fc_adaptive_link_observe(&policy, now, len, now - sending, sending - start, fault);
    } else {
      fc_engine_return(fb);
    }
    if (!current()) break;
    if (proposal != policy.current) {
      if (!fc_engine_set_quality(fc_engine_sensor(), proposal)) break;
      fc_adaptive_applied(&policy, proposal, esp_timer_get_time());
      quality_.store(proposal);
    }
    const int64_t deadline = fc_frame_deadline_us(start, active.fps);
    while (current() && esp_timer_get_time() < deadline) vTaskDelay(1);
  }
  fc_engine_close(nullptr);
  quality_.store(0);
  fc_engine_finish();
  return ESP_FAIL;  // close the raw multipart socket before the next settings generation
}
}  // namespace esphome::fastcam
