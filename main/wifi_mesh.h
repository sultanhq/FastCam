#pragma once
#include "sdkconfig.h"
#include <stdatomic.h>
#include <stdbool.h>
#include "esp_http_server.h"
#ifdef CONFIG_FC_WIFI_MESH_DIAGNOSTICS
esp_err_t fc_wifi_mesh_register(httpd_handle_t server, atomic_bool *camera_busy,
    atomic_uint *associations, atomic_bool *ip_ready, bool (*authorized)(httpd_req_t *));
#ifdef CONFIG_FC_WIFI_IDLE_ROAM
void fc_wifi_mesh_tick(unsigned connection_age, bool streaming);
#endif
#endif
