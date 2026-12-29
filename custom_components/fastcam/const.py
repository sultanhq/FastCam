"""FastCam protocol constants."""
DOMAIN = "fastcam"
PLATFORMS = ["camera", "number", "select", "switch", "sensor", "binary_sensor", "light", "button"]
NUMBERS = {
    "fps": ("FPS limit", 1, 60),
    "quality": ("JPEG compression", 0, 63),
    "adaptive_priority": ("FPS priority", 0, 100),
    "adaptive_max_quality": ("Maximum compression", 1, 63),
    "brightness": ("Brightness", -2, 2),
    "contrast": ("Contrast", -2, 2),
    "saturation": ("Saturation", -2, 2),
    "ae_level": ("Exposure compensation", -2, 2),
    "aec_value": ("Manual exposure (auto off)", 0, 1200),
    "agc_gain": ("Manual gain (auto off)", 0, 30),
}
SELECTS = {
    "resolution": ("Resolution", {0: "640 x 480", 1: "800 x 600", 2: "1024 x 768", 3: "1280 x 720", 4: "1600 x 1200", 5: "400 x 296 (CIF)", 6: "320 x 240 (QVGA)"}),
    "xclk": ("Sensor clock", {20: "20 MHz", 24: "24 MHz (experimental)"}),
    "wb_mode": ("White balance", {0: "Auto", 1: "Sunny", 2: "Cloudy", 3: "Office", 4: "Home"}),
}
SWITCHES = {"hmirror": "Horizontal mirror", "vflip": "Vertical flip", "auto_exposure": "Auto exposure", "auto_gain": "Auto gain", "auto_wb": "Auto white balance"}
SENSORS = {"fps_actual": ("Streaming FPS", "fps"), "bitrate_bps": ("JPEG bitrate", "bit/s"), "rssi": ("Wi-Fi RSSI", "dBm"), "temperature": ("CPU temperature (indicative)", "°C"), "free_internal": ("Free internal RAM", "B")}


def supported_numbers(data):
    """Older cameras may omit one or both adaptive controls."""
    return {key: meta for key, meta in NUMBERS.items()
            if not key.startswith("adaptive_")
            or (data.get("adaptive_bandwidth_config") and key in data)}
