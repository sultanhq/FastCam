#!/usr/bin/env python3
"""Opt-in lifecycle fixes for exact esp32-camera v2.1.3 (original ESP32).

Apply after DMA/JPEG/diagnostics; undo BEFORE component reconfigure or
changing the other patches. No camera image-processing or network changes.
"""
import argparse
from pathlib import Path
from packed_dma import git_blob_sha

PINS = {
    "target/esp32/ll_cam.c": "414c79595efb0425000682801012ae444dcfc17a",
    "driver/cam_hal.c": "768d93ae87c277b101ba97b28a7da8586c8ea509",
    "driver/esp_camera.c": "6fb7a98024f2f79bebee400d1d3450edbbe97867",
    "target/xclk.c": "b8ae9af0ae4f1fb0267a852b00b5952e033ef61e",
    "sensors/ov2640.c": "7e3d77174d210675c4e7ffabe2c0e1842e64a14c",
}
EDITS = {
    "target/esp32/ll_cam.c": [
        ("esp_err_t ll_cam_deinit(cam_obj_t *cam)\n{\n    gpio_isr_handler_remove(cam->vsync_pin);",
         """/* FastCam lifecycle: one serialized camera owner; shared service stays installed. */
static bool fc_gpio_service_ready;
static bool fc_vsync_registered;

#if CONFIG_CAMERA_CORE1 && !CONFIG_FREERTOS_UNICORE
/* Install the shared GPIO service once beside cam_task. No camera or caller
 * pointers escape on timeout. The serialized owner alone launches a worker.
 * GPIO installation may itself use IPC, so use ordinary task context. */
#include "freertos/task.h"
static uint32_t fc_install_pending;
static esp_err_t fc_install_result;
static void fc_gpio_worker(void *unused)
{
    (void)unused;
    fc_install_result = gpio_install_isr_service(ESP_INTR_FLAG_LOWMED | ESP_INTR_FLAG_IRAM);
    __atomic_store_n(&fc_install_pending, 2, __ATOMIC_RELEASE);
    vTaskDelete(NULL);
}
#endif
static esp_err_t fc_install_gpio(void)
{
#if CONFIG_CAMERA_CORE1 && !CONFIG_FREERTOS_UNICORE
    if (fastcam_dma_vsync_stamped) {
        if (!__atomic_load_n(&fc_install_pending, __ATOMIC_ACQUIRE)) {
            if (xPortGetCoreID() == 1)
                return gpio_install_isr_service(ESP_INTR_FLAG_LOWMED | ESP_INTR_FLAG_IRAM);
            __atomic_store_n(&fc_install_pending, 1, __ATOMIC_RELEASE);
            if (xTaskCreatePinnedToCore(fc_gpio_worker, "fc_gpio", 3072, NULL,
                                        5, NULL, 1) != pdPASS) {
                __atomic_store_n(&fc_install_pending, 0, __ATOMIC_RELEASE);
                return ESP_ERR_NO_MEM;
            }
        }
        for (unsigned i = 0; i < 50; ++i) {
            if (__atomic_load_n(&fc_install_pending, __ATOMIC_ACQUIRE) == 2) {
                esp_err_t result = fc_install_result;
                __atomic_store_n(&fc_install_pending, 0, __ATOMIC_RELEASE);
                return result;
            }
            vTaskDelay(1);
        }
        return ESP_ERR_TIMEOUT;
    }
#endif
    return gpio_install_isr_service(ESP_INTR_FLAG_LOWMED | ESP_INTR_FLAG_IRAM);
}

esp_err_t ll_cam_deinit(cam_obj_t *cam)
{
    if (fc_vsync_registered) {
        gpio_intr_disable(cam->vsync_pin);
        gpio_isr_handler_remove(cam->vsync_pin);
        fc_vsync_registered = false;
    }"""),
        ("    io_conf.intr_type = cam->vsync_invert ? GPIO_PIN_INTR_NEGEDGE : GPIO_PIN_INTR_POSEDGE;",
         "    io_conf.intr_type = GPIO_INTR_DISABLE; /* Do not arm VSYNC before queues exist. */"),
        ("""    gpio_config(&io_conf);
    gpio_install_isr_service(ESP_INTR_FLAG_LOWMED | ESP_INTR_FLAG_IRAM);
    gpio_isr_handler_add(config->pin_vsync, ll_cam_vsync_isr, cam);
    gpio_intr_disable(config->pin_vsync);""",
         """    esp_err_t err = gpio_config(&io_conf);
    if (err != ESP_OK) return err;
    if (!fc_gpio_service_ready) {
        err = fc_install_gpio();
        /* Do not uninstall a shared service. In FastCam the camera is its
           only installer; an already installed service is reused. */
        if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return err;
        fc_gpio_service_ready = true;
    }
    err = gpio_isr_handler_add(config->pin_vsync, ll_cam_vsync_isr, cam);
    if (err != ESP_OK) return err;
    fc_vsync_registered = true;
    err = gpio_intr_disable(config->pin_vsync);
    if (err == ESP_OK) {
        err = gpio_set_intr_type(config->pin_vsync,
            cam->vsync_invert ? GPIO_INTR_NEGEDGE : GPIO_INTR_POSEDGE);
    }
    if (err != ESP_OK) {
        gpio_isr_handler_remove(config->pin_vsync);
        fc_vsync_registered = false;
        return err;
    }"""),
    ],
    "driver/cam_hal.c": [
        ("    ll_cam_set_pin(cam_obj, config);\n    ret = ll_cam_config(cam_obj, config);",
         """    __atomic_store_n(&fc_shutdown, 0, __ATOMIC_RELAXED);
    ret = ll_cam_set_pin(cam_obj, config);
    if (ret != ESP_OK) {
        free(cam_obj);
        cam_obj = NULL;
        return ret;
    }
    ret = ll_cam_config(cam_obj, config);"""),
        ("err:\n    free(cam_obj);\n    cam_obj = NULL;\n    return ESP_FAIL;\n}\n\nesp_err_t cam_config",
         "err:\n    ll_cam_deinit(cam_obj);\n    free(cam_obj);\n    cam_obj = NULL;\n    return ret;\n}\n\nesp_err_t cam_config"),
        ("""#if CONFIG_CAMERA_CORE0
    xTaskCreatePinnedToCore(cam_task, "cam_task", CAM_TASK_STACK, NULL, configMAX_PRIORITIES - 2, &cam_obj->task_handle, 0);
#elif CONFIG_CAMERA_CORE1
    xTaskCreatePinnedToCore(cam_task, "cam_task", CAM_TASK_STACK, NULL, configMAX_PRIORITIES - 2, &cam_obj->task_handle, 1);
#else
    xTaskCreate(cam_task, "cam_task", CAM_TASK_STACK, NULL, configMAX_PRIORITIES - 2, &cam_obj->task_handle);
#endif""",
         """    __atomic_store_n(&fc_shutdown, 0, __ATOMIC_RELAXED);
    __atomic_store_n(&fc_shutdown_ack, 0, __ATOMIC_RELAXED);
    __atomic_store_n(&fc_recovery_pending, 0, __ATOMIC_RELAXED);
    __atomic_store_n(&fc_recovery_epoch, fc_epoch() + 1, __ATOMIC_RELAXED);
    BaseType_t task_created;
#if CONFIG_CAMERA_CORE0
    task_created = xTaskCreatePinnedToCore(cam_task, "cam_task", CAM_TASK_STACK, NULL, configMAX_PRIORITIES - 2, &cam_obj->task_handle, 0);
#elif CONFIG_CAMERA_CORE1
    task_created = xTaskCreatePinnedToCore(cam_task, "cam_task", CAM_TASK_STACK, NULL, configMAX_PRIORITIES - 2, &cam_obj->task_handle, 1);
#else
    task_created = xTaskCreate(cam_task, "cam_task", CAM_TASK_STACK, NULL, configMAX_PRIORITIES - 2, &cam_obj->task_handle);
#endif
    if (task_created != pdPASS) {
        cam_obj->task_handle = NULL;
        ret = ESP_ERR_NO_MEM;
        goto err;
    }"""),
        ("err:\n    cam_deinit();\n    return ESP_FAIL;\n}\n\nesp_err_t cam_deinit",
         "err:\n    cam_deinit();\n    return ret == ESP_OK ? ESP_FAIL : ret;\n}\n\nesp_err_t cam_deinit"),
    ],
    "driver/esp_camera.c": [
        ("        CAMERA_ENABLE_OUT_CLOCK(config);",
         """#if !CONFIG_IDF_TARGET_ESP32S3
        ret = CAMERA_ENABLE_OUT_CLOCK(config);
        if (ret != ESP_OK) goto err;
#else
        CAMERA_ENABLE_OUT_CLOCK(config);
#endif"""),
    ],
    "target/xclk.c": [
        ("static ledc_channel_t g_ledc_channel = NO_CAMERA_LEDC_CHANNEL;",
         """static ledc_channel_t g_ledc_channel = NO_CAMERA_LEDC_CHANNEL;
static int g_xclk_gpio = -1;"""),
        ("    g_ledc_channel = config->ledc_channel;\n    ledc_channel_config_t ch_conf = {0};",
         "    ledc_channel_config_t ch_conf = {0};"),
        ("""        ESP_LOGE(TAG, "ledc_channel_config failed, rc=%x", err);
        return err;
    }
    return ESP_OK;""",
         """        ESP_LOGE(TAG, "ledc_channel_config failed, rc=%x", err);
        return err;
    }
    g_ledc_channel = config->ledc_channel;
    g_xclk_gpio = config->pin_xclk;
    return ESP_OK;"""),
        ("""        ledc_stop(LEDC_LOW_SPEED_MODE, g_ledc_channel, 0);
        g_ledc_channel = NO_CAMERA_LEDC_CHANNEL;""",
         """        esp_err_t err = ledc_stop(LEDC_LOW_SPEED_MODE, g_ledc_channel, 0);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "XCLK stop failed, rc=%x", err);
            return;
        }
        /* IDF 5.4.2 reserves the LEDC GPIO output path. ledc_stop does
           not release it. Reset only the owned XCLK pin, never flash LED. */
        if (g_xclk_gpio >= 0) {
            err = gpio_reset_pin(g_xclk_gpio);
            if (err != ESP_OK) {
                ESP_LOGE(TAG, "XCLK GPIO reset failed, rc=%x", err);
                return;
            }
        }
        g_xclk_gpio = -1;
        g_ledc_channel = NO_CAMERA_LEDC_CHANNEL;"""),
    ],
}


# v0.8.21.22: keep sensor configuration and DMA ownership separate.
EDITS["driver/esp_camera.c"] += [
    ("esp_err_t esp_camera_init(const camera_config_t *config)",
     "static esp_err_t fc_camera_init(const camera_config_t *config, bool start_capture)"),
    ("    s_state->sensor.set_pixformat(&s_state->sensor, pix_format);",
     """    if (s_state->sensor.set_pixformat(&s_state->sensor, pix_format) != 0) {
        ESP_LOGE(TAG, "Failed to set pixel format");
        err = ESP_FAIL;
        goto fail;
    }"""),
    ("        s_state->sensor.set_quality(&s_state->sensor, config->jpeg_quality);",
     """        if (s_state->sensor.set_quality(&s_state->sensor, config->jpeg_quality) != 0) {
            ESP_LOGE(TAG, "Failed to set JPEG quality");
            err = ESP_FAIL;
            goto fail;
        }"""),
    ("    cam_start();\n\n    return ESP_OK;",
     "    if (start_capture) cam_start();\n\n    return ESP_OK;"),
    ("esp_err_t esp_camera_deinit()",
     """esp_err_t esp_camera_init(const camera_config_t *config)
{
    return fc_camera_init(config, true);
}

/* One serialized FastCam owner; cam_deinit also handles unstarted capture. */
esp_err_t fastcam_camera_init_deferred(const camera_config_t *config)
{
    return fc_camera_init(config, false);
}

void fastcam_camera_start_deferred(void)
{
    cam_start();
}

esp_err_t esp_camera_deinit()"""),
]

EDITS["sensors/ov2640.c"] = [
    ("""        reg_bank = bank;
        res = SCCB_Write(sensor->slv_addr, BANK_SEL, bank);""",
     """        res = SCCB_Write(sensor->slv_addr, BANK_SEL, bank);
        /* A NACK leaves the actual bank unknown, not the requested bank. */
        reg_bank = res == 0 ? bank : BANK_MAX;"""),
    ("""    WRITE_REG_OR_RETURN(BANK_SENSOR, COM7, COM7_SRST);
    vTaskDelay(10 / portTICK_PERIOD_MS);""",
     """    /* The static cache survives power-down and driver deinit. */
    reg_bank = BANK_MAX;
    ret = write_reg(sensor, BANK_SENSOR, COM7, COM7_SRST);
    reg_bank = BANK_MAX; /* software reset also invalidates bank selection */
    if (ret) return ret;
    vTaskDelay(10 / portTICK_PERIOD_MS);"""),
    ("""    WRITE_REG_OR_RETURN(BANK_DSP, R_BYPASS, R_BYPASS_DSP_BYPAS);
    WRITE_REGS_OR_RETURN(regs);
    WRITE_REGS_OR_RETURN(win_regs);
    WRITE_REG_OR_RETURN(BANK_SENSOR, CLKRC, c.clk);
    WRITE_REG_OR_RETURN(BANK_DSP, R_DVP_SP, c.pclk);
    WRITE_REG_OR_RETURN(BANK_DSP, R_BYPASS, R_BYPASS_DSP_EN);

    vTaskDelay(10 / portTICK_PERIOD_MS);
    //required when changing resolution
    set_pixformat(sensor, sensor->pixformat);

    return ret;""",
     """    if ((ret = write_reg(sensor, BANK_DSP, R_BYPASS, R_BYPASS_DSP_BYPAS)) ||
        (ret = write_regs(sensor, regs)) ||
        (ret = write_regs(sensor, win_regs)) ||
        (ret = write_reg(sensor, BANK_SENSOR, CLKRC, c.clk)) ||
        (ret = write_reg(sensor, BANK_DSP, R_DVP_SP, c.pclk)) ||
        (ret = write_reg(sensor, BANK_DSP, R_BYPASS, R_BYPASS_DSP_EN))) {
        /* Restore the DSP best-effort, but propagate the original failure.
           No retry or successful frame can hide an incomplete configuration. */
        reg_bank = BANK_MAX;
        (void)write_reg(sensor, BANK_DSP, R_BYPASS, R_BYPASS_DSP_EN);
        reg_bank = BANK_MAX;
        return ret;
    }

    vTaskDelay(10 / portTICK_PERIOD_MS);
    //required when changing resolution
    return set_pixformat(sensor, sensor->pixformat);"""),
    ("    sensor->status.framesize = framesize;\n\n\n\n",
     "    /* Publish the new frame size only after successful programming. */\n\n"),
    ("    ret = set_window(sensor, mode, offset_x, offset_y, max_x, max_y, w, h);\n    return ret;",
     """    ret = set_window(sensor, mode, offset_x, offset_y, max_x, max_y, w, h);
    if (!ret) sensor->status.framesize = framesize;
    return ret;"""),
]

EDITS["target/esp32/ll_cam.c"] += [
    ("""    I2S0.conf.rx_start = 0;
    I2S_ISR_DISABLE(in_suc_eof);
    I2S0.in_link.stop = 1;""",
     """    I2S_ISR_DISABLE(in_suc_eof);
    I2S0.conf.rx_start = 0;
    I2S0.in_link.stop = 1;
    I2S0.int_clr.in_suc_eof = 1;"""),
    ("    I2S_ISR_ENABLE(in_suc_eof);\n\n    I2S0.conf.rx_reset = 1;",
     "    I2S_ISR_DISABLE(in_suc_eof);\n\n    I2S0.conf.rx_reset = 1;"),
    ("    I2S0.in_link.start = 1;\n    I2S0.conf.rx_start = 1;",
     """    /* Reset/repoint the ring before unmasking its new EOF.
       Discard any EOF latched during reset while RX is still stopped. */
    I2S0.int_clr.in_suc_eof = 1;
    I2S_ISR_ENABLE(in_suc_eof);
    I2S0.in_link.start = 1;
    I2S0.conf.rx_start = 1;"""),
]

EDITS["driver/cam_hal.c"] += [
    ("static bool cam_start_frame(int * frame_pos)",
     """/* Serialize the ISR queue producer with fault recovery. The camera
       task owns state and framebuffer publication, never the ISR. */
static portMUX_TYPE fc_recovery_mux = portMUX_INITIALIZER_UNLOCKED;
static uint32_t fc_recovery_pending;
static uint32_t fc_recovery_epoch;
static uint32_t fc_shutdown, fc_shutdown_ack;
/* Aligned relaxed 32-bit loads/stores; the mux serializes transitions.
   No atomic read-modify-write or library call is needed in the ISR. */
static inline __attribute__((always_inline)) bool fc_recovery_requested(void)
{
    return __atomic_load_n(&fc_recovery_pending, __ATOMIC_RELAXED) != 0 ||
           __atomic_load_n(&fc_shutdown, __ATOMIC_RELAXED) != 0;
}
static inline __attribute__((always_inline)) uint32_t fc_epoch(void)
{
    return __atomic_load_n(&fc_recovery_epoch, __ATOMIC_RELAXED);
}
static uint32_t fc_recovery_stats[3];

void fastcam_driver_recovery(uint32_t *out)
{
    portENTER_CRITICAL(&fc_recovery_mux);
    memcpy(out, fc_recovery_stats, sizeof(fc_recovery_stats));
    portEXIT_CRITICAL(&fc_recovery_mux);
}

static void fc_abort_frame(cam_obj_t *cam)
{
    portENTER_CRITICAL(&fc_recovery_mux);
    ll_cam_stop(cam);
    ++fc_recovery_stats[0];
    fc_recovery_stats[1] += uxQueueMessagesWaiting(cam->event_queue);
    xQueueReset(cam->event_queue);
    cam->state = CAM_STATE_IDLE;
    __atomic_store_n(&fc_recovery_epoch, fc_epoch() + 1, __ATOMIC_RELAXED);
    __atomic_store_n(&fc_recovery_pending, 0, __ATOMIC_RELAXED);
    portEXIT_CRITICAL(&fc_recovery_mux);
}

static bool cam_start_frame(int * frame_pos)"""),
    ("        if(ll_cam_start(cam_obj, *frame_pos)){",
     """        portENTER_CRITICAL(&fc_recovery_mux);
        bool started = !fc_recovery_requested() && ll_cam_start(cam_obj, *frame_pos);
        portEXIT_CRITICAL(&fc_recovery_mux);
        if(started){"""),
    ("void IRAM_ATTR ll_cam_send_event(cam_obj_t *cam, cam_event_t cam_event, BaseType_t * HPTaskAwoken)\n{",
     """void IRAM_ATTR ll_cam_send_event(cam_obj_t *cam, cam_event_t cam_event, BaseType_t * HPTaskAwoken)
{
    uint32_t epoch = fc_epoch();
    portENTER_CRITICAL_ISR(&fc_recovery_mux);
    if (fc_recovery_requested() || epoch != fc_epoch()) {
        ++fc_recovery_stats[2];
        portEXIT_CRITICAL_ISR(&fc_recovery_mux);
        return;
    }"""),
    ("        ll_cam_stop(cam);\n        cam->state = CAM_STATE_IDLE;\n#if CAM_LOG_SPAM_EVERY_FRAME",
     """        ll_cam_stop(cam);
        __atomic_store_n(&fc_recovery_pending, 1, __ATOMIC_RELAXED);
        portEXIT_CRITICAL_ISR(&fc_recovery_mux);
#if CAM_LOG_SPAM_EVERY_FRAME"""),
    ("#endif\n    }\n}\n\n//Copy fram from DMA dma_buffer to fram dma_buffer",
     """#endif
    } else {
        portEXIT_CRITICAL_ISR(&fc_recovery_mux);
    }
}

//Copy fram from DMA dma_buffer to fram dma_buffer"""),
    ("        DBG_PIN_SET(1);\n        switch (cam_obj->state)",
     """        if (fc_recovery_requested()) {
            fc_abort_frame(cam_obj);
            cnt = 0;
            continue; /* wait for a new VSYNC, never replay backlog */
        }
        DBG_PIN_SET(1);
        switch (cam_obj->state)"""),
    ("                            ll_cam_stop(cam_obj);\n                            continue;",
     "                            fc_abort_frame(cam_obj); /* framebuffer full */\n                            continue;"),
    ("                            ll_cam_stop(cam_obj);\n                            cam_obj->state = CAM_STATE_IDLE;\n                            continue;",
     "                            fc_abort_frame(cam_obj); /* DMA slot full */\n                            continue;"),
    # The two identical SOI rejection branches are handled by a counted edit below.
    ("                        cam_obj->frames[frame_pos].en = 0;",
     """                        if (fc_recovery_requested()) {
                            fc_abort_frame(cam_obj);
                            cnt = 0;
                            continue; /* incomplete DMA frame must not be published */
                        }
                        cam_obj->frames[frame_pos].en = 0;"""),
]
# Both PSRAM/non-PSRAM SOI failure paths discard the partial frame and
# any queued events from it. Do not modify marker validation.
EDITS["driver/cam_hal.c"].append((
    "                                ll_cam_stop(cam_obj);\n                                cam_obj->state = CAM_STATE_IDLE;\n                                continue;",
    "                                fc_abort_frame(cam_obj);\n                                continue;", 2))


# v25: reduce PSRAM byte-store pressure on the camera task, without altering
# sampling, ring geometry, JPEG quality or marker validation. The same pinned
# packed-filter transform has an explicit unaligned fallback.
from packed_dma import OLD as PACKED_OLD, NEW as PACKED_NEW
EDITS["target/esp32/ll_cam.c"] += [
    ("static void IRAM_ATTR ll_cam_dma_isr(void *arg)",
     """/* Weak for non-event diagnostic builds. Both hooks live in IRAM. */
extern uint32_t fastcam_dma_generation(void) __attribute__((weak));
extern void fastcam_dma_snapshot_done(void) __attribute__((weak));
extern void fastcam_dma_send_stamped(cam_obj_t *, BaseType_t *, uint32_t) __attribute__((weak));
static void IRAM_ATTR ll_cam_dma_isr(void *arg)"""),
    ("    typeof(I2S0.int_st) status = I2S0.int_st;",
     """    bool stamped = fastcam_dma_generation && fastcam_dma_snapshot_done && fastcam_dma_send_stamped;
    uint32_t generation = stamped ? fastcam_dma_generation() : 0;
    typeof(I2S0.int_st) status = I2S0.int_st;"""),
    ("""    if (status.val == 0) {
        return;
    }

    I2S0.int_clr.val = status.val;""",
     """    if (status.val == 0) {
        if (stamped) fastcam_dma_snapshot_done();
        return;
    }

    I2S0.int_clr.val = status.val;
    if (stamped) fastcam_dma_snapshot_done();"""),
    ("        ll_cam_send_event(cam, CAM_IN_SUC_EOF_EVENT, &HPTaskAwoken);",
     """        if (stamped)
            fastcam_dma_send_stamped(cam, &HPTaskAwoken, generation);
        else
            ll_cam_send_event(cam, CAM_IN_SUC_EOF_EVENT, &HPTaskAwoken);"""),
    (PACKED_OLD, PACKED_NEW),
    ("bool IRAM_ATTR ll_cam_stop(cam_obj_t *cam)",
     """/* Read-only peripheral snapshot at the task-observed end boundary.
       No descriptor addresses, payload bytes or extra interrupt clears. */
void fastcam_dma_end_snapshot(uint32_t *raw, uint32_t *enabled, uint32_t *running)
{
    *raw = I2S0.int_raw.val;
    *enabled = I2S0.int_ena.val;
    *running = I2S0.conf.rx_start;
}

bool IRAM_ATTR ll_cam_stop(cam_obj_t *cam)"""),
]
# Preserve the precise SCCB failure in the serial log, including the bank
# before invalidation. No additional SCCB reads on the normal path.
EDITS["sensors/ov2640.c"] += [
    ("""        if (res) {
            return res;
        }
        i++;""",
     """        if (res) {
            ESP_LOGE(TAG, "SCCB table write failed: bank=%d reg=0x%02x index=%d rc=%d",
                     (int)reg_bank, regs[i][0], i, res);
            reg_bank = BANK_MAX;
            return res;
        }
        i++;"""),
    ("""    if(!ret) {
        ret = SCCB_Write(sensor->slv_addr, reg, value);
    }
    return ret;""",
     """    if(!ret) {
        ret = SCCB_Write(sensor->slv_addr, reg, value);
    }
    if (ret) {
        ESP_LOGE(TAG, "SCCB write failed: bank=%d reg=0x%02x rc=%d", (int)bank, reg, ret);
        reg_bank = BANK_MAX;
    }
    return ret;"""),
]

# v26: lock observation + enqueue as one ISR operation; close the ending
# ring in GPIO ISR instead of letting the next sensor frame overwrite its tail.
EDITS["target/esp32/ll_cam.c"] += [
    ("static void IRAM_ATTR ll_cam_vsync_isr(void *arg)",
     """extern uint32_t fastcam_dma_generation(void) __attribute__((weak));
extern void fastcam_dma_snapshot_done(void) __attribute__((weak));
extern void fastcam_dma_send_stamped(cam_obj_t *, BaseType_t *, uint32_t, uint32_t) __attribute__((weak));
extern void fastcam_dma_vsync_stamped(cam_obj_t *, BaseType_t *, uint32_t, uint32_t, uint32_t, uint32_t) __attribute__((weak));
static void IRAM_ATTR ll_cam_vsync_isr(void *arg)"""),
    ("        ll_cam_send_event(cam, CAM_VSYNC_EVENT, &HPTaskAwoken);",
     """        if (cam->jpeg_mode && !cam->psram_mode && fastcam_dma_generation &&
            fastcam_dma_snapshot_done && fastcam_dma_send_stamped && fastcam_dma_vsync_stamped) {
            uint32_t generation = fastcam_dma_generation();
            uint32_t raw=I2S0.int_raw.val, enabled=I2S0.int_ena.val, running=I2S0.conf.rx_start;
            /* Flush a latched completion before the closing VSYNC.
               Stop RX first so no subsequent sensor bytes enter this ring. */
            I2S0.conf.rx_start = 0;
            I2S0.in_link.stop = 1;
            if (I2S0.int_st.in_suc_eof) {
                uint32_t addr = I2S0.in_eof_des_addr;
                I2S0.int_clr.in_suc_eof = 1;
                fastcam_dma_send_stamped(cam, &HPTaskAwoken, generation, addr);
            }
            ll_cam_stop(cam);
            fastcam_dma_vsync_stamped(cam, &HPTaskAwoken, generation, raw, enabled, running);
            fastcam_dma_snapshot_done();
        } else {
            ll_cam_send_event(cam, CAM_VSYNC_EVENT, &HPTaskAwoken);
        }"""),
    ("""/* Weak for non-event diagnostic builds. Both hooks live in IRAM. */
extern uint32_t fastcam_dma_generation(void) __attribute__((weak));
extern void fastcam_dma_snapshot_done(void) __attribute__((weak));
extern void fastcam_dma_send_stamped(cam_obj_t *, BaseType_t *, uint32_t) __attribute__((weak));
static void IRAM_ATTR ll_cam_dma_isr(void *arg)""",
     """/* Weak hooks declared above VSYNC; all enabled callbacks live in IRAM. */
static void IRAM_ATTR ll_cam_dma_isr(void *arg)"""),
    ("""    I2S0.int_clr.val = status.val;
    if (stamped) fastcam_dma_snapshot_done();

    if (status.in_suc_eof) {
        if (stamped)
            fastcam_dma_send_stamped(cam, &HPTaskAwoken, generation);
        else
            ll_cam_send_event(cam, CAM_IN_SUC_EOF_EVENT, &HPTaskAwoken);
    }""",
     """    uint32_t addr = I2S0.in_eof_des_addr;
    I2S0.int_clr.val = status.val;
    if (status.in_suc_eof) {
        if (stamped)
            fastcam_dma_send_stamped(cam, &HPTaskAwoken, generation, addr);
        else
            ll_cam_send_event(cam, CAM_IN_SUC_EOF_EVENT, &HPTaskAwoken);
    }
    if (stamped) fastcam_dma_snapshot_done();"""),
]
# v27: allocate EOF on the original camera init path (as in v25).
# Reset only mutable descriptor fields while the link is reset and stopped.
# Retain the ring topology, capacity and exact end-descriptor check.
EDITS["target/esp32/ll_cam.c"] += [
    ("    I2S0.rx_eof_num = cam->dma_half_buffer_size / sizeof(dma_elem_t);",
     """    if (cam->jpeg_mode && !cam->psram_mode && cam->dma) {
        for (size_t i = 0; i < cam->dma_node_cnt; ++i) {
            volatile lldesc_t *node = &cam->dma[i];
            node->length = 0;
            node->eof = 0;
            node->sosf = 0;
            node->owner = 1;
        }
        __sync_synchronize();
    }
    I2S0.rx_eof_num = cam->dma_half_buffer_size / sizeof(dma_elem_t);"""),
]

# quiesce the camera producer before its task/queue can be deleted, including
# an early-restart in flight. Interrupt handlers are removed before queue free.
EDITS["driver/cam_hal.c"] += [
    ("    CAM_CHECK(NULL != config, \"config pointer is invalid\", ESP_ERR_INVALID_ARG);\n\n    esp_err_t ret = ESP_OK;\n    cam_obj = (cam_obj_t *)heap_caps_calloc",
     """    CAM_CHECK(NULL != config, "config pointer is invalid", ESP_ERR_INVALID_ARG);
    /* A timed-out shutdown retains its object; never replace it until
       producer acknowledgement and cleanup (or a controlled reboot). */
    if (cam_obj) return ESP_ERR_INVALID_STATE;

    esp_err_t ret = ESP_OK;
    cam_obj = (cam_obj_t *)heap_caps_calloc"""),
    ("    while (1) {",
     """    while (1) {
        if (__atomic_load_n(&fc_shutdown, __ATOMIC_ACQUIRE)) {
            /* No DMA/framebuffer/queue accesses after acknowledging. */
            __atomic_store_n(&fc_shutdown_ack, 1, __ATOMIC_RELEASE);
            vTaskSuspend(NULL);
        }"""),
    ("    cam_stop();\n    if (cam_obj->task_handle) {",
     """    ll_cam_vsync_intr_enable(cam_obj, false);
    portENTER_CRITICAL(&fc_recovery_mux);
    __atomic_store_n(&fc_shutdown, 1, __ATOMIC_RELAXED);
    __atomic_store_n(&fc_recovery_pending, 1, __ATOMIC_RELAXED);
    ll_cam_stop(cam_obj);
    portEXIT_CRITICAL(&fc_recovery_mux);
    ll_cam_deinit(cam_obj);
    if (cam_obj->task_handle) {
        /* All event variants use at most six uint32_t words. Wake the
           producer if blocked; full queue already implies runnable work. */
        uint32_t wake[6] = {0};
        (void)xQueueSend(cam_obj->event_queue, wake, 0);
        TickType_t started = xTaskGetTickCount();
        while (!__atomic_load_n(&fc_shutdown_ack, __ATOMIC_ACQUIRE)) {
            if (xTaskGetTickCount()-started >= pdMS_TO_TICKS(1000)) {
                ESP_LOGE(TAG, "Camera producer did not acknowledge shutdown");
                return ESP_ERR_TIMEOUT; /* never free a running task's memory */
            }
            vTaskDelay(1);
        }"""),
    ("    ll_cam_deinit(cam_obj);\n\n    if (cam_obj->dma) {",
     "    if (cam_obj->dma) {"),
]
# Program the sensor before the large DMA allocation and task creation. On
# frame-size errors the original sensor failure remains visible, but retry no
# longer tears down an allocated ring/task. Pinned OV2640 only.
EDITS["driver/esp_camera.c"] += [
    ("""        gpio_set_level(config->pin_pwdn, 1);
        vTaskDelay(10 / portTICK_PERIOD_MS);
        gpio_set_level(config->pin_pwdn, 0);
        vTaskDelay(10 / portTICK_PERIOD_MS);""",
     """        gpio_set_level(config->pin_pwdn, 1);
        vTaskDelay(pdMS_TO_TICKS(50) + 1);
        gpio_set_level(config->pin_pwdn, 0);
        vTaskDelay(pdMS_TO_TICKS(20) + 1);"""),
    ("""    err = cam_config(config, frame_size, s_state->sensor.id.PID);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Camera config failed with error 0x%x", err);
        goto fail;
    }

    s_state->sensor.status.framesize = frame_size;""",
     """    const bool configure_late = s_state->sensor.id.PID == OV2640_PID && !start_capture;
    if (!configure_late) {
        err = cam_config(config, frame_size, s_state->sensor.id.PID);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "Camera config failed with error 0x%x", err);
            goto fail;
        }
    }

    s_state->sensor.status.framesize = frame_size;"""),
    ("    s_state->sensor.init_status(&s_state->sensor);\n\n    if (start_capture) cam_start();",
     """    s_state->sensor.init_status(&s_state->sensor);
    if (configure_late) {
        err = cam_config(config, frame_size, s_state->sensor.id.PID);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "Camera config failed with error 0x%x", err);
            goto fail;
        }
    }

    if (start_capture) cam_start();"""),
]

def transform(path, source, undo=False):
    from camera_boundary import MARKER, EVENT_MARKER, transform as boundary
    if path == "driver/cam_hal.c" and undo and MARKER in source:
        source = boundary(source, undo=True)
    for edit in (reversed(EDITS[path]) if undo else EDITS[path]):
        old, new = edit[:2]
        count = edit[2] if len(edit) == 3 else 1
        a, b = (new, old) if undo else (old, new)
        if source.count(a) != count:
            raise ValueError(f"Unexpected lifecycle site in {path}; use pristine pinned component")
        source = source.replace(a, b, count)
    if path == "driver/cam_hal.c" and not undo and EVENT_MARKER in source:
        source = boundary(source)
    return source


def normalize(path, source):
    # Keep these dependencies one-way: other patch tools do not import us.
    if path == "target/esp32/ll_cam.c":
        from dma_ring import transform as dma
        return dma(source, undo=True)
    if path == "driver/cam_hal.c":
        from camera_diagnostics import strip_diagnostics
        from jpeg_buffer import transform as jpeg
        return jpeg(strip_diagnostics(source), undo=True)
    return source


def inspect(root):
    states, changes = set(), {}
    for path, expected in PINS.items():
        current = (root / path).read_bytes().decode("utf-8")
        # The optional boundary layer deliberately changes diagnostic anchors.
        # Test stock form first; if normalization refuses, only an exact
        # reversible lifecycle transformation and upstream hash can authorize it.
        try:
            is_stock = git_blob_sha(normalize(path, current)) == expected
        except ValueError:
            is_stock = False
        if is_stock:
            original = current
            states.add("stock")
        else:
            original = transform(path, current, undo=True)
            if git_blob_sha(normalize(path, original)) != expected:
                raise ValueError(f"Unknown upstream component: {path}")
            if transform(path, original) != current:
                raise ValueError(f"Noncanonical lifecycle patch: {path}")
            states.add("lifecycle")
        changes[path] = (original, transform(path, original))
    if len(states) != 1:
        raise ValueError("Mixed lifecycle source state; restore pristine component")
    return states.pop(), changes


def apply(root, mode):
    state, changes = inspect(root)
    target = mode.removeprefix("check-")
    if mode.startswith("check-"):
        if state != target:
            raise ValueError(f"Expected {target}, found {state}")
    elif state != target:
        from lwip_recovery import write_atomic
        for path, pair in changes.items():
            write_atomic(root / path, pair[target == "lifecycle"])
        if inspect(root)[0] != target:
            raise ValueError("Lifecycle post-write verification failed")
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("stock", "lifecycle", "check-stock", "check-lifecycle"))
    parser.add_argument("--root", type=Path,
                        default=Path("managed_components/espressif__esp32-camera"))
    args = parser.parse_args()
    try:
        print("Camera lifecycle:", apply(args.root, args.mode))
    except (OSError, ValueError, UnicodeError) as exc:
        parser.exit(1, f"Lifecycle patch refused: {exc}\n")


if __name__ == "__main__":
    main()
