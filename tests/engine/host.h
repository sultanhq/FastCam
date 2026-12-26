#pragma once
#include <stdint.h>
#define CONFIG_FC_BUFFERS 3
#define LEDC_LOW_SPEED_MODE 0
#define LEDC_TIMER_0 0
#define LEDC_CHANNEL_0 0
#define GPIO_MODE_OUTPUT 1
#define GPIO_NUM_32 32
#define gpio_set_direction(pin,mode) ((void)0)
#define gpio_set_level(pin,value) ((void)0)
#define ledc_get_freq(mode,timer) 24000000
#define pdMS_TO_TICKS(ms) (ms)
#define vTaskDelay(ticks) ((void)0)
#define ESP_LOGE(tag,...) ((void)(tag))
#define ESP_LOGW ESP_LOGE
#define ESP_LOGI ESP_LOGE
static inline int64_t esp_timer_get_time(void){ static int64_t time; return ++time; }
