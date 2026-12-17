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
}
EDITS = {
    "target/esp32/ll_cam.c": [
        ("esp_err_t ll_cam_deinit(cam_obj_t *cam)\n{\n    gpio_isr_handler_remove(cam->vsync_pin);",
         """/* FastCam lifecycle: one serialized camera owner; shared service stays installed. */
static bool fc_gpio_service_ready;
static bool fc_vsync_registered;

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
        err = gpio_install_isr_service(ESP_INTR_FLAG_LOWMED | ESP_INTR_FLAG_IRAM);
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
         """    ret = ll_cam_set_pin(cam_obj, config);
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
         """    BaseType_t task_created;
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


def transform(path, source, undo=False):
    for old, new in (reversed(EDITS[path]) if undo else EDITS[path]):
        a, b = (new, old) if undo else (old, new)
        if source.count(a) != 1:
            raise ValueError(f"Unexpected lifecycle site in {path}; use pristine pinned component")
        source = source.replace(a, b, 1)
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
        if git_blob_sha(normalize(path, current)) == expected:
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
