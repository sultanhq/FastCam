#pragma once
#include <atomic>
#include "esphome/components/ota/ota_backend.h"
#include "esphome/core/component.h"
#include "esphome/core/preferences.h"
#include "esphome/components/number/number.h"
#include "esphome/components/select/select.h"
#include "esphome/components/sensor/sensor.h"
#include "esphome/components/switch/switch.h"
#include "fastcam_engine/settings.h"
#include "esp_http_server.h"

namespace esphome::fastcam {
class FastCam : public PollingComponent
#ifdef FASTCAM_OTA_LISTENER
    , public ota::OTAGlobalStateListener
#endif
{
#ifdef FASTCAM_OTA_LISTENER
  void on_ota_global_state(ota::OTAState state, float, uint8_t, ota::OTAComponent *) override {
    handle_ota_(state);
  }
#endif
  void handle_ota_(ota::OTAState state) {
    if (state == ota::OTA_STARTED) suspend_(true);
    if (state == ota::OTA_ERROR || state == ota::OTA_ABORT) suspend_(false);
  }

 public:
  // httpd_start opens lwIP sockets. ESPHome initialises esp_netif after DATA.
  float get_setup_priority() const override { return setup_priority::LATE; }
  void setup() override;
  void update() override;
  void on_shutdown() override { suspend_(true); }
  void set_choice(unsigned i, select::Select *s) { choices_[i] = s; }
  void set_number(unsigned i, number::Number *n) { numbers_[i] = n; }
  void set_toggle(unsigned i, switch_::Switch *s) { toggles_[i] = s; }
  void set_metric(unsigned i, sensor::Sensor *s) { metrics_[i] = s; }
  void change(unsigned field, int value);

 protected:
  void publish_settings_();
  void suspend_(bool pause);
  static void snapshot_(fc_settings_t *out);
  // Only the synchronous HTTP server task accesses these counters.
  unsigned requests_{0}, opened_{0};
  esp_err_t health_(httpd_req_t *req);
  esp_err_t stream_(httpd_req_t *req);
  static FastCam *instance_;
  httpd_handle_t server_{nullptr};
  ESPPreferenceObject prefs_;
  fc_settings_t settings_{};
  portMUX_TYPE lock_ = portMUX_INITIALIZER_UNLOCKED;
  std::atomic<unsigned> generation_{0}, frames_{0}, bytes_{0}, rejected_{0}, errors_{0}, quality_{0};
  std::atomic<bool> suspended_{false};
  unsigned session_generation_{0};  // HTTP worker only
  uint32_t last_ms_{0}, last_frames_{0}, last_bytes_{0};
  select::Select *choices_[2]{};
  number::Number *numbers_[4]{};
  switch_::Switch *toggles_[5]{};
  sensor::Sensor *metrics_[9]{};
};

class Choice : public select::Select {
 public:
  Choice(FastCam *parent, unsigned id) : parent_(parent), id_(id) {}
 protected:
  void control(size_t index) override { parent_->change(id_, static_cast<int>(index)); }
  FastCam *parent_;
  unsigned id_;
};
class Setting : public number::Number {
 public:
  Setting(FastCam *parent, unsigned id) : parent_(parent), id_(id) {}
 protected:
  void control(float value) override {
    if (value >= 0 && value <= 100 && value == static_cast<int>(value))
      parent_->change(2 + id_, static_cast<int>(value));
  }
  FastCam *parent_;
  unsigned id_;
};
class Toggle : public switch_::Switch {
 public:
  Toggle(FastCam *parent, unsigned id) : parent_(parent), id_(id) {}
 protected:
  void write_state(bool value) override { parent_->change(6 + id_, value); }
  FastCam *parent_;
  unsigned id_;
};
}  // namespace esphome::fastcam
