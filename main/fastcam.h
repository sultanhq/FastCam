#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include "esp_camera.h"
bool fc_claim(void);
void fc_release(void);
void fc_count(size_t bytes, bool sent);
void fc_pace(int64_t start);
void rtsp_start(void);

void fc_observe(uint32_t capture_us, uint32_t parse_us, uint32_t send_us);
