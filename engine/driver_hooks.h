#pragma once
#include "esp_camera.h"
extern esp_err_t fastcam_camera_init_deferred(const camera_config_t *config) __attribute__((weak));
extern void fastcam_camera_start_deferred(void) __attribute__((weak));
extern void fastcam_driver_stats(uint32_t *out) __attribute__((weak));
extern void fastcam_driver_arm(uint32_t *out) __attribute__((weak));
extern bool fastcam_driver_warmup(bool active) __attribute__((weak));
extern uint32_t fastcam_driver_stale_boundary(void) __attribute__((weak));
