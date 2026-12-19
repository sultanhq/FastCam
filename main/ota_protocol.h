#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define FC_OTA_PROTOCOL "FASTCAM-OTA-V1-ROLLBACK-REQUIRED"
#define FC_OTA_MIN_TOKEN 16
#define FC_OTA_TRIAL_SECONDS 180
#define FC_OTA_SLOT_BYTES 0x1f0000u

// The marker's first byte occurs only at its beginning. Match across reads.
typedef struct { size_t matched; bool found; } fc_ota_marker_t;
static inline void fc_ota_marker_feed(fc_ota_marker_t *s, const uint8_t *data, size_t n) {
    if (s->found) return;
    for (size_t i=0; i<n; ++i) {
        if (data[i] == (uint8_t)FC_OTA_PROTOCOL[s->matched]) ++s->matched;
        else s->matched = data[i] == (uint8_t)FC_OTA_PROTOCOL[0] ? 1u : 0u;
        if (s->matched == sizeof(FC_OTA_PROTOCOL)-1) { s->found=true; return; }
    }
}

static inline bool fc_ota_length_valid(size_t length, size_t capacity) {
    return length >= 288 && length <= capacity && capacity == FC_OTA_SLOT_BYTES;
}

static inline int fc_ota_nibble(char c) {
    if (c >= '0' && c <= '9') return c-'0';
    if (c >= 'a' && c <= 'f') return c-'a'+10;
    if (c >= 'A' && c <= 'F') return c-'A'+10;
    return -1;
}
static inline bool fc_ota_parse_sha(const char *hex, uint8_t out[32]) {
    if (strlen(hex) != 64) return false;
    for (size_t i=0; i<32; ++i) {
        int hi=fc_ota_nibble(hex[i*2]), lo=fc_ota_nibble(hex[i*2+1]);
        if (hi<0 || lo<0) return false;
        out[i]=(uint8_t)((hi<<4)|lo);
    }
    return true;
}
static inline void fc_ota_hex(const uint8_t in[32], char out[65]) {
    const char digits[]="0123456789abcdef";
    for (size_t i=0; i<32; ++i) { out[i*2]=digits[in[i]>>4]; out[i*2+1]=digits[in[i]&15]; }
    out[64]=0;
}
