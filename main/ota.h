#pragma once
#include <stdatomic.h>
#include "esp_err.h"
#include "esp_http_server.h"
#ifdef CONFIG_FC_OTA
void fc_ota_boot(void);
bool fc_ota_pending(void);
void fc_ota_ready(void);
esp_err_t fc_ota_register(httpd_handle_t server, atomic_bool *camera_busy);
#endif
