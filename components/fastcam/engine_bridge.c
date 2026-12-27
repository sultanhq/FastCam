// These FastCam Kconfig options belong to the standalone application.
// Bind the corresponding profile only in the ESPHome engine translation unit.
#define CONFIG_FC_BUFFERS 3
#define CONFIG_FC_UXGA_DVP_DIVIDER 14
#define CONFIG_FC_ADAPTIVE_QUALITY 1
#define CONFIG_FC_ADAPTIVE_BANDWIDTH 1
#define CONFIG_FC_ADAPTIVE_STARTUP 1
#include "fastcam_engine/camera_engine.inc"
