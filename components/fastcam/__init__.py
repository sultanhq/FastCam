"""FastCam standalone engine adapter for the original AI-Thinker ESP32-CAM."""
from pathlib import Path
import subprocess
import sys

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32, number, ota, select, sensor, switch
from esphome.const import CONF_ID
from esphome.core import CORE

DEPENDENCIES = ["esp32", "psram", "wifi", "api", "ota"]
CONFLICTS_WITH = ["esp32_camera", "esp32_camera_web_server"]
AUTO_LOAD = ["select", "number", "sensor", "switch"]
ROOT = Path(__file__).resolve().parents[2]
ns = cg.esphome_ns.namespace("fastcam")
FastCam = ns.class_("FastCam", cg.PollingComponent)
Choice = ns.class_("Choice", select.Select)
Setting = ns.class_("Setting", number.Number)
Toggle = ns.class_("Toggle", switch.Switch)
CHOICES = {
    "resolution": ["VGA", "SVGA", "XGA", "HD", "UXGA", "CIF", "QVGA"],
    "xclk": ["20 MHz", "24 MHz"],
}
LIMITS = {"fps": (1, 60), "quality": (0, 63), "adaptive_priority": (0, 100),
          "adaptive_max_quality": (1, 63)}
TOGGLES = ["auto_exposure", "auto_wb", "auto_gain", "vertical_flip", "horizontal_mirror"]
SENSORS = {"frame_rate": ("fps", 2), "bitrate": ("Mbit/s", 2), "current_quality": ("", 0),
           "rejected_frames": ("", 0), "open_errors": ("", 0), "internal_heap": ("B", 0),
           "jpeg_start_errors": ("", 0), "jpeg_end_errors": ("", 0), "dma_overflows": ("", 0)}


def _require_esp_idf(config):
    # The esp32 dependency already restricts this to ESP32-based builds.
    if "setup_priority" in config:
        raise cv.Invalid("FastCam must run after ESPHome network setup. Remove setup_priority")
    if CORE.using_arduino:
        raise cv.Invalid("FastCam requires framework type esp-idf")
    return config


def _reserve_http_sockets(config):
    from esphome.components import socket

    # IDF HTTPD uses two control sockets, a listener and up to two peers.
    if hasattr(socket, "SocketType"):
        socket.consume_sockets(2, "fastcam")(config)
        socket.consume_sockets(2, "fastcam", socket.SocketType.UDP)(config)
        socket.consume_sockets(1, "fastcam", socket.SocketType.TCP_LISTEN)(config)
    else:
        socket.consume_sockets(5, "fastcam")(config)
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema({
        cv.GenerateID(): cv.declare_id(FastCam),
        **{cv.Optional(k): select.select_schema(Choice) for k in CHOICES},
        **{cv.Optional(k): number.number_schema(Setting) for k in LIMITS},
        **{cv.Optional(k): switch.switch_schema(Toggle) for k in TOGGLES},
        **{cv.Optional(k): sensor.sensor_schema(unit_of_measurement=unit,
             accuracy_decimals=digits, entity_category="diagnostic")
           for k, (unit, digits) in SENSORS.items()},
    }).extend(cv.polling_component_schema("10s")),
    _require_esp_idf,
    _reserve_http_sockets,
    esp32.only_on_variant(supported="ESP32"),
)


async def to_code(config):
    # Stage canonical engine sources during generation. No vendored driver or SDK mutation.
    build = CORE.relative_build_path("fastcam")
    subprocess.run([sys.executable, str(ROOT / "tools/prepare_esphome_camera.py"), str(build)],
                   check=True)
    esp32.add_idf_component(name="esp32-camera", path=str((build / "esp32-camera").resolve()))
    for source in (ROOT / "engine").glob("*.h"):
        esp32.add_extra_build_file("src/fastcam_engine/" + source.name, source)
    esp32.add_extra_build_file("src/fastcam_engine/camera_engine.inc", ROOT / "engine/camera_engine.c")
    for key, value in {
        "CAMERA_CORE0": False, "CAMERA_CORE1": True, "CAMERA_NO_AFFINITY": False,
        "SCCB_HARDWARE_I2C_DRIVER_NEW": True, "SCCB_HARDWARE_I2C_DRIVER_LEGACY": False,
        "LWIP_TCP_SND_BUF_DEFAULT": 32120,
    }.items():
        esp32.add_idf_sdkconfig_option("CONFIG_" + key, value)
    if hasattr(esp32, "include_builtin_idf_component"):
        esp32.include_builtin_idf_component("esp_http_server")
    if hasattr(ota, "request_ota_state_listeners"):
        ota.request_ota_state_listeners()
        cg.add_define("FASTCAM_OTA_LISTENER")
    else:
        cg.add_define("USE_OTA_STATE_CALLBACK")
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    for idx, (key, options) in enumerate(CHOICES.items()):
        if key in config:
            entity = await select.new_select(config[key], var, idx, options=options)
            cg.add(var.set_choice(idx, entity))
    for idx, (key, (lo, hi)) in enumerate(LIMITS.items()):
        if key in config:
            entity = await number.new_number(config[key], var, idx, min_value=lo, max_value=hi, step=1)
            cg.add(var.set_number(idx, entity))
    for idx, key in enumerate(TOGGLES):
        if key in config:
            entity = await switch.new_switch(config[key], var, idx)
            cg.add(var.set_toggle(idx, entity))
    for idx, key in enumerate(SENSORS):
        if key in config:
            entity = await sensor.new_sensor(config[key])
            cg.add(var.set_metric(idx, entity))
