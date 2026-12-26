#pragma once
// Minimal host double. Only the functions and fields used by the engine exist.
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
typedef int esp_err_t;
typedef int framesize_t;
enum { ESP_FAIL=-1, ESP_OK=0, ESP_ERR_INVALID_STATE, ESP_ERR_INVALID_ARG,
       ESP_ERR_NOT_SUPPORTED, ESP_ERR_CAMERA_FAILED_TO_SET_FRAME_SIZE=0x20002 };
enum { FRAMESIZE_VGA, FRAMESIZE_SVGA, FRAMESIZE_XGA, FRAMESIZE_HD, FRAMESIZE_UXGA,
       FRAMESIZE_CIF, FRAMESIZE_QVGA, PIXFORMAT_JPEG, CAMERA_FB_IN_PSRAM,
       CAMERA_GRAB_LATEST, CAMERA_GRAB_WHEN_EMPTY, OV2640_PID };
typedef struct {
    int pin_pwdn,pin_reset,pin_xclk,pin_sccb_sda,pin_sccb_scl;
    int pin_d7,pin_d6,pin_d5,pin_d4,pin_d3,pin_d2,pin_d1,pin_d0;
    int pin_vsync,pin_href,pin_pclk,xclk_freq_hz,ledc_timer,ledc_channel;
    int pixel_format,jpeg_quality,fb_count,fb_location,grab_mode,frame_size;
} camera_config_t;
typedef struct { uint8_t *buf; size_t len; } camera_fb_t;
typedef struct sensor sensor_t;
typedef int (*setter_t)(sensor_t *,int);
struct sensor {
    struct { int PID; } id;
    setter_t set_special_effect,set_colorbar,set_whitebal,set_awb_gain,set_wb_mode,
        set_exposure_ctrl,set_gain_ctrl,set_aec_value,set_agc_gain,set_ae_level,
        set_brightness,set_contrast,set_saturation,set_hmirror,set_vflip,set_quality;
    int (*get_reg)(sensor_t *,int,int);
    int (*set_reg)(sensor_t *,int,int,int);
};
esp_err_t esp_camera_init(const camera_config_t *c);
esp_err_t esp_camera_deinit(void);
sensor_t *esp_camera_sensor_get(void);
camera_fb_t *esp_camera_fb_get(void);
void esp_camera_fb_return(camera_fb_t *fb);
