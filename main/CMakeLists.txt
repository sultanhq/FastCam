idf_component_register(SRCS "main.c" "rtsp.c" "jpeg_rtp.c" INCLUDE_DIRS "." REQUIRES esp_driver_ledc esp_driver_gpio esp_wifi esp_event esp_netif nvs_flash esp_http_server esp_timer lwip)
